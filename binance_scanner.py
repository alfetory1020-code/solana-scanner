import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

TIMEFRAME = "4h"
MIN_QUOTE_VOL_24H = 10_000_000   # سيولة يومية ≥ 10 مليون دولار
MAX_COINS_TO_SCAN = 40
VOL_SPIKE_MULTIPLIER = 1.5
MAX_ALERTS_PER_RUN = 5

STABLE_EXCLUDE = {
    "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT", "DAIUSDT",
    "EURUSDT", "USD1USDT", "XUSDUSDT", "USDEUSDT", "RLUSDUSDT",
    "WBTCUSDT", "BUSDUSDT", "PAXGUSDT",
}

SPOT_BASE = "https://data-api.binance.vision"
FNG_URL = "https://api.alternative.me/fng/?limit=1"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BinancePaperScanner/2.0"})


def send_telegram(text: str) -> None:
    if not TOKEN or not CHAT_ID:
        print(text)
        return
    r = SESSION.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True},
        timeout=15,
    )
    r.raise_for_status()


def to_float(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def fmt_price(p: float) -> str:
    if p >= 100:
        return f"${p:,.2f}"
    if p >= 1:
        return f"${p:,.4f}"
    return f"${p:,.6f}".rstrip("0")


def get_fear_and_greed():
    try:
        item = (SESSION.get(FNG_URL, timeout=10).json().get("data") or [{}])[0]
        return str(item.get("value", "?")), str(item.get("value_classification", "Unknown"))
    except Exception:
        return "?", "غير متاح"


def get_top_usdt_pairs():
    r = SESSION.get(f"{SPOT_BASE}/api/v3/ticker/24hr", timeout=20)
    r.raise_for_status()
    out = []
    for item in r.json():
        sym = str(item.get("symbol") or "")
        if not sym.endswith("USDT") or sym in STABLE_EXCLUDE:
            continue
        if any(t in sym for t in ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")):
            continue
        qvol = to_float(item.get("quoteVolume"))
        if qvol >= MIN_QUOTE_VOL_24H:
            out.append({
                "symbol": sym,
                "price": to_float(item.get("lastPrice")),
                "qvol": qvol,
                "chg24": to_float(item.get("priceChangePercent")),
            })
    out.sort(key=lambda x: x["qvol"], reverse=True)
    return out[:MAX_COINS_TO_SCAN]


def calc_ema(vals, period):
    k = 2.0 / (period + 1)
    ema = vals[0]
    for v in vals[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def calc_rsi(closes, period=14):
    if len(closes) < period + 1:
        return 50.0
    gains = [max(closes[i] - closes[i - 1], 0.0) for i in range(1, period + 1)]
    losses = [max(closes[i - 1] - closes[i], 0.0) for i in range(1, period + 1)]
    ag, al = sum(gains) / period, sum(losses) / period
    for i in range(period + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
    return 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))


def calc_atr(highs, lows, closes, period=14):
    trs = [
        max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        for i in range(1, len(closes))
    ]
    if len(trs) < period:
        return sum(trs) / max(len(trs), 1)
    return sum(trs[-period:]) / period


def analyze_coin(pair):
    sym = pair["symbol"]
    try:
        kl = SESSION.get(
            f"{SPOT_BASE}/api/v3/klines",
            params={"symbol": sym, "interval": TIMEFRAME, "limit": 120},
            timeout=15,
        )
        kl.raise_for_status()
        klines = kl.json()
    except Exception:
        return None
    if len(klines) < 60:
        return None

    closed = klines[:-1]
    highs = [to_float(k[2]) for k in closed]
    lows = [to_float(k[3]) for k in closed]
    closes = [to_float(k[4]) for k in closed]
    vols = [to_float(k[7]) for k in closed]

    last_close = closes[-1]
    ema20 = calc_ema(closes[-60:], 20)
    ema50 = calc_ema(closes[-100:], 50)
    rsi = calc_rsi(closes, 14)
    atr = calc_atr(highs, lows, closes, 14)
    if atr <= 0 or last_close <= 0:
        return None

    support = min(lows[-20:])
    resistance = max(highs[-20:])
    avg_vol = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else 0.0
    vol_ratio = (vols[-1] / avg_vol) if avg_vol > 0 else 0.0

    sig, side, reason = None, None, ""
    if last_close > ema20 > ema50 and 42 <= rsi <= 68 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        sig, side = "BULLISH", "LONG"
        reason = "صعود فوق EMA20/50 + زخم متوازن + قفزة حجم تداول"
    elif last_close < ema20 < ema50 and 32 <= rsi <= 58 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        sig, side = "BEARISH", "SHORT"
        reason = "هبوط تحت EMA20/50 + ضغط بيع + قفزة حجم تداول"
    elif rsi >= 74 and vol_ratio >= 1.5:
        sig, side = "OVERBOUGHT", "SHORT"
        reason = "تشبّع شرائي متطرف (مراقبة تصحيح هابط)"
    elif rsi <= 26 and vol_ratio >= 1.5:
        sig, side = "OVERSOLD", "LONG"
        reason = "تشبّع بيعي حاد (مراقبة ارتداد صاعد)"

    if not sig:
        return None

    entry = last_close
    if side == "LONG":
        sl = max(entry - 1.5 * atr, 0.0)
        tp1 = entry + 2.25 * atr
        tp2 = entry + 3.75 * atr
    else:
        sl = entry + 1.5 * atr
        tp1 = max(entry - 2.25 * atr, 0.0)
        tp2 = max(entry - 3.75 * atr, 0.0)

    return {
        "symbol": sym,
        "base": sym.replace("USDT", ""),
        "price": last_close,
        "qvol": pair["qvol"],
        "chg24": pair["chg24"],
        "rsi": rsi,
        "support": support,
        "resistance": resistance,
        "vol_ratio": vol_ratio,
        "signal": sig,
        "side": side,
        "reason": reason,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "risk_pct": abs(entry - sl) / entry * 100.0,
        "tp1_pct": abs(tp1 - entry) / entry * 100.0,
        "tp2_pct": abs(tp2 - entry) / entry * 100.0,
    }


def format_alert(info, fng_val, fng_lbl):
    labels = {
        "BULLISH": "🟢 سيناريو صعود ورقي (Spot / Long)",
        "BEARISH": "🔴 سيناريو هبوط ورقي (Futures Short / تخفيف)",
        "OVERBOUGHT": "🟠 تشبّع شرائي (مراقبة Short ورقي / حذر شراء)",
        "OVERSOLD": "🔵 تشبّع بيعي (مراقبة ارتداد ورقي Long)",
    }
    if info["side"] == "LONG":
        plan = (
            f"📝 <b>خطة التتبع الورقي (شراء Spot / Long):</b>\n"
            f"• دخول ورقي مرجعي: <code>{fmt_price(info['entry'])}</code>\n"
            f"• إبطال / وقف ورقي: <code>{fmt_price(info['sl'])}</code> (<b>-{info['risk_pct']:.1f}%</b>)\n"
            f"• هدف ورقي 1 (بيع جزئي): <code>{fmt_price(info['tp1'])}</code> (<b>+{info['tp1_pct']:.1f}%</b>)\n"
            f"• هدف ورقي 2 (بيع): <code>{fmt_price(info['tp2'])}</code> (<b>+{info['tp2_pct']:.1f}%</b>)\n"
        )
    else:
        plan = (
            f"📝 <b>خطة التتبع الورقي (بيع Futures Short):</b>\n"
            f"• دخول Short ورقي مرجعي: <code>{fmt_price(info['entry'])}</code>\n"
            f"• إبطال / وقف ورقي: <code>{fmt_price(info['sl'])}</code> (<b>+{info['risk_pct']:.1f}%</b>)\n"
            f"• هدف ورقي 1 (إغلاق جزئي): <code>{fmt_price(info['tp1'])}</code> (<b>-{info['tp1_pct']:.1f}%</b>)\n"
            f"• هدف ورقي 2 (إغلاق): <code>{fmt_price(info['tp2'])}</code> (<b>-{info['tp2_pct']:.1f}%</b>)\n"
        )

    return (
        f"<b>{labels[info['signal']]}</b>\n"
        f"العملة: <b>{info['symbol']}</b> | الفريم: <code>{TIMEFRAME}</code>\n"
        f"💵 السعر: <code>{fmt_price(info['price'])}</code> ({info['chg24']:+.2f}% يومياً)\n"
        f"💧 السيولة اليومية: <b>${info['qvol'] / 1e6:,.1f}M</b>\n\n"
        f"{plan}\n"
        f"📐 <b>مستويات الشارت (آخر 20 شمعة):</b>\n"
        f"• أقرب دعم: <code>{fmt_price(info['support'])}</code>\n"
        f"• أقرب مقاومة: <code>{fmt_price(info['resistance'])}</code>\n"
        f"• RSI (14): <b>{info['rsi']:.1f}</b> | الفوليوم: <b>{info['vol_ratio']:.2f}x</b>\n"
        f"• السبب: {info['reason']}\n"
        f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>\n\n"
        f"🔗 <a href=\"https://www.binance.com/en/trade/{info['base']}_USDT\">Binance</a> | "
        f"<a href=\"https://www.coinglass.com/currencies/{info['base']}\">CoinGlass</a>\n"
        f"⚠️ <i>سيناريو فني للمتابعة الورقية فقط — ليست توصية استثمارية.</i>"
    )


def main():
    fng_val, fng_lbl = get_fear_and_greed()
    pairs = get_top_usdt_pairs()
    signals = []
    for pair in pairs:
        res = analyze_coin(pair)
        if res:
            signals.append(res)
        time.sleep(0.12)
    signals.sort(key=lambda x: x["vol_ratio"], reverse=True)
    for info in signals[:MAX_ALERTS_PER_RUN]:
        send_telegram(format_alert(info, fng_val, fng_lbl))
        time.sleep(1.0)
    if IS_MANUAL:
        send_telegram(
            f"✅ <b>بوت Binance الفني v2 (مستويات ورقية كاملة) يعمل بنجاح!</b>\n"
            f"• الفريم: <b>{TIMEFRAME}</b>\n"
            f"• عملات مفحوصة: <b>{len(pairs)}</b>\n"
            f"• سيناريوهات مطابقة الآن: <b>{len(signals)}</b>\n"
            f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>"
        )


if __name__ == "__main__":
    main()
