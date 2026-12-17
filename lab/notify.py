"""Reports as GitHub issue comments. GitHub emails the owner and pushes to the GitHub app.

Needs GITHUB_TOKEN and GITHUB_REPOSITORY (both set inside GitHub Actions).
Without them (local runs) the text is printed instead.
"""
import json
import os
import urllib.request

import engine

CONFIG = "data/config.json"
NAMES = engine.NAMES
ORDER = ["claude", "intel", "trend", "bh"]
ISSUES = {
    "daily": ("📊 每日損益報告", "每個交易日收盤後，GitHub Actions 在這裡留一則四個策略的損益與模擬成交。全部是虛擬資金，不是投資建議。"),
    "crypto": ("₿ 虛擬貨幣每日報告", "每天早上 8 點（UTC 0 點）結算後，在這裡留一則 BTC、ETH 三個策略的損益與模擬成交。全部是虛擬資金，不是投資建議。"),
    "review": ("📝 每日策略檢討", "Claude 每天結算後檢討各策略：表現、有沒有異常、要不要改進。規則型策略不會因為幾週的輸贏而改；真的有理由改時，會在這裡提出、等 Xulux 同意，並用「新增策略」的方式加入，不動正在比賽的策略。"),
    "alerts": ("⚡ 盤中警示", "盤中 0050 漲跌超過 2%、4%、6%… 時，在這裡留一則各策略的即時損益。全部是虛擬資金。"),
}


def api(method, path, body=None):
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}{path}", method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "paper-trading-lab"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode() or "null")


def config():
    try:
        return json.load(open(CONFIG))
    except (OSError, ValueError):
        return {}


def issue_number(kind):
    cfg = config()
    n = cfg.get("issues", {}).get(kind)
    if n:
        return n
    title, body = ISSUES[kind]
    if cfg.get("owner"):
        body += f"\n\n@{cfg['owner']}"
    made = api("POST", "/issues", {"title": title, "body": body})
    if not made:
        return None
    cfg.setdefault("issues", {})[kind] = made["number"]
    with open(CONFIG, "w") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return made["number"]


def post(kind, text):
    owner = config().get("owner") or os.environ.get("GITHUB_REPOSITORY_OWNER", "")
    if owner:
        text += f"\n\n@{owner}"
    try:
        n = issue_number(kind)
        if not n:
            print(f"--- {kind} (not posted: no GitHub token here) ---\n{text}")
            return False
        api("POST", f"/issues/{n}/comments", {"body": text})
    except Exception as err:  # a failed post must not stop the books from being saved
        print(f"could not post {kind}: {err}\n{text}")
        return False
    print(f"posted {kind} report to issue #{n}")
    return True


def setup():
    """Create both report issues on the first run, so GitHub starts notifying the owner."""
    for kind in ISSUES:
        try:
            n = issue_number(kind)
            print(f"{kind} issue: #{n}" if n else f"{kind} issue: no GitHub token here")
        except Exception as err:
            print(f"could not create the {kind} issue: {err}")


def money(x):
    return f"{x:+,.0f}" if x else "0"


def pct(x):
    return f"{x:+.2f}%"


def daily_report(st, before, log):
    nav = log["nav"]
    last = nav[-1]
    prev = {k: before_nav(before, k) for k in ORDER}
    first_nav = {k: prev[k] for k in ORDER}
    lines = [f"### {last['date']} 收盤（模擬，不是投資建議）", ""]
    closes = []
    for s in engine.SYMS:
        c = last[f"close_{s}"]
        p = before["closes"][s][-1][1]
        closes.append(f"{s} 收 {c:,.2f}（{pct((c / p - 1) * 100)}）")
    lines += ["｜".join(closes), "", "| 策略 | 淨值 | 今天 | 從 12/11 起算 |", "|---|---:|---:|---:|"]
    for k in ORDER:
        v = last[k]
        day = v - first_nav[k]
        lines.append(f"| {NAMES[k]} | {v:,.0f} | {money(day)}（{pct(day / first_nav[k] * 100)}） | "
                     f"{pct((v / engine.CAPITAL - 1) * 100)} |")
    if len(nav) > 1:
        lines += ["", f"（這次一起補算了 {len(nav)} 個交易日：{nav[0]['date']} 到 {last['date']}，「今天」是這段期間的合計）"]
    if log["trades"]:
        lines += ["", "**模擬成交**（開盤價成交）"]
        for t in log["trades"]:
            side = "買進" if t["side"] == "buy" else "賣出"
            lines.append(f"- {t['date']} {NAMES[t['strategy']]}：{side} {t['symbol']} {t['qty']:,} 股 @ {t['price']:,.2f}"
                         f"，手續費與稅 {t['cost']:,.0f} 元")
    pend = [(k, s["pending"]) for k, s in st["strats"].items() if s.get("pending")]
    if pend:
        lines += ["", "**下個交易日開盤要調整**"]
        for k, p in sorted(pend, key=lambda x: ORDER.index(x[0])):
            w = "、".join(f"{s} {x * 100:.0f}%" for s, x in p["w"].items() if x > 0) or "全部現金"
            lines.append(f"- {NAMES[k]} → {w}")
    for r in log["decisions"]:
        if r["strategy"] == "claude":
            lines += ["", f"**Claude 今天的判斷**（{r['date']}）：{r['reason']}"]
    post("daily", "\n".join(lines))


def before_nav(before, k):
    st = before["strats"][k]
    px = {s: before["closes"][s][-1][1] for s in before["syms"]}
    return engine.nav(st, px)


def alert(live, level):
    q = live["prices"]["0050"]
    lines = [f"### {live['date']} {live['time']} 0050 {'上漲' if level > 0 else '下跌'}超過 {abs(level)}%（模擬）", "",
             f"0050 {q['last']:,.2f}（{pct(q['chg_pct'])}）｜2330 {live['prices']['2330']['last']:,.2f}"
             f"（{pct(live['prices']['2330']['chg_pct'])}）", "", "| 策略 | 即時淨值 | 今天 | 從 12/11 起算 |", "|---|---:|---:|---:|"]
    for s in live["strategies"]:
        lines.append(f"| {s['name']} | {s['nav']:,.0f} | {money(s['day_pnl'])}（{pct(s['day_pct'])}） | {pct(s['total_pct'])} |")
    lines += ["", "盤中價格每 5 分鐘更新一次，收盤後的每日報告才是正式數字。"]
    return post("alerts", "\n".join(lines))
