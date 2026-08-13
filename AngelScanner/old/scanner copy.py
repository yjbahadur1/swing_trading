"""
5-Min F&O Stock Momentum Scanner -> Telegram (Angel One SmartAPI)
==================================================================
Scans a universe of NSE F&O stocks every 5 minutes, ranks them by a
momentum score (Supertrend + RSI + Pivot + OBV + Volume), and pushes
a styled table IMAGE to Telegram (matches a dashboard look — plain
Telegram text messages cannot render colored tables, so we render
the table as a PNG with matplotlib and send it via sendPhoto).

SETUP
-----
1. Put your real secrets in environment variables (never hardcode
   them in the script) — e.g. in a `.env` file loaded by python-dotenv,
   or exported in your shell:

       export ANGEL_API_KEY="..."
       export ANGEL_CLIENT_CODE="..."
       export ANGEL_CLIENT_PIN="..."
       export ANGEL_TOTP_SECRET="..."
       export TELEGRAM_BOT_TOKEN="..."
       export TELEGRAM_CHAT_ID="..."

   IMPORTANT: if you previously pasted real credentials anywhere
   public (chat, GitHub, etc.), rotate them now:
     - Angel One: regenerate API key + reset TOTP in the SmartAPI portal
     - Telegram: /revoke and get a new token from @BotFather

2. pip install smartapi-python pyotp pandas pandas_ta matplotlib requests

3. python momentum_scanner.py
"""

import os
import time
import io
import requests
import pandas as pd
import pandas_ta as ta
import pyotp
from datetime import datetime, timedelta
from SmartApi import SmartConnect
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt

try:
    from dotenv import load_dotenv
    load_dotenv()  # reads a .env file placed next to this script, if present
except ImportError:
    pass  # falls back to real OS environment variables if python-dotenv isn't installed

# ==========================================
# 1. CONFIGURATION & CREDENTIALS
# ==========================================
API_KEY = os.environ.get("ANGEL_API_KEY", "")
CLIENT_CODE = os.environ.get("ANGEL_CLIENT_CODE", "")
CLIENT_PIN = os.environ.get("ANGEL_CLIENT_PIN", "")
TOTP_SECRET = os.environ.get("ANGEL_TOTP_SECRET", "")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

_missing = [name for name, val in [
    ("ANGEL_API_KEY", API_KEY), ("ANGEL_CLIENT_CODE", CLIENT_CODE),
    ("ANGEL_CLIENT_PIN", CLIENT_PIN), ("ANGEL_TOTP_SECRET", TOTP_SECRET),
    ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN), ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
] if not val]
if _missing:
    raise SystemExit(
        "Missing required config: " + ", ".join(_missing) +
        "\nSet these as environment variables, or create a .env file next to this "
        "script (see .env.example) with python-dotenv installed (pip install python-dotenv)."
    )

# Scan tuning
SCAN_INTERVAL_SECONDS = 300           # 5 minutes
STOCK_UNIVERSE_CAP = 200              # F&O universe is naturally ~180-200 stocks
MIN_SECONDS_BETWEEN_CALLS = 1.1       # conservative pacing for the historical-data endpoint
                                       # (its real-world limit is tighter than the general 3 req/sec)
MAX_RETRIES = 5
TOP_N = 10                            # how many rows to show in the table
RSI_BULLISH_MIN = 60                  # "momentum candidate" thresholds
RSI_BEARISH_MAX = 40

# ==========================================
# 2. SECTOR MAP
# ==========================================
# Angel One's scrip master does NOT include sector data, so this has to
# come from a separate source. Below is a starter map for common
# large/mid-cap F&O names — extend it with your own list, or load a
# CSV (symbol,sector) at startup if you have one (e.g. NSE's published
# sector classification / an index constituent file).
SECTOR_MAP = {
    "DMART": "Consumer Services", "GRANULES": "Healthcare",
    "MSUMI": "Automobile and Auto Components", "PGEL": "Consumer Durables",
    "PIIND": "Chemicals", "SIEMENS": "Capital Goods", "WHIRLPOOL": "Consumer Durables",
    "RELIANCE": "Oil Gas & Consumable Fuels", "TCS": "Information Technology",
    "HDFCBANK": "Financial Services", "ICICIBANK": "Financial Services",
    "INFY": "Information Technology", "HINDUNILVR": "FMCG", "ITC": "FMCG",
    "SBIN": "Financial Services", "BHARTIARTL": "Telecommunication",
    "KOTAKBANK": "Financial Services", "LT": "Construction",
    "AXISBANK": "Financial Services", "MARUTI": "Automobile and Auto Components",
    "SUNPHARMA": "Healthcare", "TITAN": "Consumer Durables",
    "ULTRACEMCO": "Construction Materials", "NESTLEIND": "FMCG",
    "TATASTEEL": "Metals & Mining", "TATAMOTORS": "Automobile and Auto Components",
    "BAJFINANCE": "Financial Services", "ASIANPAINT": "Consumer Durables",
    "WIPRO": "Information Technology", "ADANIENT": "Metals & Mining",
    "HCLTECH": "Information Technology", "POWERGRID": "Power",
    "NTPC": "Power", "ONGC": "Oil Gas & Consumable Fuels",
}

