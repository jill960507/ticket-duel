# 代理作業手冊（一個 issue 從開始到合併）

流程規則的唯一來源；不可違反的規則在 `AGENTS.md`。目的：不必每次重新摸索、少跑 CI、少花 token。
看整個 repo 的狀態與每個 PR 的下一步：`npm run -s pr -- state`。

## 1. 開工

```
git fetch -q origin main && git checkout -q -B claude/<issue>-<簡述> origin/main
npm ci --silent
```

- 只讀這個 issue，和它「參考」點名的檔案章節。程式先用 `grep` 找位置，再讀那一段。
- issue 標成 `status:in-progress`。已有人在做的不要接。

## 2. 實作與自測

- 寫完一項就驗證：`npm run -s test:brief`（只印點與失敗）。失敗時只重跑失敗的檔案：`node --test <檔>`。
- 修好 bug 後，故意把修正拿掉一次，確認測試會失敗，再還原。
- 測試資料放 `tests/fixtures/`，只用合成資料。

### 送審前自查

- [ ] 個人資料、正式資料、憑證：不在 repo、log 或測試檔裡。
- [ ] 不該讓使用者看到的資料，伺服器回應裡就沒有，不是只在畫面隱藏。
- [ ] 兩個請求同時發生，或同一個請求重送時，結果仍正確，不會重複寫入。
- [ ] 輸入有空值、超長文字和奇怪格式時，回規格寫的錯誤，不是 500。
- [ ] 剩餘張數、訂單數和「已買過」紀錄對得上。
- [ ] 兩版的回應一致，沒有只替其中一版調校。

## 3. 開 PR 與審查（不花 CI）

```
git add -A && git commit -q -m "<英文標題>" && git push -q -u origin <分支>
npm run -s pr -- open <分支> "<中文標題>" <PR說明檔> type:feature,status:review
npm run -s pr -- wait <PR號>
```

- `open` 會開草稿 PR，並請 Codex 審查。還沒做完就加 `--no-review`，做完再 `rereview`。
- PR 說明照 `.github/pull_request_template.md`。
- 開 PR 後取消訂閱該 PR 的通知，用 `wait` 等結果；`wait` 放背景執行，同時做別的事。
- 功能整個做完、自查和測試都過了才請審。有意見時**整輪全部修完**再一次推送 → 每則用 `reply <PR> <意見id> <檔>` 回覆 → `rereview` 一次。不成立的意見也要回覆理由，未回覆會擋合併。
- 修到第 3 輪後，剩下的意見若不影響安全、資料或結果正確性：回覆並開後續 issue，然後合併。

### 沒有 Codex，或 Codex 不能審時

`tools/agent/config.json` 的 `codexReview` 設成 `false` 後，每個 PR 都改用替代審查；設為 `true` 時，請審滿 24 小時 Codex 沒回應，或 PR 不是 `claude/` 分支，才用替代審查。

做法：開一個沒參與實作的全新 Claude 子代理，只給它 PR 號、head SHA、issue 和下面的審查要點，不給實作過程。結論用這個格式貼到 PR：

```
審查者：claude（替代審查）
審查 commit：<完整 head SHA>
<阻擋／建議／小問題 清單>
結論：可合併 | 需修改
```

工具只看格式和 SHA，無法確認是不是子代理寫的，這點靠代理遵守。

**審查要點**：符合 issue 驗收條件；沒有違反 `AGENTS.md`；測試在功能壞掉時真的會失敗；重送與同時操作時資料一致；兩版行為與規格一致。

## 4. 合併（花 1 次 CI）

```
npm run -s pr -- ship <PR號>     # 審查通過 → 轉 Ready → 等 CI → 合併進 main
```

- 閘門：沒有 `needs-human`、不是草稿、CI 通過、最新 commit 已審過、沒有未回覆意見。不成立就會拒絕，不要繞過它用 `gh` 合併。
- 負責人說「可以合」，代表審查和 CI 都通過後直接合併，不必再問。
- 只改 `docs/**`、`.claude/**` 或根目錄 `*.md` 的 PR 不跑 CI，審查通過即可合併。
- 轉 Ready 後每次推送都會再跑 CI，所以先在草稿修完。
- 只有和 main 衝突時才把 main 合併進分支。不要 force push。

## 5. CI 與壓測

- `ci`：PR 轉 Ready 後自動跑 `tools`、`django`、`rust`，全過時 `test` 才會綠；合併閘門只看 `test`。也可以在 Actions 手動跑。
- `django/` 或 `rust/` 還不存在時，該版的步驟會跳過。資料夾一出現就全部要過，沒有例外。
- `bench`：只能手動觸發。缺少任何一版或壓測腳本時直接失敗，不會產生假結果。
- 兩個流程共用下面的約定，檔案由對應的 issue 建立：

| 檔案 | 約定 |
| --- | --- |
| `scripts/serve.sh <django\|rust>` | 建好資料表，在前景啟動該版伺服器。讀環境變數 `PORT`、`DATABASE_URL`、`REDIS_URL`、`TEST_MODE`。Rust 用 release 模式 |
| `tests/requirements.txt`、`tests/api/` | 共用測試，用 `pytest tests/api --base-url <網址>` 執行 |
| `tests/restart/` | 重啟、寫入失敗、`TEST_MODE` 關閉的測試，自己啟動和停止伺服器，會清空訂單。用 `pytest tests/restart --backend <django\|rust>` 執行，和 `tests/api` 分開跑 |
| `django/requirements.txt` | Django 版的相依套件，版本固定 |
| `rust/Cargo.lock` | 要提交 |
| `bench/run.sh <django\|rust> <次數>` | 自己啟動和停止該版伺服器，結果寫進 `bench/results/` |

## 6. 要負責人決定的事

加 `needs-human` 標籤，等確認才合併：破壞性資料變更、改業務規則、改規格、新增外部服務。

## 7. 平行工作

- 改不同檔案的工作才平行；先分好誰改哪些檔。會改到同一個檔的排隊做。
- 平行的 PR 全部做完、自查完，再請 Codex 審。
- 先合併被依賴的 PR。

## 已知限制（2026-12 在 Claude 雲端環境實測，環境更新後可能改變）

| 想做的事 | 結果 | 改用 |
| --- | --- | --- |
| `gh pr create` 等走 GraphQL 的指令 | 被擋 | `pr` 工具或 `gh api` |
| 刪除遠端分支 | 被擋 | 在 GitHub 開啟「合併後自動刪除分支」 |
| `git push -f` | 被擋 | 合併 main 後一般推送 |
| 在 issue 留言 `@codex` 請它寫程式 | 不支援 | Codex 只做 PR 審查 |
