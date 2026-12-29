# 規格 25 PR 1：離線畫面驗收

使用 `tests/fixtures/one_sheet/report.json` 的虛構資料及暫存的假過刊，實際由新模板產生 HTML，Chromium 158 以 2 倍像素密度擷取。未連接真實 GitHub、Gemini 或筆記庫。截圖是人工審查證據，不是每日排程產物。

| 寬度 | 淺色 | 深色 |
| --- | --- | --- |
| 1280 | [頭版](front-1280-light.jpg) | [頭版](front-1280-dark.jpg) |
| 800 | [頭版](front-800-light.jpg) | [頭版](front-800-dark.jpg) |
| 390 | [頭版](front-390-light.jpg) | [頭版](front-390-dark.jpg) |
| 320 | [頭版](front-320-light.jpg) | [頭版](front-320-dark.jpg) |

1280、800 為整頁；390、320 為首屏。上表使用 4 主文、3 新論文、8 延伸文獻、4 過刊。
另附：[稀少資料](sparse-1280-light.jpg)、[長標題](long-320-dark.jpg)、[桌機內頁](article-1280-light.jpg)、[手機內頁](article-390-dark.jpg)、[桌機典藏](dialog-1280-dark.jpg)、[320 典藏](dialog-320-light.jpg)。

重跑離線測試：
```sh
python -m pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest
actionlint
```

可選擇已安裝的 Chromium，或以 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定路徑。未安裝時測試明確標示 skip；正式產生晨報不需要 Playwright。

## 美術審查修正回覆（2026-12-26）

以下使用同一份離線 fixture 的 3 主文（2 簡訊）、3 新論文、4 延伸文獻及 4 假過刊，確認過刊在左側時「學術」版標只與新論文內容等高。全頁截圖保留 2 倍像素密度；320×420 模擬手機鍵盤出現後的可視高度，不是真實手機鍵盤。

| 可視寬度 | 頭版 | 內頁 |
| --- | --- | --- |
| 1280（淺色） | [頭版](review-fixes/front-1280.jpg) | [頭條與摺疊數量](review-fixes/article-1280.jpg) |
| 390（深色） | [頭版](review-fixes/front-390.jpg) | [文獻與英文摘要](review-fixes/article-390.jpg) |

[320×420：標籤錯誤、輸入框與底部按鈕](review-fixes/dialog-error-320x420.jpg)。
實測錯誤區底端 215px、輸入框底端 267px，按鈕列起點 282px；輸入框保有焦點，兩者不被遮住。

## 內頁閱讀版定稿修正（2026-12-29）

以 `tests/test_one_sheet.py` 的 `reading_fixture` 虛構新聞與長英文摘要實際渲染，兩個摺疊區皆展開。Chromium 158、2 倍像素密度、全頁截圖；未連網或呼叫 Gemini。只修改內頁閱讀區，頭版、典藏視窗和原有路由維持原樣。

| 內頁 | 1280 淺色 | 390 淺色 | 390 深色 |
| --- | --- | --- | --- |
| 新聞 | [截圖](reading/news-1280-light.jpg) | [截圖](reading/news-390-light.jpg) | — |
| 延伸文獻（長英文摘要） | [截圖](reading/reference-1280-light.jpg) | [截圖](reading/reference-390-light.jpg) | [截圖](reading/reference-390-dark.jpg) |

離線瀏覽器測試涵蓋 1280、721、720、390、320 px 的實際計算字級、行高、閱讀欄／引文寬度、段落間距、摺疊區與頭版字級隔離；全部 49 項單頁測試通過。全套 `python -m pytest`：434 passed、1 warning（既有 anyio/pytest 相容性告警）；`actionlint`：exit 0，無輸出。
