import csv
import json
import os
import re
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import requests

# ====== 監控清單（14 檔挑戰賽標的 + 2603 長榮）======
WATCHLIST: Dict[str, str] = {
    "0050": "元大台灣50",
    "009816": "凱基台灣TOP50",
    "00985A": "主動野村台灣50",
    "00991A": "主動復華未來50",
    "3481": "群創",
    "6147": "頎邦",
    "5904": "寶雅*",
    "2603": "長榮",
    "2641": "正德",
    "3686": "達能",
    "4133": "亞諾法",
    "4142": "國光生",
    "4533": "協易機",
    "6243": "迅杰",
    "8440": "綠電",
}

TWSE_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
TPEX_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes"
FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

TW_TZ = timezone(timedelta(hours=8))
HISTORY_CSV = Path("tw_stock_history.csv")
REPORT_MD = Path("latest_report.md")
SNAPSHOT_JSON = Path("latest_snapshot.json")

CSV_FIELDS = [
    "date",
    "code",
    "name",
    "market",
    "open",
    "high",
    "low",
    "close",
    "change",
    "volume_shares",
    "source",
    "foreign_net_shares",
    "trust_net_shares",
    "dealer_net_shares",
    "total_inst_net_shares",
    "note",
]


def parse_roc_or_iso_date(raw: object) -> Optional[str]:
    if not raw:
        return None
    s = str(raw).strip()
    m_iso = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})", s)
    if m_iso:
        y, m, d = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        return f"{y:04d}-{m:02d}-{d:02d}"
    digits = re.sub(r"\D", "", s)
    if len(digits) == 8:
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:8]}"
    if len(digits) == 7:
        y = int(digits[:3]) + 1911
        return f"{y:04d}-{int(digits[3:5]):02d}-{int(digits[5:7]):02d}"
    if len(digits) == 6:
        y = int(digits[:2]) + 1911
        return f"{y:04d}-{int(digits[2:4]):02d}-{int(digits[4:6]):02d}"
    return None


