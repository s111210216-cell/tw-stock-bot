import json
import math
import os
import pandas as pd
from datetime import datetime
from google import genai
from google.genai import types

# ==========================================
# 1. 你只需要改這 3 行（對應你原本的報表）
# ==========================================
REPORT_PATH = "tw_stock_history.csv"   # 你的報表檔路徑（CSV 或 JSON 都可以）
CODE_COL = "代號"                   # 股票代號欄位名
PRICE_COL = "收盤價"                # 收盤價欄位名

# ==========================================
# 2. 初始帳本基準（Day 14 盤後，之後可改讀 state.json）
# ==========================================
INITIAL_CAPITAL = 119464.0
STOP_LOSS_2603 = 251.50

AI_PORTFOLIO = {
    "0050": 324, "2603": 116,
    "6243": 1, "4133": 1, "8440": 1, "4142": 1, "2641": 1, "3686": 1,
}
AI_CASH = 21206.0

STATIC_PORTFOLIO = {
    "0050": 65, "009816": 2000, "00985A": 1100, "00991A": 78,
    "3481": 350, "5904": 7, "6147": 152,
    "2641": 1, "3686": 1, "4133": 1, "4142": 1, "4533": 1, "6243": 1, "8440": 1,
}

# ==========================================
# 3. 讀取報表並精準算帳
# ==========================================
def load_prices(path: str) -> tuple[dict, str]:
    if path.lower().endswith(".json"):
        df = pd.read_json(path)
    else:
        df = pd.read_csv(path, dtype={CODE_COL: str})

    df[CODE_COL] = (
        df[CODE_COL].astype(str).str.strip()
        .str.replace(".TWO", "", regex=False)
        .str.replace(".TW", "", regex=False)
    )
    df_latest = df.drop_duplicates(subset=[CODE_COL], keep="last")

    prices = {}
    for _, row in df_latest.iterrows():
        raw = str(row[PRICE_COL]).replace(",", "").strip()
        try:
            prices[row[CODE_COL]] = float(raw)
        except ValueError:
            continue

    # 順便取前 30 行文字給 Gemini 看籌碼（外資/投信買賣超）
    preview_text = df_latest.head(30).to_csv(index=False)
    return prices, preview_text

prices, market_snapshot = load_prices(REPORT_PATH)

ai_stock_val = sum(prices.get(k, 0) * v for k, v in AI_PORTFOLIO.items())
ai_total = ai_stock_val + AI_CASH
static_total = sum(prices.get(k, 0) * v for k, v in STATIC_PORTFOLIO.items())
diff = ai_total - static_total

p_2603 = prices.get("2603", 0)
stop_alert = "⚠️ 已跌破 251.50 停損防線！" if (0 < p_2603 < STOP_LOSS_2603) else "正常（高於防線）"

# ==========================================
# 4. 呼叫 Gemini API（強制回傳結構化理由）
# ==========================================
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

prompt = f"""
你是台股模擬操盤機器人，只負責做決策，不負責自己算帳。
請根據以下 Python 算好的精準數據，給出下一個交易日（T+1）的建議。

【今日精準帳本】
- AI 總淨值：{ai_total:,.2f} 元（現金 {AI_CASH:,.2f} 元）
- 靜態 14 檔對照組總淨值：{static_total:,.2f} 元
- 差距（AI - 靜態）：{diff:+,.2f} 元
- AI 目前持倉：{json.dumps(AI_PORTFOLIO, ensure_ascii=False)}
- 2603 長榮最新價：{p_2603} 元｜停損防線：{STOP_LOSS_2603} 元｜狀態：{stop_alert}

【交易規則】
- 來回硬成本約 0.585%，預期波動未達 2.36% 不輕易交易。
- 忽略 ETF 三大法人流向，未拆分自營商視為雜訊。
- 若 2603 收盤低於 251.50 必須全出。

【今日市場報表摘要】
{market_snapshot}

請嚴格輸出 JSON，包含：
- action: "BUY" / "SELL" / "HOLD"
- symbol: 股票代號（HOLD 時填 "NONE"）
- qty: 股數（HOLD 時填 0）
- reason: 一段清楚的決策理由
- cited_signals: 陣列，列出你參考的 2~3 條數據依據
- risk_note: 下一個交易日要注意的風險
"""

resp = client.models.generate_content(
    model="gemini-2.5-flash",
    contents=prompt,
    config=types.GenerateContentConfig(
        response_mime_type="application/json",
        temperature=0.2,
    ),
)

decision = json.loads(resp.text)

# ==========================================
# 5. 輸出每日戰報 daily_result.md
# ==========================================
signals_md = "\n".join(f"- {s}" for s in decision.get("cited_signals", []))
now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

report_md = f"""# 每日自動化戰報（{now_str}）

## 1. 精準帳本結算（由 Python 計算）
| 項目 | 金額（元） | 累計報酬率 |
|---|---|---|
| **AI 總淨值** | {ai_total:,.2f}（現金 {AI_CASH:,.2f}） | {(ai_total / INITIAL_CAPITAL - 1) * 100:+.2f}% |
| **靜態 14 檔對照組** | {static_total:,.2f} | {(static_total / INITIAL_CAPITAL - 1) * 100:+.2f}% |
| **AI vs 靜態差距** | **{diff:+,.2f}** | {(ai_total - static_total) / INITIAL_CAPITAL * 100:+.2f}% |

* **2603 長榮防線檢查**：最新價 `{p_2603}` 元（防線 `{STOP_LOSS_2603}` 元）→ {stop_alert}

## 2. Gemini 明日（T+1）決策
* **動作**：`{decision.get('action')}`
* **標的／股數**：`{decision.get('symbol')}` / `{decision.get('qty')}` 股
* **決策理由**：{decision.get('reason')}
* **參考數據依據**：
{signals_md}
* **風險提醒**：{decision.get('risk_note')}
"""

with open("daily_result.md", "w", encoding="utf-8") as f:
    f.write(report_md)

print("完成！已產出 daily_result.md")
