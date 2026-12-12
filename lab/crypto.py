"""Crypto track: BTC and ETH in Taiwan dollars, five strategies, all money virtual.

Run every 15 minutes from the repo root (GitHub Actions does this):
  python lab/crypto.py init --start 2026-12-12T18:00:00+08:00   # once
  python lab/crypto.py run

Clock and fills
- A crypto "day" closes at 00:00 UTC (08:00 Taipei). NAV is marked at that close.
- Every order fills at the OPEN of an hourly candle, never at a price known when it was decided:
  the 60-day-average rule (decided at the 08:00 close) fills at 09:00 Taipei;
  Claude's decision (inbox/crypto/DATE.json) fills at the first full hour after it was written.
- Fee: MAX's standard taker fee for ordinary accounts, 0.15% of every buy and sell. No tax.
Prices: MAX exchange (TWD markets); BitoPro is the backup source.

Strategies (rules fixed in advance)
- bh: all BTC at the start, never trades.
- trend: all BTC when the 08:00 close is above its 60-day average, else cash.
- claude: Claude's own BTC/ETH/cash weights from inbox/crypto/DATE.json.
- vote (from the 2026-12-13 close): BTC share = (number of 20/60/120-day averages the close is above) / 3,
  scaled down by 60% / 20-day yearly volatility when that is above 60%.
- tp (from 2026-12-13 09:00): buy all BTC; sell all after an hourly close 10% above the buy price;
  buy back all after an hourly close 10% below the sell price.
"""
import csv
import glob
import json
import math
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
import notify  # noqa: E402
import sources  # noqa: E402

UTC = timezone.utc
TPE = sources.TPE
SYMS = ["BTC", "ETH"]
MAX_MKT = {"BTC": "btctwd", "ETH": "ethtwd"}
BITO_PAIR = {"BTC": "btc_twd", "ETH": "eth_twd"}
CAPITAL = 100000.0
FEE = 0.0015
STEP = 0.10       # weight changes smaller than 10 points are not traded
MIN_TRADE = 100   # NT$; smaller fills are skipped
SMA_N, VOL_N, KEEP = 60, 20, 130
VOTE_N = (20, 60, 120)
VOTE_VOL = 60.0              # the vote strategy scales down when 20-day yearly volatility is above this
TP_UP, TP_DOWN = 0.10, 0.10  # take-profit strategy: sell 10% above the buy, buy back 10% below the sell
ALERT_STEP = 5.0  # alert each time BTC moves another 5% from the last 08:00 close
ORDER = ["claude", "vote", "trend", "tp", "bh"]
NAMES = {"claude": "Claude 判斷", "vote": "三均線投票（研究版）", "trend": "BTC 60 日均線",
         "tp": "漲 10% 賣、跌 10% 買", "bh": "BTC 買進持有"}
DIR = "data/crypto"
STATE = f"{DIR}/state.json"
ALERTS = f"{DIR}/alerts.json"
BOOKS = "docs/data/crypto.json"
LIVE = "docs/data/crypto_live.json"
FIELDS = {
    "nav": ["date", "t", "close_BTC", "close_ETH", "sma60_BTC", "claude", "vote", "trend", "tp", "bh"],
    "trades": ["time", "strategy", "side", "symbol", "qty", "price", "amount", "cost", "decided"],
    "decisions": ["time", "strategy", "w_BTC", "w_ETH", "w_cash", "action", "fill_at", "reason", "inputs"],
}


# ---------- time ----------
def now_utc():
    return datetime.now(UTC).replace(microsecond=0)


def hfloor(t):
    return t.replace(minute=0, second=0, microsecond=0)


def hceil(t):
    f = hfloor(t)
    return f if f == t else f + timedelta(hours=1)


def iso(t):
    return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse(s):
    t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if t.tzinfo is None:
        raise ValueError(f"no time zone in {s}")
    return t.astimezone(UTC)


def tpe(t):
    return t.astimezone(TPE).strftime("%Y-%m-%d %H:%M")


