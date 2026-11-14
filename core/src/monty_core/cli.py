"""`monty-core` command line."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import sys
import time
from datetime import datetime
from typing import Any

import uvicorn
from rich.console import Console
from rich.logging import RichHandler
from websockets.asyncio.client import connect

from monty_core.api import create_app
from monty_core.config import CORE_ROOT, ConfigError, Settings, api_address, load_settings
from monty_core.display import entity_label, format_state, print_rooms
from monty_core.ha import AuthError, HAClient, HAError
from monty_core.mirror import HouseMirror
from monty_core.recorder import Core, sync_registries
from monty_core.store import EventStore, RecorderFilter

console = Console()


def open_store(settings: Settings) -> EventStore:
    return EventStore(settings.db_path, RecorderFilter.load(CORE_ROOT / "recorder.toml"))


def print_change(message: dict[str, Any], *, latency: str = "") -> None:
    new = message.get("new_state")
    when = datetime.fromisoformat(message["time_fired"]).astimezone().strftime("%H:%M:%S")
    label = entity_label(new) if new else message["entity_id"]
    mark = "" if message.get("stored", True) else "  [dim](not stored)[/dim]"
    console.print(f"[dim]{when}[/dim]  {label}  ", format_state(new), mark, latency, sep="")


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
    store = open_store(settings)
    core = Core(settings, store)
    console.print(f"Recording to [bold]{settings.db_path}[/bold]. Ctrl+C to stop.")
    if not quiet:
        core.listen(lambda m: print_change(m) if m["type"] == "state_changed" else None)
    try:
        await core.run_forever()
    finally:
        store.close()


async def cmd_serve(host: str, port: int) -> None:
    settings = load_settings()
    store = open_store(settings)
    core = Core(settings, store)
    app = create_app(core, run_core=False)
    server = uvicorn.Server(
        uvicorn.Config(app, host=host, port=port, log_config=None, access_log=False)
    )
    console.print(
        f"Monty API on [bold]http://{host}:{port}[/bold] (docs at /docs), "
        f"recording to [bold]{settings.db_path}[/bold]."
    )
    core_task = asyncio.create_task(core.run_forever(), name="core")
    server_task = asyncio.create_task(server.serve(), name="api")
    try:
        done, _ = await asyncio.wait({core_task, server_task}, return_when="FIRST_COMPLETED")
        if core_task in done:
            server.should_exit = True
            await server_task
            core_task.result()  # re-raises AuthError and friends
    finally:
        # Let Core finish closing its run before the database goes away.
        core_task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await core_task
        store.close()


async def cmd_watch(host: str, port: int) -> None:
    """Follow Monty's own feed, the way the twin will."""
    url = f"ws://{host}:{port}/ws"
    async with connect(url, proxy=None) as ws:
        hello = json.loads(await ws.recv())
        state = "connected to" if hello.get("connected") else "waiting for"
        console.print(
            f"Watching {url}: Monty is {state} Home Assistant {hello.get('ha_version') or ''}. "
            "Ctrl+C to stop."
        )
        console.print(
            "[dim]HA→Monty includes any clock difference between the Pi and this machine.[/dim]"
        )
        async for raw in ws:
            message = json.loads(raw)
            kind = message.get("type")
            if kind == "state_changed":
                now = time.time()
                fired = datetime.fromisoformat(message["time_fired"]).timestamp()
                ha_ms = (message["received_at"] - fired) * 1000
                feed_ms = (now - message["received_at"]) * 1000
                latency = f"  [dim]· HA→Monty {ha_ms:.0f} ms · Monty→you {feed_ms:.0f} ms[/dim]"
                print_change(message, latency=latency)
            elif kind == "connection":
                console.print(f"[yellow]Home Assistant connected: {message['connected']}[/yellow]")
            else:
                console.print(f"[dim]{kind}[/dim]")


def main(argv: list[str] | None = None) -> int:
    host, port = api_address()
    parser = argparse.ArgumentParser(
        prog="monty-core", description="Monty's link to Home Assistant."
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)
    rooms = sub.add_parser("rooms", help="print every room with its devices and live state")
    rooms.add_argument("--all", action="store_true", help="include diagnostic and config entities")
    record = sub.add_parser("record", help="stream state changes into the event store")
    record.add_argument("-q", "--quiet", action="store_true", help="don't print each change")
    for name, text in (
        ("serve", "record and serve Monty's REST and WebSocket API"),
        ("watch", "follow the live feed of a running `serve`"),
    ):
        cmd = sub.add_parser(name, help=text)
        cmd.add_argument("--host", default=host)
        cmd.add_argument("--port", type=int, default=port)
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
        elif args.command == "serve":
            asyncio.run(cmd_serve(args.host, args.port))
        elif args.command == "watch":
            asyncio.run(cmd_watch(args.host, args.port))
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
        console.print(f"[red]Cannot reach {getattr(args, 'host', 'Home Assistant')}:[/red] {err}")
        return 5
    return 0


if __name__ == "__main__":
    sys.exit(main())
