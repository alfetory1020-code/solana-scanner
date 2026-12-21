import os
import time
import requests

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

TIMEFRAME = "4h"
MIN_QUOTE_VOL_24H = 25_000_000
MAX_COINS_TO_SCAN = 40
VOL_SPIKE_MULTIPLIER = 1.6
MAX_FUNDING_RATE_ABS = 0.001
MAX_ALERTS_PER_RUN = 6

STABLE_EXCLUDE = {
    "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT", "DAIUSDT",
    "EURUSDT", "USD1USDT", "XUSDUSDT", "USDEUSDT", "RLUSDUSDT",
    "WBTCUSDT", "BUSDUSDT", "PAXGUSDT",
}

SPOT_BASE = "https://data-api.binance.vision"

FUTURES_BASE = "https://fapi.binance.com"
FNG_URL = "https://api.alternative.me/fng/?limit=1"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BinancePaperScanner/1.0"})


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
            out.append({"symbol": sym, "price": to_float(item.get("lastPrice")), "qvol": qvol, "chg24": to_float(item.get("priceChangePercent"))})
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


def get_futures(symbol):
    info = {"funding_pct": None, "oi": None}
    try:
        pr = SESSION.get(f"{FUTURES_BASE}/fapi/v1/premiumIndex", params={"symbol": symbol}, timeout=10)
        if pr.status_code == 200 and pr.json().get("lastFundingRate") is not None:
            info["funding_pct"] = to_float(pr.json()["lastFundingRate"]) * 100
    except Exception:
        pass
    try:
        oi_r = SESSION.get(f"{FUTURES_BASE}/fapi/v1/openInterest", params={"symbol": symbol}, timeout=10)
        if oi_r.status_code == 200 and oi_r.json().get("openInterest") is not None:
            info["oi"] = to_float(oi_r.json()["openInterest"])
    except Exception:
        pass
    return info


def analyze_coin(pair):
    sym = pair["symbol"]
    try:
        kl = SESSION.get(f"{SPOT_BASE}/api/v3/klines", params={"symbol": sym, "interval": TIMEFRAME, "limit": 120}, timeout=15)
        kl.raise_for_status()
        klines = kl.json()
    except Exception:
        return None
    if len(klines) < 60:
        return None
    closed = klines[:-1]
    closes = [to_float(k[4]) for k in closed]
    vols = [to_float(k[7]) for k in closed]
    last_close = closes[-1]
    ema20 = calc_ema(closes[-60:], 20)
    ema50 = calc_ema(closes[-100:], 50)
    rsi = calc_rsi(closes, 14)
    avg_vol = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else 0.0
    vol_ratio = (vols[-1] / avg_vol) if avg_vol > 0 else 0.0

    sig, reason = None, ""
    if last_close > ema20 > ema50 and 42 <= rsi <= 68 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        sig, reason = "BULLISH", "اتجاه صاعد فوق EMA20/50 + زخم صحي + قفزة حجم تداول"
    elif last_close < ema20 < ema50 and 32 <= rsi <= 58 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        sig, reason = "BEARISH", "اتجاه هابط تحت EMA20/50 + ضغط بيع + قفزة حجم تداول"
    elif rsi >= 74 and vol_ratio >= 1.5:
        sig, reason = "OVERBOUGHT", "تشبّع شرائي مرتفع (احتمال جني أرباح/تصحيح)"
    elif rsi <= 26 and vol_ratio >= 1.5:
        sig, reason = "OVERSOLD", "تشبّع بيعي حاد (احتمال ارتداد فني للمراقبة)"
    if not sig:
        return None

    fut = get_futures(sym)
    fr_note = "Spot فقط"
    if fut["funding_pct"] is not None:
        warn = " ⚠️ مرتفع" if abs(fut["funding_pct"]) >= (MAX_FUNDING_RATE_ABS * 100) else ""
        fr_note = f"{fut['funding_pct']:+.4f}%{warn}"

    return {
        "symbol": sym, "base": sym.replace("USDT", ""), "price": last_close,
        "qvol": pair["qvol"], "chg24": pair["chg24"], "ema20": ema20, "ema50": ema50,
        "rsi": rsi, "vol_ratio": vol_ratio, "signal": sig, "reason": reason,
        "funding_note": fr_note, "oi": fut["oi"],
    }


def format_alert(info, fng_val, fng_lbl):
    labels = {
        "BULLISH": "🟢 إشارة صعود محتملة (مراقبة شراء ورقي)",
        "BEARISH": "🔴 إشارة هبوط محتملة (مراقبة بيع/حذر ورقي)",
        "OVERBOUGHT": "🟠 تنبيه تشبّع شرائي (حذر من تصحيح)",
        "OVERSOLD": "🔵 تنبيه تشبّع بيعي (مراقبة ارتداد ورقي)",
    }
    oi_line = f"{info['oi']:,.0f} {info['base']}" if info["oi"] is not None else "غير متاح"
    return (
        f"<b>{labels[info['signal']]}</b>\n"
        f"العملة: <b>{info['symbol']}</b> | الفريم: <code>{TIMEFRAME}</code>\n"
        f"💵 السعر: <code>${info['price']:,.6g}</code> ({info['chg24']:+.2f}% يومياً)\n"
        f"💧 السيولة اليومية: <b>${info['qvol'] / 1e6:,.1f}M</b>\n\n"
        f"📊 <b>المؤشرات الفنية:</b>\n"
        f"• RSI (14): <b>{info['rsi']:.1f}</b>\n"
        f"• EMA 20: <code>${info['ema20']:,.6g}</code> | EMA 50: <code>${info['ema50']:,.6g}</code>\n"
        f"• حجم آخر شمعة: <b>{info['vol_ratio']:.2f}x</b> من المتوسط\n"
        f"• السبب: {info['reason']}\n\n"
        f"🏦 <b>Futures والمناخ العام:</b>\n"
        f"• التمويل (Funding): <b>{info['funding_note']}</b>\n"
        f"• الفائدة المفتوحة (OI): <b>{oi_line}</b>\n"
        f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>\n\n"
        f"🔗 <a href=\"https://www.binance.com/en/trade/{info['base']}_USDT\">Binance</a> | "
        f"<a href=\"https://www.coinglass.com/currencies/{info['base']}\">CoinGlass</a>\n"
        f"⚠️ <i>للمراقبة الورقية فقط — ليست توصية استثمارية.</i>"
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
            f"✅ <b>بوت Binance الفني يعمل بنجاح!</b>\n"
            f"• الفريم: <b>{TIMEFRAME}</b>\n"
            f"• عملات مفحوصة: <b>{len(pairs)}</b>\n"
            f"• إشارات مطابقة الآن: <b>{len(signals)}</b>\n"
            f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>"
        )


if __name__ == "__main__":
    main()
