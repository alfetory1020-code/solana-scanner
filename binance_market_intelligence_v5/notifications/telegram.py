import os
from typing import Any
import requests

TIMEOUT = 15


def _fmt_price(val: Any) -> str:
    try:
        num = float(val)
        if num <= 0:
            return "غير محدد"
        if num >= 100:
            return f"{num:.2f}"
        if num >= 1:
            return f"{num:.4f}"
        return f"{num:.6f}"
    except Exception:
        return "غير محدد"


def format_signal_message(sig: dict[str, Any]) -> str:
    market_type = str(sig.get("market_type") or "spot").strip().lower()
    market_label = "⚡ FUTURES (ورقي)" if "fut" in market_type else "🪙 SPOT (ورقي)"
    symbol = str(sig.get("symbol") or "").upper()
    timeframe = str(sig.get("timeframe") or "1h")
    direction = str(sig.get("direction") or "LONG").upper()
    status = str(sig.get("status") or "open").lower()
    score = sig.get("score", 0)

    entry = _fmt_price(sig.get("entry_price"))
    sl = _fmt_price(sig.get("stop_loss"))
    tp1 = _fmt_price(sig.get("tp1"))
    tp2 = _fmt_price(sig.get("tp2"))
    rr_tp1 = sig.get("rr_tp1", "-")

    reasons = sig.get("reasons") or []
    if isinstance(reasons, list):
        reasons_text = " • ".join(str(r) for r in reasons[:4])
    else:
        reasons_text = str(reasons)

    lines = [
        f"🚨 *فرصة {market_label}* | `{symbol}` ({timeframe})",
        f"الاتجاه: *{direction}* | الحالة: `{status}` | التقييم: *{score}*",
        f"🎯 الدخول: `{entry}`",
        f"🛑 وقف الخسارة (خروج): `{sl}`",
        f"✅ الهدف 1: `{tp1}` (R:R `{rr_tp1}`)",
        f"✅ الهدف 2: `{tp2}`",
    ]
    if reasons_text:
        lines.append(f"📌 السبب: {reasons_text}")
    lines.append("⚠️ متابعة ورقية فقط — ليست توصية استثمارية.")
    return "\n".join(lines)


def send_telegram_message(text: str) -> bool:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    if not token or not chat_id:
        print(
            f"Telegram diag: missing env -> token_set={bool(token)}, chat_id_set={bool(chat_id)}"
        )
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "Markdown",
        "disable_web_page_preview": True,
    }

    try:
        resp = requests.post(url, json=payload, timeout=TIMEOUT)
        data = resp.json() if resp.content else {}
        if resp.ok and data.get("ok"):
            return True

        print(f"Telegram diag (markdown failed {resp.status_code}): {data.get('description', data)}")

        payload.pop("parse_mode", None)
        fallback = requests.post(url, json=payload, timeout=TIMEOUT)
        fallback_data = fallback.json() if fallback.content else {}
        if fallback.ok and fallback_data.get("ok"):
            return True

        print(f"Telegram diag (plain failed {fallback.status_code}): {fallback_data.get('description', fallback_data)}")
        return False
    except Exception as exc:
        print(f"Telegram diag (exception): {exc}")
        return False
