
#!/usr/bin/env python3
"""
مراقب Binance العام v5 — نظام مراقبة شامل للسوق (Long + Short ورقي — تعليمي فقط)
- لا يطلب مفتاح Binance API، لا يتصل بمحفظة، ولا ينفّذ أي صفقات.
- يراقب أعلى عملات USDT سيولة على فريم 4h مع فلتر عام لحالة البيتكوين (BTCUSDT).
- يرصد فرصتين ورقيتين بفلترة صارمة:
  1) Spot / Long: RSI أقل من 30 قرب دعم أو شمعة انعكاس شرائي (مطرقة / ابتلاع شرائي) عند دعم.
  2) Futures Short ورقي: RSI أعلى من 70 قرب مقاومة أو شمعة رفض بيعي (شهاب ساقط / ابتلاع بيعي) عند مقاومة.
- يحسب محاكاة تعليمية لرافعة 20x معزولة (سعر التصفية التقريبي مع هامش صيانة تقريبي 0.5%).
- يحفظ حالة الصفقات الورقية في scanner_state.json لمنع التكرار (Anti-Spam) وإرسال تنبيهات لحظية عند تغيّر الحالة فقط.
- يجلب بيانات الفيوتشر (Funding + OI) من OKX ثم Bybit كبديل.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

# =============================================================================
# 1) إعدادات Telegram (من GitHub Secrets)
# =============================================================================
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
IS_MANUAL = os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch"

# =============================================================================
# 2) إعدادات الفحص والمؤشرات والفلترة
# =============================================================================
TIMEFRAME = "4h"
MIN_QUOTE_VOL_24H = 15_000_000    # الحد الأدنى للسيولة اليومية ($)
MAX_COINS_TO_SCAN = 50            # عدد العملات المفحوصة في كل دورة
MAX_NEW_ALERTS_PER_RUN = 4        # حد أقصى للتنبيهات الجديدة لتجنب الإغراق
RSI_OVERSOLD_THRESHOLD = 30.0     # شرط Long: RSI أقل من 30
RSI_OVERBOUGHT_THRESHOLD = 70.0   # شرط Short: RSI أعلى من 70
NEAR_LEVEL_PCT = 0.04             # ضمن 4% من أقرب دعم أو مقاومة (آخر 20 شمعة)
LEVERAGE = 20                     # محاكاة رافعة 20x معزولة (تعليمي فقط)
MAINTENANCE_MARGIN_RATE = 0.005   # هامش صيانة تقريبي 0.5% (يختلف حسب العملة وحجم المركز)
LIQ_WARN_RATIO = 0.90             # تنبيه عند الوصول إلى 90% من المسافة نحو التصفية
FUNDING_WARN_PCT = 0.08           # تحذير عند تمويل ≥ ±0.08%

STATE_FILE = Path(os.getenv("SCANNER_STATE_FILE", "scanner_state.json"))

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
SESSION.headers.update({"User-Agent": "BinancePaperScanner/5.0"})


# =============================================================================
# 3) أدوات مساعدة والتواصل مع Telegram
# =============================================================================
def send_telegram(text: str) -> None:
    if not TOKEN or not CHAT_ID:
        print(text)
        print("-" * 50)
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
    if r.status_code == 400:
        # احتياطي حتى لا تسقط أي رسالة بسبب تنسيق HTML
        r = SESSION.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={
                "chat_id": CHAT_ID,
                "text": text,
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


def pct_diff(target: float, entry: float) -> str:
    if entry <= 0:
        return "0.0%"
    return f"{((target - entry) / entry) * 100:+.1f}%"


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {"active": {}, "last_run": None}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("active"), dict):
            return data
    except Exception:
        pass
    return {"active": {}, "last_run": None}


def save_state(state: dict[str, Any]) -> None:
    state["last_run"] = datetime.now(timezone.utc).isoformat()
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


# =============================================================================
# 4) جلب بيانات السوق العامة والفيوتشر
# =============================================================================
def get_fear_and_greed() -> tuple[str, str]:
    try:
        r = SESSION.get(FNG_URL, timeout=10)
        r.raise_for_status()
        item = (r.json().get("data") or [{}])[0]
        return str(item.get("value", "?")), str(item.get("value_classification", "Unknown"))
    except Exception:
        return "?", "غير متاح"


def get_klines(symbol: str, interval: str = TIMEFRAME, limit: int = 120) -> list[list[Any]]:
    r = SESSION.get(
        f"{SPOT_BASE}/api/v3/klines",
        params={"symbol": symbol, "interval": interval, "limit": limit},
        timeout=15,
    )
    r.raise_for_status()
    return r.json()


def get_all_usdt_tickers() -> dict[str, dict[str, Any]]:
    r = SESSION.get(f"{SPOT_BASE}/api/v3/ticker/24hr", timeout=20)
    r.raise_for_status()
    result: dict[str, dict[str, Any]] = {}
    for item in r.json():
        sym = str(item.get("symbol") or "")
        if not sym.endswith("USDT") or sym in STABLE_EXCLUDE:
            continue
        if any(tag in sym for tag in ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")):
            continue
        price = to_float(item.get("lastPrice"))
        high24 = to_float(item.get("highPrice"))
        low24 = to_float(item.get("lowPrice"))
        # فلتر تلقائي لاستبعاد العملات المستقرة حول $1.00
        if 0.98 <= price <= 1.02 and price > 0 and ((high24 - low24) / price) < 0.008:
            continue
        result[sym] = {
            "symbol": sym,
            "price": price,
            "qvol": to_float(item.get("quoteVolume")),
            "chg24": to_float(item.get("priceChangePercent")),
        }
    return result


def get_futures_metrics(symbol: str) -> dict[str, Any]:
    """جلب Funding Rate و Open Interest ($) من OKX أولاً ثم Bybit كبديل."""
    base = symbol.replace("USDT", "")
    info: dict[str, Any] = {"source": None, "funding_pct": None, "oi_usd": None}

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


# =============================================================================
# 5) المؤشرات الفنية واكتشاف شموع الانعكاس وحساب التصفية
# =============================================================================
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
        trs.append(
            max(
                highs[i] - lows[i],
                abs(highs[i] - closes[i - 1]),
                abs(lows[i] - closes[i - 1]),
            )
        )
    if len(trs) < period:
        return sum(trs) / len(trs) if trs else 0.0
    return sum(trs[-period:]) / period


def detect_bullish_reversal(closed: list[list[Any]]) -> str | None:
    """كشف شمعة مطرقة (Hammer) أو ابتلاع شرائي (Bullish Engulfing)."""
    if len(closed) < 2:
        return None
    prev_o, prev_c = to_float(closed[-2][1]), to_float(closed[-2][4])
    o, h, l, c = (
        to_float(closed[-1][1]),
        to_float(closed[-1][2]),
        to_float(closed[-1][3]),
        to_float(closed[-1][4]),
    )
    body = abs(c - o)
    total_range = h - l
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)

    if total_range > 0 and body > 0 and lower_wick >= 2.0 * body and upper_wick <= 0.5 * body and c >= o:
        return "شمعة مطرقة شرائية (Hammer)"

    if prev_c < prev_o and c > o and c >= prev_o and o <= prev_c:
        return "شمعة ابتلاع شرائي (Bullish Engulfing)"

    return None


def detect_bearish_reversal(closed: list[list[Any]]) -> str | None:
    """كشف شمعة شهاب ساقط (Shooting Star) أو ابتلاع بيعي (Bearish Engulfing)."""
    if len(closed) < 2:
        return None
    prev_o, prev_c = to_float(closed[-2][1]), to_float(closed[-2][4])
    o, h, l, c = (
        to_float(closed[-1][1]),
        to_float(closed[-1][2]),
        to_float(closed[-1][3]),
        to_float(closed[-1][4]),
    )
    body = abs(c - o)
    total_range = h - l
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)

    if total_range > 0 and body > 0 and upper_wick >= 2.0 * body and lower_wick <= 0.5 * body and c <= o:
        return "شمعة رفض بيعي (Shooting Star)"

    if prev_c > prev_o and c < o and c <= prev_o and o >= prev_c:
        return "شمعة ابتلاع بيعي (Bearish Engulfing)"

    return None


def calc_isolated_liquidation(
    entry: float,
    direction: str,
    leverage: int = LEVERAGE,
    mmr: float = MAINTENANCE_MARGIN_RATE,
) -> float:
    """سعر التصفية التقريبي لمركز معزول (Long أو Short)."""
    imr = 1.0 / leverage
    if direction == "SHORT":
        return entry * (1.0 + imr - mmr)
    return max(entry * (1.0 - imr + mmr), 0.0)


def get_btc_regime() -> dict[str, Any]:
    """فلتر عام لحالة البيتكوين على فريم 4h يُحسب مرة واحدة لكل دورة."""
    try:
        klines = get_klines("BTCUSDT", TIMEFRAME, 120)
        closed = klines[:-1]
        closes = [to_float(k[4]) for k in closed]
        last = closes[-1]
        ema20 = calc_ema(closes[-60:], 20)
        ema50 = calc_ema(closes[-100:], 50)
        rsi = calc_rsi(closes, 14)

        if last > ema20 > ema50 and rsi >= 48:
            return {"status": "صاعد", "emoji": "🟢", "strong_bear": False, "price": last, "rsi": rsi}
        if last < ema20 < ema50 and rsi <= 42:
            return {"status": "هابط", "emoji": "🔴", "strong_bear": True, "price": last, "rsi": rsi}
        return {"status": "مستقر", "emoji": "🟡", "strong_bear": False, "price": last, "rsi": rsi}
    except Exception:
        return {"status": "غير متاح", "emoji": "⚪", "strong_bear": False, "price": 0.0, "rsi": 50.0}


# =============================================================================
# 6) قوالب رسائل Telegram (القالب العام + التنبيه اللحظي)
# =============================================================================
def format_instant_alert(
    symbol: str,
    direction: str,
    alert_title: str,
    price: float,
    reason: str,
    status_line: str,
) -> str:
    dir_txt = "Spot / Long" if direction == "LONG" else "Futures Short ورقي"
    return (
        f"🚨 <b>تنبيه لحظي - {symbol} ({dir_txt})</b>\n"
        f"<b>نوع التنبيه:</b> {alert_title}\n"
        f"<b>الفريم:</b> {TIMEFRAME} | <b>السعر الحالي:</b> {fmt_price(price)}\n"
        f"<b>السبب:</b> {reason}\n"
        f"<b>الحالة:</b> {status_line}\n\n"
        f"<i>⚠️ دراسة فنية للمتابعة الورقية فقط – ليست توصية استثمارية.</i>"
    )


def format_full_report(
    item: dict[str, Any],
    btc: dict[str, Any],
    fng_val: str,
    fng_lbl: str,
) -> str:
    direction = item["direction"]
    base = item["symbol"].replace("USDT", "")
    entry = item["entry"]
    sl = item["sl"]
    tp1 = item["tp1"]
    tp2 = item["tp2"]
    liq = item["liq_20x"]
    rr1 = item["rr1"]
    rr_icon = "✅" if rr1 >= 1.5 else "❌"

    liq_before_sl = (liq >= sl) if direction == "LONG" else (liq <= sl)
    liq_warn_txt = "نعم ⚠️ (التصفية قبل وقف الخسارة!)" if liq_before_sl else "لا (وقف الخسارة قبل التصفية)"
    edu_txt = (
        "خطرة جداً على 20x — يجب تقريب الوقف أو تقليل الرافعة/المتابعة سبوت"
        if liq_before_sl
        else "أكثر انضباطاً لكن تظل الرافعة 20x عالية المخاطر"
    )

    if direction == "LONG":
        plan_heading = "2. خطة التتبع الورقي - سبوت (Spot / Long):"
        liq_heading = f"3. محاكاة الرافعة {LEVERAGE}x معزول (Long Isolated):"
    else:
        plan_heading = "2. خطة التتبع الورقي - هبوط (Futures Short):"
        liq_heading = f"3. محاكاة الرافعة {LEVERAGE}x معزول (Short Isolated):"

    if item["funding_pct"] is not None:
        fr = item["funding_pct"]
        warn = " ⚠️ مرتفع" if abs(fr) >= FUNDING_WARN_PCT else ""
        funding_str = f"{fr:+.4f}%{warn}"
    else:
        funding_str = "غير متاح"

    oi_str = fmt_usd_compact(item["oi_usd"]) if item["oi_usd"] is not None else "غير متاح"
    fut_src = f" ({item['fut_source']})" if item["fut_source"] else ""

    btc_warn = "\n⚠️ <b>تحذير سوقي:</b> البيتكوين هابط حالياً — التعامل بحذر أعلى." if btc["strong_bear"] else ""
    binance_url = f"https://www.binance.com/en/trade/{base}_USDT"
    coinglass_url = f"https://www.coinglass.com/currencies/{base}"

    return (
        f"📊 <b>التقرير العام — {item['symbol']} ({'LONG' if direction == 'LONG' else 'SHORT'})</b>\n\n"
        f"<b>1. بيانات السوق العامة:</b>\n"
        f"• العملة: <b>{item['symbol']}</b> | الفريم: <b>{TIMEFRAME}</b>\n"
        f"• السعر الحالي: <b>{fmt_price(item['price'])}</b> | التغير اليومي: <b>{item['chg24']:+.2f}%</b>\n"
        f"• السيولة اليومية: {fmt_usd_compact(item['qvol'])}\n"
        f"• حالة البيتكوين العامة: {btc['emoji']} <b>{btc['status']}</b>"
        f"{btc_warn}\n\n"
        f"<b>{plan_heading}</b>\n"
        f"• الدخول المرجعي: <b>{fmt_price(entry)}</b>\n"
        f"• وقف الخسارة: {fmt_price(sl)} ({pct_diff(sl, entry)})\n"
        f"• الهدف 1 (جزئي): {fmt_price(tp1)} ({pct_diff(tp1, entry)})\n"
        f"• الهدف 2 (كلي): {fmt_price(tp2)} ({pct_diff(tp2, entry)})\n"
        f"• تقييم المخاطرة/العائد (TP1): <b>1:{rr1:.2f}</b> {rr_icon}\n\n"
        f"<b>{liq_heading}</b>\n"
        f"• الرافعة: <b>{LEVERAGE}x معزولة</b>\n"
        f"• سعر التصفية التقريبي: <b>{fmt_price(liq)}</b> ({pct_diff(liq, entry)})\n"
        f"• ⚠️ تنبيه: {liq_warn_txt}\n"
        f"• الخلاصة التعليمية: {edu_txt}\n\n"
        f"<b>4. مستويات الشارت والمؤشرات:</b>\n"
        f"• أقرب دعم: {fmt_price(item['support'])} | أقرب مقاومة: {fmt_price(item['resistance'])}\n"
        f"• RSI (14): <b>{item['rsi']:.1f}</b> | الفوليوم: <b>{item['vol_ratio']:.2f}x</b> من المتوسط\n"
        f"• سبب الإشارة: {item['reason']}\n\n"
        f"<b>5. بيانات الفيوتشر{fut_src}:</b>\n"
        f"• التمويل: <b>{funding_str}</b> | الفائدة المفتوحة: <b>{oi_str}</b>\n"
        f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>\n\n"
        f"<b>6. حالة التأكيد:</b>\n"
        f"• حالة الإشارة: {item['state_label']}\n"
        f"• شرط التفعيل: {item['trigger_condition']}\n\n"
        f"🔗 <a href='{binance_url}'>Binance</a> | <a href='{coinglass_url}'>CoinGlass</a>\n"
        f"<i>⚠️ دراسة فنية للمتابعة الورقية فقط – ليست توصية استثمارية.</i>"
    )


# =============================================================================
# 7) تحديث الصفقات الورقية النشطة (Long و Short)
# =============================================================================
def process_active_studies(
    active: dict[str, dict[str, Any]],
    tickers: dict[str, dict[str, Any]],
) -> int:
    updates_sent = 0
    to_remove: list[str] = []

    for sym, study in list(active.items()):
        t = tickers.get(sym)
        if not t:
            continue
        direction = study.get("direction", "LONG")
        live_price = t["price"]
        entry = to_float(study["entry"])
        sl = to_float(study["sl"])
        tp1 = to_float(study["tp1"])
        tp2 = to_float(study["tp2"])
        liq = to_float(study["liq_20x"])
        confirm_level = to_float(study.get("confirm_level", entry))
        status = study.get("status", "WATCHING")
        liq_alerted = bool(study.get("liq_alerted", False))

        sl_hit = (live_price <= sl) if direction == "LONG" else (live_price >= sl)
        tp2_hit = (live_price >= tp2) if direction == "LONG" else (live_price <= tp2)
        tp1_hit = (live_price >= tp1) if direction == "LONG" else (live_price <= tp1)

        if sl_hit:
            if status == "TP1_HIT":
                send_telegram(
                    format_instant_alert(
                        sym,
                        direction,
                        "🔴 خروج / وقف خسارة",
                        live_price,
                        f"وصل السعر إلى وقف الخسارة {fmt_price(sl)} بعد تحقيق الهدف الأول.",
                        "🔴 مغلقة (بعد TP1)",
                    )
                )
            else:
                send_telegram(
                    format_instant_alert(
                        sym,
                        direction,
                        "⚪ إبطال",
                        live_price,
                        f"كُسر وقف الخسارة {fmt_price(sl)} قبل تحقيق الهدف الأول — تُلغى الدراسة.",
                        "🔴 ملغاة",
                    )
                )
            updates_sent += 1
            to_remove.append(sym)
            continue

        if tp2_hit:
            send_telegram(
                format_instant_alert(
                    sym,
                    direction,
                    "🔵 تحقق الهدف 2 (إغلاق كلي)",
                    live_price,
                    f"وصل السعر إلى الهدف الثاني {fmt_price(tp2)} ({pct_diff(tp2, entry)} حركة سعرية).",
                    "🟢 مكتملة (TP2)",
                )
            )
            updates_sent += 1
            to_remove.append(sym)
            continue

        if tp1_hit and status != "TP1_HIT":
            study["status"] = "TP1_HIT"
            send_telegram(
                format_instant_alert(
                    sym,
                    direction,
                    "🔵 تحقق الهدف 1 (إغلاق جزئي)",
                    live_price,
                    f"وصل السعر إلى الهدف الأول {fmt_price(tp1)} ({pct_diff(tp1, entry)} حركة سعرية).",
                    "🟢 قيد المتابعة نحو الهدف 2",
                )
            )
            updates_sent += 1
            continue

        # اقتراب تصفية 20x معزول (90% من المسافة نحو سعر التصفية)
        if not liq_alerted:
            if direction == "LONG" and entry > liq:
                warn_price = entry - (entry - liq) * LIQ_WARN_RATIO
                near_liq = live_price <= warn_price
            elif direction == "SHORT" and liq > entry:
                warn_price = entry + (liq - entry) * LIQ_WARN_RATIO
                near_liq = live_price >= warn_price
            else:
                near_liq = False

            if near_liq:
                study["liq_alerted"] = True
                send_telegram(
                    format_instant_alert(
                        sym,
                        direction,
                        "🔴 اقتراب تصفية (20x)",
                        live_price,
                        f"وصل السعر إلى 90% من المسافة نحو سعر التصفية التقريبي ({fmt_price(liq)}).",
                        "🔴 خطر تصفية مرتفع (محاكاة 20x)",
                    )
                )
                updates_sent += 1

        # تأكيد دخول (إغلاق شمعة 4h فوق/تحت مستوى التأكيد + فوليوم أعلى من المتوسط)
        if status == "WATCHING":
            try:
                klines = get_klines(sym, TIMEFRAME, 30)
                closed = klines[:-1]
                last_close = to_float(closed[-1][4])
                vols = [to_float(k[7]) for k in closed]
                avg_vol20 = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else 0.0
                vol_ratio = (vols[-1] / avg_vol20) if avg_vol20 > 0 else 0.0
                confirmed = (
                    (last_close > confirm_level) if direction == "LONG" else (last_close < confirm_level)
                )
                if confirmed and vol_ratio > 1.0:
                    study["status"] = "CONFIRMED"
                    cmp_word = "فوق" if direction == "LONG" else "تحت"
                    send_telegram(
                        format_instant_alert(
                            sym,
                            direction,
                            "🟢 تأكيد دخول",
                            last_close,
                            f"أغلقت شمعة 4h {cmp_word} مستوى التأكيد {fmt_price(confirm_level)} بفوليوم {vol_ratio:.2f}x من المتوسط.",
                            "🟢 مؤكدة",
                        )
                    )
                    updates_sent += 1
            except Exception:
                pass
            time.sleep(0.1)

    for sym in to_remove:
        active.pop(sym, None)

    return updates_sent


# =============================================================================
# 8) فحص السوق لاكتشاف فرص ورقية جديدة (Long عند الدعم + Short عند المقاومة)
# =============================================================================
def scan_new_setup(pair: dict[str, Any]) -> dict[str, Any] | None:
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
    rsi14 = calc_rsi(closes, 14)
    atr14 = calc_atr(highs, lows, closes, 14)
    support = min(lows[-20:])
    resistance = max(highs[-20:])
    avg_vol20 = sum(vols[-21:-1]) / 20.0 if len(vols) >= 21 else 0.0
    vol_ratio = (vols[-1] / avg_vol20) if avg_vol20 > 0 else 0.0

    near_support = support > 0 and ((last_close - support) / support) <= NEAR_LEVEL_PCT
    near_resistance = resistance > 0 and ((resistance - last_close) / resistance) <= NEAR_LEVEL_PCT
    bull_candle = detect_bullish_reversal(closed)
    bear_candle = detect_bearish_reversal(closed)

    direction = None
    alert_kind = None
    reason = ""

    # 1) فرص Spot / Long عند الدعم
    if rsi14 < RSI_OVERSOLD_THRESHOLD and near_support:
        direction = "LONG"
        if bull_candle:
            alert_kind = "REVERSAL"
            reason = f"تشبّع بيعي (RSI {rsi14:.1f}) + {bull_candle} قرب دعم قوي"
        else:
            alert_kind = "WATCH"
            reason = f"RSI أقل من 30 ({rsi14:.1f}) + السعر قريب من دعم {fmt_price(support)}"
    elif bull_candle and near_support and rsi14 <= 38.0:
        direction = "LONG"
        alert_kind = "REVERSAL"
        reason = f"{bull_candle} قرب دعم {fmt_price(support)} مع RSI منخفض ({rsi14:.1f})"

    # 2) فرص Futures Short ورقية عند المقاومة (رفض شرائي / تشبّع شرائي)
    elif rsi14 > RSI_OVERBOUGHT_THRESHOLD and near_resistance:
        direction = "SHORT"
        if bear_candle:
            alert_kind = "REVERSAL"
            reason = f"تشبّع شرائي (RSI {rsi14:.1f}) + {bear_candle} قرب مقاومة قوية"
        else:
            alert_kind = "WATCH"
            reason = f"RSI أعلى من 70 ({rsi14:.1f}) + السعر قريب من مقاومة {fmt_price(resistance)}"
    elif bear_candle and near_resistance and rsi14 >= 62.0:
        direction = "SHORT"
        alert_kind = "REVERSAL"
        reason = f"{bear_candle} قرب مقاومة {fmt_price(resistance)} مع RSI مرتفع ({rsi14:.1f})"

    if not direction or not alert_kind:
        return None

    entry = last_close
    risk = max(atr14 * 1.2, entry * 0.025)

    if direction == "LONG":
        sl = max(min(support * 0.99, entry - risk), 0.0)
        if entry > 0 and (entry - sl) / entry > 0.15:
            sl = entry * 0.88
        actual_risk = max(entry - sl, entry * 0.02)
        tp1 = entry + actual_risk * 1.5
        tp2 = entry + actual_risk * 2.5
        rr1 = (tp1 - entry) / actual_risk if actual_risk > 0 else 0.0
        confirm_level = max(highs[-1], entry * 1.005)
        trigger_condition = f"إغلاق شمعة 4h فوق {fmt_price(confirm_level)} مع فوليوم أعلى من المتوسط"
    else:
        sl = max(resistance * 1.01, entry + risk)
        if entry > 0 and (sl - entry) / entry > 0.15:
            sl = entry * 1.12
        actual_risk = max(sl - entry, entry * 0.02)
        tp1 = max(entry - actual_risk * 1.5, 0.0)
        tp2 = max(entry - actual_risk * 2.5, 0.0)
        rr1 = (entry - tp1) / actual_risk if actual_risk > 0 else 0.0
        confirm_level = min(lows[-1], entry * 0.995)
        trigger_condition = f"إغلاق شمعة 4h تحت {fmt_price(confirm_level)} مع فوليوم أعلى من المتوسط"

    liq_20x = calc_isolated_liquidation(entry, direction, LEVERAGE, MAINTENANCE_MARGIN_RATE)
    fut = get_futures_metrics(sym)

    return {
        "symbol": sym,
        "direction": direction,
        "price": pair["price"],
        "qvol": pair["qvol"],
        "chg24": pair["chg24"],
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "rr1": rr1,
        "liq_20x": liq_20x,
        "confirm_level": confirm_level,
        "support": support,
        "resistance": resistance,
        "rsi": rsi14,
        "vol_ratio": vol_ratio,
        "reason": reason,
        "alert_kind": alert_kind,
        "state_label": "🟡 مراقبة",
        "trigger_condition": trigger_condition,
        "fut_source": fut["source"],
        "funding_pct": fut["funding_pct"],
        "oi_usd": fut["oi_usd"],
    }


def main() -> None:
    state = load_state()
    active: dict[str, dict[str, Any]] = state["active"]

    fng_val, fng_lbl = get_fear_and_greed()
    btc = get_btc_regime()
    tickers = get_all_usdt_tickers()

    # 1) متابعة الصفقات الورقية النشطة وإرسال التنبيهات اللحظية عند تغير الحالة فقط
    updates_sent = process_active_studies(active, tickers)

    # 2) فحص أعلى العملات سيولة للفرص الجديدة (Long و Short)
    max_new = 2 if btc["strong_bear"] else MAX_NEW_ALERTS_PER_RUN
    candidates = [t for t in tickers.values() if t["qvol"] >= MIN_QUOTE_VOL_24H]
    candidates.sort(key=lambda x: x["qvol"], reverse=True)
    candidates = candidates[:MAX_COINS_TO_SCAN]

    new_sent = 0
    for p in candidates:
        sym = p["symbol"]
        if sym in active:
            continue
        setup = scan_new_setup(p)
        if not setup:
            time.sleep(0.12)
            continue

        active[sym] = {
            "direction": setup["direction"],
            "entry": setup["entry"],
            "sl": setup["sl"],
            "tp1": setup["tp1"],
            "tp2": setup["tp2"],
            "liq_20x": setup["liq_20x"],
            "confirm_level": setup["confirm_level"],
            "status": "WATCHING",
            "liq_alerted": False,
            "opened_at": datetime.now(timezone.utc).isoformat(),
        }

        if setup["alert_kind"] == "REVERSAL":
            title = "🟡 شمعة انعكاس شرائي" if setup["direction"] == "LONG" else "🟡 شمعة رفض بيعي (مقاومة)"
            send_telegram(
                format_instant_alert(
                    sym,
                    setup["direction"],
                    title,
                    setup["price"],
                    setup["reason"],
                    "🟡 مراقبة (بانتظار التأكيد)",
                )
            )
            time.sleep(0.4)

        send_telegram(format_full_report(setup, btc, fng_val, fng_lbl))
        new_sent += 1
        time.sleep(0.5)

        if new_sent >= max_new:
            break

    save_state(state)

    if IS_MANUAL:
        send_telegram(
            f"✅ <b>بوت Binance العام v5 (Long + Short + 20x + Anti-Spam) يعمل بنجاح!</b>\n"
            f"• حالة البيتكوين: {btc['emoji']} <b>{btc['status']}</b>\n"
            f"• عملات مفحوصة: <b>{len(candidates)}</b>\n"
            f"• تنبيهات جديدة: <b>{new_sent}</b> | تحديثات لحظية: <b>{updates_sent}</b>\n"
            f"• صفقات ورقية نشطة بالمراقبة: <b>{len(active)}</b>\n"
            f"• الخوف والطمع: <b>{fng_val}/100 ({fng_lbl})</b>"
        )


if __name__ == "__main__":
    main()
