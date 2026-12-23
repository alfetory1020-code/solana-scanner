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


def _calc_pnl_pct(direction: str, entry: float, exit_p: float) -> float:
    d = direction.upper()
    if entry <= 0:
        return 0.0
    if d == "SHORT":
        return ((entry - exit_p) / entry) * 100.0
    return ((exit_p - entry) / entry) * 100.0


def _calc_r_multiple(direction: str, entry: float, sl: float, exit_p: float) -> float:
    d = direction.upper()
    risk = abs(entry - sl)
    if risk <= 0:
        return 0.0
    reward = (entry - exit_p) if d == "SHORT" else (exit_p - entry)
    return reward / risk


def _net_pct_after_costs(
    gross_pct: float,
    market_type: str,
    fee_rate: float,
    funding_acc: float,
) -> float:
    # رسوم دخول وخروج تقديرية + انزلاق مدمج في fee_rate، بالإضافة للتمويل في FUTURES
    round_trip_fee_pct = fee_rate * 2.0 * 100.0
    funding_pct = funding_acc * 100.0 if market_type.upper() == "FUTURES" else 0.0
    return gross_pct - round_trip_fee_pct - funding_pct


class LifecycleEngine:
    def __init__(self, storage: Storage, send_message: Callable[[str], bool]) -> None:
        self.storage = storage
        self.send_message = send_message

    def register_opportunity(self, sig: dict[str, Any]) -> str:
        status, is_new = self.storage.upsert_trade(sig)
        fp = f"{sig.get('status', 'WATCHING')}:{sig.get('candle_close_time')}"
        if is_new and self.storage.can_send_event(sig["trade_uid"], "NEW_SIGNAL", fp):
            self.send_message(format_new_opportunity(sig))
        return status

    def process_closed_candle(
        self,
        trade: dict[str, Any],
        candle: dict[str, Any],
        *,
        now_ts: int,
        funding_delta: float = 0.0,
    ) -> None:
        """
        يقبل شمعة مغلقة فقط (candle['is_closed'] == True).
        يطبق قاعدة الحسم المحافظ: إذا تحقق SL و TP داخل نفس الشمعة، يُحسم SL أولاً.
        """
        if not candle.get("is_closed", False):
            return

        uid = trade["trade_uid"]
        status = str(trade["status"]).upper()
        direction = str(trade["direction"]).upper()
        market = str(trade["market_type"]).upper()
        entry = float(trade["entry_price"])
        sl = float(trade["stop_loss"])
        tp1 = float(trade["tp1"])
        tp2 = float(trade["tp2"])
        fee_rate = float(trade.get("fee_rate") or 0.0005)
        funding_acc = float(trade.get("funding_acc") or 0.0) + float(funding_delta)

        high = float(candle["high"])
        low = float(candle["low"])
        close = float(candle["close"])
        close_time = int(candle["close_time"])

        # 1) فحص انتهاء الصلاحية قبل الدخول
        expires_at = trade.get("expires_at")
        if status == "WATCHING" and expires_at and now_ts >= int(expires_at):
            if self.storage.transition_trade(uid, "EXPIRED", exit_price=close, exit_reason="EXPIRED"):
                if self.storage.can_send_event(uid, "EXPIRED", str(close_time)):
                    self.send_message(format_expired(trade))
            return

        # 2) إبطال الإشارة قبل الدخول إذا انكسر الوقف قبل تحقق الدخول
        if status == "WATCHING":
            sl_hit_pre = (low <= sl) if direction != "SHORT" else (high >= sl)
            entry_hit = (low <= entry <= high) if direction != "SHORT" else (low <= entry <= high)
            if sl_hit_pre and not entry_hit:
                if self.storage.transition_trade(
                    uid,
                    "INVALIDATED",
                    exit_price=sl,
                    exit_reason="STOP_BEFORE_ENTRY",
                    pnl_pct=0.0,
                    r_multiple=0.0,
                ):
                    if self.storage.can_send_event(uid, "INVALIDATED", str(close_time)):
                        self.send_message(
                            format_stop_or_invalidated(
                                trade,
                                is_before_entry=True,
                                exit_price=sl,
                                reason="إبطال الفكرة قبل تحقق الدخول",
                                pnl_pct=0.0,
                                r_multiple=0.0,
                                final_status="INVALIDATED",
                            )
                        )
                return

            # تأكيد الدخول عند إغلاق شمعة تحقق شرط الدخول
            confirmed = (close >= entry) if direction != "SHORT" else (close <= entry)
            if confirmed:
                if self.storage.transition_trade(uid, "ACTIVE", funding_delta=funding_delta):
                    if self.storage.can_send_event(uid, "ENTRY_CONFIRMED", str(close_time)):
                        t_copy = dict(trade)
                        t_copy["confirm_close"] = close
                        t_copy["confirm_rule"] = "إغلاق شمعة مؤكدة فوق/تحت مستوى الدخول"
                        self.send_message(format_entry_confirmed(t_copy))
                status = "ACTIVE"

        # 3) متابعة الصفقات النشطة أو التي حققت TP1
        if status in {"ACTIVE", "TP1_HIT"}:
            if direction == "SHORT":
                sl_hit = high >= sl
                tp1_hit = low <= tp1
                tp2_hit = low <= tp2
            else:
                sl_hit = low <= sl
                tp1_hit = high >= tp1
                tp2_hit = high >= tp2

            # أولوية قصوى: إذا تعارض SL مع TP داخل نفس الشمعة، يُحسم SL أولاً
            if sl_hit and (tp1_hit or tp2_hit):
                tp1_hit = False
                tp2_hit = False

            if sl_hit:
                gross_pct = _calc_pnl_pct(direction, entry, sl)
                net_pct = _net_pct_after_costs(gross_pct, market, fee_rate, funding_acc)
                r_mult = _calc_r_multiple(direction, entry, sl, sl)
                if self.storage.transition_trade(
                    uid,
                    "CLOSED_SL",
                    exit_price=sl,
                    exit_reason="SL_HIT",
                    pnl_pct=net_pct,
                    r_multiple=r_mult,
                    funding_delta=funding_delta,
                ):
                    if self.storage.can_send_event(uid, "SL_HIT", str(close_time)):
                        self.send_message(
                            format_stop_or_invalidated(
                                trade,
                                is_before_entry=False,
                                exit_price=sl,
                                reason="تحقق وقف الخسارة (أولوية داخل الشمعة)",
                                pnl_pct=net_pct,
                                r_multiple=r_mult,
                                final_status="CLOSED / SL HIT",
                            )
                        )
                return

            if tp2_hit:
                gross_pct = _calc_pnl_pct(direction, entry, tp2)
                net_pct = _net_pct_after_costs(gross_pct, market, fee_rate, funding_acc)
                r_mult = _calc_r_multiple(direction, entry, sl, tp2)
                total_r = self.get_total_paper_r() + r_mult
                if self.storage.transition_trade(
                    uid,
                    "CLOSED_TP2",
                    exit_price=tp2,
                    exit_reason="TP2_HIT",
                    pnl_pct=net_pct,
                    r_multiple=r_mult,
                    funding_delta=funding_delta,
                ):
                    if self.storage.can_send_event(uid, "TP2_HIT", str(close_time)):
                        self.send_message(
                            format_tp2_hit(trade, tp2, net_pct, r_mult, total_r)
                        )
                return

            if tp1_hit and status == "ACTIVE":
                gross_pct = _calc_pnl_pct(direction, entry, tp1)
                net_pct = _net_pct_after_costs(gross_pct, market, fee_rate, funding_acc)
                if self.storage.transition_trade(uid, "TP1_HIT", funding_delta=funding_delta):
                    if self.storage.can_send_event(uid, "TP1_HIT", str(close_time)):
                        self.send_message(format_tp1_hit(trade, close, net_pct))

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
        spot_found = sum(1 for t in trades if t["market_type"] == "SPOT")
        futures_found = sum(1 for t in trades if t["market_type"] == "FUTURES")

        closed = [t for t in trades if str(t["status"]).startswith("CLOSED_")]
        confirmed = len([t for t in trades if t["activated_at"] is not None])
        wins = sum(1 for t in closed if (t["r_multiple"] or 0.0) > 0.05)
        losses = sum(1 for t in closed if (t["r_multiple"] or 0.0) < -0.05)
        breakeven = len(closed) - wins - losses

        win_rate = (wins / len(closed) * 100.0) if closed else 0.0
        total_pnl_pct = sum(float(t["pnl_pct"] or 0.0) for t in closed)
        total_r = sum(float(t["r_multiple"] or 0.0) for t in closed)

        gross_profit = sum(float(t["r_multiple"] or 0.0) for t in closed if (t["r_multiple"] or 0.0) > 0)
        gross_loss = abs(sum(float(t["r_multiple"] or 0.0) for t in closed if (t["r_multiple"] or 0.0) < 0))
        profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)

        rr_vals = [float(t["rr_tp1"]) for t in trades if t["rr_tp1"] is not None]
        avg_rr = (sum(rr_vals) / len(rr_vals)) if rr_vals else 0.0

        # Max Drawdown على منحنى R التراكمي
        peak = 0.0
        curve = 0.0
        max_dd_r = 0.0
        for t in closed:
            curve += float(t["r_multiple"] or 0.0)
            if curve > peak:
                peak = curve
            dd = peak - curve
            if dd > max_dd_r:
                max_dd_r = dd
        max_drawdown_pct = -max_dd_r * 1.0  # تقدير نسبي لوحدة المخاطرة (1R ≈ 1%)

        spot_r = sum(float(t["r_multiple"] or 0.0) for t in closed if t["market_type"] == "SPOT")
        futures_r = sum(float(t["r_multiple"] or 0.0) for t in closed if t["market_type"] == "FUTURES")

        by_symbol: dict[str, float] = {}
        for t in closed:
            sym = str(t["symbol"])
            by_symbol[sym] = by_symbol.get(sym, 0.0) + float(t["r_multiple"] or 0.0)

        best_symbol = max(by_symbol.items(), key=lambda x: x[1])[0] if by_symbol else "غير متاح"
        worst_symbol = min(by_symbol.items(), key=lambda x: x[1])[0] if by_symbol else "غير متاح"
        cancelled_or_expired = sum(1 for t in trades if t["status"] in {"INVALIDATED", "EXPIRED"})

        stats = {
            "date": date_str,
            "spot_found": spot_found,
            "futures_found": futures_found,
            "confirmed": confirmed,
            "wins": wins,
            "losses": losses,
            "breakeven": breakeven,
            "win_rate": win_rate,
            "total_pnl_pct": total_pnl_pct,
            "total_r": total_r,
            "profit_factor": profit_factor,
            "avg_rr": avg_rr,
            "max_drawdown_pct": max_drawdown_pct,
            "spot_r": spot_r,
            "futures_r": futures_r,
            "best_symbol": best_symbol,
            "worst_symbol": worst_symbol,
            "cancelled_or_expired": cancelled_or_expired,
        }

        if self.send_message(format_daily_report(stats)):
            self.storage.mark_daily_report_sent(date_str)
            return True
        return False
