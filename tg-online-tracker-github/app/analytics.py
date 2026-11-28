from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.database import Database, parse_iso, to_iso, utc_now


def _overlap_seconds(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> float:
    start = max(a_start, b_start)
    end = min(a_end, b_end)
    if end <= start:
        return 0.0
    return (end - start).total_seconds()


def compute_user_chart_data(
    db: Database,
    user_id: int,
    days: int = 1,
    target_date: Optional[str] = None,
    tz_offset_minutes: int = 0,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """
    Build timeline segments and aggregated chart buckets (hourly for 1 day, daily for >1 day)
    aligned to the caller's local timezone offset.
    """
    current_utc = now or utc_now()
    user_tz = timezone(timedelta(minutes=tz_offset_minutes))
    local_now = current_utc.astimezone(user_tz)

    if target_date:
        parsed_day = datetime.strptime(target_date, "%Y-%m-%d").replace(tzinfo=user_tz)
        local_end = parsed_day + timedelta(days=1)
        local_start = local_end - timedelta(days=max(1, days))
    else:
        today_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        local_end = today_start + timedelta(days=1)
        local_start = local_end - timedelta(days=max(1, days))

    range_start_utc = local_start.astimezone(timezone.utc)
    range_end_utc = local_end.astimezone(timezone.utc)
    effective_now_utc = min(current_utc, range_end_utc)

    raw_sessions = db.get_sessions_in_range(user_id, range_start_utc, range_end_utc)

    intervals: list[tuple[datetime, datetime, bool]] = []
    for s in raw_sessions:
        s_start = parse_iso(s["started_at"])
        if not s_start:
            continue
        is_live = s["ended_at"] is None
        s_end = current_utc if is_live else (parse_iso(s["ended_at"]) or s_start)
        clamped_start = max(s_start, range_start_utc)
        clamped_end = min(s_end, effective_now_utc if is_live else range_end_utc)
        if clamped_end > clamped_start:
            intervals.append((clamped_start, clamped_end, is_live))

    total_seconds = int(sum((end - start).total_seconds() for start, end, _ in intervals))
    session_count = len(intervals)
    avg_session_seconds = int(total_seconds / session_count) if session_count else 0
    longest_session_seconds = int(max(((end - start).total_seconds() for start, end, _ in intervals), default=0))

    # Build 24h timeline segments for the end day (last 24h window in local time)
    timeline_day_start_local = local_end - timedelta(days=1)
    timeline_day_start_utc = timeline_day_start_local.astimezone(timezone.utc)
    timeline_day_end_utc = range_end_utc

    timeline_segments: list[dict[str, Any]] = []
    for s_start, s_end, is_live in intervals:
        if s_end <= timeline_day_start_utc or s_start >= timeline_day_end_utc:
            continue
        seg_start = max(s_start, timeline_day_start_utc)
        seg_end = min(s_end, timeline_day_end_utc)
        start_pct = ((seg_start - timeline_day_start_utc).total_seconds() / 86400.0) * 100.0
        width_pct = ((seg_end - seg_start).total_seconds() / 86400.0) * 100.0
        timeline_segments.append(
            {
                "started_at": to_iso(seg_start),
                "ended_at": to_iso(seg_end),
                "duration_seconds": int((seg_end - seg_start).total_seconds()),
                "start_pct": round(start_pct, 4),
                "width_pct": round(max(width_pct, 0.25), 4),
                "is_active": is_live,
            }
        )

    # Build bar chart buckets: hourly if days == 1, daily if days > 1
    buckets: list[dict[str, Any]] = []
    if days == 1:
        for hour in range(24):
            b_start_local = local_start + timedelta(hours=hour)
            b_end_local = b_start_local + timedelta(hours=1)
            b_start_utc = b_start_local.astimezone(timezone.utc)
            b_end_utc = b_end_local.astimezone(timezone.utc)
            sec = sum(_overlap_seconds(s, e, b_start_utc, b_end_utc) for s, e, _ in intervals)
            buckets.append(
                {
                    "label": f"{hour:02d}:00",
                    "seconds": int(round(sec)),
                    "minutes": round(sec / 60.0, 2),
                }
            )
        granularity = "hourly"
    else:
        for day_idx in range(days):
            b_start_local = local_start + timedelta(days=day_idx)
            b_end_local = b_start_local + timedelta(days=1)
            b_start_utc = b_start_local.astimezone(timezone.utc)
            b_end_utc = b_end_local.astimezone(timezone.utc)
            sec = sum(_overlap_seconds(s, e, b_start_utc, b_end_utc) for s, e, _ in intervals)
            buckets.append(
                {
                    "label": b_start_local.strftime("%d.%m"),
                    "seconds": int(round(sec)),
                    "minutes": round(sec / 60.0, 1),
                }
            )
        granularity = "daily"

    return {
        "user_id": user_id,
        "days": days,
        "date_label": timeline_day_start_local.strftime("%Y-%m-%d"),
        "range_start": to_iso(range_start_utc),
        "range_end": to_iso(range_end_utc),
        "granularity": granularity,
        "summary": {
            "total_seconds": total_seconds,
            "session_count": session_count,
            "avg_session_seconds": avg_session_seconds,
            "longest_session_seconds": longest_session_seconds,
        },
        "timeline_segments": timeline_segments,
        "buckets": buckets,
    }


def compute_today_online_map(
    db: Database,
    tz_offset_minutes: int = 0,
    now: Optional[datetime] = None,
) -> dict[int, int]:
    """Return {user_id: online_seconds_today} for all users."""
    current_utc = now or utc_now()
    user_tz = timezone(timedelta(minutes=tz_offset_minutes))
    local_now = current_utc.astimezone(user_tz)
    day_start_utc = local_now.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    day_end_utc = day_start_utc + timedelta(days=1)

    sessions = db.get_sessions_in_range(None, day_start_utc, day_end_utc)
    totals: dict[int, float] = {}
    for s in sessions:
        uid = s["user_id"]
        s_start = parse_iso(s["started_at"])
        if not s_start:
            continue
        is_live = s["ended_at"] is None
        s_end = current_utc if is_live else (parse_iso(s["ended_at"]) or s_start)
        sec = _overlap_seconds(s_start, s_end, day_start_utc, day_end_utc)
        totals[uid] = totals.get(uid, 0.0) + sec
    return {uid: int(round(val)) for uid, val in totals.items()}
