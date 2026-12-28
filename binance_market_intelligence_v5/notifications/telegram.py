import html
import json
import math
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Optional


DISCLAIMER = "⚠️ <i>متابعة ورقية فقط — لا يتم تنفيذ صفقات حقيقية.</i>"
LINE = "━━━━━━━━━━━━━━━━━━━━"
SPOT_API = "https://data-api.binance.vision"


def _has_val(val: Any) -> bool:
    if val is None or val == "":
        return False
    try:
        float(val)
        return True
    except (TypeError, ValueError):
        return str(val).strip() not in {"", "غير متاح", "None", "nan"}


def _esc(val: Any, limit: int = 700) -> str:
    """رمز مثل < أو & في النص الحر يجعل Telegram يرفض الرسالة كلها."""
    text = str(val)
    if len(text) > limit:
        text = text[:limit] + "…"
    return html.escape(text, quote=False)


def _fmt_num(val: Any, decimals: int = 6, suffix: str = "") -> str:
    if not _has_val(val):
        return "غير متاح"
    try:
        num = float(val)
        # العملات الرخيصة (مثل PEPE): أظهر 4 أرقام معنوية
        if decimals == 6 and 0 < abs(num) < 0.01:
            decimals = 3 - math.floor(math.log10(abs(num)))
        return f"{num:.{decimals}f}{suffix}"
    except (TypeError, ValueError):
        return _esc(val)


def _fmt_pct(val: Any, decimals: int = 2) -> str:
    if not _has_val(val):
        return "غير متاح"
    num = float(val)
    sign = "+" if num > 0 else ""
    return f"{sign}{num:.{decimals}f}%"


def _fmt_r(val: Any) -> str:
    if not _has_val(val):
        return "غير متاح"
    num = float(val)
    sign = "+" if num > 0 else ""
    return f"{sign}{num:.2f}R"


def _fmt_price(val: Any) -> str:
    if not _has_val(val):
        return "غير متاح"
    num = float(val)
    if num >= 100:
        return f"${num:,.2f}"
    if num >= 1:
        return f"${num:,.4f}"
    return f"${_fmt_num(num)}"


def _fmt_usd(val: Any) -> str:
    if not _has_val(val):
        return "غير متاح"
    num = float(val)
    if num >= 1e9:
        return f"${num / 1e9:.2f}B"
    if num >= 1e6:
        return f"${num / 1e6:.1f}M"
    return f"${num:,.0f}"


def _market_badge(market_type: str) -> str:
    m = str(market_type or "SPOT").upper()
    return "🪙 <b>SPOT</b>" if m == "SPOT" else "⚡ <b>FUTURES</b>"


# =========================================================
# بيانات إضافية للرسالة (للعرض فقط). أي فشل لا يمنع الإرسال
# =========================================================
def _get_json(url: str) -> Any:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "BMI/5.2"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"Extra data error: {type(exc).__name__}")
        return None


def _ticker(symbol: str) -> dict:
    data = _get_json(f"{SPOT_API}/api/v3/ticker/24hr?symbol={symbol}")
    try:
        return {
            "price": float(data["lastPrice"]),
            "change": float(data["priceChangePercent"]),
            "volume": float(data["quoteVolume"]),
        }
    except (TypeError, KeyError, ValueError):
        return {}


def _levels(symbol: str) -> tuple:
    """أقرب دعم ومقاومة من آخر 30 شمعة ساعة مغلقة."""
    data = _get_json(f"{SPOT_API}/api/v3/klines?symbol={symbol}&interval=1h&limit=31")
    try:
        closed = data[:-1]
        return min(float(k[3]) for k in closed), max(float(k[2]) for k in closed)
    except (TypeError, ValueError, IndexError):
        return None, None


def _derivatives(symbol: str) -> dict:
    """التمويل والعقود المفتوحة من OKX، ثم Bybit كبديل."""
    inst = f"{symbol.removesuffix('USDT')}-USDT-SWAP"
    out: dict = {}
    data = _get_json(f"https://www.okx.com/api/v5/public/funding-rate?instId={inst}")
    try:
        out["funding"] = float(data["data"][0]["fundingRate"]) * 100
        out["source"] = "OKX"
    except (TypeError, KeyError, IndexError, ValueError):
        pass
    data = _get_json(f"https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId={inst}")
    try:
        out["oi"] = float(data["data"][0]["oiUsd"])
        out["source"] = "OKX"
    except (TypeError, KeyError, IndexError, ValueError):
        pass
    if out:
        return out
    data = _get_json(f"https://api.bybit.com/v5/market/tickers?category=linear&symbol={symbol}")
    try:
        row = data["result"]["list"][0]
        return {
            "funding": float(row["fundingRate"]) * 100,
            "oi": float(row["openInterestValue"]),
            "source": "Bybit",
        }
    except (TypeError, KeyError, IndexError, ValueError):
        return {}


