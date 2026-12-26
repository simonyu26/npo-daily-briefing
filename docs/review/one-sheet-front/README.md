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
