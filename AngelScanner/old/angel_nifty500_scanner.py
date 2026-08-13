# ============================================================
# ANGEL ONE NIFTY 500 SWING TRADING SCANNER
# ============================================================
#
# Features:
# - Angel One SmartAPI authentication
# - Nifty 500 token mapping
# - Daily OHLCV historical data
# - EMA 20
# - SMA 50
# - RSI 14
# - Volume SMA 20
# - ATR 14
# - Swing setup detection
# - ATR-based Stop Loss
# - 1:2 Risk/Reward Target
# - Top 10 ranking
# - Telegram notification
# - Conservative API rate limiting
# - AB1021 retry/backoff
# - Detailed logging
# - Monday-Friday 3:15 PM scheduler
#
# ============================================================


import io
import time
import random
import logging
import requests
import pyotp
import schedule
import pandas as pd

from datetime import datetime, timedelta
from tabulate import tabulate
from SmartApi import SmartConnect


# ============================================================
# 1. CREDENTIALS
# ============================================================
#
# IMPORTANT:
# Enter your NEWLY GENERATED credentials here.
# Do not use credentials that were exposed previously.
#
# ============================================================

ANGEL_API_KEY = "KWNPq73X"
ANGEL_CLIENT_CODE = "AACK465840"
ANGEL_PIN = "0369"
ANGEL_TOTP_SECRET = "PSS3PQN5TCVJ7R4ZJYH667QMLA"

TELEGRAM_BOT_TOKEN = "8613217569:AAE8ejBVSxjNipzz-B5q6nnVyID85NmDv8o"
TELEGRAM_CHAT_ID = "6690812292"


# ============================================================
# 2. SCANNER CONFIGURATION
# ============================================================

# ------------------------------------------------------------
# True  = scan immediately when program starts
# False = wait for scheduled 3:15 PM scan
# ------------------------------------------------------------

RUN_TEST_SCAN_ON_START = True


# Scheduled scan time
SCAN_TIME = "15:15"


# ------------------------------------------------------------
# API RATE LIMIT
# ------------------------------------------------------------
#
# We intentionally use 1 request/sec instead of trying to
# operate near Angel One's maximum rate.
#
# 500 stocks ≈ 8-10 minutes depending on retries/network.
#
# ------------------------------------------------------------

REQUEST_INTERVAL = 1.0


# Maximum retries for temporary API failures
MAX_RETRIES = 4


# Historical data lookback
LOOKBACK_DAYS = 90


# Number of stocks to send to Telegram
TOP_N = 10


# Minimum historical candles required
MIN_CANDLES = 55


# ============================================================
# 3. STRATEGY PARAMETERS
# ============================================================

# RSI
RSI_MIN = 52
RSI_MAX = 68


# Volume must be at least 1.3 times 20-day average
VOLUME_MULTIPLIER = 1.30


# Stop loss = Entry - 1.5 ATR
ATR_MULTIPLIER = 1.50


# Target = 2 x risk
REWARD_RISK_RATIO = 2.0


# ============================================================
# 4. URLS
# ============================================================

INSTRUMENT_URL = (
    "https://margincalculator.angelone.in/"
    "OpenAPI_File/files/OpenAPIScripMaster.json"
)


NIFTY500_URL = (
    "https://archives.nseindia.com/content/indices/"
    "ind_nifty500list.csv"
)


# ============================================================
# 5. HTTP HEADERS
# ============================================================

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 "
        "(KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/csv,*/*",
}


# ============================================================
# 6. LOGGING
# ============================================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    handlers=[
        logging.FileHandler(
            "angel_nifty500_scanner.log",
            encoding="utf-8"
        ),
        logging.StreamHandler()
    ]
)

logger = logging.getLogger(__name__)


# ============================================================
# 7. GLOBAL RATE LIMITER
# ============================================================

_last_api_request_time = 0.0


