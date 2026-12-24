from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable, Optional

from database.storage import Storage
from notifications.telegram import (
    format_daily_report,
    format_entry_confirmed,
    format_expired,
    format_new_opportunity,
    format_stop_or_invalidated,
    format_tp1_hit,
    format_tp2_hit,
)

# إدارة الصفقة: نسبة الإغلاق عند TP1، ونقل الوقف لسعر الدخول بعده.
# للرجوع للسلوك القديم: TP1_CLOSE_FRACTION = 0.0 و MOVE_SL_TO_BREAKEVEN = False
TP1_CLOSE_FRACTION = 0.5
MOVE_SL_TO_BREAKEVEN = True


def _calc_pnl_pct(direction: str, entry: float, exit_p: float) -> float:
    if entry <= 0:
        return 0.0
    if direction.upper() == "SHORT":
        return (entry - exit_p) / entry * 100.0
    return (exit_p - entry) / entry * 100.0


def _net_pct_after_costs(
    direction: str, gross_pct: float, market_type: str, fee_rate: float, funding_acc: float
) -> float:
    fee_pct = fee_rate * 2.0 * 100.0
    funding_pct = funding_acc * 100.0 if market_type.upper() == "FUTURES" else 0.0
    # تمويل موجب: يدفعه LONG ويستلمه SHORT
    if direction.upper() == "SHORT":
        funding_pct = -funding_pct
    return gross_pct - fee_pct - funding_pct


