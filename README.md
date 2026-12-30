# npo-daily-briefing

## 晨報排程與備援

GitHub cron 使用 UTC，三個排程換算後都只落在台北週一至週五；實際執行時間仍可能延遲。

| UTC cron | UTC 星期／時間 | 台北星期／時間 |
| --- | --- | --- |
| `17 21 * * 0-4` | 週日至週四 21:17 | 週一至週五 05:17 |
| `17 23 * * 0-4` | 週日至週四 23:17 | 週一至週五 07:17 |
| `17 1 * * 1-5` | 週一至週五 01:17 | 週一至週五 09:17 |

checkout 後先在既有 `daily-briefing` concurrency 鎖內更新 main 參照，核對 `archive/<台北今天>.html`。只有 schedule 且該檔已存在才印「今日晨報已存在，略過」，所有後續設定、套件、產生、驗證、發布與失敗通知均略過，job 成功且不呼叫 Gemini。若當日尚未有晨報，備援仍會嘗試產生；前一次失敗時也能由下一次補上。手動 workflow_dispatch 不套用此跳過檢查，target_date／force_regenerate 維持原行為。

### Gemini 模型路由

允許清單依序為 `gemini-3.8-flash`、`gemini-flash-latest`、`gemini-3.5-flash`。模型清單以每頁 1000 個、最多 10 頁讀取，成功取得時只嘗試清單中存在的模型；清單讀取失敗時依允許清單直接嘗試，完整清單為空或沒有匹配時才判 NO_ALLOWED_MODELS。可選填環境變數 `GEMINI_SYNTHESIS_MODELS`（逗號分隔）覆寫合成允許清單與順序；Actions 對應同名 repo 變數，預設不使用 Pro。Stage-1 輸出上限 32768 tokens；合成上限為 65536 與模型清單 outputTokenLimit 的較小值，未知為 32768。已知支援思考層級的模型合成採 LOW，已知支援固定思考預算的 2.5 Flash 採 2048；無法確認的別名與模型不強制設定（官方思考文件未列出 gemini-3.5-flash，先保留預設並觀察上線 thoughtsTokenCount）。

Stage-1 單次挑選非空區域：國際最多 2 篇（不同整數索引陣列）、台灣及日本各 1 篇（整數索引），並提供各非空區域的理由；接受 JSON 圍欄。僅呼叫允許清單第一個可用模型，暫時錯誤最多重試一次；格式或呼叫失敗則全部沿初評順位，不換模型。先保留各區的選文，再填各區剩餘候選；台灣、日本依序由國際的未用候選補位。只採經 HTTP 200 與歷史去重的文章；不足四篇時仍發布實際 1～3 篇，頁尾另列缺額，僅零篇停止合成並通知失敗。主文與延伸文獻均以發布閘門的身分比對去重；每篇延伸文獻 0～2 篇，缺額計入排除摘要，不充數。

合成維持一輪合成流程與原有模型順序，使用獨立的 720 秒等待額度；單次請求逾時 120 秒；同一模型累計兩次 TIMEOUT 即切換模型。503／暫時性 429 同模型最多重試 3 次，基本等待 20、60、120 秒，仍失敗才換下一模型。等待取基本秒數、`Retry-After`（秒數或 HTTP 日期）與 429 錯誤內 `google.rpc.RetryInfo.retryDelay` 的較大值，加 0～5 秒隨機，單次最多 180 秒。404、400、MAX_TOKENS 不重試；404 模型在整次執行中略過，截斷內容不使用。

429 訊息含 `per day`／`PerDay` 時不重試：Stage-1 直接退路，合成換下一模型。紀錄會顯示「每日額度用完，太平洋時間午夜重置（台北 15:00 或 16:00）」。失敗通知以產生步驟的布林輸出帶入這句固定提示，不貼原始錯誤或整包步驟資料；當天已有同標題開啟中的 issue 時，必要時補上提示，不另開一則。

25 分鐘截止時間**從產生步驟開始起算**，以單調時鐘計算，包含前置讀檔、模型清單與資料擷取耗時。兩階段共用截止時間與各模型最後狀態。前置檢索與 Stage-1 保留合成的 120 秒；初次請求、重試等待之前，都須能預留「等待＋該次請求逾時秒數」，等待後再檢查一次；不足即帶各模型最後狀態失敗，Stage-1 此時也不沿用退路。等待額度不足則切換合成模型／沿用 Stage-1 退路，不縮短服務指定等待。Actions 產生步驟保留 30 分鐘外層上限。

