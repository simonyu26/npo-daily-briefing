# npo-daily-briefing

### Gemini 模型路由

預設 Stage-1 與合成都依序只使用 `gemini-3.8-flash`、`gemini-flash-latest`、`gemini-3.5-flash`，模型清單以每頁 1000 個、最多 10 頁讀取，成功取得時只嘗試清單中存在的模型；清單讀取失敗時依允許清單直接嘗試，完整清單為空或沒有匹配時才判 NO_ALLOWED_MODELS。可選填環境變數 `GEMINI_SYNTHESIS_MODELS`（逗號分隔）覆寫合成允許清單與順序；Actions 對應同名 repo 變數，預設不使用 Pro。404 模型在整次執行中略過，429 顯示「額度不足」，MAX_TOKENS 回應直接切換下一模型，不使用截斷內容。兩階段輸出上限為 32768 tokens。

遇到 HTTP 503、429 或連線逾時，Stage-1 同模型初次呼叫後最多重試 1 次，基本等待 20 秒；三地區選文共用 180 秒等待額度。某模型在一個地區用完重試仍回 503，後續地區便略過它；此停用只影響 Stage-1，不影響合成。合成另有獨立的 720 秒等待額度，同模型最多重試 3 次，基本等待依序為 20、60、120 秒。

等待取基本秒數、`Retry-After`（秒數或 HTTP 日期），以及 429 錯誤內 `google.rpc.RetryInfo.retryDelay` 的較大值，加 0～5 秒隨機，單次最多 180 秒。429 訊息含 `per day`／`PerDay` 時視為每日額度用完，不重試，直接換模型。404、400、MAX_TOKENS 也不重試。

從 Gemini 模型清單查詢開始，以單調時鐘計算 25 分鐘截止時間，兩階段共用這個截止時間及各模型最後狀態。每次初次請求、重試等待之前，都必須能預留「等待＋該次請求的逾時秒數」；等待結束後再檢查一次，不足就帶各模型最後狀態立即失敗，Stage-1 此時也不沿用退路。等待額度不足則換下一模型，不縮短服務指定等待。Actions 產生步驟保留 30 分鐘外層上限。失敗摘要列出各模型最後狀態與該輪嘗試次數，例如 `gemini-3.8-flash:503×4`；尚未呼叫的模型標示「未嘗試」。

### 晨報逐則典藏（規格 14）

新版晨報的「📥 典藏（筆記庫＋Zotero）」「僅 Zotero」會開啟預填的 GitHub issue；請在 GitHub 按 **Submit**，才會送出要求。頁面開啟新分頁不代表已完成典藏。可繼續預覽、下載 `.md` 或複製 Markdown，網站不再連接本機同步伺服器。

合併後產生的新一期晨報會同時提交 `data/YYYY-MM-DD.json`，只含畫面既有欄位與引句，不含來源全文。舊的機器人產生頁面與資料不在這次 PR 手動改動；部署後請使用新版晨報測試。

發布前由 Simon／PM 設定（不要把實際值貼在 issue 或 PR）：

- 建立 repo 標籤「典藏」。只處理 `simonyu26` 開立且帶此標籤的 issue。
- Actions secrets：`VAULT_PR_TOKEN`（fine-grained，只授權私人 `Obsidian-Vault`，Contents／Pull requests 讀寫）、`ZOTERO_API_KEY`、`ZOTERO_USER_ID`；可選填 `ZOTERO_COLLECTION_KEY`。
- **`EXCLUDED_ITEMS` 使用 Actions secret，而非 repo variable**：填入原排除清單 JSON 陣列；沒有排除項目也請明確填 `[]`。這項與規格文字的差異，是為避免公開 Actions 紀錄列印一般環境變數。缺設定或格式錯誤會停止典藏，不當作空清單。
- Repo variable：`VAULT_TOKEN_EXPIRES`，格式 `YYYY-MM-DD`。每月 1 日檢查，距到期 14 天內（含已到期）開一則提醒；月檢查不保證恰好提前 14 天，可手動執行檢查 workflow。

筆記只進 `briefing/pending` 的單一滾動 PR，不推筆記庫 main、不自動合併。重複比對 main 與尚未合併的典藏分支，Zotero 以 DOI／URL 搜尋後完整比對。總導覽只追加目錄一行；其他既有內容不改。遇到總導覽雙方均追加的 rebase 衝突，只合併新增目錄行；其他衝突停止並回報。沒有開啟的典藏 PR 時，舊分支會被刪除，從最新 main 重建，避免 squash 後帶回舊提交。

公開 issue 只回覆處理狀態與 PR 編號，**不透露私人筆記檔名或路徑**，包括重複項目。Zotero 暫時失敗不阻擋筆記 PR；但若排除清單只有 Zotero key 而沒有 URL／DOI，且 Zotero 無法查詢，會停止該則典藏，避免漏套排除規則。

典藏 job 使用並行群組 `archive-item` 與 `cancel-in-progress: false`。每次執行都從 GitHub API 補掃作者為 simonyu26、有「典藏」標籤且仍開啟的 issue，按建立時間由舊到新逐則套用相同解析與防護、留言並關閉。即使中間等待的 workflow 被取消，未處理 issue 仍保持開啟，會由執行中的工作或下一次工作補上；已處理關閉的觸發 issue 不重複典藏。Zotero API v3 依[官方讀取](https://www.zotero.org/support/dev/web_api/v3/basics)與[寫入文件](https://www.zotero.org/support/dev/web_api/v3/write_requests)實作；webpage 的 DOI 放在 `extra`，journalArticle 使用 `DOI` 欄位。

離線驗證：`python -m pip install -r requirements-dev.txt && python -m pytest`。測試使用假 issue、假晨報、假 GitHub／Zotero API 與 tests 內假筆記庫；git 整合測試僅操作暫存目錄中的本機 bare repo，不連網、不呼叫真的 gh。不應在首次雲端典藏成功前停用現有本機同步；停用與開機自動啟動由 Simon／PM 依規格執行。
