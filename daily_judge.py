import json
import os
import time
from datetime import datetime
import pandas as pd
from google import genai
from google.genai import types

# ==========================================
# 1. 資料來源與欄位設定
# ==========================================
REPORT_PATH = "tw_stock_history.csv"
DATE_COL = "date"
CODE_COL = "code"
PRICE_COL = "close"

# ==========================================
# 2. Day 14（2026/12/24 收盤）基準常數
# ==========================================
INITIAL_CAPITAL = 119464.0
STOP_LOSS_2603 = 251.50
AI_CASH = 21206.0

AI_PORTFOLIO = {
    "0050": 324, "2603": 116,
    "6243": 1, "4133": 1, "8440": 1, "4142": 1, "2641": 1, "3686": 1,
}

STATIC_PORTFOLIO = {
    "0050": 65, "009816": 2000, "00985A": 1100, "00991A": 78,
    "3481": 350, "5904": 7, "6147": 152,
    "2641": 1, "3686": 1, "4133": 1, "4142": 1, "4533": 1, "6243": 1, "8440": 1,
}

# ==========================================
# 3. 讀取 CSV（防掉前導零 + 鎖定最新交易日）
# ==========================================
df = pd.read_csv(REPORT_PATH, dtype={CODE_COL: str, DATE_COL: str})
df[CODE_COL] = (
    df[CODE_COL]
    .str.strip()
    .str.replace(".TWO", "", regex=False)
    .str.replace(".TW", "", regex=False)
)
df[DATE_COL] = df[DATE_COL].str.strip()

latest_date = df[DATE_COL].max()
df_latest = df[df[DATE_COL] == latest_date].copy()
df_latest = df_latest.drop_duplicates(subset=[CODE_COL], keep="last")

prices = {}
for _, row in df_latest.iterrows():
    try:
        prices[row[CODE_COL]] = float(str(row[PRICE_COL]).replace(",", "").strip())
    except ValueError:
        continue

all_needed = set(AI_PORTFOLIO.keys()) | set(STATIC_PORTFOLIO.keys())
missing_codes = sorted(all_needed - set(prices.keys()))
if missing_codes:
    print(f"⚠️ 警告：最新交易日 {latest_date} 缺少以下標的收盤價：{missing_codes}")

keep_cols = [
    DATE_COL, CODE_COL, "name", "open", "high", "low", PRICE_COL, "change",
    "volume_shares", "foreign_net_shares", "trust_net_shares",
    "dealer_net_shares", "total_inst_net_shares",
]
available_cols = [c for c in keep_cols if c in df_latest.columns]
market_snapshot = df_latest[available_cols].to_csv(index=False)

# ==========================================
# 4. Python 精準算帳與硬性風控
# ==========================================
ai_stock_val = sum(prices.get(k, 0.0) * v for k, v in AI_PORTFOLIO.items())
ai_total = ai_stock_val + AI_CASH
ai_return_pct = (ai_total - INITIAL_CAPITAL) / INITIAL_CAPITAL * 100

static_total = sum(prices.get(k, 0.0) * v for k, v in STATIC_PORTFOLIO.items())
static_return_pct = (static_total - INITIAL_CAPITAL) / INITIAL_CAPITAL * 100

gap = ai_total - static_total
p_2603 = prices.get("2603", 0.0)
stop_loss_triggered = 0 < p_2603 < STOP_LOSS_2603
stop_alert = (
    f"⚠️ 觸發停損！2603 收盤 {p_2603:.2f} < 防線 {STOP_LOSS_2603:.2f}"
    if stop_loss_triggered
    else f"正常（2603 收盤 {p_2603:.2f} >= 防線 {STOP_LOSS_2603:.2f}）"
)

calc_summary = (
    f"資料基準日：{latest_date}\n"
    f"初始本金：{INITIAL_CAPITAL:,.2f} 元\n"
    f"AI 股票市值：{ai_stock_val:,.2f} 元｜現金：{AI_CASH:,.2f} 元\n"
    f"AI 總淨值：{ai_total:,.2f} 元（報酬率 {ai_return_pct:+.2f}%）\n"
    f"靜態 14 檔總淨值：{static_total:,.2f} 元（報酬率 {static_return_pct:+.2f}%）\n"
    f"AI vs 靜態差距：{gap:+,.2f} 元\n"
    f"2603 停損檢查：{stop_alert}\n"
    f"缺價警示：{missing_codes if missing_codes else '無'}"
)
print(calc_summary)

