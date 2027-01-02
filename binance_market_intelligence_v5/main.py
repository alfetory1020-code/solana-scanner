import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from config import DB_PATH, TF_TREND
from data.spot_data import get_closed_klines, get_top_usdt_pairs
from database.storage import Storage
import paper_account
from indicators.basic import ema
from lifecycle import LifecycleEngine
from notifications.telegram import send_telegram_message
from strategies.futures_engine import evaluate_futures_opportunity
from strategies.spot_engine import evaluate_spot_opportunity

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("scanner")

STABLE_BASES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "XUSD", "EUR", "GBP", "AEUR", "EURI"}
EXCLUDED_SYMBOLS = {"NVDABUSDT"}  # أسهم مرمّزة: سلوكها يختلف عن العملات
TRACKED_STATUSES = ("WATCHING", "CONFIRMED", "ACTIVE", "TP1_HIT")
STATE_PATH = BASE_DIR / "scanner_state.json"  # آخر شمعة تمت معالجتها لكل صفقة
CATCHUP_LIMIT = 200


def _env_flag(name: str, default: str = "0") -> bool:
    return os.environ.get(name, default).strip() == "1"


def _to_seconds(ts: Any) -> int:
    """توحيد الوقت إلى ثوانٍ (Binance يرجع ملّي ثانية)."""
    value = int(ts or 0)
    return value // 1000 if value > 10**11 else value


def _load_state() -> dict[str, int]:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        log.warning("ملف الحالة تالف، سيتم البدء من جديد")
        return {}


def _save_state(state: dict[str, int]) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(STATE_PATH)


def _is_stable_symbol(symbol: str) -> bool:
    return symbol.upper().removesuffix("USDT") in STABLE_BASES


def _calc_distances(sig: dict[str, Any]) -> dict[str, Optional[float]]:
    entry = float(sig.get("entry_price") or 0)
    if entry <= 0:
        return {}
    out: dict[str, Optional[float]] = {}
    for src, dst in (("stop_loss", "sl_pct"), ("tp1", "tp1_pct"), ("tp2", "tp2_pct")):
        val = sig.get(src)
        out[dst] = (float(val) - entry) / entry * 100.0 if val is not None else None
    return out


def _levels_are_valid(p: dict[str, Any]) -> bool:
    entry, sl, tp1, tp2 = p["entry_price"], p["stop_loss"], p["tp1"], p["tp2"]
    if p["direction"] in {"LONG", "BUY"}:
        return 0 < sl < entry < tp1 <= tp2
    if p["direction"] in {"SHORT", "SELL"}:
        return 0 < tp2 <= tp1 < entry < sl
    return False


def is_btc_bullish() -> bool:
    """فلتر السوق العام. عند نقص البيانات أو فشلها نعتبر السوق غير صاعد (الأكثر أمانًا)."""
    try:
        candles = get_closed_klines("BTCUSDT", interval=TF_TREND, limit=120)
        if len(candles) < 60:
            log.warning("بيانات BTC غير كافية")
            return False
        closes = [float(c["close"]) for c in candles]
        ema20 = ema(closes, 20)
        ema50 = ema(closes, 50)
        return closes[-1] >= ema50[-1] and ema20[-1] >= ema50[-1] * 0.99
    except Exception:
        log.exception("تعذر فحص اتجاه BTC")
        return False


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
    close_time = _to_seconds(sig.get("candle_close_time") or time.time())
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
        "timeframe": str(sig.get("timeframe", "1h")),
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


def _send_html_message(text: str) -> bool:
    try:
        return bool(send_telegram_message(text))
    except Exception:
        log.exception("فشل إرسال Telegram")
        return False


def _send_or_queue(storage: Storage, text: str) -> bool:
    """True تعني: أُرسلت أو حُفظت لإعادة الإرسال."""
    if not _send_html_message(text):
        storage.queue_message(text)
    return True


def _flush_outbox(storage: Storage) -> None:
    for message_id, text in storage.pending_messages():
        if not _send_html_message("⏱ <i>رسالة متأخرة</i>\n" + text):
            break
        storage.delete_message(message_id)


def _send_startup_alert(btc_bullish: bool, pairs_count: int) -> None:
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    ok = _send_html_message(
        "🟢 <b>Binance Market Intelligence v5.1</b> — تم بدء التشغيل\n"
        f"• الوقت: <code>{now_utc}</code>\n"
        f"• اتجاه BTC: <code>{'BULLISH' if btc_bullish else 'BEARISH/NEUTRAL'}</code>\n"
        f"• عدد الأزواج المفحوصة: <code>{pairs_count}</code>"
    )
    log.info("Startup alert sent: %s", ok)


def _get_symbols(top_n: int) -> list[str]:
    watchlist = os.environ.get("WATCHLIST", "")
    symbols = [s.strip().upper() for s in watchlist.split(",") if s.strip()]
    if symbols:
        return symbols
    try:
        return get_top_usdt_pairs(limit=top_n)
    except Exception:
        log.exception("تعذر جلب قائمة الأزواج")
        return []


