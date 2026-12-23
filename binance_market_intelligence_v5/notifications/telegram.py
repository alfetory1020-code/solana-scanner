import json
import os
import urllib.parse
import urllib.request
from typing import Any, Optional


DISCLAIMER = "⚠️ <i>متابعة ورقية فقط — لا يتم تنفيذ صفقات حقيقية.</i>"


def _has_val(val: Any) -> bool:
    if val is None or val == "":
        return False
    try:
        float(val)
        return True
    except (TypeError, ValueError):
        return str(val).strip() not in {"", "غير متاح", "None", "nan"}


def _fmt_num(val: Any, decimals: int = 6, suffix: str = "") -> str:
    if not _has_val(val):
        return "غير متاح"
    num = float(val)
    return f"{num:.{decimals}f}{suffix}"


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


def _market_badge(market_type: str) -> str:
    m = str(market_type or "SPOT").upper()
    return "🪙 <b>SPOT</b>" if m == "SPOT" else "⚡ <b>FUTURES</b>"


def format_new_opportunity(sig: dict[str, Any]) -> str:
    market = str(sig.get("market_type", "SPOT")).upper()
    ind = sig.get("indicators") or {}
    fut = sig.get("futures_data") or {}
    dist = sig.get("distances") or {}

    lines = [
        f"{_market_badge(market)} — <b>{sig.get('symbol', 'غير متاح')}</b>",
        f"الاتجاه: <b>{sig.get('direction', 'غير متاح')}</b> | الحالة: <b>{sig.get('status', 'WATCHING')}</b> | التقييم: <b>{sig.get('score', 'غير متاح')}/100</b>",
        f"الأطر: <code>4H + 1H + 15M</code> | BTC: <code>{sig.get('btc_state', 'غير متاح')}</code>",
        "━━━━━━━━━━━━━━━━━━━━",
        "🎯 <b>خطة الصفقة</b>",
    ]

    if _has_val(sig.get("entry_price")):
        lines.append(f"• الدخول:  <code>{_fmt_num(sig.get('entry_price'))}</code>")
    if _has_val(sig.get("stop_loss")):
        sl_txt = f"• الوقف:   <code>{_fmt_num(sig.get('stop_loss'))}</code>"
        if _has_val(dist.get("sl_pct")):
            sl_txt += f"  (<code>{_fmt_pct(dist.get('sl_pct'))}</code>)"
        lines.append(sl_txt)
    if _has_val(sig.get("tp1")):
        tp1_txt = f"• الهدف 1: <code>{_fmt_num(sig.get('tp1'))}</code>"
        if _has_val(dist.get("tp1_pct")):
            tp1_txt += f"  (<code>{_fmt_pct(dist.get('tp1_pct'))}</code>)"
        lines.append(tp1_txt)
    if _has_val(sig.get("tp2")):
        tp2_txt = f"• الهدف 2: <code>{_fmt_num(sig.get('tp2'))}</code>"
        if _has_val(dist.get("tp2_pct")):
            tp2_txt += f"  (<code>{_fmt_pct(dist.get('tp2_pct'))}</code>)"
        lines.append(tp2_txt)
    if _has_val(sig.get("rr_tp1")):
        lines.append(f"• نسبة R:R: <code>{_fmt_num(sig.get('rr_tp1'), 2)}</code>")

    ind_lines: list[str] = []
    if any(_has_val(ind.get(k)) for k in ("ema20", "ema50", "ema200")):
        ind_lines.append(
            f"• EMA 20/50/200: <code>{_fmt_num(ind.get('ema20'))}</code> / <code>{_fmt_num(ind.get('ema50'))}</code> / <code>{_fmt_num(ind.get('ema200'))}</code>"
        )
    if _has_val(ind.get("rsi14")) or _has_val(ind.get("adx")):
        ind_lines.append(
            f"• RSI (14): <code>{_fmt_num(ind.get('rsi14'), 2)}</code> | ADX: <code>{_fmt_num(ind.get('adx'), 2)}</code>"
        )
    if _has_val(ind.get("macd")) or _has_val(ind.get("vwap")):
        ind_lines.append(
            f"• MACD: <code>{ind.get('macd', 'غير متاح')}</code> | VWAP: <code>{_fmt_num(ind.get('vwap'))}</code>"
        )
    if _has_val(ind.get("vol_vs_20ma_pct")):
        ind_lines.append(f"• الحجم vs 20MA: <code>{_fmt_pct(ind.get('vol_vs_20ma_pct'))}</code>")
    if _has_val(ind.get("support")) or _has_val(ind.get("resistance")):
        ind_lines.append(
            f"• الدعم / المقاومة: <code>{_fmt_num(ind.get('support'))}</code> / <code>{_fmt_num(ind.get('resistance'))}</code>"
        )
    if ind_lines:
        lines.extend(["━━━━━━━━━━━━━━━━━━━━", "📈 <b>التحليل الفني</b>", *ind_lines])

    if market == "FUTURES":
        fut_lines: list[str] = []
        if _has_val(fut.get("funding_rate")) or _has_val(fut.get("mark_price")):
            fut_lines.append(
                f"• Funding: <code>{_fmt_pct(fut.get('funding_rate'), 4)}</code> | Mark: <code>{_fmt_num(fut.get('mark_price'))}</code>"
            )
        if _has_val(fut.get("open_interest")):
            fut_lines.append(f"• OI: <code>{fut.get('open_interest')}</code>")
        if _has_val(fut.get("ls_ratio")) or _has_val(fut.get("taker_ratio")):
            fut_lines.append(
                f"• L/S: <code>{fut.get('ls_ratio', 'غير متاح')}</code> | Taker: <code>{fut.get('taker_ratio', 'غير متاح')}</code>"
            )
        if fut_lines:
            lines.extend(["━━━━━━━━━━━━━━━━━━━━", "⚡ <b>بيانات Futures</b>", *fut_lines])

    lines.append("━━━━━━━━━━━━━━━━━━━━")
    if _has_val(sig.get("reason")):
        lines.append(f"📝 <b>السبب:</b> {sig.get('reason')}")
    if _has_val(sig.get("score_breakdown")):
        lines.append(f"🧮 <b>التقييم:</b> {sig.get('score_breakdown')}")
    lines.extend(["", DISCLAIMER])
    return "\n".join(lines)


