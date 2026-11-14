"""Append-only event store (SQLite).

Rows are either a `snapshot` (full attributes) or a `change` (attribute diff against
the previous stored row for that entity). `state_at` replays from the latest
snapshot. Nothing is ever updated or deleted.
"""

from __future__ import annotations

import fnmatch
import json
import sqlite3
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id                INTEGER PRIMARY KEY,
    ts                REAL NOT NULL,      -- unix seconds (HA time_fired for changes)
    entity_id         TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('snapshot', 'change')),
    old_state         TEXT,
    new_state         TEXT,               -- NULL means the entity was removed
    attrs             TEXT NOT NULL,      -- snapshot: full JSON; change: {"set":{},"del":[]}
    context_id        TEXT,
    context_user_id   TEXT,
    context_parent_id TEXT
);
CREATE INDEX IF NOT EXISTS events_entity_ts ON events (entity_id, ts);
CREATE INDEX IF NOT EXISTS events_ts ON events (ts);

-- When Monty was actually listening. Gaps between runs are gaps in history.
CREATE TABLE IF NOT EXISTS recorder_runs (
    id         INTEGER PRIMARY KEY,
    started    REAL NOT NULL,
    ended      REAL,
    ha_version TEXT
);

-- Areas, floors, devices and entities as they were at a point in time.
CREATE TABLE IF NOT EXISTS registry_snapshots (
    id   INTEGER PRIMARY KEY,
    ts   REAL NOT NULL,
    kind TEXT NOT NULL,
    data TEXT NOT NULL
);
"""


def parse_ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


@dataclass(frozen=True)
class RecorderFilter:
    exclude_entities: tuple[str, ...] = ()
    exclude_attributes: tuple[str, ...] = ()
    throttle: dict[str, float] = field(default_factory=dict)
    snapshot_interval_hours: float = 6.0

    @classmethod
    def load(cls, path: Path) -> RecorderFilter:
        if not path.exists():
            return cls()
        cfg = tomllib.loads(path.read_text())
        exclude = cfg.get("exclude", {})
        return cls(
            exclude_entities=tuple(exclude.get("entities", ())),
            exclude_attributes=tuple(exclude.get("attributes", ())),
            throttle={k: float(v) for k, v in cfg.get("throttle", {}).items()},
            snapshot_interval_hours=float(cfg.get("snapshot_interval_hours", 6)),
        )

    def entity_excluded(self, entity_id: str) -> bool:
        return any(fnmatch.fnmatchcase(entity_id, p) for p in self.exclude_entities)

    def clean_attrs(self, attrs: dict[str, Any] | None) -> dict[str, Any]:
        if not attrs:
            return {}
        return {
            k: v
            for k, v in attrs.items()
            if not any(fnmatch.fnmatchcase(k, p) for p in self.exclude_attributes)
        }

    def throttle_for(self, entity_id: str) -> float:
        return max(
            (s for p, s in self.throttle.items() if fnmatch.fnmatchcase(entity_id, p)),
            default=0.0,
        )


def attr_diff(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    return {
        "set": {k: v for k, v in new.items() if k not in old or old[k] != v},
        "del": sorted(k for k in old if k not in new),
    }


@dataclass
class _Last:
    state: str | None
    attrs: dict[str, Any]
    last_updated: float
    written_at: float


class EventStore:
    def __init__(self, path: Path, rfilter: RecorderFilter | None = None) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript(SCHEMA)
        self.filter = rfilter or RecorderFilter()
        # What was last *stored* per entity. Diffs are always against this, so
        # dropped or throttled changes never make the stored history inconsistent.
        self._last: dict[str, _Last] = {}

    def close(self) -> None:
        self.db.close()

    # -- runs and registries ------------------------------------------------------

    def start_run(self, ha_version: str | None) -> int:
        cur = self.db.execute(
            "INSERT INTO recorder_runs (started, ha_version) VALUES (?, ?)",
            (time.time(), ha_version),
        )
        self.db.commit()
        return int(cur.lastrowid)

    def end_run(self, run_id: int) -> None:
        self.db.execute("UPDATE recorder_runs SET ended = ? WHERE id = ?", (time.time(), run_id))
        self.db.commit()

    def write_registry(self, kind: str, data: Any, ts: float | None = None) -> bool:
        """Store a registry listing if it differs from the last one stored for `kind`."""
        blob = _dumps(data)
        last = self.db.execute(
            "SELECT data FROM registry_snapshots WHERE kind = ? ORDER BY id DESC LIMIT 1",
            (kind,),
        ).fetchone()
        if last and last["data"] == blob:
            return False
        self.db.execute(
            "INSERT INTO registry_snapshots (ts, kind, data) VALUES (?, ?, ?)",
            (ts or time.time(), kind, blob),
        )
        self.db.commit()
        return True

    # -- writing ------------------------------------------------------------------

    def write_snapshot(self, states: list[dict[str, Any]], ts: float) -> int:
        rows = []
        for s in states:
            entity_id = s["entity_id"]
            if self.filter.entity_excluded(entity_id):
                continue
            attrs = self.filter.clean_attrs(s.get("attributes"))
            ctx = s.get("context") or {}
            rows.append((ts, entity_id, "snapshot", None, s["state"], _dumps(attrs), *_ctx(ctx)))
            self._last[entity_id] = _Last(
                s["state"], attrs, parse_ts(s.get("last_updated") or _iso(ts)), ts
            )
        self.db.executemany(_INSERT, rows)
        self.db.commit()
        return len(rows)

    def write_change(self, event: dict[str, Any]) -> bool:
        """Store one `state_changed` event. Returns False if it was filtered out."""
        data = event["data"]
        entity_id = data["entity_id"]
        if self.filter.entity_excluded(entity_id):
            return False
        new = data.get("new_state")
        ts = parse_ts(event["time_fired"])
        last = self._last.get(entity_id)

        if new is None:
            new_state, new_attrs, updated = None, {}, ts
        else:
            new_state = new["state"]
            new_attrs = self.filter.clean_attrs(new.get("attributes"))
            updated = parse_ts(new.get("last_updated") or event["time_fired"])

        old_state = last.state if last else (data.get("old_state") or {}).get("state")
        old_attrs = last.attrs if last else {}

        if last and new is not None and updated <= last.last_updated:
            return False  # already covered by a snapshot or an earlier row
        diff = attr_diff(old_attrs, new_attrs)
        state_changed = new_state != old_state
        if not state_changed and not diff["set"] and not diff["del"]:
            return False  # only excluded attributes moved
        throttle = self.filter.throttle_for(entity_id)
        if not state_changed and last and ts - last.written_at < throttle:
            return False

        self.db.execute(
            _INSERT,
            (
                ts,
                entity_id,
                "change",
                old_state,
                new_state,
                _dumps(diff),
                *_ctx(event.get("context") or {}),
            ),
        )
        self.db.commit()
        self._last[entity_id] = _Last(new_state, new_attrs, updated, ts)
        return True

    # -- queries ------------------------------------------------------------------

    def state_at(self, entity_id: str, ts: float) -> dict[str, Any] | None:
        """State and attributes of an entity at time `ts`, or None if it didn't exist."""
        base = self.db.execute(
            "SELECT id, ts, new_state, attrs FROM events "
            "WHERE entity_id = ? AND kind = 'snapshot' AND ts <= ? "
            "ORDER BY id DESC LIMIT 1",
            (entity_id, ts),
        ).fetchone()
        state, attrs, since_id, at = None, {}, 0, None
        if base:
            state, attrs, since_id, at = (
                base["new_state"],
                json.loads(base["attrs"]),
                base["id"],
                base["ts"],
            )
        for row in self.db.execute(
            "SELECT ts, new_state, attrs FROM events "
            "WHERE entity_id = ? AND kind = 'change' AND id > ? AND ts <= ? ORDER BY id",
            (entity_id, since_id, ts),
        ):
            diff = json.loads(row["attrs"])
            state, at = row["new_state"], row["ts"]
            attrs = (
                {}
                if state is None
                else {**{k: v for k, v in attrs.items() if k not in diff["del"]}, **diff["set"]}
            )
        if state is None:
            return None
        return {"entity_id": entity_id, "state": state, "attributes": attrs, "ts": at}

    def changes(self, entity_id: str, t1: float, t2: float) -> list[dict[str, Any]]:
        """State changes (not snapshots) for an entity with t1 <= ts <= t2."""
        rows = self.db.execute(
            "SELECT * FROM events WHERE entity_id = ? AND kind = 'change' "
            "AND ts >= ? AND ts <= ? ORDER BY id",
            (entity_id, t1, t2),
        ).fetchall()
        return [{**dict(r), "attrs": json.loads(r["attrs"])} for r in rows]


_INSERT = (
    "INSERT INTO events (ts, entity_id, kind, old_state, new_state, attrs, "
    "context_id, context_user_id, context_parent_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


def _dumps(obj: Any) -> str:
    return json.dumps(obj, separators=(",", ":"), sort_keys=True, default=str)


def _ctx(ctx: dict[str, Any]) -> tuple[Any, Any, Any]:
    return ctx.get("id"), ctx.get("user_id"), ctx.get("parent_id")


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts).astimezone().isoformat()