def get_sector(symbol: str) -> str:
    return SECTOR_MAP.get(symbol, "Others")

# F&O-eligible NSE stocks (underlying equities with listed futures/options).
# NSE reviews this list periodically (stocks are added/removed roughly quarterly),
# so treat this as a reasonable starting set and cross-check against NSE's
# published F&O list (nseindia.com) every few months.
FNO_STOCKS = {
    "RELIANCE","TCS","HDFCBANK","ICICIBANK","INFY","HINDUNILVR","ITC","SBIN",
    "BHARTIARTL","KOTAKBANK","LT","AXISBANK","MARUTI","SUNPHARMA","TITAN",
    "ULTRACEMCO","NESTLEIND","TATASTEEL","TATAMOTORS","BAJFINANCE","ASIANPAINT",
    "WIPRO","ADANIENT","HCLTECH","POWERGRID","NTPC","ONGC","DMART","GRANULES",
    "MSUMI","PGEL","PIIND","SIEMENS","WHIRLPOOL","ADANIPORTS","APOLLOHOSP",
    "BAJAJFINSV","BAJAJ-AUTO","BPCL","BRITANNIA","CIPLA","COALINDIA","DIVISLAB",
    "DRREDDY","EICHERMOT","GRASIM","HDFCLIFE","HEROMOTOCO","HINDALCO",
    "INDUSINDBK","JSWSTEEL","M&M","SBILIFE","SHREECEM","TATACONSUM","TECHM",
    "UPL","BAJAJHLDNG","GODREJCP","DABUR","PIDILITIND","HAVELLS","AMBUJACEM",
    "ACC","AUROPHARMA","BANDHANBNK","BANKBARODA","BERGEPAINT","BIOCON",
    "BOSCHLTD","CANBK","CHOLAFIN","COLPAL","CONCOR","CUMMINSIND","DLF",
    "GAIL","GLENMARK","GODREJPROP","HDFCAMC","ICICIGI","ICICIPRULI","IDFCFIRSTB",
    "IGL","INDIGO","INDUSTOWER","IOC","IRCTC","JINDALSTEL","JUBLFOOD","LICHSGFIN",
    "LTIM","LUPIN","MARICO","MCDOWELL-N","MFSL","MOTHERSON","MPHASIS","MRF",
    "MUTHOOTFIN","NAUKRI","NMDC","OBEROIRLTY","OFSS","PAGEIND","PEL","PETRONET",
    "PFC","PNB","POLYCAB","RECLTD","SAIL","SBICARD","SIEMENS","SRF","SRTRANSFIN",
    "TATACHEM","TATAPOWER","TORNTPHARM","TRENT","TVSMOTOR","UBL","VEDL","VOLTAS",
    "ZYDUSLIFE","ABB","ABCAPITAL","ABFRL","ALKEM","APLAPOLLO","ASHOKLEY",
    "ASTRAL","ATUL","AUBANK","BALKRISNIND","BATAINDIA","BEL","BHARATFORG",
    "BHEL","CANFINHOME","CROMPTON","DEEPAKNTR","DELTACORP","ESCORTS","EXIDEIND",
    "FEDERALBNK","GMRINFRA","GNFC","GUJGASLTD","HAL","HINDCOPPER","HINDPETRO",
    "IBULHSGFIN","IDEA","IEX","INDHOTEL","INDIAMART","IPCALAB","JKCEMENT",
    "L&TFH","LAURUSLABS","MANAPPURAM","MGL","NATIONALUM","NAVINFLUOR",
    "OIL","PERSISTENT","PFIZER","PVRINOX","RAIN","RAMCOCEM","SUNTV","SYNGENE",
    "TATACOMM","TATAELXSI","VBL","WHIRLPOOL","ZEEL",
}

