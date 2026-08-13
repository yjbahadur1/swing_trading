import time
import requests
import pandas as pd
import pyotp
import pandas_ta as ta
from ta.momentum import RSIIndicator
from ta.volume import OnBalanceVolumeIndicator
from SmartApi import SmartConnect

# ==========================================
# 1. API CONFIGURATION
# ==========================================
API_KEY = "YOUR_ANGEL_ONE_API_KEY"
CLIENT_ID = "YOUR_CLIENT_ID"
PASSWORD = "YOUR_PASSWORD"
TOTP_KEY = "YOUR_TOTP_KEY"

TELEGRAM_BOT_TOKEN = "8613217569:AAE8ejBVSxjNipzz-B5q6nnVyID85NmDv8o"
TELEGRAM_CHAT_ID = "6690812292"

# ==========================================
# 2. FETCH NSE STOCK SCRIP TOKENS
# ==========================================
def get_nifty500_tokens():
    print("Fetching Scrip Master from Angel One...")
    scrip_url = "https://margincalculator.angelbroking.com/OpenAPI_ScripHeader/OpenAPIScripMaster.json"
    response = requests.get(scrip_url).json()
    
    nifty500_list = []
    for scrip in response:
        if scrip.get('exch_seg') == 'NSE' and scrip.get('symbol', '').endswith('-EQ'):
            symbol_clean = scrip['symbol'].replace('-EQ', '')
            nifty500_list.append({
                "symbol": symbol_clean,
                "token": scrip['token']
            })
            if len(nifty500_list) >= 500:
                break
    return nifty500_list

# ==========================================
# 3. LOGIN TO ANGEL ONE
# ==========================================
smart_api = SmartConnect(api_key=API_KEY)
totp_code = pyotp.TOTP(TOTP_KEY).now()
session_data = smart_api.generateSession(CLIENT_ID, PASSWORD, totp_code)

# ==========================================
# 4. TECHNICAL INDICATORS SCANNER
# ==========================================
def analyze_stock(stock):
    try:
        param = {
            "exchange": "NSE",
            "symboltoken": stock['token'],
            "interval": "FIVE_MINUTE",
            "fromdate": "2026-08-03 09:15",
            "todate": "2026-08-03 15:30"
        }
        res = smart_api.getCandleData(param)
        if not res or not res.get('status') or not res.get('data'):
            return None

        df = pd.DataFrame(res['data'], columns=['datetime', 'open', 'high', 'low', 'close', 'volume'])
        if len(df) < 20:
            return None

        df['close'] = df['close'].astype(float)
        df['high'] = df['high'].astype(float)
        df['low'] = df['low'].astype(float)
        df['volume'] = df['volume'].astype(float)

        ltp = df['close'].iloc[-1]

        # Calculate RSI (14)
        rsi = round(RSIIndicator(close=df['close'], window=14).rsi().iloc[-1], 1)
        vol_lakhs = round(df['volume'].iloc[-1] / 100000, 2)

        # Calculate Supertrend (10, 3) using pandas_ta
        st_df = ta.supertrend(df['high'], df['low'], df['close'], length=10, multiplier=3)
        st_val = round(st_df['SUPERT_10_3.0'].iloc[-1], 2)

        # Pivot R1 Calculation
        high_prev = df['high'].max()
        low_prev = df['low'].min()
        close_prev = df['close'].iloc[-1]
        pivot = (high_prev + low_prev + close_prev) / 3
        r1_pivot = round((2 * pivot) - low_prev, 2)

        # OBV % Change
        obv = OnBalanceVolumeIndicator(close=df['close'], volume=df['volume']).on_balance_volume()
        obv_pct = round(((obv.iloc[-1] - obv.iloc[-5]) / abs(obv.iloc[-5])) * 100, 2) if len(obv) >= 5 else 0.0

        # Bullish Strategy Filter
        if rsi >= 70 and ltp > st_val:
            return {
                "symbol": stock['symbol'],
                "ltp": ltp,
                "supertrend": st_val,
                "r1": r1_pivot,
                "rsi": rsi,
                "vol": vol_lakhs,
                "obv": f"{obv_pct}%"
            }
    except Exception:
        pass
    return None

# ==========================================
# 5. TELEGRAM SENDER
# ==========================================
def send_telegram_table(candidates):
    if not candidates:
        print("No bullish candidates identified.")
        return

    msg = "📊 *Top Nifty 500 Momentum Candidates (5-Min)*\n\n"
    table_text = "```\n"
    table_text += f"{'Stock':<10} {'LTP':<8} {'ST':<8} {'R1':<8} {'RSI':<5} {'Vol(L)':<6}\n"
    table_text += "-" * 50 + "\n"
    
    sorted_candidates = sorted(candidates, key=lambda x: x['rsi'], reverse=True)[:15]

    for item in sorted_candidates:
        table_text += f"{item['symbol']:<10} {item['ltp']:<8.1f} {item['supertrend']:<8.1f} {item['r1']:<8.1f} {item['rsi']:<5.1f} {item['vol']:<6.2f}\n"
    
    table_text += "```"
    
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": msg + table_text,
        "parse_mode": "Markdown"
    }
    requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage", json=payload)

# ==========================================
# 6. EXECUTION LOOP
# ==========================================
if __name__ == "__main__":
    stocks_list = get_nifty500_tokens()
    print(f"Scanning {len(stocks_list)} stocks...")
    
    candidates = []
    for stock in stocks_list:
        data = analyze_stock(stock)
        if data:
            candidates.append(data)
        time.sleep(0.35)

    send_telegram_table(candidates)