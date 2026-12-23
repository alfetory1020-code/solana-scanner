import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import DB_PATH, TF_TREND
from data.spot_data import get_closed_klines, get_top_usdt_pairs
from database.storage import Storage
from indicators.basic import ema
from lifecycle import LifecycleEngine
from notifications.telegram import send_telegram_message
from strategies.futures_engine import evaluate_futures_opportunity
from strategies.spot_engine import evaluate_spot_opportunity

STABLE_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "XUSD", "EUR", "GBP", "AEUR", "EURI"}


def _is_stable_symbol(symbol: str) -> bool:
    base = symbol.upper().replace("USDT", "").replace("BUSD", "")
    return base in STABLE_BASES


def _calc_distances(sig: dict[str, Any]) -> dict[str, Optional[float]]:
    entry = sig.get("entry_price")
    if entry is None:
        return {}
    entry_f = float(entry)
    if entry_f <= 0:
        return {}
    out: dict[str, Optional[float]] = {}
    for src_key, dst_key in [("stop_loss", "sl_pct"), ("tp1", "tp1_pct"), ("tp2", "tp2_pct")]:
        val = sig.get(src_key)
        out[dst_key] = ((float(val) - entry_f) / entry_f) * 100.0 if val is not None else None
    return out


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
    value = str(raw_status or "WATCHING").strip().upper()
    if value in {"OPEN", "ACTIVE", "NEW", "CONFIRMED"}:
        return "CONFIRMED"
    if value in {"WATCH", "WATCHING"}:
        return "WATCHING"
    return value


def _build_trade_uid(sig: dict[str, Any]) -> str:
    if sig.get("trade_uid"):
        return str(sig["trade_uid"])
    market_type = str(sig.get("market_type", "SPOT")).upper()
    symbol = str(sig["symbol"]).upper()
    timeframe = str(sig.get("timeframe", "1h"))
    close_time = int(sig.get("candle_close_time", 0))
    return f"{market_type}:{symbol}:{timeframe}:{close_time}"


def _build_lifecycle_payload(sig: dict[str, Any], btc_bullish: bool) -> dict[str, Any]:
    market_type = str(sig.get("market_type", "SPOT")).upper()
    timeframe = str(sig.get("timeframe", "1h"))
    close_time = int(sig.get("candle_close_time", int(time.time())))
    expires_hours = 24 if market_type == "FUTURES" else 48
    reasons = sig.get("reasons")
    reason_text = (
        " | ".join(str(r) for r in reasons)
        if isinstance(reasons, (list, tuple)) and reasons
        else str(sig.get("reason") or "غير متاح")
    )

    return {
        "trade_uid": _build_trade_uid(sig),
        "symbol": str(sig["symbol"]).upper(),
        "market_type": market_type,
        "direction": str(sig["direction"]).upper(),
        "timeframe": timeframe,
        "status": _normalize_status(sig.get("status")),
        "score": int(sig.get("score", 0)),
        "entry_price": float(sig["entry_price"]),
        "stop_loss": float(sig["stop_loss"]),
        "tp1": float(sig["tp1"]),
        "tp2": float(sig["tp2"]),
        "rr_tp1": sig.get("rr_tp1"),
        "leverage": float(sig.get("leverage", 5.0 if market_type == "FUTURES" else 1.0)),
        "fee_rate": float(sig.get("fee_rate", 0.0005)),
        "funding_acc": float(sig.get("funding_acc", 0.0)),
        "candle_close_time": close_time,
        "expires_at": close_time + expires_hours * 3600,
        "btc_state": "BULLISH" if btc_bullish else "BEARISH/NEUTRAL",
        "indicators": sig.get("indicators") or {},
        "futures_data": sig.get("futures_data") or {},
        "distances": sig.get("distances") or _calc_distances(sig),
        "reason": reason_text,
        "score_breakdown": sig.get("score_breakdown") or reason_text,
        "meta": {"reasons": reasons or []},
    }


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


def _send_html_message(text: str) -> bool:
    return bool(send_telegram_message(text))


def run_scanner(top_n: int = 30, max_alerts: int = 5) -> None:
    storage = Storage(DB_PATH)
    engine = LifecycleEngine(storage=storage, send_message=_send_html_message)

    btc_bullish = is_btc_bullish()
    symbols = get_top_usdt_pairs(limit=top_n)

    send_startup = os.environ.get("SEND_STARTUP_ALERT", "1").strip() == "1"
    if send_startup:
        _send_startup_alert(btc_bullish, len(symbols))

    registered_count = 0
    existing_count = 0
    spot_hits = 0
    fut_hits = 0
    now_ts = int(time.time())

    for symbol in symbols:
        if symbol == "BTCUSDT" or _is_stable_symbol(symbol):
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
            if registered_count >= max_alerts and _normalize_status(sig.get("status")) == "WATCHING":
                continue

            payload = _build_lifecycle_payload(sig, btc_bullish)
            prev_row = storage.conn.execute(
                "SELECT 1 FROM paper_trades WHERE trade_uid = ?",
                (payload["trade_uid"],),
            ).fetchone()
            engine.register_opportunity(payload)
            if prev_row:
                existing_count += 1
            else:
                registered_count += 1

    active_rows = storage.conn.execute(
        "SELECT * FROM paper_trades WHERE status IN ('WATCHING', 'ACTIVE', 'TP1_HIT')"
    ).fetchall()

    tracked_count = 0
    for row in active_rows:
        trade = dict(row)
        klines = get_closed_klines(trade["symbol"], interval=trade["timeframe"], limit=2)
        if not klines:
            continue
        last_candle = dict(klines[-1])
        last_candle["is_closed"] = True
        engine.process_closed_candle(
            trade,
            last_candle,
            now_ts=now_ts,
            funding_delta=0.0,
        )
        tracked_count += 1

    send_daily = os.environ.get("SEND_DAILY_REPORT", "0").strip() == "1"
    utc_now = datetime.now(timezone.utc)
    if send_daily or (utc_now.hour == 23 and utc_now.minute >= 45):
        engine.send_daily_report_if_due(utc_now.strftime("%Y-%m-%d"))

    summary = (
        f"BTC bullish: {btc_bullish} | Pairs: {len(symbols)} | "
        f"Spot hits: {spot_hits} | Futures hits: {fut_hits} | "
        f"New registered: {registered_count} | Existing skipped: {existing_count} | "
        f"Tracked trades: {tracked_count}"
    )
    print(summary)

    if os.environ.get("SEND_RUN_SUMMARY", "0").strip() == "1":
        send_telegram_message(f"📊 <b>v5 Summary</b>\n<code>{summary}</code>")


if __name__ == "__main__":
    run_scanner()