# ==========================================
# 3. RATE LIMITER
# ==========================================
class RateLimiter:
    """Enforces a minimum gap between consecutive API calls, process-wide.
    A fixed time.sleep() per call isn't enough on its own once retries stack
    up — this tracks the actual last-call timestamp so every call (including
    retries) respects the same minimum spacing."""
    def __init__(self, min_interval: float):
        self.min_interval = min_interval
        self._last_call = 0.0

    def wait(self):
        elapsed = time.monotonic() - self._last_call
        remaining = self.min_interval - elapsed
        if remaining > 0:
            time.sleep(remaining)
        self._last_call = time.monotonic()


candle_rate_limiter = RateLimiter(MIN_SECONDS_BETWEEN_CALLS)

# ==========================================
# 4. TELEGRAM HELPERS
# ==========================================
def send_telegram_alert(message: str):
    """Sends a plain/markdown text notification to Telegram."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "Markdown"}
    try:
        r = requests.post(url, json=payload, timeout=10)
        if not r.ok:
            print(f"Telegram sendMessage failed: {r.text}")
    except Exception as e:
        print(f"Failed to send Telegram alert: {e}")


def send_telegram_photo(png_bytes: bytes, caption: str = ""):
    """Sends a rendered table image to Telegram (this is what replicates
    the colored dashboard-style table — Telegram text messages can't do
    colored cells/backgrounds)."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendPhoto"
    files = {"photo": ("scanner.png", png_bytes, "image/png")}
    data = {"chat_id": TELEGRAM_CHAT_ID, "caption": caption}
    try:
        r = requests.post(url, data=data, files=files, timeout=20)
        if not r.ok:
            print(f"Telegram sendPhoto failed: {r.text}")
    except Exception as e:
        print(f"Failed to send Telegram photo: {e}")

# ==========================================
# 4. ANGEL ONE SESSION
# ==========================================
def get_angel_session():
    try:
        smart_api = SmartConnect(api_key=API_KEY)
        totp = pyotp.TOTP(TOTP_SECRET).now()
        data = smart_api.generateSession(CLIENT_CODE, CLIENT_PIN, totp)
        if data.get("status"):
            print("Authenticated with Angel One SmartAPI.")
            return smart_api
        print("Authentication failed:", data.get("message"))
        return None
    except Exception as e:
        print(f"Error logging in: {e}")
        return None


def fetch_nifty_500_tokens():
    """Downloads the Angel One scrip master and returns NSE cash equities."""
    print("Downloading master instrument list from Angel One...")
    urls = [
        "https://margincalculator.angelone.in/OpenAPI_File/files/OpenAPIScripMaster.json",
        "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json",
    ]
    headers = {"User-Agent": "Mozilla/5.0"}
    for target_url in urls:
        try:
            resp = requests.get(target_url, headers=headers, timeout=30)
            if resp.status_code != 200:
                continue
            scrip_data = resp.json()
            equity_list = [
                {"symbol": item["symbol"].replace("-EQ", ""), "token": item["token"]}
                for item in scrip_data
                if item.get("exch_seg") == "NSE" and item.get("symbol", "").endswith("-EQ")
            ]
            if equity_list:
                print(f"Loaded {len(equity_list)} NSE equity instruments.")
                return equity_list
        except Exception as e:
            print(f"  ...failed on {target_url}: {e}")
            continue
    print("Error fetching master JSON from all endpoints.")
    return []

