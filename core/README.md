# monty-core

The only part of Monty that talks to Home Assistant. It holds one WebSocket
connection, mirrors state and registries in memory, and records every state change
to an append-only SQLite event store.

Read-only until Phase 5: the HA client refuses any command not on its read-only list,
and has no way to call a service.

## Run

Needs `.env` at the repo root (see `.env.example`).

```bash
uv run monty-core rooms          # every room, its devices and live state
uv run monty-core rooms --all    # include diagnostic and config entities
uv run monty-core record         # stream changes into data/events.sqlite
```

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
