```python
#!/usr/bin/env python3
"""
مراقب Binance الفني v3 — للقراءة والمراقبة الورقية فقط:
- أسعار وشموع ومؤشرات (RSI / EMA / ATR / دعم ومقاومة) من data-api.binance.vision
- مستويات ورقية مقترحة للمتابعة (Spot/Long و Futures Short)
- بيانات الفيوتشر (Funding Rate + Open Interest بالدولار) من OKX كخيار أول ثم Bybit كبديل
- فلتر تلقائي لمنع العملات المستقرة (~$1.00)
- لا يطلب مفاتيح API، لا يتصل بمحفظة، ولا ينفّذ أي صفقات.
"""

from __future__ import annotations

import os
import time
from typing import Any

import requests

# =============================================================================
# 1) إعدادات Telegram (من GitHub Secrets)
# =============================================================================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

# =============================================================================
# 2) إعدادات الفحص والمؤشرات
# =============================================================================
TIMEFRAME = "4h"
MIN_QUOTE_VOL_24H = 10_000_000
MAX_COINS_TO_SCAN = 40
VOL_SPIKE_MULTIPLIER = 1.6
FUNDING_WARN_PCT = 0.08  # تحذير عند تمويل ≥ ±0.08%
MAX_ALERTS_PER_RUN = 6

STABLE_EXCLUDE = {
    "USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT", "DAIUSDT",
    "EURUSDT", "USD1USDT", "XUSDUSDT", "USDEUSDT", "RLUSDUSDT",
    "WBTCUSDT", "BUSDUSDT", "PAXGUSDT", "BFUSDUSDT", "PYUSDUSDT",
    "USDSUSDT", "FRAXUSDT", "USDGUSDT", "UUSDT", "XAUTUSDT",
}

SPOT_BASE = "https://data-api.binance.vision"
OKX_BASE = "https://www.okx.com"
BYBIT_BASE = "https://api.bybit.com"
FNG_URL = "https://api.alternative.me/fng/?limit=1"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "BinancePaperScanner/3.0"})


def send_telegram(text: str) -> None:
    if not TOKEN or not CHAT_ID:
        print(text)
        print("-" * 40)
        return
    r = SESSION.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=15,
    )
    r.raise_for_status()


def to_float(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def fmt_price(p: float) -> str:
    if p >= 100:
        return f"${p:,.2f}"
    if p >= 1:
        return f"${p:,.4f}"
    if p >= 0.01:
        return f"${p:,.5f}"
    return f"${p:,.6f}".rstrip("0").rstrip(".")


def fmt_usd_compact(v: float) -> str:
    if v >= 1_000_000_000:
        return f"${v / 1_000_000_000:.2f}B"
    if v >= 1_000_000:
        return f"${v / 1_000_000:.1f}M"
    if v >= 1_000:
        return f"${v / 1_000:.0f}K"
    return f"${v:,.0f}"


def get_fear_and_greed() -> tuple[str, str]:
    try:
        r = SESSION.get(FNG_URL, timeout=10)
        r.raise_for_status()
        item = (r.json().get("data") or [{}])[0]
        return str(item.get("value", "?")), str(item.get("value_classification", "Unknown"))
    except Exception:
        return "?", "غير متاح"


def get_top_usdt_pairs() -> list[dict[str, Any]]:
    r = SESSION.get(f"{SPOT_BASE}/api/v3/ticker/24hr", timeout=20)
    r.raise_for_status()
    data = r.json()
    filtered = []
    for item in data:
        sym = str(item.get("symbol") or "")
        if not sym.endswith("USDT") or sym in STABLE_EXCLUDE:
            continue
        if any(tag in sym for tag in ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")):
            continue
        price = to_float(item.get("lastPrice"))
        high24 = to_float(item.get("highPrice"))
        low24 = to_float(item.get("lowPrice"))
        # فلتر إضافي لتجاهل أي عملة مستقرة حول $1.00
        if 0.98 <= price <= 1.02 and price > 0 and ((high24 - low24) / price) < 0.008:
            continue
        qvol = to_float(item.get("quoteVolume"))
        if qvol < MIN_QUOTE_VOL_24H:
            continue
        filtered.append({
            "symbol": sym,
            "price": price,
            "qvol": qvol,
            "chg24": to_float(item.get("priceChangePercent")),
        })
    filtered.sort(key=lambda x: x["qvol"], reverse=True)
    return filtered[:MAX_COINS_TO_SCAN]


def get_klines(symbol: str, interval: str = TIMEFRAME, limit: int = 120) -> list[list[Any]]:
    r = SESSION.get(
        f"{SPOT_BASE}/api/v3/klines",
        params={"symbol": symbol, "interval": interval, "limit": limit},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def get_futures_metrics(symbol: str) -> dict[str, Any]:
    """جلب Funding Rate و Open Interest ($) من OKX كخيار أول ثم Bybit كبديل."""
    base = symbol.replace("USDT", "")
    info: dict[str, Any] = {"source": None, "funding_pct": None, "oi_usd": None}

    # 1) OKX Public API v5 (لا يحتاج مفتاح)
    inst_id = f"{base}-USDT-SWAP"
    try:
        fr_r = SESSION.get(
            f"{OKX_BASE}/api/v5/public/funding-rate",
            params={"instId": inst_id},
            timeout=10,
        )
        if fr_r.status_code == 200:
            rows = fr_r.json().get("data") or []
            if rows and rows[0].get("fundingRate") is not None:
                info["funding_pct"] = to_float(rows[0]["fundingRate"]) * 100
                info["source"] = "OKX"
    except Exception:
        pass

    try:
        oi_r = SESSION.get(
            f"{OKX_BASE}/api/v5/public/open-interest",
            params={"instType": "SWAP", "instId": inst_id},
            timeout=10,
        )
        if oi_r.status_code == 200:
            rows = oi_r.json().get("data") or []
            if rows and rows[0].get("oiUsd") is not None:
                info["oi_usd"] = to_float(rows[0]["oiUsd"])
                info["source"] = info["source"] or "OKX"
    except Exception:
        pass

    if info["funding_pct"] is not None or info["oi_usd"] is not None:
        return info

    # 2) Bybit Public API v5 (بديل تلقائي إن لم توجد العملة في OKX)
    try:
        br = SESSION.get(
            f"{BYBIT_BASE}/v5/market/tickers",
            params={"category": "linear", "symbol": symbol},
            timeout=10,
        )
        if br.status_code == 200:
            rows = (br.json().get("result") or {}).get("list") or []
            if rows:
                row = rows[0]
                if row.get("fundingRate") not in (None, ""):
                    info["funding_pct"] = to_float(row["fundingRate"]) * 100
                    info["source"] = "Bybit"
                if row.get("openInterestValue") not in (None, ""):
                    info["oi_usd"] = to_float(row["openInterestValue"])
                    info["source"] = info["source"] or "Bybit"
    except Exception:
        pass

    return info


def calc_ema(values: list[float], period: int) -> float:
    k = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def calc_rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, period + 1):
        diff = closes[i] - closes[i - 1]
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    for i in range(period + 1, len(closes)):
        diff = closes[i] - closes[i - 1]
        avg_gain = (avg_gain * (period - 1) + max(diff, 0.0)) / period
        avg_loss = (avg_loss * (period - 1) + max(-diff, 0.0)) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))


def calc_atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> float:
    trs = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    if len(trs) < period:
        return sum(trs) / len(trs) if trs else 0.0
    return sum(trs[-period:]) / period


def analyze_coin(pair: dict[str, Any]) -> dict[str, Any] | None:
    sym = pair["symbol"]
    try:
        klines = get_klines(sym, TIMEFRAME, 120)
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
    rsi14 = calc_rsi(closes, 14)
    atr14 = calc_atr(highs, lows, closes, 14)

    support = min(lows[-20:])
    resistance = max(highs[-20:])

    avg_vol20 = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else 0.0
    vol_ratio = (vols[-1] / avg_vol20) if avg_vol20 > 0 else 0.0

    signal_type = None
    reason = ""

    if last_close > ema20 > ema50 and 42 <= rsi14 <= 68 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        signal_type = "BULLISH"
        reason = "اتجاه صاعد فوق EMA20/50 + زخم صحي + قفزة فوليوم"
    elif last_close < ema20 < ema50 and 32 <= rsi14 <= 58 and vol_ratio >= VOL_SPIKE_MULTIPLIER:
        signal_type = "BEARISH"
        reason = "اتجاه هابط تحت EMA20/50 + ضغط بيع + قفزة فوليوم"
    elif rsi14 >= 74 and vol_ratio >= 1.5:
        signal_type = "OVERBOUGHT"
        reason = "تشبّع شرائي متطرف (مراقبة تصحيح هابط)"
    elif rsi14 <= 26 and vol_ratio >= 1.5:
        signal_type = "OVERSOLD"
        reason = "تشبّع بيعي حاد (مراقبة ارتداد فني)"

    if not signal_type:
        return None

    # حساب المستويات الورقية عبر ATR
    risk = max(atr14 * 1.2, last_close * 0.025)
    if signal_type in ("BULLISH", "OVERSOLD"):
        plan_dir = "LONG"
        sl = max(last_close - risk, 0.0)
        tp1 = last_close + risk * 1.5
        tp2 = last_close + risk * 2.5
    else:
        plan_dir = "SHORT"
        sl = last_close + risk
        tp1 = max(last_close - risk * 1.5, 0.0)
        tp2 = max(last_close - risk * 2.5, 0.0)

    fut = get_futures_metrics(sym)

    return {
        "symbol": sym,
        "base": sym.replace("USDT", ""),
        "price": last_close,
        "qvol": pair["qvol"],
        "chg24": pair["chg24"],
        "ema20": ema20,
        "ema50": ema50,
        "rsi": rsi14,
        "vol_ratio": vol_ratio,
        "support": support,
        "resistance": resistance,
        "signal": signal_type,
        "reason": reason,
        "plan_dir": plan_dir,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "fut_source": fut["source"],
        "funding_pct": fut["funding_pct"],
        "oi_usd": fut["oi_usd"],
    }


def pct_diff(target: float, entry: float) -> str:
    if entry <= 0:
        return "0.0%"
    return f"{((target - entry) / entry) * 100:+.1f}%"


def format_alert(info: dict[str, Any], fng_val: str, fng_lbl: str) -> str:
    labels = {
        "BULLISH": "🟢 إشارة صعود (مراقبة Spot / Long ورقي)",
        "BEARISH": "🔴 إشارة هبوط (مراقبة Short ورقي / حذر شراء)",
        "OVERBOUGHT": "🟠 تشبع شرائي (مراقبة Short ورقي / حذر شراء)",
        "OVERSOLD": "🔵 تشبع بيعي (مراقبة ارتداد Spot / Long ورقي)",
    }
    title = labels.get(info["signal"], "📊 تنبيه فني")

    if info["plan_dir"] == "LONG":
        plan_header = "📝 <b>خطة التتبع الورقي (Spot / Long شراء):</b>"
        entry_line = f"• دخول مرجعي ورقي: {fmt_price(info['price'])}"
    else:
        plan_header = "📝 <b>خطة التتبع الورقي (Futures Short بيع):</b>"
        entry_line = f"• دخول Short ورقي مرجعي: {fmt_price(info['price'])}"

    # تنسيق بيانات الفيوتشر (Funding / OI)
    if info["funding_pct"] is not None:
        fr = info["funding_pct"]
        warn = " ⚠️ مرتفع" if abs(fr) >= FUNDING_WARN_PCT else ""
        funding_str = f"{fr:+.4f}%{warn}"
    else:
        funding_str = "غير متاح"

    oi_str = fmt_usd_compact(info["oi_usd"]) if info["oi_usd"] is not None else "غير متاح"
    fut_src = f" ({info['fut_source']})" if info["fut_source"] else ""

    binance_url = f"https://www.binance.com/en/trade/{info['base']}_USDT"
    coinglass_url = f"https://www.coinglass.com/currencies/{info['base']}"

    return (
        f"<b>{title}</b>\n"
        f"العملة: <b>{info['symbol']}</b> | الفريم: <b>{TIMEFRAME}</b>\n"
        f"💵 السعر: <b>{fmt_price(info['price'])}</b> ({info['chg24']:+.2f}% يومياً)\n"
        f"💧 السيولة اليومية: {fmt_usd_compact(info['qvol'])}\n\n"
        f"{plan_header}\n"
        f"{entry_line}\n"
        f"• إبطال / وقف ورقي: {fmt_price(info['sl'])} ({pct_diff(info['sl'], info['price'])})\n"
        f"• هدف ورقي 1 (إغلاق جزئي): {fmt_price(info['tp1'])} ({pct_diff(info['tp1'], info['price'])})\n"
        f"• هدف ورقي 2 (إغلاق): {fmt_price(info['tp2'])} ({pct_diff(info['tp2'], info['price'])})\n\n"
        f"📐 <b>مستويات الشارت (آخر 20 شمعة):</b>\n"
        f"• أقرب دعم: {fmt_price(info['support'])}\n"
        f"• أقرب مقاومة: {fmt_price(info['resistance'])}\n"
        f"• RSI (14): <b>{info['rsi']:.1f}</b> | الفوليوم: <b>{info['vol_ratio']:.2f}x</b>\n"
        f"• السبب: {info['reason']}\n\n"
        f"🏛 <b>بيانات الفيوتشر{fut_src}:</b>\n"
        f"• التمويل (Funding): <b>{funding_str}</b>\n"
        f"• الفائدة المفتوحة (OI): <b>{oi_str}</b>\n"
        f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>\n\n"
        f"🔗 <a href='{binance_url}'>Binance</a> | <a href='{coinglass_url}'>CoinGlass</a>\n"
        f"<i>⚠️ سيناريو فني للمتابعة الورقية فقط — ليست توصية استثمارية.</i>"
    )


def main() -> None:
    fng_val, fng_lbl = get_fear_and_greed()
    pairs = get_top_usdt_pairs()

    alerts: list[dict[str, Any]] = []
    for p in pairs:
        res = analyze_coin(p)
        if res:
            alerts.append(res)
        time.sleep(0.15)

    for info in alerts[:MAX_ALERTS_PER_RUN]:
        send_telegram(format_alert(info, fng_val, fng_lbl))
        time.sleep(0.5)

    if IS_MANUAL:
        send_telegram(
            f"✅ <b>بوت Binance الفني v3 (مستويات ورقية + Funding/OI) يعمل بنجاح!</b>\n"
            f"• الفريم: <b>{TIMEFRAME}</b>\n"
            f"• عملات مفحوصة: <b>{len(pairs)}</b>\n"
            f"• سيناريوهات مطابقة الآن: <b>{len(alerts)}</b>\n"
            f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>"
        )


if __name__ == "__main__":
    main()
```