class LifecycleEngine:
    def __init__(self, storage: Storage, send_message: Callable[[str], bool]) -> None:
        self.storage = storage
        self.send_message = send_message

    def register_opportunity(self, sig: dict[str, Any]) -> str:
        status, is_new = self.storage.upsert_trade(sig)
        uid = sig["trade_uid"]
        fp = f"{sig.get('status', 'WATCHING')}:{sig.get('candle_close_time')}"
        if is_new and self.storage.can_send_event(uid, "NEW_SIGNAL", fp):
            self.send_message(format_new_opportunity(sig))
        # الإشارة المؤكدة من البداية تصبح صفقة نشطة
        if is_new and str(sig.get("status", "")).upper() == "CONFIRMED":
            if self.storage.transition_trade(uid, "ACTIVE"):
                status = "ACTIVE"
        return status

    def process_closed_candle(
        self,
        trade: dict[str, Any],
        candle: dict[str, Any],
        *,
        now_ts: int,
        funding_delta: float = 0.0,
    ) -> None:
        if not candle.get("is_closed", False):
            return

        uid = trade["trade_uid"]
        status = str(trade["status"]).upper()
        direction = str(trade["direction"]).upper()
        entry = float(trade["entry_price"])
        sl = float(trade["stop_loss"])
        tp1 = float(trade["tp1"])
        tp2 = float(trade["tp2"])

        high = float(candle["high"])
        low = float(candle["low"])
        close = float(candle["close"])
        event_id = str(int(candle["close_time"]))
        is_short = direction == "SHORT"

        # صفقات قديمة علقت على CONFIRMED
        if status == "CONFIRMED":
            if not self.storage.transition_trade(uid, "ACTIVE"):
                return
            status = "ACTIVE"

        if status == "WATCHING":
            expires_at = trade.get("expires_at")
            if expires_at and now_ts >= int(expires_at):
                if self.storage.transition_trade(uid, "EXPIRED", exit_price=close, exit_reason="EXPIRED"):
                    if self.storage.can_send_event(uid, "EXPIRED", event_id):
                        self.send_message(format_expired(trade))
                return

            # لمس الوقف قبل تأكيد الدخول يلغي الفكرة
            if (high >= sl) if is_short else (low <= sl):
                if self.storage.transition_trade(
                    uid, "INVALIDATED", exit_price=sl, exit_reason="STOP_BEFORE_ENTRY",
                    pnl_pct=0.0, r_multiple=0.0,
                ):
                    if self.storage.can_send_event(uid, "INVALIDATED", event_id):
                        self.send_message(format_stop_or_invalidated(
                            trade, is_before_entry=True, exit_price=sl,
                            reason="إبطال الفكرة قبل تحقق الدخول",
                            pnl_pct=0.0, r_multiple=0.0, final_status="INVALIDATED",
                        ))
                return

            confirmed = (close <= entry) if is_short else (close >= entry)
            if confirmed and self.storage.transition_trade(uid, "ACTIVE", funding_delta=funding_delta):
                if self.storage.can_send_event(uid, "ENTRY_CONFIRMED", event_id):
                    self.send_message(format_entry_confirmed({
                        **trade, "status": "ACTIVE", "confirm_close": close,
                        "confirm_rule": "إغلاق شمعة مؤكدة عند/بعد مستوى الدخول",
                    }))
            # الدخول عند الإغلاق: قمة وقاع هذه الشمعة حدثا قبله
            return

        if status not in {"ACTIVE", "TP1_HIT"}:
            return

        after_tp1 = status == "TP1_HIT"
        stop = entry if (after_tp1 and MOVE_SL_TO_BREAKEVEN) else sl
        sl_hit = high >= stop if is_short else low <= stop
        tp1_hit = low <= tp1 if is_short else high >= tp1
        tp2_hit = low <= tp2 if is_short else high >= tp2

        # تعارض داخل نفس الشمعة: نفترض الأسوأ (الوقف أولًا)
        if sl_hit:
            net_pct, r_mult = self._result(trade, stop, after_tp1, funding_delta)
            reason = "الخروج عند سعر الدخول بعد TP1" if stop == entry else "تحقق وقف الخسارة"
            if self.storage.transition_trade(
                uid, "CLOSED_SL", exit_price=stop, exit_reason="SL_HIT",
                pnl_pct=net_pct, r_multiple=r_mult, funding_delta=funding_delta,
            ):
                if self.storage.can_send_event(uid, "SL_HIT", event_id):
                    self.send_message(format_stop_or_invalidated(
                        trade, is_before_entry=False, exit_price=stop, reason=reason,
                        pnl_pct=net_pct, r_multiple=r_mult, final_status="CLOSED / SL HIT",
                    ))
            return

        if tp2_hit:
            # لو قفز السعر من الدخول إلى TP2 مباشرة فقد مر على TP1
            net_pct, r_mult = self._result(trade, tp2, True, funding_delta)
            if self.storage.transition_trade(
                uid, "CLOSED_TP2", exit_price=tp2, exit_reason="TP2_HIT",
                pnl_pct=net_pct, r_multiple=r_mult, funding_delta=funding_delta,
            ):
                total_r = self.get_total_paper_r()
                if self.storage.can_send_event(uid, "TP2_HIT", event_id):
                    self.send_message(format_tp2_hit(trade, tp2, net_pct, r_mult, total_r))
            return

        if tp1_hit and not after_tp1:
            net_pct, _ = self._result(trade, tp1, False, funding_delta)
            if self.storage.transition_trade(uid, "TP1_HIT", funding_delta=funding_delta):
                if self.storage.can_send_event(uid, "TP1_HIT", event_id):
                    action = "نقل إلى نقطة التعادل" if MOVE_SL_TO_BREAKEVEN else "بدون تغيير"
                    if TP1_CLOSE_FRACTION > 0:
                        action += f" (بعد إغلاق {TP1_CLOSE_FRACTION:.0%} من الصفقة)"
                    self.send_message(format_tp1_hit({**trade, "sl_action": action}, close, net_pct))

    def _result(
        self, trade: dict[str, Any], exit_price: float, took_tp1: bool, funding_delta: float
    ) -> tuple[float, float]:
        """الربح الصافي % و R الصافي (بعد الرسوم والتمويل)."""
        direction = str(trade["direction"]).upper()
        entry = float(trade["entry_price"])
        gross = _calc_pnl_pct(direction, entry, exit_price)
        if took_tp1:
            tp1_gross = _calc_pnl_pct(direction, entry, float(trade["tp1"]))
            gross = TP1_CLOSE_FRACTION * tp1_gross + (1 - TP1_CLOSE_FRACTION) * gross
        net = _net_pct_after_costs(
            direction, gross, str(trade["market_type"]),
            float(trade.get("fee_rate") or 0.0005),
            float(trade.get("funding_acc") or 0.0) + float(funding_delta),
        )
        risk_pct = abs(entry - float(trade["stop_loss"])) / entry * 100.0 if entry > 0 else 0.0
        return net, (net / risk_pct if risk_pct > 0 else 0.0)

    def get_total_paper_r(self) -> float:
        row = self.storage.conn.execute(
            "SELECT COALESCE(SUM(r_multiple), 0.0) AS total_r FROM paper_trades WHERE status LIKE 'CLOSED_%'"
        ).fetchone()
        return float(row["total_r"] if row else 0.0)

    def send_daily_report_if_due(self, report_date: Optional[str] = None) -> bool:
        date_str = report_date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.storage.was_daily_report_sent(date_str):
            return False

        trades = self.storage.get_trades_for_date(date_str)
        found = [t for t in trades if str(t["discovered_at"]).startswith(date_str)]
        closed = sorted(
            (t for t in trades
             if str(t["status"]).startswith("CLOSED_") and str(t["closed_at"]).startswith(date_str)),
            key=lambda t: t["closed_at"],
        )
        r = [float(t["r_multiple"] or 0.0) for t in closed]
        wins = sum(1 for x in r if x > 0.05)
        losses = sum(1 for x in r if x < -0.05)
        gross_profit = sum(x for x in r if x > 0)
        gross_loss = -sum(x for x in r if x < 0)
        rr_vals = [float(t["rr_tp1"]) for t in trades if t["rr_tp1"] is not None]

        peak = curve = max_dd_r = 0.0
        by_symbol: dict[str, float] = {}
        for t, x in zip(closed, r):
            curve += x
            peak = max(peak, curve)
            max_dd_r = max(max_dd_r, peak - curve)
            sym = str(t["symbol"])
            by_symbol[sym] = by_symbol.get(sym, 0.0) + x

        def market_r(market: str) -> float:
            return sum(x for t, x in zip(closed, r) if t["market_type"] == market)

        stats = {
            "date": date_str,
            "spot_found": sum(1 for t in found if t["market_type"] == "SPOT"),
            "futures_found": sum(1 for t in found if t["market_type"] == "FUTURES"),
            "confirmed": sum(1 for t in trades if str(t["activated_at"]).startswith(date_str)),
            "wins": wins,
            "losses": losses,
            "breakeven": len(closed) - wins - losses,
            "win_rate": wins / len(closed) * 100.0 if closed else 0.0,
            "total_pnl_pct": sum(float(t["pnl_pct"] or 0.0) for t in closed),
            "total_r": sum(r),
            "profit_factor": gross_profit / gross_loss if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0),
            "avg_rr": sum(rr_vals) / len(rr_vals) if rr_vals else 0.0,
            "max_drawdown_pct": -max_dd_r,  # القيمة بوحدة R وليست نسبة مئوية
            "spot_r": market_r("SPOT"),
            "futures_r": market_r("FUTURES"),
            "best_symbol": max(by_symbol, key=by_symbol.get) if by_symbol else "غير متاح",
            "worst_symbol": min(by_symbol, key=by_symbol.get) if by_symbol else "غير متاح",
            "cancelled_or_expired": sum(1 for t in trades if t["status"] in {"INVALIDATED", "EXPIRED"}),
        }

        if self.send_message(format_daily_report(stats)):
            self.storage.mark_daily_report_sent(date_str)
            return True
        return False