def _fear_greed() -> str:
    data = _get_json("https://api.alternative.me/fng/?limit=1")
    try:
        item = data["data"][0]
        return f"{item['value']}/100 ({item['value_classification']})"
    except (TypeError, KeyError, IndexError):
        return "غير متاح"


def format_new_opportunity(sig: dict[str, Any]) -> str:
    market = str(sig.get("market_type", "SPOT")).upper()
    symbol = str(sig.get("symbol", "")).upper()
    direction = str(sig.get("direction", "LONG")).upper()
    is_short = direction == "SHORT"
    ind = sig.get("indicators") or {}
    dist = sig.get("distances") or {}

    ticker = _ticker(symbol)
    support, resistance = ind.get("support"), ind.get("resistance")
    if not _has_val(support) or not _has_val(resistance):
        support, resistance = _levels(symbol)

    lines = [
        f"📊 <b>التقرير العام — {_esc(symbol)} ({_esc(direction)})</b>",
        f"{_market_badge(market)} | الحالة: <b>{_esc(sig.get('status', 'WATCHING'))}</b> | التقييم: <b>{sig.get('score', 'غير متاح')}/100</b>",
        "",
        "<b>1. بيانات السوق العامة:</b>",
        f"• الأطر: <code>4H + 1H</code>",
        f"• السعر الحالي: <b>{_fmt_price(ticker.get('price'))}</b> | التغير اليومي: <b>{_fmt_pct(ticker.get('change'))}</b>",
        f"• السيولة اليومية: {_fmt_usd(ticker.get('volume'))}",
        f"• حالة البيتكوين: <code>{_esc(sig.get('btc_state', 'غير متاح'))}</code>",
        "",
        "<b>2. خطة التتبع الورقي:</b>",
    ]
    for label, key, pct_key in (
        ("الدخول", "entry_price", None),
        ("وقف الخسارة", "stop_loss", "sl_pct"),
        ("الهدف 1 (جزئي)", "tp1", "tp1_pct"),
        ("الهدف 2 (كلي)", "tp2", "tp2_pct"),
    ):
        if _has_val(sig.get(key)):
            text = f"• {label}: <b>{_fmt_price(sig.get(key))}</b>"
            if pct_key and _has_val(dist.get(pct_key)):
                text += f" ({_fmt_pct(dist.get(pct_key))})"
            lines.append(text)
    if _has_val(sig.get("rr_tp1")):
        lines.append(f"• المخاطرة/العائد (TP1): <b>1:{_fmt_num(sig.get('rr_tp1'), 2)}</b>")

    if market == "FUTURES" and _has_val(sig.get("leverage")) and _has_val(sig.get("entry_price")):
        leverage = float(sig["leverage"])
        entry, stop = float(sig["entry_price"]), float(sig["stop_loss"])
        if leverage > 1:
            move = 1.0 / leverage - 0.005
            liq = entry * (1 + move) if is_short else entry * (1 - move)
            danger = liq <= stop if is_short else liq >= stop
            lines += [
                "",
                f"<b>3. محاكاة الرافعة {leverage:g}x (معزول):</b>",
                f"• سعر التصفية التقريبي: <b>{_fmt_price(liq)}</b> ({_fmt_pct((liq / entry - 1) * 100)})",
                "• ⚠️ التصفية قبل وقف الخسارة!" if danger else "• وقف الخسارة قبل التصفية",
            ]

    vol = ind.get("vol_vs_20ma_pct")
    lines += [
        "",
        "<b>4. مستويات الشارت والمؤشرات:</b>",
        f"• أقرب دعم: {_fmt_price(support)} | أقرب مقاومة: {_fmt_price(resistance)}",
        f"• RSI (14): <b>{_fmt_num(ind.get('rsi14'), 2)}</b> | ADX: <b>{_fmt_num(ind.get('adx'), 2)}</b>",
        f"• الحجم: <b>{_fmt_num(1 + float(vol) / 100, 2) + 'x' if _has_val(vol) else 'غير متاح'}</b> من المتوسط",
        f"• EMA 20/50/200: <code>{_fmt_num(ind.get('ema20'))}</code> / <code>{_fmt_num(ind.get('ema50'))}</code> / <code>{_fmt_num(ind.get('ema200'))}</code>",
    ]
    if _has_val(ind.get("macd")):
        lines.append(f"• MACD: {_esc(ind.get('macd'))}")
    if _has_val(sig.get("reason")):
        lines.append(f"• سبب الإشارة: {_esc(sig.get('reason'))}")

    fut = _derivatives(symbol)
    source = f" ({fut['source']})" if fut.get("source") else ""
    lines += [
        "",
        f"<b>5. بيانات الفيوتشر{source}:</b>",
        f"• التمويل: <b>{_fmt_pct(fut.get('funding'), 4)}</b> | العقود المفتوحة: <b>{_fmt_usd(fut.get('oi'))}</b>",
        f"• الخوف والطمع: <b>{_esc(_fear_greed())}</b>",
        "",
        f"🔗 <a href=\"https://www.binance.com/en/trade/{symbol.removesuffix('USDT')}_USDT\">Binance</a>"
        f" | <a href=\"https://www.coinglass.com/currencies/{symbol.removesuffix('USDT')}\">CoinGlass</a>",
        DISCLAIMER,
    ]
    return "\n".join(lines)