def to_float(raw: object) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip().replace(",", "").replace("+", "")
    if s in ("", "-", "--", "---", "----", "N/A", "除息", "除權"):
        return None
    if s.startswith("X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def to_int(raw: object) -> Optional[int]:
    val = to_float(raw)
    if val is None:
        return None
    return int(round(val))


def fetch_json(url: str, params: Optional[dict] = None, retries: int = 3) -> Optional[object]:
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            resp = requests.get(url, params=params, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            return resp.json()
        except Exception as exc:
            last_err = exc
            print(f"[重試 {attempt}/{retries}] 抓取失敗 {url}: {exc}")
            if attempt < retries:
                time.sleep(2 * attempt)
    print(f"[錯誤] 無法取得資料 {url}: {last_err}")
    return None


def detect_majority_date(rows: list, keys: Tuple[str, ...]) -> Optional[str]:
    counts: Counter = Counter()
    for row in rows:
        if not isinstance(row, dict):
            continue
        for k in keys:
            d = parse_roc_or_iso_date(row.get(k))
            if d:
                counts[d] += 1
                break
    return counts.most_common(1)[0][0] if counts else None


def fetch_twse_quotes(target_date: str) -> Tuple[Optional[str], Dict[str, dict]]:
    data = fetch_json(TWSE_URL)
    if not isinstance(data, list) or not data:
        return None, {}
    api_date = detect_majority_date(data, ("Date", "日期"))
    if api_date != target_date:
        print(f"[TWSE] 日期不符：官方回傳 {api_date}，目標 {target_date}")
        return api_date, {}
    result: Dict[str, dict] = {}
    for row in data:
        code = str(row.get("Code", "")).strip()
        if code not in WATCHLIST:
            continue
        close = to_float(row.get("ClosingPrice"))
        result[code] = {
            "date": api_date,
            "code": code,
            "name": str(row.get("Name", WATCHLIST[code])).strip() or WATCHLIST[code],
            "market": "上市",
            "open": to_float(row.get("OpeningPrice")),
            "high": to_float(row.get("HighestPrice")),
            "low": to_float(row.get("LowestPrice")),
            "close": close,
            "change": str(row.get("Change", "")).strip(),
            "volume_shares": to_int(row.get("TradeVolume")),
            "source": "TWSE_OpenAPI",
            "note": "" if close is not None else "無成交或無收盤價",
        }
    return api_date, result


def fetch_tpex_quotes(target_date: str) -> Tuple[Optional[str], Dict[str, dict]]:
    data = fetch_json(TPEX_URL)
    if not isinstance(data, list) or not data:
        return None, {}
    api_date = detect_majority_date(data, ("Date", "日期"))
    if api_date != target_date:
        print(f"[TPEx] 日期不符：官方回傳 {api_date}，目標 {target_date}")
        return api_date, {}
    result: Dict[str, dict] = {}
    for row in data:
        code = str(row.get("SecuritiesCompanyCode") or row.get("Code") or "").strip()
        if code not in WATCHLIST:
            continue
        close = to_float(row.get("Close") or row.get("ClosingPrice"))
        result[code] = {
            "date": api_date,
            "code": code,
            "name": str(row.get("CompanyName") or row.get("Name") or WATCHLIST[code]).strip(),
            "market": "上櫃",
            "open": to_float(row.get("Open")),
            "high": to_float(row.get("High")),
            "low": to_float(row.get("Low")),
            "close": close,
            "change": str(row.get("Change", "")).strip(),
            "volume_shares": to_int(row.get("TradingShares")),
            "source": "TPEx_OpenAPI",
            "note": "" if close is not None else "無成交或無收盤價",
        }
    return api_date, result


def fetch_finmind_price(code: str, target_date: str, token: str) -> Optional[dict]:
    params = {
        "dataset": "TaiwanStockPrice",
        "data_id": code,
        "start_date": target_date,
        "end_date": target_date,
    }
    if token:
        params["token"] = token
    payload = fetch_json(FINMIND_URL, params=params, retries=2)
    if not isinstance(payload, dict) or payload.get("status") != 200:
        return None
    for item in payload.get("data") or []:
        if item.get("date") == target_date:
            close = to_float(item.get("close"))
            return {
                "date": target_date,
                "code": code,
                "name": WATCHLIST[code],
                "market": "FinMind補齊",
                "open": to_float(item.get("open")),
                "high": to_float(item.get("max")),
                "low": to_float(item.get("min")),
                "close": close,
                "change": str(item.get("spread", "")),
                "volume_shares": to_int(item.get("Trading_Volume")),
                "source": "FinMind_API",
                "note": "官方表缺漏，改用 FinMind 核實" if close is not None else "無成交",
            }
    return None


def fetch_finmind_inst(code: str, target_date: str, token: str) -> Optional[dict]:
    params = {
        "dataset": "TaiwanStockInstitutionalInvestorsBuySell",
        "data_id": code,
        "start_date": target_date,
        "end_date": target_date,
    }
    if token:
        params["token"] = token
    payload = fetch_json(FINMIND_URL, params=params, retries=2)
    if not isinstance(payload, dict) or payload.get("status") != 200:
        return None
    items = [x for x in (payload.get("data") or []) if x.get("date") == target_date]
    if not items:
        return None
    foreign = trust = dealer = 0
    for item in items:
        name = item.get("name", "")
        net = (to_int(item.get("buy", 0)) or 0) - (to_int(item.get("sell", 0)) or 0)
        if name in ("Foreign_Investor", "Foreign_Dealer_Self"):
            foreign += net
        elif name == "Investment_Trust":
            trust += net
        elif name in ("Dealer_self", "Dealer_Hedging"):
            dealer += net
    return {
        "foreign_net_shares": foreign,
        "trust_net_shares": trust,
        "dealer_net_shares": dealer,
        "total_inst_net_shares": foreign + trust + dealer,
    }


def fmt_num(val: object, digits: int = 2) -> str:
    f = to_float(val)
    if f is None:
        return "—"
    return f"{f:.{digits}f}"


def fmt_change(raw: object) -> str:
    f = to_float(raw)
    if f is None:
        s = str(raw).strip()
        return s if s else "—"
    return f"{f:+.2f}"


def fmt_lot(shares: object) -> str:
    val = to_int(shares)
    if val is None:
        return "—"
    return f"{val / 1000:+.1f} 張"


def load_history() -> Dict[Tuple[str, str], dict]:
    records: Dict[Tuple[str, str], dict] = {}
    if not HISTORY_CSV.exists():
        return records
    with HISTORY_CSV.open("r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            key = (row.get("date", ""), row.get("code", ""))
            if key[0] and key[1]:
                records[key] = row
    return records


def save_history(records: Dict[Tuple[str, str], dict]) -> None:
    rows = sorted(records.values(), key=lambda r: (r["date"], r["code"]))
    with HISTORY_CSV.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for r in rows:
            writer.writerow({k: r.get(k, "") for k in CSV_FIELDS})


def build_markdown(
    target_date: str,
    run_time_str: str,
    twse_date: Optional[str],
    tpex_date: Optional[str],
    rows: List[dict],
    is_trading_day: bool,
    warning_msg: str = "",
) -> str:
    lines = [
        f"## 台股盤後正式結算快照（{target_date}）",
        f"- 執行時間（台北）：`{run_time_str}`",
        f"- TWSE 官方日期：`{twse_date or '未取得'}`｜TPEx 官方日期：`{tpex_date or '未取得'}`",
    ]
    if warning_msg:
        lines.append(f"- 狀態提醒：{warning_msg}")
    if not is_trading_day:
        lines.append("")
        lines.append("今日非交易日或官方尚未完成結算，本次**不寫入**歷史 CSV，絕不使用舊收盤價。")
        return "\n".join(lines) + "\n"

    lines += [
        "",
        "| 代號 | 名稱 | 市場 | 收盤價 | 漲跌 | 成交量（股） | 外資 | 投信 | 自營商 | 來源／備註 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for r in rows:
        vol_val = to_int(r.get("volume_shares"))
        vol_str = f"{vol_val:,}" if vol_val is not None else "—"
        note = r.get("note") or ""
        src = r.get("source") or "—"
        src_note = f"{src}（{note}）" if note else src
        lines.append(
            f"| `{r['code']}` | {r['name']} | {r.get('market', '—')} | "
            f"**{fmt_num(r.get('close'))}** | {fmt_change(r.get('change'))} | {vol_str} | "
            f"{fmt_lot(r.get('foreign_net_shares'))} | {fmt_lot(r.get('trust_net_shares'))} | "
            f"{fmt_lot(r.get('dealer_net_shares'))} | {src_note} |"
        )
    lines.append("")
    lines.append("*(直接整段複製以上表格貼給 AI，即可執行當日零誤差結算。)*")
    return "\n".join(lines) + "\n"


def main() -> None:
    now_tw = datetime.now(TW_TZ)
    target_date = os.getenv("TARGET_DATE", "").strip() or now_tw.strftime("%Y-%m-%d")
    run_time_str = now_tw.strftime("%Y-%m-%d %H:%M:%S")
    token = os.getenv("FINMIND_TOKEN", "").strip()
    fetch_inst = os.getenv("FETCH_INST", "1").strip() == "1"

    print(f"=== 開始收集 {target_date}（執行時間 {run_time_str}）===")
    twse_date, twse_map = fetch_twse_quotes(target_date)
    tpex_date, tpex_map = fetch_tpex_quotes(target_date)

    combined: Dict[str, dict] = {}
    combined.update(twse_map)
    combined.update(tpex_map)

    history = load_history()
    existing_today = {
        code: history[(target_date, code)]
        for code in WATCHLIST
        if (target_date, code) in history
    }

    if twse_date != target_date and tpex_date != target_date and not existing_today:
        msg = "官方兩市日期皆與目標日不符，判定為休市日或尚未結算。"
        print(msg)
        md = build_markdown(target_date, run_time_str, twse_date, tpex_date, [], False, msg)
        summary_path = os.getenv("GITHUB_STEP_SUMMARY")
        if summary_path:
            with Path(summary_path).open("a", encoding="utf-8") as sf:
                sf.write(md)
        return

    final_rows: List[dict] = []
    warnings: List[str] = []

    for code, default_name in WATCHLIST.items():
        row = combined.get(code)
        if not row and code in existing_today and existing_today[code].get("close"):
            row = dict(existing_today[code])
        if not row:
            time.sleep(0.3)
            fm_price = fetch_finmind_price(code, target_date, token)
            if fm_price:
                row = fm_price
            else:
                row = {
                    "date": target_date,
                    "code": code,
                    "name": default_name,
                    "market": "待確認",
                    "open": "",
                    "high": "",
                    "low": "",
                    "close": "",
                    "change": "",
                    "volume_shares": "",
                    "source": "MISSING",
                    "note": "未查得當日資料，請人工複核",
                }
                warnings.append(f"{code} 缺漏")
        elif row.get("close") in (None, ""):
            time.sleep(0.3)
            fm_price = fetch_finmind_price(code, target_date, token)
            if fm_price and fm_price.get("close") is not None:
                row["close"] = fm_price["close"]
                row["source"] = f"{row['source']}+FinMind"
                row["note"] = "官方價空值，以 FinMind 補齊"

        prev = existing_today.get(code, {})
        for k in (
            "foreign_net_shares",
            "trust_net_shares",
            "dealer_net_shares",
            "total_inst_net_shares",
        ):
            row.setdefault(k, prev.get(k, ""))

        if fetch_inst:
            time.sleep(0.3)
            inst = fetch_finmind_inst(code, target_date, token)
            if inst:
                row.update(inst)

        clean_row = {k: ("" if row.get(k) is None else row.get(k)) for k in CSV_FIELDS}
        history[(target_date, code)] = clean_row
        final_rows.append(clean_row)

    save_history(history)
    SNAPSHOT_JSON.write_text(
        json.dumps(
            {
                "target_date": target_date,
                "run_time_tw": run_time_str,
                "twse_date": twse_date,
                "tpex_date": tpex_date,
                "rows": final_rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    warning_msg = "；".join(warnings) if warnings else "15 檔全部順利核實"
    md = build_markdown(target_date, run_time_str, twse_date, tpex_date, final_rows, True, warning_msg)
    REPORT_MD.write_text(md, encoding="utf-8")

    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        with Path(summary_path).open("a", encoding="utf-8") as sf:
            sf.write(md)

    print(md)


if __name__ == "__main__":
    main()
