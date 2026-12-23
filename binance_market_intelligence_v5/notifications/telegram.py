import os
from typing import Any
import requests

TIMEOUT = 15


def format_signal_message(sig: dict[str, Any]) -> str:
    reasons = sig.get("reasons") or []
    if isinstance(reasons, list):
        reasons_text = " • ".join(str(r) for r in reasons[:5])
    else:
        reasons_text = str(reasons)

    lines = [
        f"📡 *{sig.get('market_type', '').upper()}* | `{sig.get('symbol', '')}` ({sig.get('timeframe', '')})",
        f"الاتجاه: *{sig.get('direction', '')}* | الحالة: `{sig.get('status', 'open')}` | التقييم: *{sig.get('score', 0)}*",
        f"الدخول: `{sig.get('entry_price', 0)}` | وقف الخسارة: `{sig.get('stop_loss', 0)}`",
        f"الهدف 1: `{sig.get('tp1', 0)}` (R:R `{sig.get('rr_tp1', 0)}`) | الهدف 2: `{sig.get('tp2', 0)}`",
    ]
    if reasons_text:
        lines.append(f"الأسباب: {reasons_text}")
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
