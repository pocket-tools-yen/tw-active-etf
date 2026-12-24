import requests
import json
import re
import os
import time
import glob
import calendar
import urllib3
from datetime import datetime, date, timedelta
from concurrent.futures import ThreadPoolExecutor, as_completed
from bs4 import BeautifulSoup

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm",
}

# 基準 27 檔主動式台股 ETF 主檔：(名稱, 投信, 配息頻率)
BASE_ETF_MAP = {
    "00980A": ("主動野村臺灣優選", "野村投信", "季配"),
    "00982A": ("主動群益台灣強棒", "群益投信", "季配"),
    "00981A": ("主動統一台股增長", "統一投信", "季配"),
    "00984A": ("主動安聯台灣高息", "安聯投信", "季配"),
    "00985A": ("主動野村台灣50",   "野村投信", "半年配"),
    "00991A": ("主動復華未來50",   "復華投信", "半年配"),
    "00987A": ("主動台新優勢成長", "台新投信", "年配"),
    "00992A": ("主動群益科技創新", "群益投信", "季配"),
    "00994A": ("主動第一金台股優", "第一金投信", "季配"),
    "00995A": ("主動中信台灣卓越", "中信投信", "季配"),
    "00993A": ("主動安聯台灣",     "安聯投信", "年配"),
    "00996A": ("主動兆豐台灣豐收", "兆豐投信", "季配"),
    "00400A": ("主動國泰動能高息", "國泰投信", "月配"),
    "00401A": ("主動摩根台灣鑫收", "摩根投信", "月配"),
    "00999A": ("主動野村臺灣高息", "野村投信", "季配"),
    "00403A": ("主動統一升級50",   "統一投信", "季配"),
    "00404A": ("主動聯博動能50",   "聯博投信", "季配"),
    "00405A": ("主動富邦台灣龍耀", "富邦投信", "季配"),
    "00406A": ("主動中信台灣收益", "中信投信", "月配"),
    "00407A": ("主動凱基台灣",     "凱基投信", "不配息"),
    "00408A": ("主動第一金優股息", "第一金投信", "季配"),
    "00410A": ("主動永豐科技趨勢", "永豐投信", "半年配"),
    "00415A": ("主動群益核心50",   "群益投信", "季配"),
    "00416A": ("主動台新臺灣中小", "台新投信", "季配"),
    "00413A": ("主動玉山關鍵科技", "玉山投信", "季配"),
    "00418A": ("主動復華台灣新星", "復華投信", "不配息"),
    "00419A": ("主動施羅德台灣AI", "施羅德投信", "季配"),
}

HISTORY_DIR = "history"
HISTORY_BASE_FILE = "history_base.json"
OUTPUT_FILE = "etf_data.json"
TDCC_URL = "https://www.tdcc.com.tw/portal/zh/smWeb/qryStock"

# ==========================================
# 共用工具函式
# ==========================================
def safe_float(val):
    if val is None:
        return None
    s = str(val).replace(",", "").replace("%", "").replace("NT$", "").replace("TWD", "").strip()
    if not s or s.upper().startswith(("N/A", "NAN", "NONE")) or s in ("-", "--"):
        return None
    m = re.match(r'^([+-]?\d+(?:\.\d+)?)', s)
    return float(m.group(1)) if m else None

def norm_date(s):
    m = re.search(r'(202\d)[/\-]?(\d{2})[/\-]?(\d{2})', str(s or ""))
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}" if m else ""

def roc_to_iso(s):
    s = str(s or "").strip()
    m = re.match(r'^(\d{2,3})[/\-](\d{1,2})[/\-](\d{1,2})$', s)
    if m:
        y = int(m.group(1)) + 1911
        return f"{y:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return norm_date(s)

def subtract_months(d: date, months: int) -> date:
    y = d.year
    m = d.month - months
    while m <= 0:
        m += 12
        y -= 1
    last_day = calendar.monthrange(y, m)[1]
    return date(y, m, min(d.day, last_day))

def find_on_or_before(sorted_dates, target_iso):
    ans = None
    for d in sorted_dates:
        if d <= target_iso:
            ans = d
        else:
            break
    return ans

def find_strictly_before(sorted_dates, target_iso):
    ans = None
    for d in sorted_dates:
        if d < target_iso:
            ans = d
        else:
            break
    return ans

def find_on_or_after(sorted_dates, target_iso):
    for d in sorted_dates:
        if d >= target_iso:
            return d
    return None

def norm_div_freq(raw_text, fallback=""):
    t = str(raw_text or "").strip()
    if "半年" in t: return "半年配"
    if "月配" in t or "每月" in t: return "月配"
    if "季配" in t or "每季" in t: return "季配"
    if "年配" in t or "每年" in t: return "年配"
    if "不配" in t or "無配" in t: return "不配息"
    return fallback

def get_with_retry(sess, url, retries=2, timeout=15):
    for attempt in range(retries + 1):
        try:
            r = sess.get(url, timeout=timeout, verify=False)
            if r.status_code == 200:
                r.encoding = "utf-8"
                return r
            time.sleep(1.0 * (attempt + 1))
        except Exception:
            time.sleep(1.0 * (attempt + 1))
    return None

