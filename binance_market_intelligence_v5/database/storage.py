import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from config import DB_PATH, ALLOWED_STATUSES


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Storage:
    def __init__(self, db_path: Path = DB_PATH):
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
                    score INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    entry_price REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    tp1 REAL NOT NULL,
                    tp2 REAL NOT NULL,
                    rr_tp1 REAL NOT NULL,
                    reasons_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(symbol, market_type, direction, timeframe, candle_close_time)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS alerts_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    signal_id INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    sent_at TEXT NOT NULL,
                    UNIQUE(signal_id, event_type),
                    FOREIGN KEY (signal_id) REFERENCES signals(id)
                )
                """
            )

    def save_signal(
        self,
        symbol: str,
        market_type: str,
        direction: str,
        timeframe: str,
        candle_close_time: int,
        score: int,
        entry_price: float,
        stop_loss: float,
        tp1: float,
        tp2: float,
        rr_tp1: float,
        reasons: list[str],
        status: str = "WATCHING",
    ) -> int | None:
        if status not in ALLOWED_STATUSES:
            raise ValueError(f"حالة غير صالحة: {status}")

        now = _utc_now()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO signals (
                    symbol, market_type, direction, timeframe, candle_close_time,
                    score, status, entry_price, stop_loss, tp1, tp2, rr_tp1,
                    reasons_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol, market_type, direction, timeframe, candle_close_time,
                    score, status, entry_price, stop_loss, tp1, tp2, rr_tp1,
                    json.dumps(reasons, ensure_ascii=False), now, now
                ),
            )
            return cursor.lastrowid if cursor.rowcount > 0 else None

    def update_status(self, signal_id: int, new_status: str) -> None:
        if new_status not in ALLOWED_STATUSES:
            raise ValueError(f"حالة غير صالحة: {new_status}")
        with self._connect() as conn:
            conn.execute(
                "UPDATE signals SET status = ?, updated_at = ? WHERE id = ?",
                (new_status, _utc_now(), signal_id),
            )

    def get_open_signals(self, market_type: str | None = None) -> list[dict]:
        open_states = ("WATCHING", "CONFIRMED", "ACTIVE", "TP1_HIT")
        placeholders = ",".join("?" for _ in open_states)
        query = f"SELECT * FROM signals WHERE status IN ({placeholders})"
        params = list(open_states)
        if market_type:
            query += " AND market_type = ?"
            params.append(market_type)

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [dict(row) for row in rows]

    def mark_alert_sent(self, signal_id: int, event_type: str) -> bool:
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO alerts_log (signal_id, event_type, sent_at) VALUES (?, ?, ?)",
                (signal_id, event_type, _utc_now()),
            )
            return cursor.rowcount > 0