非空候選池正常成功執行是 2 次 Gemini **generateContent 內容生成請求**：非空區域挑文 1 次、合成 1 次；全部空池時不發出內容生成請求。模型清單查詢不列入這個計數。重試、失敗與逾時的實際內容請求都計入，已快取的 404 或截止前阻擋的請求不計入。成功或失敗時，程式最後印「本次 Gemini 請求數：N」。全部合成模型失敗時仍列出各模型最後狀態與嘗試次數，例如 `gemini-3.8-flash:503×4`。

### 來源品質門檻

以台北目標日期為準，三區主文獻在去重後、HTTP 探測前必須通過 30 個日曆日的新鮮度門檻（含目標當日，日期差 0～29 天）。無可解析的發布日期、未來及過舊文章均排除；東亞備援池也不例外。候選不足沿用上述國際補位。各區只記錄排除篇數。

即時 API 延伸文獻（OpenAlex、Crossref、Semantic Scholar）在採用前以標題或已取得的摘要比對非營利領域詞（英文字首、不分大小寫及中日文詞彙）；至少一個強詞或兩個不同弱詞才通過，不符合就選下一候選，只有期刊名稱符合仍不採用。已人工核驗的文獻庫與靜態備援免領域檢查，所有來源仍須去重。每次文獻選擇只記領域排除篇數，不印標題、摘要或網址。此為關鍵字門檻，不取代既有相關度排序及發布閘門。

日本區來源清單使用 `config/japan_sources.json`：內閣府、NPOweb（NPO法人セイエン）、日本NPOセンター與 JANIC。四個 feed 獨立讀取後合併同一日本池；沿用新鮮度與歷史身分去重，池內依正規化網址／標題去重，僅通過最終 HTTP 200 的文章入池，不以更新或活動日期補發表日期。各來源只記讀取與入池篇數、HTTP 狀態或固定異常訊息；單一 feed 失敗不影響其他來源。

### 晨報逐則典藏（規格 14）

新版晨報採「一張報紙」頭版，點標題在同頁開啟內頁，按「典藏」先選存放位置與標籤，再開啟預填的單則 GitHub issue；請在 GitHub 按 **Submit**，才會送出要求。取消不開 issue；只用標準標籤時維持原三行格式。過去的存檔頁維持原版面。新版不再提供 Markdown 預覽、下載、複製或連接本機同步伺服器。

原有標準標籤依序取該筆、延伸文獻所屬主文章、`strategy`／`innovation` 預設。建議標籤預設不勾；可手動新增最多 10 個標籤（每個 1～40 字元，小寫英數及單一連字號分段，以逗號分隔）。新增標籤會公開在 issue 本文及預填網址，請勿輸入個人資料或私人分類。可在 Submit 前直接編輯選用的第四行 `tags: ai-governance, civic-tech`；無新增就刪除整行。不合格的任何一項會使整筆不處理，留言不回顯內容。舊版晨報頁面不重產，仍可手動增加此第四行。

新增標籤僅合併至本次首次典藏的新筆記、雙向連結、新建 Zotero 書目與 MOC 新增目錄行。已典藏筆記不補標籤；沿用既有 Zotero 書目時不改其標籤，首次建立的筆記仍可帶新標籤。

合併後產生的新一期晨報會同時提交 `data/YYYY-MM-DD.json`，只含畫面既有欄位與引句，不含來源全文。舊的機器人產生頁面與資料不在這次 PR 手動改動；部署後請使用新版晨報測試。

發布前由 Simon／PM 設定（不要把實際值貼在 issue 或 PR）：

- 建立 repo 標籤「典藏」。只處理 `simonyu26` 開立且帶此標籤的 issue。
- Actions secrets：`VAULT_PR_TOKEN`（fine-grained，只授權私人 `Obsidian-Vault`，Contents／Pull requests 讀寫）、`ZOTERO_API_KEY`、`ZOTERO_USER_ID`；可選填 `ZOTERO_COLLECTION_KEY`。
- **`EXCLUDED_ITEMS` 使用 Actions secret，而非 repo variable**：填入原排除清單 JSON 陣列；沒有排除項目也請明確填 `[]`。這項與規格文字的差異，是為避免公開 Actions 紀錄列印一般環境變數。缺設定或格式錯誤會停止典藏，不當作空清單。
- Repo variable：`VAULT_TOKEN_EXPIRES`，格式 `YYYY-MM-DD`。每月 1 日檢查，距到期 14 天內（含已到期）開一則提醒；月檢查不保證恰好提前 14 天，可手動執行檢查 workflow。