def load_history_base():
    if os.path.exists(HISTORY_BASE_FILE):
        try:
            with open(HISTORY_BASE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                data.setdefault("tdcc", {})
                data.setdefault("benchmark", {"tr": {}, "price": {}})
                data.setdefault("fetched_index_months", [])
                return data
        except Exception:
            pass
    return {"tdcc": {}, "benchmark": {"tr": {}, "price": {}}, "fetched_index_months": []}

def save_history_base(base):
    with open(HISTORY_BASE_FILE, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)

# ==========================================
# 1. 證交所名單與行情（含單日單位數增減 d ＋ 盤後官方收盤價）
# ==========================================
def sync_etf_registry(sess):
    etf_list = [(c, v[0], v[1], v[2]) for c, v in BASE_ETF_MAP.items()]
    known = set(BASE_ETF_MAP.keys())
    try:
        r = get_with_retry(sess, "https://www.twse.com.tw/rwd/zh/ETF/domestic?response=json")
        if r:
            for row in r.json().get("data", []):
                code = str(row[0]).strip()
                name = str(row[1]).strip()
                mgmt = str(row[2]).strip()
                if ("主動" in mgmt or code.endswith("A")) and code not in known:
                    etf_list.append((code, name, "新掛牌投信", ""))
                    known.add(code)
                    print(f"  🆕 偵測到新掛牌主動式台股 ETF：{code} {name}")
    except Exception as e:
        print(f"  ⚠️ 證交所名單同步略過（沿用基準 27 檔）: {e}")
    return etf_list

def fetch_twse_market(sess, codes):
    market = {c: {} for c in codes}
    r = get_with_retry(sess, "https://mis.twse.com.tw/stock/data/all_etf.txt")
    if r:
        for grp in r.json().get("a1", []):
            if not isinstance(grp, dict):
                continue
            for it in grp.get("msgArray", []):
                c = str(it.get("a", "")).strip()
                if c in market:
                    units = safe_float(it.get("c"))
                    units_diff = safe_float(it.get("d"))
                    price = safe_float(it.get("e"))
                    nav = safe_float(it.get("f"))
                    prev_nav = safe_float(it.get("h"))
                    nav_ref = nav or prev_nav
                    market[c].update({
                        "price": price,
                        "nav": nav,
                        "prev_nav": prev_nav,
                        "nav_chg_pct": round((nav - prev_nav) / prev_nav * 100, 2) if (nav and prev_nav) else None,
                        "prem_disc_pct": safe_float(it.get("g")),
                        "units": units,
                        "units_diff_1d": units_diff,
                        "aum_billion": round((units * nav_ref) / 1e8, 2) if (units and nav_ref) else None,
                        "market_date": norm_date(it.get("i", "")),
                        "market_time": it.get("j", ""),
                    })

    r2 = get_with_retry(sess, "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL")
    if r2:
        for row in r2.json():
            c = str(row.get("Code", "")).strip()
            if c in market:
                market[c]["volume_shares"] = safe_float(row.get("TradeVolume"))
                close_p = safe_float(row.get("ClosingPrice"))
                if close_p is not None:
                    market[c]["close_price"] = close_p
                if market[c].get("price") is None:
                    market[c]["price"] = close_p
    return market

def resolve_settled_market(mkt, nav_hist, benchmark_end_iso):
    """
    鎖定「最後一個已收盤交易日（benchmark_end_iso）」的官方結算口徑：
    - 若 MIS 介面已換日（market_date > benchmark_end_iso，例如隔日早上 08:45 後或盤中執行）：
      * MIS 的 units(c) 與 units_diff_1d(d) 為昨日最新申贖後已發行單位數
      * MIS 的 prev_nav(h) 為昨日官方結算淨值（整天盤中不跳動）；絕不使用今日盤中預估淨值 nav(f)
      * 收盤市價優先採用 STOCK_DAY_ALL 盤後官方收盤價 close_price
      * 前前日結算淨值取自 MoneyDJ 歷史淨值 nav_hist（嚴格早於 benchmark_end_iso 之最新交易日）
    - 若為當日盤後執行（market_date <= benchmark_end_iso）：
      * 沿用當日收盤市價與淨值
    """
    res = dict(mkt or {})
    nav_dates = sorted((nav_hist or {}).keys())
    m_date = res.get("market_date", "")
    is_next_day_rollover = bool(m_date and benchmark_end_iso and m_date > benchmark_end_iso)

    settled_date = benchmark_end_iso or m_date or (nav_dates[-1] if nav_dates else "")
    prev_nav_date = find_strictly_before(nav_dates, settled_date) if settled_date else None
    hist_curr_nav = nav_hist.get(settled_date) if settled_date else None
    hist_prev_nav = nav_hist.get(prev_nav_date) if prev_nav_date else None

    if is_next_day_rollover:
        settled_nav = res.get("prev_nav") or hist_curr_nav
        settled_prev_nav = hist_prev_nav
        settled_price = res.get("close_price") if res.get("close_price") is not None else res.get("price")
    else:
        settled_nav = hist_curr_nav or res.get("nav") or res.get("prev_nav")
        settled_prev_nav = hist_prev_nav or res.get("prev_nav")
        settled_price = res.get("close_price") if res.get("close_price") is not None else res.get("price")

    units = res.get("units")
    res["market_date"] = settled_date
    res["prev_settled_date"] = prev_nav_date or ""
    res["price"] = settled_price
    res["nav"] = settled_nav
    res["prev_nav"] = settled_prev_nav
    res["nav_chg_pct"] = (
        round((settled_nav - settled_prev_nav) / settled_prev_nav * 100.0, 2)
        if (settled_nav and settled_prev_nav) else None
    )
    if settled_price is not None and settled_nav:
        res["prem_disc_pct"] = round((settled_price - settled_nav) / settled_nav * 100.0, 2)
    if units and settled_nav:
        res["aum_billion"] = round((units * settled_nav) / 1e8, 2)
    return res

# ==========================================
# 2. 官方台灣加權指數（含息 MFI94U ＋ 不含息 FMTQIK）
# ==========================================
def sync_taiex_benchmarks(sess, base):
    print("📈 同步官方台灣加權指數（含息 MFI94U ＋ 不含息 FMTQIK）...")
    today = date.today()
    cur_ym = f"{today.year:04d}{today.month:02d}"
    prev_m = subtract_months(today, 1)
    prev_ym = f"{prev_m.year:04d}{prev_m.month:02d}"

    months = []
    y, m = 2025, 1
    while (y, m) <= (today.year, today.month):
        months.append(f"{y:04d}{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1

    fetched = set(base.get("fetched_index_months", []))
    tr_map = base["benchmark"].setdefault("tr", {})
    pr_map = base["benchmark"].setdefault("price", {})

    to_fetch = [ym for ym in months if (ym not in fetched) or (ym in (cur_ym, prev_ym))]
    for ym in to_fetch:
        r_tr = get_with_retry(sess, f"https://www.twse.com.tw/rwd/zh/TAIEX/MFI94U?date={ym}01&response=json")
        ok_tr = False
        if r_tr:
            try:
                j = r_tr.json()
                if j.get("stat") == "OK" and j.get("data"):
                    fields = j.get("fields", [])
                    val_idx = next((i for i, f in enumerate(fields) if "報酬指數" in f), 1)
                    for row in j["data"]:
                        d_iso = roc_to_iso(row[0])
                        v = safe_float(row[val_idx])
                        if d_iso and v:
                            tr_map[d_iso] = v
                    ok_tr = True
            except Exception:
                pass
        time.sleep(0.35)

        r_pr = get_with_retry(sess, f"https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?date={ym}01&response=json")
        ok_pr = False
        if r_pr:
            try:
                j = r_pr.json()
                if j.get("stat") == "OK" and j.get("data"):
                    fields = j.get("fields", [])
                    val_idx = next((i for i, f in enumerate(fields) if "加權股價指數" in f), 4)
                    for row in j["data"]:
                        d_iso = roc_to_iso(row[0])
                        v = safe_float(row[val_idx])
                        if d_iso and v:
                            pr_map[d_iso] = v
                    ok_pr = True
            except Exception:
                pass
        time.sleep(0.35)

        if ok_tr and ok_pr and ym not in (cur_ym, prev_ym):
            fetched.add(ym)

    if len(pr_map) < len(tr_map) * 0.9:
        try:
            r_yf = get_with_retry(sess, "https://query1.finance.yahoo.com/v8/finance/chart/%5ETWII?range=2y&interval=1d")
            if r_yf:
                res = r_yf.json()["chart"]["result"][0]
                for ts, cl in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
                    if cl is not None:
                        d_iso = datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
                        pr_map.setdefault(d_iso, round(float(cl), 2))
        except Exception:
            pass

    base["fetched_index_months"] = sorted(fetched)
    save_history_base(base)
    tr_dates, pr_dates = sorted(tr_map.keys()), sorted(pr_map.keys())
    print(f"  ✅ 加權報酬指數（含息）：{len(tr_dates)} 天（最新 {tr_dates[-1] if tr_dates else '無'} = {tr_map.get(tr_dates[-1]) if tr_dates else '無'}）")
    print(f"  ✅ 加權股價指數（不含息）：{len(pr_dates)} 天（最新 {pr_dates[-1] if pr_dates else '無'} = {pr_map.get(pr_dates[-1]) if pr_dates else '無'}）")
    return tr_map, pr_map

# ==========================================
# 3. 集保結算所 TDCC 歷史週單位數 ＆ 受益人數同步（以掛牌日為截斷基準）
# ==========================================
def get_tdcc_available_dates(sess):
    r = get_with_retry(sess, TDCC_URL)
    if not r:
        return []
    soup = BeautifulSoup(r.text, "html.parser")
    return [o.get("value") for o in soup.select("select#scaDate option") if o.get("value")]

def _fetch_tdcc_worker(code, target_dates, existing_dates_set, listing_iso):
    wsess = requests.Session()
    wsess.headers.update({"User-Agent": HEADERS["User-Agent"], "Accept-Language": HEADERS["Accept-Language"]})
    results = {}
    miss_streak = 0
    min_date_str = ""
    if listing_iso:
        try:
            min_date_str = (date.fromisoformat(listing_iso) - timedelta(days=7)).strftime("%Y%m%d")
        except Exception:
            pass

    r0 = get_with_retry(wsess, TDCC_URL, retries=2, timeout=15)
    if not r0:
        return code, results
    soup = BeautifulSoup(r0.text, "html.parser")

    for d_str in target_dates:
        if d_str in existing_dates_set:
            continue
        if min_date_str and d_str < min_date_str:
            break

        form = soup.find("form")
        if not form:
            r_re = get_with_retry(wsess, TDCC_URL, retries=1, timeout=15)
            if not r_re:
                break
            soup = BeautifulSoup(r_re.text, "html.parser")
            form = soup.find("form")
            if not form:
                break

        payload = {inp.get("name"): inp.get("value", "") for inp in form.find_all("input") if inp.get("name")}
        payload.update({"scaDate": d_str, "sqlMethod": "StockNo", "stockNo": code, "stockName": ""})

        ok_post = False
        for _ in range(2):
            try:
                rp = wsess.post(TDCC_URL, data=payload, timeout=15, verify=False)
                if rp.status_code == 200:
                    rp.encoding = "utf-8"
                    soup = BeautifulSoup(rp.text, "html.parser")
                    ok_post = True
                    break
            except Exception:
                time.sleep(0.8)

        if not ok_post:
            continue

        total_row = None
        for tr in soup.select("table tr"):
            cols = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            if cols and any("合" in c and "計" in c for c in cols):
                total_row = cols
                break

        if total_row and len(total_row) >= 4:
            holders = safe_float(total_row[-3] if "100" in total_row[-1] else total_row[2])
            units = safe_float(total_row[-2] if "100" in total_row[-1] else total_row[3])
            if units and units > 0:
                d_iso = f"{d_str[:4]}-{d_str[4:6]}-{d_str[6:8]}"
                results[d_iso] = {"units": int(units), "holders": int(holders) if holders is not None else None}
                miss_streak = 0
            else:
                miss_streak += 1
        else:
            miss_streak += 1

        if (miss_streak >= 2 and results) or miss_streak >= 3:
            break
        time.sleep(0.15)

    return code, results

def sync_tdcc_weekly(sess, base, etf_listings):
    print("🏦 同步集保結算所（TDCC）每週五真實單位數與受益人數...")
    avail_dates = get_tdcc_available_dates(sess)
    if not avail_dates:
        print("  ⚠️ 無法取得集保日期選單，沿用既有底檔")
        return base["tdcc"]

    tdcc_store = base.setdefault("tdcc", {})
    latest_avail_iso = f"{avail_dates[0][:4]}-{avail_dates[0][4:6]}-{avail_dates[0][6:8]}"
    print(f"  集保最新公告週別：{latest_avail_iso}（共可查 {len(avail_dates)} 週）")

    tasks = []
    for code, list_iso in etf_listings.items():
        existing_iso = set(tdcc_store.get(code, {}).keys())
        existing_ymd = {d.replace("-", "") for d in existing_iso}
        if existing_ymd and avail_dates[0] in existing_ymd:
            continue
        needed = [d for d in avail_dates if d > max(existing_ymd)] if existing_ymd else list(avail_dates)
        if needed:
            tasks.append((code, needed, existing_ymd, list_iso))

    if not tasks:
        print("  ✅ 全市場 27 檔皆已同步至最新集保週別，略過抓取（0 請求）")
        return tdcc_store

    print(f"  ⏳ 準備抓取 {len(tasks)} 檔集保週資料（4 執行緒平行處理）...")
    done_cnt = 0
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = [ex.submit(_fetch_tdcc_worker, c, dates, ex_set, lst) for c, dates, ex_set, lst in tasks]
        for fut in as_completed(futs):
            code, res = fut.result()
            done_cnt += 1
            if res:
                tdcc_store.setdefault(code, {}).update(res)
                save_history_base(base)
            print(f"    [{done_cnt:02d}/{len(tasks):02d}] {code}: 新增 {len(res)} 週（累計 {len(tdcc_store.get(code, {}))} 週）")

    save_history_base(base)
    return tdcc_store

# ==========================================
# 4. MoneyDJ 持股、含息績效、基本資料（含上市日）、配息表、歷史每日淨值
# ==========================================
def fetch_moneydj_holdings(sess, etf_code):
    url = f"https://www.moneydj.com/ETF/X/Basic/Basic0007B.xdjhtm?etfid={etf_code}.TW"
    r = get_with_retry(sess, url)
    if not r:
        return "error", "", [], []

    soup = BeautifulSoup(r.text, "html.parser")
    full_text = soup.get_text(" ", strip=True)
    dm = re.search(r'(?:資料日期|日期)[^0-9]{0,8}(202\d[/\-]\d{2}[/\-]\d{2})', full_text) or re.search(r'(202\d[/\-]\d{2}[/\-]\d{2})', full_text)
    data_date = norm_date(dm.group(1)) if dm else ""

    stocks_map, futures_map = {}, {}
    for tbl in soup.find_all("table"):
        if tbl.find("table"):
            continue
        t_text = tbl.get_text()
        if not any(k in t_text for k in ("持股", "比例", "權重", "股數")):
            continue
        for tr in tbl.find_all("tr"):
            cols = [c.get_text(strip=True) for c in tr.find_all("td")]
            if len(cols) < 2:
                continue
            m = re.match(r'^(.+?)\(([0-9A-Za-z_\-]+)(?:\.[A-Za-z]+)?\)$', cols[0])
            if not m:
                continue
            sname, scode = m.group(1).strip(), m.group(2).strip()
            weight = safe_float(cols[1])
            qty = safe_float(cols[2]) if len(cols) >= 3 else 0
            if weight is None:
                continue
            is_future = bool(re.search(r'(期貨|選擇權|契約|FITX|MTX|TXF)', sname + " " + scode, re.IGNORECASE)) or not re.match(r'^\d{4,6}[A-Z]?$', scode)
            item = {"code": scode, "name": sname, "weight": round(weight, 2), "shares": qty or 0}
            if is_future:
                futures_map[scode] = item
            else:
                stocks_map[scode] = item

    stocks = sorted(stocks_map.values(), key=lambda x: x["weight"], reverse=True)
    futures = sorted(futures_map.values(), key=lambda x: x["weight"], reverse=True)
    return ("ok" if (stocks or futures) else "empty"), data_date, stocks, futures

PERIOD_MAP = [
    ("1d",      ["一日", "近一日", "1日"]),
    ("1w",      ["一週", "近一週", "1週"]),
    ("1m",      ["一個月", "近一月", "1個月", "近1月"]),
    ("3m",      ["三個月", "近三月", "3個月", "近3月"]),
    ("6m",      ["六個月", "近六月", "6個月", "近6月"]),
    ("1y",      ["一年", "近一年", "1年", "近1年"]),
    ("listing", ["成立日", "成立以來", "成立至今"]),
]

def match_period_key(text):
    t = text.replace(" ", "")
    for key, aliases in PERIOD_MAP:
        if t in aliases: return key
    for key, aliases in PERIOD_MAP:
        for a in aliases:
            if a in t: return key
    return None

def fetch_moneydj_perf(sess, etf_code):
    url = f"https://www.moneydj.com/ETF/X/Basic/Basic0008.xdjhtm?etfid={etf_code}.TW"
    perf = {k: None for k, _ in PERIOD_MAP}
    perf_date = ""
    r = get_with_retry(sess, url)
    if not r:
        return perf, perf_date

    soup = BeautifulSoup(r.text, "html.parser")
    for tbl in soup.find_all("table"):
        if tbl.find("table"):
            continue
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tbl.find_all("tr")]
        rows = [row for row in rows if any(row)]
        if len(rows) < 2:
            continue
        header_periods = {idx: match_period_key(col) for idx, col in enumerate(rows[0]) if match_period_key(col)}
        if len(header_periods) >= 3:
            nav_row = next((r for r in rows[1:] if r and "淨值" in r[0]), None)
            mkt_row = next((r for r in rows[1:] if r and "市價" in r[0]), None)
            target_row = nav_row or mkt_row
            if target_row:
                dm = re.search(r'\((\d{2}/\d{2})\)', target_row[0])
                if dm:
                    perf_date = dm.group(1)
                for idx, pkey in header_periods.items():
                    if idx < len(target_row):
                        v = safe_float(target_row[idx])
                        if v is not None:
                            perf[pkey] = round(v, 2)
                if any(v is not None for v in perf.values()):
                    return perf, perf_date
    return perf, perf_date

def parse_aum_billion(label, raw_val):
    num = safe_float(raw_val)
    if num is None: return None
    ctx = label + " " + raw_val
    if "億" in ctx: return round(num, 2)
    if "百萬" in ctx: return round(num / 100.0, 2)
    if "千萬" in ctx: return round(num / 10.0, 2)
    if "萬" in ctx: return round(num / 10000.0, 2)
    if num > 1e6: return round(num / 1e8, 2)
    return round(num, 2)

def fetch_moneydj_basic(sess, etf_code, fallback_div=""):
    url = f"https://www.moneydj.com/ETF/X/Basic/Basic0004.xdjhtm?etfid={etf_code}.TW"
    info = {
        "aum_billion_mdj": None,
        "inception_date": "",
        "listing_date": "",
        "mgmt_fee": None,
        "custodian_fee": None,
        "dividend_freq": fallback_div,
        "avg_volume_1m": None,
    }
    r = get_with_retry(sess, url)
    if not r:
        return info

    soup = BeautifulSoup(r.text, "html.parser")
    for tbl in soup.find_all("table"):
        if tbl.find("table"):
            continue
        for tr in tbl.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
            for i in range(0, len(cells) - 1):
                k, v = cells[i], cells[i + 1]
                if not k or not v: continue
                if any(w in k for w in ("ETF規模", "基金規模", "資產規模", "資產總額")) and info["aum_billion_mdj"] is None:
                    info["aum_billion_mdj"] = parse_aum_billion(k, v)
                elif "成立日期" in k and not info["inception_date"]:
                    info["inception_date"] = norm_date(v)
                elif any(w in k for w in ("上市日期", "掛牌日期")) and not info["listing_date"]:
                    info["listing_date"] = norm_date(v)
                elif "經理費" in k and info["mgmt_fee"] is None:
                    info["mgmt_fee"] = safe_float(v)
                elif "保管費" in k and info["custodian_fee"] is None:
                    info["custodian_fee"] = safe_float(v)
                elif ("配息頻率" in k or "收益分配" in k) and not fallback_div:
                    info["dividend_freq"] = norm_div_freq(v, fallback_div)
                elif "成交量" in k and info["avg_volume_1m"] is None:
                    m_avg = re.search(r'月均[:：]\s*([\d,]+)', v)
                    if m_avg:
                        info["avg_volume_1m"] = safe_float(m_avg.group(1))
    return info

def fetch_moneydj_dividends(sess, etf_code):
    """抓取 Basic0005 除息紀錄：{ex_date_iso: cash_dividend}"""
    url = f"https://www.moneydj.com/ETF/X/Basic/Basic0005.xdjhtm?etfid={etf_code}.TW"
    divs = {}
    r = get_with_retry(sess, url)
    if not r:
        return divs
    soup = BeautifulSoup(r.text, "html.parser")
    for tbl in soup.find_all("table"):
        if tbl.find("table"):
            continue
        rows = [[c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])] for tr in tbl.find_all("tr")]
        rows = [row for row in rows if any(row)]
        if len(rows) < 2:
            continue
        header = rows[0]
        ex_idx = next((i for i, h in enumerate(header) if "除息日" in h), None)
        amt_idx = next((i for i, h in enumerate(header) if any(k in h for k in ("配息總額", "配息金額", "現金股利"))), None)
        if ex_idx is not None and amt_idx is not None:
            for row in rows[1:]:
                if max(ex_idx, amt_idx) >= len(row):
                    continue
                ex_iso = norm_date(row[ex_idx])
                amt = safe_float(row[amt_idx])
                if ex_iso and amt and amt > 0:
                    divs[ex_iso] = round(divs.get(ex_iso, 0.0) + amt, 6)
            break
    return divs