def _track_trades(storage: Storage, engine: LifecycleEngine, state: dict[str, int]) -> tuple[int, int]:
    """يعالج كل الشموع التي أُغلقت منذ آخر تشغيل، بالترتيب."""
    marks = ",".join("?" * len(TRACKED_STATUSES))
    query = f"SELECT * FROM paper_trades WHERE status IN ({marks})"
    rows = [dict(r) for r in storage.conn.execute(query, TRACKED_STATUSES).fetchall()]
    tracked = errors = 0

    for trade in rows:
        uid = trade["trade_uid"]
        try:
            last_done = state.get(uid)
            klines = get_closed_klines(
                trade["symbol"],
                interval=trade["timeframe"],
                limit=CATCHUP_LIMIT if last_done else 2,
            )
            if not klines:
                continue

            signal_time = _to_seconds(trade.get("candle_close_time"))
            has_time = "close_time" in klines[-1]
            # أول مرة أو بدون وقت للشمعة: آخر شمعة فقط (نفس سلوك النسخة السابقة)
            candles = klines if (last_done and has_time) else klines[-1:]

            for kline in candles:
                candle_time = _to_seconds(kline.get("close_time"))
                # لا نقيّم الوقف/الهدف على شمعة الإشارة نفسها أو شمعة معالجة سابقًا
                if has_time and candle_time <= max(signal_time, last_done or 0):
                    continue
                engine.process_closed_candle(
                    trade,
                    {**kline, "is_closed": True},
                    now_ts=candle_time or int(time.time()),
                    funding_delta=0.0,
                )
                if has_time:
                    state[uid] = candle_time

                row = storage.conn.execute(
                    "SELECT * FROM paper_trades WHERE trade_uid = ?", (uid,)
                ).fetchone()
                if not row or row["status"] not in TRACKED_STATUSES:
                    state.pop(uid, None)
                    break
                trade = dict(row)
            tracked += 1
        except Exception:
            errors += 1
            log.exception("خطأ في متابعة %s", uid)
    return tracked, errors


def run_scanner(top_n: int = 30, max_alerts: int = 5) -> None:
    storage = Storage(DB_PATH)
    engine = LifecycleEngine(storage=storage, send_message=lambda t: _send_or_queue(storage, t))
    _flush_outbox(storage)
    state = _load_state()

    # متابعة الصفقات المفتوحة أولًا: أهم من البحث عن فرص جديدة
    tracked_count, errors = _track_trades(storage, engine, state)
    _save_state(state)
    notify = lambda t: _send_or_queue(storage, t)
    paper_account.settle(storage, notify)

    btc_bullish = is_btc_bullish()
    symbols = _get_symbols(top_n)
    if _env_flag("SEND_STARTUP_ALERT"):
        _send_startup_alert(btc_bullish, len(symbols))

    signals: list[dict[str, Any]] = []
    spot_hits = fut_hits = 0
    for symbol in symbols:
        if symbol == "BTCUSDT" or symbol in EXCLUDED_SYMBOLS or _is_stable_symbol(symbol):
            continue
        # كل محرك معزول: فشل أحدهما لا يلغي الآخر
        for market in ("SPOT", "FUTURES"):
            try:
                if market == "SPOT":
                    sig = evaluate_spot_opportunity(symbol, btc_bullish=btc_bullish)
                else:
                    sig = evaluate_futures_opportunity(
                        symbol, timeframe="1h", btc_bullish=btc_bullish
                    )
                if not sig:
                    continue
                payload = _build_lifecycle_payload(sig, btc_bullish)
                if not _levels_are_valid(payload):
                    log.warning("إشارة مرفوضة (مستويات غير منطقية): %s %s", market, symbol)
                    continue
                signals.append(payload)
                spot_hits += market == "SPOT"
                fut_hits += market == "FUTURES"
            except Exception:
                errors += 1
                log.exception("خطأ في فحص %s %s", market, symbol)

    # المؤكدة أولًا ثم الأعلى نقاطًا
    signals.sort(key=lambda p: (p["status"] == "CONFIRMED", p["score"]), reverse=True)

    registered_count = existing_count = 0
    for payload in signals:
        uid = payload["trade_uid"]
        try:
            exists = storage.conn.execute(
                "SELECT 1 FROM paper_trades WHERE trade_uid = ?", (uid,)
            ).fetchone()
            # لا نفتح صفقة ثانية على نفس الفرصة
            if not exists and storage.has_open_trade(payload):
                continue
            if not exists and registered_count >= max_alerts:
                continue
            engine.register_opportunity(payload)
            if exists:
                existing_count += 1
            else:
                registered_count += 1
                state[uid] = payload["candle_close_time"]
                paper_account.open_trade(storage, payload, notify)
        except Exception:
            errors += 1
            log.exception("خطأ في تسجيل %s", uid)
    _save_state(state)

    # تقرير اليوم السابق (المكتمل)، ويرسل مرة واحدة فقط
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    engine.send_daily_report_if_due(yesterday.strftime("%Y-%m-%d"))

    summary = (
        f"BTC bullish: {btc_bullish} | Pairs: {len(symbols)} | "
        f"Spot hits: {spot_hits} | Futures hits: {fut_hits} | "
        f"New: {registered_count} | Existing: {existing_count} | "
        f"Tracked: {tracked_count} | Errors: {errors}"
    )
    log.info(summary)
    if _env_flag("SEND_RUN_SUMMARY") or errors:
        _send_html_message(f"📊 <b>v5.1 Summary</b>\n<code>{summary}</code>")


if __name__ == "__main__":
    run_scanner()