# ==========================================
# 5. SCORING ENGINE
# ==========================================
def analyze_stock(smart_api, stock):
    to_date = datetime.now()
    from_date = to_date - timedelta(days=6)

    params = {
        "exchange": "NSE",
        "symboltoken": stock["token"],
        "interval": "FIVE_MINUTE",
        "fromdate": from_date.strftime("%Y-%m-%d 09:15"),
        "todate": to_date.strftime("%Y-%m-%d %H:%M"),
    }

    response = None
    backoff = 3.0
    for attempt in range(MAX_RETRIES):
        candle_rate_limiter.wait()
        try:
            response = smart_api.getCandleData(params)
            if response and response.get("errorcode") == "AB1021":
                print(f"  rate limited on {stock['symbol']}, backing off {backoff:.0f}s (attempt {attempt+1}/{MAX_RETRIES})")
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
                continue
            if response and response.get("status"):
                break
        except Exception as e:
            print(f"  error fetching {stock['symbol']}: {e}")
            time.sleep(backoff)
            backoff = min(backoff * 2, 30)

    if not response or not response.get("status") or not response.get("data"):
        return None

    df = pd.DataFrame(response["data"], columns=["timestamp", "open", "high", "low", "close", "volume"])
    if df.empty or len(df) < 30:
        return None

    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df["date"] = df["timestamp"].dt.date

    # --- indicators on the full frame ---
    bb = ta.bbands(df["close"], length=20, std=2)
    df = pd.concat([df, bb], axis=1)

    st = ta.supertrend(df["high"], df["low"], df["close"], length=10, multiplier=3)
    df = pd.concat([df, st], axis=1)

    df["RSI"] = ta.rsi(df["close"], length=14)
    df["OBV"] = ta.obv(df["close"], df["volume"])

    # --- previous COMPLETE trading day (for pivots), not just last 75 rows ---
    unique_dates = sorted(df["date"].unique())
    if len(unique_dates) < 2:
        return None  # not enough history for a real previous-day pivot
    today = unique_dates[-1]
    prev_day = unique_dates[-2]
    prev_df = df[df["date"] == prev_day]
    if prev_df.empty:
        return None

    prev_high, prev_low, prev_close = prev_df["high"].max(), prev_df["low"].min(), prev_df["close"].iloc[-1]
    pivot = (prev_high + prev_low + prev_close) / 3
    r1 = (2 * pivot) - prev_low
    r2 = pivot + (prev_high - prev_low)
    s1 = (2 * pivot) - prev_high

    latest = df.iloc[-1]
    close = latest["close"]
    volume = latest["volume"]
    avg_vol = df["volume"].tail(20).mean()
    vol_ratio = round(volume / (avg_vol + 1), 2)
    vol_lakh = round(volume / 100000, 2)
    rsi = round(latest.get("RSI", 50), 1)

    bb_lower = latest.get("BBL_20_2.0", close * 0.98)
    bb_upper = latest.get("BBU_20_2.0", close * 1.02)
    supertrend_val = latest.get("SUPERT_10_3.0", close)
    supertrend_dir = latest.get("SUPERTd_10_3.0", 0)

    # OBV % change over last 20 candles (momentum in volume flow)
    obv_now = latest["OBV"]
    obv_then = df["OBV"].iloc[-21] if len(df) > 21 else df["OBV"].iloc[0]
    obv_pct = round(((obv_now - obv_then) / (abs(obv_then) + 1)) * 100, 2)

    score = 0
    action = "BUY" if supertrend_dir == 1 else "SELL"

    if supertrend_dir == 1:
        if close > bb_upper: score += 40
        if rsi > 55: score += 30
        if close > pivot: score += 20
        score += min(vol_ratio * 10, 30)
        target = round(r1 if r1 > close else r2, 2)
        stop_loss = round(bb_lower, 2)
        sector_status = "Bullish" if rsi > RSI_BULLISH_MIN else "Neutral"
    else:
        if close < bb_lower: score += 40
        if rsi < 45: score += 30
        if close < pivot: score += 20
        score += min(vol_ratio * 10, 30)
        target = round(s1, 2)
        stop_loss = round(bb_upper, 2)
        sector_status = "Bearish" if rsi < RSI_BEARISH_MAX else "Neutral"

    return {
        "symbol": stock["symbol"],
        "action": action,
        "ltp": round(close, 2),
        "supertrend": round(supertrend_val, 2),
        "r1_pivot": round(r1, 2),
        "rsi": rsi,
        "vol_lakh": vol_lakh,
        "obv_pct": obv_pct,
        "sector": get_sector(stock["symbol"]),
        "sector_status": sector_status,
        "target": target,
        "stop_loss": stop_loss,
        "score": score,
    }