def fetch_moneydj_nav_history(sess, etf_code):
    end_str = date.today().strftime("%Y%m%d")
    url = f"https://www.moneydj.com/ETF/X/xdjbcd/Basic0003BCD.xdjbcd?etfid={etf_code}.TW&b=20250101&c={end_str}"
    r = get_with_retry(sess, url)
    nav_map = {}
    if not r or r.text.lstrip().startswith("<"):
        return nav_map
    parts = r.text.strip().split(" ")
    if len(parts) >= 2:
        for d_raw, n_raw in zip(parts[0].split(","), parts[1].split(",")):
            d_iso = norm_date(d_raw)
            nv = safe_float(n_raw)
            if d_iso and nv and nv > 0:
                nav_map[d_iso] = nv
    return nav_map

# ==========================================
# 5. 還原含息曲線、統一掛牌日報酬＆兩分法規模歸因
# ==========================================
def build_tr_nav_series(nav_map, div_map):
    """以除息參考價再投入法還原每日含息淨值曲線（對齊 TWSE/投信公會標準）"""
    if not nav_map:
        return {}
    sdates = sorted(nav_map.keys())
    tr_map = {sdates[0]: nav_map[sdates[0]]}
    cum_factor = 1.0
    for i in range(1, len(sdates)):
        d_prev, d_curr = sdates[i - 1], sdates[i]
        div_sum = sum(amt for ex_d, amt in div_map.items() if d_prev < ex_d <= d_curr)
        if div_sum > 0:
            prev_nav = nav_map[d_prev]
            if prev_nav > div_sum:
                cum_factor *= prev_nav / (prev_nav - div_sum)
        tr_map[d_curr] = nav_map[d_curr] * cum_factor
    return tr_map

