#!/usr/bin/env python3
"""Paper Trading Lab engine -- virtual money only, Python stdlib only.

Each strategy starts with NT$100,000. An order decided before the open fills at
that trading day's open price (integer shares, odd lots allowed). Costs: broker
fee 0.1425% each side (no discount, no minimum) plus securities transaction tax
on sells (0050 ETF 0.1%, 2330 stock 0.3%). Cash dividends are credited on the
ex-date to shares held at the previous close.

Used as a module by daily.py and monitor.py. One command for the record:
  python lab/engine.py backtest --bars data/bars.csv --divs data/dividends.csv --start 2025-12-31 --out data/backtest_2026.csv
bars: date,symbol,open,high,low,close,change  (change = TWSE 漲跌價差: +1.35 / -0.60 / 0.00 / X0.00)
divs: ex_date,symbol,cash_per_share
"""
import argparse, csv, hashlib, json, math, sys
from decimal import Decimal

SYMS = ["0050", "2330"]
FEE = 0.001425
TAX = {"0050": 0.001, "2330": 0.003}
CAPITAL = 100000.0
NAMES = {"bh": "0050 買進持有", "trend": "60日均線趨勢", "intel": "情報風險規則", "claude": "Claude 判斷"}
SMA_N, KEEP, STEP = 60, 61, 0.10


def fail(msg):
    sys.exit("ERROR: " + msg)


