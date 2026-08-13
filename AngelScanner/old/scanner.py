import os
import time
import datetime
import requests
import pyotp
import pandas as pd
import pandas_ta as ta
from SmartApi import SmartConnect

# ==========================================
# 1. CONFIGURATION & CREDENTIALS
# ==========================================
ANGEL_API_KEY = "KWNPq73X"
ANGEL_CLIENT_CODE = "AACK465840"
ANGEL_PIN = "0369"
ANGEL_TOTP_SECRET = "PSS3PQN5TCVJ7R4ZJYH667QMLA"

TELEGRAM_BOT_TOKEN = "8613217569:AAE8ejBVSxjNipzz-B5q6nnVyID85NmDv8o"
TELEGRAM_CHAT_ID = "6690812292"

# Fallback Watchlist (used if top gainers API returns empty or off-market)
DEFAULT_WATCHLIST = [
    {"symbol": "RELIANCE-EQ", "token": "2885", "exch_seg": "NSE", "sector": "Energy"},
    {"symbol": "TCS-EQ", "token": "11536", "exch_seg": "NSE", "sector": "IT Services"},
    {"symbol": "INFY-EQ", "token": "1594", "exch_seg": "NSE", "sector": "IT Services"},
    {"symbol": "ICICIBANK-EQ", "token": "4963", "exch_seg": "NSE", "sector": "Banking"},
    {"symbol": "HDFCBANK-EQ", "token": "1333", "exch_seg": "NSE", "sector": "Banking"},
]

# ==========================================
# 2. HELPER & API UTILITIES
# ==========================================
class AngelConnectHandler:
    """Handles connection, authentication, market data fetching, and rate-limit safety."""

    def __init__(self, api_key, client_code, pin, totp_secret):
        self.api_key = api_key
        self.client_code = client_code
        self.pin = pin
        self.totp_secret = totp_secret
        self.smart_api = None
        self.connect()

    def connect(self):
        try:
            self.smart_api = SmartConnect(api_key=self.api_key)
            totp = pyotp.TOTP(self.totp_secret).now()
            data = self.smart_api.generateSession(self.client_code, self.pin, totp)
            if data and isinstance(data, dict) and data.get('status'):
                print(" Successfully authenticated with Angel One SmartAPI.")
            else:
                msg = data.get('message') if isinstance(data, dict) else 'Unknown error'
                raise Exception(f"Login failed: {msg}")
        except Exception as e:
            print(f"❌ Connection Error: {e}")
            raise e

    def fetch_top_gainers(self, top_n=10):
        """Fetches real-time Top Gainers with flexible fallback parameter keys."""
        time.sleep(2.5)  # Strict rate limit delay
        
        # We try lowercase first as required by current Angel API REST specs
        params = {
            "datatype": "percentgainer",
            "expirytype": "NEAR"
        }
        
        try:
            response = self.smart_api.gainersLosers(params)
            
            # If lowercase fails, attempt uppercase fallback automatically
            if response and isinstance(response, dict) and response.get('message') == 'Invalid data type':
                params["datatype"] = "PERCENTGAINER"
                response = self.smart_api.gainersLosers(params)

            if response and isinstance(response, dict) and response.get('status') and response.get('data'):
                raw_gainers = response['data']
                gainers = []
                for item in raw_gainers[:top_n]:
                    gainers.append({
                        "symbol": item.get("tradingSymbol", "N/A"),
                        "token": str(item.get("symbolToken")),
                        "exch_seg": "NSE",
                        "sector": "Top Gainer",
                        "ltp": float(item.get("ltp", 0)),
                        "pChange": float(item.get("percentChange", 0))
                    })
                print(f"📊 Successfully retrieved top {len(gainers)} gainers.")
                return gainers
            else:
                msg = response.get('message') if isinstance(response, dict) else 'Invalid response'
                print(f"⚠️ Gainers API Notice: {msg}")
        except Exception as e:
            print(f"⚠️ Error fetching top gainers: {e}")
        
        print("⚠️ Falling back to default watchlist.")
        return DEFAULT_WATCHLIST

    def fetch_historical_candles(self, exchange, symbol_token, interval, days_back):
        """Fetch historical candle data with backoff retry handling for rate limits."""
        to_date = datetime.datetime.now()
        from_date = to_date - datetime.timedelta(days=days_back)
        
        params = {
            "exchange": exchange,
            "symboltoken": symbol_token,
            "interval": interval,
            "fromdate": from_date.strftime("%Y-%m-%d 09:15"),
            "todate": to_date.strftime("%Y-%m-%d %H:%M")
        }
        
        for attempt in range(3):
            time.sleep(2.5)  # Enforce 2.5s delay to keep < 1 req / 2 sec
            try:
                response = self.smart_api.getCandleData(params)
                
                if response and isinstance(response, dict) and response.get('status') and response.get('data'):
                    df = pd.DataFrame(response['data'], columns=['datetime', 'open', 'high', 'low', 'close', 'volume'])
                    df['datetime'] = pd.to_datetime(df['datetime'])
                    df[['open', 'high', 'low', 'close', 'volume']] = df[['open', 'high', 'low', 'close', 'volume']].astype(float)
                    return df
                else:
                    err_msg = str(response)
                    if 'exceeding access rate' in err_msg or 'Access denied' in err_msg or 'AB1021' in err_msg:
                        print(f"⏳ Server rate block active for token {symbol_token}. Cooling down 15s (Attempt {attempt+1}/3)...")
                        time.sleep(15)
                    else:
                        break
            except Exception as e:
                err_str = str(e)
                if 'exceeding access rate' in err_str or 'Access denied' in err_str:
                    print(f"⏳ Server rate block active. Cooling down 15s (Attempt {attempt+1}/3)...")
                    time.sleep(15)
                else:
                    print(f"⚠️ Candle Data Error for token {symbol_token}: {e}")
                    break

        return pd.DataFrame()

    def get_ltp(self, exchange, symbol, token):
        """Fetch real-time Last Traded Price."""
        try:
            time.sleep(0.5)
            data = self.smart_api.ltpData(exchange, symbol, token)
            if data and isinstance(data, dict) and data.get('status'):
                return float(data['data']['ltp'])
        except Exception as e:
            print(f"⚠️ Error fetching LTP for {symbol}: {e}")
        return None

