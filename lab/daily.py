"""After-close job: new trading days -> fills, NAV, logs, daily report.

Run from the repo root:  python lab/daily.py   (GitHub Actions does this on weekdays)
Order for each new trading day D:
  1. morning decisions for D written before 09:00 (inbox/D.json) take effect at D's open
  2. the engine fills pending orders at D's open and marks every strategy to D's close
  3. a morning file written after 09:00, and the 60-day-average rule, take effect at the next open
"""
import copy
import csv
import glob
import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(__file__))
import engine  # noqa: E402
import notify  # noqa: E402
import sources  # noqa: E402

SYMS = engine.SYMS
DATA = "data"
STATE = f"{DATA}/state.json"
FIELDS = {
    "nav": ["date", "close_0050", "close_2330", "sma60_0050", "bh", "trend", "intel", "claude"],
    "trades": ["date", "strategy", "side", "symbol", "qty", "price", "cost", "decided"],
    "decisions": ["date", "strategy", "w_0050", "w_2330", "w_cash", "action", "reason", "inputs"],
    "intel": ["date", "taiwan", "economy", "semiconductors", "composite", "target_0050"],
    "bars": ["date", "symbol", "open", "high", "low", "close", "change"],
    "dividends": ["ex_date", "symbol", "cash_per_share", "source"],
}


def now_tpe():
    return datetime.now(sources.TPE)


def load_state():
    return engine.load_state(STATE)


def save_state(st):
    st.pop("_out", None)
    with open(STATE, "w") as f:
        json.dump(st, f, ensure_ascii=False, sort_keys=True, indent=1)
        f.write("\n")


def read_csv(name):
    path = f"{DATA}/{name}.csv"
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def append_csv(name, rows):
    if not rows:
        return
    path = f"{DATA}/{name}.csv"
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS[name], extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def is_early(decided_at, day):
    """True only if the decision was made before 09:00 Taipei on `day` (or any earlier day)."""
    try:
        t = datetime.fromisoformat(str(decided_at).replace("Z", "+00:00"))
    except ValueError:
        return False
    if t.tzinfo is None:
        return False
    t = t.astimezone(sources.TPE)
    return t.date().isoformat() < day or (t.date().isoformat() == day and t.strftime("%H:%M") < "09:00")


def read_inbox(st, upto):
    """Morning files not applied yet, dated on or before `upto` (ISO date)."""
    done = set(st.get("inbox_done", []))
    out = []
    for path in sorted(glob.glob("inbox/*.json")):
        name = os.path.basename(path)[:-5]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name) or name in done or name > upto:
            continue
        try:
            e = json.load(open(path))
        except ValueError as err:
            print(f"skip {path}: {err}")
            continue
        e["date"] = name
        e["early"] = is_early(e.get("decided_at"), name)
        out.append(e)
    return out


def apply_inbox(st, e, log):
    """Claude's weights and the briefing's risk levels from one morning file."""
    intel = e.get("intel")
    if intel:
        intel = {"date": e["date"], "taiwan": int(intel["taiwan"]), "economy": int(intel["economy"]),
                 "semiconductors": int(intel["semiconductors"])}
    claude = e.get("claude")
    if claude:
        claude = {"w": {s: float(claude["w"].get(s, 0)) for s in SYMS}, "why": str(claude.get("why", "")),
                  "inputs": claude.get("inputs", {})}
    rows = engine.decide(st, e["date"], intel, claude)
    for r in rows:
        if r["strategy"] == "claude" and claude or r["strategy"] == "intel" and intel and r["action"] == "rebalance":
            log["decisions"].append(r)
    if intel:
        c, w = engine.intel_weight(intel)
        log["intel"].append({"date": e["date"], "taiwan": intel["taiwan"], "economy": intel["economy"],
                             "semiconductors": intel["semiconductors"], "composite": round(c, 2),
                             "target_0050": round(w * 100, 1)})
    st.setdefault("inbox_done", []).append(e["date"])
    st["inbox_done"] = sorted(set(st["inbox_done"]))[-60:]


def close_decision(st, d, log):
    """The 60-day-average rule, decided on D's close for the next open."""
    for r in engine.decide(st, d):
        if r["strategy"] == "trend" and r["action"] == "rebalance":
            log["decisions"].append(r)


def fetch(st, today):
    bars, source = sources.daily_bars(SYMS, st["last_date"], today)
    if source == "FinMind":  # FinMind has no change column: rebuild it and mark ex-dividend days
        for s in SYMS:
            prev = st["closes"][s][-1][1]
            for b in bars[s]:
                v, _ = sources.dividend(s, b["date"])
                b["change"] = "X0.00" if v else f"{b['close'] - prev:+.2f}"
                prev = b["close"]
    for s in SYMS:
        for b in bars[s]:
            b["change"] = re.sub(r"<[^>]+>", "", b["change"]).replace(" ", "")
    divs = {}
    new_divs = []
    for s in SYMS:
        for b in bars[s]:
            if b["change"].upper().startswith("X"):
                v, src = sources.dividend(s, b["date"])
                if v is None:
                    raise SystemExit(f"ex-dividend day {s} {b['date']} but no dividend amount found; not updating")
                divs[(s, b["date"])] = v
                new_divs.append({"ex_date": b["date"], "symbol": s, "cash_per_share": v, "source": src})
    return bars, divs, new_divs, source


def run(today=None, bars=None, divs=None, notify_on=True):
    today = today or now_tpe().date()
    st = load_state()
    before = copy.deepcopy(st)
    log = {"decisions": [], "intel": [], "trades": [], "nav": []}
    source, new_divs = "given", []
    if bars is None:
        bars, divs, new_divs, source = fetch(st, today)
    divs = divs or {}
    common = []
    for d in sorted({b["date"] for s in SYMS for b in bars.get(s, [])}):
        if not all(any(b["date"] == d for b in bars.get(s, [])) for s in SYMS):
            break  # one stock lacks this day: stop here, a later run picks it up
        common.append(d)
    inbox = read_inbox(st, today.isoformat())
    days = []
    for d in common:
        if d <= st["last_date"]:
            continue
        for e in [e for e in inbox if e["date"] < d or (e["date"] == d and e["early"])]:
            apply_inbox(st, e, log)
            inbox.remove(e)
        day = {s: [b for b in bars[s] if b["date"] == d] for s in SYMS}
        got = engine.advance(st, day, divs)
        if not got:
            break
        days += got
        out = st.pop("_out", {})
        log["nav"] += out.get("nav", [])
        log["trades"] += [{"date": f["date"], "strategy": f["strategy"], "side": f["side"], "symbol": f["sym"],
                           "qty": f["qty"], "price": f["px"], "cost": f["cost"], "decided": f["decided"]}
                          for f in out.get("fills", [])]
        for e in [e for e in inbox if e["date"] == d]:
            apply_inbox(st, e, log)
            inbox.remove(e)
        close_decision(st, d, log)
    for e in inbox:  # today's morning file before today's bar exists, or a holiday's
        apply_inbox(st, e, log)
    save_state(st)
    for name in ("nav", "trades", "decisions", "intel"):
        append_csv(name, log[name])
    append_csv("bars", [b for s in SYMS for b in bars.get(s, []) if b["date"] in days])
    append_csv("dividends", new_divs)
    print(json.dumps({"source": source, "new_trading_days": days, "decisions": len(log["decisions"]),
                      "trades": len(log["trades"]), "last_date": st["last_date"]}, ensure_ascii=False))
    if days and notify_on:
        notify.daily_report(st, before, log)
    return st, log


if __name__ == "__main__":
    notify.setup()
    run()