def respect_rate_limit():
    """
    Maintain a safe delay between Angel One API requests.
    """

    global _last_api_request_time

    current_time = time.monotonic()

    elapsed = (
        current_time -
        _last_api_request_time
    )

    if elapsed < REQUEST_INTERVAL:

        sleep_time = (
            REQUEST_INTERVAL -
            elapsed
        )

        time.sleep(sleep_time)

    # Small random delay to avoid perfectly fixed timing
    time.sleep(
        random.uniform(
            0.05,
            0.20
        )
    )

    _last_api_request_time = (
        time.monotonic()
    )


# ============================================================
# 8. VALIDATE CONFIGURATION
# ============================================================

def validate_configuration():

    required = {
        "ANGEL_API_KEY": ANGEL_API_KEY,
        "ANGEL_CLIENT_CODE": ANGEL_CLIENT_CODE,
        "ANGEL_PIN": ANGEL_PIN,
        "ANGEL_TOTP_SECRET": ANGEL_TOTP_SECRET,
        "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN,
        "TELEGRAM_CHAT_ID": TELEGRAM_CHAT_ID,
    }

    missing = [
        key
        for key, value in required.items()
        if not value
        or value.startswith("YOUR_")
    ]

    if missing:

        logger.error(
            "Missing credentials: %s",
            ", ".join(missing)
        )

        return False

    return True


# ============================================================
# 9. ANGEL ONE LOGIN
# ============================================================

def get_angel_session():

    try:

        logger.info(
            "Authenticating with Angel One..."
        )

        smart_api = SmartConnect(
            api_key=ANGEL_API_KEY
        )

        totp = pyotp.TOTP(
            ANGEL_TOTP_SECRET
        ).now()

        data = smart_api.generateSession(
            ANGEL_CLIENT_CODE,
            ANGEL_PIN,
            totp
        )

        if (
            data
            and data.get("status")
        ):

            logger.info(
                "Successfully authenticated "
                "with Angel One."
            )

            return smart_api

        logger.error(
            "Angel One login failed: %s",
            data.get("message")
            if data
            else "Unknown error"
        )

        return None

    except Exception as e:

        logger.exception(
            "Angel One authentication error: %s",
            e
        )

        return None


# ============================================================
# 10. DOWNLOAD ANGEL ONE INSTRUMENT MASTER
# ============================================================