def format_entry_confirmed(trade: dict[str, Any]) -> str:
    lines = [
        f"✅ <b>تأكيد الدخول</b> | {_market_badge(trade['market_type'])}",
        f"• العملة: <b>{trade['symbol']}</b> | الاتجاه: <code>{trade['direction']}</code>",
        "━━━━━━━━━━━━━━━━━━━━",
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
            f"• العملة: <b>{trade['symbol']}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code> | الحالي: <code>{_fmt_num(current_price)}</code>",
            f"• النتيجة: <code>{_fmt_pct(pnl_pct)}</code> | TP2: <code>ACTIVE</code>",
            f"• الوقف: <code>{trade.get('sl_action', 'نقل إلى نقطة التعادل')}</code>",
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
            f"• العملة: <b>{trade['symbol']}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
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
    title = "🛑 <b>إبطال الإشارة قبل الدخول</b>" if is_before_entry else "🛑 <b>تحقق وقف الخسارة</b>"
    return "\n".join(
        [
            f"{title} | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{trade['symbol']}</b>",
            "━━━━━━━━━━━━━━━━━━━━",
            f"• الدخول: <code>{_fmt_num(trade['entry_price'])}</code> | الخروج: <code>{_fmt_num(exit_price)}</code>",
            f"• النتيجة: <code>{_fmt_pct(pnl_pct)}</code> (<code>{_fmt_r(r_mult)}</code>)",
            f"• السبب: {reason}",
            f"• الحالة: <code>{final_status}</code>",
            "",
            DISCLAIMER,
        ]
    )


def format_expired(trade: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"⌛ <b>انتهاء صلاحية الفرصة</b> | {_market_badge(trade['market_type'])}",
            f"• العملة: <b>{trade['symbol']}</b> | الدخول: <code>{_fmt_num(trade['entry_price'])}</code>",
            "• لم يتحقق الدخول ضمن المهلة — <b>لا تُحتسب صفقة خاسرة</b>.",
            "",
            DISCLAIMER,
        ]
    )


def format_daily_report(stats: dict[str, Any]) -> str:
    return "\n".join(
        [
            f"📊 <b>تقرير أداء البوت اليومي</b> ({stats.get('date', 'غير متاح')})",
            "━━━━━━━━━━━━━━━━━━━━",
            f"• فرص مكتشفة: Spot <code>{stats['spot_found']}</code> | Futures <code>{stats['futures_found']}</code>",
            f"• مؤكدة: <code>{stats['confirmed']}</code> | رابحة: <code>{stats['wins']}</code> | خاسرة: <code>{stats['losses']}</code> | تعادل: <code>{stats['breakeven']}</code>",
            f"• Win Rate: <code>{_fmt_pct(stats.get('win_rate'))}</code> | إجمالي: <code>{_fmt_pct(stats.get('total_pnl_pct'))}</code> (<code>{_fmt_r(stats.get('total_r'))}</code>)",
            f"• Profit Factor: <code>{_fmt_num(stats.get('profit_factor'), 2)}</code> | R:R: <code>{_fmt_num(stats.get('avg_rr'), 2)}</code> | Max DD: <code>{_fmt_pct(stats.get('max_drawdown_pct'))}</code>",
            f"• Spot vs Futures: <code>{_fmt_r(stats.get('spot_r'))}</code> vs <code>{_fmt_r(stats.get('futures_r'))}</code>",
            f"• الأفضل: <code>{stats.get('best_symbol', 'غير متاح')}</code> | الأسوأ: <code>{stats.get('worst_symbol', 'غير متاح')}</code>",
            f"• ملغاة/منتهية: <code>{stats.get('cancelled_or_expired', 0)}</code>",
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
    payload = urllib.parse.urlencode(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }
    ).encode("utf-8")

    req = urllib.request.Request(url, data=payload, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return bool(data.get("ok"))
    except Exception as exc:
        print(f"Telegram send error: {exc}")
        return False
