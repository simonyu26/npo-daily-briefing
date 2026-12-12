# npo-daily-briefing

### Gemini 模型路由

預設 Stage-1 與合成都依序只使用 `gemini-3.8-flash`、`gemini-flash-latest`、`gemini-3.5-flash`，模型清單以每頁 1000 個、最多 10 頁讀取，成功取得時只嘗試清單中存在的模型；清單讀取失敗時依允許清單直接嘗試，完整清單為空或沒有匹配時才判 NO_ALLOWED_MODELS。可選填環境變數 `GEMINI_SYNTHESIS_MODELS`（逗號分隔）覆寫合成允許清單與順序；Actions 對應同名 repo 變數，預設不使用 Pro。404 模型在整次執行中略過，429 顯示「額度不足」，MAX_TOKENS 回應直接切換下一模型，不使用截斷內容。兩階段輸出上限為 32768 tokens。
