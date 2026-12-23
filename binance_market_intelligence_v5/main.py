import os
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import DB_PATH, TF_TREND
from data.spot_data import get_closed_klines, get_top_usdt_pairs
from database.storage import Storage
from indicators.basic import ema
from notifications.telegram import format_signal_message, send_telegram_message
from strategies.spot_engine import evaluate_spot_opportunity
from strategies.futures_engine import evaluate_futures_opportunity


def is_btc_bullish() -> bool:
    """فلتر عام للسوق أعلى BTC يتحقق من الاتجاه."""
    candles = get_closed_klines("BTCUSDT", interval=TF_TREND, limit=120)
    if len(candles) < 60:
        return True
    closes = [float(c["close"]) for c in candles]
    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    return closes[-1] >= ema50[-1] and ema20[-1] >= ema50[-1] * 0.99


def _normalize_status(raw_status: object) -> str:
    value = str(raw_status or "open").strip().lower()
    if value in {"open", "active", "new"}:
        return "open"
    if value == "watch":
        return "watching"
    return value


def _send_startup_alert(btc_bullish: bool, pairs_count: int) -> None:
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    text = (
        "🟢 <b>Binance Market Intelligence v5</b> — تم بدء التشغيل\n"
        f"• الوقت: <code>{now_utc}</code>\n"
        f"• اتجاه BTC: <code>{'BULLISH' if btc_bullish else 'BEARISH/NEUTRAL'}</code>\n"
        f"• عدد الأزواج المفحوصة: <code>{pairs_count}</code>"
    )
    ok = send_telegram_message(text)
    print(f"Startup alert sent: {ok}")


def run_scanner(top_n: int = 30, max_alerts: int = 5) -> None:
    storage = Storage(DB_PATH)
    btc_bullish = is_btc_bullish()
    symbols = get_top_usdt_pairs(limit=top_n)

    send_startup = os.environ.get("SEND_STARTUP_ALERT", "1").strip() == "1"
    if send_startup:
        _send_startup_alert(btc_bullish, len(symbols))

    sent_count = 0
    saved_count = 0
    duplicate_count = 0
    mark_skip_count = 0
    send_fail_count = 0
    spot_hits = 0
    fut_hits = 0

    for symbol in symbols:
        if symbol == "BTCUSDT":
            continue

        spot_signal = evaluate_spot_opportunity(symbol, btc_bullish=btc_bullish)
        futures_signal = evaluate_futures_opportunity(symbol, timeframe="1h")
        if spot_signal:
            spot_hits += 1
        if futures_signal:
            fut_hits += 1

        signals = [s for s in (spot_signal, futures_signal) if s]
        if not signals:
            continue

        for sig in signals:
            status = _normalize_status(sig.get("status"))
            signal_id = storage.save_signal(
                symbol=sig["symbol"],
                market_type=sig["market_type"],
                direction=sig["direction"],
                timeframe=sig["timeframe"],
                candle_close_time=sig["candle_close_time"],
                score=sig["score"],
                entry_price=sig["entry_price"],
                stop_loss=sig["stop_loss"],
                tp1=sig["tp1"],
                tp2=sig["tp2"],
                rr_tp1=sig["rr_tp1"],
                reasons=sig["reasons"],
                status=status,
            )

            if signal_id is None:
                duplicate_count += 1
                continue

            saved_count += 1
            if sent_count >= max_alerts:
                continue

            if not storage.mark_alert_sent(signal_id, status):
                mark_skip_count += 1
                continue

            sig_with_status = dict(sig)
            sig_with_status["status"] = status
            msg = format_signal_message(sig_with_status)
            if send_telegram_message(msg):
                sent_count += 1
            else:
                send_fail_count += 1

    summary = (
        f"BTC bullish: {btc_bullish} | Pairs: {len(symbols)} | "
        f"Spot hits: {spot_hits} | Futures hits: {fut_hits} | "
        f"Saved signals: {saved_count} | Duplicates skipped: {duplicate_count} | "
        f"Mark skipped: {mark_skip_count} | Send failed: {send_fail_count} | "
        f"Alerts sent: {sent_count}"
    )
    print(summary)

    if os.environ.get("SEND_RUN_SUMMARY", "0").strip() == "1":
        send_telegram_message(f"📊 <b>v5 Summary</b>\n<code>{summary}</code>")


if __name__ == "__main__":
    run_scanner()
