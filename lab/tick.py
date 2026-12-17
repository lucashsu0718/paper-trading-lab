"""Decide what this 5-minute tick runs (Taipei time); report failures at most once a day.

cron-job.org starts the 定時更新 workflow every 5 minutes; the workflow runs:
  python lab/tick.py             -> prints daily=, monitor=, crypto= for $GITHUB_OUTPUT
  python lab/tick.py fail NAME   -> one alert per job per day in the 盤中警示 issue
  python lab/tick.py reviews     -> post Claude's new daily reviews (inbox/review/DATE.md) to 每日策略檢討
"""
import csv
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(__file__))
TPE = timezone(timedelta(hours=8))
JOBS = {"daily": "台股收盤更新", "monitor": "台股盤中監控", "crypto": "虛擬貨幣更新"}


def books_date():
    try:
        with open("data/nav.csv", newline="") as f:
            rows = list(csv.DictReader(f))
        return rows[-1]["date"] if rows else ""
    except OSError:
        return ""


def prev_weekday(d):
    d -= timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def plan(now, books=None):
    books = books_date() if books is None else books
    m, weekday, today = now.hour * 60 + now.minute, now.weekday() < 5, now.date()
    return {
        "daily": (weekday and 14 * 60 + 30 <= m < 20 * 60 and books < today.isoformat())  # after the close
                 or (m < 9 * 60 and books < prev_weekday(today).isoformat()),             # morning catch-up
        "monitor": weekday and 9 * 60 <= m < 14 * 60,
        "crypto": os.path.exists("data/crypto/state.json"),
    }


def fail(name, now):
    import notify
    path = "data/failures.json"
    try:
        with open(path) as f:
            seen = json.load(f)
    except (OSError, ValueError):
        seen = {}
    day = now.date().isoformat()
    if seen.get(name) == day:
        return
    text = (f"### ⚠️ {now:%m/%d %H:%M} {JOBS.get(name, name)}失敗\n\n"
            "今天第一次失敗，同一天不再重複通知。5 分鐘後會自動重試，帳本不會因此算錯；"
            "詳細原因在 repo 的 Actions 分頁。")
    if notify.post("alerts", text):
        seen[name] = day
        with open(path, "w") as f:
            json.dump(seen, f, indent=1)


def post_reviews():
    import notify
    done = set(notify.config().get("reviews_posted", []))
    for path in sorted(glob.glob("inbox/review/*.md")):
        name = os.path.basename(path)[:-3]
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", name) or name in done:
            continue
        with open(path) as f:
            text = f.read().strip()
        if not text or not notify.post("review", text):
            continue
        done.add(name)
        cfg = notify.config()  # post() may have just saved a new issue number
        cfg["reviews_posted"] = sorted(done)[-60:]
        with open(notify.CONFIG, "w") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=1)
            f.write("\n")


if __name__ == "__main__":
    now = datetime.now(TPE)
    if len(sys.argv) >= 2 and sys.argv[1] == "reviews":
        post_reviews()
    elif len(sys.argv) >= 3 and sys.argv[1] == "fail":
        fail(sys.argv[2], now)
    else:
        for k, v in plan(now).items():
            print(f"{k}={'true' if v else 'false'}")
