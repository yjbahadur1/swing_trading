import time
import requests
import pyotp
import pandas as pd
import pandas_ta as ta
from datetime import datetime, timedelta
from tabulate import tabulate
from SmartApi import SmartConnect

# ==========================================
# 1. CONFIGURATION & CREDENTIALS
# ==========================================
API_KEY = "KWNPq73X"
CLIENT_CODE = "AACK465840"
CLIENT_PIN = "0369"
TOTP_SECRET = "PSS3PQN5TCVJ7R4ZJYH667QMLA"

TELEGRAM_BOT_TOKEN = "8613217569:AAE8ejBVSxjNipzz-B5q6nnVyID85NmDv8o"
TELEGRAM_CHAT_ID = "6690812292"

# In-Memory Cache to prevent repeated API calls
CANDLE_CACHE = {}
PIVOT_CACHE = {}

# Target High-Liquidity Universe (F&O / Nifty Active Equities)
LIQUID_UNIVERSE = [
    "RELIANCE", "TATASTEEL", "INFY", "ICICIBANK", "SBIN", "BHARTIARTL",
    "HDFCBANK", "TCS", "LT", "AXISBANK", "MARUTI", "KOTAKBANK",
    "TATAMOTORS", "SUNPHARMA", "NTPC", "TITAN", "BAJFINANCE", "HEROMOTOCO",
    "HCLTECH", "WIPRO", "ULTRACEMCO", "ASIANPAINT", "POWERGRID", "M&M",
    "TECHM", "JSWSTEEL", "ADANIENT", "ADANIPORTS", "COALINDIA", "TATACONSUMER",
    "GRASIM", "HINDALCO", "BPCL", "INDUSINDBK", "EICHERMOT", "DIVISLAB",
    "DRREDDY", "CIPLA", "APOLLOHOSP", "BRITANNIA", "SBILIFE", "HDFCLIFE",
    "BAJAJ-AUTO", "PIDILITIND", "CHOLAFIN", "SHRIRAMFIN", "TRENT", "DMART", "GRANULES"
]

# ==========================================
# 2. HELPER FUNCTIONS
# ==========================================
def send_telegram_alert(message):
    """Sends table formatted notification to Telegram"""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }
    try:
        requests.post(url, json=payload, timeout=10)
    except Exception as e:
        print(f"Failed to send Telegram alert: {e}")

def get_angel_session():
    """Authenticates with Angel One SmartAPI using TOTP"""
    try:
        smart_api = SmartConnect(api_key=API_KEY)
        totp = pyotp.TOTP(TOTP_SECRET).now()
        data = smart_api.generateSession(CLIENT_CODE, CLIENT_PIN, totp)
        if data['status']:
            print("Successfully authenticated with Angel One SmartAPI!\n")
            return smart_api
        else:
            print("Authentication failed:", data.get('message'))
            return None
    except Exception as e:
        print(f"Error logging in: {e}")
        return None

def fetch_tokens():
    """Downloads master instrument JSON and maps tokens"""
    print("Downloading live NSE master instrument list from Angel One...")
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    headers = {"User-Agent": "Mozilla/5.0"}
    
    try:
        resp = requests.get(url, headers=headers, timeout=25)
        if resp.status_code == 200:
            scrip_data = resp.json()
            token_map = {}
            sector_map = {}
            
            for item in scrip_data:
                if item.get("exch_seg") == "NSE" and item.get("symbol", "").endswith("-EQ"):
                    clean_sym = item["symbol"].replace("-EQ", "")
                    token_map[clean_sym] = item["token"]
                    sector_map[clean_sym] = item.get("instrumenttype", "Equity")

            matched_stocks = []
            for sym in LIQUID_UNIVERSE:
                if sym in token_map:
                    matched_stocks.append({
                        "symbol": sym,
                        "token": token_map[sym],
                        "sector": sector_map.get(sym, "Capital Goods")
                    })

            print(f"Loaded {len(matched_stocks)} liquid stocks for dynamic scanning.")
            return matched_stocks
    except Exception as e:
        print(f"Error fetching tokens: {e}")
    return []

# ==========================================
# 3. RATE-SAFE CANDLE FETCHING & ANALYSIS
# ==========================================
def fetch_candles_cached(smart_api, token, symbol):
    """Fetches candle data with cache fallback and backoff on AB1021"""
    to_date = datetime.now()
    from_date = to_date - timedelta(days=4)

    params = {
        "exchange": "NSE",
        "symboltoken": token,
        "interval": "FIVE_MINUTE",
        "fromdate": from_date.strftime("%Y-%m-%d 09:15"),
        "todate": to_date.strftime("%Y-%m-%d %H:%M")
    }

    response = None
    try:
        response = smart_api.getCandleData(params)
        
        # Pause 20 seconds on rate limit hit to let window reset
        if response and response.get("errorcode") == "AB1021":
            print(f"⚠️ Rate limit on {symbol}. Pausing 20s...")
            time.sleep(20.0)
            return CANDLE_CACHE.get(token, None)
            
    except Exception:
        # Timeout safeguard: return cached data if available
        print(f"⚠️ Connection timeout on {symbol}. Using local cache.")
        return CANDLE_CACHE.get(token, None)

    if response and response.get("status") and response.get("data"):
        columns = ["timestamp", "open", "high", "low", "close", "volume"]
        df = pd.DataFrame(response["data"], columns=columns)
        CANDLE_CACHE[token] = df
        return df

    return CANDLE_CACHE.get(token, None)

