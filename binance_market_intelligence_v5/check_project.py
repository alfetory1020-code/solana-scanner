"""يفحص توافق ملفاتك مع التحديث. لا يرسل رسائل ولا يكتب في قاعدة البيانات."""
import importlib
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
problems: list[str] = []


def check(label, func):
    try:
        if func() is False:
            raise AssertionError("نتيجة غير متوقعة")
        print(f"✅ {label}")
    except Exception as exc:
        problems.append(label)
        print(f"❌ {label}: {type(exc).__name__}: {exc}")


check("إصدار Python 3.10 أو أحدث", lambda: sys.version_info >= (3, 10))

for name in (
    "config", "data.spot_data", "data.data_validation", "indicators.basic",
    "database.storage", "notifications.telegram", "lifecycle",
    "strategies.spot_engine", "strategies.futures_engine",
):
    check(f"استيراد {name}", lambda n=name: importlib.import_module(n) and True)


def check_config():
    import config
    names = ("DB_PATH", "TF_TREND", "TF_ENTRY", "MIN_RR_TP1", "MIN_SIGNAL_SCORE", "SPOT_WEIGHTS")
    missing = [n for n in names if not hasattr(config, n)]
    keys = ("ema_trend", "macd_momentum", "rsi", "adx", "volume", "vwap",
            "support_resistance", "btc_filter")
    missing += [f"SPOT_WEIGHTS[{k}]" for k in keys if k not in getattr(config, "SPOT_WEIGHTS", {})]
    assert not missing, f"ناقص: {missing}"


def check_data():
    from data.spot_data import get_closed_klines
    from indicators.basic import atr, ema, recent_support_resistance, rsi, volume_ratio
    candles = get_closed_klines("BTCUSDT", interval="1h", limit=250)
    assert len(candles) >= 200, f"رجع {len(candles)} شمعة فقط"
    last = candles[-1]
    for key in ("open", "high", "low", "close", "volume", "close_time"):
        assert key in last, f"الحقل {key} غير موجود في الشمعة"
        float(last[key])
    closes = [float(c["close"]) for c in candles]
    assert len(ema(closes, 20)) >= 2, "ema يجب أن ترجع قائمة"
    float(atr(candles, 14))
    float(rsi(closes, 14))
    float(volume_ratio(candles, 20))
    support, resistance = recent_support_resistance(candles, lookback=30)
    assert float(support) <= float(resistance)


check("إعدادات config.py", check_config)
check("البيانات والمؤشرات (يحتاج إنترنت)", check_data)

print("\nكل شيء متوافق." if not problems else f"\nعدد المشاكل: {len(problems)} — انسخ الناتج وابعثه.")
sys.exit(1 if problems else 0)
