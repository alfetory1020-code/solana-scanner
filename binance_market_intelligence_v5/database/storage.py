import json
import sqlite3
from pathlib import Path
from typing import Any


VALID_STATUSES = {
    "open",
    "watching",
    "active",
    "new",
    "pending",
    "triggered",
    "closed",
}

REQUIRED_COLUMNS = {
    "symbol": "TEXT NOT NULL DEFAULT ''",
    "market_type": "TEXT NOT NULL DEFAULT 'spot'",
    "direction": "TEXT NOT NULL DEFAULT 'LONG'",
    "timeframe": "TEXT NOT NULL DEFAULT '1h'",
    "candle_close_time": "INTEGER NOT NULL DEFAULT 0",
    "score": "REAL NOT NULL DEFAULT 0",
    "entry_price": "REAL NOT NULL DEFAULT 0",
    "stop_loss": "REAL NOT NULL DEFAULT 0",
    "tp1": "REAL NOT NULL DEFAULT 0",
    "tp2": "REAL NOT NULL DEFAULT 0",
    "rr_tp1": "REAL NOT NULL DEFAULT 0",
    "reasons": "TEXT NOT NULL DEFAULT '[]'",
    "status": "TEXT NOT NULL DEFAULT 'open'",
    "alert_sent": "INTEGER NOT NULL DEFAULT 0",
    "created_at": "TEXT DEFAULT CURRENT_TIMESTAMP",
}


def _normalize_status(status: Any) -> str:
    normalized = str(status or "open").strip().lower()
    if normalized == "active":
        return "open"
    if normalized == "watch":
        return "watching"
    return normalized


class Storage:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    market_type TEXT NOT NULL,
                    direction TEXT NOT NULL,
                    timeframe TEXT NOT NULL,
                    candle_close_time INTEGER NOT NULL,
                    score REAL NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    rr_tp1 REAL NOT NULL,
                    reasons TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'open',
                    alert_sent INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )

            existing_cols = {
                row["name"] for row in conn.execute("PRAGMA table_info(signals)").fetchall()
            }
            for col_name, col_def in REQUIRED_COLUMNS.items():
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE signals ADD COLUMN {col_name} {col_def}")

            conn.execute(
                """
                CREATE UNIQUE INDEX IF NOT EXISTS idx_signals_unique
                ON signals(symbol, market_type, timeframe, candle_close_time)
                """
            )
            conn.commit()

    def save_signal(
        self,
        symbol: str,
        market_type: str,
        direction: str,
        timeframe: str,
        candle_close_time: int,
        score: float,
        entry_price: float,
        stop_loss: float,
        tp1: float,
        tp2: float,
        rr_tp1: float,
        reasons: Any,
        status: str = "open",
    ) -> int | None:
        normalized_status = _normalize_status(status)
        if normalized_status not in VALID_STATUSES:
            raise ValueError(f"حالة غير صالحة: {status}")

        reasons_json = (
            json.dumps(reasons, ensure_ascii=False)
            if not isinstance(reasons, str)
            else reasons
        )

        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO signals (
                    symbol, market_type, direction, timeframe, candle_close_time,
                    score, entry_price, stop_loss, tp1, tp2, rr_tp1, reasons, status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol,
                    market_type,
                    direction,
                    timeframe,
                    int(candle_close_time),
                    float(score),
                    float(entry_price),
                    float(stop_loss),
                    float(tp1),
                    float(tp2),
                    float(rr_tp1),
                    reasons_json,
                    normalized_status,
                ),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            return int(cur.lastrowid)

    def mark_alert_sent(self, signal_id: int, status: str) -> bool:
        normalized_status = _normalize_status(status)
        if normalized_status not in VALID_STATUSES:
            return False

        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE signals
                SET alert_sent = 1, status = ?
                WHERE id = ?
                """,
                (normalized_status, int(signal_id)),
            )
            conn.commit()
            return cur.rowcount > 0
