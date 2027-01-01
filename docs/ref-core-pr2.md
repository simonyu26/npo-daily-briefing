# 規格 23 PR②：延伸文獻來源與 OpenAlex 存取

- 自目標日期年份減五年至目標年；搜尋送年份條件，回應與人工庫再檢查。已驗證庫免領域詞門檻，年、排除來源及去重仍適用。
- 主題分數 15 以上且符合既有即時領域門檻才能入選，核心 A／A2／B 先於非核心；核心 ISSN 合併查詢，未有合格核心才擴大。Semantic Scholar 只作放寬後備，非核心 DOI 還須用 Crossref 核對期刊及出版者。API 的 journal-article／journal metadata 並非每篇實際同儕審查的證明；已知排除出版者與通訊另列設定，未核驗或缺可辨識期刊資料時不當成可靠來源。
- `config/paper_sources.json`：15 刊，ISSN 校驗碼與別名檢查；B 組詞表獨立，不取代 REF 原有領域檢查。星期英文主題詞及標題/類型排除設定為 PR③ 打底，不在本 PR 實作 PAP 生成或選題。
- OpenAlex 搜尋、DOI 補摘要、典藏 OA PDF 共用 `scripts/openalex_client.py`；工作流程只注入 `OPENALEX_API_KEY` repository secret。沒有設定則不呼叫 OpenAlex，其餘來源照常。節流 0.75 秒、同一流程同查詢結果快取；429 明確短 Retry-After 最多重試一次，日額或第二次 429 當次停用，不超過既有研究時間。只記固定狀態與數量，不印 URL、例外、金鑰及內容。典藏維持原固定結果。
- 已移除靜態備援；找不到合格 REF 時依規格 21 產出實際 0～2 篇，不讓整份晨報停發。其他發布閘門維持。

## 來源核驗交接（2026-12-31 已收到 PM 與工程顧問盤點）

PM 於 issue #48 最新盤點（12/1–12/31，未帶金鑰）與工程顧問於 PR #53 提供 15 刊的公開 OpenAlex 實查。設定檔的 `metadataAudit` 與 `tests/fixtures/ref_core/pm_audit.json` 保留去識別計數；15 刊 source ID 與五個 ISSN 別名已補齊。這是 PM／工程顧問提供的證據，本次修正不重查 API 或聲稱已測正式金鑰。近月 article、有摘要與月初日期計數供後續 PR③ 判斷，月初疑似占位日期要以 Crossref date-parts 核對，不猜補日。排除 paratext、erratum、editorial 等非研究論文。IRPNM 摘要少屬正常。

OpenAlex ISSN 合併查詢與已核驗的來源識別相容。所有程式行為測試使用離線假 API metadata；盤點 fixture 只有已公開的來源識別與統計，不帶單篇篇名、DOI、網址及金鑰。正式金鑰及第一期真實出刊仍待 PM 觀察。
