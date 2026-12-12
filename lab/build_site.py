"""Build docs/data/site.json (everything the web page shows except live prices)."""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import daily  # noqa: E402
import engine  # noqa: E402
import notify  # noqa: E402

OUT = "docs/data/site.json"


def nums(row, keys):
    out = dict(row)
    for k in keys:
        try:
            out[k] = float(row[k]) if row.get(k) not in (None, "") else None
        except ValueError:
            out[k] = None
    return out


def backtest_stats(rows):
    stats = []
    for k in ("trend", "bh"):
        peak, mdd = engine.CAPITAL, 0.0
        for r in rows:
            peak = max(peak, r[k])
            mdd = min(mdd, r[k] / peak - 1)
        last = rows[-1]
        stats.append({"id": k, "name": engine.NAMES[k], "ret_pct": round((last[k] / engine.CAPITAL - 1) * 100, 2),
                      "mdd_pct": round(mdd * 100, 2), "trades": int(last[f"{k}_trades"]), "costs": round(last[f"{k}_costs"])})
    return stats


def build():
    st = daily.load_state()
    nav = [nums(r, ["close_0050", "close_2330", "sma60_0050", "bh", "trend", "intel", "claude"]) for r in daily.read_csv("nav")]
    trades = [nums(r, ["qty", "price", "cost"]) for r in daily.read_csv("trades")][::-1]
    rank = {k: i for i, k in enumerate(notify.ORDER)}
    decisions = [nums(r, ["w_0050", "w_2330", "w_cash"]) for r in daily.read_csv("decisions")]
    decisions = sorted(enumerate(decisions), key=lambda p: (p[1]["date"], -rank.get(p[1]["strategy"], 9), p[0]),
                       reverse=True)
    decisions = [r for _, r in decisions][:80]
    intel = [nums(r, ["taiwan", "economy", "semiconductors", "composite", "target_0050"]) for r in daily.read_csv("intel")]
    bt = [nums(r, ["bh", "trend", "close_0050", "sma60", "trend_in", "bh_costs", "trend_costs", "bh_trades", "trend_trades"])
          for r in daily.read_csv("backtest_2026")]
    site = {
        "generated": daily.now_tpe().isoformat(timespec="seconds"),
        "start": st["start"], "capital": engine.CAPITAL, "books_date": st["last_date"],
        "order": notify.ORDER, "names": engine.NAMES,
        "market": {"closes": {s: st["closes"][s][-61:] for s in st["syms"]},
                   "sma20_0050": engine.sma(st, "0050", 20), "sma60_0050": engine.sma(st, "0050"),
                   "vol20_0050": engine.vol20(st, "0050"), "vol20_2330": engine.vol20(st, "2330")},
        "holdings": engine.holdings(st), "nav": nav, "trades": trades, "decisions": decisions, "intel": intel,
        "backtest": {"rows": [{k: r[k] for k in ("date", "bh", "trend", "close_0050")} for r in bt],
                     "stats": backtest_stats(bt) if bt else []},
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w") as f:
        json.dump(site, f, ensure_ascii=False, separators=(",", ":"))
    print(f"wrote {OUT}: {len(nav)} NAV rows, {len(trades)} trades, {len(decisions)} decisions")


if __name__ == "__main__":
    build()
