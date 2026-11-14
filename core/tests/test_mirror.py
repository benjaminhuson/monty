from monty_core.mirror import UNASSIGNED, HouseMirror

from .conftest import AREAS, DEVICES, ENTITIES, FLOORS, STATES, state


def make_mirror() -> HouseMirror:
    m = HouseMirror()
    m.load_registries(AREAS, FLOORS, DEVICES, ENTITIES)
    m.load_states(STATES)
    return m


def by_name(rooms):
    return {r.name: r for r in rooms}


def entity_ids(room):
    return {s["entity_id"] for d in room.devices for s in d.entities}


def test_rooms_ordered_by_floor_then_name_with_unassigned_last():
    names = [r.name for r in make_mirror().rooms()]
    assert names == ["Kitchen", "Porch", "Office", UNASSIGNED]


def test_entity_area_overrides_device_area():
    rooms = by_name(make_mirror().rooms())
    assert entity_ids(rooms["Office"]) == {"climate.office"}
    assert rooms["Office"].floor == "First floor"
    assert rooms["Office"].devices[0].name == "Office Valve"  # name_by_user wins


def test_diagnostic_entities_hidden_unless_asked():
    m = make_mirror()
    assert entity_ids(by_name(m.rooms())["Kitchen"]) == {"light.kitchen"}
    all_rooms = by_name(m.rooms(include_secondary=True))
    assert "sensor.kitchen_bulb_rssi" in entity_ids(all_rooms["Kitchen"])


def test_service_and_disabled_left_out_and_rest_unassigned():
    rooms = by_name(make_mirror().rooms())
    unassigned = entity_ids(rooms[UNASSIGNED])
    assert unassigned == {"camera.garden", "input_boolean.guest_mode"}
    every = set().union(*(entity_ids(r) for r in rooms.values()))
    assert "sun.sun" not in every and "switch.disabled" not in every


def test_unassigned_devices_counts_only_real_enabled_devices():
    m = make_mirror()
    assert {d["id"] for d in m.unassigned_devices()} == {"d_valve", "d_cam"}


def test_state_changed_updates_and_removes():
    m = make_mirror()
    m.apply_state_changed(
        {"entity_id": "light.kitchen", "new_state": state("light.kitchen", "off")}
    )
    assert m.states["light.kitchen"]["state"] == "off"
    m.apply_state_changed({"entity_id": "light.kitchen", "new_state": None})
    assert "light.kitchen" not in m.states