def format_entry_confirmed(trade: dict[str, Any]) -> str:
    lines = [
        f"✅ <b>تأكيد الدخول</b> | {_market_badge(trade['market_type'])}",
        f"• العملة: <b>{_esc(trade['symbol'])}</b> | الاتجاه: <code>{_esc(trade['direction'])}</code>",
        LINE,
        f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code>",
    ]
    if _has_val(trade.get("confirm_close")):
        lines.append(f"• إغلاق التأكيد: <code>{_fmt_num(trade.get('confirm_close'))}</code>")
    lines.extend(
        [
            f"• SL: <code>{_fmt_num(trade['stop_loss'])}</code>",
            f"• TP1: <code>{_fmt_num(trade['tp1'])}</code> | TP2: <code>{_fmt_num(trade['tp2'])}</code>",
            f"• التقييم: <b>{trade['score']}/100</b> | الحالة: <code>ACTIVE</code>",
            "",
            DISCLAIMER,
        ]
    )
    return "\n".join(lines)


def format_tp1_hit(trade: dict[str, Any], current_price: float, pnl_pct: float) -> str:
    return "\n".join(
        [
            f"🎯 <b>تحقق الهدف الأول TP1</b> | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{_esc(trade['symbol'])}</b>",
            LINE,
            f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code> | الحالي: <code>{_fmt_num(current_price)}</code>",
            f"• النتيجة عند TP1: <code>{_fmt_pct(pnl_pct)}</code> | TP2: <code>ACTIVE</code>",
            f"• الوقف: <code>{_esc(trade.get('sl_action', 'نقل إلى نقطة التعادل'))}</code>",
            "",
            DISCLAIMER,
        ]
    )


def format_tp2_hit(
    trade: dict[str, Any],
    exit_price: float,
    pnl_pct: float,
    r_mult: float,
    total_paper_r: float,
) -> str:
    return "\n".join(
        [
            f"🏆 <b>تحقق الهدف الثاني TP2</b> | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{_esc(trade['symbol'])}</b>",
            LINE,
            f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code> | الخروج: <code>{_fmt_num(exit_price)}</code>",
            f"• النتيجة: <code>{_fmt_pct(pnl_pct)}</code> (<code>{_fmt_r(r_mult)}</code>)",
            f"• إجمالي الورقي: <code>{_fmt_r(total_paper_r)}</code> | الحالة: <code>CLOSED / TP2 HIT</code>",
            "",
            DISCLAIMER,
        ]
    )


def format_stop_or_invalidated(
    trade: dict[str, Any],
    *,
    is_before_entry: bool,
    exit_price: float,
    reason: str,
    pnl_pct: Optional[float],
    r_mult: Optional[float],
    final_status: str,
) -> str:
    if is_before_entry:
        title = "🛑 <b>إبطال الإشارة قبل الدخول</b>"
    elif pnl_pct is not None and pnl_pct > 0:
        title = "🔒 <b>إغلاق على وقف التعادل بعد TP1</b>"
        final_status = "CLOSED / BREAKEVEN STOP"
    else:
        title = "🛑 <b>تحقق وقف الخسارة</b>"
    return "\n".join(
        [
            f"{title} | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{_esc(trade['symbol'])}</b>",
            LINE,
            f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code> | الخروج: <code>{_fmt_num(exit_price)}</code>",
            f"• النتيجة: <code>{_fmt_pct(pnl_pct)}</code> (<code>{_fmt_r(r_mult)}</code>)",
            f"• السبب: {_esc(reason)}",
            f"• الحالة: <code>{final_status}</code>",
            "",
            DISCLAIMER,
        ]
    )


