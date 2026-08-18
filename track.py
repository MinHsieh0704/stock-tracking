#!/usr/bin/env python3
"""股票 / ETF 漲跌追蹤工具。

讀取 watchlist.json（依「大項目」分組），從 Yahoo Finance chart API 抓取每檔近兩年的日線資料，
計算「當日 / 近 1 週 / 1 個月 / 3 個月 / 6 個月 / YTD / 近一年」的還原收盤報酬，依各大項目分區塊顯示、
每個區塊各自標出該區間前三名，另附各標的對 0050 的超額報酬表與風險指標（年化波動度、最大回撤），
最後產出含表格與圖表的 report.html。

只用 Python 標準庫，無第三方相依。圖表由 HTML 內嵌的 Chart.js(CDN) 於瀏覽器渲染。

用法：
    python track.py [watchlist.json] [output.html]

未指定輸出檔名時，預設為 report/report_YYYYMMDD.html（YYYYMMDD 為執行當天日期，台北時間），
產出後會自動以預設瀏覽器開啟。
"""
import json
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Yahoo chart API：range=2y 以涵蓋「近一年 / YTD」往回找基準日（range=1y 的最早資料點約等於
# 一年前，算近一年會找不到基準而全變「無資料」）。走勢圖另在 fetch_chart 截回近一年。
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=2y&interval=1d"

# TWSE 每日收盤行情（上市）。回補 Yahoo 的空洞用：實測 Yahoo 的歷史 K 線庫與其報價庫是兩套系統，
# 前者會缺的日子後者仍有（例：2026-08-13 chart API 全市場回 null，同一 session 的 v7/quote 仍給得出
# 該日收盤）。TWSE 是官方來源，可直接補。一次請求回傳「整個月」，故依月份分組發送。
TWSE_STOCK_DAY = ("https://www.twse.com.tw/rwd/zh/afterTrading/STOCK_DAY"
                  "?date={ym}01&stockNo={stock_no}&response=json")

# 收盤價快取檔。Yahoo 會把已發布的日線「事後」改成 null（實例：2026-08-03 的 009816 / 00981A /
# 00991A / 00403A / 00988A 在 8/4 全部消失），使「當日」的基準日退到更早的交易日、把多日漲幅當成單日漲幅。
# 每次抓取都把實際收盤價存起來，之後遇到 API 空洞就回補；快取也沒有的洞再向 TWSE 抓。
# 只存「實際收盤價」：它不因除權息變動；還原收盤價(adjclose)會被 Yahoo 事後乘上調整因子，存了會過期。
# 因為 TWSE 能重建，此檔為純效能快取(省去每次重抓)，不納入版控；刪掉下次執行會自動補回。
PRICE_CACHE = Path("report/prices_cache.json")

# (顯示名稱, 區間規格)：int=往前位移的日曆天數，取目標日當天或之前最後一個交易日的收盤為基準價；
# "ytd"=去年最後一個交易日為基準；"prev"=交易日曆上的前一個交易日（見 compute_row）。
PERIODS = [
    ("當日", "prev"), ("近1週", 7), ("近1個月", 30), ("近3個月", 90),
    ("近6個月", 180), ("YTD", "ytd"), ("近一年", 365),
]

# stderr 一律英文，但 PERIODS 的顯示名稱同時是報表表頭與 returns/gaps/excess 各 dict 的鍵，
# 不能直接改成英文；故另備一組僅供 console/stderr 使用的英文名。
# 下面的檢查讓「新增區間卻忘了補英文名」在啟動當下就炸開，而不是等到真要印警告時才發現。
PERIOD_EN = {
    "當日": "1D", "近1週": "1W", "近1個月": "1M", "近3個月": "3M",
    "近6個月": "6M", "YTD": "YTD", "近一年": "1Y",
}
if PERIOD_EN.keys() != {label for label, _ in PERIODS}:
    raise RuntimeError("PERIOD_EN must name exactly the labels in PERIODS")

MEDALS = ["🥇", "🥈", "🥉"]
BENCHMARK_CODE = "0050"  # 超額報酬的比較基準：元大台灣50，大盤代表
TRADING_DAYS = 252        # 台股約一年交易日數，用於年化波動度
RISK_WINDOW_DAYS = 365    # 風險指標(波動度/最大回撤)的觀察窗：近一年
MIN_RISK_POINTS = 20      # 交易日少於此數不計風險指標(年化會失真)
TZ_TPE = timezone(timedelta(hours=8))  # 台北時間，用來把 unix timestamp 轉成正確的交易日

# 台股顏色慣例：紅漲綠跌（與歐美相反），表格與圖表都遵循。
COLOR_UP = "#d32f2f"
COLOR_DOWN = "#2e7d32"
COLOR_NA = "#9e9e9e"


def load_watchlist(path):
    """回傳 [(group_name, [(code, display_name), ...]), ...]，順序即 watchlist 中的排列順序。
    每個 group 為一個顯示區塊（大項目），區塊內各自獨立排名。"""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return [
        (g["name"], [(s["code"], s.get("name", "")) for s in g["symbols"]])
        for g in data["groups"]
    ]


def to_yahoo_symbol(code):
    # 已自帶交易所後綴(如 2412.TWO 上櫃)就照用，否則預設上市加 .TW。
    return code if "." in code else f"{code}.TW"


# 抓取重試設定：對「暫時性」失敗(逾時、連線中斷、HTTP 5xx/429)以指數退避重試，
# 降低偶發網路問題造成報表缺檔的機率。資料面錯誤(404、回傳格式不符、成立未滿)不重試。
FETCH_ATTEMPTS = 3       # 總嘗試次數(含第一次)
FETCH_BACKOFF = 0.5      # 首次退避秒數，之後每次加倍：0.5 → 1 → 2
RETRYABLE_STATUS = {429, 500, 502, 503, 504}


def _http_get_json(url):
    """對 url 發 GET 並回傳解析後的 JSON。

    暫時性失敗(連線錯誤、逾時、HTTP 5xx/429)以指數退避重試，最多 FETCH_ATTEMPTS 次；
    用盡仍失敗則拋出最後一個例外。永久性 HTTP 錯誤(如 404 代號錯誤/下市)立即拋出，不重試。
    """
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    last_exc = None
    for attempt in range(FETCH_ATTEMPTS):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # HTTPError 是 URLError 子類，須先攔；非可重試狀態碼視為永久性，直接拋出。
            if exc.code not in RETRYABLE_STATUS:
                raise
            last_exc = exc
        except (urllib.error.URLError, TimeoutError) as exc:
            # URLError 涵蓋 DNS 解析、連線中斷等；TimeoutError 為 socket 逾時(3.10+ 等同 socket.timeout)。
            last_exc = exc

        # 還有下一次嘗試才退避；最後一次失敗後直接往下拋出。
        if attempt < FETCH_ATTEMPTS - 1:
            wait = FETCH_BACKOFF * (2 ** attempt)
            print(f"[retry] {url} attempt {attempt + 1} failed ({last_exc}); "
                  f"retrying in {wait:.1f}s", file=sys.stderr)
            time.sleep(wait)
    raise last_exc