def send_telegram_alert(message: str):
    """Send structured Markdown formatted alert to Telegram channel."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }
    try:
        res = requests.post(url, json=payload, timeout=10)
        if res.status_code != 200:
            print(f"❌ Telegram API Error: {res.text}")
    except Exception as e:
        print(f"❌ Failed to send Telegram message: {e}")

# ==========================================
# 3. TECHNICAL INDICATORS
# ==========================================
def calculate_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """Calculates SuperTrend, Standard Pivot Points, and OBV with Moving Averages."""
    if df.empty or len(df) < 15:
        return df

    # 1. SuperTrend (Period: 10, Multiplier: 3)
    st = ta.supertrend(df['high'], df['low'], df['close'], length=10, multiplier=3)
    df = pd.concat([df, st], axis=1)
    
    st_col = [c for c in df.columns if c.startswith('SUPERT_')][0]
    st_dir_col = [c for c in df.columns if c.startswith('SUPERTd_')][0]
    df.rename(columns={st_col: 'supertrend', st_dir_col: 'st_direction'}, inplace=True)

    # 2. Pivot Points (Standard Pivots)
    prev_high = df['high'].shift(1)
    prev_low = df['low'].shift(1)
    prev_close = df['close'].shift(1)
    
    df['PP'] = (prev_high + prev_low + prev_close) / 3
    df['R1'] = (2 * df['PP']) - prev_low
    df['S1'] = (2 * df['PP']) - prev_high
    df['R2'] = df['PP'] + (prev_high - prev_low)
    df['S2'] = df['PP'] - (prev_high - prev_low)

    # 3. Volume & On-Balance Volume (OBV)
    df['OBV'] = ta.obv(df['close'], df['volume'])
    df['OBV_SMA'] = df['OBV'].rolling(window=10).mean()
    df['vol_sma'] = df['volume'].rolling(window=20).mean()

    return df

# ==========================================
# 4. STRATEGY SCANNER LOGIC
# ==========================================
def run_intraday_scan(broker: AngelConnectHandler):
    """Dynamically fetches Top Gainers and evaluates Intraday SuperTrend/Pivot/OBV setups."""
    print(f"\n🔍 Running Intraday Scan... [{datetime.datetime.now().strftime('%H:%M:%S')}]")
    
    # Dynamically fetch top gainers list
    watchlist = broker.fetch_top_gainers(top_n=10)
    
    for item in watchlist:
        df = broker.fetch_historical_candles(item['exch_seg'], item['token'], "FIVE_MINUTE", days_back=5)
        if df.empty:
            continue
            
        df = calculate_indicators(df)
        curr = df.iloc[-1]
        prev = df.iloc[-2]
        
        ltp = broker.get_ltp(item['exch_seg'], item['symbol'], item['token']) or curr['close']
        p_change = item.get('pChange', 0.0)

        # Filters
        is_volume_spike = curr['volume'] > (prev['vol_sma'] * 1.5)
        is_obv_bullish = curr['OBV'] > curr['OBV_SMA']
        
        # Signals
        st_cross_up = (prev['close'] <= prev['supertrend']) and (curr['close'] > curr['supertrend'])
        pivot_cross_up = (prev['close'] <= prev['PP']) and (curr['close'] > curr['PP'])
        st_cross_down = (prev['close'] >= prev['supertrend']) and (curr['close'] < curr['supertrend'])

        if (st_cross_up or pivot_cross_up) and is_obv_bullish and is_volume_spike:
            msg = (
                f"🚀 *INTRADAY TOP GAINER BUY SIGNAL*\n\n"
                f"• *Stock:* `{item['symbol']}`\n"
                f"• *Day Change:* `{p_change:+.2f}%`\n"
                f"• *Timeframe:* `5-Min`\n"
                f"• *LTP:* ₹{ltp:,.2f} | *Volume:* {int(curr['volume']):,}\n"
                f"----------------------------------------\n"
                f"• *SuperTrend Support:* ₹{curr['supertrend']:.2f}\n"
                f"• *Pivot Levels:* PP: ₹{curr['PP']:.2f} | R1: ₹{curr['R1']:.2f}\n"
                f"• *OBV Trend:* 🟢 Bullish (Volume Spike Detected)\n"
            )
            send_telegram_alert(msg)

        elif st_cross_down:
            msg = (
                f"🔻 *INTRADAY EXIT / SELL SIGNAL*\n\n"
                f"• *Stock:* `{item['symbol']}`\n"
                f"• *Timeframe:* `5-Min`\n"
                f"• *LTP:* ₹{ltp:,.2f} | *Volume:* {int(curr['volume']):,}\n"
                f"----------------------------------------\n"
                f"• *SuperTrend Level:* ₹{curr['supertrend']:.2f} (Bearish Breakdown)\n"
                f"• *Pivot Levels:* PP: ₹{curr['PP']:.2f} | S1: ₹{curr['S1']:.2f}\n"
                f"• *OBV Trend:* 🔴 Bearish\n"
            )
            send_telegram_alert(msg)

def run_swing_scan(broker: AngelConnectHandler):
    """Daily Scan for 20-Day High Breakout on Top Gainers / Watchlist."""
    print(f"\n🔍 Running Daily Swing Scan... [{datetime.datetime.now().strftime('%Y-%m-%d')}]")
    
    watchlist = broker.fetch_top_gainers(top_n=15)
    
    for item in watchlist:
        df = broker.fetch_historical_candles(item['exch_seg'], item['token'], "ONE_DAY", days_back=60)
        if df.empty or len(df) < 25:
            continue
            
        df = calculate_indicators(df)
        df['20_day_high'] = df['high'].shift(1).rolling(window=20).max()
        
        curr = df.iloc[-1]
        prev = df.iloc[-2]
        
        is_20d_breakout = curr['close'] > prev['20_day_high']
        is_st_bullish = curr['st_direction'] > 0
        is_obv_rising = curr['OBV'] > prev['OBV'] and curr['OBV'] > curr['OBV_SMA']
        
        if is_20d_breakout and is_st_bullish and is_obv_rising:
            msg = (
                f"📈 *SWING BREAKOUT BUY SIGNAL*\n\n"
                f"• *Stock:* `{item['symbol']}`\n"
                f"• *Timeframe:* `Daily`\n"
                f"• *LTP:* ₹{curr['close']:,.2f} | *Volume:* {int(curr['volume']):,}\n"
                f"----------------------------------------\n"
                f"• *Breakout:* Cleared 20-Day High (₹{prev['20_day_high']:.2f})\n"
                f"• *SuperTrend Support:* ₹{curr['supertrend']:.2f}\n"
                f"• *Pivot Levels:* PP: ₹{curr['PP']:.2f} | R1: ₹{curr['R1']:.2f}\n"
                f"• *OBV Trend:* 🟢 Steadily Rising\n"
            )
            send_telegram_alert(msg)

# ==========================================
# 5. SCHEDULER & MAIN LOOP
# ==========================================
def main():
    broker = AngelConnectHandler(ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET)
    print("🤖 Stock Screener Bot Active with Dynamic Top-Gainers Fetching...")

    while True:
        now = datetime.datetime.now()
        market_start = now.replace(hour=9, minute=15, second=0, microsecond=0)
        market_end = now.replace(hour=15, minute=30, second=0, microsecond=0)
        
        # Run during market hours (Mon–Fri)
        if now.weekday() < 5 and market_start <= now <= market_end:
            try:
                run_intraday_scan(broker)
            except Exception as e:
                print(f"⚠️ Error in intraday loop: {e}")
                time.sleep(5)
                broker.connect()  # Re-authenticate on token failure
            
            # Repeat scan every 5 minutes
            time.sleep(300)
        else:
            # Post-market swing scan run once at 16:00 IST
            if now.weekday() < 5 and now.hour == 16 and now.minute < 5:
                try:
                    run_swing_scan(broker)
                except Exception as e:
                    print(f"⚠️ Error in swing loop: {e}")
            
            print("⏳ Outside trading hours. Sleeping for 15 minutes...")
            time.sleep(900)

if __name__ == "__main__":
    main()