def format_expired(trade: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"⌛ <b>انتهاء صلاحية الفرصة</b> | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{_esc(trade['symbol'])}</b> | الدخول: <code>{_fmt_num(trade['entry_price'])}</code>",
            "• لم يتحقق الدخول ضمن المهلة — <b>لا تُحتسب صفقة خاسرة</b>.",
            "",
            DISCLAIMER,
        ]
    )


def _breakdown(date: str) -> list:
    """تفصيل الصفقات المغلقة حسب السوق والاتجاه والتقييم. أي خطأ لا يمنع التقرير."""
    try:
        from config import DB_PATH

        conn = sqlite3.connect(DB_PATH)
        try:
            rows = conn.execute(
                "SELECT market_type, direction, score, r_multiple, closed_at "
                "FROM paper_trades WHERE status LIKE 'CLOSED_%'"
            ).fetchall()
        finally:
            conn.close()
    except Exception as exc:
        print(f"Breakdown error: {type(exc).__name__}")
        return []

    def block(title: str, data: list) -> list:
        groups: dict = {}
        for market, direction, score, r, _ in data:
            value = float(r or 0.0)
            for key in (f"{market} {direction}", f"{market} تقييم {score}"):
                groups.setdefault(key, []).append(value)
        out = ["", f"<b>{title}</b>"]
        for key in sorted(groups):
            values = groups[key]
            wins = sum(1 for v in values if v > 0.05)
            out.append(
                f"• {_esc(key)}: {len(values)} صفقة | رابحة {wins * 100 / len(values):.0f}% | <code>{_fmt_r(sum(values))}</code>"
            )
        return out if data else []

    today = [row for row in rows if str(row[4]).startswith(date)]
    return block("تفصيل اليوم:", today) + block("التفصيل التراكمي (كل المغلقة):", rows)


def format_daily_report(stats: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"📊 <b>تقرير أداء البوت اليومي</b> ({stats.get('date', 'غير متاح')})",
            LINE,
            f"• فرص مكتشفة: Spot <code>{stats['spot_found']}</code> | Futures <code>{stats['futures_found']}</code>",
            f"• مؤكدة: <code>{stats['confirmed']}</code> | رابحة: <code>{stats['wins']}</code> | خاسرة: <code>{stats['losses']}</code> | تعادل: <code>{stats['breakeven']}</code>",
            f"• Win Rate: <code>{_fmt_pct(stats.get('win_rate'))}</code> | إجمالي: <code>{_fmt_pct(stats.get('total_pnl_pct'))}</code> (<code>{_fmt_r(stats.get('total_r'))}</code>)",
            f"• Profit Factor: <code>{_fmt_num(stats.get('profit_factor'), 2)}</code> | R:R: <code>{_fmt_num(stats.get('avg_rr'), 2)}</code> | Max DD: <code>{_fmt_r(stats.get('max_drawdown_pct'))}</code>",
            f"• Spot vs Futures: <code>{_fmt_r(stats.get('spot_r'))}</code> vs <code>{_fmt_r(stats.get('futures_r'))}</code>",
            f"• الأفضل: <code>{_esc(stats.get('best_symbol', 'غير متاح'))}</code> | الأسوأ: <code>{_esc(stats.get('worst_symbol', 'غير متاح'))}</code>",
            f"• ملغاة/منتهية: <code>{stats.get('cancelled_or_expired', 0)}</code>",
            *_breakdown(str(stats.get("date", ""))),
            "",
            DISCLAIMER,
        ]
    )


def send_telegram_message(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram env vars missing (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID)")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    params = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
    }

    for attempt in range(3):
        req = urllib.request.Request(
            url, data=urllib.parse.urlencode(params).encode("utf-8"), method="POST"
        )
        wait = 2 ** attempt
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return bool(json.loads(resp.read().decode("utf-8")).get("ok"))
        except urllib.error.HTTPError as exc:
            print(f"Telegram HTTP error: {exc.code}")
            if exc.code == 400 and "parse_mode" in params:
                # تنسيق مرفوض: أعد الإرسال كنص عادي
                params.pop("parse_mode")
                params["text"] = html.unescape(re.sub(r"<[^>]+>", "", text))[:4096]
                wait = 0
            elif exc.code == 429:
                try:
                    wait = min(int(json.loads(exc.read())["parameters"]["retry_after"]), 30)
                except (ValueError, KeyError, TypeError):
                    wait = 5
            elif exc.code < 500:
                return False
        except Exception as exc:
            print(f"Telegram send error: {type(exc).__name__}")
        if attempt < 2:
            time.sleep(wait)
    return False