def download_instrument_master():

    try:

        logger.info(
            "Downloading Angel One "
            "instrument master..."
        )

        response = requests.get(
            INSTRUMENT_URL,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        instruments = response.json()

        logger.info(
            "Instrument master downloaded: %d instruments",
            len(instruments)
        )

        return instruments

    except Exception as e:

        logger.error(
            "Instrument master download failed: %s",
            e
        )

        return []


# ============================================================
# 11. FETCH NIFTY 500 SYMBOLS
# ============================================================

def fetch_nifty500_symbols():

    try:

        logger.info(
            "Downloading Nifty 500 symbol list..."
        )

        response = requests.get(
            NIFTY500_URL,
            headers=HEADERS,
            timeout=30
        )

        response.raise_for_status()

        nifty500_df = pd.read_csv(
            io.StringIO(
                response.text
            )
        )

        if "Symbol" in nifty500_df.columns:

            symbols = (
                nifty500_df["Symbol"]
                .astype(str)
                .str.strip()
                .str.upper()
                .tolist()
            )

        else:

            symbols = (
                nifty500_df.iloc[:, 2]
                .astype(str)
                .str.strip()
                .str.upper()
                .tolist()
            )

        symbols = set(symbols)

        logger.info(
            "Nifty 500 symbols downloaded: %d",
            len(symbols)
        )

        return symbols

    except Exception as e:

        logger.error(
            "Nifty 500 download failed: %s",
            e
        )

        return set()


# ============================================================
# 12. MAP NIFTY 500 TO ANGEL TOKENS
# ============================================================

def fetch_nifty500_tokens():

    instruments = (
        download_instrument_master()
    )

    if not instruments:

        return {}


    symbols = (
        fetch_nifty500_symbols()
    )

    if not symbols:

        logger.error(
            "Could not obtain Nifty 500 symbols."
        )

        return {}


    token_map = {}


    for item in instruments:

        try:

            if item.get(
                "exch_seg"
            ) != "NSE":

                continue


            symbol = str(
                item.get(
                    "symbol",
                    ""
                )
            ).strip()


            if not symbol.endswith(
                "-EQ"
            ):

                continue


            raw_symbol = (
                symbol[:-3]
                .strip()
                .upper()
            )


            if raw_symbol not in symbols:

                continue


            token = str(
                item.get(
                    "token",
                    ""
                )
            ).strip()


            if not token:

                continue


            token_map[
                raw_symbol
            ] = {
                "token": token,
                "symbol": symbol
            }


        except Exception:

            continue


    logger.info(
        "Successfully mapped %d Nifty 500 stocks.",
        len(token_map)
    )


    return token_map


# ============================================================
# 13. HISTORICAL DATA WITH RETRY
# ============================================================

def get_candle_data_with_retry(
    smart_api,
    candle_params,
    symbol,
    max_retries=MAX_RETRIES
):

    for attempt in range(
        1,
        max_retries + 1
    ):

        try:

            # Safe rate limiting
            respect_rate_limit()


            response = (
                smart_api.getCandleData(
                    candle_params
                )
            )


            # ------------------------------------------------
            # SUCCESS
            # ------------------------------------------------

            if (
                response
                and response.get("status")
                and response.get("data")
            ):

                return response


            error_code = (
                response.get(
                    "errorcode"
                )
                if response
                else None
            )


            message = (
                response.get(
                    "message"
                )
                if response
                else ""
            )


            # ------------------------------------------------
            # AB1021 RATE LIMIT
            # ------------------------------------------------

            if error_code == "AB1021":

                backoff_times = [
                    5,
                    10,
                    20,
                    30
                ]

                wait_time = (
                    backoff_times[
                        min(
                            attempt - 1,
                            len(
                                backoff_times
                            ) - 1
                        )
                    ]
                )


                logger.warning(
                    "%s -> AB1021 Too Many Requests. "
                    "Attempt %d/%d. Waiting %d seconds.",
                    symbol,
                    attempt,
                    max_retries,
                    wait_time
                )


                time.sleep(
                    wait_time
                )

                continue


            # ------------------------------------------------
            # OTHER API ERROR
            # ------------------------------------------------

            logger.warning(
                "%s -> API error. "
                "Code=%s Message=%s",
                symbol,
                error_code,
                message
            )


            if attempt < max_retries:

                wait_time = (
                    2 ** attempt
                )

                time.sleep(
                    wait_time
                )

                continue


            return None


        except Exception as e:

            logger.warning(
                "%s -> API exception "
                "(attempt %d/%d): %s",
                symbol,
                attempt,
                max_retries,
                e
            )


            if attempt < max_retries:

                wait_time = (
                    2 ** attempt
                )

                time.sleep(
                    wait_time
                )

            else:

                logger.error(
                    "%s -> Max retries reached.",
                    symbol
                )

                return None


    return None


# ============================================================
# 14. CALCULATE TECHNICAL INDICATORS
# ============================================================

def calculate_technical_indicators(df):

    df = df.copy()


    # --------------------------------------------------------
    # Numeric conversion
    # --------------------------------------------------------

    numeric_columns = [
        "Open",
        "High",
        "Low",
        "Close",
        "Volume"
    ]


    for column in numeric_columns:

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )


    df = df.dropna(
        subset=numeric_columns
    ).reset_index(
        drop=True
    )


    # --------------------------------------------------------
    # EMA 20
    # --------------------------------------------------------

    df["EMA_20"] = (
        df["Close"]
        .ewm(
            span=20,
            adjust=False
        )
        .mean()
    )


    # --------------------------------------------------------
    # SMA 50
    # --------------------------------------------------------

    df["SMA_50"] = (
        df["Close"]
        .rolling(
            window=50,
            min_periods=50
        )
        .mean()
    )


    # --------------------------------------------------------
    # RSI 14
    # --------------------------------------------------------

    delta = (
        df["Close"].diff()
    )


    gain = (
        delta.clip(
            lower=0
        )
    )


    loss = (
        -delta.clip(
            upper=0
        )
    )


    avg_gain = (
        gain
        .rolling(
            window=14,
            min_periods=14
        )
        .mean()
    )


    avg_loss = (
        loss
        .rolling(
            window=14,
            min_periods=14
        )
        .mean()
    )


    rs = (
        avg_gain /
        avg_loss.replace(
            0,
            pd.NA
        )
    )


    df["RSI"] = (
        100 -
        (
            100 /
            (1 + rs)
        )
    )


    # --------------------------------------------------------
    # Volume SMA 20
    # --------------------------------------------------------

    df["Vol_SMA_20"] = (
        df["Volume"]
        .rolling(
            window=20,
            min_periods=20
        )
        .mean()
    )


    # --------------------------------------------------------
    # ATR 14
    # --------------------------------------------------------

    previous_close = (
        df["Close"].shift(1)
    )


    high_low = (
        df["High"] -
        df["Low"]
    )


    high_close = (
        df["High"] -
        previous_close
    ).abs()


    low_close = (
        df["Low"] -
        previous_close
    ).abs()


    true_range = pd.concat(
        [
            high_low,
            high_close,
            low_close
        ],
        axis=1
    ).max(
        axis=1
    )


    df["ATR"] = (
        true_range
        .rolling(
            window=14,
            min_periods=14
        )
        .mean()
    )


    return df


