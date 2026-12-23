"""Tests for the internal heating target offset."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context, State
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.number import (
    BetterThermostatTargetOffsetNumber,
)
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.helpers import regulation_target
from tests.factories import ThermostatStandIn, trv_record


@pytest.fixture
def thermostat():
    """Build a thermostat with an initially empty control queue."""
    bt = ThermostatStandIn()
    bt.unique_id = "test"
    bt.device_name = "Test"
    bt.target_offset = 0.0
    bt.heat_target_temperature = 19.0
    bt.bt_min_temp = 5.0
    bt.bt_max_temp = 24.0
    bt.cooler_entity_id = None
    bt.startup_running = False
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    bt.clock = FakeClock(monotonic_value=100.0)
    bt.real_trvs = dict[str, Trv]()
    bt.devices_released = False
    bt.released_trvs = set()
    return bt


@pytest.mark.parametrize(
    ("target", "calibration_offset", "expected"),
    [
        (5.0, -10.0, 5.0),
        (24.0, 10.0, 24.0),
        (20.0, -1.0, 19.0),
        (20.0, 2.0, 22.0),
        (5.0, 2.0, 7.0),
        (24.0, -2.0, 22.0),
        (20.0, -2.0, 18.0),
    ],
)
def test_regulation_target_clamps_offset_to_room_range(
    thermostat, target, calibration_offset, expected
):
    """An offset cannot move regulation outside the heating range."""
    thermostat.heat_target_temperature = target
    thermostat.target_offset = calibration_offset

    assert regulation_target(thermostat) == pytest.approx(expected)


@pytest.mark.parametrize(
    ("heat_target", "cool_target_temperature", "target_offset", "expected"),
    [
        (21.0, 22.0, 2.0, 21.5),
        (21.0, 22.0, 0.5, 21.5),
        (21.0, 22.0, 0.25, 21.25),
        (21.0, 22.0, -2.0, 19.0),
        (21.5, 22.0, 2.0, 21.5),
        (21.0, 21.0, 2.0, 21.0),
        (21.0, None, 2.0, 23.0),
    ],
)
def test_regulation_target_stays_one_step_below_the_cooling_target(
    thermostat, heat_target, cool_target_temperature, target_offset, expected
):
    """A positive offset stops one step below the cooling target, which keeps its value."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.cool_target_temperature = cool_target_temperature
    thermostat.bt_target_temperature_step = 0.5
    thermostat.heat_target_temperature = heat_target
    thermostat.target_offset = target_offset

    assert regulation_target(thermostat) == pytest.approx(expected)
    assert thermostat.cool_target_temperature == cool_target_temperature


def test_regulation_target_ignores_the_cooling_target_without_a_cooler(thermostat):
    """Without a cooler the shifted target is bounded by the range alone."""
    thermostat.cool_target_temperature = 22.0
    thermostat.heat_target_temperature = 21.0
    thermostat.target_offset = 2.0

    assert regulation_target(thermostat) == 23.0


@pytest.mark.parametrize("hvac_mode", [HVACMode.HEAT, HVACMode.HEAT_COOL])
@pytest.mark.parametrize("target_offset", [-2.0, 2.0])
@pytest.mark.parametrize(("reported", "expected"), [(35.0, 21.5), (20.0, 20.0)])
def test_inbound_heat_clamp_keeps_the_displayed_target_below_cooling(
    thermostat, hvac_mode, target_offset, reported, expected
):
    """A TRV report stays one step below the cooling target for either sign."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.hvac_mode = hvac_mode
    thermostat.heat_target_temperature = 19.0
    thermostat.target_offset = target_offset
    thermostat.bt_target_temperature_step = 0.5
    thermostat.cool_target_temperature = 22.0

    adopted = BetterThermostat._clamp_inbound_heat_target(thermostat, reported)

    assert adopted == expected
    thermostat.heat_target_temperature = adopted
    assert regulation_target(thermostat) < thermostat.cool_target_temperature


@pytest.mark.parametrize("hvac_mode", [HVACMode.COOL, HVACMode.HEAT_COOL])
@pytest.mark.parametrize("target_offset", [-2.0, 2.0])
@pytest.mark.parametrize(("heat_target", "expected"), [(5.0, 5.5), (30.0, 30.0)])
def test_inbound_cool_clamp_clears_the_displayed_heat_target(
    thermostat, hvac_mode, target_offset, heat_target, expected
):
    """A cooler report clears the heat target within the cooling range."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.hvac_mode = hvac_mode
    thermostat.heat_target_temperature = heat_target
    thermostat.target_offset = target_offset
    thermostat.bt_target_temperature_step = 0.5
    thermostat.cool_min_temperature = 16.0
    thermostat.cool_max_temperature = 30.0

    adopted = BetterThermostat._clamp_inbound_cool_target(thermostat, 0.0)

    assert adopted == expected


