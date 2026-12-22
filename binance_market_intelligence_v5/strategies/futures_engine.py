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


def _atr(candles: list[dict], period: int = 14) -> float:
    if len(candles) <= period:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        h = float(candles[i]["high"])
        l = float(candles[i]["low"])
        pc = float(candles[i - 1]["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs[-period:]) / period


def evaluate_futures_opportunity(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 120,
    min_score: int = 65,
) -> dict | None:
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

    direction = None
    reasons = []
    score = 50

    if closes[-1] > ema20[-1] > ema50[-1] and 48 <= rsi14 <= 72:
        direction = "LONG"
        score += 20
        reasons.append("EMA20 > EMA50 مع بقاء السعر أعلى منهما")
        if rsi14 >= 55:
            score += 10
            reasons.append(f"زخم RSI إيجابي ({rsi14:.1f})")
    elif closes[-1] < ema20[-1] < ema50[-1] and 28 <= rsi14 <= 52:
        direction = "SHORT"
        score += 20
        reasons.append("EMA20 < EMA50 مع بقاء السعر أسفلهما")
        if rsi14 <= 45:
            score += 10
            reasons.append(f"زخم RSI هابط ({rsi14:.1f})")

    if not direction or score < min_score:
        return None

    risk_dist = max(atr14 * 1.5, entry * 0.008)
    if direction == "LONG":
        stop_loss, tp1, tp2 = entry - risk_dist, entry + risk_dist * 1.5, entry + risk_dist * 3.0
    else:
        stop_loss, tp1, tp2 = entry + risk_dist, entry - risk_dist * 1.5, entry - risk_dist * 3.0

    last_candle = candles[-1]
    return {
        "symbol": symbol,
        "market_type": "FUTURES",
        "direction": direction,
        "timeframe": timeframe,
        "candle_close_time": last_candle.get("close_time") or last_candle.get("open_time"),
        "score": score,
        "entry_price": round(entry, 6),
        "stop_loss": round(stop_loss, 6),
        "tp1": round(tp1, 6),
        "tp2": round(tp2, 6),
        "rr_tp1": round(abs(tp1 - entry) / abs(entry - stop_loss), 2),
        "reasons": reasons,
        "status": "OPEN",
    }