# ============================================================
# 15. ANALYZE ONE STOCK
# ============================================================

def analyze_stock(
    smart_api,
    symbol,
    info,
    from_date,
    to_date
):

    candle_params = {
        "exchange": "NSE",
        "symboltoken": info["token"],
        "interval": "ONE_DAY",
        "fromdate": from_date,
        "todate": to_date
    }


    response = (
        get_candle_data_with_retry(
            smart_api,
            candle_params,
            symbol
        )
    )


    if not response:

        return None


    try:

        raw_data = (
            response.get("data")
        )


        if not raw_data:

            return None


        df = pd.DataFrame(
            raw_data,
            columns=[
                "Timestamp",
                "Open",
                "High",
                "Low",
                "Close",
                "Volume"
            ]
        )


        if len(df) < MIN_CANDLES:

            logger.debug(
                "%s -> Only %d candles",
                symbol,
                len(df)
            )

            return None


        df = (
            calculate_technical_indicators(
                df
            )
        )


        if len(df) < MIN_CANDLES:

            return None


        latest = df.iloc[-1]


        # ----------------------------------------------------
        # Values
        # ----------------------------------------------------

        close = float(
            latest["Close"]
        )

        ema20 = float(
            latest["EMA_20"]
        )

        sma50 = float(
            latest["SMA_50"]
        )

        rsi = float(
            latest["RSI"]
        )

        volume = float(
            latest["Volume"]
        )

        volume_average = float(
            latest["Vol_SMA_20"]
        )

        atr = float(
            latest["ATR"]
        )


        # ----------------------------------------------------
        # Validate
        # ----------------------------------------------------

        values = [
            close,
            ema20,
            sma50,
            rsi,
            volume,
            volume_average,
            atr
        ]


        if any(
            pd.isna(value)
            for value in values
        ):

            return None


        if volume_average <= 0:

            return None


        if atr <= 0:

            return None


        # ----------------------------------------------------
        # Volume ratio
        # ----------------------------------------------------

        volume_ratio = (
            volume /
            volume_average
        )


        # ----------------------------------------------------
        # Strategy conditions
        # ----------------------------------------------------

        bullish_trend = (
            close >
            ema20 >
            sma50
        )


        bullish_rsi = (
            RSI_MIN <=
            rsi <=
            RSI_MAX
        )


        bullish_volume = (
            volume_ratio >=
            VOLUME_MULTIPLIER
        )


        if not (
            bullish_trend
            and bullish_rsi
            and bullish_volume
        ):

            return None


        # ----------------------------------------------------
        # ATR Stop Loss
        # ----------------------------------------------------

        stop_loss = (
            close -
            (
                ATR_MULTIPLIER *
                atr
            )
        )


        risk = (
            close -
            stop_loss
        )


        if risk <= 0:

            return None


        # ----------------------------------------------------
        # Target
        # ----------------------------------------------------

        target = (
            close +
            (
                REWARD_RISK_RATIO *
                risk
            )
        )


        # ----------------------------------------------------
        # Score
        # ----------------------------------------------------

        score = (
            rsi +
            (
                volume_ratio *
                10
            )
        )


        return {
            "symbol": symbol,
            "close": round(
                close,
                2
            ),
            "ema20": round(
                ema20,
                2
            ),
            "sma50": round(
                sma50,
                2
            ),
            "rsi": round(
                rsi,
                1
            ),
            "volume_ratio": round(
                volume_ratio,
                2
            ),
            "atr": round(
                atr,
                2
            ),
            "stop_loss": round(
                stop_loss,
                2
            ),
            "target": round(
                target,
                2
            ),
            "risk": round(
                risk,
                2
            ),
            "score": round(
                score,
                2
            )
        }


    except Exception as e:

        logger.warning(
            "%s -> Analysis error: %s",
            symbol,
            e
        )

        return None


