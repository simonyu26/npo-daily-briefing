# 規格 23 PR②：延伸文獻來源與 OpenAlex 存取

- 自目標日期年份減五年至目標年；搜尋送年份條件，回應與人工庫再檢查。已驗證庫免領域詞門檻，年、排除來源及去重仍適用。
- 主題分數 15 以上且符合既有即時領域門檻才能入選，核心 A／A2／B 先於非核心；核心 ISSN 合併查詢，未有合格核心才擴大。Semantic Scholar 只作放寬後備，非核心 DOI 還須用 Crossref 核對期刊及出版者。API 的 journal-article／journal metadata 並非每篇實際同儕審查的證明；已知排除出版者與通訊另列設定，未核驗或缺可辨識期刊資料時不當成可靠來源。
- `config/paper_sources.json`：15 刊，ISSN 校驗碼與別名檢查；B 組詞表獨立，不取代 REF 原有領域檢查。星期英文主題詞及標題/類型排除設定為 PR③ 打底，不在本 PR 實作 PAP 生成或選題。
- OpenAlex 搜尋、DOI 補摘要、典藏 OA PDF 共用 `scripts/openalex_client.py`；工作流程只注入 `OPENALEX_API_KEY` repository secret。沒有設定則不呼叫 OpenAlex，其餘來源照常。節流 0.75 秒、同一流程同查詢結果快取；429 明確短 Retry-After 最多重試一次，日額或第二次 429 當次停用，不超過既有研究時間。只記固定狀態與數量，不印 URL、例外、金鑰及內容。典藏維持原固定結果。
- 已移除靜態備援；找不到合格 REF 時依規格 21 產出實際 0～2 篇，不讓整份晨報停發。其他發布閘門維持。

## 來源核驗交接（尚未完成）

本次已允許少量唯讀盤點，但執行環境對 OpenAlex、Crossref 均無 HTTP 回應；沒有記錄實測結果、沒有取得 source ID。設定的 ISSN 依規格 23、公開期刊網站與 ISSN 登錄（例如 [Voluntas](https://www.cambridge.org/core/journals/voluntas/information/about-this-journal)、[Nonprofit Management & Leadership](https://www.onlinelibrary.wiley.com/journal/15427854)、[NVSQ](https://www.sagepub.com/shop/subscribe-to-a-journal/nonprofit-and-voluntary-sector-quarterly-200775)、[NPF](https://portal.issn.org/resource/ISSN/2154-3348)、[PMR](https://portal.issn.org/resource/ISSN/1471-9037)）；**不是 OpenAlex 實測核驗**。sourceId 留 null，程式使用 ISSN。PM 依 issue #48 回覆，以自己的執行環境補齊 15 刊 source ID、ISSN、近 30 天數量／有摘要比例與日期精度；不提供標題、DOI、URL 或金鑰。未取得之前不宣稱來源核驗通過；本 PR 保持草稿。

OpenAlex [ISSN OR filter 文件](https://help.openalex.org/api/filtering/) 支援合併查詢。所有 pytest 以合成假 metadata 回應驗證邊界及邏輯，fixtures 不代表實際盤點。
