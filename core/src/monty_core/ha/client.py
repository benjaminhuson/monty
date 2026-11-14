"""Read-only Home Assistant WebSocket client.

Safety rule 1: Monty is read-only until Phase 5. This client enforces that in code.
Every command goes through `_command`, which refuses anything not in
READ_ONLY_COMMANDS. There is no `call_service` here, and adding one is a Phase 5
change that must come with the action tiers in monty-core.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import json
import logging
from typing import Any

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed

log = logging.getLogger(__name__)

READ_ONLY_COMMANDS = frozenset(
    {
        "ping",
        "auth/current_user",
        "get_config",
        "get_states",
        "subscribe_events",
        "unsubscribe_events",
        "config/area_registry/list",
        "config/floor_registry/list",
        "config/device_registry/list",
        "config/entity_registry/list",
    }
)

SUBSCRIBABLE_EVENTS = frozenset(
    {
        "state_changed",
        "area_registry_updated",
        "floor_registry_updated",
        "device_registry_updated",
        "entity_registry_updated",
    }
)

# A full states snapshot or entity registry for ~350 entities can pass the 1 MiB default.
MAX_MESSAGE_BYTES = 64 * 1024 * 1024


class HAError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class AuthError(HAError):
    """Bad token. Never retry automatically: HA can ban IPs after failed logins."""


class ConnectionLost(HAError):
    def __init__(self, message: str = "connection to Home Assistant lost") -> None:
        super().__init__("connection_lost", message)


class ReadOnlyViolation(RuntimeError):
    """Raised before anything is sent when a command is not on the read-only list."""


class HAClient:
    def __init__(self, url: str, token: str, *, timeout: float = 30.0) -> None:
        self._url = url
        self._token = token
        self._timeout = timeout
        self._ws: ClientConnection | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._reader: asyncio.Task[None] | None = None
        self.events: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.ha_version: str | None = None

    async def __aenter__(self) -> HAClient:
        await self.connect()
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    # -- connection -------------------------------------------------------------

    async def connect(self) -> None:
        self._ws = await connect(
            self._url,
            max_size=MAX_MESSAGE_BYTES,
            proxy=None,
            open_timeout=self._timeout,
        )
        try:
            hello = await self._recv_json()
            if hello.get("type") != "auth_required":
                raise HAError("protocol", f"expected auth_required, got {hello.get('type')}")
            await self._ws.send(json.dumps({"type": "auth", "access_token": self._token}))
            reply = await self._recv_json()
        except BaseException:
            await self._ws.close()
            raise
        if reply.get("type") != "auth_ok":
            await self._ws.close()
            raise AuthError("auth_invalid", reply.get("message", "authentication failed"))
        self.ha_version = reply.get("ha_version")
        self._reader = asyncio.create_task(self._read_loop(), name="ha-reader")

    async def close(self) -> None:
        if self._reader:
            self._reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._reader
            self._reader = None
        if self._ws:
            await self._ws.close()
            self._ws = None
        self._fail_pending(ConnectionLost("client closed"))

    async def _recv_json(self) -> dict[str, Any]:
        assert self._ws is not None
        raw = await asyncio.wait_for(self._ws.recv(), self._timeout)
        return json.loads(raw)

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for raw in self._ws:
                payload = json.loads(raw)
                # HA may coalesce several messages into one JSON array.
                for msg in payload if isinstance(payload, list) else [payload]:
                    self._dispatch(msg)
        except ConnectionClosed:
            pass
        finally:
            self._fail_pending(ConnectionLost())
            self.events.put_nowait(None)  # tells consumers the stream has ended

    def _dispatch(self, msg: dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "event":
            self.events.put_nowait(msg["event"])
            return
        fut = self._pending.pop(msg.get("id", -1), None)
        if fut is None or fut.done():
            return
        if kind == "pong":
            fut.set_result(None)
        elif kind == "result" and msg.get("success"):
            fut.set_result(msg.get("result"))
        elif kind == "result":
            err = msg.get("error") or {}
            fut.set_exception(HAError(err.get("code", "unknown"), err.get("message", "")))

    def _fail_pending(self, exc: Exception) -> None:
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()

    # -- commands ---------------------------------------------------------------

    async def _command(self, command: str, **fields: Any) -> Any:
        if command not in READ_ONLY_COMMANDS:
            raise ReadOnlyViolation(f"{command!r} is not a read-only command")
        if command == "subscribe_events" and fields.get("event_type") not in SUBSCRIBABLE_EVENTS:
            raise ReadOnlyViolation(f"not subscribing to {fields.get('event_type')!r}")
        if self._ws is None:
            raise ConnectionLost("not connected")
        msg_id = next(self._ids)
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[msg_id] = fut
        await self._ws.send(json.dumps({"id": msg_id, "type": command, **fields}))
        try:
            return await asyncio.wait_for(fut, self._timeout)
        finally:
            self._pending.pop(msg_id, None)

    async def ping(self) -> None:
        await self._command("ping")

    async def current_user(self) -> dict[str, Any]:
        """Who the token belongs to, including `is_admin`."""
        return await self._command("auth/current_user")

    async def get_config(self) -> dict[str, Any]:
        return await self._command("get_config")

    async def get_states(self) -> list[dict[str, Any]]:
        return await self._command("get_states")

    async def list_areas(self) -> list[dict[str, Any]]:
        return await self._command("config/area_registry/list")

    async def list_floors(self) -> list[dict[str, Any]]:
        return await self._command("config/floor_registry/list")

    async def list_devices(self) -> list[dict[str, Any]]:
        return await self._command("config/device_registry/list")

    async def list_entities(self) -> list[dict[str, Any]]:
        return await self._command("config/entity_registry/list")

    async def subscribe(self, event_type: str) -> None:
        """Subscribe to an event type. Events arrive on `self.events`."""
        await self._command("subscribe_events", event_type=event_type)

    async def next_event(self, wait_s: float | None = None) -> dict[str, Any]:
        """Next event, or ConnectionLost when the stream ends. TimeoutError on timeout."""
        event = await asyncio.wait_for(self.events.get(), wait_s)
        if event is None:
            self.events.put_nowait(None)  # keep the end marker for any other reader
            raise ConnectionLost()
        return event
