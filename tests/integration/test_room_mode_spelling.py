"""A room that is on holds one mode, whichever way it was switched on.

Better Thermostat publishes a room with a cooler as ``heat_cool`` and a room
without one as ``heat``, and it drives each device in the mode that device
heats in. Behind both edges the room holds a single intent, "on", so every
way of switching it on (first start, the mode service, the temperature service
carrying a mode, a press at the device, a restart) ends in the same internal
mode, the same published state and the same command to the device.
"""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.trv import WithdrawnHvacMode
from custom_components.better_thermostat.utils import controlling
from custom_components.better_thermostat.utils.controlling import reconcile_tick
from custom_components.better_thermostat.utils.retry import DeviceCallTimeoutError

from .conftest import (
    BT_ENTITY,
    COOLER_RESEND,
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import (
    DUAL_ROLE,
    DUAL_ROLE_AC,
    GENERIC_HEAT_TRV,
    HEAT_ONLY,
    SEPARATE_COOLER,
    RoleScenario,
)
from .write_hold import deferring_next_write, holding_next_write, poll_until

HEAT_COOL_OFFERING_TRV_ROOM = replace(
    SEPARATE_COOLER,
    name="heat_cool_offering_trv_room",
    trv=replace(
        GENERIC_HEAT_TRV,
        name="heat_cool_offering_trv",
        hvac_modes=(HVACMode.OFF, HVACMode.HEAT, HVACMode.HEAT_COOL),
    ),
)
"""A room with a cooler whose radiator also offers ``heat_cool``.

A device that runs ``heat_cool`` runs its own thermostat against its own pair
of targets, so the radiator has to be driven in ``heat``.
"""

HEAT_COOL_OFFERING_DUAL_ROLE = replace(
    DUAL_ROLE,
    name="heat_cool_offering_dual_role",
    trv=replace(
        DUAL_ROLE_AC,
        name="heat_cool_offering_dual_role_ac",
        hvac_modes=(HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL, HVACMode.OFF),
    ),
)
"""One entity that heats and cools and also offers ``heat_cool``."""

RECONCILE_REQUEST = (
    "custom_components.better_thermostat.utils.controlling.request_control_cycle"
)

EVENT_REQUEST = "custom_components.better_thermostat.events.trv.request_control_cycle"

SCENARIOS = [HEAT_COOL_OFFERING_TRV_ROOM, HEAT_COOL_OFFERING_DUAL_ROLE, HEAT_ONLY]


@pytest.fixture(autouse=True)
def _no_write_budget():
    """Let a write follow the previous one without waiting out the budget."""
    with patch(WRITE_BUDGET, 0.0):
        yield


async def _settle(hass, rounds: int = 120) -> None:
    for _ in range(rounds):
        await asyncio.sleep(0)
        await hass.async_block_till_done()


def _on_spelling(scenario: RoleScenario) -> HVACMode:
    """Return the mode the room publishes while it is on."""
    return HVACMode.HEAT if scenario.cooler_entity_id is None else HVACMode.HEAT_COOL


async def _start(hass, scenario: RoleScenario):
    devices = await build_devices(
        hass, *(p for p in (scenario.trv, scenario.cooler) if p is not None)
    )
    set_room_sensor(hass, 19.0)
    entry = make_entry(scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass)
    return entry, bt, devices[0]


async def _set_mode(hass, mode: HVACMode) -> None:
    await hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {"entity_id": BT_ENTITY, "hvac_mode": mode},
        blocking=True,
    )
    await _settle(hass)


