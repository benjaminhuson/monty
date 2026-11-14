"""`monty-core` command line."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from typing import Any

from rich.console import Console
from rich.logging import RichHandler

from monty_core.config import CORE_ROOT, ConfigError, load_settings
from monty_core.display import entity_label, format_state, print_rooms
from monty_core.ha import AuthError, HAClient, HAError
from monty_core.mirror import HouseMirror
from monty_core.recorder import record_forever, sync_registries
from monty_core.store import EventStore, RecorderFilter

console = Console()


async def cmd_rooms(include_secondary: bool) -> None:
    settings = load_settings()
    async with HAClient(settings.ha_url, settings.ha_token) as ha:
        mirror = HouseMirror()
        await sync_registries(ha, mirror)
        mirror.load_states(await ha.get_states())
        user = await ha.current_user()
        print_rooms(
            console, mirror, mirror.rooms(include_secondary=include_secondary), ha.ha_version
        )
        role = "administrator" if user.get("is_admin") else "non-admin"
        console.print(f"[dim]Connected as {user.get('name', '?')} ({role})[/dim]")


async def cmd_record(quiet: bool) -> None:
    settings = load_settings()
    store = EventStore(settings.db_path, RecorderFilter.load(CORE_ROOT / "recorder.toml"))
    console.print(f"Recording to [bold]{settings.db_path}[/bold]. Ctrl+C to stop.")

    def on_change(event: dict[str, Any], written: bool) -> None:
        if quiet:
            return
        new = event["data"].get("new_state")
        when = datetime.fromisoformat(event["time_fired"]).astimezone().strftime("%H:%M:%S")
        label = entity_label(new) if new else event["data"]["entity_id"]
        mark = "" if written else "  [dim](not stored)[/dim]"
        console.print(f"[dim]{when}[/dim]  {label}  ", format_state(new), mark, sep="")

    try:
        await record_forever(settings, store, on_change)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="monty-core", description="Monty's link to Home Assistant."
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    rooms = sub.add_parser("rooms", help="print every room with its devices and live state")
    rooms.add_argument("--all", action="store_true", help="include diagnostic and config entities")
    record = sub.add_parser("record", help="stream state changes into the event store")
    record.add_argument("-q", "--quiet", action="store_true", help="don't print each change")
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(console=console, show_path=False)],
    )
    logging.getLogger("websockets").setLevel(logging.WARNING)

    try:
        if args.command == "rooms":
            asyncio.run(cmd_rooms(args.all))
        elif args.command == "record":
            asyncio.run(cmd_record(args.quiet))
    except KeyboardInterrupt:
        return 130
    except ConfigError as err:
        console.print(f"[red]{err}[/red]")
        return 2
    except AuthError:
        console.print("[red]Home Assistant rejected the token.[/red] Check HA_TOKEN in .env.")
        return 3
    except HAError as err:
        if err.code == "unauthorized":
            console.print(
                "[red]Home Assistant refused a read command as unauthorized.[/red] "
                "The `monty` user probably needs to be an administrator."
            )
        else:
            console.print(f"[red]Home Assistant error:[/red] {err}")
        return 4
    except OSError as err:
        console.print(f"[red]Cannot reach Home Assistant:[/red] {err}")
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
