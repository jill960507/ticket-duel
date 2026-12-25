# 系統設計

要做出什麼看 `docs/spec.md`。這裡只寫規格沒寫、但兩版要做得一樣的設計，比較才公平。

## 資料放哪

- Postgres：活動和訂單，是最後的對帳依據。表由 `shared/schema.sql` 建立。
- Redis：剩餘張數、已買名單，以及排隊室的設定、隊伍和輪到的人。key 的命名寫在 `shared/buy.lua` 開頭。

## 啟動

`scripts/serve.sh <版本>` 依序做：佔住 port → 執行 `shared/schema.sql` → 從資料庫重建 Redis → 開始處理請求。

先佔住 port，是因為舊伺服器還在賣票時，新的會停在第一步，不會蓋掉正在用的庫存。任何一步失敗，伺服器就不啟動。

## 搶票 `POST /events/{id}/buy`

1. 檢查 `user_id`，不合格回 400（活動不存在時也先回 400）。
2. 執行 `shared/buy.lua`。賣完或已買過就直接回 409，不查資料庫。
3. 結果是 `not_admitted`（活動有排隊室，但還沒輪到或已逾時）回 403。結果是 `no_stock_data` 才查資料庫：沒有這個活動回 404，有就回 500。
4. 結果是 `ok` 就寫入訂單。寫入失敗時用 `shared/restock.lua` 把票放回去：
   - 一般失敗：放回庫存、刪掉「已買過」，回 500。
   - 撞到唯一索引：只放回庫存，回 409 `already_bought`。

拿到票之後，就算客戶端中途斷線，也要做完第 4 步，否則會少一張票卻沒有訂單。

Redis 指令失敗時不自動重試，也不設等待回覆的時限：如果搶票其實成功、只是回覆遺失，重試會讓沒有訂單的人收到 `already_bought`；提早放棄等待，票也會少一張。

## 排隊室 `/events/{id}/queue`

- 兩支 API 用同一份 `shared/queue.lua`，只差在最後一個參數：`join` 會加入隊伍，`check` 不會。
- 每次執行都先收回逾時的名額，再依序補人，所以不需要定時程式。
- 活動有沒有排隊室，看 Redis 有沒有 `event:{id}:queue_rules`。它在重建時從 `events` 的 `queue_slots`、`queue_seconds` 寫入，隊伍也在這時清空。
- 結果是 `no_queue` 回 404 `not_found`；`no_stock_data` 和搶票一樣，查資料庫後回 404 或 500。
- 搶票成功時由 `shared/buy.lua` 讓出名額，下一位在有人查詢時才遞補。

## 其他

- 找不到的路徑，以及不是數字或超出 bigint 的活動編號，都回 404 `not_found`。
- 路徑對、但 HTTP 方法不對時回 405：`{"error": "method_not_allowed"}`。
- `POST /test/reset` 只在沒有人搶票時呼叫，兩版都不防它和搶票同時執行。
- `created_at` 用 UTC 的 ISO 8601 格式。
- 兩版都保持資料庫連線，不會每個請求重新連線。連線數上限也一樣：CPU 核心數 × 4。