def _assert_on(hass, bt, device, scenario: RoleScenario) -> None:
    """The room holds "on", publishes its on spelling and heats the device."""
    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert hass.states.get(BT_ENTITY).state == _on_spelling(scenario)
    assert device.hvac_mode == HVACMode.HEAT
    assert HVACMode.HEAT_COOL not in device.set_hvac_mode_calls


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
async def test_first_start_holds_the_room_on(hass, scenario):
    """A room that starts heating holds "on"."""
    _, bt, device = await _start(hass, scenario)

    _assert_on(hass, bt, device, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
async def test_the_mode_service_holds_the_room_on(hass, scenario):
    """Switching the room on through the mode service holds "on"."""
    _, bt, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)

    await _set_mode(hass, _on_spelling(scenario))

    _assert_on(hass, bt, device, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
@pytest.mark.parametrize("spelling", [HVACMode.HEAT, HVACMode.HEAT_COOL])
async def test_either_on_spelling_holds_the_room_on(hass, scenario, spelling):
    """The entity's mode handler takes both on spellings as "on".

    The published mode list offers only one of them, but device actions and
    the entity's own callers reach the handler with either.
    """
    _, bt, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)

    await bt.async_set_hvac_mode(spelling)
    await _settle(hass)

    _assert_on(hass, bt, device, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
@pytest.mark.parametrize("spelling", [HVACMode.HEAT, HVACMode.HEAT_COOL])
async def test_the_temperature_service_with_a_mode_holds_the_room_on(
    hass, scenario, spelling
):
    """A temperature call that carries either on spelling holds "on"."""
    _, bt, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)

    await bt.async_set_temperature(temperature=21.0, hvac_mode=spelling)
    await _settle(hass)

    _assert_on(hass, bt, device, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
async def test_a_press_at_the_device_holds_the_room_on(hass, scenario):
    """A device switched to heat at the device turns the room on and stays in heat."""
    _, bt, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)
    assert await writes_confirmed(hass, bt)
    device.set_hvac_mode_calls.clear()

    device._attr_hvac_mode = HVACMode.HEAT
    device.async_set_context(Context())
    device.async_write_ha_state()
    await _settle(hass)

    _assert_on(hass, bt, device, scenario)


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s.name)
async def test_a_restart_holds_the_room_on_and_leaves_the_device_alone(hass, scenario):
    """A room restored from its published state holds "on" and sends no mode."""
    entry, _, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)
    await _set_mode(hass, _on_spelling(scenario))
    device.set_hvac_mode_calls.clear()

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    bt = await wait_for_startup(hass, entry)
    await _settle(hass)

    _assert_on(hass, bt, device, scenario)
    assert device.set_hvac_mode_calls == []
    assert hass.states.get(BT_ENTITY).attributes.get("main_mode") == HVACMode.HEAT


async def test_a_heat_cool_offering_radiator_is_never_switched_to_heat_cool(hass):
    """Across every way of switching a cooler room, its radiator stays in heat.

    The room is switched off and on through the service, on at the radiator,
    on again through the service and restarted. A radiator that offers
    ``heat_cool`` would take that mode as an instruction to run its own
    thermostat, and the press at the radiator must stand as the user made it.
    """
    scenario = HEAT_COOL_OFFERING_TRV_ROOM
    entry, bt, device = await _start(hass, scenario)
    await _set_mode(hass, HVACMode.OFF)
    await _set_mode(hass, HVACMode.HEAT_COOL)
    await _set_mode(hass, HVACMode.OFF)
    assert await writes_confirmed(hass, bt)
    device._attr_hvac_mode = HVACMode.HEAT
    device.async_set_context(Context())
    device.async_write_ha_state()
    await _settle(hass)
    await _set_mode(hass, HVACMode.HEAT_COOL)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    bt = await wait_for_startup(hass, entry)
    await _settle(hass)

    _assert_on(hass, bt, device, scenario)
    assert device.set_hvac_mode_calls == [HVACMode.OFF, HVACMode.HEAT, HVACMode.OFF]


async def _room_at(hass, bt, room: float) -> None:
    """Let the room sensor report ``room`` and the following cycle run."""
    bt.last_external_sensor_change = dt_util.now() - timedelta(hours=1)
    set_room_sensor(hass, room)
    await _settle(hass)


