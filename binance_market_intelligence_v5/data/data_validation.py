import time
from config import NEAR_SUPPORT_PCT


def drop_unclosed_candle(candles: list[list], close_time_index: int = 6) -> list[list]:
    """يحذف الشمعة الأخيرة إذا لم تغلق بعد (صيغة Binance klines)."""
    if not candles:
        return []
    now_ms = int(time.time() * 1000)
    if candles[-1][close_time_index] > now_ms:
        return candles[:-1]
    return candles


def is_near_support(
    last_close: float,
    support: float,
    max_distance_pct: float = NEAR_SUPPORT_PCT,
) -> bool:
    """يشترط أن يكون السعر أعلى من أو يساوي الدعم وضمن المسافة المسموحة."""
    if support <= 0 or last_close <= 0:
        return False
    return last_close >= support and ((last_close - support) / support) <= max_distance_pct


def is_valid_risk_reward(
    entry: float,
    stop_loss: float,
    tp1: float,
    direction: str,
    min_rr: float = 1.5,
) -> tuple[bool, float]:
    """يتحقق من صحة الوقف والهدف ونسبة العائد إلى المخاطرة."""
    if direction == "LONG":
        risk = entry - stop_loss
        reward = tp1 - entry
    elif direction == "SHORT":
        risk = stop_loss - entry
        reward = entry - tp1
    else:
        return False, 0.0

    if risk <= 0 or reward <= 0:
        return False, 0.0

    rr = round(reward / risk, 2)
    return rr >= min_rr, rr
