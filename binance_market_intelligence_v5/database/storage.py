import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_uid TEXT UNIQUE NOT NULL,
                symbol TEXT NOT NULL,
                market_type TEXT NOT NULL,
                direction TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                status TEXT NOT NULL,
                score INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                tp1 REAL NOT NULL,
                tp2 REAL NOT NULL,
                rr_tp1 REAL,
                leverage REAL DEFAULT 1.0,
                fee_rate REAL DEFAULT 0.0005,
                funding_acc REAL DEFAULT 0.0,
                candle_close_time INTEGER NOT NULL,
                expires_at INTEGER,
                discovered_at TEXT NOT NULL,
                activated_at TEXT,
                tp1_at TEXT,
                closed_at TEXT,
                exit_price REAL,
                exit_reason TEXT,
                pnl_pct REAL,
                r_multiple REAL,
                meta_json TEXT
            );

            CREATE TABLE IF NOT EXISTS alert_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_uid TEXT NOT NULL,
                event_type TEXT NOT NULL,
                state_fingerprint TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                UNIQUE(trade_uid, event_type, state_fingerprint)
            );

            CREATE TABLE IF NOT EXISTS daily_reports (
                report_date TEXT PRIMARY KEY,
                sent_at TEXT NOT NULL
            );
            """
        )
        self.conn.commit()

    def upsert_trade(self, trade: dict[str, Any]) -> tuple[str, bool]:
        trade_uid = trade["trade_uid"]
        row = self.conn.execute(
            "SELECT status FROM paper_trades WHERE trade_uid = ?", (trade_uid,)
        ).fetchone()
        if row:
            return str(row["status"]), False

        now = _utc_now_iso()
        initial_status = str(trade.get("status", "WATCHING")).upper()
        self.conn.execute(
            """
            INSERT INTO paper_trades (
                trade_uid, symbol, market_type, direction, timeframe, status,
                score, entry_price, stop_loss, tp1, tp2, rr_tp1,
                leverage, fee_rate, funding_acc, candle_close_time, expires_at,
                discovered_at, meta_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade_uid,
                trade["symbol"],
                trade["market_type"].upper(),
                trade["direction"].upper(),
                trade.get("timeframe", "1h"),
                initial_status,
                int(trade.get("score", 0)),
                float(trade["entry_price"]),
                float(trade["stop_loss"]),
                float(trade["tp1"]),
                float(trade["tp2"]),
                trade.get("rr_tp1"),
                float(trade.get("leverage", 1.0)),
                float(trade.get("fee_rate", 0.0005)),
                float(trade.get("funding_acc", 0.0)),
                int(trade["candle_close_time"]),
                trade.get("expires_at"),
                now,
                json.dumps(trade.get("meta", {}), ensure_ascii=False),
            ),
        )
        self.conn.commit()
        return initial_status, True

    def transition_trade(
        self,
        trade_uid: str,
        new_status: str,
        *,
        exit_price: Optional[float] = None,
        exit_reason: Optional[str] = None,
        pnl_pct: Optional[float] = None,
        r_multiple: Optional[float] = None,
        funding_delta: float = 0.0,
    ) -> bool:
        now = _utc_now_iso()
        row = self.conn.execute(
            "SELECT status, funding_acc FROM paper_trades WHERE trade_uid = ?", (trade_uid,)
        ).fetchone()
        if not row:
            return False
        prev_status = str(row["status"])
        if prev_status == new_status:
            return False

        funding_acc = float(row["funding_acc"] or 0.0) + float(funding_delta)
        activated_sql = ", activated_at = COALESCE(activated_at, ?)" if new_status == "ACTIVE" else ""
        tp1_sql = ", tp1_at = COALESCE(tp1_at, ?)" if new_status == "TP1_HIT" else ""
        closed_sql = (
            ", closed_at = COALESCE(closed_at, ?)"
            if new_status.startswith("CLOSED_") or new_status in {"INVALIDATED", "EXPIRED"}
            else ""
        )

        params: list[Any] = [new_status, funding_acc]
        if activated_sql:
            params.append(now)
        if tp1_sql:
            params.append(now)
        if closed_sql:
            params.append(now)
        params.extend([exit_price, exit_reason, pnl_pct, r_multiple, trade_uid])

        self.conn.execute(
            f"""
            UPDATE paper_trades
            SET status = ?, funding_acc = ?
                {activated_sql}
                {tp1_sql}
                {closed_sql},
                exit_price = COALESCE(?, exit_price),
                exit_reason = COALESCE(?, exit_reason),
                pnl_pct = COALESCE(?, pnl_pct),
                r_multiple = COALESCE(?, r_multiple)
            WHERE trade_uid = ?
            """,
            params,
        )
        self.conn.commit()
        return True

    def can_send_event(self, trade_uid: str, event_type: str, fingerprint: str) -> bool:
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO alert_events (trade_uid, event_type, state_fingerprint, sent_at)
            VALUES (?, ?, ?, ?)
            """,
            (trade_uid, event_type, fingerprint, _utc_now_iso()),
        )
        self.conn.commit()
        return cur.rowcount > 0

    def get_trades_for_date(self, date_prefix_utc: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM paper_trades WHERE discovered_at LIKE ? OR closed_at LIKE ?",
            (f"{date_prefix_utc}%", f"{date_prefix_utc}%"),
        ).fetchall()
        return [dict(r) for r in rows]

    def was_daily_report_sent(self, report_date: str) -> bool:
        return (
            self.conn.execute(
                "SELECT 1 FROM daily_reports WHERE report_date = ?", (report_date,)
            ).fetchone()
            is not None
        )

    def mark_daily_report_sent(self, report_date: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO daily_reports (report_date, sent_at) VALUES (?, ?)",
            (report_date, _utc_now_iso()),
        )
        self.conn.commit()