def close_time(d):
    """The moment UTC day d closes (= 08:00 Taipei the next calendar day)."""
    return datetime(d.year, d.month, d.day, tzinfo=UTC) + timedelta(days=1)


def label(d):
    return (d + timedelta(days=1)).isoformat()


# ---------- prices ----------
def _ts(x):
    x = int(float(x))
    return datetime.fromtimestamp(x // 1000 if x > 10**11 else x, UTC)


def max_hours(sym, start, end):
    out, t = {}, start
    while t < end:
        rows = sources.get_json(f"https://max-api.maicoin.com/api/v2/k?market={MAX_MKT[sym]}"
                                f"&period=60&limit=1000&timestamp={int(t.timestamp())}")
        if isinstance(rows, dict):
            rows = rows.get("data") or []
        if not rows:
            break
        for r in rows:
            h = _ts(r[0])
            if start <= h < end:
                out[h] = tuple(float(v) for v in r[1:5])
        nxt = max(_ts(r[0]) for r in rows) + timedelta(hours=1)
        if nxt <= t or len(rows) < 1000:
            break
        t = nxt
    return out


def bito_hours(sym, start, end):
    out, t = {}, start
    while t < end:
        t2 = min(end, t + timedelta(hours=800))
        d = sources.get_json(f"https://api.bitopro.com/v3/trading-history/{BITO_PAIR[sym]}"
                             f"?resolution=1h&from={int(t.timestamp())}&to={int(t2.timestamp())}")
        for r in d.get("data", []) if isinstance(d, dict) else d:
            h = _ts(r["timestamp"])
            if start <= h < end:
                out[h] = (float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
        t = t2
    return out


def problems(sym, rows):
    bad, prev = [], None
    for h in sorted(rows):
        o, hi, lo, c = rows[h]
        if min(o, hi, lo, c) <= 0 or hi < max(o, c) * 0.9999 or lo > min(o, c) * 1.0001:
            bad.append(f"{sym} {iso(h)} OHLC {rows[h]}")
        if prev and abs(c / prev - 1) > 0.30:
            bad.append(f"{sym} {iso(h)} moved {c / prev - 1:+.0%} in one hour")
        prev = c
    return bad


def hours(start, end):
    """Hourly candles for every symbol from the first source that answers with sane data."""
    errors = []
    for name, fn in (("MAX", max_hours), ("BitoPro", bito_hours)):
        try:
            data = {s: fn(s, start, end) for s in SYMS}
        except Exception as e:  # blocked, down, or changed format
            errors.append(f"{name}: {e}")
            continue
        if end - start >= timedelta(hours=3) and not all(data[s] for s in SYMS):
            errors.append(f"{name}: no candles")
            continue
        bad = [b for s in SYMS for b in problems(s, data[s])]
        if bad:
            errors.append(f"{name}: " + "; ".join(bad[:3]))
            continue
        return data, name
    raise SystemExit("no usable crypto prices, not updating: " + " | ".join(errors))


def last_prices():
    def max_last(s):
        return float(sources.get_json(f"https://max-api.maicoin.com/api/v2/tickers/{MAX_MKT[s]}")["last"])

    def bito_last(s):
        d = sources.get_json(f"https://api.bitopro.com/v3/tickers/{BITO_PAIR[s]}")
        d = d.get("data", d)
        return float((d[0] if isinstance(d, list) else d)["lastPrice"])

    for name, fn in (("MAX", max_last), ("BitoPro", bito_last)):
        try:
            return {s: fn(s) for s in SYMS}, name
        except Exception as e:
            print(f"{name} ticker failed: {e}")
    return None, None


def price_at_open(data, s, h):
    if h in data[s]:
        return data[s][h][0]
    before = [x for x in data[s] if x < h]
    if not before:
        raise SystemExit(f"no {s} price for the {iso(h)} open")
    return data[s][max(before)][3]


def day_close(data, s, d):
    t0 = datetime(d.year, d.month, d.day, tzinfo=UTC)
    inside = [x for x in data[s] if t0 <= x < t0 + timedelta(days=1)]
    if not inside:
        raise SystemExit(f"no {s} candles for UTC day {d}")
    return data[s][max(inside)][3]


# ---------- books ----------
def floor8(x):
    return math.floor(x * 1e8) / 1e8


def value(st, px):
    return st["cash"] + sum(st["units"][s] * px[s] for s in SYMS)


def weights(st, px):
    v = value(st, px)
    return {s: (st["units"][s] * px[s] / v if v > 0 else 0.0) for s in SYMS}, v


def sma(vals, n):
    return sum(vals[-n:]) / n if len(vals) >= n else None


def vol(vals, n=VOL_N):
    if len(vals) < n + 1:
        return None
    r = [math.log(vals[i] / vals[i - 1]) for i in range(len(vals) - n, len(vals))]
    m = sum(r) / n
    return math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1)) * math.sqrt(365) * 100