# ============================================================
# 16. SEND TELEGRAM MESSAGE
# ============================================================

def send_telegram_message(message):

    url = (
        "https://api.telegram.org/bot"
        f"{TELEGRAM_BOT_TOKEN}"
        "/sendMessage"
    )


    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "Markdown"
    }


    try:

        response = requests.post(
            url,
            json=payload,
            timeout=20
        )


        if response.status_code == 200:

            logger.info(
                "Telegram message sent successfully."
            )

            return True


        logger.error(
            "Telegram error: HTTP %s - %s",
            response.status_code,
            response.text
        )


        return False


    except Exception as e:

        logger.error(
            "Telegram request failed: %s",
            e
        )

        return False


# ============================================================
# 17. TELEGRAM REPORT
# ============================================================

def send_telegram_report(
    candidates,
    scanned_count,
    failed_count
):

    today = datetime.now().strftime(
        "%d-%b-%Y"
    )


    current_time = datetime.now().strftime(
        "%H:%M:%S"
    )


    # --------------------------------------------------------
    # No setups
    # --------------------------------------------------------

    if not candidates:

        message = (
            f"⚠️ *NIFTY 500 SWING SCAN*\n\n"
            f"*Date:* {today}\n"
            f"*Time:* {current_time}\n\n"
            f"No setups matched today.\n\n"
            f"*Scanned:* {scanned_count}\n"
            f"*Skipped/Failed:* {failed_count}\n\n"
            f"*Strategy:*\n"
            f"• Price > EMA20 > SMA50\n"
            f"• RSI {RSI_MIN}-{RSI_MAX}\n"
            f"• Volume ≥ {VOLUME_MULTIPLIER}x average\n"
        )


        send_telegram_message(
            message
        )

        return


    # --------------------------------------------------------
    # Build table
    # --------------------------------------------------------

    table_data = []


    for index, candidate in enumerate(
        candidates,
        start=1
    ):

        table_data.append(
            [
                index,
                candidate["symbol"],
                f"₹{candidate['close']:.2f}",
                f"{candidate['rsi']:.1f}",
                f"{candidate['volume_ratio']:.2f}x",
                f"₹{candidate['stop_loss']:.2f}",
                f"₹{candidate['target']:.2f}"
            ]
        )


    headers = [
        "#",
        "Stock",
        "Price",
        "RSI",
        "Vol",
        "SL",
        "Target"
    ]


    table = tabulate(
        table_data,
        headers=headers,
        tablefmt="simple"
    )


    # --------------------------------------------------------
    # Message
    # --------------------------------------------------------

    message = (
        f"🚀 *TOP {len(candidates)} SWING PICKS*\n\n"
        f"*Date:* {today}\n"
        f"*Scan:* {current_time}\n"
        f"*Universe:* Nifty 500\n\n"
        f"```text\n"
        f"{table}\n"
        f"```\n\n"
        f"*Strategy*\n"
        f"• Price > EMA20 > SMA50\n"
        f"• RSI {RSI_MIN}-{RSI_MAX}\n"
        f"• Volume ≥ {VOLUME_MULTIPLIER}x average\n"
        f"• SL = {ATR_MULTIPLIER} × ATR\n"
        f"• Target = 1:{REWARD_RISK_RATIO:.0f} R:R\n\n"
        f"*Scanned:* {scanned_count}\n"
        f"*Skipped/Failed:* {failed_count}\n\n"
        f"⚠️ *Risk Rule:* "
        f"Verify the setup before entering. "
        f"Always place SL with your broker."
    )


    send_telegram_message(
        message
    )


