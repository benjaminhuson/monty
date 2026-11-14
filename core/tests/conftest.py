"""Synthetic house and a fake Home Assistant WebSocket server.

Everything here is invented. Real recordings belong in fixtures/raw/ (git-ignored)
and only scrubbed copies may be committed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

TOKEN = "test-token"

AREAS = [
    {"area_id": "kitchen", "name": "Kitchen", "floor_id": "ground"},
    {"area_id": "office", "name": "Office", "floor_id": "first"},
    {"area_id": "porch", "name": "Porch", "floor_id": "ground"},
]
FLOORS = [
    {"floor_id": "ground", "name": "Ground floor", "level": 0},
    {"floor_id": "first", "name": "First floor", "level": 1},
]
DEVICES = [
    {"id": "d_bulb", "name": "Kitchen Bulb", "area_id": "kitchen", "manufacturer": "Acme"},
    {"id": "d_valve", "name": "Radiator Valve", "area_id": None, "name_by_user": "Office Valve"},
    {"id": "d_cam", "name": "Garden Cam", "area_id": None},
    {"id": "d_sun", "name": "Sun", "area_id": None, "entry_type": "service"},
    {"id": "d_old", "name": "Old Plug", "area_id": None, "disabled_by": "user"},
]
ENTITIES = [
    {"entity_id": "light.kitchen", "device_id": "d_bulb", "area_id": None},
    {
        "entity_id": "sensor.kitchen_bulb_rssi",
        "device_id": "d_bulb",
        "entity_category": "diagnostic",
    },
    # Entity area overrides the device's (missing) area.
    {"entity_id": "climate.office", "device_id": "d_valve", "area_id": "office"},
    {"entity_id": "camera.garden", "device_id": "d_cam", "area_id": None},
    {"entity_id": "sun.sun", "device_id": "d_sun"},
    {"entity_id": "switch.disabled", "device_id": "d_old", "disabled_by": "user"},
    {"entity_id": "input_boolean.guest_mode", "device_id": None, "area_id": None},
]


def state(entity_id: str, value: str, updated: str = "2026-11-14T20:00:00+00:00", **attrs: Any):
    return {
        "entity_id": entity_id,
        "state": value,
        "attributes": attrs,
        "last_changed": updated,
        "last_updated": updated,
        "context": {"id": f"ctx-{entity_id}", "parent_id": None, "user_id": None},
    }


STATES = [
    state("light.kitchen", "on", brightness=128, friendly_name="Kitchen Light"),
    state("sensor.kitchen_bulb_rssi", "-61", unit_of_measurement="dBm"),
    state(
        "climate.office", "heat", current_temperature=19.5, temperature=21, hvac_action="heating"
    ),
    state("camera.garden", "idle", access_token="abc", friendly_name="Garden Cam"),
    state("sun.sun", "below_horizon"),
    state("input_boolean.guest_mode", "off"),
]


def state_changed(
    entity_id: str,
    new: dict[str, Any] | None,
    old: dict[str, Any] | None = None,
    fired: str = "2026-11-14T20:05:00+00:00",
    user_id: str | None = None,
) -> dict[str, Any]:
    return {
        "event_type": "state_changed",
        "time_fired": fired,
        "origin": "LOCAL",
        "data": {"entity_id": entity_id, "old_state": old, "new_state": new},
        "context": {"id": f"ctx-{fired}", "parent_id": None, "user_id": user_id},
    }


class FakeHA:
    """Speaks enough of the HA WebSocket protocol for the client tests."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.subscriptions: dict[str, int] = {}
        self.connections: list[ServerConnection] = []
        self.unauthorized: set[str] = set()

    async def handler(self, ws: ServerConnection) -> None:
        self.connections.append(ws)
        await ws.send(json.dumps({"type": "auth_required", "ha_version": "2026.9.3"}))
        auth = json.loads(await ws.recv())
        self.received.append(auth)
        if auth.get("access_token") != TOKEN:
            await ws.send(json.dumps({"type": "auth_invalid", "message": "Invalid access"}))
            return
        await ws.send(json.dumps({"type": "auth_ok", "ha_version": "2026.9.3"}))
        results = {
            "get_states": STATES,
            "config/area_registry/list": AREAS,
            "config/floor_registry/list": FLOORS,
            "config/device_registry/list": DEVICES,
            "config/entity_registry/list": ENTITIES,
            "auth/current_user": {"id": "u-monty", "name": "Monty", "is_admin": False},
        }
        async for raw in ws:
            msg = json.loads(raw)
            self.received.append(msg)
            kind = msg["type"]
            if kind in self.unauthorized:
                await ws.send(
                    json.dumps(
                        {
                            "id": msg["id"],
                            "type": "result",
                            "success": False,
                            "error": {"code": "unauthorized", "message": "Unauthorized"},
                        }
                    )
                )
            elif kind == "ping":
                await ws.send(json.dumps({"id": msg["id"], "type": "pong"}))
            elif kind == "subscribe_events":
                self.subscriptions[msg["event_type"]] = msg["id"]
                await ws.send(
                    json.dumps({"id": msg["id"], "type": "result", "success": True, "result": None})
                )
            elif kind in results:
                await ws.send(
                    json.dumps(
                        {
                            "id": msg["id"],
                            "type": "result",
                            "success": True,
                            "result": results[kind],
                        }
                    )
                )
            else:
                await ws.send(
                    json.dumps(
                        {
                            "id": msg["id"],
                            "type": "result",
                            "success": False,
                            "error": {"code": "unknown_command", "message": kind},
                        }
                    )
                )

    async def push(self, event: dict[str, Any]) -> None:
        sub_id = self.subscriptions[event["event_type"]]
        await self.connections[-1].send(json.dumps({"id": sub_id, "type": "event", "event": event}))


@pytest.fixture
async def fake_ha() -> AsyncIterator[tuple[FakeHA, str]]:
    ha = FakeHA()
    async with serve(ha.handler, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield ha, f"ws://127.0.0.1:{port}/api/websocket"
