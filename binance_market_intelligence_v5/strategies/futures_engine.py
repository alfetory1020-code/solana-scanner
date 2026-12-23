import time
from typing import Any

from data.spot_data import get_closed_klines
from indicators.basic import ema


def _rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    avg_gain = sum(gains[-period:]) / period
    avg_loss = sum(losses[-period:]) / period
    if avg_loss == 0:
        return 100.0
    return 100.0 - (100.0 / (1.0 + (avg_gain / avg_loss)))


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float:
    if len(candles) <= period:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(candles)):
        h = float(candles[i]["high"])
        l = float(candles[i]["low"])
        pc = float(candles[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period


def _extract_candle_close_time(candle: dict[str, Any]) -> int:
    raw = candle.get("close_time")
    if raw is None:
        raw = candle.get("open_time")
    try:
        val = int(float(raw))
        if val > 0:
            return val
    except (TypeError, ValueError):
        pass
    return int(time.time() * 1000)


def evaluate_futures_opportunity(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 120,
    min_score: int = 65,
) -> dict[str, Any] | None:
    candles = get_closed_klines(symbol, interval=timeframe, limit=limit)
    if not candles or len(candles) < 60:
        return None

    closes = [float(c["close"]) for c in candles]
    entry = closes[-1]
    if entry <= 0:
        return None

    ema20 = ema(closes, 20)
    ema50 = ema(closes, 50)
    rsi14 = _rsi(closes, 14)
    atr14 = _atr(candles, 14) or (entry * 0.015)

    direction: str | None = None
    reasons: list[str] = []
    score = 50

    if closes[-1] > ema20[-1] > ema50[-1] and 40 <= rsi14 <= 72:
        direction = "LONG"
        score += 20
        reasons.append("EMA20 > EMA50 والسعر أعلى منهما")
        if rsi14 >= 55:
            score += 10
            reasons.append(f"زخم RSI إيجابي ({rsi14:.1f})")
    elif closes[-1] < ema20[-1] < ema50[-1] and 28 <= rsi14 <= 60:
        direction = "SHORT"
        score += 20
        reasons.append("EMA20 < EMA50 والسعر أسفلهما")
        if rsi14 <= 45:
            score += 10
            reasons.append(f"زخم RSI هابط ({rsi14:.1f})")

    if not direction or score < min_score:
        return None

    risk_dist = max(atr14 * 1.5, entry * 0.008)
    if direction == "LONG":
        stop_loss = entry - risk_dist
        tp1 = entry + risk_dist * 1.5
        tp2 = entry + risk_dist * 3.0
    else:
        stop_loss = entry + risk_dist
        tp1 = entry - risk_dist * 1.5
        tp2 = entry - risk_dist * 3.0

    if stop_loss <= 0 or tp1 <= 0 or tp2 <= 0:
        return None

    risk_amt = abs(entry - stop_loss)
    rr_tp1 = round(abs(tp1 - entry) / risk_amt, 2) if risk_amt > 0 else 0.0

    last_candle = candles[-1]
    candle_close_time = _extract_candle_close_time(last_candle)

    return {
        "symbol": symbol,
        "market_type": "FUTURES",
        "direction": direction,
        "timeframe": timeframe,
        "candle_close_time": candle_close_time,
        "score": score,
        "entry_price": round(entry, 6),
        "stop_loss": round(stop_loss, 6),
        "tp1": round(tp1, 6),
        "tp2": round(tp2, 6),
        "rr_tp1": rr_tp1,
        "reasons": reasons,
        "status": "OPEN",
    }