# ============================================================
# 18. MAIN SCANNER
# ============================================================

def scan_top_500():

    start_time = time.time()


    logger.info("")
    logger.info(
        "=" * 70
    )

    logger.info(
        "STARTING NIFTY 500 SWING SCAN"
    )

    logger.info(
        "Time: %s",
        datetime.now().strftime(
            "%d-%b-%Y %H:%M:%S"
        )
    )

    logger.info(
        "=" * 70
    )


    # --------------------------------------------------------
    # Login
    # --------------------------------------------------------

    smart_api = (
        get_angel_session()
    )


    if not smart_api:

        logger.error(
            "Authentication failed. "
            "Scan aborted."
        )

        return


    # --------------------------------------------------------
    # Nifty 500 tokens
    # --------------------------------------------------------

    tokens_dict = (
        fetch_nifty500_tokens()
    )


    if not tokens_dict:

        logger.error(
            "No Nifty 500 tokens found."
        )

        return


    # --------------------------------------------------------
    # Date range
    # --------------------------------------------------------

    from_date = (
        datetime.now() -
        timedelta(
            days=LOOKBACK_DAYS
        )
    ).strftime(
        "%Y-%m-%d 09:15"
    )


    to_date = (
        datetime.now()
    ).strftime(
        "%Y-%m-%d 15:30"
    )


    logger.info(
        "Historical period: %s -> %s",
        from_date,
        to_date
    )


    logger.info(
        "Stocks to scan: %d",
        len(tokens_dict)
    )


    logger.info(
        "API interval: %.2f seconds",
        REQUEST_INTERVAL
    )


    candidates = []


    scanned_count = 0
    failed_count = 0


    total_stocks = len(
        tokens_dict
    )


    # --------------------------------------------------------
    # Scan
    # --------------------------------------------------------

    for count, (
        symbol,
        info
    ) in enumerate(
        tokens_dict.items(),
        start=1
    ):

        logger.info(
            "[%d/%d] Scanning %s...",
            count,
            total_stocks,
            symbol
        )


        try:

            result = analyze_stock(
                smart_api,
                symbol,
                info,
                from_date,
                to_date
            )


            if result:

                candidates.append(
                    result
                )


                logger.info(
                    ">>> MATCH: %s | "
                    "Price %.2f | "
                    "RSI %.1f | "
                    "Volume %.2fx | "
                    "SL %.2f | "
                    "Target %.2f",
                    symbol,
                    result["close"],
                    result["rsi"],
                    result["volume_ratio"],
                    result["stop_loss"],
                    result["target"]
                )


            else:

                failed_count += 1


            scanned_count += 1


        except KeyboardInterrupt:

            logger.warning(
                "Scanner interrupted by user."
            )

            break


        except Exception as e:

            failed_count += 1

            logger.error(
                "%s -> Unexpected error: %s",
                symbol,
                e
            )


    # --------------------------------------------------------
    # Rank
    # --------------------------------------------------------

    candidates = sorted(
        candidates,
        key=lambda x: x["score"],
        reverse=True
    )


    candidates = candidates[
        :TOP_N
    ]


    # --------------------------------------------------------
    # Final console output
    # --------------------------------------------------------

    logger.info("")
    logger.info(
        "=" * 70
    )

    logger.info(
        "SCAN COMPLETE"
    )

    logger.info(
        "Stocks scanned: %d",
        scanned_count
    )

    logger.info(
        "Skipped/Failed: %d",
        failed_count
    )

    logger.info(
        "Qualified setups: %d",
        len(candidates)
    )


    if candidates:

        logger.info(
            ""
        )

        for index, candidate in enumerate(
            candidates,
            start=1
        ):

            logger.info(
                "%d. %s | "
                "Price %.2f | "
                "RSI %.1f | "
                "Vol %.2fx | "
                "SL %.2f | "
                "Target %.2f",
                index,
                candidate["symbol"],
                candidate["close"],
                candidate["rsi"],
                candidate["volume_ratio"],
                candidate["stop_loss"],
                candidate["target"]
            )


    # --------------------------------------------------------
    # Telegram
    # --------------------------------------------------------

    send_telegram_report(
        candidates,
        scanned_count,
        failed_count
    )


    elapsed = (
        time.time() -
        start_time
    )


    logger.info(
        "Total scan time: %.2f minutes",
        elapsed / 60
    )


    logger.info(
        "=" * 70
    )