def resolve_perf_end_iso(perf_date_mmdd, fallback_iso):
    if perf_date_mmdd and re.match(r'^\d{2}/\d{2}$', perf_date_mmdd):
        mm, dd = map(int, perf_date_mmdd.split("/"))
        ref_y = int(fallback_iso[:4]) if fallback_iso else date.today().year
        cand = date(ref_y, mm, dd)
        if cand > date.today() + timedelta(days=5):
            cand = date(ref_y - 1, mm, dd)
        return cand.isoformat()
    return fallback_iso or date.today().isoformat()

def calc_series_returns(series_map, end_iso, listing_iso="", is_benchmark=False):
    out = {k: None for k, _ in PERIOD_MAP}
    if not series_map:
        return out, ""
    sdates = sorted(series_map.keys())
    actual_end = find_on_or_before(sdates, end_iso)
    if not actual_end:
        return out, ""
    end_val = series_map[actual_end]
    end_d = date.fromisoformat(actual_end)
    end_idx = sdates.index(actual_end)

    if end_idx > 0:
        prev_val = series_map[sdates[end_idx - 1]]
        if prev_val:
            out["1d"] = round((end_val / prev_val - 1.0) * 100.0, 2)

    targets = {
        "1w": (end_d - timedelta(days=7)).isoformat(),
        "1m": subtract_months(end_d, 1).isoformat(),
        "3m": subtract_months(end_d, 3).isoformat(),
        "6m": subtract_months(end_d, 6).isoformat(),
        "1y": subtract_months(end_d, 12).isoformat(),
    }
    for key, tgt in targets.items():
        base_d = find_on_or_before(sdates, tgt)
        if base_d and series_map.get(base_d):
            out[key] = round((end_val / series_map[base_d] - 1.0) * 100.0, 2)

    used_base = ""
    if not is_benchmark:
        base_d = find_on_or_after(sdates, listing_iso) if listing_iso else sdates[0]
        base_d = base_d or sdates[0]
        if base_d < actual_end and series_map.get(base_d):
            out["listing"] = round((end_val / series_map[base_d] - 1.0) * 100.0, 2)
            used_base = base_d
    elif listing_iso:
        base_d = find_on_or_before(sdates, listing_iso) or sdates[0]
        if base_d <= actual_end and series_map.get(base_d):
            out["listing"] = round((end_val / series_map[base_d] - 1.0) * 100.0, 2)
            used_base = base_d

    return out, used_base

