from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from telethon import TelegramClient, events
from telethon.errors import (
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    SessionPasswordNeededError,
)
from telethon.tl.functions.users import GetUsersRequest
from telethon.tl.types import (
    User,
    UserStatusEmpty,
    UserStatusLastMonth,
    UserStatusLastWeek,
    UserStatusOffline,
    UserStatusOnline,
    UserStatusRecently,
)

from app.config import DEFAULT_POLL_INTERVAL, SESSION_PATH
from app.database import Database, utc_now

logger = logging.getLogger("tg_tracker")


def parse_telethon_status(status_obj: Any) -> tuple[str, datetime, Optional[datetime]]:
    """
    Map a Telethon UserStatus* object to (status_name, event_time, last_seen_at).
    """
    now = utc_now()
    if isinstance(status_obj, UserStatusOnline):
        return "online", now, now
    if isinstance(status_obj, UserStatusOffline):
        was_online = status_obj.was_online
        if was_online is not None:
            if was_online.tzinfo is None:
                was_online = was_online.replace(tzinfo=timezone.utc)
            else:
                was_online = was_online.astimezone(timezone.utc)
        return "offline", was_online or now, was_online
    if isinstance(status_obj, UserStatusRecently):
        return "recently", now, None
    if isinstance(status_obj, UserStatusLastWeek):
        return "last_week", now, None
    if isinstance(status_obj, UserStatusLastMonth):
        return "last_month", now, None
    if status_obj is None or isinstance(status_obj, UserStatusEmpty):
        return "hidden", now, None
    return "hidden", now, None


def format_user_display_name(entity: User) -> str:
    parts = [p for p in (entity.first_name, entity.last_name) if p]
    if parts:
        return " ".join(parts)
    if entity.username:
        return f"@{entity.username}"
    return str(entity.id)


