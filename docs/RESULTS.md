# 比較結果：Django 與 Rust

第一次比較，2026-12-24，commit `2cd5b7e`。規格在 [spec.md](spec.md)。

**結論**：兩版都剛好賣出 100 張、沒有重複。Rust 版每秒處理的請求約是 Django 版的 4.5 倍，記憶體約二十分之一，image 不到一半；Django 版的程式少約四成。開發時間這次比不出誰快，原因見下面的注意事項。

## 效能（Actions）

1 萬個不同的人、100 條連線搶 100 張票。每版跑 3 輪，下表是中間值。兩次執行的絕對數字不同，所以只比同一次執行裡的兩版。

| 執行 | 版本 | 每秒處理數 | 延遲 p50（ms） | 延遲 p99（ms） | 記憶體最高用量（MB） |
| --- | --- | ---: | ---: | ---: | ---: |
| [先跑 Django](https://github.com/jill960507/ticket-duel/actions/runs/51637990010) | Django | 3,784 | 21.4 | 88.2 | 189.3 |
| | Rust | 17,155 | 4.2 | 25.2 | 9.8 |
| | 差距 | Rust 4.5 倍 | 約 1/5 | 約 1/3.5 | 約 1/19 |
| [先跑 Rust](https://github.com/jill960507/ticket-duel/actions/runs/51638007984) | Django | 2,890 | 29.4 | 99.3 | 189.4 |
| | Rust | 12,782 | 5.7 | 36.3 | 9.5 |
| | 差距 | Rust 4.4 倍 | 約 1/5 | 約 1/2.7 | 約 1/20 |

正確性：兩次執行、兩版、共 12 輪，每輪都是 100 筆成功訂單、0 筆重複。

## 開發

| 項目 | Django | Rust | 來源 |
| --- | ---: | ---: | --- |
| 開工到第一次提交 | 約 3 分鐘 | 約 10 分鐘 | issue [#4](https://github.com/jill960507/ticket-duel/issues/4)、[#6](https://github.com/jill960507/ticket-duel/issues/6) 標成進行中，到 PR 第一次提交該版程式的時間 |
| 開工到合併 | 約 40 分鐘 | 約 18 分鐘 | 同上，到 PR 合併；含等審查，Django 版還要等 #10、#11 先合併 |
| 審查意見 | 3 則（改 2 則） | 0 則 | PR [#12](https://github.com/jill960507/ticket-duel/pull/12)、[#15](https://github.com/jill960507/ticket-duel/pull/15) |
| 程式行數 | 228 | 404 | 本機。不算空行和測試，含註解與相依清單，不含 `Cargo.lock` |
| 其中純程式碼 | 207 | 336 | 本機，`cloc`。再扣掉註解和相依清單 |
| Docker image，解開後 | 221 MB | 94 MB | 本機，兩版的 `Dockerfile` |
| Docker image，下載時（壓縮） | 62.5 MB | 31.9 MB | 同上 |

兩版的 image 都含同一個約 88 MB 的 Debian 底層。扣掉它，Django 版多了 Python 和套件共約 132 MB，Rust 版只多一個約 5.5 MB 的執行檔。

**卡最久的地方**：兩個 PR 都寫「沒有明顯卡住」，也沒有記錄各問題花的時間。花最多心思的是：

- Django：重建 Redis 只能做一次，而且不能蓋掉還在賣票的伺服器。它開多個程序，所以要放在主程序，並先佔住 port。
- Rust：客戶端斷線時，axum 會把處理到一半的搶票丟掉，票就不見了。要用 `tokio::spawn` 讓它獨立做完。

## 讀數字時要注意

- k6、Postgres、Redis 和伺服器在同一台機器，會互搶資源。伺服器越快，被 k6 拖住的比例越高，所以差距可能被低估。
- Rust 版每輪不到 1 秒，數字容易晃動。
- 1 萬個請求只有 100 個寫資料庫，所以量到的主要是「賣完」的快速回應，不代表大量寫入時的差距。
- 開發時間是 AI 代理的，不能當作人的開發時間。Rust 版後做，設計和共用測試都已經有了，所以也不能直接說哪個語言比較省時間。
- 這是各自照規格寫好的第一版，都沒有做效能調校。

## 環境

- 壓測：GitHub Actions `ubuntu-latest`（Ubuntu 26.04，4 核 16 GB）、Postgres 17、Redis 7、k6 2.4.0。
- Django 版：Python 3.13.18、Django 6.1.4、gunicorn 27.0.1，程序數等於核心數，每個程序 4 個執行緒。
- Rust 版：Rust 1.100.1、axum 0.8、SQLx 0.9、tokio 1，release 模式，單一程序。量 image 大小時用的是 Rust 1.97。
- 兩版的資料庫連線數上限相同：核心數 × 4。