# ==========================================
# 5. 呼叫 Gemini API（含自動重試與 503 保底）
# ==========================================
api_key = os.environ.get("GEMINI_API_KEY")
if not api_key:
    raise RuntimeError("❌ 找不到環境變數 GEMINI_API_KEY")

client = genai.Client(api_key=api_key)

prompt = f"""
你是「AI 自主輪動股票機器人」20 天挑戰賽的決策核心，目前賽程進入最後倒數階段。
請嚴格依據以下 Python 精算結果與最新交易日籌碼（含三大法人買賣超），評估明日（T+1）是否調整部位。
紀律要求：
1. 禁止編造未出現的股價或籌碼數字。
2. 若 2603 觸發停損防線（{STOP_LOSS_2603}），必須優先考量風險控管。
3. 考慮零股交易手續費與證交稅成本，避免無意義頻繁換股。

請嚴格輸出 JSON：
- action: "BUY" / "SELL" / "HOLD"
- symbol: 股票代號（HOLD 時填 "NONE"）
- qty: 股數（HOLD 時填 0）
- confidence: 0.0 到 1.0 之間的信心分數
- reason: 簡明清楚的 T+1 決策理由
- cited_signals: 陣列，列出 2~3 條直接引用自下表數字的依據（含收盤價或法人買賣超）
- risk_note: 下一個交易日的關鍵觀察價位或風險

【目前持倉】
AI_PORTFOLIO = {json.dumps(AI_PORTFOLIO, ensure_ascii=False)}
AI_CASH = {AI_CASH}

【Python 精算帳本與風控】
{calc_summary}

【{latest_date} 15 檔股票池行情與三大法人籌碼】
{market_snapshot}
"""

decision = None
last_err = None

for attempt in range(1, 4):
    try:
        print(f"呼叫 Gemini API（第 {attempt} 次嘗試）...")
        resp = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        decision = json.loads(resp.text)
        break
    except Exception as e:
        last_err = e
        print(f"⚠️ 第 {attempt} 次呼叫失敗：{e}")
        if attempt < 3:
            wait_sec = attempt * 10
            print(f"等待 {wait_sec} 秒後自動重試...")
            time.sleep(wait_sec)

if decision is None:
    decision = {
        "action": "HOLD",
        "symbol": "NONE",
        "qty": 0,
        "confidence": 0.0,
        "reason": f"Gemini API 連續 3 次暫時無法連線（可能為伺服器高負載 503），本日維持原部位。錯誤摘要：{last_err}",
        "cited_signals": ["本次僅完成 Python 確定性帳本與停損風控計算"],
        "risk_note": f"請人工確認 2603 長榮是否跌破停損防線 {STOP_LOSS_2603}。",
    }

# ==========================================
# 6. 輸出戰報 daily_result.md
# ==========================================
now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
signals_md = "\n".join(f"- {s}" for s in decision.get("cited_signals", []))
fence = chr(96) * 3

report_lines = [
    f"# 每日自動化戰報（基準日：{latest_date}｜產出：{now_str}）",
    "",
    "## 1. Python 精算帳本與硬性風控",
    f"{fence}text",
    calc_summary,
    fence,
    "",
    "## 2. Gemini T+1 決策",
    f"* **動作**：`{decision.get('action')}`",
    f"* **標的／股數**：`{decision.get('symbol')}` / `{decision.get('qty')}` 股",
    f"* **信心分數**：`{decision.get('confidence')}`",
    f"* **決策理由**：{decision.get('reason')}",
    "* **引用數據依據**：",
    signals_md,
    f"* **風險提醒**：{decision.get('risk_note')}",
    "",
]

with open("daily_result.md", "w", encoding="utf-8") as f:
    f.write("\n".join(report_lines))

print("✅ 完成！已產出 daily_result.md")