class TelegramTracker:
    """
    Manages Telethon MTProto connection, web-driven authorization, real-time
    UserUpdate listening, and periodic GetUsersRequest polling.
    """

    def __init__(
        self,
        db: Database,
        session_path: Path | str = SESSION_PATH,
        on_change: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
    ) -> None:
        self.db = db
        self.session_path = Path(session_path)
        self.session_path.parent.mkdir(parents=True, exist_ok=True)
        self.on_change = on_change

        self._client: Optional[TelegramClient] = None
        self._poll_task: Optional[asyncio.Task[None]] = None
        self._poll_wakeup = asyncio.Event()
        self._lock = asyncio.Lock()

        self.state: str = "not_configured"
        self.last_error: Optional[str] = None
        self.account_name: Optional[str] = None
        self.account_username: Optional[str] = None
        self._phone_code_hash: Optional[str] = None

    def get_poll_interval(self) -> int:
        raw = self.db.get_setting("poll_interval_sec")
        if raw and raw.isdigit():
            return max(5, min(300, int(raw)))
        return DEFAULT_POLL_INTERVAL

    def get_auth_status(self) -> dict[str, Any]:
        api_id_raw = self.db.get_setting("api_id") or os.getenv("TG_API_ID")
        api_hash = self.db.get_setting("api_hash") or os.getenv("TG_API_HASH")
        phone = self.db.get_setting("phone") or os.getenv("TG_PHONE")
        configured = bool(api_id_raw and api_hash and phone)
        return {
            "state": self.state,
            "configured": configured,
            "account_name": self.account_name,
            "account_username": self.account_username,
            "phone": phone,
            "api_id": int(api_id_raw) if api_id_raw and api_id_raw.isdigit() else None,
            "poll_interval_sec": self.get_poll_interval(),
            "last_error": self.last_error,
        }

    async def _notify(self, event_type: str, payload: Optional[dict[str, Any]] = None) -> None:
        if self.on_change:
            try:
                await self.on_change({"type": event_type, **(payload or {})})
            except Exception as exc:
                logger.debug("WebSocket notify failed: %s", exc)

    async def start(self) -> None:
        self.db.recover_stale_sessions_on_startup()
        api_id_raw = self.db.get_setting("api_id") or os.getenv("TG_API_ID")
        api_hash = self.db.get_setting("api_hash") or os.getenv("TG_API_HASH")
        phone = self.db.get_setting("phone") or os.getenv("TG_PHONE")

        if api_id_raw and api_hash and phone:
            # Persist env vars if DB didn't have them yet
            if not self.db.get_setting("api_id"):
                self.db.set_setting("api_id", str(api_id_raw))
                self.db.set_setting("api_hash", api_hash)
                self.db.set_setting("phone", phone)
            await self.connect_client(int(api_id_raw), api_hash, phone, send_code_if_needed=False)
        else:
            self.state = "not_configured"

    async def stop(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None

        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

        self.db.close_all_open_sessions(source="shutdown", note="Сервер остановлен")
        if self.state == "connected":
            self.state = "stopped"

    async def configure_and_connect(
        self,
        api_id: int,
        api_hash: str,
        phone: str,
        poll_interval_sec: int = DEFAULT_POLL_INTERVAL,
    ) -> dict[str, Any]:
        self.db.set_setting("api_id", str(api_id))
        self.db.set_setting("api_hash", api_hash.strip())
        self.db.set_setting("phone", phone.strip())
        self.db.set_setting("poll_interval_sec", str(poll_interval_sec))
        await self.connect_client(api_id, api_hash.strip(), phone.strip(), send_code_if_needed=True)
        return self.get_auth_status()

    async def connect_client(
        self,
        api_id: int,
        api_hash: str,
        phone: str,
        send_code_if_needed: bool = True,
    ) -> None:
        async with self._lock:
            await self._teardown_client()
            self.last_error = None
            self.state = "connecting"
            await self._notify("auth_status", self.get_auth_status())

            try:
                client = TelegramClient(str(self.session_path), api_id, api_hash)
                await client.connect()
                self._client = client

                if await client.is_user_authorized():
                    await self._on_authorized()
                elif send_code_if_needed:
                    sent = await client.send_code_request(phone)
                    self._phone_code_hash = sent.phone_code_hash
                    self.state = "awaiting_code"
                else:
                    self.state = "not_configured"
                    self.last_error = "Требуется вход в аккаунт Telegram"
            except Exception as exc:
                logger.exception("Telegram connect failed")
                self.state = "error"
                self.last_error = str(exc)

            await self._notify("auth_status", self.get_auth_status())

    async def submit_code(self, code: str) -> dict[str, Any]:
        async with self._lock:
            if not self._client:
                raise RuntimeError("Клиент Telegram не инициализирован")
            phone = self.db.get_setting("phone") or ""
            try:
                await self._client.sign_in(
                    phone=phone,
                    code=code.strip(),
                    phone_code_hash=self._phone_code_hash,
                )
                await self._on_authorized()
            except SessionPasswordNeededError:
                self.state = "awaiting_password"
                self.last_error = None
            except (PhoneCodeInvalidError, PhoneCodeExpiredError) as exc:
                self.last_error = f"Неверный или устаревший код: {exc}"
            except Exception as exc:
                self.last_error = str(exc)
            await self._notify("auth_status", self.get_auth_status())
            return self.get_auth_status()

    async def submit_password(self, password: str) -> dict[str, Any]:
        async with self._lock:
            if not self._client:
                raise RuntimeError("Клиент Telegram не инициализирован")
            try:
                await self._client.sign_in(password=password)
                await self._on_authorized()
            except PasswordHashInvalidError:
                self.last_error = "Неверный облачный пароль (2FA)"
            except Exception as exc:
                self.last_error = str(exc)
            await self._notify("auth_status", self.get_auth_status())
            return self.get_auth_status()

    async def logout(self) -> dict[str, Any]:
        async with self._lock:
            if self._poll_task:
                self._poll_task.cancel()
                try:
                    await self._poll_task
                except asyncio.CancelledError:
                    pass
                self._poll_task = None
            if self._client:
                try:
                    if await self._client.is_user_authorized():
                        await self._client.log_out()
                except Exception:
                    pass
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None

            self.db.close_all_open_sessions(source="logout", note="Выход из аккаунта Telegram")
            self.account_name = None
            self.account_username = None
            self.last_error = None
            self.state = "not_configured"
            await self._notify("auth_status", self.get_auth_status())
            return self.get_auth_status()

    async def _teardown_client(self) -> None:
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
            self._poll_task = None
        if self._client:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

    async def _on_authorized(self) -> None:
        assert self._client is not None
        me = await self._client.get_me()
        if isinstance(me, User):
            self.account_name = format_user_display_name(me)
            self.account_username = me.username
        self.last_error = None
        self.state = "connected"

        self._client.add_event_handler(self._handle_user_update, events.UserUpdate())
        self._poll_wakeup.set()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def _handle_user_update(self, event: events.UserUpdate.Event) -> None:
        try:
            tg_user_id = getattr(event, "user_id", None)
            if not tg_user_id:
                return
            tracked = self.db.get_user_by_telegram_id(int(tg_user_id))
            if not tracked or not tracked["is_active"]:
                return

            status_obj = getattr(event, "status", None)
            if status_obj is not None:
                status_name, event_dt, last_seen = parse_telethon_status(status_obj)
            elif getattr(event, "online", None) is True:
                status_name, event_dt, last_seen = "online", utc_now(), utc_now()
            elif getattr(event, "online", None) is False:
                status_name, event_dt, last_seen = "offline", utc_now(), utc_now()
            else:
                return

            changed = self.db.record_status_observation(
                user_id=tracked["id"],
                status=status_name,
                event_time=event_dt,
                last_seen_at=last_seen,
                source="event",
            )
            if changed:
                await self._notify("user_updated", {"user_id": tracked["id"], "status": status_name})
        except Exception as exc:
            logger.debug("Error handling UserUpdate: %s", exc)

    def trigger_poll_now(self) -> None:
        self._poll_wakeup.set()

    async def poll_once(self) -> None:
        if not self._client or self.state != "connected":
            return

        users = self.db.list_users(active_only=True)
        if not users:
            return

        input_users = []
        input_map: dict[int, int] = {}

        for u in users:
            if not u["telegram_id"]:
                try:
                    raw_id = u["identifier"]
                    lookup: Any = int(raw_id) if raw_id.lstrip("-").isdigit() else raw_id
                    entity = await self._client.get_entity(lookup)
                    if not isinstance(entity, User):
                        self.db.set_user_error(u["id"], "Указанный объект не является пользователем Telegram")
                        continue
                    self.db.update_user_resolved(
                        u["id"],
                        telegram_id=entity.id,
                        username=entity.username,
                        display_name=format_user_display_name(entity),
                    )
                    u = self.db.get_user(u["id"]) or u
                except Exception as exc:
                    self.db.set_user_error(u["id"], f"Не удалось найти пользователя: {exc}")
                    continue

            try:
                inp = await self._client.get_input_entity(int(u["telegram_id"]))
                input_users.append(inp)
                input_map[int(u["telegram_id"])] = u["id"]
            except Exception as exc:
                self.db.set_user_error(u["id"], f"Ошибка получения сущности: {exc}")

        if not input_users:
            await self._notify("refresh", {})
            return

        try:
            tg_users = await self._client(GetUsersRequest(input_users))
            for tg_user in tg_users:
                if not isinstance(tg_user, User):
                    continue
                local_id = input_map.get(tg_user.id)
                if not local_id:
                    continue
                self.db.update_user_resolved(
                    local_id,
                    telegram_id=tg_user.id,
                    username=tg_user.username,
                    display_name=format_user_display_name(tg_user),
                )
                status_name, event_dt, last_seen = parse_telethon_status(tg_user.status)
                self.db.record_status_observation(
                    user_id=local_id,
                    status=status_name,
                    event_time=event_dt,
                    last_seen_at=last_seen,
                    source="poll",
                )
        except FloodWaitError as fw:
            logger.warning("FloodWait for %s seconds", fw.seconds)
            self.last_error = f"Ограничение Telegram FloodWait ({fw.seconds} сек)"
            await asyncio.sleep(fw.seconds)
        except Exception as exc:
            logger.exception("Poll error")
            self.last_error = str(exc)

        await self._notify("refresh", {})

    async def _poll_loop(self) -> None:
        while True:
            try:
                self._poll_wakeup.clear()
                await self.poll_once()
                interval = self.get_poll_interval()
                try:
                    await asyncio.wait_for(self._poll_wakeup.wait(), timeout=interval)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Unexpected poll loop error: %s", exc)
                await asyncio.sleep(10)
