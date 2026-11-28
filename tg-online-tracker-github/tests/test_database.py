from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.database import Database


def test_add_toggle_and_delete_user(tmp_path):
    db = Database(tmp_path / "test.db")
    try:
        user = db.add_user("https://t.me/TestUser", "Тест")
        assert user["identifier"] == "@testuser"
        assert user["display_name"] == "Тест"
        assert user["is_active"] == 1

        toggled = db.toggle_user_active(user["id"], False)
        assert toggled is not None
        assert toggled["is_active"] == 0
        assert toggled["current_status"] == "paused"

        assert db.delete_user(user["id"]) is True
        assert db.get_user(user["id"]) is None
    finally:
        db.close()


def test_online_session_lifecycle_and_logs(tmp_path):
    db = Database(tmp_path / "test.db")
    try:
        user = db.add_user("@alice", "Алиса")
        t0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(minutes=5)
        t2 = t1 + timedelta(minutes=10)

        changed1 = db.record_status_observation(user["id"], "online", event_time=t0, source="event")
        assert changed1 is True

        # Repeated online observation must not duplicate logs or open second session
        changed_dup = db.record_status_observation(user["id"], "online", event_time=t0 + timedelta(seconds=30), source="poll")
        assert changed_dup is False

        sessions, s_total = db.query_sessions(user_id=user["id"])
        assert s_total == 1
        assert sessions[0]["is_active"] is True

        changed2 = db.record_status_observation(user["id"], "offline", event_time=t1, last_seen_at=t1, source="event")
        assert changed2 is True

        sessions, _ = db.query_sessions(user_id=user["id"])
        assert len(sessions) == 1
        assert sessions[0]["is_active"] is False
        assert sessions[0]["duration_seconds"] == 300

        # Second session then shutdown recovery
        db.record_status_observation(user["id"], "online", event_time=t2, source="event")
        closed_count = db.close_all_open_sessions(source="shutdown")
        assert closed_count == 1

        logs, l_total = db.query_logs(user_id=user["id"])
        assert l_total == 4
        assert [l["status"] for l in logs] == ["offline", "online", "offline", "online"]
    finally:
        db.close()
