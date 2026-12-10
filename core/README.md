# monty-core

The only part of Monty that talks to Home Assistant. It holds one WebSocket
connection, mirrors state and registries in memory, and records every state change
to an append-only SQLite event store.

Read-only until Phase 5: the HA client refuses any command not on its read-only list,
and has no way to call a service.

## Run

Needs `.env` at the repo root (see `.env.example`). Run from a git worktree, it still
reads `.env` and writes `data/events.sqlite` in the main checkout, so every session
shares one token and one history.

```bash
uv run monty-core serve          # record, and serve the API on 127.0.0.1:8765
uv run monty-core watch          # follow a running serve's live feed, with latency
uv run monty-core rooms          # one-off: every room, its devices and live state
uv run monty-core rooms --all    # include diagnostic and config entities
uv run monty-core record         # record without the API
```

`serve` and `record` both write to `data/events.sqlite`; run one or the other.

## API

Read-only, and no authentication yet, so it binds to localhost unless
`MONTY_HOST` says otherwise. Interactive docs at `/docs`.

| Endpoint | Returns |
|---|---|
| `GET /health` | connection state, HA version, last event time |
| `GET /rooms` | every room with its devices and live entity state (`?all=true` adds diagnostic entities) |
| `GET /rooms/{area_id}` | one room; `unassigned` for devices with no area |
| `GET /entities/{entity_id}` | live state plus area and device |
| `GET /history/{entity_id}/at?t=` | recorded state at a time (ISO 8601 or unix seconds) |
| `GET /history/{entity_id}/changes?start=&end=` | stored changes in a window, with HA context |
| `WS /ws` | a `hello`, then `state_changed`, `connection`, `snapshot` and `registries_updated` messages |

Times without a timezone are read as local time.

## Event store

- `events`: one row per stored change. `snapshot` rows hold full attributes and are
  written on every connect and every `snapshot_interval_hours`; `change` rows hold an
  attribute diff against the previous stored row. HA's context (`context_user_id`
  and parent) is kept so Monty can later say what caused a change.
- `recorder_runs`: when Monty was listening. Gaps between runs are gaps in history.
- `registry_snapshots`: areas, floors, devices and entities, stored when they change.

What gets left out (camera access tokens, media position ticks and so on) is set in
`recorder.toml`.

## Test and lint

```bash
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

Tests use a synthetic house and a fake HA server in `tests/conftest.py`; they never
touch the live instance.
