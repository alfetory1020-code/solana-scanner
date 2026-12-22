import sys
from pathlib import Path

# ضمان عمل الاستيراد سواء شُغّل الملف من الجذر أو من داخل مجلد v5
BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import DB_PATH, TF_TREND
from data.spot_data import get_closed_klines, get_top_usdt_pairs
from database.storage import Storage
from indicators.basic import ema
from notifications.telegram import format_signal_message, send_telegram_message
from strategies.spot_engine import evaluate_spot_opportunity


def is_btc_bullish() -> bool:
    """يتحقق من اتجاه BTC على 4h كفلتر عام للسوق."""
    candles = get_closed_klines("BTCUSDT", interval=TF_TREND, limit=120)
    if len(candles) < 60:
        return True
    closes = [c["close"] for c in candles]
    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    return closes[-1] >= ema50[-1] and ema20[-1] >= ema50[-1] * 0.99


def run_scanner(top_n: int = 30, max_alerts: int = 5) -> None:
    storage = Storage(DB_PATH)
    btc_bullish = is_btc_bullish()
    symbols = get_top_usdt_pairs(limit=top_n)

    sent_count = 0
    saved_count = 0

    for symbol in symbols:
        if symbol == "BTCUSDT":
            continue

        signal = evaluate_spot_opportunity(symbol, btc_bullish=btc_bullish)
        if not signal:
            continue

        signal_id = storage.save_signal(
            symbol=signal["symbol"],
            market_type=signal["market_type"],
            direction=signal["direction"],
            timeframe=signal["timeframe"],
            candle_close_time=signal["candle_close_time"],
            score=signal["score"],
            entry_price=signal["entry_price"],
            stop_loss=signal["stop_loss"],
            tp1=signal["tp1"],
            tp2=signal["tp2"],
            rr_tp1=signal["rr_tp1"],
            reasons=signal["reasons"],
            status=signal["status"],
        )

        if signal_id is None:
            continue

        saved_count += 1
        if sent_count < max_alerts and storage.mark_alert_sent(signal_id, signal["status"]):
            msg = format_signal_message(signal)
            if send_telegram_message(msg):
                sent_count += 1

    print(f"BTC bullish: {btc_bullish} | Saved signals: {saved_count} | Alerts sent: {sent_count}")


if __name__ == "__main__":
    run_scanner()
os.getenv("TEST_TELEGRAM") == "1"
