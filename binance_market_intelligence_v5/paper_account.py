"""محاكي حساب وهمي: 400$ برافعة 10x. لا يفتح أي صفقة حقيقية ولا يحتاج مفاتيح API."""
from data.spot_data import _get_json

START_BALANCE = 400.0
GOAL = 4000.0
RISK_USD = 8.0          # أقصى خسارة للصفقة الواحدة (تقريباً)
LEVERAGE = 10.0
MAX_OPEN = 2
MAX_LATE_R = 0.3        # لو تحرك السعر ضد سعر الإشارة أو معها أكثر من هذا: فات الدخول
MAX_STOP_PCT = 0.08     # أبعد من هذا قريب من التصفية عند 10x
COST_RATE = 0.002       # رسوم دخول وخروج + انزلاق تقديري


def _init(conn):
    conn.execute(
        """CREATE TABLE IF NOT EXISTS virtual_trades (
            trade_uid TEXT PRIMARY KEY, entry REAL NOT NULL, qty REAL NOT NULL, pnl REAL)"""
    )
    conn.commit()


def _balance(conn):
    return START_BALANCE + conn.execute("SELECT COALESCE(SUM(pnl),0) FROM virtual_trades").fetchone()[0]


def _live_price(symbol):
    data = _get_json("/api/v3/ticker/price", params={"symbol": symbol})
    try:
        return float(data["price"])
    except (TypeError, KeyError, ValueError):
        return None


def open_trade(storage, sig, send, price=None):
    conn = storage.conn
    _init(conn)
    symbol, short = sig["symbol"], sig["direction"] == "SHORT"
    signal, stop, tp1, tp2 = (float(sig[k]) for k in ("entry_price", "stop_loss", "tp1", "tp2"))

    def skip(why):
        send(f"⏭ <b>محاكي:</b> {symbol} لم تُفتح ({why})")
        return False

    open_rows = conn.execute("SELECT entry, qty FROM virtual_trades WHERE pnl IS NULL").fetchall()
    if len(open_rows) >= MAX_OPEN:
        return skip(f"فيه {MAX_OPEN} صفقات مفتوحة")
    price = price or _live_price(symbol)
    if not price:
        return skip("تعذر جلب السعر")
    low, high = sorted((stop, tp1))
    if not low < price < high or abs(price - signal) > MAX_LATE_R * abs(signal - stop):
        return skip("فات الدخول، السعر ابتعد عن الإشارة")
    distance = abs(price - stop)
    if distance / price > MAX_STOP_PCT:
        return skip("الوقف قريب من سعر التصفية")

    balance = _balance(conn)
    free = balance - sum(r[0] * r[1] / LEVERAGE for r in open_rows)
    risk = min(RISK_USD, balance * 0.02)
    # اللوت يشمل التكاليف حتى تبقى خسارة الوقف قرب المبلغ المحدد
    qty = min(risk / (distance + price * COST_RATE), free * LEVERAGE / price)
    if qty <= 0:
        return skip("لا يوجد هامش كافٍ")
    conn.execute("INSERT OR IGNORE INTO virtual_trades VALUES (?,?,?,NULL)", (sig["trade_uid"], price, qty))
    conn.commit()

    cost = qty * price * COST_RATE
    loss = qty * distance + cost
    win1, win2 = qty * abs(tp1 - price), qty * abs(tp2 - price)
    send("\n".join([
        "🧪 <b>صفقة تجريبية</b>",
        f"{symbol} — {'بيع SHORT' if short else 'شراء LONG'}",
        f"الدخول: <code>{price:.8g}</code>",
        f"الوقف: <code>{stop:.8g}</code>",
        f"الخروج 1 (نصف الكمية): <code>{tp1:.8g}</code>",
        f"الخروج 2 (الباقي): <code>{tp2:.8g}</code>",
        f"اللوت: <code>{qty:.6g}</code> = {qty * price:.1f}$",
        f"الرافعة: {LEVERAGE:g}x | الهامش: {qty * price / LEVERAGE:.1f}$",
        f"خسارة الوقف: -{loss:.2f}$",
        f"ربح الخطة كاملة: +{(win1 + win2) / 2 - cost:.2f}$",
        f"الرصيد الوهمي: {balance:.2f}$",
    ]))
    return True


def settle(storage, send):
    """يغلق الصفقات الوهمية التي أغلقها المتتبع ويبعث النتيجة."""
    conn = storage.conn
    _init(conn)
    rows = conn.execute(
        """SELECT v.trade_uid, v.entry AS ventry, v.qty, p.* FROM virtual_trades v
           JOIN paper_trades p ON p.trade_uid = v.trade_uid
           WHERE v.pnl IS NULL AND p.status LIKE 'CLOSED_%'
           ORDER BY p.closed_at"""
    ).fetchall()
    for r in rows:
        sign = -1 if r["direction"] == "SHORT" else 1
        exit_price = float(r["exit_price"])
        if r["status"] == "CLOSED_TP2" or r["tp1_at"]:
            exit_price = 0.5 * float(r["tp1"]) + 0.5 * exit_price
        qty, entry = r["qty"], r["ventry"]
        pnl = sign * (exit_price - entry) * qty - qty * entry * COST_RATE
        conn.execute("UPDATE virtual_trades SET pnl=? WHERE trade_uid=?", (pnl, r["trade_uid"]))
        conn.commit()
        closed, wins = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(pnl>0),0) FROM virtual_trades WHERE pnl IS NOT NULL"
        ).fetchone()
        balance = _balance(conn)
        send("\n".join([
            f"{'✅' if pnl > 0 else '❌'} <b>إغلاق تجريبي {r['symbol']}</b>",
            f"النتيجة: {pnl:+.2f}$",
            f"الرصيد: {balance:.2f}$ (الهدف {GOAL:.0f}$)",
            f"رابحة {wins} | خاسرة {closed - wins} | المجموع {closed}",
        ]))
