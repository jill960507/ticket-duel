# ticket-duel

同一個搶票後端用 Django 和 Rust（Axum＋SQLx）各寫一次，比較開發過程與效能。個人學習用，不部署。

- 規格：[docs/spec.md](docs/spec.md)
- 進度：[docs/ROADMAP.md](docs/ROADMAP.md) 與 issue
- 壓測：Actions 的 `bench` 流程，手動觸發
- 比較結果：[docs/RESULTS.md](docs/RESULTS.md)

## 自己搶票（不用安裝軟體）

在瀏覽器裡用 GitHub Codespaces 操作。

1. 在 repo 首頁按綠色的 **Code** → **Codespaces** → **Create codespace on main**。機器選 2 核（預設）。第一次要等幾分鐘（包含編譯 Rust 版），等到下方終端機安裝完成。
2. 在終端機啟動伺服器，看到 `Booting worker` 就是好了。這個終端機要一直開著：

   ```
   bash scripts/serve.sh django
   ```

3. 按終端機右上角的 **+** 再開一個終端機，自己買一張：

   ```
   curl -X POST localhost:8000/events/1/buy -d '{"user_id":"me"}'
   ```

   第一次會看到 `order_id`，同一行再執行一次會看到 `already_bought`。
4. 看剩餘張數，`remaining` 應該是 99：

   ```
   curl localhost:8000/events/1
   ```

   也可以在 **PORTS** 分頁打開 8000 的網址，在後面加上 `/events/1`。
5. 模擬 1000 人同時搶，每人送出 2 次。**會先清空所有訂單**，再從 100 張開始賣：

   ```
   python scripts/rush.py
   ```

   應該看到搶到 100 筆、已買過被擋 100 筆、賣完 1800 筆、剩餘 0 張，最後一行是「結論：通過」。想換人數就在後面加數字，例如 `python scripts/rush.py 5000`。這裡只看有沒有超賣，效能以 `bench` 的結果為準。

6. 試排隊室。活動 3 要先排隊，輪到才能搶。先直接搶，會看到 `not_admitted`：

   ```
   curl -X POST localhost:8000/events/3/buy -d '{"user_id":"me"}'
   ```

   加入排隊，前 10 人會直接看到 `admitted`，之後 30 秒內再搶一次就會成功：

   ```
   curl -X POST localhost:8000/events/3/queue -d '{"user_id":"me"}'
   ```

   想看排隊的樣子，就一次放 12 個人進去，最後兩人會是 `waiting`。等 30 秒再查 `p12`，就輪到他了：

   ```
   for n in $(seq 12); do curl -X POST localhost:8000/events/3/queue -d "{\"user_id\":\"p$n\"}"; echo; done
   curl localhost:8000/events/3/queue/p12
   ```

換成 Rust 版：在第一個終端機按 `Ctrl+C` 停止，再執行下面這行，看到 `Listening on port 8000` 就是好了。其他步驟都一樣，之前的訂單也還在。

```
bash scripts/serve.sh rust
```

### 用完要停止並刪除

到 [github.com/codespaces](https://github.com/codespaces)，按這個 Codespace 右邊的 **…** → **Stop codespace**，再按 **…** → **Delete**。只停止不刪除，仍會占用儲存額度。

個人帳號每月有[免費額度](https://docs.github.com/en/billing/concepts/product-billing/github-codespaces)：120 核心小時（2 核機器約 60 小時）和 15 GB 儲存。沒有設定付款方式時，用完只會暫停使用，不會收費；有設定付款方式時，請確認 Codespaces 的預算是 0 元。

## 開發

開發規則見 `AGENTS.md`，流程見 `docs/AGENT_PLAYBOOK.md`。
