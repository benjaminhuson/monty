"""End to end: fake HA -> Core -> uvicorn -> HTTP and WebSocket clients."""

import asyncio
import json
import time

import httpx
import pytest
import uvicorn
from fastapi.routing import APIRoute
from websockets.asyncio.client import connect

from monty_core.api import create_app
from monty_core.config import Settings
from monty_core.recorder import Core
from monty_core.store import EventStore, RecorderFilter

from .conftest import TOKEN, state, state_changed


@pytest.fixture
async def monty(fake_ha, tmp_path):
    ha, url = fake_ha
    settings = Settings(ha_url=url, ha_token=TOKEN, db_path=tmp_path / "events.sqlite")
    store = EventStore(settings.db_path, RecorderFilter(exclude_attributes=("access_token",)))
    core = Core(settings, store)
    server = uvicorn.Server(
        uvicorn.Config(create_app(core), host="127.0.0.1", port=0, log_level="warning")
    )
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    port = server.servers[0].sockets[0].getsockname()[1]
    await asyncio.wait_for(core.ready.wait(), 5)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", trust_env=False) as http:
        yield ha, core, http, f"ws://127.0.0.1:{port}/ws"
    server.should_exit = True
    await task
    store.close()


async def test_health(monty):
    _, _, http, _ = monty
    body = (await http.get("/health")).json()
    assert body["connected"] is True
    assert body["ha_version"] == "2026.9.3"


async def test_rooms_returns_every_room_with_live_state(monty):
    _, _, http, _ = monty
    body = (await http.get("/rooms")).json()
    names = [r["name"] for r in body["rooms"]]
    assert names == ["Kitchen", "Porch", "Office", "Unassigned"]
    kitchen = body["rooms"][0]
    assert kitchen["floor"] == "Ground floor"
    light = kitchen["devices"][0]["entities"][0]
    assert (light["entity_id"], light["state"]) == ("light.kitchen", "on")
    assert body["rooms"][-1]["area_id"] == "unassigned"
    assert body["unassigned_devices"] == 2


async def test_room_and_entity_lookups(monty):
    _, _, http, _ = monty
    assert (await http.get("/rooms/office")).json()["name"] == "Office"
    assert (await http.get("/rooms/nowhere")).status_code == 404
    entity = (await http.get("/entities/climate.office")).json()
    assert entity["area_id"] == "office" and entity["state"] == "heat"
    assert (await http.get("/entities/light.nope")).status_code == 404


async def test_feed_delivers_a_change_within_a_second(monty):
    ha, core, http, ws_url = monty
    async with connect(ws_url, proxy=None) as ws:
        hello = json.loads(await ws.recv())
        assert hello["type"] == "hello" and hello["connected"] is True

        fired = "2026-11-14T20:05:00+00:00"
        sent = time.monotonic()
        await ha.push(
            state_changed("light.kitchen", state("light.kitchen", "off", fired), fired=fired)
        )
        message = json.loads(await asyncio.wait_for(ws.recv(), 1.0))
        assert time.monotonic() - sent < 1.0

    assert message["type"] == "state_changed"
    assert message["entity_id"] == "light.kitchen"
    assert message["area_id"] == "kitchen"
    assert message["new_state"]["state"] == "off"
    assert message["stored"] is True
    # The mirror and the store agree with the feed.
    assert (await http.get("/entities/light.kitchen")).json()["state"] == "off"
    for _ in range(50):  # the server notices the closed socket asynchronously
        if not core._listeners:
            break
        await asyncio.sleep(0.01)
    assert not core._listeners, "feed listener leaked after client disconnect"


async def test_history_endpoints(monty):
    ha, core, http, _ = monty
    fired = "2026-11-14T20:05:00+00:00"
    await ha.push(
        state_changed(
            "light.kitchen", state("light.kitchen", "off", fired), fired=fired, user_id="u-ben"
        )
    )
    for _ in range(100):
        if core.mirror.states["light.kitchen"]["state"] == "off":
            break
        await asyncio.sleep(0.01)

    changes = (
        await http.get("/history/light.kitchen/changes", params={"start": "2026-11-14T00:00:00Z"})
    ).json()
    assert [c["new_state"] for c in changes["changes"]] == ["off"]
    assert changes["changes"][0]["context"]["user_id"] == "u-ben"

    at = (
        await http.get("/history/light.kitchen/at", params={"t": "2026-11-14T20:06:00+00:00"})
    ).json()
    assert at["state"] == "off"
    # Snapshot time is "now" in the test, so asking about 20:02 predates any record.
    early = await http.get("/history/light.kitchen/at", params={"t": "2026-11-14T20:02:00+00:00"})
    assert early.status_code == 404

    assert (
        await http.get("/history/light.kitchen/at", params={"t": "yesterday"})
    ).status_code == 422
    bad_range = await http.get(
        "/history/light.kitchen/changes",
        params={"start": "2026-11-14T10:00:00Z", "end": "2026-11-14T09:00:00Z"},
    )
    assert bad_range.status_code == 422


def test_api_has_no_write_routes(tmp_path):
    """Read-only until Phase 5: every HTTP route is a GET."""
    settings = Settings(ha_url="ws://unused", ha_token="x", db_path=tmp_path / "e.sqlite")
    app = create_app(Core(settings, EventStore(settings.db_path)), run_core=False)
    methods = {m for r in app.routes if isinstance(r, APIRoute) for m in r.methods}
    assert methods <= {"GET", "HEAD"}
