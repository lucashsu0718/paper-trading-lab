"""Market data for the lab. Taiwan Stock Exchange first, with fallbacks.

Daily bars:   TWSE STOCK_DAY (one request per symbol per month), fallback FinMind.
Dividends:    TWSE TWT49U for an ex-dividend date, fallback FinMind.
Live quotes:  TWSE MIS (the exchange's own quote API), fallback Yahoo Finance.
Every function returns plain dicts; nothing here touches the portfolio.
"""
import json
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

TPE = timezone(timedelta(hours=8))
UA = {"User-Agent": "Mozilla/5.0 (paper-trading-lab; +https://github.com)", "Accept": "application/json"}
PAUSE = 3.2  # TWSE asks for no more than about 3 requests per 5 seconds


def get_json(url, tries=3, timeout=25):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # network error, block page, bad JSON
            last = e
            time.sleep(PAUSE * (i + 1))
    raise RuntimeError(f"{url}: {last}")


def roc_to_iso(s):
    y, m, d = s.strip().split("/")
    return f"{int(y) + 1911:04d}-{int(m):02d}-{int(d):02d}"


def num(s):
    return float(str(s).replace(",", "").strip())


def twse_month(sym, year, month):
    url = (f"https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY?date={year:04d}{month:02d}01"
           f"&stockNo={sym}&response=json")
    j = get_json(url)
    if j.get("stat") != "OK":
        if "沒有符合條件" in str(j.get("stat", "")):
            return []
        raise RuntimeError(f"TWSE {sym} {year}-{month:02d}: {j.get('stat')}")
    f = j["fields"]
    ix = {k: f.index(k) for k in ("日期", "開盤價", "最高價", "最低價", "收盤價", "漲跌價差")}
    bars = []
    for row in j["data"]:
        try:
            bars.append({"date": roc_to_iso(row[ix["日期"]]), "symbol": sym,
                         "open": num(row[ix["開盤價"]]), "high": num(row[ix["最高價"]]),
                         "low": num(row[ix["最低價"]]), "close": num(row[ix["收盤價"]]),
                         "change": str(row[ix["漲跌價差"]]).replace(",", "").strip()})
        except ValueError:
            continue  # a halted day shows "--"; skip it
    return bars


def finmind_bars(sym, start):
    url = ("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockPrice"
           f"&data_id={sym}&start_date={start}")
    j = get_json(url)
    rows = sorted(j.get("data", []), key=lambda r: r["date"])
    bars = []
    for r in rows:
        bars.append({"date": r["date"], "symbol": sym, "open": float(r["open"]), "high": float(r["max"]),
                     "low": float(r["min"]), "close": float(r["close"]), "change": "FINMIND"})
    return bars


def months_between(first, last):
    y, m = first.year, first.month
    while (y, m) <= (last.year, last.month):
        yield y, m
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)


def daily_bars(syms, after, today):
    """Bars dated after `after` (ISO) through today, for every symbol. Returns (bars, source)."""
    start = date.fromisoformat(after)
    out, source = {}, "TWSE"
    try:
        for s in syms:
            rows = []
            for y, m in months_between(start, today):
                rows += twse_month(s, y, m)
                time.sleep(PAUSE)
            out[s] = [b for b in rows if b["date"] > after]
    except Exception as e:
        print(f"TWSE daily data failed ({e}); trying FinMind")
        source = "FinMind"
        out = {}
        for s in syms:
            out[s] = [b for b in finmind_bars(s, after) if b["date"] > after]
    return out, source


def twse_dividend(sym, iso):
    d = iso.replace("-", "")
    j = get_json(f"https://www.twse.com.tw/rwd/zh/exRight/TWT49U?startDate={d}&endDate={d}&response=json")
    f = j.get("fields", [])
    if not f:
        return None
    ic, iv = f.index("股票代號"), f.index("權值+息值")
    for row in j.get("data", []):
        if str(row[ic]).strip() == sym:
            return round(num(row[iv]), 4)
    return None


def finmind_dividend(sym, iso):
    url = ("https://api.finmindtrade.com/api/v4/data?dataset=TaiwanStockDividendResult"
           f"&data_id={sym}&start_date={iso}&end_date={iso}")
    for r in get_json(url).get("data", []):
        if r.get("date") == iso:
            v = r.get("stock_and_cache_dividend")
            if v is not None:
                return round(float(v), 4)
    return None


def dividend(sym, iso):
    for fn in (twse_dividend, finmind_dividend):
        try:
            v = fn(sym, iso)
            if v:
                return v, fn.__name__
        except Exception as e:
            print(f"{fn.__name__} {sym} {iso}: {e}")
        time.sleep(PAUSE)
    return None, None


def mis_quotes(syms):
    chans = "|".join(f"tse_{s}.tw" for s in syms)
    url = ("https://mis.twse.com.tw/stock/api/getStockInfo.jsp?json=1&delay=0&ex_ch="
           + urllib.parse.quote(chans, safe="|_.") + f"&_={int(time.time() * 1000)}")
    j = get_json(url, tries=2)
    out = {}
    for q in j.get("msgArray", []):
        s = q.get("c")

        def f(k):
            try:
                return float(q.get(k, "-"))
            except (TypeError, ValueError):
                return None

        last = f("z")
        if last is None:  # no trade yet this tick: use the best bid
            try:
                last = float(str(q.get("b", "")).split("_")[0])
            except ValueError:
                last = None
        d = q.get("d", "")
        out[s] = {"last": last, "open": f("o"), "high": f("h"), "low": f("l"), "prev_close": f("y"),
                  "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else None,
                  "time": q.get("t"), "source": "TWSE MIS"}
    return out


def yahoo_quotes(syms):
    out = {}
    for s in syms:
        j = get_json(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}.TW?interval=1m&range=1d", tries=2)
        r = j["chart"]["result"][0]
        meta, q = r["meta"], r["indicators"]["quote"][0]
        opens = [x for x in q.get("open", []) if x is not None]
        t = datetime.fromtimestamp(meta["regularMarketTime"], TPE)
        out[s] = {"last": meta.get("regularMarketPrice"), "open": opens[0] if opens else None,
                  "high": meta.get("regularMarketDayHigh"), "low": meta.get("regularMarketDayLow"),
                  "prev_close": meta.get("chartPreviousClose"), "date": t.date().isoformat(),
                  "time": t.strftime("%H:%M:%S"), "source": "Yahoo Finance"}
    return out


def quotes(syms):
    for fn in (mis_quotes, yahoo_quotes):
        try:
            q = fn(syms)
            if all(q.get(s, {}).get("last") for s in syms):
                return q
            print(f"{fn.__name__}: incomplete {q}")
        except Exception as e:
            print(f"{fn.__name__} failed: {e}")
    return {}
