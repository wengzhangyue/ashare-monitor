"""SQLite persistence for A-share top/bottom alert history and cooldown deduplication."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3
from typing import Any

from .config import DB_PATH, ensure_dirs

LEVEL_SEVERITY = {
    "NEUTRAL": 0,
    "BOTTOM_WATCH": 1,
    "TOP_WATCH": 1,
    "BOTTOM_EXTREME": 2,
    "TOP_EXTREME": 2,
}


def _connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                index_code TEXT NOT NULL,
                index_name TEXT NOT NULL,
                level TEXT NOT NULL,
                direction TEXT NOT NULL,
                score REAL NOT NULL,
                close_price REAL NOT NULL,
                pct_change REAL,
                summary TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                channels_json TEXT NOT NULL,
                acknowledged INTEGER DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_alerts_code_time ON alerts(index_code, created_at DESC)"
        )
        conn.commit()


def should_emit_alert(
    index_code: str,
    level: str,
    trade_date: str,
    cooldown_hours: float = 12.0,
) -> bool:
    """Return True if this alert is new or escalated outside the cooldown window."""
    if level == "NEUTRAL":
        return False
    init_db()
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT created_at, trade_date, level
            FROM alerts
            WHERE index_code = ?
            ORDER BY id DESC
            LIMIT 1
            """,
            (index_code,),
        ).fetchone()
    if row is None:
        return True

    prev_level = str(row["level"])
    prev_trade_date = str(row["trade_date"])
    prev_time = dt.datetime.fromisoformat(str(row["created_at"]))

    # Always emit if alert escalated (e.g. WATCH -> EXTREME) or direction flipped.
    if LEVEL_SEVERITY.get(level, 0) > LEVEL_SEVERITY.get(prev_level, 0):
        return True
    if prev_level.split("_")[0] != level.split("_")[0]:
        return True

    # Same trade date and same or lower severity: suppress duplicate.
    if prev_trade_date == trade_date:
        return False

    elapsed_hours = (dt.datetime.now() - prev_time).total_seconds() / 3600.0
    return elapsed_hours >= max(0.0, float(cooldown_hours))


def record_alert(
    *,
    trade_date: str,
    index_code: str,
    index_name: str,
    level: str,
    direction: str,
    score: float,
    close_price: float,
    pct_change: float | None,
    summary: str,
    tags: list[str],
    channel_results: dict[str, Any],
) -> dict[str, Any]:
    init_db()
    now_iso = dt.datetime.now().isoformat(timespec="seconds")
    with _connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO alerts (
                created_at, trade_date, index_code, index_name, level, direction,
                score, close_price, pct_change, summary, tags_json, channels_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                now_iso,
                trade_date,
                index_code,
                index_name,
                level,
                direction,
                round(float(score), 2),
                round(float(close_price), 2),
                None if pct_change is None else round(float(pct_change), 2),
                summary,
                json.dumps(tags, ensure_ascii=False),
                json.dumps(channel_results, ensure_ascii=False),
            ),
        )
        conn.commit()
        alert_id = cur.lastrowid

    return {
        "id": alert_id,
        "created_at": now_iso,
        "trade_date": trade_date,
        "index_code": index_code,
        "index_name": index_name,
        "level": level,
        "direction": direction,
        "score": round(float(score), 2),
        "close_price": round(float(close_price), 2),
        "pct_change": pct_change,
        "summary": summary,
        "tags": tags,
        "channels": channel_results,
        "acknowledged": False,
    }


def list_alerts(
    limit: int = 100,
    direction: str | None = None,
    index_code: str | None = None,
) -> list[dict[str, Any]]:
    init_db()
    clauses: list[str] = []
    params: list[Any] = []
    if direction in ("BOTTOM", "TOP"):
        clauses.append("direction = ?")
        params.append(direction)
    if index_code:
        clauses.append("index_code = ?")
        params.append(index_code)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(max(1, min(int(limit), 500)))

    with _connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM alerts {where} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()

    out: list[dict[str, Any]] = []
    for r in rows:
        out.append({
            "id": r["id"],
            "created_at": r["created_at"],
            "trade_date": r["trade_date"],
            "index_code": r["index_code"],
            "index_name": r["index_name"],
            "level": r["level"],
            "direction": r["direction"],
            "score": r["score"],
            "close_price": r["close_price"],
            "pct_change": r["pct_change"],
            "summary": r["summary"],
            "tags": json.loads(r["tags_json"] or "[]"),
            "channels": json.loads(r["channels_json"] or "{}"),
            "acknowledged": bool(r["acknowledged"]),
        })
    return out


def clear_alerts() -> int:
    init_db()
    with _connect() as conn:
        cur = conn.execute("DELETE FROM alerts")
        conn.commit()
        return int(cur.rowcount)
