"""In-memory mirror of the house: registries plus live state, grouped into rooms."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

UNASSIGNED = "Unassigned"


@dataclass
class DeviceView:
    device_id: str | None
    name: str
    manufacturer: str | None
    model: str | None
    entities: list[dict[str, Any]] = field(default_factory=list)  # HA state objects


@dataclass
class RoomView:
    area_id: str | None
    name: str
    floor: str | None
    floor_level: int | None
    devices: list[DeviceView] = field(default_factory=list)


class HouseMirror:
    def __init__(self) -> None:
        self.areas: dict[str, dict[str, Any]] = {}
        self.floors: dict[str, dict[str, Any]] = {}
        self.devices: dict[str, dict[str, Any]] = {}
        self.entities: dict[str, dict[str, Any]] = {}
        self.states: dict[str, dict[str, Any]] = {}

    # -- loading ------------------------------------------------------------------

    def load_registries(
        self,
        areas: list[dict[str, Any]],
        floors: list[dict[str, Any]],
        devices: list[dict[str, Any]],
        entities: list[dict[str, Any]],
    ) -> None:
        self.areas = {a["area_id"]: a for a in areas}
        self.floors = {f["floor_id"]: f for f in floors}
        self.devices = {d["id"]: d for d in devices}
        self.entities = {e["entity_id"]: e for e in entities}

    def load_states(self, states: list[dict[str, Any]]) -> None:
        self.states = {s["entity_id"]: s for s in states}

    def apply_state_changed(self, data: dict[str, Any]) -> None:
        new = data.get("new_state")
        if new is None:
            self.states.pop(data["entity_id"], None)
        else:
            self.states[data["entity_id"]] = new

    # -- lookups ------------------------------------------------------------------

    def is_service_device(self, device_id: str | None) -> bool:
        """Integration 'devices' like Sun or Met.no, not things in the house."""
        return (
            bool(device_id) and (self.devices.get(device_id) or {}).get("entry_type") == "service"
        )

    def area_for_entity(self, entity_id: str) -> str | None:
        entry = self.entities.get(entity_id) or {}
        if entry.get("area_id"):
            return entry["area_id"]  # an entity's own area overrides its device's
        device = self.devices.get(entry.get("device_id") or "") or {}
        return device.get("area_id")

    def unassigned_devices(self) -> list[dict[str, Any]]:
        """Real devices with no area. Phase 0 is done when this is empty."""
        return [
            d
            for d in self.devices.values()
            if not d.get("area_id")
            and d.get("entry_type") != "service"
            and not d.get("disabled_by")
        ]

    # -- rooms --------------------------------------------------------------------

    def rooms(self, *, include_secondary: bool = False) -> list[RoomView]:
        """Every area with its devices and their entities' live state.

        Diagnostic and config entities (signal strength, firmware, identify buttons)
        are left out unless `include_secondary`. Entities on service devices are left
        out entirely. Anything with no area lands in a final "Unassigned" room.
        """
        rooms: dict[str | None, RoomView] = {}
        for area_id, area in self.areas.items():
            floor = self.floors.get(area.get("floor_id") or "") or {}
            rooms[area_id] = RoomView(area_id, area["name"], floor.get("name"), floor.get("level"))
        rooms[None] = RoomView(None, UNASSIGNED, None, None)

        views: dict[tuple[str | None, str | None], DeviceView] = {}
        for entity_id, state in sorted(self.states.items()):
            entry = self.entities.get(entity_id) or {}
            if entry.get("disabled_by"):
                continue
            if entry.get("entity_category") and not include_secondary:
                continue
            device_id = entry.get("device_id")
            if self.is_service_device(device_id):
                continue
            area_id = self.area_for_entity(entity_id)
            if area_id not in rooms:
                area_id = None
            key = (area_id, device_id)
            if key not in views:
                views[key] = self._device_view(device_id, state)
                rooms[area_id].devices.append(views[key])
            views[key].entities.append(state)

        # Real devices with an area but no visible entities still belong in the room.
        for device_id, device in self.devices.items():
            area_id = device.get("area_id")
            real = device.get("entry_type") != "service" and not device.get("disabled_by")
            if real and area_id in rooms and (area_id, device_id) not in views:
                views[(area_id, device_id)] = self._device_view(device_id, None)
                rooms[area_id].devices.append(views[(area_id, device_id)])

        for room in rooms.values():
            room.devices.sort(key=lambda d: d.name.lower())
        ordered = sorted(
            (r for r in rooms.values() if r.area_id is not None),
            key=lambda r: (r.floor_level if r.floor_level is not None else 99, r.name.lower()),
        )
        if rooms[None].devices:
            ordered.append(rooms[None])
        return ordered

    def _device_view(self, device_id: str | None, state: dict[str, Any] | None) -> DeviceView:
        device = self.devices.get(device_id or "")
        if device:
            name = device.get("name_by_user") or device.get("name") or device_id or "?"
            return DeviceView(device_id, name, device.get("manufacturer"), device.get("model"))
        # Entities with no device (helpers, templates, groups).
        label = "(no device)"
        if state:
            label = f"({state['entity_id'].split('.')[0]} helper)"
        return DeviceView(None, label, None, None)