def analyze_stock(smart_api, stock):
    """Computes exact metrics matching required screenshot output"""
    df = fetch_candles_cached(smart_api, stock["token"], stock["symbol"])
    if df is None or df.empty or len(df) < 30:
        return None

    # Technical Indicators
    st = ta.supertrend(df['high'], df['low'], df['close'], length=10, multiplier=3)
    df = pd.concat([df, st], axis=1)

    df['RSI'] = ta.rsi(df['close'], length=14)

    df['OBV'] = ta.obv(df['close'], df['volume'])
    obv_start = df['OBV'].iloc[-10]
    obv_end = df['OBV'].iloc[-1]
    obv_pct = round(((obv_end - obv_start) / (abs(obv_start) + 1)) * 100, 2) if obv_start != 0 else 0.0

    # Daily Pivot Calculation (Cached per token per session)
    if stock["token"] not in PIVOT_CACHE:
        prev_day = df.iloc[-75:]
        p_high = prev_day['high'].max()
        p_low = prev_day['low'].min()
        p_close = prev_day['close'].iloc[-1]
        pivot = (p_high + p_low + p_close) / 3
        PIVOT_CACHE[stock["token"]] = (2 * pivot) - p_low

    r1_pivot = PIVOT_CACHE[stock["token"]]

    latest = df.iloc[-1]
    ltp = latest['close']
    vol_l = round(latest['volume'] / 100000, 2)
    rsi = round(latest.get('RSI', 50), 2)
    supertrend_val = round(latest.get('SUPERT_10_3.0', ltp), 2)
    supertrend_dir = latest.get('SUPERTd_10_3.0', 0)

    # Filter strictly for active bullish momentum
    if supertrend_dir != 1 or ltp < supertrend_val:
        return None

    return {
        "stock": stock["symbol"],
        "ltp": f"{ltp:.2f}",
        "strend": f"{supertrend_val:.2f}",
        "r1": f"{r1_pivot:.2f}",
        "rsi": f"{rsi:.2f}",
        "vol": f"{vol_l:.2f}",
        "obv": f"{obv_pct:.2f}%",
        "sector": stock["sector"],
        "status": "Bullish",
        "score": rsi + obv_pct
    }

# ==========================================
# 4. TABLE FORMATTER
# ==========================================
def build_screenshot_table(candidates):
    """Formats output table matching screenshot layout"""
    top_candidates = sorted(candidates, key=lambda x: x["score"], reverse=True)[:10]

    table_data = []
    for c in top_candidates:
        table_data.append([
            c["stock"],
            c["ltp"],
            c["strend"],
            c["r1"],
            c["rsi"],
            c["vol"],
            c["obv"],
            c["sector"],
            c["status"]
        ])

    headers = ["Stock", "LTP", "Supertrend", "R1 Pivot", "RSI", "Vol (L)", "OBV %", "Sector", "Sector Status"]
    return tabulate(table_data, headers=headers, tablefmt="plain")

# ==========================================
# 5. MAIN LOOP
# ==========================================
def run_scanner():
    smart_api = get_angel_session()
    if not smart_api:
        return

    stocks = fetch_tokens()
    if not stocks:
        print("No stocks loaded. Exiting...")
        return

    while True:
        now = datetime.now()
        current_time = (now.hour, now.minute)

        if now.weekday() < 5 and (9, 15) <= current_time <= (15, 30):
            print(f"\n[DYNAMIC LIVE MARKET SCAN] Cycle started at {now.strftime('%H:%M:%S')}...")
            candidates = []

            for stock in stocks:
                res = analyze_stock(smart_api, stock)
                if res:
                    candidates.append(res)
                
                # 2.5s pacing prevents AB1021 rate limits entirely
                time.sleep(2.5)

            if candidates:
                raw_table = build_screenshot_table(candidates)

                print("\n========================= LIVE TERMINAL SCANNER OUTPUT =========================")
                print(raw_table)
                print("==================================================================================")

                telegram_msg = "📊 *5-Min F&O Stock Momentum Candidates*\n\n"
                telegram_msg += "```text\n"
                telegram_msg += raw_table + "\n"
                telegram_msg += "```\n"
                telegram_msg += "💡 *Live Angel One API Market Feed*"

                send_telegram_alert(telegram_msg)
                print("\nPushed live dynamic candidates to Telegram!")
            else:
                print("No candidate stocks met momentum criteria in this cycle.")

        else:
            print(f"Market Closed ({now.strftime('%H:%M:%S')}). Waiting for market hours (09:15 AM)...")

        time.sleep(300)

if __name__ == "__main__":
    run_scanner()