筆記只進 `briefing/pending` 的單一滾動 PR，不推筆記庫 main、不自動合併。重複比對 main 與尚未合併的典藏分支，Zotero 以 DOI／URL 搜尋後完整比對。總導覽只追加目錄一行；其他既有內容不改。遇到總導覽雙方均追加的 rebase 衝突，只合併新增目錄行；其他衝突停止並回報。沒有開啟的典藏 PR 時，舊分支會被刪除，從最新 main 重建，避免 squash 後帶回舊提交。

公開 issue 只回覆處理狀態與 PR 編號，**不透露私人筆記檔名或路徑**，包括重複項目。Zotero 暫時失敗不阻擋筆記 PR；但若排除清單只有 Zotero key 而沒有 URL／DOI，且 Zotero 無法查詢，會停止該則典藏，避免漏套排除規則。

典藏 job 使用並行群組 `archive-item` 與 `cancel-in-progress: false`。每次執行都從 GitHub API 補掃作者為 simonyu26、有「典藏」標籤且仍開啟的 issue，按建立時間由舊到新逐則套用相同解析與防護、留言並關閉。即使中間等待的 workflow 被取消，未處理 issue 仍保持開啟，會由執行中的工作或下一次工作補上；已處理關閉的觸發 issue 不重複典藏。Zotero API v3 依[官方讀取](https://www.zotero.org/support/dev/web_api/v3/basics)與[寫入文件](https://www.zotero.org/support/dev/web_api/v3/write_requests)實作；webpage 的 DOI 放在 `extra`，journalArticle 使用 `DOI` 欄位。

### 典藏開放取用 PDF（規格 20）

延伸文獻的 Zotero 書目確定後（新建或沿用），先查真正有檔案的 PDF 附件；沒有才用 OpenAlex 找開放版本，依最佳位置與其他開放位置嘗試。新聞主文章不抓 PDF。`CONTACT_EMAIL` 由 `archive_item.yml` 的 `secrets.CONTACT_EMAIL` 傳入，沿用學術查詢的 User-Agent，不印出內容。

PDF 只在記憶體串流，逐跳要求 HTTPS、最多五次轉址、上限 20 MB、單次讀取 30 秒與整段下載 90 秒。上傳使用 Zotero Web API v3 的建附件、申請上傳、乾淨連線傳檔、登記上傳四步；儲存站連線不帶任何 Zotero 標頭。中途失敗會依附件版本嘗試清除空附件。

PDF 找不到或失敗仍保存書目與筆記；新增筆記的 `zotero_pdf` 反映是否已有或已附上檔案。公開結果只使用固定原因，不回傳來源網址、檔名、DOI、HTTP 本文或例外。不產生 PDF 檔案、不放 artifact，也不替已在筆記庫典藏的舊項目補傳。合併後由 PM 挑開放／非開放文獻各一篇，交 Simon 實測並目視確認公開紀錄。

離線驗證：`python -m pip install -r requirements-dev.txt && python -m pytest`。測試使用假 issue、假晨報、假 GitHub／Zotero API 與 tests 內假筆記庫；git 整合測試僅操作暫存目錄中的本機 bare repo，不連網、不呼叫真的 gh。不應在首次雲端典藏成功前停用現有本機同步；停用與開機自動啟動由 Simon／PM 依規格執行。


非 Gemini 例外會在最外層輸出 traceback，協助定位前置讀檔、資料處理或渲染錯誤；已分類的 Gemini 失敗仍使用既有摘要。

各階段（Stage-1、全文擷取、延伸文獻、合成）輸出耗時；合成每次模型請求另記耗時、candidatesTokenCount、thoughtsTokenCount、finishReason（缺值顯示未提供），不印出全文或模型內容。

### 社區發展季刊資料收集（規格 26，A）

獨立工作流「社區發展季刊資料收集」每週一台北 12:00（UTC `0 4 * * 1`），也可在 main 手動執行。PM 核准後以首次手動執行查驗真實回填；本開發 PR 不提交實際季刊資料。只取各期列表第 1 頁的十期，依期別分頁收完整目錄與單篇摘要；成功期獨立保存，接續執行補未完成期。此前已存期保留。只讀 HTML、不抓 PDF、無 Gemini，不影響每日晨報。請求至少隔一秒、每次 30 秒、失敗重試一次、軟截止 20 分、工作流硬上限 30 分。若 log 出現「時間到，請再手動執行」，表示還有未完成期別，請手動重跑補齊。

- `data/journals/cdj/index.json`：`checkedAt`（台北日期，列表成功才更新）、`pendingCount`（待完成或尚未穩定期數）、`issues`（含 `issueNumber,gno,pubDate,publicationMonth,theme,articleCount,fetchedAt,lastSequence`，新到舊）。
- `{issueNumber}.json`：相同期別 metadata 及 `articles`，欄位 `code,order,titleZh,authors,pubDate,abstractZh,url,pdfUrl,isEditorial,tags`；`code` 為永久 `CDJ-{期數}-{序號}`，不補零，order 與 code 分開。以單篇 citation_publication_date 確認期別出版日（接受未來日）；不使用網頁發佈時間。不一致或無可核對日期時保留上次完整期，等人工確認。社論及無摘要篇保留空摘要。人工核定僅書目者另有 `bibliographyOnly: true`（前端顯示「只有書目」），`abstractZh` 留空；仍核對書目、單篇日期、PDF 與永久代碼。前端應逐篇註明出處「社區發展季刊第 N 期，衛生福利部社會及家庭署」及單篇頁連結。
- `state.json`：期別 gno、穩定次數與上次計入穩定的台北日期（`lastStableAt`）、歷史身分鍵／永久序號、最近完整目錄集合、已確認出版日及已套用別名；不存篇名、作者、摘要、PDF。另有 `failures`，僅以期數為鍵紀錄 `manual`／`temporary` 與固定原因；完整重抓成功或整期排除時清除，失敗不增加穩定次數。最新一期（含前一期未穩定）須相隔至少 6 天的兩次成功完整觀察身分集合相同才停止重抓；未滿 6 天的重跑仍更新內容但不增加穩定次數，集合變動時重新起算。舊資料不被不完整或不明減少的目錄覆寫。
- `config/cdj_exclusions.json`：`issues` 為排除期數陣列；`articles` 為 `{"issueNumber": 123, "gno": 456}` 陣列；`aliases` 為人工確認單篇同一身分後的 `{"issueNumber":123,"fromGno":456,"toGno":789}` 陣列。一對一且不得循環／串接；已使用別名須永久保留。另有兩種**人工核定**設定（Issue #40，2026-12-30）：`bibliographyOnly` 為期數＋永久篇目 gno 的陣列，194 期目錄第 1、10 筆設定僅書目（不以順序識別，不放寬其他篇目摘要檢查）；`issuePublicationDates` 為期數→ISO 出版日，189 期核定 2025-03-31，須與期別年月一致，單篇原日期仍保留（其中一篇 2025-03-25）。其他期別日期維持嚴格一致。既有確認期日不得被不同核定日悄悄改掉；Zotero 採單篇日期由後續 B 實作。排除設定每次套用至所有已存期（即使列表失敗或已穩定），保留歷史序號不重用，壞設定停止發布。不會移除 Git 歷史、快取、已典藏 Zotero 或私人筆記。已不在第一頁的穩定舊期，取消整期或單篇排除不會自動重取（單篇不會計入 `pendingCount`），若要恢復請另議人工重取方式。
- 工作流只提交季刊目錄，推送前 rebase、最多重試一次；遇季刊資料／擷取程式／排除設定競爭安全停止，另一次執行再算。個別期停下仍發布其他完整資料、保留上次完整期，新的未完成期不寫期別檔；workflow 成功且 summary 列完成、已存、待完成、待人工／暫時未完成筆數及期數與固定原因，不開追蹤 issue。列表／整體來源失敗（無完整資料或所有可處理期皆失敗）仍非零；若有已核准的排除可先安全發布，再讓 workflow 失敗。設定、狀態、輸出或推送失敗以非零停止。log 和 summary 只記固定狀態、期數與筆數，不記來源內容、作者、連結或例外原文。

離線測試 `python -m pytest`：使用匿名 DOM fixture、假 HTTP、假時鐘、本機暫存 bare git；`actionlint` 檢查 workflows。典藏與前端不在此 PR，A 合併並經 PM 驗收後另開 B。