def closes(state, s):
    return [c for _, c in state["closes"][s]]


def last_close(state):
    return {s: state["closes"][s][-1][1] for s in SYMS}


def market(state):
    b = closes(state, "BTC")
    m = {"closes": {s: state["closes"][s][-61:] for s in SYMS}}
    for name, v in (("sma20_BTC", sma(b, 20)), ("sma60_BTC", sma(b, SMA_N)), ("sma120_BTC", sma(b, 120)),
                    ("vol20_BTC", vol(b)), ("vol20_ETH", vol(closes(state, "ETH")))):
        m[name] = round(v, 2) if v is not None else None
    return m


def wtext(w):
    return "、".join(f"{s} {w[s] * 100:.0f}%" for s in SYMS if w.get(s, 0) > 0) or "全部現金"


def order(state, k, w, decided, fill_at, why, inputs, px, log, always_log=False):
    """Set a target for strategy k, or hold if nothing moves by STEP."""
    st = state["strats"][k]
    w = {s: round(float(w.get(s, 0.0)), 4) for s in SYMS}
    if any(v < 0 for v in w.values()) or sum(w.values()) > 1.0001:
        raise ValueError(f"bad weights for {k}: {w}")
    now_w, _ = weights(st, px)
    move = max(abs(w[s] - now_w[s]) for s in SYMS)
    action = "rebalance" if move >= STEP - 1e-9 else "hold"
    st["pending"] = {"w": w, "fill_at": iso(fill_at), "decided": iso(decided)} if action == "rebalance" else None
    if action == "rebalance" or always_log:
        log["decisions"].append({
            "time": tpe(decided), "strategy": k, "w_BTC": round(w["BTC"] * 100, 1), "w_ETH": round(w["ETH"] * 100, 1),
            "w_cash": round((1 - sum(w.values())) * 100, 1), "action": action,
            "fill_at": tpe(fill_at) if action == "rebalance" else "", "reason": why,
            "inputs": json.dumps(inputs, ensure_ascii=False)})


def execute(state, k, px, when, log):
    st = state["strats"][k]
    p, st["pending"] = st["pending"], None
    v = value(st, px)
    for side in ("sell", "buy"):
        for s in SYMS:
            target, have = p["w"].get(s, 0.0) * v, st["units"][s] * px[s]
            if side == "sell" and have > target + MIN_TRADE:
                q = st["units"][s] if p["w"].get(s, 0.0) <= 0 else floor8((have - target) / px[s])
                amt = q * px[s]
                st["units"][s] = round(st["units"][s] - q, 8)
                st["cash"] += amt * (1 - FEE)
            elif side == "buy" and target > have + MIN_TRADE:
                q = floor8(min(target - have, st["cash"]) / (px[s] * (1 + FEE)))
                amt = q * px[s]
                if amt < MIN_TRADE:
                    continue
                st["units"][s] = round(st["units"][s] + q, 8)
                st["cash"] -= amt * (1 + FEE)
            else:
                continue
            cost = amt * FEE
            st["fees"] += cost
            st["trades"] += 1
            log["trades"].append({"time": tpe(when), "strategy": k, "side": side, "symbol": s, "qty": f"{q:.8f}",
                                  "price": px[s], "amount": round(amt, 2), "cost": round(cost, 2),
                                  "decided": tpe(parse(p["decided"]))})
    st["cash"] = round(st["cash"], 4)