@pytest.mark.parametrize("target_offset", [-2.0, 2.0])
@pytest.mark.parametrize(
    ("enforcer", "hvac_mode", "expected"),
    [
        ("cool", HVACMode.HEAT, 20.0),
        ("cool", HVACMode.HEAT_COOL, 20.5),
        ("heat", HVACMode.HEAT, 20.0),
        ("heat", HVACMode.HEAT_COOL, 19.5),
    ],
)
def test_ordering_enforcers_ignore_the_offset(
    thermostat, enforcer, hvac_mode, target_offset, expected
):
    """The displayed targets are ordered the same way whatever the offset."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.hvac_mode = hvac_mode
    thermostat.heat_target_temperature = 20.0
    thermostat.target_offset = target_offset
    thermostat.bt_target_temperature_step = 0.5
    thermostat.cool_target_temperature = 20.0
    thermostat.cool_min_temperature = 16.0
    thermostat.cool_max_temperature = 35.0

    if enforcer == "cool":
        BetterThermostat._enforce_cool_above_heat(thermostat)
        assert thermostat.cool_target_temperature == expected
    else:
        BetterThermostat._enforce_heat_below_cool(thermostat)
        assert thermostat.heat_target_temperature == expected


@pytest.mark.parametrize("target_offset", [-2.0, 2.0])
def test_heat_minimum_boundary_resolves_cooling_order_for_both_offsets(
    thermostat, target_offset
):
    """When the heat minimum pins adoption, enforcement lifts cooling a step."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.hvac_mode = HVACMode.HEAT_COOL
    thermostat.heat_target_temperature = 5.0
    thermostat.bt_min_temp = 5.0
    thermostat.target_offset = target_offset
    thermostat.bt_target_temperature_step = 0.5
    thermostat.cool_target_temperature = 5.0
    thermostat.cool_min_temperature = 5.0
    thermostat.cool_max_temperature = 35.0

    adopted = BetterThermostat._clamp_inbound_heat_target(thermostat, 35.0)
    thermostat.heat_target_temperature = adopted
    BetterThermostat._enforce_cool_above_heat(thermostat)

    assert adopted == thermostat.bt_min_temp
    assert thermostat.cool_target_temperature == 5.5


@pytest.mark.parametrize("target_offset", [-2.0, 2.0])
def test_cool_maximum_boundary_resolves_heating_order_for_both_offsets(
    thermostat, target_offset
):
    """At the cooling maximum, heating yields one step below it."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.hvac_mode = HVACMode.HEAT_COOL
    thermostat.heat_target_temperature = 30.0
    thermostat.bt_max_temp = 30.0
    thermostat.target_offset = target_offset
    thermostat.bt_target_temperature_step = 0.5
    thermostat.cool_min_temperature = 16.0
    thermostat.cool_max_temperature = 30.0

    adopted = BetterThermostat._clamp_inbound_cool_target(thermostat, 0.0)
    thermostat.cool_target_temperature = adopted
    BetterThermostat._enforce_heat_below_cool(thermostat)

    assert adopted == thermostat.cool_max_temperature
    assert thermostat.heat_target_temperature == 29.5


async def test_offset_change_leaves_the_cooling_target_alone(thermostat):
    """Changing the offset leaves a cooling target the user set as it is."""
    thermostat.cooler_entity_id = "climate.cooler"
    thermostat.cool_target_temperature = 22.0
    thermostat.heat_target_temperature = 21.0
    thermostat.bt_target_temperature_step = 0.5
    thermostat.hvac_mode = HVACMode.HEAT_COOL
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(2.0)

    assert thermostat.cool_target_temperature == 22.0
    assert regulation_target(thermostat) == 21.5

    await entity.async_set_native_value(0.0)

    assert thermostat.cool_target_temperature == 22.0
    assert regulation_target(thermostat) == 21.0


@pytest.mark.parametrize(
    ("unit", "value", "expected"),
    [(UnitOfTemperature.CELSIUS, 0.5, 0.5), (UnitOfTemperature.FAHRENHEIT, 0.9, 0.5)],
)
async def test_set_offset_in_system_unit(thermostat, unit, value, expected):
    """Temperature differences convert without an absolute-temperature shift."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, unit)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(value)

    assert thermostat.target_offset == pytest.approx(expected)
    assert entity.native_value == pytest.approx(value)
    assert thermostat.heat_target_temperature == 19.0
    assert thermostat.control_queue_task.get_nowait() is thermostat