@pytest.mark.parametrize("path", ["first_start", "service", "knob", "restart"])
async def test_a_dual_role_device_cools_and_heats_whichever_way_the_room_is_on(
    hass, path
):
    """A device that is heater and cooler cools when due and heats when due.

    It is handed from one channel to the other in cool and heat, never in
    ``heat_cool``, which would make it run its own pair of targets, and it is
    off while the room sits between the two targets.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        entry, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        if path != "first_start":
            await _set_mode(hass, HVACMode.OFF)
        if path in ("service", "restart"):
            await _set_mode(hass, HVACMode.HEAT_COOL)
        if path == "knob":
            assert await writes_confirmed(hass, bt)
            device._attr_hvac_mode = HVACMode.HEAT
            device.async_set_context(Context())
            device.async_write_ha_state()
            await _settle(hass)
        if path == "restart":
            assert await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            bt = await wait_for_startup(hass, entry)
            await _settle(hass)

        await _room_at(hass, bt, 27.0)
        assert (device.hvac_mode, device.native_target_temperature) == (
            HVACMode.COOL,
            24.0,
        )

        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF

        await _room_at(hass, bt, 19.0)
        assert device.hvac_mode == HVACMode.HEAT

        await _room_at(hass, bt, 27.0)
        assert (device.hvac_mode, device.native_target_temperature) == (
            HVACMode.COOL,
            24.0,
        )
        assert HVACMode.HEAT_COOL not in device.set_hvac_mode_calls


async def test_a_dual_role_device_resting_off_after_cooling_is_not_reconciled(hass):
    """An AC the heating channel switched off after cooling is converged.

    The cooling channel left its own setpoint on the device, which the
    heating channel never commanded and does not write while the device is
    off, so the reconciler has nothing to re-send and queues no cycle.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert (device.hvac_mode, device.native_target_temperature) == (
            HVACMode.OFF,
            24.0,
        )
        device.set_hvac_mode_calls.clear()

        with patch(RECONCILE_REQUEST) as queued:
            for _ in range(3):
                await reconcile_tick(bt)
                await _settle(hass)

        assert queued.call_count == 0
        assert device.set_hvac_mode_calls == []


async def test_a_refused_cool_write_does_not_switch_the_resting_room_off(hass):
    """An AC that refuses COOL while resting off keeps the room on.

    The device still reports OFF, so its next ordinary report is no press
    that switched it off.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF

        with patch.object(
            device, "async_set_hvac_mode", side_effect=HomeAssistantError("refused")
        ):
            await _room_at(hass, bt, 27.0)
        assert device.hvac_mode == HVACMode.OFF
        assert bt.real_trvs[device.entity_id].hvac_mode == HVACMode.OFF

        device._attr_current_temperature = 26.5
        device.async_set_context(Context())
        device.async_write_ha_state()
        await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.HEAT
        assert hass.states.get(BT_ENTITY).state == HVACMode.HEAT_COOL


async def test_an_accepted_cool_write_waits_for_the_ac_to_report_it(hass):
    """An AC that has not applied COOL yet keeps the room on, and then cools.

    Until the device reports the mode it was sent, a report still carrying
    OFF is the device answering late, not a press that switched it off.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF

        async with deferring_next_write(device, "async_set_hvac_mode") as deferred:
            await _room_at(hass, bt, 27.0)
            assert device.hvac_mode == HVACMode.OFF

            device._attr_current_temperature = 26.5
            device.async_set_context(Context())
            device.async_write_ha_state()
            await _settle(hass)
            assert bt.bt_hvac_mode == HVACMode.HEAT

            await deferred.land()
            await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.HEAT
        assert device.hvac_mode == HVACMode.COOL
        assert bt.real_trvs[device.entity_id].hvac_mode == HVACMode.COOL


async def test_an_ac_switched_off_at_the_device_while_cooling_switches_the_room_off(
    hass,
):
    """A press of OFF at an AC that has taken COOL is the user's.

    The mode the AC left for COOL is BT's own superseded command only until
    the AC reports COOL; a press of that mode afterwards is a press.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF
        await _room_at(hass, bt, 27.0)
        assert device.hvac_mode == HVACMode.COOL
        await _room_at(hass, bt, 27.2)

        device._attr_hvac_mode = HVACMode.OFF
        device.async_set_context(Context())
        device.async_write_ha_state()
        await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.OFF


async def test_an_ac_reporting_cool_takes_a_press_of_off_before_the_next_cycle(hass):
    """A report of COOL ends the protection of the mode the AC left.

    The AC's own echo of the COOL command comes back in Better Thermostat's
    context and is not read, so the mode it left is still remembered as
    withdrawn. No control cycle runs between the next report and the press,
    so that report alone has to tell the press from the old command landing
    late.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        await _room_at(hass, bt, 27.0)
        assert device.hvac_mode == HVACMode.COOL

        trv = bt.real_trvs[device.entity_id]
        trv.withdrawn_hvac_mode = WithdrawnHvacMode(
            mode=HVACMode.OFF, until=bt.clock.monotonic() + 360.0
        )
        with patch(RECONCILE_REQUEST), patch(EVENT_REQUEST):
            device._attr_current_temperature = 26.5
            device.async_set_context(Context())
            device.async_write_ha_state()
            await _settle(hass)

            device._attr_hvac_mode = HVACMode.OFF
            device.async_set_context(Context())
            device.async_write_ha_state()
            await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.OFF


