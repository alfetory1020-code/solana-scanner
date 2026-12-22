def ema(values: list[float], period: int) -> list[float]:
    """يحسب المتوسط المتحرك الأسي EMA."""
    if not values or period <= 0:
        return []
    k = 2 / (period + 1)
    result = [values[0]]
    for price in values[1:]:
        result.append(price * k + result[-1] * (1 - k))
    return result


def rsi(closes: list[float], period: int = 14) -> float | None:
    """يحسب مؤشر RSI لآخر فترة متاحة."""
    if len(closes) <= period:
        return None

    gains = []
    losses = []
    for i in range(1, len(closes)):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period

    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return round(100 - (100 / (1 + rs)), 2)


def atr(candles: list[dict], period: int = 14) -> float | None:
    """يحسب متوسط المدى الحقيقي ATR."""
    if len(candles) <= period:
        return None

    trs = []
    for i in range(1, len(candles)):
        high = candles[i]["high"]
        low = candles[i]["low"]
        prev_close = candles[i - 1]["close"]
        tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)

    value = sum(trs[:period]) / period
    for tr in trs[period:]:
        value = (value * (period - 1) + tr) / period
    return value


def volume_ratio(candles: list[dict], period: int = 20) -> float | None:
    """يقارن حجم آخر شمعة مغلقة بمتوسط آخر N شمعة سابقة."""
    if len(candles) <= period:
        return None
    prev_vols = [c["volume"] for c in candles[-(period + 1):-1]]
    avg_vol = sum(prev_vols) / period
    if avg_vol <= 0:
        return None
    return round(candles[-1]["volume"] / avg_vol, 2)


def recent_support_resistance(candles: list[dict], lookback: int = 30) -> tuple[float, float]:
    """يستخرج أقرب دعم ومقاومة تقريبية من آخر الشموع المغلقة."""
    window = candles[-lookback:] if len(candles) >= lookback else candles
    if not window:
        return 0.0, 0.0
    support = min(c["low"] for c in window)
    resistance = max(c["high"] for c in window)
    return support, resistance
