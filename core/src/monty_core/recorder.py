"""Core: one connection to HA, the house mirror and the event store, kept in step.

Everything else in monty-core (the API, the CLI) reads from a single Core and
listens to its messages. Nothing else talks to HA.
"""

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

Listener = Callable[[dict[str, Any]], None]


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


class Core:
    def __init__(self, settings: Settings, store: EventStore) -> None:
        self.settings = settings
        self.store = store
        self.mirror = HouseMirror()
        self.connected = False
        self.ready = asyncio.Event()  # set once the first snapshot is in the mirror
        self.ha_version: str | None = None
        self.connected_since: float | None = None
        self.last_event_at: float | None = None
        self._listeners: list[Listener] = []

    # -- listeners ----------------------------------------------------------------

    def listen(self, listener: Listener) -> Callable[[], None]:
        """Register for Core messages. Returns a function that unregisters."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener) if listener in self._listeners else None

    def _emit(self, message: dict[str, Any]) -> None:
        for listener in list(self._listeners):
            try:
                listener(message)
            except Exception:
                log.exception("listener failed")

    # -- connection loop ----------------------------------------------------------

    async def run_forever(self) -> None:
        """Reconnect with backoff. Gives up only on a bad token."""
        delay = 1.0
        while True:
            started = time.monotonic()
            try:
                async with HAClient(self.settings.ha_url, self.settings.ha_token) as ha:
                    log.info("connected to Home Assistant %s", ha.ha_version)
                    self.ha_version = ha.ha_version
                    run_id = self.store.start_run(ha.ha_version)
                    try:
                        await self._session(ha)
                    finally:
                        self.store.end_run(run_id)
                        self._set_connected(False)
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

    def _set_connected(self, connected: bool) -> None:
        if connected == self.connected:
            return
        self.connected = connected
        self.connected_since = time.time() if connected else None
        self._emit({"type": "connection", "connected": connected, "ha_version": self.ha_version})

    async def _sync_and_store_registries(self, ha: HAClient) -> None:
        registries = await sync_registries(ha, self.mirror)
        for kind, data in registries.items():
            self.store.write_registry(kind, data)

    async def _session(self, ha: HAClient) -> None:
        """One connected session: snapshot, then stream changes until the connection drops."""
        await self._sync_and_store_registries(ha)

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
        self.mirror.load_states(states)
        count = self.store.write_snapshot(states, snapshot_ts)
        log.info("snapshot of %d entities written", count)
        self._set_connected(True)
        self.ready.set()
        self._emit({"type": "snapshot", "entities": len(states)})

        interval = self.store.filter.snapshot_interval_hours * 3600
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
                    self._on_state_changed(event)
                elif event_type in REGISTRY_EVENTS:
                    registry_dirty_at = registry_dirty_at or time.time()

            now = time.time()
            if registry_dirty_at is not None and now >= registry_dirty_at + REGISTRY_DEBOUNCE_S:
                registry_dirty_at = None
                await self._sync_and_store_registries(ha)
                log.info("registries re-synced")
                self._emit({"type": "registries_updated"})
            if now >= next_snapshot:
                self.store.write_snapshot(list(self.mirror.states.values()), now)
                next_snapshot = now + interval

    def _on_state_changed(self, event: dict[str, Any]) -> None:
        received_at = time.time()
        self.last_event_at = received_at
        data = event["data"]
        self.mirror.apply_state_changed(data)
        stored = self.store.write_change(event)
        self._emit(
            {
                "type": "state_changed",
                "entity_id": data["entity_id"],
                "area_id": self.mirror.area_for_entity(data["entity_id"]),
                "old_state": data.get("old_state"),
                "new_state": data.get("new_state"),
                "time_fired": event["time_fired"],
                "received_at": received_at,
                "context": event.get("context"),
                "stored": stored,
            }
        )
