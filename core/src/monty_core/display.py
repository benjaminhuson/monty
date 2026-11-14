"""Terminal rendering for the rooms table."""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.table import Table
from rich.text import Text

from monty_core.mirror import UNASSIGNED, HouseMirror, RoomView

ON_STATES = {"on", "playing", "heat", "heating", "open", "home", "armed_away", "armed_home"}
OFF_STATES = {"off", "idle", "paused", "standby", "closed", "not_home", "disarmed"}
BAD_STATES = {"unavailable", "unknown"}


def format_state(state: dict[str, Any] | None) -> Text:
    if state is None:
        return Text("—", style="dim")
    value = state["state"]
    attrs = state.get("attributes", {})
    domain = state["entity_id"].split(".")[0]
    parts = [value]

    if domain == "light" and value == "on" and attrs.get("brightness") is not None:
        parts.append(f"{round(attrs['brightness'] / 255 * 100)}%")
    elif domain == "climate":
        current, target = attrs.get("current_temperature"), attrs.get("temperature")
        if current is not None:
            parts.append(f"{current}°")
        if target is not None:
            parts.append(f"→ {target}°")
        if attrs.get("hvac_action"):
            parts.append(f"({attrs['hvac_action']})")
    elif domain == "media_player" and value == "playing":
        title = attrs.get("media_title")
        artist = attrs.get("media_artist")
        if title:
            parts.append(f"· {artist} – {title}" if artist else f"· {title}")
    elif attrs.get("unit_of_measurement"):
        parts.append(str(attrs["unit_of_measurement"]))

    style = (
        "red"
        if value in BAD_STATES
        else "bold green"
        if value in ON_STATES
        else "dim"
        if value in OFF_STATES
        else ""
    )
    return Text(" ".join(parts), style=style)


def entity_label(state: dict[str, Any]) -> str:
    return state.get("attributes", {}).get("friendly_name") or state["entity_id"]


def room_table(room: RoomView) -> Table:
    title = room.name if not room.floor else f"{room.name}  [dim]· {room.floor}[/dim]"
    if room.name == UNASSIGNED:
        title = f"[yellow]{UNASSIGNED}[/yellow]  [dim]· no HA area (Phase 0)[/dim]"
    table = Table(title=title, title_justify="left", expand=True, show_edge=False)
    table.add_column("Device", ratio=3, overflow="fold")
    table.add_column("Entity", ratio=4, overflow="fold")
    table.add_column("State", ratio=3, overflow="fold")
    for device in room.devices:
        if not device.entities:
            table.add_row(device.name, Text("no entities", style="dim"), format_state(None))
            continue
        for i, state in enumerate(device.entities):
            table.add_row(device.name if i == 0 else "", entity_label(state), format_state(state))
        table.add_section()
    return table


def print_rooms(
    console: Console, mirror: HouseMirror, rooms: list[RoomView], ha_version: str | None
) -> None:
    for room in rooms:
        if room.devices:
            console.print(room_table(room))
            console.print()
        elif room.area_id:
            floor = f" · {room.floor}" if room.floor else ""
            console.print(f"{room.name}[dim]{floor} · nothing assigned yet[/dim]\n")

    real_devices = [
        d
        for d in mirror.devices.values()
        if d.get("entry_type") != "service" and not d.get("disabled_by")
    ]
    unassigned = mirror.unassigned_devices()
    empty_rooms = [r.name for r in rooms if r.area_id and not r.devices]
    console.rule("Summary")
    console.print(f"Home Assistant {ha_version or '?'}")
    console.print(
        f"{len(mirror.areas)} areas · {len(mirror.floors)} floors · "
        f"{len(real_devices)} devices · {len(mirror.states)} entities with state"
    )
    colour = "green" if not unassigned else "yellow"
    console.print(f"[{colour}]{len(unassigned)} devices with no area[/{colour}]")
    if empty_rooms:
        console.print(f"[dim]Areas with nothing in them: {', '.join(empty_rooms)}[/dim]")
