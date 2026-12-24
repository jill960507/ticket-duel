# 系統設計

要做出什麼看 `docs/spec.md`。這裡只寫規格沒寫、但兩版要做得一樣的設計，寫 Rust 版時照著做，比較才公平。

## 資料放哪

- Postgres：活動和訂單，是最後的對帳依據。表由 `shared/schema.sql` 建立。
- Redis：剩餘張數和已買名單。key 的命名寫在 `shared/buy.lua` 開頭。

## 啟動

`scripts/serve.sh <版本>` 依序做：佔住 port → 執行 `shared/schema.sql` → 從資料庫重建 Redis → 開始處理請求。

先佔住 port，是因為舊伺服器還在賣票時，新的會停在第一步，不會蓋掉正在用的庫存。任何一步失敗，伺服器就不啟動。

## 搶票 `POST /events/{id}/buy`

1. 檢查 `user_id`，不合格回 400（活動不存在時也先回 400）。
2. 執行 `shared/buy.lua`。賣完或已買過就直接回 409，不查資料庫。
3. 結果是 `no_stock_data` 才查資料庫：沒有這個活動回 404，有就回 500。
4. 結果是 `ok` 就寫入訂單。寫入失敗時用 `shared/restock.lua` 把票放回去：
   - 一般失敗：放回庫存、刪掉「已買過」，回 500。
   - 撞到唯一索引：只放回庫存，回 409 `already_bought`。

Redis 指令失敗時不自動重試：如果搶票其實成功、只是回覆遺失，重試會讓沒有訂單的人收到 `already_bought`。

## 其他

- 找不到的路徑，以及不是數字或超出 bigint 的活動編號，都回 404 `not_found`。
- 路徑對、但 HTTP 方法不對時回 405：`{"error": "method_not_allowed"}`。
- `POST /test/reset` 只在沒有人搶票時呼叫，兩版都不防它和搶票同時執行。
- `created_at` 用 UTC 的 ISO 8601 格式。
- 兩版都保持資料庫連線，不會每個請求重新連線。
