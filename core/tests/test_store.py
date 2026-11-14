import json

import pytest

from monty_core.config import CORE_ROOT
from monty_core.store import EventStore, RecorderFilter, attr_diff, parse_ts

from .conftest import state, state_changed

T0 = "2026-11-14T20:00:00+00:00"
T1 = "2026-11-14T20:05:00+00:00"
T2 = "2026-11-14T20:10:00+00:00"
T3 = "2026-11-14T20:15:00+00:00"


@pytest.fixture
def store(tmp_path):
    f = RecorderFilter(exclude_attributes=("access_token", "media_position*"))
    s = EventStore(tmp_path / "events.sqlite", f)
    yield s
    s.close()


def test_attr_diff():
    assert attr_diff({"a": 1, "b": 2}, {"a": 1, "b": 3, "c": 4}) == {
        "set": {"b": 3, "c": 4},
        "del": [],
    }
    assert attr_diff({"a": 1}, {}) == {"set": {}, "del": ["a"]}


def test_state_at_replays_diffs_from_snapshot(store):
    store.write_snapshot(
        [state("light.kitchen", "on", T0, brightness=128, color_mode="xy")], parse_ts(T0)
    )
    assert store.write_change(
        state_changed(
            "light.kitchen",
            state("light.kitchen", "on", T1, brightness=200, color_mode="xy"),
            fired=T1,
        )
    )
    assert store.write_change(
        state_changed("light.kitchen", state("light.kitchen", "off", T2, color_mode="xy"), fired=T2)
    )

    at = lambda t: store.state_at("light.kitchen", parse_ts(t))  # noqa: E731
    assert at(T0)["attributes"] == {"brightness": 128, "color_mode": "xy"}
    assert at(T1)["attributes"]["brightness"] == 200
    assert at(T2) == {
        "entity_id": "light.kitchen",
        "state": "off",
        "attributes": {"color_mode": "xy"},
        "ts": parse_ts(T2),
    }
    assert store.state_at("light.kitchen", parse_ts(T0) - 1) is None

    # Changes store diffs, not full attributes.
    rows = store.changes("light.kitchen", parse_ts(T0), parse_ts(T3))
    assert [r["new_state"] for r in rows] == ["on", "off"]
    assert rows[1]["attrs"] == {"set": {}, "del": ["brightness"]}


def test_excluded_attributes_never_stored_and_alone_do_not_make_a_row(store):
    store.write_snapshot(
        [state("camera.garden", "idle", T0, access_token="a", friendly_name="Garden")], parse_ts(T0)
    )
    raw = store.db.execute("SELECT attrs FROM events").fetchone()["attrs"]
    assert "access_token" not in json.loads(raw)
    # Token rotation only: dropped.
    assert not store.write_change(
        state_changed(
            "camera.garden",
            state("camera.garden", "idle", T1, access_token="b", friendly_name="Garden"),
            fired=T1,
        )
    )
    assert store.db.execute("SELECT count(*) FROM events").fetchone()[0] == 1


def test_changes_already_in_snapshot_are_skipped(store):
    # Subscribed before the snapshot: the queued event is older than the snapshot's state.
    store.write_snapshot([state("light.kitchen", "off", T1)], parse_ts(T1))
    assert not store.write_change(
        state_changed("light.kitchen", state("light.kitchen", "off", T1), fired=T1)
    )
    assert not store.write_change(
        state_changed("light.kitchen", state("light.kitchen", "on", T0), fired=T0)
    )


def test_entity_removed_and_recreated(store):
    store.write_snapshot([state("switch.tree", "on", T0)], parse_ts(T0))
    assert store.write_change(state_changed("switch.tree", None, fired=T1))
    assert store.state_at("switch.tree", parse_ts(T1)) is None
    assert store.write_change(
        state_changed("switch.tree", state("switch.tree", "off", T2), fired=T2)
    )
    assert store.state_at("switch.tree", parse_ts(T2))["state"] == "off"


def test_new_entity_without_snapshot(store):
    assert store.write_change(
        state_changed("light.new", state("light.new", "on", T1, brightness=10), fired=T1)
    )
    assert store.state_at("light.new", parse_ts(T1))["attributes"] == {"brightness": 10}


def test_context_user_is_recorded(store):
    store.write_change(
        state_changed("light.kitchen", state("light.kitchen", "on", T1), fired=T1, user_id="u-ben")
    )
    assert store.changes("light.kitchen", 0, parse_ts(T3))[0]["context_user_id"] == "u-ben"


def test_throttle_applies_to_attribute_only_changes(tmp_path):
    s = EventStore(tmp_path / "t.sqlite", RecorderFilter(throttle={"sensor.*": 600}))
    s.write_snapshot([state("sensor.rssi", "on", T0, rssi=-60)], parse_ts(T0))
    assert not s.write_change(
        state_changed("sensor.rssi", state("sensor.rssi", "on", T1, rssi=-61), fired=T1)
    )
    assert s.write_change(
        state_changed("sensor.rssi", state("sensor.rssi", "off", T2, rssi=-61), fired=T2)
    )
    assert s.write_change(
        state_changed(
            "sensor.rssi",
            state("sensor.rssi", "off", "2026-11-14T20:21:00+00:00", rssi=-70),
            fired="2026-11-14T20:21:00+00:00",
        )
    )
    s.close()


def test_registry_written_only_when_changed(store):
    assert store.write_registry("areas", [{"area_id": "a"}])
    assert not store.write_registry("areas", [{"area_id": "a"}])
    assert store.write_registry("areas", [{"area_id": "b"}])


def test_shipped_recorder_config_loads():
    f = RecorderFilter.load(CORE_ROOT / "recorder.toml")
    assert "access_token" in f.exclude_attributes
    assert f.snapshot_interval_hours > 0
