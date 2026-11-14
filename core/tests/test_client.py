import asyncio
import inspect

import pytest

from monty_core.ha import AuthError, HAClient, HAError, ReadOnlyViolation
from monty_core.ha import client as client_module

from .conftest import TOKEN, state, state_changed


async def test_auth_and_snapshot(fake_ha):
    ha, url = fake_ha
    async with HAClient(url, TOKEN) as client:
        assert client.ha_version == "2026.9.3"
        states = await client.get_states()
        assert {s["entity_id"] for s in states} >= {"light.kitchen", "climate.office"}
        assert len(await client.list_entities()) == 7
        await client.ping()
        assert (await client.current_user())["is_admin"] is False
    assert ha.received[0] == {"type": "auth", "access_token": TOKEN}


async def test_bad_token_raises_auth_error(fake_ha):
    _, url = fake_ha
    with pytest.raises(AuthError):
        async with HAClient(url, "wrong"):
            pass


async def test_events_arrive_on_queue(fake_ha):
    ha, url = fake_ha
    async with HAClient(url, TOKEN) as client:
        await client.subscribe("state_changed")
        new = state("light.kitchen", "off", "2026-11-14T20:05:00+00:00")
        await ha.push(state_changed("light.kitchen", new))
        event = await client.next_event(wait_s=1)
        assert event["data"]["new_state"]["state"] == "off"


async def test_error_result_raises(fake_ha):
    ha, url = fake_ha
    ha.unauthorized.add("config/device_registry/list")
    async with HAClient(url, TOKEN) as client:
        with pytest.raises(HAError) as exc:
            await client.list_devices()
        assert exc.value.code == "unauthorized"


async def test_write_commands_are_refused_before_sending(fake_ha):
    ha, url = fake_ha
    async with HAClient(url, TOKEN) as client:
        for command in ("call_service", "execute_script", "config/area_registry/update"):
            with pytest.raises(ReadOnlyViolation):
                await client._command(command, domain="alarm_control_panel", service="alarm_disarm")
        with pytest.raises(ReadOnlyViolation):
            await client.subscribe("call_service")
        await asyncio.sleep(0.05)
    sent = {m.get("type") for m in ha.received}
    assert sent <= {"auth"}, f"write command reached HA: {sent}"


def test_client_has_no_service_call_method():
    """Safety rule 1: no way to call a service exists until Phase 5."""
    names = {name.lower() for name, _ in inspect.getmembers(client_module.HAClient)}
    assert not any("service" in n or "execute" in n for n in names)
    assert not any(
        "service" in c or "execute" in c or c.endswith(("/update", "/create", "/delete"))
        for c in client_module.READ_ONLY_COMMANDS
    )
