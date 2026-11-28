from __future__ import annotations

import csv
import io
import logging
import sqlite3
from contextlib import asynccontextmanager
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.analytics import compute_today_online_map, compute_user_chart_data
from app.config import DB_PATH, SESSION_PATH, STATIC_DIR
from app.database import Database
from app.models import (
    OnlineSessionOut,
    PollIntervalIn,
    StatusLogOut,
    TelegramAuthStatusOut,
    TelegramCodeIn,
    TelegramConfigIn,
    TelegramPasswordIn,
    UserCreate,
    UserOut,
    UserToggle,
)
from app.tracker import TelegramTracker

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")


class ConnectionManager:
    def __init__(self) -> None:
        self._connections: set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._connections.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._connections.discard(ws)

    async def broadcast(self, message: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._connections):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.discard(ws)


def create_app(
    db: Optional[Database] = None,
    tracker: Optional[TelegramTracker] = None,
    enable_lifespan_tracker: bool = True,
) -> FastAPI:
    database = db or Database(DB_PATH)
    ws_manager = ConnectionManager()
    tg_tracker = tracker or TelegramTracker(database, session_path=SESSION_PATH, on_change=ws_manager.broadcast)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if enable_lifespan_tracker:
            await tg_tracker.start()
        try:
            yield
        finally:
            if enable_lifespan_tracker:
                await tg_tracker.stop()
            if db is None:
                database.close()

    app = FastAPI(title="Telegram Online Tracker", version="1.0.0", lifespan=lifespan)
    app.state.db = database
    app.state.tracker = tg_tracker
    app.state.ws_manager = ws_manager

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    # ---- Telegram Auth & Settings ----

    @app.get("/api/telegram/status", response_model=TelegramAuthStatusOut)
    async def get_telegram_status() -> dict[str, Any]:
        return tg_tracker.get_auth_status()

    @app.post("/api/telegram/configure", response_model=TelegramAuthStatusOut)
    async def configure_telegram(body: TelegramConfigIn) -> dict[str, Any]:
        return await tg_tracker.configure_and_connect(
            api_id=body.api_id,
            api_hash=body.api_hash,
            phone=body.phone,
            poll_interval_sec=body.poll_interval_sec,
        )

    @app.post("/api/telegram/code", response_model=TelegramAuthStatusOut)
    async def submit_telegram_code(body: TelegramCodeIn) -> dict[str, Any]:
        try:
            return await tg_tracker.submit_code(body.code)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/telegram/password", response_model=TelegramAuthStatusOut)
    async def submit_telegram_password(body: TelegramPasswordIn) -> dict[str, Any]:
        try:
            return await tg_tracker.submit_password(body.password)
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/telegram/logout", response_model=TelegramAuthStatusOut)
    async def logout_telegram() -> dict[str, Any]:
        return await tg_tracker.logout()

    @app.post("/api/telegram/poll")
    async def poll_now() -> dict[str, str]:
        if tg_tracker.state != "connected":
            raise HTTPException(status_code=400, detail="Клиент Telegram не подключен")
        await tg_tracker.poll_once()
        return {"status": "ok"}

    @app.post("/api/telegram/poll-interval")
    async def update_poll_interval(body: PollIntervalIn) -> dict[str, Any]:
        database.set_setting("poll_interval_sec", str(body.poll_interval_sec))
        tg_tracker.trigger_poll_now()
        return {"poll_interval_sec": body.poll_interval_sec}

    # ---- Tracked Users CRUD ----

    @app.get("/api/users", response_model=list[UserOut])
    async def list_users(tz_offset: int = Query(0, ge=-720, le=840)) -> list[dict[str, Any]]:
        users = database.list_users()
        today_map = compute_today_online_map(database, tz_offset_minutes=tz_offset)
        result = []
        for u in users:
            result.append(
                {
                    **u,
                    "is_active": bool(u["is_active"]),
                    "today_online_seconds": today_map.get(u["id"], 0),
                }
            )
        return result

    @app.post("/api/users", response_model=UserOut, status_code=201)
    async def add_user(body: UserCreate) -> dict[str, Any]:
        try:
            user = database.add_user(body.identifier, body.display_name)
        except sqlite3.IntegrityError as exc:
            raise HTTPException(status_code=409, detail="Этот пользователь уже добавлен") from exc
        tg_tracker.trigger_poll_now()
        await ws_manager.broadcast({"type": "refresh"})
        return {**user, "is_active": bool(user["is_active"]), "today_online_seconds": 0}

    @app.patch("/api/users/{user_id}", response_model=UserOut)
    async def toggle_user(user_id: int, body: UserToggle) -> dict[str, Any]:
        user = database.toggle_user_active(user_id, body.is_active)
        if not user:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        if body.is_active:
            tg_tracker.trigger_poll_now()
        await ws_manager.broadcast({"type": "refresh"})
        today_map = compute_today_online_map(database)
        return {**user, "is_active": bool(user["is_active"]), "today_online_seconds": today_map.get(user["id"], 0)}

    @app.delete("/api/users/{user_id}")
    async def delete_user(user_id: int) -> dict[str, Any]:
        deleted = database.delete_user(user_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        await ws_manager.broadcast({"type": "refresh"})
        return {"deleted": True, "user_id": user_id}

    # ---- Charts & Logs ----

    @app.get("/api/users/{user_id}/chart")
    async def get_user_chart(
        user_id: int,
        days: int = Query(1, ge=1, le=30),
        date: Optional[str] = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        tz_offset: int = Query(0, ge=-720, le=840),
    ) -> dict[str, Any]:
        user = database.get_user(user_id)
        if not user:
            raise HTTPException(status_code=404, detail="Пользователь не найден")
        return compute_user_chart_data(
            database,
            user_id=user_id,
            days=days,
            target_date=date,
            tz_offset_minutes=tz_offset,
        )

    @app.get("/api/logs")
    async def get_logs(
        user_id: Optional[int] = Query(None),
        status: Optional[str] = Query(None),
        date_from: Optional[str] = Query(None),
        date_to: Optional[str] = Query(None),
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        items, total = database.query_logs(
            user_id=user_id,
            status=status,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return {"items": [StatusLogOut(**i).model_dump() for i in items], "total": total}

    @app.get("/api/sessions")
    async def get_sessions(
        user_id: Optional[int] = Query(None),
        date_from: Optional[str] = Query(None),
        date_to: Optional[str] = Query(None),
        limit: int = Query(200, ge=1, le=1000),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        items, total = database.query_sessions(
            user_id=user_id,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return {"items": [OnlineSessionOut(**i).model_dump() for i in items], "total": total}

    @app.get("/api/export/csv")
    async def export_csv(
        mode: str = Query("sessions", pattern="^(sessions|logs)$"),
        user_id: Optional[int] = Query(None),
    ) -> StreamingResponse:
        buf = io.StringIO()
        buf.write("\ufeff")  # UTF-8 BOM for Excel on Windows
        writer = csv.writer(buf, delimiter=";")

        if mode == "sessions":
            items, _ = database.query_sessions(user_id=user_id, limit=10000)
            writer.writerow(["ID", "Пользователь", "Username", "Начало (UTC)", "Конец (UTC)", "Длительность (сек)", "Активна"])
            for s in items:
                writer.writerow([
                    s["id"],
                    s["user_label"],
                    s["username"] or "",
                    s["started_at"],
                    s["ended_at"] or "",
                    s["duration_seconds"],
                    "Да" if s["is_active"] else "Нет",
                ])
            filename = "telegram_online_sessions.csv"
        else:
            items, _ = database.query_logs(user_id=user_id, limit=10000)
            writer.writerow(["ID", "Пользователь", "Username", "Статус", "Время события (UTC)", "Записано (UTC)", "Источник", "Примечание"])
            for l in items:
                writer.writerow([
                    l["id"],
                    l["user_label"],
                    l["username"] or "",
                    l["status"],
                    l["event_time"],
                    l["recorded_at"],
                    l["source"],
                    l["note"] or "",
                ])
            filename = "telegram_online_logs.csv"

        buf.seek(0)
        return StreamingResponse(
            iter([buf.getvalue()]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.websocket("/ws")
    async def websocket_endpoint(ws: WebSocket) -> None:
        await ws_manager.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(ws)
        except Exception:
            ws_manager.disconnect(ws)

    return app


app = create_app()
