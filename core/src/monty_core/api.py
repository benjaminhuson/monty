"""Monty's own REST and WebSocket API.

Read-only, like everything before Phase 5: there are no endpoints that change the
house. No authentication yet either, so the server binds to localhost by default.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect

from monty_core.mirror import RoomView
from monty_core.recorder import Core

UNASSIGNED_ID = "unassigned"
FEED_QUEUE_MAX = 1000  # a client this far behind is dropped rather than slowing Core
READY_WAIT_S = 10.0
MAX_CHANGES = 5000


def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, UTC).isoformat()


def parse_time(value: str, name: str) -> float:
    """Unix seconds or ISO 8601. ISO without a timezone is taken as local time."""
    try:
        return float(value)
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as err:
        raise HTTPException(422, f"{name}: expected ISO 8601 or unix seconds") from err
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def room_json(room: RoomView) -> dict[str, Any]:
    data = asdict(room)
    data["area_id"] = room.area_id or UNASSIGNED_ID
    return data


def create_app(core: Core, *, run_core: bool = True) -> FastAPI:
    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        task = asyncio.create_task(core.run_forever(), name="core") if run_core else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(
        title="monty-core",
        description="Monty's read-only view of the house.",
        lifespan=lifespan,
    )

    async def require_ready() -> None:
        try:
            await asyncio.wait_for(core.ready.wait(), READY_WAIT_S)
        except TimeoutError as err:
            raise HTTPException(503, "not connected to Home Assistant yet") from err

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "connected": core.connected,
            "ha_version": core.ha_version,
            "connected_since": iso(core.connected_since),
            "last_event_at": iso(core.last_event_at),
            "entities": len(core.mirror.states),
        }

    @app.get("/rooms")
    async def rooms(all: bool = Query(False, description="include diagnostic entities")):
        await require_ready()
        views = core.mirror.rooms(include_secondary=all)
        return {
            "as_of": iso(time.time()),
            "connected": core.connected,
            "rooms": [room_json(r) for r in views],
            "unassigned_devices": len(core.mirror.unassigned_devices()),
        }

    @app.get("/rooms/{area_id}")
    async def room(area_id: str, all: bool = False):
        await require_ready()
        for view in core.mirror.rooms(include_secondary=all):
            if (view.area_id or UNASSIGNED_ID) == area_id:
                return room_json(view)
        raise HTTPException(404, f"no room {area_id!r}")

    @app.get("/entities/{entity_id}")
    async def entity(entity_id: str):
        await require_ready()
        state = core.mirror.states.get(entity_id)
        if state is None:
            raise HTTPException(404, f"no entity {entity_id!r}")
        entry = core.mirror.entities.get(entity_id) or {}
        return {
            **state,
            "area_id": core.mirror.area_for_entity(entity_id),
            "device_id": entry.get("device_id"),
        }

    @app.get("/history/{entity_id}/at")
    async def history_at(entity_id: str, t: str = Query(..., description="ISO 8601 or unix")):
        ts = parse_time(t, "t")
        state = core.store.state_at(entity_id, ts)
        if state is None:
            raise HTTPException(404, f"no recorded state for {entity_id!r} at {iso(ts)}")
        return {**state, "ts": iso(state["ts"])}

    @app.get("/history/{entity_id}/changes")
    async def history_changes(entity_id: str, start: str, end: str | None = None):
        t1 = parse_time(start, "start")
        t2 = parse_time(end, "end") if end else time.time()
        if t2 < t1:
            raise HTTPException(422, "end is before start")
        rows = core.store.changes(entity_id, t1, t2)
        return {
            "entity_id": entity_id,
            "start": iso(t1),
            "end": iso(t2),
            "truncated": len(rows) > MAX_CHANGES,
            "changes": [
                {
                    "ts": iso(r["ts"]),
                    "old_state": r["old_state"],
                    "new_state": r["new_state"],
                    "attrs": r["attrs"],
                    "context": {
                        "id": r["context_id"],
                        "user_id": r["context_user_id"],
                        "parent_id": r["context_parent_id"],
                    },
                }
                for r in rows[:MAX_CHANGES]
            ],
        }

    @app.websocket("/ws")
    async def feed(ws: WebSocket) -> None:
        """Live feed: a hello, then every Core message as JSON."""
        await ws.accept()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(FEED_QUEUE_MAX)
        overflow = asyncio.Event()

        def on_message(message: dict[str, Any]) -> None:
            try:
                queue.put_nowait(message)
            except asyncio.QueueFull:
                overflow.set()

        stop_listening = core.listen(on_message)
        try:
            await ws.send_json(
                {
                    "type": "hello",
                    "connected": core.connected,
                    "ha_version": core.ha_version,
                    "entities": len(core.mirror.states),
                }
            )
            receiver = asyncio.create_task(_drain(ws))
            while not receiver.done():
                getter = asyncio.create_task(queue.get())
                flagged = asyncio.create_task(overflow.wait())
                done, _ = await asyncio.wait(
                    {getter, receiver, flagged}, return_when=asyncio.FIRST_COMPLETED
                )
                for t in (getter, flagged):
                    if t not in done:
                        t.cancel()
                if flagged in done:
                    await ws.close(code=1013, reason="client too slow")
                    break
                if getter in done:
                    await ws.send_json(getter.result())
            receiver.cancel()
        except WebSocketDisconnect:
            pass
        finally:
            stop_listening()

    return app


async def _drain(ws: WebSocket) -> None:
    """Read and ignore client messages; returns when the client goes away."""
    with contextlib.suppress(WebSocketDisconnect):
        while True:
            await ws.receive_text()