async def test_an_ac_echoing_cool_takes_a_press_of_off_before_the_next_cycle(hass):
    """The AC's own echo of COOL ends the protection of the mode it left.

    The echo comes back in Better Thermostat's context and requests no
    cycle, so no cycle finding the AC in COOL follows it before the press.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF

        async with deferring_next_write(device, "async_set_hvac_mode") as deferred:
            await _room_at(hass, bt, 27.0)
            trv = bt.real_trvs[device.entity_id]
            assert trv.withdrawn_hvac_mode is not None
            with patch(RECONCILE_REQUEST), patch(EVENT_REQUEST):
                assert bt.context is not None
                device.async_set_context(bt.context)
                await deferred.land()
                await _settle(hass)
                assert device.hvac_mode == HVACMode.COOL

                device._attr_hvac_mode = HVACMode.OFF
                device.async_set_context(Context())
                device.async_write_ha_state()
                await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.OFF


@pytest.mark.parametrize("cool_report_before", [False, True])
async def test_an_unanswered_off_landing_late_on_a_cooling_ac_is_no_press(
    hass, cool_report_before
):
    """The heating channel's OFF that lands late on an AC in COOL is its own.

    The room falls between the targets, and the OFF that moves the AC out of
    COOL goes unanswered. Until the AC applies it, the AC keeps reporting
    COOL, a new reading included; none of those reports supersedes the OFF,
    so the OFF landing late is Better Thermostat's command, not a press. No
    cycle runs between the reports, so no resent OFF renews the record.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        assert device.hvac_mode == HVACMode.COOL

        with patch.object(
            controlling,
            "write_hvac_mode",
            autospec=True,
            side_effect=DeviceCallTimeoutError("no answer"),
        ) as unanswered:
            await _room_at(hass, bt, 22.0)
            assert [call.args[2] for call in unanswered.await_args_list] == [
                HVACMode.OFF
            ]
            assert device.hvac_mode == HVACMode.COOL
            trv = bt.real_trvs[device.entity_id]
            assert trv.withdrawn_hvac_mode is not None

            with patch(RECONCILE_REQUEST), patch(EVENT_REQUEST):
                if cool_report_before:
                    device._attr_current_temperature = 23.5
                    device.async_set_context(Context())
                    device.async_write_ha_state()
                    await _settle(hass)
                    assert trv.withdrawn_hvac_mode is not None

                device._attr_hvac_mode = HVACMode.OFF
                device.async_set_context(Context())
                device.async_write_ha_state()
                await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_an_ac_switched_off_while_its_cool_command_is_answered_switches_the_room_off(
    hass,
):
    """A press of OFF after the AC took COOL is the user's, mid-write included.

    The AC applies COOL and reports it while the service call is still open,
    and the user switches it off before the call returns. The mode it left
    can no longer land late once it reports COOL, so the press is adopted.
    """
    scenario = HEAT_COOL_OFFERING_DUAL_ROLE
    with patch(COOLER_RESEND, 0.0):
        _, bt, device = await _start(hass, scenario)
        await hass.services.async_call(
            CLIMATE_DOMAIN,
            SERVICE_SET_TEMPERATURE,
            {"entity_id": BT_ENTITY, "target_temp_low": 20.0, "target_temp_high": 24.0},
            blocking=True,
        )
        await _settle(hass)
        await _room_at(hass, bt, 27.0)
        await _room_at(hass, bt, 22.0)
        assert device.hvac_mode == HVACMode.OFF

        async with holding_next_write(device, "async_set_hvac_mode") as held:
            bt.last_external_sensor_change = dt_util.now() - timedelta(hours=1)
            set_room_sensor(hass, 27.0)
            await held.wait_reached(hass)
            assert device.hvac_mode == HVACMode.COOL

            device._attr_hvac_mode = HVACMode.OFF
            device.async_set_context(Context())
            device.async_write_ha_state()
            assert bt.ignore_states, "the press has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _settle(hass)

        assert bt.bt_hvac_mode == HVACMode.OFF
