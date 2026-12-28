from typing import Any, Optional

from config import TF_TREND
from data.spot_data import get_closed_klines
from indicators.basic import ema

# استراتيجية التراجع مع الاتجاه (للتحليل والمتابعة الورقية فقط)
# كل الشروط إلزامية. الأرقام نقاط بداية تحتاج Backtest
MIN_ADX = 20
MIN_ATR_PCT = 0.0015
MAX_RISK_PCT = 0.08
BTC_FILTER = True
TP1_R = 2.0
TP2_R = 3.0
STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "XUSD", "EUR", "GBP", "AEUR", "EURI",
    "RLUSD", "USD1", "USDE", "PYUSD", "BFUSD", "USDD", "BUSD", "U",
}


def _wilder(values: list[float], period: int) -> float:
    avg = sum(values[:period]) / period
    for v in values[period:]:
        avg = (avg * (period - 1) + v) / period
    return avg


def _rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) <= period:
        return 50.0
    deltas = [b - a for a, b in zip(closes, closes[1:])]
    gain = _wilder([max(d, 0.0) for d in deltas], period)
    loss = _wilder([max(-d, 0.0) for d in deltas], period)
    if loss == 0:
        return 100.0 if gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float:
    if len(candles) <= period:
        return 0.0
    trs = []
    for prev, cur in zip(candles, candles[1:]):
        h, l, pc = float(cur["high"]), float(cur["low"]), float(prev["close"])
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return _wilder(trs, period)


def _adx(candles: list[dict], period: int = 14) -> float | None:
    """ADX بطريقة Wilder (للعرض فقط، لا يدخل في النقاط)."""
    if len(candles) < period * 2 + 1:
        return None
    trs, plus, minus = [], [], []
    for prev, cur in zip(candles, candles[1:]):
        high, low = float(cur["high"]), float(cur["low"])
        up = high - float(prev["high"])
        down = float(prev["low"]) - low
        prev_close = float(prev["close"])
        trs.append(max(high - low, abs(high - prev_close), abs(low - prev_close)))
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)

    tr_s, plus_s, minus_s = sum(trs[:period]), sum(plus[:period]), sum(minus[:period])
    dx = []
    for i in range(period, len(trs)):
        tr_s += trs[i] - tr_s / period
        plus_s += plus[i] - plus_s / period
        minus_s += minus[i] - minus_s / period
        total = plus_s + minus_s
        dx.append(100.0 * abs(plus_s - minus_s) / total if total > 0 and tr_s > 0 else 0.0)

    value = sum(dx[:period]) / period
    for item in dx[period:]:
        value = (value * (period - 1) + item) / period
    return value


def _px(value: float) -> float:
    return float(f"{value:.8g}")


def evaluate_futures_opportunity(
    symbol: str,
    timeframe: str = "1h",
    limit: int = 250,
    min_score: int = 75,
    btc_bullish: Optional[bool] = None,
) -> Optional[dict[str, Any]]:
    if symbol.upper().removesuffix("USDT") in STABLE_BASES:
        return None
    candles = get_closed_klines(symbol, interval=timeframe, limit=limit)
    if not candles or len(candles) < 200 or not candles[-1].get("close_time"):
        return None
    higher = get_closed_klines(symbol, interval=TF_TREND, limit=limit)
    if not higher or len(higher) < 200:
        return None

    # 1) الاتجاه من 4 ساعات
    closes_4h = [float(c["close"]) for c in higher]
    e20_4h, e50_4h = ema(closes_4h, 20)[-1], ema(closes_4h, 50)[-1]
    e200_4h = ema(closes_4h, 200)[-1]
    if closes_4h[-1] > e200_4h and e20_4h > e50_4h:
        direction = "LONG"
    elif closes_4h[-1] < e200_4h and e20_4h < e50_4h:
        direction = "SHORT"
    else:
        return None
    is_long = direction == "LONG"
    sign = 1 if is_long else -1
    if BTC_FILTER and btc_bullish is not None and is_long != btc_bullish:
        return None

    closes = [float(c["close"]) for c in candles]
    last = candles[-1]
    entry = closes[-1]
    atr14 = _atr(candles)
    if entry <= 0 or atr14 <= 0 or atr14 / entry < MIN_ATR_PCT:
        return None
    ema20, ema50 = ema(closes, 20), ema(closes, 50)

    # 2) تراجع إلى منطقة EMA20-50 خلال آخر 3 شموع دون كسر واضح
    touched = False
    for i in range(-3, 0):
        edge = float(candles[i]["low" if is_long else "high"])
        near_20 = sign * (edge - ema20[i]) <= 0
        held_50 = sign * (edge - ema50[i]) >= -0.5 * atr14
        if near_20 and held_50:
            touched = True
    if not touched:
        return None

    # 3) قوة الاتجاه
    adx14 = _adx(candles)
    if adx14 is None or adx14 < MIN_ADX:
        return None

    # 4) شمعة تأكيد في جهة الصفقة بحجم أعلى من المتوسط
    if sign * (entry - float(last["open"])) <= 0 or sign * (entry - ema20[-1]) <= 0:
        return None
    avg_volume = sum(float(c["volume"]) for c in candles[-21:-1]) / 20
    vol_ratio = float(last["volume"]) / avg_volume if avg_volume > 0 else 0.0
    if vol_ratio <= 1.0:
        return None

    # الوقف خلف آخر قاع (شراء) أو قمة (بيع)
    if is_long:
        swing = min(float(c["low"]) for c in candles[-10:])
    else:
        swing = max(float(c["high"]) for c in candles[-10:])
    risk = max(sign * (entry - swing) + 0.2 * atr14, 0.8 * atr14)
    if risk / entry > MAX_RISK_PCT:
        return None

    # 5) العائق التالي يبعد ضعف الوقف على الأقل
    previous = candles[-60:-1]
    if is_long:
        barrier = max(float(c["high"]) for c in previous)
    else:
        barrier = min(float(c["low"]) for c in previous)
    room = sign * (barrier - entry)
    if 0 < room < TP1_R * risk:
        return None

    stop_loss = entry - sign * risk
    tp1 = entry + sign * risk * TP1_R
    tp2 = entry + sign * risk * TP2_R
    if min(stop_loss, tp1, tp2) <= 0:
        return None

    return {
        "symbol": symbol,
        "market_type": "FUTURES",
        "direction": direction,
        "timeframe": timeframe,
        "candle_close_time": int(last["close_time"]),
        "score": 100,  # تعني اكتمال الشروط الخمسة وليست نسبة نجاح
        "entry_price": _px(entry),
        "stop_loss": _px(stop_loss),
        "tp1": _px(tp1),
        "tp2": _px(tp2),
        "rr_tp1": TP1_R,
        "leverage": 2.0,
        "reasons": [
            f"اتجاه 4H مع {direction}",
            "تراجع إلى EMA20-50 على 1H",
            f"ADX {adx14:.1f}",
            f"شمعة تأكيد بحجم {vol_ratio:.2f}x",
            f"مساحة للهدف لا تقل عن {TP1_R:.0f}R",
        ],
        "indicators": {
            "ema20": ema20[-1],
            "ema50": ema50[-1],
            "ema200": ema(closes, 200)[-1],
            "rsi14": _rsi(closes),
            "adx": adx14,
            "vol_vs_20ma_pct": (vol_ratio - 1) * 100,
        },
        "status": "OPEN",
    }