def calc_aum_attribution(mkt, tdcc_map, nav_map, listing_iso=""):
    """兩分法零殘差歸因（1d 鎖定已結算交易日；1w~ytd 來自 TDCC 掛牌後逐週累加＋最新已結算）"""
    attr = {}
    nav_dates = sorted(nav_map.keys())
    cutoff_tdcc = (date.fromisoformat(listing_iso) - timedelta(days=2)).isoformat() if listing_iso else ""
    tdcc_dates = sorted([d for d in (tdcc_map or {}).keys() if (not cutoff_tdcc or d >= cutoff_tdcc)])
    latest_tdcc_date = tdcc_dates[-1] if tdcc_dates else ""
    latest_holders = tdcc_map[latest_tdcc_date]["holders"] if latest_tdcc_date else None

    # A. 單日（鎖定最後一個已收盤交易日之零殘差歸因）
    u_curr, u_diff = mkt.get("units"), mkt.get("units_diff_1d")
    n_curr, n_prev = mkt.get("nav"), mkt.get("prev_nav")
    m_date = mkt.get("market_date") or (nav_dates[-1] if nav_dates else "")

    if u_curr is not None and u_diff is not None and n_curr and n_prev:
        u_prev = u_curr - u_diff
        start_aum = (u_prev * n_prev) / 1e8
        end_aum = (u_curr * n_curr) / 1e8
        nav_c = (u_prev * (n_curr - n_prev)) / 1e8
        flow_c = (u_diff * n_curr) / 1e8
        tot_c = end_aum - start_aum
        prev_d = mkt.get("prev_settled_date") or find_strictly_before(nav_dates, m_date) or ""
        attr["1d"] = {
            "start_date": prev_d, "end_date": m_date,
            "start_aum": round(start_aum, 2), "end_aum": round(end_aum, 2),
            "total_chg": round(tot_c, 2),
            "aum_chg_pct": round((tot_c / start_aum) * 100.0, 2) if start_aum > 0 else None,
            "nav_contrib": round(nav_c, 2), "flow_contrib": round(flow_c, 2),
            "units_chg": int(round(u_diff)),
            "holders_start": None, "holders_end": latest_holders, "holders_chg": None,
            "partial": False, "source": "twse_mis_settled",
        }
    else:
        attr["1d"] = None

    # B. 多區間真實時間軸（TDCC 週五＋最新已結算日）
    timeline = []
    for d_iso in tdcc_dates:
        if m_date and d_iso > m_date:
            continue
        rec = tdcc_map[d_iso]
        u, h = rec.get("units"), rec.get("holders")
        nav_d = find_on_or_before(nav_dates, d_iso)
        nv = nav_map.get(nav_d) if nav_d else None
        if u and nv:
            timeline.append({"date": d_iso, "units": float(u), "nav": float(nv), "holders": h})

    if u_curr and n_curr and m_date:
        if not timeline or m_date > timeline[-1]["date"]:
            timeline.append({"date": m_date, "units": float(u_curr), "nav": float(n_curr), "holders": latest_holders})
        elif m_date == timeline[-1]["date"]:
            timeline[-1]["units"] = float(u_curr)
            timeline[-1]["nav"] = float(n_curr)

    if len(timeline) < 2:
        for pk in ("1w", "1m", "3m", "6m", "ytd"):
            attr[pk] = None
        return attr, latest_holders, latest_tdcc_date

    end_pt = timeline[-1]
    end_d = date.fromisoformat(end_pt["date"])
    t_dates = [p["date"] for p in timeline]

    period_targets = {
        "1w":  (end_d - timedelta(days=7)).isoformat(),
        "1m":  subtract_months(end_d, 1).isoformat(),
        "3m":  subtract_months(end_d, 3).isoformat(),
        "6m":  subtract_months(end_d, 6).isoformat(),
        "ytd": f"{end_d.year - 1}-12-31",
    }

    for pk, tgt in period_targets.items():
        base_d = find_on_or_before(t_dates, tgt)
        if base_d is not None:
            idx0, partial = t_dates.index(base_d), False
        else:
            idx0, partial = 0, True

        if idx0 >= len(timeline) - 1:
            idx0, partial = max(0, len(timeline) - 2), True

        idx1 = len(timeline) - 1
        if idx0 == idx1:
            attr[pk] = None
            continue

        nav_sum = flow_sum = 0.0
        for k in range(idx0 + 1, idx1 + 1):
            u_p, n_p = timeline[k - 1]["units"], timeline[k - 1]["nav"]
            u_c, n_c = timeline[k]["units"], timeline[k]["nav"]
            nav_sum += u_p * (n_c - n_p) / 1e8
            flow_sum += (u_c - u_p) * n_c / 1e8

        p0, p1 = timeline[idx0], timeline[idx1]
        start_aum = (p0["units"] * p0["nav"]) / 1e8
        end_aum = (p1["units"] * p1["nav"]) / 1e8
        tot_c = end_aum - start_aum
        h0, h1 = p0.get("holders"), p1.get("holders")

        attr[pk] = {
            "start_date": p0["date"], "end_date": p1["date"],
            "start_aum": round(start_aum, 2), "end_aum": round(end_aum, 2),
            "total_chg": round(tot_c, 2),
            "aum_chg_pct": round((tot_c / start_aum) * 100.0, 2) if start_aum > 0 else None,
            "nav_contrib": round(nav_sum, 2), "flow_contrib": round(flow_sum, 2),
            "units_chg": int(round(p1["units"] - p0["units"])),
            "holders_start": h0, "holders_end": h1,
            "holders_chg": (h1 - h0) if (h0 is not None and h1 is not None) else None,
            "partial": partial, "weeks_span": idx1 - idx0,
            "source": "tdcc_weekly+mis_settled",
        }

    return attr, latest_holders, latest_tdcc_date

