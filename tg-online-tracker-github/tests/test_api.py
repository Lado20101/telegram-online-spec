from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from telethon.tl.types import UserStatusOffline, UserStatusOnline, UserStatusRecently

from app.database import Database
from app.main import create_app
from app.tracker import TelegramTracker, parse_telethon_status


def test_parse_telethon_status():
    now = datetime(2026, 11, 28, 12, 0, 0, tzinfo=timezone.utc)
    st_on, _, _ = parse_telethon_status(UserStatusOnline(expires=now + timedelta(minutes=5)))
    assert st_on == "online"

    st_off, ev_off, seen_off = parse_telethon_status(UserStatusOffline(was_online=now))
    assert st_off == "offline"
    assert ev_off == now
    assert seen_off == now

    st_rec, _, _ = parse_telethon_status(UserStatusRecently())
    assert st_rec == "recently"


def test_api_crud_chart_logs_and_csv(tmp_path):
    db = Database(tmp_path / "api.db")
    tracker = TelegramTracker(db, session_path=tmp_path / "sess")
    app = create_app(db=db, tracker=tracker, enable_lifespan_tracker=False)

    with TestClient(app) as client:
        # Index page served
        resp = client.get("/")
        assert resp.status_code == 200
        assert "TG Online Tracker" in resp.text

        # Auth status initial
        auth = client.get("/api/telegram/status")
        assert auth.status_code == 200
        assert auth.json()["state"] == "not_configured"

        # Add user
        create = client.post("/api/users", json={"identifier": "@ivan_dev", "display_name": "Иван"})
        assert create.status_code == 201
        uid = create.json()["id"]

        # Duplicate rejected
        dup = client.post("/api/users", json={"identifier": "@ivan_dev"})
        assert dup.status_code == 409

        # Record sample online & offline events directly in DB
        t0 = datetime.now(timezone.utc) - timedelta(minutes=15)
        t1 = t0 + timedelta(minutes=5)
        db.record_status_observation(uid, "online", event_time=t0, source="event")
        db.record_status_observation(uid, "offline", event_time=t1, last_seen_at=t1, source="event")

        users = client.get("/api/users?tz_offset=180").json()
        assert len(users) == 1
        assert users[0]["today_online_seconds"] >= 300

        chart = client.get(f"/api/users/{uid}/chart?days=1&tz_offset=180")
        assert chart.status_code == 200
        assert chart.json()["summary"]["total_seconds"] >= 300

        sessions = client.get(f"/api/sessions?user_id={uid}").json()
        assert sessions["total"] == 1
        assert sessions["items"][0]["duration_seconds"] == 300

        logs = client.get(f"/api/logs?user_id={uid}").json()
        assert logs["total"] == 2

        csv_resp = client.get(f"/api/export/csv?mode=sessions&user_id={uid}")
        assert csv_resp.status_code == 200
        assert "Иван" in csv_resp.text

        # Pause & delete
        pause = client.patch(f"/api/users/{uid}", json={"is_active": False})
        assert pause.status_code == 200
        assert pause.json()["is_active"] is False

        delete = client.delete(f"/api/users/{uid}")
        assert delete.status_code == 200
        assert client.get("/api/users").json() == []
    db.close()