def canon(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def norm(o):
    if isinstance(o, bool) or o is None or isinstance(o, str):
        return o
    if isinstance(o, (int, float)):
        return round(float(o), 6)
    if isinstance(o, dict):
        return {k: norm(v) for k, v in o.items()}
    return [norm(x) for x in o]


def sha(obj):
    return hashlib.sha256(canon(norm(obj)).encode()).hexdigest()


def load_state(path):
    st = json.load(open(path))
    for s in st["strats"].values():
        s["sh"] = {k: int(round(v)) for k, v in s["sh"].items()}
        s["trades"] = int(s["trades"])
    st["n"] = int(st.get("n", 0))
    return st


def pct(x):
    return f"{x * 100:.0f}%"


def load_bars(path):
    out = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            b = {k: r[k].strip() for k in ("date", "symbol", "open", "high", "low", "close", "change")}
            for k in ("open", "high", "low", "close"):
                b[k] = float(b[k].replace(",", ""))
            out.setdefault(b["symbol"], []).append(b)
    for s in out:
        out[s].sort(key=lambda b: b["date"])
    return out


def load_divs(path):
    d = {}
    if path:
        with open(path, newline="") as f:
            for r in csv.DictReader(f):
                d[(r["symbol"].strip(), r["ex_date"].strip())] = float(r["cash_per_share"])
    return d


def new_state(strats, syms):
    return {"v": 1, "n": 0, "syms": list(syms), "last_date": None, "start": None, "bh_started": False,
            "closes": {s: [] for s in syms},
            "strats": {k: {"cash": CAPITAL, "sh": {s: 0 for s in syms}, "pending": None,
                           "fees": 0.0, "divs": 0.0, "trades": 0, "last_exec": None} for k in strats}}


def last_px(state):
    return {s: state["closes"][s][-1][1] for s in state["syms"]}


def nav(st, px):
    return st["cash"] + sum(n * px[s] for s, n in st["sh"].items())


def weights(st, px):
    v = nav(st, px)
    return {s: n * px[s] / v for s, n in st["sh"].items()}, v


def execute(st, w, opx, fills):
    v = nav(st, opx)
    tgt = {s: int(math.floor(w.get(s, 0.0) * v / (opx[s] * (1 + FEE)))) for s in st["sh"]}
    for s in st["sh"]:  # sells first, so their cash can fund the buys
        q = st["sh"][s] - tgt[s]
        if q > 0:
            amt = q * opx[s]
            cost = amt * (FEE + TAX[s])
            st["cash"] += amt - cost
            st["sh"][s] -= q
            st["fees"] += cost
            st["trades"] += 1
            fills.append({"side": "sell", "sym": s, "qty": q, "px": opx[s], "cost": round(cost, 2)})
    for s in st["sh"]:
        q = min(tgt[s] - st["sh"][s], int(math.floor(st["cash"] / (opx[s] * (1 + FEE)))))
        while q > 0 and q * opx[s] * (1 + FEE) > st["cash"] + 1e-9:
            q -= 1
        if q > 0:
            amt = q * opx[s]
            st["cash"] -= amt * (1 + FEE)
            st["sh"][s] += q
            st["fees"] += amt * FEE
            st["trades"] += 1
            fills.append({"side": "buy", "sym": s, "qty": q, "px": opx[s], "cost": round(amt * FEE, 2)})


def check_new_bars(state, new, divs):
    errs = []
    for s in state["syms"]:
        pc = state["closes"][s][-1][1] if state["closes"][s] else None
        for b in new[s]:
            if not (b["low"] <= min(b["open"], b["close"]) and b["high"] >= max(b["open"], b["close"])):
                errs.append(f"{s} {b['date']}: OHLC inconsistent")
            ch = b["change"].upper()
            if ch.startswith("X"):
                if (s, b["date"]) not in divs:
                    errs.append(f"{s} {b['date']}: ex-dividend day (X) but no amount in --divs")
            elif pc is not None and Decimal(str(b["close"])) - Decimal(str(pc)) != Decimal(ch.replace("+", "")):
                errs.append(f"{s} {b['date']}: close {b['close']} - previous close {pc} != change {b['change']}")
            pc = b["close"]
    return errs


def advance(state, bars, divs):
    syms, last = state["syms"], state["last_date"] or ""
    new = {s: [b for b in bars.get(s, []) if b["date"] > last] for s in syms}
    dates = []
    for d in sorted({b["date"] for s in syms for b in new[s]}):
        if not all(any(b["date"] == d for b in new[s]) for s in syms):
            break  # stop at the first date a symbol lacks; a later run picks it up
        dates.append(d)
    new = {s: [b for b in new[s] if b["date"] in dates] for s in syms}
    errs = check_new_bars(state, new, divs)
    if errs:
        fail("bad price rows:\n  " + "\n  ".join(errs))
    rows = []
    for i, d in enumerate(dates):
        bar = {s: new[s][i] for s in syms}
        for k, st in state["strats"].items():
            for s in syms:
                dv = divs.get((s, d))
                if dv and st["sh"][s] > 0:
                    st["cash"] += st["sh"][s] * dv
                    st["divs"] += st["sh"][s] * dv
            if st["pending"] and d >= st["pending"]["decided"]:
                fills = []
                execute(st, st["pending"]["w"], {s: bar[s]["open"] for s in syms}, fills)
                st["last_exec"] = {"date": d, "decided": st["pending"]["decided"], "fills": fills}
                state.setdefault("_out", {"nav": []}).setdefault("fills", []).extend(
                    {"date": d, "strategy": k, "decided": st["pending"]["decided"], **f} for f in fills)
                st["pending"] = None
        for s in syms:
            state["closes"][s] = (state["closes"][s] + [[d, bar[s]["close"]]])[-KEEP:]
        cpx = {s: bar[s]["close"] for s in syms}
        row = {"id": d, "date": d, **{f"close_{s}": cpx[s] for s in syms}}
        m = sma(state, "0050")
        row["sma60_0050"] = round(m, 2) if m else None
        for k, st in state["strats"].items():
            row[k] = round(nav(st, cpx), 2)
        rows.append(row)
        state["last_date"] = d
    state.setdefault("_out", {"nav": []})["nav"] += rows
    return dates


def sma(state, s, n=SMA_N):
    c = [x[1] for x in state["closes"].get(s, [])]
    return sum(c[-n:]) / n if len(c) >= n else None


def vol20(state, s):
    c = [x[1] for x in state["closes"].get(s, [])][-21:]
    if len(c) < 21:
        return None
    r = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
    m = sum(r) / len(r)
    return round(math.sqrt(sum((x - m) ** 2 for x in r) / len(r)) * math.sqrt(250) * 100, 1)


def intel_weight(intel):
    c = (intel["taiwan"] + intel["economy"] + intel["semiconductors"]) / 3.0
    w = 1.0 if c <= 5 else 0.75 if c <= 6 else 0.5 if c <= 7 else 0.25 if c <= 8 else 0.0
    return c, w


def decide(state, decided, intel=None, claude=None):
    syms, cpx, out = state["syms"], last_px(state), []
    state["n"] = state.get("n", 0) + 1
    for k, st in state["strats"].items():
        w_now, v = weights(st, cpx)
        target, why, inputs = None, "", {}
        if k == "bh":
            if state["bh_started"]:
                continue
            target, why = {"0050": 1.0}, "首日全額買進 0050，之後只持有、不再交易（比較基準）"
            state["bh_started"] = True
        elif k == "trend":
            m = sma(state, "0050")
            if m is None:
                why = "收盤價不足 60 日，維持原部位"
            else:
                c = cpx["0050"]
                target = {"0050": 1.0 if c > m else 0.0}
                why = f"0050 收盤 {c:.2f} {'高於' if c > m else '不高於'} 60 日均線 {m:.2f} → {'持有' if c > m else '空手'}"
                inputs = {"close": c, "sma60": round(m, 2)}
        elif k == "intel":
            if not intel:
                why = "沒有今天的情報簡報，維持原部位"
            else:
                c, w = intel_weight(intel)
                target = {"0050": w}
                why = (f"情報風險：台灣 {intel['taiwan']}、經濟 {intel['economy']}、半導體 {intel['semiconductors']}，"
                       f"平均 {c:.2f} → 0050 目標 {pct(w)}")
                inputs = dict(intel)
        elif k == "claude":
            if not claude:
                why = "今天沒有新判斷，維持原部位"
            else:
                target = {}
                for s in syms:
                    x = round(float(claude["w"].get(s, 0.0)) * 10) / 10.0
                    if not 0 <= x <= 1:
                        fail(f"claude weight out of range: {s}={x}")
                    target[s] = x
                if sum(target.values()) > 1.0 + 1e-9:
                    fail("claude weights add up to more than 100%")
                why, inputs = claude["why"].strip(), claude.get("inputs", {})
        action = "hold"
        if target is not None:
            if any(abs(target.get(s, 0.0) - w_now[s]) >= STEP - 1e-9 for s in syms):
                st["pending"] = {"w": target, "decided": decided}
                action = "rebalance"
            else:
                st["pending"] = None
        shown = target if target is not None else w_now
        out.append({"id": f"{decided}-{k}-{state['n']}", "date": decided, "strategy": k, "name": NAMES.get(k, k),
                    "w_0050": round(shown.get("0050", 0.0) * 100, 1), "w_2330": round(shown.get("2330", 0.0) * 100, 1),
                    "w_cash": round((1 - sum(shown.get(s, 0.0) for s in syms)) * 100, 1), "action": action,
                    "reason": why, "inputs": canon(inputs) if inputs else "", "as_of": state["last_date"]})
    return out


def holdings(state):
    cpx, rows = last_px(state), []
    for k, st in state["strats"].items():
        w, v = weights(st, cpx)
        p = st["pending"]
        rows.append({"id": k, "strategy": k, "name": NAMES.get(k, k), "as_of": state["last_date"],
                     "nav": round(v), "ret_pct": round((v / CAPITAL - 1) * 100, 2), "cash": round(st["cash"]),
                     "sh_0050": st["sh"].get("0050", 0), "sh_2330": st["sh"].get("2330", 0),
                     "w_0050": round(w.get("0050", 0.0) * 100, 1), "w_2330": round(w.get("2330", 0.0) * 100, 1),
                     "w_cash": round((1 - sum(w.values())) * 100, 1), "fees": round(st["fees"]),
                     "divs": round(st["divs"]), "trades": st["trades"],
                     "pending": ("、".join(f"{s} {pct(x)}" for s, x in p["w"].items() if x > 0) or "全部現金") if p else ""})
    return rows


def summary(state):
    return {"last_date": state["last_date"], "close": last_px(state),
            "sma60_0050": round(sma(state, "0050") or 0, 2), "sma20_0050": round(sma(state, "0050", 20) or 0, 2),
            "sma20_2330": round(sma(state, "2330", 20) or 0, 2),
            "vol20_0050_ann_pct": vol20(state, "0050"), "vol20_2330_ann_pct": vol20(state, "2330"),
            "recent": {s: state["closes"][s][-10:] for s in state["syms"]}, "strategies": holdings(state),
            "last_exec": {k: st["last_exec"] for k, st in state["strats"].items()}}


def save(state, path):
    with open(path, "w") as f:
        json.dump(state, f, ensure_ascii=False, sort_keys=True, indent=1)


def run_backtest(bars, divs, start, out_path):
    st = new_state(["bh", "trend"], ["0050"])
    st["closes"]["0050"] = [[b["date"], b["close"]] for b in bars["0050"] if b["date"] <= start][-KEEP:]
    st["last_date"] = st["start"] = start
    decide(st, start)
    out = []
    for b in [b for b in bars["0050"] if b["date"] > start]:
        advance(st, {"0050": [b]}, divs)
        row = st["_out"]["nav"][-1]
        out.append({"date": b["date"], "bh": row["bh"], "trend": row["trend"], "close_0050": b["close"],
                    "sma60": round(sma(st, "0050"), 2), "trend_in": 1 if st["strats"]["trend"]["sh"]["0050"] else 0,
                    "bh_costs": round(st["strats"]["bh"]["fees"], 2), "trend_costs": round(st["strats"]["trend"]["fees"], 2),
                    "bh_trades": st["strats"]["bh"]["trades"], "trend_trades": st["strats"]["trend"]["trades"]})
        decide(st, b["date"])
    with open(out_path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader()
        w.writerows(out)
    res = {"from": out[0]["date"], "to": out[-1]["date"], "days": len(out)}
    for k in ("bh", "trend"):
        peak, mdd = CAPITAL, 0.0
        for r in out:
            peak = max(peak, r[k])
            mdd = min(mdd, r[k] / peak - 1)
        s = st["strats"][k]
        res[k] = {"end_nav": out[-1][k], "ret": round(out[-1][k] / CAPITAL - 1, 4), "max_drawdown": round(mdd, 4),
                  "trades": s["trades"], "costs": round(s["fees"], 2), "divs": round(s["divs"], 2)}
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["backtest"])
    for opt in ("--bars", "--divs", "--start", "--out"):
        ap.add_argument(opt)
    a = ap.parse_args()
    print(json.dumps(run_backtest(load_bars(a.bars), load_divs(a.divs), a.start, a.out), ensure_ascii=False))


if __name__ == "__main__":
    main()
