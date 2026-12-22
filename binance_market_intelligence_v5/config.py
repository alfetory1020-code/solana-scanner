from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "database" / "v5_state.db"

TF_TREND = "4h"
TF_ENTRY = "1h"
TF_TIMING = "15m"

NEAR_SUPPORT_PCT = 0.025
MIN_RR_TP1 = 1.5
MIN_SIGNAL_SCORE = 70
SIGNAL_EXPIRY_HOURS = 24

SPOT_WEIGHTS = {
    "ema_trend": 20,
    "macd_momentum": 15,
    "rsi": 10,
    "adx": 10,
    "volume": 15,
    "vwap": 10,
    "support_resistance": 10,
    "btc_filter": 10,
}

FUTURES_WEIGHTS = {
    "ema_trend": 15,
    "macd_momentum": 10,
    "rsi": 10,
    "adx": 10,
    "volume_taker": 15,
    "vwap": 10,
    "open_interest": 10,
    "funding_rate": 10,
    "btc_filter": 10,
}

assert sum(SPOT_WEIGHTS.values()) == 100
assert sum(FUTURES_WEIGHTS.values()) == 100

ALLOWED_STATUSES = (
    "WATCHING",
    "CONFIRMED",
    "ACTIVE",
    "TP1_HIT",
    "TP2_HIT",
    "STOP_HIT",
    "INVALIDATED",
    "EXPIRED",
)
