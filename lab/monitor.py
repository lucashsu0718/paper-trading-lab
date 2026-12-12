"""Intraday monitor: live prices -> live NAV and today's gain/loss for every strategy.

Runs every 15 minutes in market hours (GitHub Actions). Writes docs/data/live.json for the
web page and comments on the alerts issue when 0050 crosses another 2% step today.
It never changes the official books: the after-close job (daily.py) does that.
"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import daily  # noqa: E402
import engine  # noqa: E402
import notify  # noqa: E402
import sources  # noqa: E402

LIVE = "docs/data/live.json"
ALERTS = "data/alerts.json"
STEP_PCT = 2.0


def write_live(obj):
    os.makedirs(os.path.dirname(LIVE), exist_ok=True)
    with open(LIVE, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def snapshot(st, q, today):
    """Copy of the books with today's opening fills simulated and live prices applied."""
    sim = copy.deepcopy(st)
    log = {"decisions": [], "intel": [], "trades": [], "nav": []}
    for e in daily.read_inbox(sim, today):
        if e["early"] or e["date"] < today:
            daily.apply_inbox(sim, e, log)
    fills = []
    opened = all(q[s].get("open") for s in engine.SYMS)
    if today > sim["last_date"] and opened:
        for k, s in sim["strats"].items():
            p = s.get("pending")
            if p and today >= p["decided"]:
                f = []
                engine.execute(s, p["w"], {x: q[x]["open"] for x in engine.SYMS}, f)
                fills += [{"strategy": k, "name": engine.NAMES[k], **x} for x in f]
                s["pending"] = None
    px = {x: q[x]["last"] for x in engine.SYMS}
    prev_px = {x: st["closes"][x][-1][1] for x in engine.SYMS}
    rows = []
    for k in notify.ORDER:
        s0, s1 = st["strats"][k], sim["strats"][k]
        prev = engine.nav(s0, prev_px)
        v = engine.nav(s1, px)
        w, _ = engine.weights(s1, px)
        rows.append({"id": k, "name": engine.NAMES[k], "nav": round(v, 2), "day_pnl": round(v - prev, 2),
                     "day_pct": round((v / prev - 1) * 100, 2), "total_pct": round((v / engine.CAPITAL - 1) * 100, 2),
                     "w_0050": round(w.get("0050", 0) * 100, 1), "w_2330": round(w.get("2330", 0) * 100, 1),
                     "w_cash": round((1 - sum(w.values())) * 100, 1)})
    return rows, fills


def run():
    now = daily.now_tpe()
    today = now.date().isoformat()
    st = daily.load_state()
    q = sources.quotes(engine.SYMS)
    if not q:
        write_live({"updated": now.isoformat(timespec="seconds"), "status": "error",
                    "message": "報價來源暫時沒有回應"})
        print("no quotes")
        return
    qdate = q["0050"].get("date")
    for s in engine.SYMS:
        y = q[s].get("prev_close") or st["closes"][s][-1][1]
        q[s]["chg_pct"] = round((q[s]["last"] / y - 1) * 100, 2)
    if qdate != today:
        status = "closed"  # weekend, holiday, or before the first trade
    elif q["0050"].get("time", "") >= "13:30:00":
        status = "after_close"
    else:
        status = "open"
    rows, fills = snapshot(st, q, qdate or today)
    live = {"updated": now.isoformat(timespec="seconds"), "status": status, "date": qdate, "time": q["0050"].get("time"),
            "source": q["0050"].get("source"), "prices": {s: q[s] for s in engine.SYMS}, "strategies": rows,
            "fills_today": fills, "books_date": st["last_date"]}
    write_live(live)
    print(json.dumps({"status": status, "0050": q["0050"]["last"], "chg": q["0050"]["chg_pct"],
                      "navs": {r["id"]: r["nav"] for r in rows}}, ensure_ascii=False))
    if status == "closed":
        return
    level = int(abs(q["0050"]["chg_pct"]) // STEP_PCT) * STEP_PCT
    if level < STEP_PCT:
        return
    signed = level if q["0050"]["chg_pct"] > 0 else -level
    try:
        sent = json.load(open(ALERTS))
    except (OSError, ValueError):
        sent = {}
    done = sent.get(qdate, [])
    if signed in done:
        return
    if notify.alert(live, int(signed)):
        sent = {k: v for k, v in sent.items() if k >= qdate}  # keep only today
        sent[qdate] = done + [signed]
        with open(ALERTS, "w") as f:
            json.dump(sent, f)
            f.write("\n")


if __name__ == "__main__":
    run()
