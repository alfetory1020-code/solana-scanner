from config import (
    MIN_RR_TP1,
    MIN_SIGNAL_SCORE,
    SPOT_WEIGHTS,
    TF_ENTRY,
    TF_TREND,
)
from data.data_validation import is_near_support, is_valid_risk_reward
from data.spot_data import get_closed_klines
from indicators.basic import (
    atr,
    ema,
    recent_support_resistance,
    rsi,
    volume_ratio,
)


def evaluate_spot_opportunity(symbol: str, btc_bullish: bool = True) -> dict | None:
    """يقيّم فرصة Spot (LONG فقط) ويُرجع إشارة إذا حققت الحد الأدنى من الجودة."""
    candles_1h = get_closed_klines(symbol, interval=TF_ENTRY, limit=250)
    candles_4h = get_closed_klines(symbol, interval=TF_TREND, limit=250)

    if len(candles_1h) < 60 or len(candles_4h) < 60:
        return None

    closes_1h = [c["close"] for c in candles_1h]
    closes_4h = [c["close"] for c in candles_4h]

    last_close = closes_1h[-1]
    last_candle = candles_1h[-1]

    ema20_1h = ema(closes_1h, 20)
    ema50_1h = ema(closes_1h, 50)
    ema200_4h = ema(closes_4h, 200) if len(closes_4h) >= 200 else ema(closes_4h, 50)

    rsi_1h = rsi(closes_1h, 14)
    atr_1h = atr(candles_1h, 14)
    vol_ratio = volume_ratio(candles_1h, 20)
    support, resistance = recent_support_resistance(candles_1h, lookback=30)

    if rsi_1h is None or atr_1h is None or atr_1h <= 0:
        return None

    # شرط استبعاد إلزامي: لا نعتبر العملة قريبة من الدعم إذا كسرته وانهارت تحته
    near_sup = is_near_support(last_close, support)
    if not near_sup and last_close < support:
        return None

    score = 0
    reasons = []

    # 1. اتجاه EMA (20 نقطة)
    trend_ok = last_close > ema200_4h[-1] and ema20_1h[-1] >= ema50_1h[-1]
    if trend_ok:
        score += SPOT_WEIGHTS["ema_trend"]
        reasons.append("اتجاه صاعد متوافق (4H + 1H EMA)")
    elif last_close > ema50_1h[-1]:
        score += SPOT_WEIGHTS["ema_trend"] // 2
        reasons.append("دعم متوسط متحرك جزئي")

    # 2. زخم قريب من MACD (15 نقطة)
    if ema20_1h[-1] > ema20_1h[-2] and last_close > last_candle["open"]:
        score += SPOT_WEIGHTS["macd_momentum"]
        reasons.append("تحسن زخم إيجابي على 1H")

    # 3. RSI (10 نقاط)
    if 35 <= rsi_1h <= 65:
        score += SPOT_WEIGHTS["rsi"]
        reasons.append(f"RSI صحي ({rsi_1h})")

    # 4. ADX تقريبي عبر فرق المتوسطات (10 نقاط)
    spread_pct = abs(ema20_1h[-1] - ema50_1h[-1]) / max(last_close, 1e-9)
    if spread_pct >= 0.008:
        score += SPOT_WEIGHTS["adx"]
        reasons.append("قوة اتجاه مقبولة")

    # 5. Volume (15 نقطة)
    if vol_ratio is not None and vol_ratio >= 1.2:
        score += SPOT_WEIGHTS["volume"]
        reasons.append(f"حجم تداول داعم ({vol_ratio}x)")

    # 6. VWAP تقريبي عبر متوسط آخر 24 شمعة (10 نقاط)
    vwap_24 = sum(c["close"] for c in candles_1h[-24:]) / 24
    if last_close >= vwap_24:
        score += SPOT_WEIGHTS["vwap"]
        reasons.append("السعر أعلى المتوسط المرجح (24H)")

    # 7. الدعم والمقاومة (10 نقاط)
    if near_sup:
        score += SPOT_WEIGHTS["support_resistance"]
        reasons.append("قريب من الدعم دون كسره")

    # 8. فلتر BTC (10 نقاط)
    if btc_bullish:
        score += SPOT_WEIGHTS["btc_filter"]
        reasons.append("تأكيد إيجابي من BTC")

    entry = round(last_close, 6)
    stop_loss = round(min(support * 0.992, entry - atr_1h * 1.5), 6)
    if stop_loss >= entry:
        stop_loss = round(entry * 0.97, 6)

    risk = entry - stop_loss
    tp1 = round(entry + risk * MIN_RR_TP1, 6)
    tp2 = round(max(resistance, entry + risk * 2.5), 6)

    rr_ok, rr_tp1 = is_valid_risk_reward(entry, stop_loss, tp1, "LONG", min_rr=MIN_RR_TP1)
    if not rr_ok or score < MIN_SIGNAL_SCORE:
        return None

    return {
        "symbol": symbol,
        "market_type": "SPOT",
        "direction": "LONG",
        "timeframe": TF_ENTRY,
        "candle_close_time": last_candle["close_time"],
        "score": score,
        "status": "WATCHING",
        "entry_price": entry,
        "stop_loss": stop_loss,
        "tp1": tp1,
        "tp2": tp2,
        "rr_tp1": rr_tp1,
        "reasons": reasons,
    }