def trend_rule(state, d, log):
    b = closes(state, "BTC")
    m, c = sma(b, SMA_N), b[-1]
    if m is None:
        return
    when = close_time(d)
    order(state, "trend", {"BTC": 1.0 if c > m else 0.0}, when, when + timedelta(hours=1),
          f"BTC 收盤 {c:,.0f} {'高於' if c > m else '不高於'} 60 日均線 {m:,.0f} → {'持有' if c > m else '空手'}",
          {"close": c, "sma60": round(m)}, last_close(state), log)


def vote_target(state):
    b = closes(state, "BTC")
    ms = [sma(b, n) for n in VOTE_N]
    v = vol(b)
    if any(m is None for m in ms) or v is None:
        return None
    c = b[-1]
    up = sum(c > m for m in ms)
    size = min(1.0, VOTE_VOL / v)
    w = round(up / len(ms) * size, 2)
    why = (f"BTC 收盤 {c:,.0f} 站上 {up}/3 條均線（20 日 {ms[0]:,.0f}、60 日 {ms[1]:,.0f}、120 日 {ms[2]:,.0f}），"
           f"近 20 日年化波動 {v:.0f}% → {up}/3 × {size:.0%} = BTC {w:.0%}")
    return w, why, {"close": c, "sma20": round(ms[0]), "sma60": round(ms[1]), "sma120": round(ms[2]), "vol20": round(v, 1)}


def vote_rule(state, d, log):
    if "vote" not in state["strats"]:
        return
    t = vote_target(state)
    if t is None:
        return
    when = close_time(d)
    first = not state.get("vote_started")
    order(state, "vote", {"BTC": t[0]}, when, when + timedelta(hours=1), t[1], t[2], last_close(state), log, always_log=first)
    state["vote_started"] = True


def tp_check(state, data, h, log):
    """Take-profit strategy: the hourly candle starting at h has just closed."""
    tp = state["tp"]
    tp["checked"] = iso(h)
    st = state["strats"]["tp"]
    if st["pending"] or tp.get("ref") is None or h not in data["BTC"]:
        return
    c = data["BTC"][h][3]
    px = {s: (data[s][h][3] if h in data[s] else last_close(state)[s]) for s in SYMS}
    when = h + timedelta(hours=1)
    if tp["holding"] and c >= tp["ref"] * (1 + TP_UP):
        order(state, "tp", {"BTC": 0.0}, when, when, f"BTC {c:,.0f} 比買進價 {tp['ref']:,.0f} 漲了 {c / tp['ref'] - 1:.1%} → 全部賣出",
              {"close": c, "ref": tp["ref"]}, px, log)
    elif not tp["holding"] and c <= tp["ref"] * (1 - TP_DOWN):
        order(state, "tp", {"BTC": 1.0}, when, when, f"BTC {c:,.0f} 比賣出價 {tp['ref']:,.0f} 跌了 {1 - c / tp['ref']:.1%} → 全部買回",
              {"close": c, "ref": tp["ref"]}, px, log)


def close_day(state, data, d, log):
    for s in SYMS:
        state["closes"][s] = (state["closes"][s] + [[label(d), day_close(data, s, d)]])[-KEEP:]
    px = last_close(state)
    b = closes(state, "BTC")
    row = {"date": label(d), "t": iso(close_time(d)), "close_BTC": px["BTC"], "close_ETH": px["ETH"],
           "sma60_BTC": round(sma(b, SMA_N), 2) if sma(b, SMA_N) else ""}
    for k in ORDER:
        row[k] = round(value(state["strats"][k], px), 2)
    log["nav"].append(row)
    state["last_close"] = d.isoformat()
    state["last_event"] = iso(close_time(d))
    trend_rule(state, d, log)
    vote_rule(state, d, log)


def read_inbox(state):
    done, out = set(state.get("inbox_done", [])), []
    for path in sorted(glob.glob("inbox/crypto/*.json")):
        name = os.path.basename(path)[:-5]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name) or name in done:
            continue
        try:
            out.append((name, json.load(open(path))))
        except ValueError as err:
            print(f"skip {path}: {err}")
    return out