async def test_offset_call_is_the_cause_of_the_cycle_it_asks_for(thermostat):
    """The cycle an offset call asks for answers that call; a restore answers none."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()
    call = Context(user_id="user")
    entity.async_set_context(call)

    with patch(
        "custom_components.better_thermostat.number.request_control_cycle"
    ) as request:
        await entity.async_set_native_value(0.5)
        entity._apply_offset(1.0)

    assert [c.kwargs["origin"] for c in request.call_args_list] == [call, None]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -10.1, 10.1])
async def test_invalid_offset_is_rejected(thermostat, value):
    """Invalid settings leave the regulation state and queue unchanged."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    await entity.async_set_native_value(value)
    assert thermostat.target_offset == 0.0
    assert thermostat.control_queue_task.empty()


@pytest.mark.parametrize(
    ("saved", "unit", "expected"),
    [
        ("-0.5", UnitOfTemperature.CELSIUS, -0.5),
        ("0.9", UnitOfTemperature.FAHRENHEIT, 0.5),
    ],
)
async def test_restore_offset(thermostat, saved, unit, expected):
    """Restored states retain their saved temperature difference unit."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()
    state = State(
        "number.test_target_offset", saved, attributes={"unit_of_measurement": unit}
    )
    entity.async_get_last_state = AsyncMock(return_value=state)
    with patch.object(entity, "_follow_thermostat"):
        await entity.async_added_to_hass()
    assert thermostat.target_offset == pytest.approx(expected)
    assert thermostat.control_queue_task.get_nowait() is thermostat


@pytest.mark.parametrize("saved", ["unknown", "unavailable"])
async def test_restore_ignores_a_state_that_is_not_a_number(thermostat, saved):
    """A saved state without a value leaves the offset and the queue untouched."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_get_last_state = AsyncMock(
        return_value=State("number.test_target_offset", saved)
    )
    with patch.object(entity, "_follow_thermostat"):
        await entity.async_added_to_hass()
    assert thermostat.target_offset == 0.0
    assert thermostat.control_queue_task.empty()


@pytest.mark.parametrize(
    ("hvac_mode", "startup_running"), [(HVACMode.OFF, False), (HVACMode.HEAT, True)]
)
async def test_offset_change_requests_no_cycle_while_off_or_starting(
    thermostat, hvac_mode, startup_running
):
    """An offset set while the room is off or starting up waits for its next cycle."""
    thermostat.bt_hvac_mode = hvac_mode
    thermostat.startup_running = startup_running
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(0.5)

    assert thermostat.target_offset == 0.5
    assert thermostat.control_queue_task.empty()


async def test_pending_cycle_is_coalesced(thermostat):
    """Changing the offset while a control cycle is pending does not block."""
    thermostat.control_queue_task.put_nowait(thermostat)
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()
    await asyncio.wait_for(entity.async_set_native_value(0.5), timeout=1)
    assert thermostat.target_offset == 0.5
    assert thermostat.control_queue_task.qsize() == 1


async def test_offset_change_discards_reports_held_before_it(thermostat):
    """A report held before an offset change is not decoded with the new offset."""
    trv = trv_record(entity_id="climate.trv")
    trv.unread_report = MagicMock()
    trv.held_turn = (MagicMock(), MagicMock())
    thermostat.real_trvs = {"climate.trv": trv}
    thermostat.hass.states.get.return_value = None
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(0.5)

    assert trv.unread_report is None
    assert trv.held_turn is None


async def test_an_accepted_offset_is_stamped_as_a_user_change(thermostat):
    """An offset the user sets counts as a user change at the time it is set."""
    thermostat.clock.advance(5.0)
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(0.5)

    assert thermostat.last_user_change_monotonic == 105.0


@pytest.mark.parametrize("value", [0.0, float("nan"), 10.1])
async def test_a_rejected_or_unchanged_offset_is_no_user_change(thermostat, value):
    """An offset that is invalid or already set leaves the user-change time alone."""
    entity = BetterThermostatTargetOffsetNumber(thermostat, UnitOfTemperature.CELSIUS)
    entity.async_write_ha_state = MagicMock()

    await entity.async_set_native_value(value)

    assert thermostat.last_user_change_monotonic is None
