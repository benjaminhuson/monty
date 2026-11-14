"""Keeps one connection to HA alive and writes every state change to the event store."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from websockets.exceptions import InvalidHandshake, InvalidURI

from monty_core.config import Settings
from monty_core.ha import AuthError, ConnectionLost, HAClient, HAError
from monty_core.mirror import HouseMirror
from monty_core.store import EventStore

log = logging.getLogger(__name__)

REGISTRY_EVENTS = (
    "area_registry_updated",
    "floor_registry_updated",
    "device_registry_updated",
    "entity_registry_updated",
)
REGISTRY_DEBOUNCE_S = 2.0
BACKOFF_MAX_S = 60.0
HEALTHY_AFTER_S = 60.0  # a connection that lasted this long resets the backoff

OnChange = Callable[[dict[str, Any], bool], None]


async def sync_registries(ha: HAClient, mirror: HouseMirror) -> dict[str, list[dict[str, Any]]]:
    areas, devices, entities = await asyncio.gather(
        ha.list_areas(), ha.list_devices(), ha.list_entities()
    )
    try:
        floors = await ha.list_floors()
    except HAError:
        floors = []  # floors are optional; older or restricted installs may refuse
    mirror.load_registries(areas, floors, devices, entities)
    return {"areas": areas, "floors": floors, "devices": devices, "entities": entities}


async def record_session(
    ha: HAClient, store: EventStore, mirror: HouseMirror, on_change: OnChange | None
) -> None:
    """One connected session: snapshot, then stream changes until the connection drops."""
    registries = await sync_registries(ha, mirror)
    for kind, data in registries.items():
        store.write_registry(kind, data)

    # Subscribe before taking the snapshot so nothing falls in the gap. Events the
    # snapshot already covers are skipped by the store (by last_updated).
    await ha.subscribe("state_changed")
    for event_type in REGISTRY_EVENTS:
        try:
            await ha.subscribe(event_type)
        except HAError as err:
            log.warning("cannot subscribe to %s: %s", event_type, err)

    snapshot_ts = time.time()
    states = await ha.get_states()
    mirror.load_states(states)
    count = store.write_snapshot(states, snapshot_ts)
    log.info("snapshot of %d entities written", count)

    interval = store.filter.snapshot_interval_hours * 3600
    next_snapshot = snapshot_ts + interval
    registry_dirty_at: float | None = None

    while True:
        now = time.time()
        deadline = next_snapshot
        if registry_dirty_at is not None:
            deadline = min(deadline, registry_dirty_at + REGISTRY_DEBOUNCE_S)
        try:
            event = await ha.next_event(wait_s=max(0.0, deadline - now))
        except TimeoutError:
            event = None

        if event is not None:
            event_type = event.get("event_type")
            if event_type == "state_changed":
                mirror.apply_state_changed(event["data"])
                written = store.write_change(event)
                if on_change:
                    on_change(event, written)
            elif event_type in REGISTRY_EVENTS:
                registry_dirty_at = registry_dirty_at or time.time()

        now = time.time()
        if registry_dirty_at is not None and now >= registry_dirty_at + REGISTRY_DEBOUNCE_S:
            registry_dirty_at = None
            registries = await sync_registries(ha, mirror)
            for kind, data in registries.items():
                store.write_registry(kind, data)
            log.info("registries re-synced")
        if now >= next_snapshot:
            store.write_snapshot(list(mirror.states.values()), now)
            next_snapshot = now + interval


async def record_forever(
    settings: Settings, store: EventStore, on_change: OnChange | None = None
) -> None:
    """Reconnect with backoff. Gives up only on a bad token."""
    delay = 1.0
    while True:
        started = time.monotonic()
        try:
            async with HAClient(settings.ha_url, settings.ha_token) as ha:
                log.info("connected to Home Assistant %s", ha.ha_version)
                run_id = store.start_run(ha.ha_version)
                try:
                    await record_session(ha, store, HouseMirror(), on_change)
                finally:
                    store.end_run(run_id)
        except AuthError:
            raise
        except (
            ConnectionLost,
            HAError,
            OSError,
            TimeoutError,
            InvalidHandshake,
            InvalidURI,
        ) as err:
            log.warning("disconnected: %s", err)
        if time.monotonic() - started > HEALTHY_AFTER_S:
            delay = 1.0
        log.info("reconnecting in %.0fs", delay)
        await asyncio.sleep(delay)
        delay = min(delay * 2, BACKOFF_MAX_S)
