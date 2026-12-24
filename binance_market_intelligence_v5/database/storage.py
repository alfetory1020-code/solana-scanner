import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

OPEN_STATUSES = ("WATCHING", "CONFIRMED", "ACTIVE", "TP1_HIT")

# الانتقالات المسموحة: الصفقة المغلقة لا تُفتح ولا تُعدَّل
ALLOWED_TRANSITIONS = {
    "WATCHING": {"ACTIVE", "EXPIRED", "INVALIDATED"},
    "CONFIRMED": {"ACTIVE"},
    "ACTIVE": {"TP1_HIT", "CLOSED_TP2", "CLOSED_SL"},
    "TP1_HIT": {"CLOSED_TP2", "CLOSED_SL"},
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, timeout=30)
        self.conn.row_factory = sqlite3.Row
        # ملف واحد فقط (بدون WAL) حتى يحفظه GitHub Actions كاملًا
        self.conn.execute("PRAGMA journal_mode=DELETE")
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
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

            CREATE TABLE IF NOT EXISTS outbox (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_trades_status ON paper_trades(status);
            """
        )
        self.conn.commit()

    def queue_message(self, text: str) -> None:
        now = int(datetime.now(timezone.utc).timestamp())
        self.conn.execute("INSERT INTO outbox (text, created_at) VALUES (?, ?)", (text, now))
        self.conn.commit()

    def pending_messages(self, max_age_seconds: int = 86400) -> list[tuple[int, str]]:
        """الرسائل المنتظرة بالترتيب، مع حذف ما صار قديمًا."""
        cutoff = int(datetime.now(timezone.utc).timestamp()) - max_age_seconds
        self.conn.execute("DELETE FROM outbox WHERE created_at < ?", (cutoff,))
        self.conn.commit()
        rows = self.conn.execute("SELECT id, text FROM outbox ORDER BY id").fetchall()
        return [(r["id"], r["text"]) for r in rows]

    def delete_message(self, message_id: int) -> None:
        self.conn.execute("DELETE FROM outbox WHERE id = ?", (message_id,))
        self.conn.commit()

    def has_open_trade(self, trade: dict[str, Any]) -> bool:
        """هل توجد صفقة مفتوحة لنفس العملة والسوق والاتجاه والإطار؟"""
        marks = ",".join("?" * len(OPEN_STATUSES))
        row = self.conn.execute(
            f"""SELECT 1 FROM paper_trades
                WHERE symbol = ? AND market_type = ? AND direction = ? AND timeframe = ?
                  AND status IN ({marks}) LIMIT 1""",
            (
                trade["symbol"],
                trade["market_type"].upper(),
                trade["direction"].upper(),
                trade.get("timeframe", "1h"),
                *OPEN_STATUSES,
            ),
        ).fetchone()
        return row is not None

    def upsert_trade(self, trade: dict[str, Any]) -> tuple[str, bool]:
        """يضيف الصفقة إن لم تكن موجودة (لا يحدّث الموجودة)."""
        initial_status = str(trade.get("status", "WATCHING")).upper()
        cur = self.conn.execute(
            """
            INSERT OR IGNORE INTO paper_trades (
                trade_uid, symbol, market_type, direction, timeframe, status,
                score, entry_price, stop_loss, tp1, tp2, rr_tp1,
                leverage, fee_rate, funding_acc, candle_close_time, expires_at,
                discovered_at, meta_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trade["trade_uid"],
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
                _utc_now_iso(),
                json.dumps(trade.get("meta", {}), ensure_ascii=False),
            ),
        )
        self.conn.commit()
        if cur.rowcount:
            return initial_status, True
        row = self.conn.execute(
            "SELECT status FROM paper_trades WHERE trade_uid = ?", (trade["trade_uid"],)
        ).fetchone()
        return str(row["status"]), False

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
        row = self.conn.execute(
            "SELECT status FROM paper_trades WHERE trade_uid = ?", (trade_uid,)
        ).fetchone()
        if not row or new_status not in ALLOWED_TRANSITIONS.get(row["status"], set()):
            return False

        now = _utc_now_iso()
        is_closing = new_status.startswith("CLOSED_") or new_status in {"INVALIDATED", "EXPIRED"}
        cur = self.conn.execute(
            """
            UPDATE paper_trades
            SET status = ?,
                funding_acc = COALESCE(funding_acc, 0) + ?,
                activated_at = COALESCE(activated_at, ?),
                tp1_at = COALESCE(tp1_at, ?),
                closed_at = COALESCE(closed_at, ?),
                exit_price = COALESCE(?, exit_price),
                exit_reason = COALESCE(?, exit_reason),
                pnl_pct = COALESCE(?, pnl_pct),
                r_multiple = COALESCE(?, r_multiple)
            WHERE trade_uid = ? AND status = ?
            """,
            (
                new_status,
                float(funding_delta),
                now if new_status == "ACTIVE" else None,
                now if new_status == "TP1_HIT" else None,
                now if is_closing else None,
                exit_price,
                exit_reason,
                pnl_pct,
                r_multiple,
                trade_uid,
                row["status"],
            ),
        )
        self.conn.commit()
        return cur.rowcount > 0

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
        like = f"{date_prefix_utc}%"
        rows = self.conn.execute(
            """SELECT * FROM paper_trades
               WHERE discovered_at LIKE ? OR activated_at LIKE ? OR closed_at LIKE ?""",
            (like, like, like),
        ).fetchall()
        return [dict(r) for r in rows]

    def was_daily_report_sent(self, report_date: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM daily_reports WHERE report_date = ?", (report_date,)
        ).fetchone()
        return row is not None

    def mark_daily_report_sent(self, report_date: str) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO daily_reports (report_date, sent_at) VALUES (?, ?)",
            (report_date, _utc_now_iso()),
        )
        self.conn.commit()
