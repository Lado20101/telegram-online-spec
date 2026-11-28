from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat()


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class Database:
    """Thread-safe SQLite storage for tracked Telegram users, status logs, and online sessions."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA foreign_keys = ON;")
            if str(self.db_path) != ":memory:":
                cur.execute("PRAGMA journal_mode = WAL;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tracked_users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    identifier TEXT NOT NULL UNIQUE,
                    telegram_id INTEGER UNIQUE,
                    username TEXT,
                    display_name TEXT,
                    custom_label TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    current_status TEXT NOT NULL DEFAULT 'unknown',
                    last_seen_at TEXT,
                    last_checked_at TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS status_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES tracked_users(id) ON DELETE CASCADE,
                    status TEXT NOT NULL,
                    event_time TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    source TEXT NOT NULL,
                    note TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_status_logs_user_time
                    ON status_logs(user_id, event_time DESC);

                CREATE TABLE IF NOT EXISTS online_sessions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id INTEGER NOT NULL REFERENCES tracked_users(id) ON DELETE CASCADE,
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    duration_seconds INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_online_sessions_user_time
                    ON online_sessions(user_id, started_at DESC);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- Settings ----

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )
            self._conn.commit()

    def delete_setting(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._conn.commit()

    def get_all_settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            return {r["key"]: r["value"] for r in rows}

    # ---- Tracked Users ----

    @staticmethod
    def normalize_identifier(raw: str) -> str:
        val = raw.strip()
        if val.startswith("https://t.me/") or val.startswith("http://t.me/"):
            val = "@" + val.split("t.me/", 1)[1].strip("/").split("?")[0]
        elif val.startswith("t.me/"):
            val = "@" + val.split("t.me/", 1)[1].strip("/").split("?")[0]
        if val.startswith("@"):
            return "@" + val[1:].lower()
        return val

    def add_user(self, identifier: str, display_name: Optional[str] = None) -> dict[str, Any]:
        norm = self.normalize_identifier(identifier)
        now_iso = to_iso(utc_now())
        custom_label = display_name.strip() if display_name and display_name.strip() else None
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO tracked_users(identifier, display_name, custom_label, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (norm, custom_label or norm, custom_label, now_iso),
            )
            self._conn.commit()
            return self.get_user(cur.lastrowid)  # type: ignore[return-value]

    def get_user(self, user_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tracked_users WHERE id = ?", (user_id,)).fetchone()
            return dict(row) if row else None

    def get_user_by_telegram_id(self, telegram_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM tracked_users WHERE telegram_id = ?", (telegram_id,)).fetchone()
            return dict(row) if row else None

    def list_users(self, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            sql = "SELECT * FROM tracked_users"
            if active_only:
                sql += " WHERE is_active = 1"
            sql += " ORDER BY id ASC"
            rows = self._conn.execute(sql).fetchall()
            return [dict(r) for r in rows]

    def update_user_resolved(
        self,
        user_id: int,
        telegram_id: int,
        username: Optional[str],
        display_name: Optional[str],
    ) -> None:
        with self._lock:
            user = self.get_user(user_id)
            if not user:
                return
            effective_name = user["custom_label"] or display_name or (f"@{username}" if username else user["identifier"])
            self._conn.execute(
                """
                UPDATE tracked_users
                SET telegram_id = ?, username = ?, display_name = ?, error_message = NULL
                WHERE id = ?
                """,
                (telegram_id, username, effective_name, user_id),
            )
            self._conn.commit()

    def set_user_error(self, user_id: int, error_message: Optional[str]) -> None:
        now_iso = to_iso(utc_now())
        with self._lock:
            self._conn.execute(
                "UPDATE tracked_users SET error_message = ?, last_checked_at = ? WHERE id = ?",
                (error_message, now_iso, user_id),
            )
            self._conn.commit()

    def toggle_user_active(self, user_id: int, is_active: bool) -> Optional[dict[str, Any]]:
        with self._lock:
            user = self.get_user(user_id)
            if not user:
                return None
            if not is_active:
                self._close_open_session_locked(user_id, utc_now(), "paused")
                self._conn.execute(
                    "UPDATE tracked_users SET is_active = 0, current_status = 'paused' WHERE id = ?",
                    (user_id,),
                )
            else:
                self._conn.execute(
                    "UPDATE tracked_users SET is_active = 1, current_status = 'unknown' WHERE id = ?",
                    (user_id,),
                )
            self._conn.commit()
            return self.get_user(user_id)

    def delete_user(self, user_id: int) -> bool:
        with self._lock:
            cur = self._conn.execute("DELETE FROM tracked_users WHERE id = ?", (user_id,))
            self._conn.commit()
            return cur.rowcount > 0

    # ---- Status & Session Recording ----

    def _close_open_session_locked(
        self,
        user_id: int,
        end_dt: datetime,
        source: str,
        log_close: bool = False,
        note: Optional[str] = None,
    ) -> None:
        open_row = self._conn.execute(
            "SELECT id, started_at FROM online_sessions WHERE user_id = ? AND ended_at IS NULL ORDER BY id DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        if not open_row:
            return
        start_dt = parse_iso(open_row["started_at"]) or end_dt
        clamped_end = end_dt if end_dt >= start_dt else start_dt
        duration = int((clamped_end - start_dt).total_seconds())
        end_iso = to_iso(clamped_end)
        self._conn.execute(
            "UPDATE online_sessions SET ended_at = ?, duration_seconds = ? WHERE id = ?",
            (end_iso, duration, open_row["id"]),
        )
        if log_close:
            now_iso = to_iso(utc_now())
            self._conn.execute(
                """
                INSERT INTO status_logs(user_id, status, event_time, recorded_at, source, note)
                VALUES (?, 'offline', ?, ?, ?, ?)
                """,
                (user_id, end_iso, now_iso, source, note),
            )

    def record_status_observation(
        self,
        user_id: int,
        status: str,
        event_time: Optional[datetime] = None,
        last_seen_at: Optional[datetime] = None,
        source: str = "poll",
        note: Optional[str] = None,
    ) -> bool:
        """
        Records a user's observed status.
        Returns True if the status changed from the previously stored status.
        """
        now_dt = utc_now()
        obs_dt = event_time or now_dt
        obs_iso = to_iso(obs_dt)
        now_iso = to_iso(now_dt)

        with self._lock:
            user = self.get_user(user_id)
            if not user:
                return False

            prev_status = user["current_status"]
            changed = prev_status != status

            seen_dt = last_seen_at
            if status == "online":
                seen_dt = obs_dt
            seen_iso = to_iso(seen_dt) if seen_dt else user["last_seen_at"]

            self._conn.execute(
                """
                UPDATE tracked_users
                SET current_status = ?, last_checked_at = ?, last_seen_at = ?, error_message = NULL
                WHERE id = ?
                """,
                (status, now_iso, seen_iso, user_id),
            )

            if status == "online":
                open_row = self._conn.execute(
                    "SELECT id FROM online_sessions WHERE user_id = ? AND ended_at IS NULL LIMIT 1",
                    (user_id,),
                ).fetchone()
                if not open_row:
                    self._conn.execute(
                        "INSERT INTO online_sessions(user_id, started_at) VALUES (?, ?)",
                        (user_id, obs_iso),
                    )
            else:
                self._close_open_session_locked(user_id, obs_dt, source, log_close=False)

            if changed:
                self._conn.execute(
                    """
                    INSERT INTO status_logs(user_id, status, event_time, recorded_at, source, note)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (user_id, status, obs_iso, now_iso, source, note),
                )

            self._conn.commit()
            return changed

    def close_all_open_sessions(self, source: str = "shutdown", note: str = "Остановка трекера") -> int:
        now_dt = utc_now()
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT user_id FROM online_sessions WHERE ended_at IS NULL"
            ).fetchall()
            for r in rows:
                uid = r["user_id"]
                self._close_open_session_locked(uid, now_dt, source, log_close=True, note=note)
                self._conn.execute(
                    "UPDATE tracked_users SET current_status = 'unknown' WHERE id = ? AND current_status = 'online'",
                    (uid,),
                )
            self._conn.commit()
            return len(rows)

    def recover_stale_sessions_on_startup(self) -> int:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT s.user_id, u.last_checked_at, s.started_at
                FROM online_sessions s
                JOIN tracked_users u ON u.id = s.user_id
                WHERE s.ended_at IS NULL
                """
            ).fetchall()
            for r in rows:
                end_dt = parse_iso(r["last_checked_at"]) or parse_iso(r["started_at"]) or utc_now()
                self._close_open_session_locked(
                    r["user_id"],
                    end_dt,
                    "recovery",
                    log_close=True,
                    note="Восстановление после предыдущего завершения работы",
                )
            self._conn.execute(
                "UPDATE tracked_users SET current_status = 'unknown' WHERE is_active = 1 AND current_status = 'online'"
            )
            self._conn.commit()
            return len(rows)

    # ---- Queries ----

    def query_logs(
        self,
        user_id: Optional[int] = None,
        status: Optional[str] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("l.user_id = ?")
            params.append(user_id)
        if status:
            clauses.append("l.status = ?")
            params.append(status)
        if date_from:
            clauses.append("l.event_time >= ?")
            params.append(date_from)
        if date_to:
            clauses.append("l.event_time <= ?")
            params.append(date_to)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS cnt FROM status_logs l {where}", params
            ).fetchone()["cnt"]
            rows = self._conn.execute(
                f"""
                SELECT l.*, COALESCE(u.display_name, u.identifier) AS user_label, u.username
                FROM status_logs l
                JOIN tracked_users u ON u.id = l.user_id
                {where}
                ORDER BY l.event_time DESC, l.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()
            return [dict(r) for r in rows], total

    def query_sessions(
        self,
        user_id: Optional[int] = None,
        date_from: Optional[str] = None,
        date_to: Optional[str] = None,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses: list[str] = []
        params: list[Any] = []
        if user_id is not None:
            clauses.append("s.user_id = ?")
            params.append(user_id)
        if date_from:
            clauses.append("(s.ended_at IS NULL OR s.ended_at >= ?)")
            params.append(date_from)
        if date_to:
            clauses.append("s.started_at <= ?")
            params.append(date_to)

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        now_dt = utc_now()
        with self._lock:
            total = self._conn.execute(
                f"SELECT COUNT(*) AS cnt FROM online_sessions s {where}", params
            ).fetchone()["cnt"]
            rows = self._conn.execute(
                f"""
                SELECT s.*, COALESCE(u.display_name, u.identifier) AS user_label, u.username
                FROM online_sessions s
                JOIN tracked_users u ON u.id = s.user_id
                {where}
                ORDER BY s.started_at DESC, s.id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

            items: list[dict[str, Any]] = []
            for r in rows:
                d = dict(r)
                is_active = d["ended_at"] is None
                if is_active:
                    start_dt = parse_iso(d["started_at"]) or now_dt
                    d["duration_seconds"] = max(0, int((now_dt - start_dt).total_seconds()))
                elif d["duration_seconds"] is None:
                    d["duration_seconds"] = 0
                d["is_active"] = is_active
                items.append(d)
            return items, total

    def get_sessions_in_range(
        self,
        user_id: Optional[int],
        range_start: datetime,
        range_end: datetime,
    ) -> list[dict[str, Any]]:
        start_iso = to_iso(range_start)
        end_iso = to_iso(range_end)
        clauses = ["(ended_at IS NULL OR ended_at >= ?)", "started_at <= ?"]
        params: list[Any] = [start_iso, end_iso]
        if user_id is not None:
            clauses.append("user_id = ?")
            params.append(user_id)
        where = "WHERE " + " AND ".join(clauses)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM online_sessions {where} ORDER BY started_at ASC",
                params,
            ).fetchall()
            return [dict(r) for r in rows]
