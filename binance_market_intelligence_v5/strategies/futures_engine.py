from typing import Any, Optional

from config import TF_TREND
from data.spot_data import get_closed_klines
from indicators.basic import ema

# الأوزان والحدود: عدّلها بعد الـ Backtest وليس بالتخمين
W_TREND = 40      # ترند 1H (شرط أساسي)
W_HTF = 20        # ترند 4H (شرط أساسي)
W_MOMENTUM = 15   # زخم RSI
W_VOLUME = 15     # حجم أعلى من المتوسط
W_PULLBACK = 10   # السعر قريب من EMA20 (ليس مطاردة)
VOLUME_RATIO = 1.2
MAX_EXTENSION_ATR = 2.5   # أبعد من هذا عن EMA20 = دخول متأخر، مرفوض
MAX_RISK_PCT = 0.08       # وقف أبعد من 8% خطير مع الرافعة
MIN_ATR_PCT = 0.0015      # تذبذب أقل من 0.15% = عملة شبه ثابتة
MIN_ADX = 20              # أقل من هذا = سوق عرضي، مرفوض
BTC_FILTER = True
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


def _trend(closes: list[float]) -> Optional[str]:
    ema20, ema50 = ema(closes, 20)[-1], ema(closes, 50)[-1]
    if closes[-1] > ema20 > ema50:
        return "LONG"
    if closes[-1] < ema20 < ema50:
        return "SHORT"
    return None


def _px(value: float) -> float:
    return float(f"{value:.8g}")  # يحافظ على دقة العملات الرخيصة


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

    closes = [float(c["close"]) for c in candles]
    entry = closes[-1]
    atr14 = _atr(candles)
    direction = _trend(closes)
    if entry <= 0 or atr14 <= 0 or not direction:
        return None
    if atr14 / entry < MIN_ATR_PCT:
        return None
    is_long = direction == "LONG"

    if BTC_FILTER and btc_bullish is not None and is_long != btc_bullish:
        return None

    adx14 = _adx(candles)
    if adx14 is None or adx14 < MIN_ADX:
        return None

    rsi14 = _rsi(closes)
    if not (40 <= rsi14 <= 72 if is_long else 28 <= rsi14 <= 60):
        return None

    ema20 = ema(closes, 20)[-1]
    extension = abs(entry - ema20) / atr14
    if extension > MAX_EXTENSION_ATR:
        return None

    # فلتر الإطار الأعلى (يُجلب فقط للمرشحين)
    higher = get_closed_klines(symbol, interval=TF_TREND, limit=limit)
    if not higher or len(higher) < 60:
        return None
    if _trend([float(c["close"]) for c in higher]) != direction:
        return None

    score = W_TREND + W_HTF
    reasons = [f"ترند {timeframe} و{TF_TREND} في نفس الاتجاه ({direction})"]

    if (rsi14 >= 55) if is_long else (rsi14 <= 45):
        score += W_MOMENTUM
        reasons.append(f"زخم RSI ({rsi14:.1f})")

    volumes = [float(c.get("volume") or 0.0) for c in candles[-21:]]
    avg_volume = sum(volumes[:-1]) / 20
    vol_ratio = volumes[-1] / avg_volume if avg_volume > 0 else 0.0
    # الحجم يُحتسب فقط إذا كانت الشمعة في اتجاه الصفقة
    candle_open = float(candles[-1]["open"])
    same_side = entry > candle_open if is_long else entry < candle_open
    if same_side and vol_ratio >= VOLUME_RATIO:
        score += W_VOLUME
        reasons.append(f"حجم داعم {vol_ratio:.1f}x من المتوسط")

    if extension <= 1.0:
        score += W_PULLBACK
        reasons.append("دخول قريب من EMA20")

    if score < min_score:
        return None

    risk = max(atr14 * 1.5, entry * 0.008)
    if risk / entry > MAX_RISK_PCT:
        return None
    sign = 1 if is_long else -1
    stop_loss = entry - sign * risk
    tp1 = entry + sign * risk * 1.5
    tp2 = entry + sign * risk * 3.0
    if min(stop_loss, tp1, tp2) <= 0:
        return None

    return {
        "symbol": symbol,
        "market_type": "FUTURES",
        "direction": direction,
        "timeframe": timeframe,
        "candle_close_time": int(candles[-1]["close_time"]),
        "score": score,
        "entry_price": _px(entry),
        "stop_loss": _px(stop_loss),
        "tp1": _px(tp1),
        "tp2": _px(tp2),
        "rr_tp1": 1.5,
        "reasons": reasons,
        "indicators": {
            "ema20": ema20,
            "ema50": ema(closes, 50)[-1],
            "ema200": ema(closes, 200)[-1],
            "rsi14": rsi14,
            "adx": adx14,
            "vol_vs_20ma_pct": (vol_ratio - 1) * 100 if avg_volume > 0 else None,
        },
        "status": "OPEN",
    }