# ==========================================
# 6. 每日持股快照與調倉異動比對
# ==========================================
def save_snapshot_and_diff(records):
    os.makedirs(HISTORY_DIR, exist_ok=True)
    dates = [r["holdings_date"] for r in records if r.get("holdings_date")]
    curr_date = max(set(dates), key=dates.count) if dates else datetime.now().strftime("%Y-%m-%d")

    snapshot = {
        "date": curr_date,
        "etfs": {
            r["code"]: {
                "nav": r.get("nav"), "units": r.get("units"),
                "aum_billion": r.get("aum_billion"), "holders": r.get("holders"),
                "stock_weight": r.get("stock_weight"), "futures_weight": r.get("futures_weight"),
                "holdings": {h["code"]: {"name": h["name"], "shares": h["shares"], "weight": h["weight"]} for h in r["holdings"]},
            }
            for r in records
        },
    }
    with open(os.path.join(HISTORY_DIR, f"{curr_date}.json"), "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)

    past_files = sorted(glob.glob(os.path.join(HISTORY_DIR, "202*.json")))
    prev_file = next((pf for pf in reversed(past_files) if os.path.basename(pf).replace(".json", "") < curr_date), None)

    diff_meta = {"has_diff": False, "curr_date": curr_date, "prev_date": None, "note": "首次建立快照，待下一個交易日執行後自動啟動調倉異動比對"}
    market_movers = {"top_bought": [], "top_sold": [], "new_positions": [], "exited_positions": []}

    if not prev_file:
        for r in records:
            r["daily_changes"] = []
        return diff_meta, market_movers

    with open(prev_file, "r", encoding="utf-8") as f:
        prev_snap = json.load(f)

    prev_date = prev_snap.get("date") or os.path.basename(prev_file).replace(".json", "")
    diff_meta = {"has_diff": True, "curr_date": curr_date, "prev_date": prev_date, "note": f"比對 {curr_date} vs {prev_date}"}

    agg, new_pos, exit_pos = {}, [], []
    for r in records:
        code = r["code"]
        prev_etf = prev_snap.get("etfs", {}).get(code)
        if not prev_etf:
            r["daily_changes"] = []
            continue
        curr_h = {h["code"]: h for h in r["holdings"]}
        prev_h = prev_etf.get("holdings", {})
        changes = []

        for sc in set(curr_h) | set(prev_h):
            c_it, p_it = curr_h.get(sc), prev_h.get(sc)
            if c_it and not p_it:
                chg = {"type": "NEW", "code": sc, "name": c_it["name"], "prev_shares": 0, "curr_shares": c_it["shares"], "diff_shares": c_it["shares"], "prev_weight": 0.0, "curr_weight": c_it["weight"], "diff_weight": c_it["weight"]}
                changes.append(chg)
                new_pos.append({**chg, "etf_code": code, "etf_name": r["name"]})
            elif p_it and not c_it:
                chg = {"type": "OUT", "code": sc, "name": p_it["name"], "prev_shares": p_it["shares"], "curr_shares": 0, "diff_shares": -p_it["shares"], "prev_weight": p_it["weight"], "curr_weight": 0.0, "diff_weight": round(-p_it["weight"], 2)}
                changes.append(chg)
                exit_pos.append({**chg, "etf_code": code, "etf_name": r["name"]})
            else:
                d_sh = round(c_it["shares"] - p_it["shares"], 2)
                d_w = round(c_it["weight"] - p_it["weight"], 2)
                if d_sh != 0:
                    tag = "ADD" if d_sh > 0 else "REDUCE"
                    changes.append({"type": tag, "code": sc, "name": c_it["name"], "prev_shares": p_it["shares"], "curr_shares": c_it["shares"], "diff_shares": d_sh, "prev_weight": p_it["weight"], "curr_weight": c_it["weight"], "diff_weight": d_w})

        changes.sort(key=lambda x: abs(x["diff_weight"]), reverse=True)
        r["daily_changes"] = changes

        for ch in changes:
            sc = ch["code"]
            if sc not in agg:
                agg[sc] = {"code": sc, "name": ch["name"], "buy_count": 0, "sell_count": 0, "net_shares": 0, "details": []}
            if ch["type"] in ("NEW", "ADD"):
                agg[sc]["buy_count"] += 1
            else:
                agg[sc]["sell_count"] += 1
            agg[sc]["net_shares"] += ch["diff_shares"]
            agg[sc]["details"].append({"etf_code": code, "etf_name": r["name"], "type": ch["type"], "diff_shares": ch["diff_shares"], "diff_weight": ch["diff_weight"]})

    market_movers["top_bought"] = sorted([v for v in agg.values() if v["buy_count"] > 0], key=lambda x: (x["buy_count"], x["net_shares"]), reverse=True)[:20]
    market_movers["top_sold"] = sorted([v for v in agg.values() if v["sell_count"] > 0], key=lambda x: (x["sell_count"], -x["net_shares"]), reverse=True)[:20]
    market_movers["new_positions"] = sorted(new_pos, key=lambda x: x["curr_weight"], reverse=True)[:30]
    market_movers["exited_positions"] = sorted(exit_pos, key=lambda x: x["prev_weight"], reverse=True)[:30]
    return diff_meta, market_movers

# ==========================================
# 主流程
# ==========================================
def main():
    t0 = time.time()
    sess = requests.Session()
    sess.headers.update(HEADERS)

    base = load_history_base()
    etf_list = sync_etf_registry(sess)
    codes = [x[0] for x in etf_list]

    print(f"🚀 啟動主動式台股 ETF 戰情後端 v2.5（鎖定盤後官方結算口徑｜共 {len(etf_list)} 檔）")
    market_map = fetch_twse_market(sess, codes)
    tr_index_map, price_index_map = sync_taiex_benchmarks(sess, base)

    print("📊 抓取 MoneyDJ 27 檔持股、績效、上市日、配息紀錄與歷史淨值...")
    mdj_cache = {}
    etf_listings = {}
    perf_dates_seen = []

    for idx, (code, name, issuer, div_freq) in enumerate(etf_list, 1):
        status, h_date, stocks, futures = fetch_moneydj_holdings(sess, code)
        time.sleep(0.20)
        perf_mdj, perf_date = fetch_moneydj_perf(sess, code)
        time.sleep(0.20)
        basic = fetch_moneydj_basic(sess, code, fallback_div=div_freq)
        time.sleep(0.20)
        div_map = fetch_moneydj_dividends(sess, code)
        time.sleep(0.20)
        nav_hist = fetch_moneydj_nav_history(sess, code)
        time.sleep(0.15)

        listing_iso = basic["listing_date"] or (min(nav_hist.keys()) if nav_hist else "")
        mdj_cache[code] = {
            "status": status, "h_date": h_date, "stocks": stocks, "futures": futures,
            "perf_mdj": perf_mdj, "perf_date": perf_date, "basic": basic,
            "div_map": div_map, "nav_hist": nav_hist, "listing_iso": listing_iso,
        }
        etf_listings[code] = listing_iso
        if perf_date:
            perf_dates_seen.append(perf_date)
        print(f"  [{idx:02d}/{len(etf_list):02d}] {code} {name:<10} | 成立:{basic['inception_date'] or '—'} | 掛牌:{listing_iso or '—'} | 配息:{len(div_map)}次 | 淨值:{len(nav_hist):>3}天")

    tdcc_store = sync_tdcc_weekly(sess, base, etf_listings)

    latest_tr_date = max(tr_index_map.keys()) if tr_index_map else date.today().isoformat()
    dominant_perf_mmdd = max(set(perf_dates_seen), key=perf_dates_seen.count) if perf_dates_seen else ""
    benchmark_end_iso = resolve_perf_end_iso(dominant_perf_mmdd, latest_tr_date)
    if benchmark_end_iso > latest_tr_date:
        benchmark_end_iso = latest_tr_date

    bm_tr_ret, _ = calc_series_returns(tr_index_map, benchmark_end_iso, is_benchmark=True)
    bm_pr_ret, _ = calc_series_returns(price_index_map, benchmark_end_iso, is_benchmark=True)
    bm_tr_ret.pop("listing", None)
    bm_pr_ret.pop("listing", None)

    benchmark_obj = {
        "date": benchmark_end_iso,
        "tr_name": "台灣加權報酬指數（含息）",
        "price_name": "台灣加權指數（不含息）",
        "tr_close": tr_index_map.get(find_on_or_before(sorted(tr_index_map.keys()), benchmark_end_iso)),
        "price_close": price_index_map.get(find_on_or_before(sorted(price_index_map.keys()), benchmark_end_iso)),
        "tr": bm_tr_ret,
        "price": bm_pr_ret,
    }

    records = []
    ok_holdings = ok_perf = ok_aum = 0

    for code, name, issuer, div_freq in etf_list:
        mdj = mdj_cache[code]
        stocks, futures = mdj["stocks"], mdj["futures"]
        basic, perf_mdj, nav_hist, div_map = mdj["basic"], mdj["perf_mdj"], mdj["nav_hist"], mdj["div_map"]
        listing_iso = mdj["listing_iso"]

        # 鎖定最後一個已收盤交易日之官方結算口徑，避免 09:00 後抓到盤中跳動價
        mkt = resolve_settled_market(market_map.get(code, {}), nav_hist, benchmark_end_iso)

        if mdj["status"] == "ok": ok_holdings += 1

        stock_w = round(sum(s["weight"] for s in stocks), 2)
        fut_w = round(sum(f["weight"] for f in futures), 2)
        total_exp = round(stock_w + fut_w, 2)
        cash_w = round(max(0.0, 100.0 - stock_w), 2)

        aum = mkt.get("aum_billion")
        aum_source = "twse_mis_settled"
        if aum is None and basic.get("aum_billion_mdj") is not None:
            aum = basic["aum_billion_mdj"]
            aum_source = "moneydj"
        if aum is not None: ok_aum += 1

        etf_perf_end = resolve_perf_end_iso(mdj["perf_date"], benchmark_end_iso)

        # 建立還原含息淨值曲線，並統一由「掛牌日」起算含息／不含息報酬
        tr_nav_hist = build_tr_nav_series(nav_hist, div_map)
        tr_calc, eff_list_date = calc_series_returns(tr_nav_hist, etf_perf_end, listing_iso, is_benchmark=False)
        pr_calc, _ = calc_series_returns(nav_hist, etf_perf_end, listing_iso, is_benchmark=False)

        eff_list_iso = eff_list_date or listing_iso

        # 含息績效：1d~1y 優先採 MoneyDJ Basic0008（缺值以自算補齊）；「掛牌來」強制採掛牌日起算之還原含息報酬
        perf_tr = {}
        for k in ("1d", "1w", "1m", "3m", "6m", "1y"):
            perf_tr[k] = perf_mdj.get(k) if perf_mdj.get(k) is not None else tr_calc.get(k)
        perf_tr["listing"] = tr_calc.get("listing")
        perf_tr["inception"] = tr_calc.get("listing")

        perf_pr = {k: pr_calc.get(k) for k in ("1d", "1w", "1m", "3m", "6m", "1y", "listing")}
        perf_pr["inception"] = pr_calc.get("listing")

        if any(v is not None for v in perf_tr.values()):
            ok_perf += 1

        # 同期大盤「掛牌來」報酬（嚴格對齊 eff_list_iso）
        bm_list_tr, _ = calc_series_returns(tr_index_map, etf_perf_end, eff_list_iso, is_benchmark=True)
        bm_list_pr, _ = calc_series_returns(price_index_map, etf_perf_end, eff_list_iso, is_benchmark=True)
        bm_listing_obj = {"tr": bm_list_tr.get("listing"), "price": bm_list_pr.get("listing"), "base_date": eff_list_iso}

        # 兩分法零殘差規模歸因＋受益人數（以掛牌日截斷）
        aum_attr, latest_holders, latest_tdcc_date = calc_aum_attribution(mkt, tdcc_store.get(code, {}), nav_hist, eff_list_iso)
        nav_chg = mkt.get("nav_chg_pct") if mkt.get("nav_chg_pct") is not None else perf_tr.get("1d")

        records.append({
            "code": code,
            "name": name,
            "issuer": issuer,
            "price": mkt.get("price"),
            "nav": mkt.get("nav"),
            "prev_nav": mkt.get("prev_nav"),
            "nav_chg_pct": nav_chg,
            "prem_disc_pct": mkt.get("prem_disc_pct"),
            "units": mkt.get("units"),
            "units_diff_1d": mkt.get("units_diff_1d"),
            "holders": latest_holders,
            "holders_date": latest_tdcc_date,
            "volume_shares": mkt.get("volume_shares"),
            "avg_volume_1m": basic["avg_volume_1m"],
            "aum_billion": aum,
            "aum_source": aum_source,
            "aum_attribution": aum_attr,
            "market_date": mkt.get("market_date", ""),
            "market_time": mkt.get("market_time", ""),
            "inception_date": basic["inception_date"],
            "listing_date": eff_list_iso,
            "mgmt_fee": basic["mgmt_fee"],
            "custodian_fee": basic["custodian_fee"],
            "dividend_freq": basic["dividend_freq"],
            "dividends": [{"ex_date": k, "amount": v} for k, v in sorted(div_map.items(), reverse=True)],
            "perf_date": mdj["perf_date"],
            "perf_end_iso": etf_perf_end,
            "perf": perf_tr,
            "perf_price": perf_pr,
            "benchmark_listing": bm_listing_obj,
            "benchmark_inception": bm_listing_obj,
            "holdings_date": mdj["h_date"],
            "holdings_count": len(stocks),
            "stock_weight": stock_w,
            "futures_weight": fut_w,
            "total_exposure": total_exp,
            "cash_margin_weight": cash_w,
            "holdings": stocks,
            "futures": futures,
            "holdings_status": mdj["status"],
        })

    stock_index = {}
    futures_users = []
    for etf in records:
        if etf["futures_weight"] > 0:
            futures_users.append({
                "code": etf["code"], "name": etf["name"],
                "stock_weight": etf["stock_weight"], "futures_weight": etf["futures_weight"],
                "total_exposure": etf["total_exposure"], "contracts": etf["futures"],
            })
        etf_aum = etf["aum_billion"] or 0.0
        for h in etf["holdings"]:
            sc = h["code"]
            if sc not in stock_index:
                stock_index[sc] = {"code": sc, "name": h["name"], "etf_count": 0, "total_shares": 0, "total_value_billion": 0.0, "etfs": []}
            val_b = round(etf_aum * (h["weight"] / 100.0), 3)
            stock_index[sc]["etf_count"] += 1
            stock_index[sc]["total_shares"] += h["shares"]
            stock_index[sc]["total_value_billion"] = round(stock_index[sc]["total_value_billion"] + val_b, 2)
            stock_index[sc]["etfs"].append({
                "etf_code": etf["code"], "etf_name": etf["name"],
                "weight": h["weight"], "shares": h["shares"], "value_billion": val_b,
            })

    for s in stock_index.values():
        s["etfs"].sort(key=lambda x: x["weight"], reverse=True)
        s["avg_weight"] = round(sum(x["weight"] for x in s["etfs"]) / len(s["etfs"]), 2)
        s["max_weight"] = s["etfs"][0]["weight"]

    futures_users.sort(key=lambda x: x["futures_weight"], reverse=True)
    diff_meta, market_movers = save_snapshot_and_diff(records)

    total_aum = round(sum(e["aum_billion"] or 0 for e in records), 2)
    total_holders = sum(e["holders"] or 0 for e in records)

    output = {
        "schema_version": "2.4",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "benchmark": benchmark_obj,
        "summary": {
            "total_etfs": len(records),
            "holdings_covered_etfs": ok_holdings,
            "perf_covered_etfs": ok_perf,
            "aum_covered_etfs": ok_aum,
            "total_aum_billion": total_aum,
            "total_holders": total_holders,
            "futures_active_count": len(futures_users),
        },
        "diff_meta": diff_meta,
        "market_movers": market_movers,
        "futures_summary": futures_users,
        "etfs": records,
        "stock_index": stock_index,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print("\n" + "=" * 66)
    print(f"✅ v2.5 執行完成（耗時 {time.time() - t0:.1f} 秒）｜已產出 {OUTPUT_FILE}")
    print(f"   結算基準日：{benchmark_end_iso} | 總規模：{total_aum:,.2f} 億 | 總受益人數：{total_holders:,} 人 | 持股完整：{ok_holdings}/{len(records)}")
    print("-" * 66)
    for sample_code in ("00406A", "00981A"):
        rec = next((x for x in records if x["code"] == sample_code), None)
        if not rec: continue
        print(f"🔎 掛牌日驗算：{rec['code']} {rec['name']}（成立 {rec['inception_date']}｜掛牌 {rec['listing_date']}）")
        print(f"   [含息 掛牌來]   ETF {rec['perf']['listing']:+.2f}% vs. 加權報酬 {rec['benchmark_listing']['tr']:+.2f}%")
        print(f"   [不含息 掛牌來] ETF {rec['perf_price']['listing']:+.2f}% vs. 加權指數 {rec['benchmark_listing']['price']:+.2f}%")
    print("=" * 66)

if __name__ == "__main__":
    main()