def apply_inbox(state, now, px, log):
    for name, e in read_inbox(state):
        try:
            decided = parse(e["decided_at"])
        except (KeyError, ValueError):
            decided = now
        decided = min(decided, now)
        fill_at = max(hceil(decided), parse(state["start"]))
        if fill_at <= parse(state["last_event"]):  # arrived after the books moved past that hour
            fill_at = max(hceil(now), parse(state["start"]))
        order(state, "claude", e.get("w", {}), decided, fill_at, str(e.get("why", "")), e.get("inputs", {}),
              px, log, always_log=True)
        state["inbox_done"] = sorted(set(state.get("inbox_done", [])) | {name})[-60:]


def advance(state, data, now, log):
    """Daily closes, hourly take-profit checks and fills, in time order, up to now."""
    while True:
        events = []
        d = date.fromisoformat(state["last_close"]) + timedelta(days=1)
        if close_time(d) <= now:
            events.append((close_time(d), 0, "close"))
        if "tp" in state:
            h = parse(state["tp"]["checked"]) + timedelta(hours=1)
            if h + timedelta(hours=1) <= now:
                events.append((h + timedelta(hours=1), 1, "check"))
        pend = [parse(st["pending"]["fill_at"]) for st in state["strats"].values() if st["pending"]]
        if pend and min(pend) <= hfloor(now):
            events.append((min(pend), 2, "fill"))
        if not events:
            return
        t, _, kind = min(events)
        if kind == "close":
            close_day(state, data, d, log)
        elif kind == "check":
            tp_check(state, data, t - timedelta(hours=1), log)
        else:
            px = {s: price_at_open(data, s, t) for s in SYMS}
            for k in ORDER:
                p = state["strats"][k]["pending"]
                if p and parse(p["fill_at"]) == t:
                    execute(state, k, px, t, log)
                    if k == "tp":
                        state["tp"]["ref"] = px["BTC"]
                        state["tp"]["holding"] = state["strats"]["tp"]["units"]["BTC"] > 0
            state["last_event"] = iso(t)


def backfill(state):
    """Fetch older daily closes until the books hold KEEP days."""
    need = date.fromisoformat(state["last_close"]) - timedelta(days=KEEP - 1)
    have = date.fromisoformat(state["closes"]["BTC"][0][0]) - timedelta(days=1)
    if have <= need:
        return
    t0 = datetime(need.year, need.month, need.day, tzinfo=UTC)
    data, src = hours(t0 - timedelta(hours=2), datetime(have.year, have.month, have.day, tzinfo=UTC))
    older = {s: [] for s in SYMS}
    d = need
    while d < have:
        for s in SYMS:
            older[s].append([label(d), day_close(data, s, d)])
        d += timedelta(days=1)
    for s in SYMS:
        state["closes"][s] = older[s] + state["closes"][s]
    print(f"backfilled {len(older['BTC'])} older daily closes from {src}")


def upgrade_nav():
    path = f"{DIR}/nav.csv"
    if not os.path.exists(path):
        return
    with open(path, newline="") as f:
        r = csv.DictReader(f)
        header, rows = r.fieldnames, list(r)
    if header == FIELDS["nav"]:
        return
    for row in rows:
        for k in ORDER:
            row[k] = row.get(k) or CAPITAL
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS["nav"], extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def migrate(state, now, log):
    """Add strategies introduced after the start. They begin with the next 08:00 close."""
    if "vote" in state["strats"] and "tp" in state:
        return
    backfill(state)
    for k in ("vote", "tp"):
        state["strats"].setdefault(k, {"cash": CAPITAL, "units": {s: 0.0 for s in SYMS}, "pending": None, "fees": 0.0, "trades": 0})
    begin = close_time(date.fromisoformat(state["last_close"]) + timedelta(days=1)) + timedelta(hours=1)
    state["tp"] = {"ref": None, "holding": False, "checked": iso(hfloor(now) - timedelta(hours=1))}
    order(state, "tp", {"BTC": 1.0}, now, begin, "開始時全額買進 BTC；之後收盤比買進價漲 10% 就全部賣出，比賣出價跌 10% 再全部買回",
          {}, last_close(state), log, always_log=True)
    upgrade_nav()
    print(f"added vote and tp; they start at {tpe(begin)}")