# ============================================================
# 19. SCHEDULER
# ============================================================

def setup_scheduler():

    schedule.clear()


    schedule.every().monday.at(
        SCAN_TIME
    ).do(
        scan_top_500
    )


    schedule.every().tuesday.at(
        SCAN_TIME
    ).do(
        scan_top_500
    )


    schedule.every().wednesday.at(
        SCAN_TIME
    ).do(
        scan_top_500
    )


    schedule.every().thursday.at(
        SCAN_TIME
    ).do(
        scan_top_500
    )


    schedule.every().friday.at(
        SCAN_TIME
    ).do(
        scan_top_500
    )


# ============================================================
# 20. PROGRAM START
# ============================================================

if __name__ == "__main__":

    logger.info(
        "Nifty 500 Angel One Swing Scanner starting..."
    )


    # --------------------------------------------------------
    # Validate credentials
    # --------------------------------------------------------

    if not validate_configuration():

        logger.error(
            "Configuration invalid. "
            "Program stopped."
        )

        raise SystemExit(1)


    # --------------------------------------------------------
    # Immediate test scan
    # --------------------------------------------------------

    if RUN_TEST_SCAN_ON_START:

        logger.info(
            "Immediate test scan enabled."
        )

        scan_top_500()


    # --------------------------------------------------------
    # Setup scheduler
    # --------------------------------------------------------

    setup_scheduler()


    logger.info(
        "Scheduler initiated."
    )


    logger.info(
        "Scheduled scan time: %s IST",
        SCAN_TIME
    )


    logger.info(
        "Waiting for next scheduled scan..."
    )


    # --------------------------------------------------------
    # Keep program running
    # --------------------------------------------------------

    try:

        while True:

            schedule.run_pending()

            time.sleep(10)


    except KeyboardInterrupt:

        logger.info(
            "Scanner stopped by user."
        )


    except Exception as e:

        logger.exception(
            "Fatal scheduler error: %s",
            e
        )