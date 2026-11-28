from __future__ import annotations

from datetime import datetime, timedelta, timezone

from app.analytics import compute_today_online_map, compute_user_chart_data
from app.database import Database


def test_chart_hourly_and_multiday_aggregation(tmp_path):
    db = Database(tmp_path / "analytics.db")
    try:
        user = db.add_user("@bob", "Боб")
        # 2026-11-28 12:15 UTC -> 15:15 in UTC+3 (tz_offset=180)
        start = datetime(2026, 11, 28, 12, 15, 0, tzinfo=timezone.utc)
        end = start + timedelta(minutes=30)
        db.record_status_observation(user["id"], "online", event_time=start, source="event")
        db.record_status_observation(user["id"], "offline", event_time=end, last_seen_at=end, source="event")

        now_ref = datetime(2026, 11, 28, 16, 0, 0, tzinfo=timezone.utc)
        chart_1d = compute_user_chart_data(
            db,
            user_id=user["id"],
            days=1,
            target_date="2026-11-28",
            tz_offset_minutes=180,
            now=now_ref,
        )
        assert chart_1d["granularity"] == "hourly"
        assert chart_1d["summary"]["total_seconds"] == 1800
        assert chart_1d["summary"]["session_count"] == 1
        assert len(chart_1d["timeline_segments"]) == 1
        assert chart_1d["buckets"][15]["seconds"] == 1800
        assert chart_1d["buckets"][15]["minutes"] == 30.0

        chart_7d = compute_user_chart_data(
            db,
            user_id=user["id"],
            days=7,
            target_date="2026-11-28",
            tz_offset_minutes=180,
            now=now_ref,
        )
        assert chart_7d["granularity"] == "daily"
        assert len(chart_7d["buckets"]) == 7
        assert chart_7d["buckets"][-1]["label"] == "28.11"
        assert chart_7d["buckets"][-1]["seconds"] == 1800

        today_map = compute_today_online_map(db, tz_offset_minutes=180, now=now_ref)
        assert today_map[user["id"]] == 1800
    finally:
        db.close()
