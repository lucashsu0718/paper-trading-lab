# inbox：每天早上的判斷

每個交易日早上 8 點多，Claude 讀完全球情報中心的簡報和新聞後，在這裡放一個 `YYYY-MM-DD.json`：

```json
{
  "date": "2026-12-14",
  "decided_at": "2026-12-14T08:19:33+08:00",
  "intel": {"taiwan": 5, "economy": 7, "semiconductors": 6},
  "claude": {"w": {"0050": 0.3, "2330": 0.0}, "why": "理由……", "inputs": {"vol20_ann_pct": 63.8}},
  "briefing": "GLOBAL INTELLIGENCE CENTER - 2026-12-14"
}
```

- `decided_at` 在當天 09:00 以前：當天開盤成交。09:00 以後才寫的：下一個交易日開盤才成交，避免用到已經知道的價格。
- `intel` 沒有簡報時是 `null`，情報風險規則就維持原部位。
- 收盤後的 GitHub Actions（`lab/daily.py`）會讀這裡的檔案，每個檔案只會用一次。
- `review/日期.md` 是 Claude 每天的策略檢討，下一輪更新時會貼到 Issue「📝 每日策略檢討」。
- 手動試跑寫進 `inbox/test/`，帳本不會讀那個資料夾，所以測試不會改到帳本。