# ---------- files ----------
def load_state():
    with open(STATE) as f:
        return json.load(f)


def save_state(state):
    os.makedirs(DIR, exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(state, f, ensure_ascii=False, sort_keys=True, indent=1)
        f.write("\n")


def read_csv(name):
    path = f"{DIR}/{name}.csv"
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def append_csv(name, rows):
    if not rows:
        return
    path = f"{DIR}/{name}.csv"
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS[name], extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")


def nums(r, keys):
    out = dict(r)
    for k in keys:
        try:
            out[k] = float(out[k])
        except (TypeError, ValueError, KeyError):
            pass
    return out


def build_books(state):
    px = last_close(state)
    hold = []
    for k in ORDER:
        st = state["strats"][k]
        w, v = weights(st, px)
        p = st["pending"]
        hold.append({"id": k, "name": NAMES[k], "nav": round(v, 2), "ret_pct": round((v / CAPITAL - 1) * 100, 2),
                     **{f"w_{s}": round(w[s] * 100, 1) for s in SYMS}, "w_cash": round((1 - sum(w.values())) * 100, 1),
                     "cash": round(st["cash"], 2),
                     **{f"units_{s}": st["units"][s] for s in SYMS},
                     "fees": round(st["fees"], 2), "trades": st["trades"],
                     "pending": f"{wtext(p['w'])}（{tpe(parse(p['fill_at']))} 開盤）" if p else ""})
    rank = {k: i for i, k in enumerate(ORDER)}
    dec = sorted(read_csv("decisions"), key=lambda r: (r["time"], -rank.get(r["strategy"], 9)), reverse=True)
    write_json(BOOKS, {
        "start": tpe(parse(state["start"])), "capital": CAPITAL, "fee": FEE, "books_date": state["closes"]["BTC"][-1][0],
        "order": ORDER, "names": NAMES, "market": market(state), "holdings": hold,
        "nav": [nums(r, FIELDS["nav"][2:]) for r in read_csv("nav")],
        "trades": [nums(r, ["qty", "price", "amount", "cost"]) for r in read_csv("trades")][::-1][:200],
        "decisions": [nums(r, ["w_BTC", "w_ETH", "w_cash"]) for r in dec][:120],
    })


# ---------- reports ----------
def money(x):
    return f"{x:+,.0f}" if round(x) else "0"


def pct(x):
    return f"{x:+.2f}%"


def report(state, before_nav, log):
    row = log["nav"][-1]
    prev = before_nav
    lines = [f"### {row['date']} 08:00 結算（模擬，不是投資建議）", ""]
    lines.append("｜".join(f"{s} NT${row[f'close_{s}']:,.0f}（{pct((row[f'close_{s}'] / prev[f'close_{s}'] - 1) * 100)}）"
                          for s in SYMS))
    lines += ["", "| 策略 | 淨值 | 過去 24 小時 | 從開始起算 |", "|---|---:|---:|---:|"]
    for k in ORDER:
        v, p = row[k], prev[k]
        lines.append(f"| {NAMES[k]} | {v:,.0f} | {money(v - p)}（{pct((v / p - 1) * 100)}） | {pct((v / CAPITAL - 1) * 100)} |")
    if len(log["nav"]) > 1:
        lines += ["", f"（這次一起補算了 {len(log['nav'])} 天）"]
    if log["trades"]:
        lines += ["", "**模擬成交**（整點開盤價）"]
        for t in log["trades"]:
            lines.append(f"- {t['time']} {NAMES[t['strategy']]}：{'買進' if t['side'] == 'buy' else '賣出'} {t['symbol']} "
                         f"{float(t['qty']):.6f} 顆 @ {t['price']:,.0f}，金額 {t['amount']:,.0f}，手續費 {t['cost']:,.0f} 元")
    pend = [(k, state["strats"][k]["pending"]) for k in ORDER if state["strats"][k]["pending"]]
    if pend:
        lines += ["", "**接下來要調整**"]
        lines += [f"- {NAMES[k]} → {wtext(p['w'])}（{tpe(parse(p['fill_at']))} 開盤成交）" for k, p in pend]
    notify.post("crypto", "\n".join(lines))


def live_view(state, px, src, now):
    base = last_close(state)
    nav_rows = read_csv("nav")
    last_nav = nums(nav_rows[-1], ORDER) if nav_rows else {k: CAPITAL for k in ORDER}
    rows = []
    for k in ORDER:
        st = state["strats"][k]
        w, v = weights(st, px)
        p0 = last_nav[k]
        rows.append({"id": k, "name": NAMES[k], "nav": round(v, 2), "day_pnl": round(v - p0, 2),
                     "day_pct": round((v / p0 - 1) * 100, 2), "total_pct": round((v / CAPITAL - 1) * 100, 2),
                     **{f"w_{s}": round(w[s] * 100, 1) for s in SYMS},
                     "w_cash": round((1 - sum(w.values())) * 100, 1)})
    return {"updated": now.astimezone(TPE).isoformat(timespec="seconds"), "time": tpe(now), "source": src,
            "books_date": state["closes"]["BTC"][-1][0],
            "prices": {s: {"last": px[s], "close": base[s], "chg_pct": round((px[s] / base[s] - 1) * 100, 2)} for s in SYMS},
            "strategies": rows}


def maybe_alert(live, now):
    hour = now.astimezone(TPE).hour
    q = live["prices"]["BTC"]["chg_pct"]
    level = int(abs(q) // ALERT_STEP) * ALERT_STEP
    if not 8 <= hour < 23 or level < ALERT_STEP:
        return
    signed = level if q > 0 else -level
    try:
        sent = json.load(open(ALERTS))
    except (OSError, ValueError):
        sent = {}
    key = live["books_date"]
    if signed in sent.get(key, []):
        return
    lines = [f"### {live['time']} BTC 從今天 08:00 起{'上漲' if q > 0 else '下跌'}超過 {level:.0f}%（模擬）", "",
             "｜".join(f"{s} NT${live['prices'][s]['last']:,.0f}（{pct(live['prices'][s]['chg_pct'])}）" for s in SYMS), "",
             "| 策略 | 即時淨值 | 今天 08:00 起 | 從開始起算 |", "|---|---:|---:|---:|"]
    for r in live["strategies"]:
        lines.append(f"| {r['name']} | {r['nav']:,.0f} | {money(r['day_pnl'])}（{pct(r['day_pct'])}） | {pct(r['total_pct'])} |")
    lines += ["", "虛擬貨幣的即時價格每 15 分鐘更新一次，每天 08:00 的結算才是正式數字。"]
    if notify.post("alerts", "\n".join(lines)):
        sent = {k: v for k, v in sent.items() if k >= key}
        sent[key] = sent.get(key, []) + [signed]
        write_json(ALERTS, sent)


# ---------- entry points ----------
def init(start_text, now=None, data=None):
    if os.path.exists(STATE):
        raise SystemExit("already started")
    now = now or now_utc()
    start = parse(start_text)
    if start != hfloor(start) or start < hceil(now):
        raise SystemExit(f"start must be a future full hour, got {start_text}")
    last_day = (now - timedelta(days=1)).date()  # last UTC day that has closed
    first_day = last_day - timedelta(days=KEEP - 1)
    if data is None:
        data, src = hours(datetime(first_day.year, first_day.month, first_day.day, tzinfo=UTC) - timedelta(hours=2),
                          hfloor(now) + timedelta(hours=1))
        print(f"history from {src}")
    state = {"version": 1, "start": iso(start), "capital": CAPITAL, "fee": FEE, "syms": SYMS,
             "closes": {s: [] for s in SYMS}, "inbox_done": [],
             "strats": {k: {"cash": CAPITAL, "units": {s: 0.0 for s in SYMS}, "pending": None, "fees": 0.0, "trades": 0}
                        for k in ORDER}}
    d = first_day
    while d <= last_day:
        for s in SYMS:
            state["closes"][s].append([label(d), day_close(data, s, d)])
        d += timedelta(days=1)
    state["last_close"] = last_day.isoformat()
    state["last_event"] = iso(close_time(last_day))
    log = {"decisions": [], "trades": [], "nav": []}
    px = last_close(state)
    order(state, "bh", {"BTC": 1.0}, now, start, "開始時全額買進 BTC，之後只持有、不再交易（比較基準）", {}, px, log)
    state["tp"] = {"ref": None, "holding": False, "checked": iso(hfloor(now))}
    order(state, "tp", {"BTC": 1.0}, now, start, "開始時全額買進 BTC；之後收盤比買進價漲 10% 就全部賣出，比賣出價跌 10% 再全部買回",
          {}, px, log, always_log=True)
    vt = vote_target(state)
    if vt:
        order(state, "vote", {"BTC": vt[0]}, now, start, vt[1], vt[2], px, log, always_log=True)
        state["vote_started"] = True
    b = closes(state, "BTC")
    m = sma(b, SMA_N)
    order(state, "trend", {"BTC": 1.0 if b[-1] > m else 0.0}, now, start,
          f"BTC 收盤 {b[-1]:,.0f} {'高於' if b[-1] > m else '不高於'} 60 日均線 {m:,.0f} → {'持有' if b[-1] > m else '空手'}",
          {"close": b[-1], "sma60": round(m)}, px, log, always_log=True)
    log["nav"].append({"date": now.astimezone(TPE).date().isoformat(), "t": iso(start), "close_BTC": px["BTC"],
                       "close_ETH": px["ETH"], "sma60_BTC": round(m, 2), **{k: CAPITAL for k in ORDER}})
    save_state(state)
    for name in ("nav", "decisions"):
        append_csv(name, log[name])
    build_books(state)
    print(json.dumps({"start": tpe(start), "last_close": state["last_close"], "market": market(state)}, ensure_ascii=False))


def run(now=None, data=None, live_px=None, notify_on=True):
    now = now or now_utc()
    state = load_state()
    log = {"decisions": [], "trades": [], "nav": []}
    migrate(state, now, log)
    nav_rows = read_csv("nav")
    before = nums(nav_rows[-1], FIELDS["nav"][2:]) if nav_rows else None
    px_now = last_close(state)
    apply_inbox(state, now, px_now, log)
    pend = [parse(st["pending"]["fill_at"]) for st in state["strats"].values() if st["pending"]]
    checks = [parse(state["tp"]["checked"])] if "tp" in state else []
    first = min([close_time(date.fromisoformat(state["last_close"]) + timedelta(days=1)) - timedelta(days=1)] + pend + checks)
    src = "given"
    if data is None:
        data, src = hours(first - timedelta(hours=3), hfloor(now) + timedelta(hours=1))
    advance(state, data, now, log)
    save_state(state)
    for name in ("nav", "trades", "decisions"):
        append_csv(name, log[name])
    build_books(state)
    if live_px is None:
        live_px, lsrc = last_prices()
    else:
        lsrc = "given"
    if live_px is None:  # both tickers down: use the last hourly close
        live_px = {s: data[s][max(data[s])][3] for s in SYMS}
        lsrc = src
    live = live_view(state, live_px, lsrc, now)
    write_json(LIVE, live)
    print(json.dumps({"source": src, "closes": [r["date"] for r in log["nav"]], "trades": len(log["trades"]),
                      "decisions": len(log["decisions"]), "BTC": live_px["BTC"], "chg": live["prices"]["BTC"]["chg_pct"],
                      "navs": {r["id"]: r["nav"] for r in live["strategies"]}}, ensure_ascii=False))
    if notify_on and log["nav"] and before:
        report(state, before, log)
    if notify_on:
        maybe_alert(live, now)
    return state, log, live


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "init":
        notify.setup()
        init(sys.argv[sys.argv.index("--start") + 1])
    else:
        run()