# ==========================================
# 6. IMAGE TABLE RENDERER (matches dashboard style)
# ==========================================
def render_table_image(rows, title="5-Min F&O Stock Momentum Candidates") -> bytes:
    columns = ["Stock", "LTP", "Supertrend", "R1 Pivot", "RSI", "Vol (L)", "OBV %", "Sector", "Sector Status"]
    cell_text = []
    for r in rows:
        cell_text.append([
            r["symbol"], f'{r["ltp"]:.2f}', f'{r["supertrend"]:.2f}', f'{r["r1_pivot"]:.2f}',
            f'{r["rsi"]:.1f}', f'{r["vol_lakh"]:.2f}', f'{r["obv_pct"]:+.2f}%',
            r["sector"], r["sector_status"],
        ])

    n_rows = len(cell_text) + 1
    fig_height = 0.5 + 0.42 * n_rows
    fig, ax = plt.subplots(figsize=(13, fig_height))
    fig.patch.set_facecolor("#0d0d0d")
    ax.set_facecolor("#0d0d0d")
    ax.axis("off")

    ax.set_title(title, color="#c77dff", fontsize=15, fontweight="bold", pad=18)

    table = ax.table(cellText=cell_text, colLabels=columns, cellLoc="center", loc="center")
    table.auto_set_font_size(False)
    table.set_fontsize(10)
    table.scale(1, 1.8)

    for (row, col), cell in table.get_celld().items():
        cell.set_edgecolor("#333333")
        if row == 0:
            cell.set_facecolor("#1a1a1a")
            cell.set_text_props(color="#e879f9", fontweight="bold")
        else:
            cell.set_facecolor("#141414")
            text = cell.get_text().get_text()
            color = "#e5e5e5"
            if col == 0:
                color = "#facc15"          # stock symbol - yellow
            elif col == 1:
                color = "#22d3ee"          # LTP - cyan
            elif col == 8:
                color = "#4ade80" if text == "Bullish" else ("#f87171" if text == "Bearish" else "#a3a3a3")
            cell.set_text_props(color=color)

    buf = io.BytesIO()
    plt.tight_layout()
    plt.savefig(buf, format="png", dpi=170, facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.read()

# ==========================================
# 7. SCAN CYCLE
# ==========================================
def run_scan_cycle(smart_api, stock_universe, title):
    candidates = []
    for stock in stock_universe:
        res = analyze_stock(smart_api, stock)
        if res:
            candidates.append(res)
        # no extra sleep here — candle_rate_limiter already paces every call

    # keep only genuine momentum candidates (matches the screenshot's criteria)
    filtered = [
        c for c in candidates
        if (c["action"] == "BUY" and c["rsi"] > RSI_BULLISH_MIN)
        or (c["action"] == "SELL" and c["rsi"] < RSI_BEARISH_MAX)
    ]
    top = sorted(filtered, key=lambda x: x["score"], reverse=True)[:TOP_N]

    if not top:
        print("No momentum candidates this cycle.")
        return

    png = render_table_image(top, title)
    send_telegram_photo(png, caption=title)
    print(f"Sent {len(top)} candidates to Telegram.")

# ==========================================
# 8. MAIN LOOP
# ==========================================
def run_scanner():
    smart_api = get_angel_session()
    if not smart_api:
        return

    all_stocks = fetch_nifty_500_tokens()
    if not all_stocks:
        print("No stocks loaded. Exiting.")
        return

    # restrict to actual F&O-eligible names — this is both correct for a
    # scanner titled "F&O Stock Momentum" and cuts the API-call volume way
    # down (was pulling 300 arbitrary equities before, many not even F&O)
    stock_universe = [s for s in all_stocks if s["symbol"] in FNO_STOCKS][:STOCK_UNIVERSE_CAP]
    print(f"F&O universe matched: {len(stock_universe)} stocks.")
    eod_alert_sent = False

    while True:
        now = datetime.now()
        current_time = (now.hour, now.minute)

        if now.weekday() < 5 and (9, 15) <= current_time <= (15, 30):
            if current_time < (15, 15):
                print(f"\n[SCAN] {now.strftime('%H:%M:%S')} — scanning {len(stock_universe)} stocks...")
                run_scan_cycle(smart_api, stock_universe, f"5-Min F&O Stock Momentum Candidates ({now.strftime('%H:%M')})")
            elif not eod_alert_sent:
                print(f"\n[EOD SCAN] {now.strftime('%H:%M:%S')} — building next-day watchlist...")
                run_scan_cycle(smart_api, stock_universe, "Next-Day BTST / Intraday Picks (EOD Scan)")
                eod_alert_sent = True

            if current_time >= (15, 30):
                eod_alert_sent = False
        else:
            print(f"Market closed ({now.strftime('%H:%M:%S')}). Waiting...")

        time.sleep(SCAN_INTERVAL_SECONDS)


if __name__ == "__main__":
    run_scanner()
