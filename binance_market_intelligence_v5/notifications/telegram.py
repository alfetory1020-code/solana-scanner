import os
import requests


def format_signal_message(signal: dict) -> str:
    reasons_lines = "\n".join(f"• {r}" for r in signal.get("reasons", []))
    return (
        f"📊 <b>{signal['symbol']}</b> — {signal['market_type']} ({signal['direction']})\n"
        f"⭐ التقييم: <b>{signal['score']}/100</b> | الحالة: <b>{signal['status']}</b>\n"
        f"⏱️ الإطار: {signal['timeframe']}\n\n"
        f"🎯 الدخول: <code>{signal['entry_price']}</code>\n"
        f"🛑 وقف الخسارة: <code>{signal['stop_loss']}</code>\n"
        f"✅ الهدف 1 (TP1): <code>{signal['tp1']}</code> (R:R 1:{signal['rr_tp1']})\n"
        f"🚀 الهدف 2 (TP2): <code>{signal['tp2']}</code>\n\n"
        f"📌 الأسباب:\n{reasons_lines if reasons_lines else '• شروط فنية مستوفاة'}"
    )


def send_telegram_message(text: str) -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = requests.post(url, json=payload, timeout=10)
        resp.raise_for_status()
        return True
    except Exception:
        return False
