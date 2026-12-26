from config import (
    MIN_RR_TP1,
    MIN_SIGNAL_SCORE,
    SPOT_WEIGHTS,
    TF_ENTRY,
    TF_TREND,
)
from data.data_validation import is_near_support
from data.spot_data import get_closed_klines
from indicators.basic import (
    atr,
    ema,
    recent_support_resistance,
    rsi,
    volume_ratio,
)

MAX_RISK_PCT = 0.08   # وقف أبعد من 8% = فرصة مرفوضة
TP2_R = 2.5
MIN_ATR_PCT = 0.0015  # تذبذب أقل من 0.15% على الساعة = عملة شبه ثابتة
MIN_CANDLES_1H = 200  # بدونها لا يتوفر EMA200
STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "XUSD", "EUR", "GBP", "AEUR", "EURI",
    "RLUSD", "USD1", "USDE", "PYUSD", "BFUSD", "USDD", "BUSD", "U",
}


def _macd_rising(closes: list[float]) -> bool:
    """هيستوجرام MACD (12/26/9) موجب ومتزايد."""
    macd = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    signal = ema(macd, 9)
    hist_now, hist_prev = macd[-1] - signal[-1], macd[-2] - signal[-2]
    return hist_now > 0 and hist_now > hist_prev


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


def _vwap(candles: list[dict]) -> float | None:
    total_volume = sum(float(c["volume"]) for c in candles)
    if total_volume <= 0:
        return None
    return sum(
        (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3 * float(c["volume"])
        for c in candles
    ) / total_volume


def evaluate_spot_opportunity(symbol: str, btc_bullish: bool = True) -> dict | None:
    """يقيّم فرصة Spot (LONG فقط) ويُرجع إشارة إذا حققت الحد الأدنى من الجودة."""
    if symbol.upper().removesuffix("USDT") in STABLE_BASES:
        return None
    candles_1h = get_closed_klines(symbol, interval=TF_ENTRY, limit=250)
    if len(candles_1h) < MIN_CANDLES_1H:
        return None
    candles_4h = get_closed_klines(symbol, interval=TF_TREND, limit=250)
    if len(candles_4h) < 60:
        return None

    closes_1h = [float(c["close"]) for c in candles_1h]
    closes_4h = [float(c["close"]) for c in candles_4h]
    last_candle = candles_1h[-1]
    last_close = closes_1h[-1]

    # شرط إلزامي: السعر أعلى متوسط الإطار الكبير
    long_period = 200 if len(closes_4h) >= 200 else 50
    if last_close <= ema(closes_4h, long_period)[-1]:
        return None

    ema20_1h = ema(closes_1h, 20)
    ema50_1h = ema(closes_1h, 50)
    rsi_1h = rsi(closes_1h, 14)
    atr_1h = atr(candles_1h, 14)
    adx_1h = _adx(candles_1h, 14)
    macd_up = _macd_rising(closes_1h)
    vol_ratio = volume_ratio(candles_1h, 20)
    # الدعم والمقاومة من الشموع السابقة فقط، حتى نكشف الكسر
    support, resistance = recent_support_resistance(candles_1h[:-1], lookback=30)

    if rsi_1h is None or atr_1h is None or atr_1h <= 0 or adx_1h is None:
        return None
    if atr_1h / last_close < MIN_ATR_PCT:
        return None
    if last_close < support:
        return None

    score = 0
    reasons: list[str] = []

    def add(key: str, reason: str, points: int | None = None) -> None:
        nonlocal score
        score += SPOT_WEIGHTS[key] if points is None else points
        reasons.append(reason)

    if ema20_1h[-1] >= ema50_1h[-1]:
        add("ema_trend", "اتجاه صاعد متوافق (4H + 1H EMA)")
    elif last_close > ema50_1h[-1]:
        add("ema_trend", "اتجاه 4H صاعد والسعر فوق EMA50 (EMA20 ما زال تحته)",
            SPOT_WEIGHTS["ema_trend"] // 2)

    if macd_up:
        add("macd_momentum", "زخم MACD إيجابي على 1H")

    if 35 <= rsi_1h <= 65:
        add("rsi", f"RSI صحي ({rsi_1h:.1f})")

    spread = (ema20_1h[-1] - ema50_1h[-1]) / last_close
    if spread >= 0.008:
        add("adx", "قوة اتجاه مقبولة (تباعد المتوسطات)")

    green = last_close > float(last_candle["open"])
    if green and vol_ratio is not None and vol_ratio >= 1.2:
        add("volume", f"حجم شراء داعم ({vol_ratio:.2f}x)")

    vwap_24 = _vwap(candles_1h[-24:])
    if vwap_24 is not None and last_close >= vwap_24:
        add("vwap", "السعر أعلى VWAP (24H)")

    if is_near_support(last_close, support):
        add("support_resistance", "قريب من الدعم دون كسره")

    if btc_bullish:
        add("btc_filter", "تأكيد إيجابي من BTC")

    if score < MIN_SIGNAL_SCORE:
        return None

    stop_loss = min(support * 0.992, last_close - atr_1h * 1.5)
    risk = last_close - stop_loss
    if stop_loss <= 0 or risk <= 0 or risk / last_close > MAX_RISK_PCT:
        return None
    tp1 = last_close + risk * MIN_RR_TP1
    tp2 = last_close + risk * max(TP2_R, MIN_RR_TP1 + 1)

    # تنبيه فقط (رفضها يلغي أغلب الإشارات في الترند)؛ قرر بعد الـ Backtest
    if last_close < resistance < tp1:
        reasons.append("⚠️ مقاومة قبل الهدف الأول")

    def px(value: float) -> float:
        return float(f"{value:.8g}")

    return {
        "symbol": symbol,
        "market_type": "SPOT",
        "direction": "LONG",
        "timeframe": TF_ENTRY,
        "candle_close_time": last_candle["close_time"],
        "score": score,
        # الدخول بسعر إغلاق شمعة الإشارة
        "status": "OPEN",
        "entry_price": px(last_close),
        "stop_loss": px(stop_loss),
        "tp1": px(tp1),
        "tp2": px(tp2),
        "rr_tp1": round(MIN_RR_TP1, 2),
        "reasons": reasons,
        "indicators": {
            "ema20": ema20_1h[-1],
            "ema50": ema50_1h[-1],
            "ema200": ema(closes_1h, 200)[-1],
            "rsi14": rsi_1h,
            "adx": adx_1h,
            "macd": "موجب ومتزايد" if macd_up else "لا يوجد زخم صاعد",
            "vwap": vwap_24,
            "support": support,
            "resistance": resistance,
            "vol_vs_20ma_pct": (vol_ratio - 1) * 100 if vol_ratio is not None else None,
        },
    }