def load_price_cache(path=PRICE_CACHE):
    """讀取 {code: {"YYYY-MM-DD": close}} 收盤價快取；檔案不存在回空 dict。

    快取毀損時只警告並以空快取繼續：這是衍生資料，不該讓排程中的日報表整份產不出來。
    """
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[warn] price cache {path} is unreadable ({exc}); running with an empty "
              f"cache and rebuilding it on exit.", file=sys.stderr)
        return {}


def save_price_cache(cache, path=PRICE_CACHE):
    """寫回快取。indent=1 讓每個日期各佔一行，之後每天新增一筆只產生小 diff。"""
    # 快取寫在報表資料夾下，而寫檔時機早於報表本身，故不能依賴 main() 那次 mkdir。
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True, indent=1),
                    encoding="utf-8")


def _roc_to_date(text):
    """TWSE 的民國日期字串 "115/08/13" → date(2026, 8, 13)。"""
    year, month, day = text.split("/")
    return date(int(year) + 1911, int(month), int(day))


def _twse_number(text):
    """TWSE 數字欄位 "2,435.00" → 2435.0；無成交等以 "--" 表示的欄位回 None。"""
    try:
        return float(text.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _fetch_twse_closes(code, days):
    """向 TWSE 補抓 days 這些日期的實際收盤價，回傳 {date: close}（查無的日期不列入）。

    TWSE 一次回傳整個月，故依「年月」分組請求，同月的多個空洞只打一發。
    只涵蓋上市：上櫃(.TWO)屬 TPEx 另一組 API，不支援，直接警示跳過。
    任何失敗都只警示不中斷——回補是盡力而為，不該讓整份報表產不出來（Fail loudly, 但不致命）。
    """
    if "." in code and not code.endswith(".TW"):
        print(f"[warn] {code} is not a listed symbol; TWSE backfill does not cover it "
              f"(OTC needs the separate TPEx API): {len(days)} hole(s) left empty.",
              file=sys.stderr)
        return {}

    stock_no = code[:-3] if code.endswith(".TW") else code
    wanted = set(days)
    found = {}
    for ym in sorted({d.strftime("%Y%m") for d in days}):
        url = TWSE_STOCK_DAY.format(ym=ym, stock_no=stock_no)
        try:
            raw = _http_get_json(url)
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            print(f"[warn] {code} TWSE fetch for {ym} failed ({exc}); that month's holes "
                  f"are left empty.", file=sys.stderr)
            continue
        # 查無資料時 TWSE 不回 data 欄，stat 為「很抱歉，沒有符合條件的資料!」之類的說明字串。
        if raw.get("stat") != "OK":
            print(f"[warn] {code} has no TWSE data for {ym} ({raw.get('stat')}).", file=sys.stderr)
            continue
        for row in raw.get("data", []):
            day = _roc_to_date(row[0])
            close = _twse_number(row[6])  # 欄位順序：日期,成交股數,成交金額,開盤,最高,最低,收盤,...
            if day in wanted and close is not None:
                found[day] = close
        time.sleep(0.3)  # 對 TWSE 客氣一點
    return found


def _merge_cache(code, cache, series, daily, api_missing):
    """把本次抓到的實際收盤價存進 cache，並回補 API 這次回傳 null 的日期。

    api_missing=[date, ...]：API 明確回傳 null 的日期。空洞來源有二——快取記得但本次沒回的日期，
    以及 api_missing。後者是快取為空(冷啟動)時唯一的線索：那時快取還不知道那天存在，
    光比對快取找不出任何洞。

    每個洞優先用快取的收盤價；快取沒有(冷啟動、或建快取前就已消失的日子)才向 TWSE 抓，
    抓到的一併寫回快取，下次就不必再問。
    series/daily 會就地補齊並重新排序；回傳 (由快取回補的日期, 由 TWSE 回補的日期)，供警示用。
    只回補「API 視窗內」的空洞（介於本次最早與最新交易日之間），不把更早的快取資料接回去，
    以免超出視窗的還原收盤價用到錯誤的調整因子。

    回補點的還原收盤價＝實際收盤價 × 調整因子；因子取「該日之後最近一個交易日」的
    adjclose ÷ close：Yahoo 的調整因子只在除息日變動，往後取最接近的一段即為該日所屬。
    """
    cached = cache.setdefault(code, {})
    cached.update({d.isoformat(): px for d, px in daily})

    have = {d for d, _ in daily} | {d for d, _ in series}
    earliest, latest = daily[0][0], daily[-1][0]
    candidates = {date.fromisoformat(s) for s in cached} | set(api_missing)
    holes = sorted(d for d in candidates if d not in have and earliest <= d <= latest)
    if not holes:
        return [], []

    # 快取補不了的洞才打 TWSE：常態下(昨天已跑過)快取都補得掉，這裡一發都不會發出去。
    absent = [h for h in holes if h.isoformat() not in cached]
    fetched = _fetch_twse_closes(code, absent) if absent else {}
    cached.update({d.isoformat(): px for d, px in fetched.items()})

    closes = dict(daily)
    factors = [(d, adj / closes[d]) for d, adj in series if d in closes and closes[d]]
    from_cache, from_twse = [], []
    for hole in holes:
        if hole.isoformat() not in cached:
            continue  # TWSE 也沒有(查無/不支援)，維持空缺；警示已於 _fetch_twse_closes 印出
        px = cached[hole.isoformat()]
        factor = next((f for fd, f in factors if fd >= hole), factors[-1][1]) if factors else 1.0
        series.append((hole, px * factor))
        daily.append((hole, px))
        (from_twse if hole in fetched else from_cache).append(hole)
    series.sort(key=lambda pair: pair[0])
    daily.sort(key=lambda pair: pair[0])
    return from_cache, from_twse


def fetch_chart(code, cache):
    """回傳 (meta, series, daily, filled)。

    series=[(date, adjclose)]：還原收盤價，供報酬率計算。
    daily =[(date, close)]   ：實際每日收盤價，供「每日價格走勢」折線圖。
    filled=(由快取回補的日期, 由 TWSE 回補的日期)：API 該日回傳 null 而補回來的日期。
    前兩者皆已濾除 null 並依日期排序；cache 會就地更新為含本次抓到的收盤價。
    """
    url = YAHOO_CHART.format(symbol=to_yahoo_symbol(code))
    raw = _http_get_json(url)

    result = raw["chart"]["result"][0]
    meta = result["meta"]
    timestamps = result["timestamp"]
    indicators = result["indicators"]
    adjclose = indicators["adjclose"][0]["adjclose"]
    closes = indicators["quote"][0].get("close", [])

    def pair_up(values):
        pairs = [
            (datetime.fromtimestamp(ts, TZ_TPE).date(), px)
            for ts, px in zip(timestamps, values)
            if px is not None
        ]
        pairs.sort(key=lambda pair: pair[0])
        return pairs

    series = pair_up(adjclose)
    if not series:
        raise ValueError("chart API returned no usable closing prices")
    daily = pair_up(closes)
    # API 明確回 null 的日期：冷啟動時快取為空，只有靠這份清單才認得出空洞在哪。
    api_missing = [
        datetime.fromtimestamp(ts, TZ_TPE).date()
        for ts, px in zip(timestamps, closes) if px is None
    ]
    # 有實際收盤價才做快取存取（快取存的就是實際收盤價）；filled 交給呼叫端印警示。
    filled = _merge_cache(code, cache, series, daily, api_missing) if daily else ([], [])
    # 實際收盤價若缺(極少數)，退回用還原收盤價畫走勢。
    daily = daily or series
    # 報酬計算用近兩年(series)，但走勢圖維持「近一年」：只保留最近約 366 天。
    cutoff = daily[-1][0] - timedelta(days=366)
    daily = [(d, px) for d, px in daily if d >= cutoff]
    return meta, series, daily, filled


def price_on_or_before(series, target_date):
    """回傳 <= target_date 的最後一筆收盤價；若最早資料都晚於 target，回 None（成立未滿）。"""
    eligible = [px for d, px in series if d <= target_date]
    return eligible[-1] if eligible else None


def prev_market_day(market_days, day):
    """交易日曆(market_days，已排序)上 day 的前一個交易日；沒有更早的交易日回 None。"""
    earlier = [d for d in market_days if d < day]
    return earlier[-1] if earlier else None


def period_base_date(latest_date, spec):
    """區間基準日：spec 為 int → 往前位移該日曆天數；spec=="ytd" → 去年 12/31，
    再交由 price_on_or_before 取去年最後一個交易日收盤作為 YTD 基準。"""
    if spec == "ytd":
        return date(latest_date.year - 1, 12, 31)
    return latest_date - timedelta(days=spec)


def compute_risk(series, latest_date):
    """近一年(adjclose)的 (年化波動度, 最大回撤)；資料不足回 (None, None)。
    波動度＝日報酬標準差(樣本) × √252；最大回撤＝期間波段高點到其後低點的最大跌幅(≤0)。"""
    cutoff = latest_date - timedelta(days=RISK_WINDOW_DAYS)
    prices = [px for d, px in series if d >= cutoff]
    if len(prices) < MIN_RISK_POINTS:
        return None, None
    rets = [prices[i] / prices[i - 1] - 1.0 for i in range(1, len(prices))]
    mean = sum(rets) / len(rets)
    var = sum((x - mean) ** 2 for x in rets) / (len(rets) - 1)  # 樣本變異數(ddof=1)
    volatility = (var ** 0.5) * (TRADING_DAYS ** 0.5)
    peak, mdd = prices[0], 0.0
    for px in prices:
        peak = max(peak, px)
        mdd = min(mdd, px / peak - 1.0)
    return volatility, mdd


def compute_row(code, group, display_name, meta, series, daily, market_days):
    latest_date, latest_px = series[-1]
    # 現價用 API 提供的即時／收盤市價；報酬用還原收盤價計算。
    current_price = meta.get("regularMarketPrice", latest_px)
    by_date = dict(series)
    gaps = {}  # {label: 缺漏的日期}；與「成立未滿」的無資料分開標示
    returns = {}
    for label, spec in PERIODS:
        if spec == "prev":
            # 「當日」＝對前一個交易日的漲跌幅。前一個交易日取自交易日曆(market_days)，
            # 而不是「最新日期減一天」再往前找最後一筆──後者在資料來源缺當天收盤時，
            # 會無聲無息地退到更早的交易日，把多日累積漲幅當成單日漲幅（Guideline 9）。
            base_date = prev_market_day(market_days, latest_date)
            base = by_date.get(base_date)
            if base_date is not None and base is None:
                gaps[label] = base_date
        else:
            base = price_on_or_before(series, period_base_date(latest_date, spec))
        returns[label] = (latest_px / base - 1.0) if base else None  # None = 無資料

    volatility, mdd = compute_risk(series, latest_date)
    # 顯示名稱優先用 watchlist 提供的，缺則退回 API 短名、再退回代號。
    display_name = display_name or meta.get("shortName") or code
    return {
        "code": code,
        "group": group,  # 所屬區塊名稱（大項目），如「台灣個股」
        "name": display_name,
        "current_price": current_price,
        "latest_date": latest_date,
        "returns": returns,
        "gaps": gaps,              # {區間: 缺漏日期}，該區間的無資料是來源缺漏而非成立未滿
        "volatility": volatility,  # 年化波動度(近一年)，None=資料不足
        "mdd": mdd,                # 最大回撤(近一年，≤0)，None=資料不足
        "daily": daily,  # [(date, close)]，供每日價格走勢圖
    }


def rank_return_medals(rows):
    """各區間在這組 rows（單一區塊）內取報酬前三名（排除無資料者），回傳 {label: {code: medal_index}}。"""
    medals = {}
    for label, _ in PERIODS:
        ranked = sorted(
            (r for r in rows if r["returns"][label] is not None),
            key=lambda r: r["returns"][label],
            reverse=True,
        )
        medals[label] = {r["code"]: i for i, r in enumerate(ranked[:3])}
    return medals


def build_excess(rows, bench_returns):
    """各標的對基準(0050)的超額報酬＝自身同期報酬 − 基準同期報酬（算術差，存小數，顯示時×100=百分點）。
    自身或基準該區間任一無資料則超額為 None。回傳與 rows 對齊的清單，基準自己標 is_bench
    （顯示「—」、不參與超額排名）。"""
    out = []
    for r in rows:
        excess = {}
        for label, _ in PERIODS:
            own = r["returns"][label]
            bench = bench_returns.get(label)
            excess[label] = (own - bench) if (own is not None and bench is not None) else None
        out.append({"code": r["code"], "name": r["name"], "group": r["group"],
                    "is_bench": r["code"] == BENCHMARK_CODE, "excess": excess})
    return out


def rank_excess_medals(excess_rows):
    """各區間在這組（單一區塊）內取超額前三名（排除基準自己與無資料者）。"""
    medals = {}
    for label, _ in PERIODS:
        ranked = sorted(
            (e for e in excess_rows if not e["is_bench"] and e["excess"][label] is not None),
            key=lambda e: e["excess"][label],
            reverse=True,
        )
        medals[label] = {e["code"]: i for i, e in enumerate(ranked[:3])}
    return medals


def rank_risk_medals(rows):
    """風險指標在這組 rows（單一區塊）內取前三名（風險越低越好；排除無資料者）：
    波動度由小到大、最大回撤由接近 0（跌幅小）優先。回傳 {'volatility': {code: idx}, 'mdd': {code: idx}}。"""
    vol_ranked = sorted((r for r in rows if r["volatility"] is not None),
                        key=lambda r: r["volatility"])
    mdd_ranked = sorted((r for r in rows if r["mdd"] is not None),
                        key=lambda r: r["mdd"], reverse=True)
    return {
        "volatility": {r["code"]: i for i, r in enumerate(vol_ranked[:3])},
        "mdd": {r["code"]: i for i, r in enumerate(mdd_ranked[:3])},
    }


# ----------------------------- 輸出：主控台 + HTML -----------------------------

def fmt_pct(value):
    if value is None:
        return "無資料"
    return f"{'+' if value >= 0 else ''}{value * 100:.2f}%"


def fmt_pp(value):
    """超額報酬以百分點(pp)顯示：value 為小數差，如 0.7572 → '+75.72 pp'。"""
    if value is None:
        return "無資料"
    return f"{'+' if value >= 0 else ''}{value * 100:.2f} pp"


def fmt_plain_pct(value):
    """無正負號前綴的百分比（波動度恆正、最大回撤為負會自帶負號）。"""
    if value is None:
        return "無資料"
    return f"{value * 100:.2f}%"


# ---- 表頭資訊圖示：滑鼠移上去顯示該欄位的計算規則與符號定義（前端用 tippy.js 呈現）----

def _base_desc(spec):
    """報酬率基準日的口語描述（對應 period_base_date 的規則）。"""
    if spec == "ytd":
        return "去年最後一個交易日（去年 12/31 當天或之前）"
    if spec == "prev":
        return "前一個交易日（交易日曆取自本次所有標的的日期聯集）"
    return f"{spec} 個日曆天前"


def _tip_html(formula, defs):
    """組出單一欄位的 tooltip HTML：一行公式（可省略）＋符號定義清單。"""
    items = "".join(f"<li><b>{name}</b>：{desc}</li>" for name, desc in defs)
    formula_html = f'<div class="tip-f">{formula}</div>' if formula else ""
    return f'{formula_html}<ul class="tip-d">{items}</ul>'


def _build_tips():
    """回傳 {tip_key: html} 對照表，前端依表頭圖示的 data-tip 取用。"""
    tips = {
        "price": _tip_html(None, [
            ("現價", "個股／ETF 的最新市價"),
            ("來源", "Yahoo Finance；盤中為即時報價，收盤後為當日收盤價"),
        ]),
        "vol": _tip_html("年化波動度 ＝ σ(r) × √252", [
            ("r", "每日報酬率 ＝ Pₜ ÷ Pₜ₋₁ − 1"),
            ("σ(r)", "日報酬率的樣本標準差（ddof=1）"),
            ("√252", "年化因子（台股一年約 252 個交易日）"),
            ("觀察窗", "近一年"),
        ]),
        "mdd": _tip_html("最大回撤 ＝ min( Pₜ ÷ H − 1 ) × 100%", [
            ("Pₜ", "第 t 日的還原收盤價"),
            ("H", "到第 t 日為止的波段高點 max(P₀…Pₜ)"),
            ("結果", "期間內由高點到其後低點的最大跌幅（≤ 0）"),
            ("觀察窗", "近一年"),
        ]),
    }
    for label, spec in PERIODS:
        tips["ret:" + label] = _tip_html("報酬率 ＝ (P − P₀) ÷ P₀ × 100%", [
            ("P", "最新交易日的還原收盤價"),
            ("P₀", "基準日的還原收盤價（取基準日當天或之前最後一個交易日）"),
            ("基準日", _base_desc(spec)),
        ])
        tips["exc:" + label] = _tip_html("超額報酬 ＝ R − R₀（單位：百分點 pp）", [
            ("R", f"本標的此區間（{label}）的報酬率"),
            ("R₀", f"{BENCHMARK_CODE}（元大台灣50）同區間的報酬率"),
            ("pp", "百分點；兩個百分比的算術差"),
        ])
    return tips


def _info(tip_key):
    """表頭資訊圖示：data-tip 對應 _build_tips 的鍵；stopPropagation 避免點圖示誤觸排序。"""
    return (f'<span class="info" data-tip="{tip_key}" '
            f'onclick="event.stopPropagation()">i</span>')


def _return_cell(value, medal_idx, gap_date=None):
    if value is None:
        # 兩種無資料要分得出來：⚠＝來源缺該交易日的收盤價；無標記＝成立未滿、沒有基準日。
        if gap_date:
            return (f'<td class="na" title="資料來源未提供 {gap_date} 的收盤價，'
                    f'無法計算此區間">無資料 ⚠</td>')
        return f'<td class="na">無資料</td>'
    color = COLOR_UP if value >= 0 else COLOR_DOWN
    medal = " " + MEDALS[medal_idx] if medal_idx is not None else ""
    return f'<td style="color:{color}" data-sort="{value}">{fmt_pct(value)}{medal}</td>'


def _table_html(rows, medals):
    head = "".join(f'<th class="sortable">{lbl}{_info("ret:" + lbl)}</th>' for lbl, _ in PERIODS)
    body = []
    for r in rows:
        cells = []
        for lbl, _ in PERIODS:
            cells.append(_return_cell(r["returns"][lbl], medals.get(lbl, {}).get(r["code"]),
                                      r["gaps"].get(lbl)))
        body.append(
            f"<tr><td class='code'>{r['code']}</td><td>{r['name']}</td>"
            f"<td class='num' data-sort='{r['current_price']}'>{r['current_price']:,.2f}</td>{''.join(cells)}"
            f"<td class='chart-cell'><button class='icon-btn' title='每日價格走勢' "
            f"onclick=\"showDaily('{r['code']}')\">📈</button></td></tr>"
        )
    return (
        f'<table><thead><tr><th>代號</th><th>名稱</th>'
        f'<th class="sortable">現價{_info("price")}</th>{head}<th>走勢</th></tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table>"
    )


def _excess_cell(value, medal_idx, is_bench):
    if is_bench:
        return '<td class="na">—</td>'
    if value is None:
        return '<td class="na">無資料</td>'
    color = COLOR_UP if value >= 0 else COLOR_DOWN
    medal = " " + MEDALS[medal_idx] if medal_idx is not None else ""
    return f'<td style="color:{color}" data-sort="{value}">{fmt_pp(value)}{medal}</td>'


def _excess_table_html(excess_list, medals):
    head = "".join(f'<th class="sortable">{lbl}{_info("exc:" + lbl)}</th>' for lbl, _ in PERIODS)
    body = []
    for e in excess_list:
        cells = [
            _excess_cell(e["excess"][lbl], medals.get(lbl, {}).get(e["code"]), e["is_bench"])
            for lbl, _ in PERIODS
        ]
        body.append(
            f"<tr><td class='code'>{e['code']}</td><td>{e['name']}</td>{''.join(cells)}</tr>"
        )
    return (
        f'<table><thead><tr><th>代號</th><th>名稱</th>{head}</tr></thead>'
        f"<tbody>{''.join(body)}</tbody></table>"
    )


def _excess_section_html(groups_rows):
    """超額報酬分頁：每個區塊一張表，皆以 0050 為共同基準、區塊內各自標超額前三。
    找不到基準(0050，可能在任一區塊)就回傳警示。"""
    all_rows = [r for _, rows in groups_rows for r in rows]
    bench_row = next((r for r in all_rows if r["code"] == BENCHMARK_CODE), None)
    if bench_row is None:
        return (
            f'<div class="caveat">⚠ 找不到基準 {BENCHMARK_CODE}（可能抓取失敗），無法計算超額報酬。</div>'
        )
    bench_returns = bench_row["returns"]
    blocks = []
    for name, rows in groups_rows:
        excess = build_excess(rows, bench_returns)
        blocks.append(
            f"<h2>{name}（{len(rows)} 檔）</h2>{_excess_table_html(excess, rank_excess_medals(excess))}"
        )
    return "".join(blocks)


def _risk_cell(value, medal_idx):
    if value is None:
        return '<td class="na">無資料</td>'
    medal = " " + MEDALS[medal_idx] if medal_idx is not None else ""
    return f'<td data-sort="{value}">{fmt_plain_pct(value)}{medal}</td>'


def _risk_table_html(rows, medals):
    body = "".join(
        f"<tr><td class='code'>{r['code']}</td><td>{r['name']}</td>"
        f"{_risk_cell(r['volatility'], medals.get('volatility', {}).get(r['code']))}"
        f"{_risk_cell(r['mdd'], medals.get('mdd', {}).get(r['code']))}</tr>"
        for r in rows
    )
    return (
        '<table><thead><tr><th>代號</th><th>名稱</th>'
        f'<th class="sortable">年化波動度{_info("vol")}</th>'
        f'<th class="sortable">最大回撤{_info("mdd")}</th></tr></thead>'
        f"<tbody>{body}</tbody></table>"
    )


def _risk_section_html(groups_rows):
    """風險指標分頁：每個區塊一張表（年化波動度、最大回撤，皆近一年），區塊內各自標風險最低前三。"""
    return "".join(
        f"<h2>{name}（{len(rows)} 檔）</h2>{_risk_table_html(rows, rank_risk_medals(rows))}"
        for name, rows in groups_rows
    )


def _returns_section_html(groups_rows):
    """漲跌追蹤分頁：每個區塊一個 h2 ＋ 報酬表，區塊內各區間各自標前三名。"""
    return "".join(
        f"<h2>{name}（{len(rows)} 檔）</h2>{_table_html(rows, rank_return_medals(rows))}"
        for name, rows in groups_rows
    )


def _chart_data(rows):
    """每個區間：全部標的（跨所有區塊）都納入；有資料者依報酬由大到小排在前，
    無資料者 value 設為 None 排在最後，圖上仍保留該欄位但不畫長條。"""
    data = {}
    for lbl, _ in PERIODS:
        items = [
            {"name": r["name"], "code": r["code"], "group": r["group"],
             "value": round(r["returns"][lbl] * 100, 2) if r["returns"][lbl] is not None else None}
            for r in rows
        ]
        # 有資料者報酬由大到小，無資料者(value=None)統一排在最後。
        items.sort(key=lambda x: (x["value"] is None, -x["value"] if x["value"] is not None else 0))
        data[lbl] = items
    return data


def _daily_data(rows):
    """每檔的每日收盤價序列，供「每日價格走勢」折線圖（前端依代號查詢）。"""
    return {
        r["code"]: {
            "name": r["name"],
            "dates": [d.isoformat() for d, _ in r["daily"]],
            "prices": [round(px, 2) for _, px in r["daily"]],
        }
        for r in rows
    }


def build_html(groups_rows, data_date, generated_at):
    all_rows = [r for _, rows in groups_rows for r in rows]
    chart_data = _chart_data(all_rows)
    daily_data = _daily_data(all_rows)
    # 只有真的出現來源缺漏時才加註，平常不佔版面。
    gapped = sorted({f"{r['code']} 缺 {d}" for r in all_rows for d in r["gaps"].values()})
    gap_note = ("<br>⚠＝資料來源未提供該交易日收盤價，該區間不計算：" + "、".join(gapped)) if gapped else ""
    # 預先算好三個分頁的區塊內容，避免在下方大型 f-string 內出現 {} 字面量（3.11 f-string 不支援）。
    track_section = _returns_section_html(groups_rows)
    excess_section = _excess_section_html(groups_rows)
    risk_section = _risk_section_html(groups_rows)

    # 一次只渲染一張圖：tab 切換時用該區間資料 setOption 重繪；圖表放在彈窗(dialog)裡，開啟時才渲染目前分頁(預設近1週)。
    charts_js = f"""
const CHART_DATA = {json.dumps(chart_data, ensure_ascii=False)};
const UP = "{COLOR_UP}", DOWN = "{COLOR_DOWN}";
let cmpChart;
function renderChart(label) {{
  const items = CHART_DATA[label] || [];
  if (!cmpChart) cmpChart = echarts.init(document.getElementById('chart'));
  cmpChart.setOption({{
    tooltip: {{ trigger: 'axis', axisPointer: {{ type: 'shadow' }},
                valueFormatter: v => (v == null ? '無資料' : v + '%') }},
    xAxis: {{ type: 'value', name: '報酬率 (%)', nameLocation: 'middle', nameGap: 24 }},
    yAxis: {{ type: 'category', inverse: true, data: items.map(d => d.code) }},
    series: [{{
      type: 'bar',
      data: items.map(d => ({{ value: d.value,
        itemStyle: {{ color: d.value == null ? '#ccc' : (d.value >= 0 ? UP : DOWN) }} }})),
      label: {{ show: true, position: 'right',
                formatter: p => (p.value == null ? '無資料' : p.value + '%') }}
    }}]
  }}, true);
  cmpChart.resize();
}}
document.querySelectorAll('.tab').forEach(btn => {{
  btn.addEventListener('click', () => {{
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    renderChart(btn.dataset.label);
  }});
}});
const chartDialog = document.getElementById('chartDialog');
document.getElementById('openCharts').addEventListener('click', () => {{
  chartDialog.showModal();
  // 等對話框完成版面再渲染，否則 ECharts 容器在隱藏狀態量到的寬高為 0。
  requestAnimationFrame(() => renderChart(document.querySelector('.tab.active').dataset.label));
}});
document.getElementById('closeCharts').addEventListener('click', () => chartDialog.close());
window.addEventListener('resize', () => {{ if (cmpChart) cmpChart.resize(); }});
"""

    # 每日價格走勢：點各列的 📈 開啟彈窗，依代號查 DAILY 畫該檔近一年每日收盤價折線圖。
    daily_js = f"""
const DAILY = {json.dumps(daily_data, ensure_ascii=False)};
const dailyDialog = document.getElementById('dailyDialog');
let dailyChart;
function showDaily(code) {{
  const d = DAILY[code];
  if (!d) return;
  document.getElementById('dailyTitle').textContent = code + ' ' + d.name + ' · 每日收盤價（近一年）';
  dailyDialog.showModal();
  // 同樣等版面完成再渲染，避免 ECharts 容器在隱藏狀態量到 0 寬高。
  requestAnimationFrame(() => {{
    if (!dailyChart) dailyChart = echarts.init(document.getElementById('dailyChart'));
    dailyChart.setOption({{
      tooltip: {{ trigger: 'axis' }},
      xAxis: {{ type: 'category', data: d.dates, boundaryGap: false,
                axisLabel: {{ hideOverlap: true }} }},
      yAxis: {{ type: 'value', name: '收盤價 (元)', scale: true }},
      series: [{{ type: 'line', data: d.prices, showSymbol: false, smooth: true,
                  lineStyle: {{ color: '#1565c0', width: 1.5 }} }}]
    }}, true);
    dailyChart.resize();
  }});
}}
document.getElementById('closeDaily').addEventListener('click', () => dailyDialog.close());
window.addEventListener('resize', () => {{ if (dailyChart) dailyChart.resize(); }});
"""

    tabs = "".join(
        f'<button class="tab{" active" if i == 0 else ""}" data-label="{lbl}">{lbl}</button>'
        for i, (lbl, _) in enumerate(PERIODS)
    )

    # 頂層分頁：漲跌追蹤 / 超額報酬，切換時只顯示對應 section（與彈窗內的區間 tab 分用不同 class）。
    page_js = """
document.querySelectorAll('.page-tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.page-tab').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    document.querySelectorAll('.page').forEach(p => p.classList.add('hidden'));
    document.getElementById('page-' + btn.dataset.page).classList.remove('hidden');
  });
});
"""

    # 表格排序：點表頭循環切換 不排序→降冪→昇冪→不排序。只排序數值欄（讀 data-sort，避開含逗號／
    # ％／獎牌 emoji 的顯示文字），無資料(無 data-sort)一律沉底。各表獨立、不排序時還原原始列序。
    sort_js = """
function _numVal(cell) {
  const ds = cell.dataset.sort;
  return (ds === undefined || ds === '') ? NaN : parseFloat(ds);
}
const SORT_CYCLE = ['', 'desc', 'asc'];
document.querySelectorAll('table').forEach(table => {
  const headers = Array.from(table.querySelectorAll('th.sortable'));
  if (!headers.length) return;
  const tbody = table.tBodies[0];
  const original = Array.from(tbody.rows);  // 記住原始列序，供「不排序」狀態還原
  headers.forEach(th => {
    th.addEventListener('click', () => {
      const next = SORT_CYCLE[(SORT_CYCLE.indexOf(th.dataset.dir || '') + 1) % 3];
      headers.forEach(h => { h.dataset.dir = ''; h.classList.remove('sort-desc', 'sort-asc'); });
      th.dataset.dir = next;
      if (!next) { original.forEach(r => tbody.appendChild(r)); return; }  // 回到不排序：還原
      th.classList.add(next === 'asc' ? 'sort-asc' : 'sort-desc');
      const col = th.cellIndex, asc = next === 'asc';
      Array.from(tbody.rows).sort((ra, rb) => {
        const a = _numVal(ra.cells[col]), b = _numVal(rb.cells[col]);
        const na = Number.isNaN(a), nb = Number.isNaN(b);
        if (na && nb) return 0;
        if (na) return 1;   // 無資料一律沉底，不受升降冪影響
        if (nb) return -1;
        return asc ? a - b : b - a;
      }).forEach(r => tbody.appendChild(r));
    });
  });
});
"""

    # 多檔走勢疊圖：點頂部按鈕開彈窗，把所有標的每日收盤價各以自身起點為基準換算「累積報酬率(%)」後疊在
    # 同一張折線圖（起點＝0%）；x 軸取各檔日期聯集、缺資料日填 null（成立較晚者線自然較短）。重用 daily_js 的 DAILY。
    overlay_js = """
const overlayDialog = document.getElementById('overlayDialog');
let overlayChart;
function renderOverlay() {
  const codes = Object.keys(DAILY);
  const dateSet = new Set();
  codes.forEach(c => DAILY[c].dates.forEach(dt => dateSet.add(dt)));
  const allDates = Array.from(dateSet).sort();  // ISO 日期字串排序＝時間排序
  const palette = ['#1565c0', '#d32f2f', '#2e7d32', '#f9a825', '#6a1b9a', '#00838f',
                   '#ef6c00', '#c2185b', '#3949ab', '#558b2f', '#5d4037', '#0277bd'];
  const series = codes.map((c, i) => {
    const d = DAILY[c], base = d.prices[0], m = new Map();
    d.dates.forEach((dt, k) => m.set(dt, d.prices[k]));
    // 累積報酬率(%)：(當日收盤/起點 - 1) × 100，起點當天＝0%。
    const data = allDates.map(dt => m.has(dt) ? Math.round((m.get(dt) / base - 1) * 10000) / 100 : null);
    const s = { name: c, type: 'line', data, showSymbol: false, smooth: true,
             connectNulls: false, lineStyle: { width: 1.5 }, color: palette[i % palette.length],
             emphasis: { focus: 'series' } };
    // 在第一條 series 掛 0% 基準線（賺賠分界），整張圖只畫一條。
    if (i === 0) s.markLine = { silent: true, symbol: 'none', data: [{ yAxis: 0 }],
             lineStyle: { color: '#999', type: 'dashed' }, label: { show: false } };
    return s;
  });
  if (!overlayChart) overlayChart = echarts.init(document.getElementById('overlayChart'));
  overlayChart.setOption({
    tooltip: { trigger: 'axis', order: 'valueDesc', valueFormatter: v => (v == null ? '—' : (v > 0 ? '+' : '') + v + '%') },
    legend: { type: 'scroll', icon: 'circle', top: 0 },
    dataZoom: [{ type: 'inside' }, { type: 'slider' }],
    xAxis: { type: 'category', data: allDates.map(dt => dt.replace(/-/g, '/')), boundaryGap: false, axisLabel: { hideOverlap: true } },
    yAxis: { type: 'value', name: '累積報酬率 (%)', scale: true, axisLabel: { formatter: '{value}%' } },
    series
  }, true);
  overlayChart.resize();
}
document.getElementById('openOverlay').addEventListener('click', () => {
  overlayDialog.showModal();
  requestAnimationFrame(renderOverlay);  // 等彈窗版面完成再渲染，避免容器量到 0 寬高
});
document.getElementById('closeOverlay').addEventListener('click', () => overlayDialog.close());
window.addEventListener('resize', () => { if (overlayChart) overlayChart.resize(); });
"""

    # 表頭資訊圖示：滑鼠移上去用 tippy.js 顯示該欄位的計算規則與符號定義（HTML 內容由 _build_tips 提供）。
    tips_js = f"""
const TIPS = {json.dumps(_build_tips(), ensure_ascii=False)};
if (window.tippy) tippy('.info', {{
  allowHTML: true,
  content: el => TIPS[el.dataset.tip] || '',
  maxWidth: 340,
  placement: 'bottom',
  delay: [60, 0]
}});
"""

    return f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>台股 ETF / 個股 漲跌追蹤</title>
<script src="https://cdn.jsdelivr.net/npm/echarts@5/dist/echarts.min.js"></script>
<!-- tippy.js 的 UMD build 需要全域 Popper，必須先載入 @popperjs/core 再載 tippy，否則 window.tippy 不會建立 -->
<script src="https://cdn.jsdelivr.net/npm/@popperjs/core@2/dist/umd/popper.min.js"></script>
<script src="https://cdn.jsdelivr.net/npm/tippy.js@6/dist/tippy-bundle.umd.min.js"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/tippy.js@6/dist/tippy.css">
<style>
  body {{ font-family: -apple-system, "Segoe UI", "Microsoft JhengHei", sans-serif;
         margin: 24px; color: #222; background: #fafafa; }}
  h1 {{ font-size: 22px; }}
  h2 {{ margin-top: 32px; border-left: 4px solid #1565c0; padding-left: 8px; }}
  .meta {{ color: #555; font-size: 13px; line-height: 1.6; }}
  .caveat {{ background: #fff8e1; border: 1px solid #ffe082; border-radius: 6px;
             padding: 10px 14px; font-size: 13px; color: #5d4037; margin: 12px 0 24px; }}
  table {{ border-collapse: collapse; width: 100%; background: #fff; margin-bottom: 8px;
           box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  /* 固定列高：漲跌追蹤表多一個「走勢」按鈕欄，固定高度可讓兩個分頁的表格列高一致 */
  th, td {{ height: 36px; box-sizing: border-box; border: 1px solid #e0e0e0; padding: 7px 10px; text-align: left; font-size: 14px; }}
  th {{ background: #1565c0; color: #fff; font-weight: 600; }}
  tbody tr:hover {{ background: #eef4fb; }}
  th.sortable {{ cursor: pointer; user-select: none; position: relative; }}
  th.sortable:hover {{ background: #1976d2; }}
  th.sortable::after {{ content: "▲"; font-size: 10px; opacity: .5; position: absolute; right: 10px; bottom: 45%; }}
  th.sortable::before {{ content: "▼"; font-size: 10px; opacity: .5; position: absolute; right: 10px; top: 45%; }}
  th.sort-desc::before {{ opacity: 1; }}
  th.sort-asc::after {{ opacity: 1; }}
  /* 表頭資訊圖示與 tooltip 內容：公式一行＋符號定義清單，左對齊好讀 */
  .info {{ display: inline-flex; margin-left: 5px; font-size: 12px;
           color: rgba(255,255,255,.7); cursor: help; border: 1px solid;
           border-radius: 50%; width: 12px; height: 12px; align-items: center;
           justify-content: center; }}
  .info:hover {{ color: #fff; }}
  .tippy-box .tip-f {{ font-weight: 600; margin-bottom: 5px; text-align: left; }}
  .tippy-box .tip-d {{ margin: 0; padding-left: 18px; text-align: left; }}
  .tippy-box .tip-d li {{ margin: 2px 0; line-height: 1.5; }}
  td.code {{ text-align: left; font-weight: 600; }}
  td:nth-child(2) {{ text-align: left; }}
  td.num {{ text-align: left; }}
  td.na {{ color: {COLOR_NA}; }}
  .tabs {{ display: flex; flex-wrap: wrap; gap: 4px; margin-top: 12px; }}
  .tab {{ padding: 7px 16px; font-size: 14px; cursor: pointer; color: #1565c0;
          background: #fff; border: 1px solid #1565c0; border-radius: 6px; }}
  .tab.active {{ background: #1565c0; color: #fff; }}
  .page-tabs {{ display: flex; gap: 4px; margin: 18px 0 8px; border-bottom: 2px solid #1565c0; }}
  .page-tab {{ padding: 9px 20px; font-size: 15px; cursor: pointer; color: #1565c0;
               background: #fff; border: 1px solid #1565c0; border-bottom: none;
               border-radius: 8px 8px 0 0; }}
  .page-tab.active {{ background: #1565c0; color: #fff; }}
  .page.hidden {{ display: none; }}
  .chart-box {{ background: #fff; padding: 12px; border-radius: 6px; margin-top: 12px;
               box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  .btn-open {{ margin: 4px 0 18px; padding: 8px 16px; font-size: 14px; cursor: pointer;
               color: #fff; background: #1565c0; border: none; border-radius: 6px; }}
  dialog#chartDialog, dialog#dailyDialog, dialog#overlayDialog {{ width: min(900px, 92vw); border: none; border-radius: 10px;
                        padding: 16px; box-shadow: 0 8px 30px rgba(0,0,0,.25); }}
  dialog#chartDialog::backdrop, dialog#dailyDialog::backdrop, dialog#overlayDialog::backdrop {{ background: rgba(0,0,0,.45); }}
  td.chart-cell {{ text-align: center; }}
  .icon-btn {{ cursor: pointer; border: none; background: none; font-size: 17px;
               padding: 2px 6px; line-height: 1; }}
  .icon-btn:hover {{ transform: scale(1.18); }}
  .dialog-head {{ display: flex; justify-content: space-between; align-items: center; }}
  .btn-close {{ background: none; border: none; font-size: 20px; line-height: 1;
                cursor: pointer; color: #555; padding: 0 4px; }}
</style>
</head>
<body>
<h1>台股 ETF / 個股 漲跌追蹤</h1>
<button id="openCharts" class="btn-open">📊 各區間報酬率比較圖</button>
<button id="openOverlay" class="btn-open">📈 多檔走勢疊圖</button>
<p class="meta">
  資料日期：<b>{data_date}</b>（近一年日線，依還原收盤價計算）<br>
  報表產生時間：{generated_at}（台北時間）<br>
  資料來源：Yahoo Finance chart API · 🥇🥈🥉＝各區塊（大項目）該區間／指標的前三名{gap_note}
</p>

<div class="page-tabs">
  <button class="page-tab active" data-page="track">漲跌追蹤</button>
  <button class="page-tab" data-page="excess">超額報酬（對 0050）</button>
  <button class="page-tab" data-page="risk">風險指標</button>
</div>

<section id="page-track" class="page">
{track_section}
</section>

<section id="page-excess" class="page hidden">
{excess_section}
</section>

<section id="page-risk" class="page hidden">
{risk_section}
</section>

<dialog id="chartDialog">
  <div class="dialog-head">
    <strong>各區間報酬率比較圖</strong>
    <button id="closeCharts" class="btn-close" aria-label="關閉">✕</button>
  </div>
  <div class="tabs">{tabs}</div>
  <div class="chart-box"><div id="chart" style="width:100%;height:460px;"></div></div>
</dialog>

<dialog id="dailyDialog">
  <div class="dialog-head">
    <strong id="dailyTitle"></strong>
    <button id="closeDaily" class="btn-close" aria-label="關閉">✕</button>
  </div>
  <div class="chart-box"><div id="dailyChart" style="width:100%;height:420px;"></div></div>
</dialog>

<dialog id="overlayDialog">
  <div class="dialog-head">
    <strong>多檔走勢疊圖（各檔起點＝0%）</strong>
    <button id="closeOverlay" class="btn-close" aria-label="關閉">✕</button>
  </div>
  <div class="caveat">各檔以自身近一年起點＝0% 換算累積報酬率；成立較晚者線較短、起點日不同，跨檔比較請看重疊區間的相對斜率。點上方圖例可開關個別標的。</div>
  <div class="chart-box"><div id="overlayChart" style="width:100%;height:480px;"></div></div>
</dialog>

<script>{charts_js}{daily_js}{page_js}{sort_js}{overlay_js}{tips_js}</script>
</body>
</html>
"""


def main():
    watchlist_path = sys.argv[1] if len(sys.argv) > 1 else "watchlist.json"
    # 未指定輸出檔名時，預設輸出到 report/ 資料夾下，並帶上執行當天日期戳：report/report_YYYYMMDD.html
    stamp = datetime.now(TZ_TPE).strftime("%Y%m%d")
    out_path = sys.argv[2] if len(sys.argv) > 2 else f"report/report_{stamp}.html"

    groups = load_watchlist(watchlist_path)
    total = sum(len(syms) for _, syms in groups)
    print(f"Tracking {total} symbols in {len(groups)} groups "
          f"({', '.join(name for name, _ in groups)})\n")

    # 先把所有標的抓完再計算：「當日」的基準日需要交易日曆，而交易日曆得由全部標的的日期聯集而來。
    cache = load_price_cache()
    fetched, errors = [], []
    idx = 0
    for name, syms in groups:
        items = []
        for code, dispname in syms:
            idx += 1
            # 顯示抓取進度與實際請求網址；若 fetch 內部重試，[retry] 訊息會接在此行之後。
            print(f"[{idx}/{total}] fetching {code} -> {YAHOO_CHART.format(symbol=to_yahoo_symbol(code))}")
            try:
                meta, series, daily, (from_cache, from_twse) = fetch_chart(code, cache)
                if from_cache:
                    print(f"[backfill] {code} {', '.join(d.isoformat() for d in from_cache)}: "
                          f"source returned nothing; using closes from the local cache",
                          file=sys.stderr)
                if from_twse:
                    print(f"[backfill] {code} {', '.join(d.isoformat() for d in from_twse)}: "
                          f"source returned nothing and the cache had no such day; "
                          f"using TWSE closes", file=sys.stderr)
                items.append((code, dispname, meta, series, daily))
            except (urllib.error.URLError, KeyError, ValueError, TimeoutError) as exc:
                # 失敗就明確記錄並跳過該檔，不讓單一標的拖垮整批（Fail loudly）。
                errors.append((code, exc))
                print(f"[warn] {code} fetch failed: {exc}", file=sys.stderr)
            time.sleep(0.3)  # 對 Yahoo 客氣一點，避免短時間大量請求被擋
        fetched.append((name, items))
    save_price_cache(cache)

    # 交易日曆＝本次所有標的出現過的日期聯集：某一檔缺某天時，仍能從其他標的知道那天有開市。
    market_days = sorted({d for _, items in fetched for *_, series, _ in items for d, _ in series})
    market_latest = market_days[-1] if market_days else None

    groups_rows = []
    for name, items in fetched:
        rows = [compute_row(code, name, dispname, meta, series, daily, market_days)
                for code, dispname, meta, series, daily in items]
        for r in rows:
            if r["latest_date"] != market_latest:
                print(f"[warn] {r['code']} has data only through {r['latest_date']} (latest "
                      f"market trading day is {market_latest}); all returns use the "
                      f"{r['latest_date']} close, a different day from the current-price "
                      f"column.", file=sys.stderr)
            for label, gap_date in r["gaps"].items():
                print(f"[warn] {r['code']} has no close for {gap_date}; the "
                      f"\"{PERIOD_EN[label]}\" column shows no data (so a multi-day move "
                      f"is not reported as a single-day one).", file=sys.stderr)
        groups_rows.append((name, rows))

    all_rows = [r for _, rows in groups_rows for r in rows]
    data_date = max((r["latest_date"] for r in all_rows), default="—")
    generated_at = datetime.now(TZ_TPE).strftime("%Y-%m-%d %H:%M")
    html = build_html(groups_rows, data_date, generated_at)
    out_file = Path(out_path)
    out_file.parent.mkdir(parents=True, exist_ok=True)  # 確保輸出資料夾(如 report/)存在
    out_file.write_text(html, encoding="utf-8")
    print(f"\nReport written: {out_file.resolve()}")

    # 產出後自動以預設瀏覽器開啟。開啟失敗(無顯示環境、未註冊瀏覽器等)只提示、不中斷腳本。
    try:
        opened = webbrowser.open(out_file.resolve().as_uri())
    except (webbrowser.Error, OSError) as exc:
        opened = False
        print(f"(could not launch the browser: {exc})", file=sys.stderr)
    print("Opened the report in the default browser." if opened
          else f"(could not open it automatically; open manually: {out_file.resolve()})")

    if errors:
        print(f"({len(errors)} symbol(s) failed to fetch: {', '.join(c for c, _ in errors)})",
              file=sys.stderr)


if __name__ == "__main__":
    main()
