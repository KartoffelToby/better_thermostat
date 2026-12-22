"""What a report says about a TRV Better Thermostat just switched on."""

from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.better_thermostat.events.trv import _note_wake_up, hand_over_trv
from custom_components.better_thermostat.trv import (
    SWITCHBOT_WAKE_UP_SECONDS,
    SWITCHBOT_WAKE_UP_SETPOINT,
    WithdrawnHvacMode,
)
from custom_components.better_thermostat.utils.helpers import is_switchbot_matter_trv
from tests.factories import DEFAULT_TRV_ID, make_bt

MAXIMUM = 30.0


def _state(mode: HVACMode, setpoint: float) -> State:
    return State(DEFAULT_TRV_ID, mode, {"temperature": setpoint, "max_temp": MAXIMUM})


@pytest.mark.parametrize("cooling", [False, True], ids=["heating", "cooling"])
def test_the_cooling_channel_ends_the_wake_up(cooling: bool) -> None:
    """A shared device that cools holds no maximum it woke up to heat with."""
    bt = make_bt()
    bt.cooler_entity_id = None
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    trv.woken_at = bt.clock.monotonic()
    woke_with = _state(HVACMode.HEAT, MAXIMUM)
    _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)
    assert trv.wake_up_setpoint == MAXIMUM

    with patch(
        "custom_components.better_thermostat.events.trv.cooling_owns_dual_role_report",
        return_value=cooling,
    ):
        _note_wake_up(bt, trv, DEFAULT_TRV_ID, woke_with, woke_with)

    assert trv.wake_up_setpoint == (None if cooling else MAXIMUM)
    assert (trv.woken_at is None) is cooling


@pytest.mark.parametrize(
    ("woke_with", "reported"),
    [(SWITCHBOT_WAKE_UP_SETPOINT, MAXIMUM), (MAXIMUM, SWITCHBOT_WAKE_UP_SETPOINT)],
    ids=["default_then_maximum", "maximum_then_default"],
)
def test_the_other_wake_up_setpoint_is_a_press_once_the_time_is_over(
    woke_with: float, reported: float
) -> None:
    """A device awake for long that leaves the setpoint it woke with was turned."""
    trv = make_bt().real_trvs[DEFAULT_TRV_ID]
    trv.woken_at = 100.0
    trv.note_wake_up_setpoint(woke_with, MAXIMUM, 101.0, switchbot=True)
    late = 101.0 + SWITCHBOT_WAKE_UP_SECONDS
    trv.note_wake_up_setpoint(woke_with, MAXIMUM, late, switchbot=True)
    assert trv.superseded_setpoint_values(late) == [woke_with]

    trv.note_wake_up_setpoint(reported, MAXIMUM, late, switchbot=True)
    assert trv.superseded_setpoint_values(late) == []


@pytest.mark.parametrize("lands_in_time", [True, False])
def test_a_switch_that_did_not_answer_wakes_the_device_when_it_lands(
    lands_in_time: bool,
) -> None:
    """A switch-on whose call timed out starts the wake-up time as it lands."""
    bt = make_bt()
    bt.cooler_entity_id = None
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    now = bt.clock.monotonic()
    sent_at = now - 25.0
    trv.woken_at = sent_at
    trv.system_mode_received = True
    trv.withdrawn_hvac_mode = WithdrawnHvacMode(
        mode=HVACMode.HEAT, until=now + (60.0 if lands_in_time else -1.0)
    )

    _note_wake_up(
        bt, trv, DEFAULT_TRV_ID, _state(HVACMode.OFF, 7.0), _state(HVACMode.HEAT, 7.0)
    )

    assert trv.woken_at is not None
    assert (trv.woken_at > sent_at) is lands_in_time


@pytest.mark.parametrize(
    ("platform", "manufacturer", "expected"),
    [
        ("matter", "SwitchBot", True),
        ("matter", "switchbot ", True),
        ("matter", "Eve Systems", False),
        ("matter", None, False),
        ("switchbot", "SwitchBot", False),
    ],
)
async def test_a_switchbot_trv_is_known_by_its_manufacturer_under_matter(
    hass, platform: str, manufacturer: str | None, expected: bool
) -> None:
    """The bridged device carries no model id, so the registries tell."""
    entry = MockConfigEntry(domain=platform)
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(platform, "trv")},
        manufacturer=manufacturer,
    )
    trv = er.async_get(hass).async_get_or_create(
        "climate", platform, "trv", config_entry=entry, device_id=device.id
    )
    assert is_switchbot_matter_trv(hass, trv.entity_id) is expected


async def test_a_trv_without_a_device_is_no_switchbot_trv(hass) -> None:
    """Neither an unregistered entity nor one without a device names a maker."""
    trv = er.async_get(hass).async_get_or_create("climate", "matter", "trv")
    assert not is_switchbot_matter_trv(hass, trv.entity_id)
    assert not is_switchbot_matter_trv(hass, "climate.unregistered")


@pytest.mark.parametrize(
    ("holds", "still_known"), [(MAXIMUM, True), (22.0, False)], ids=["still", "left"]
)
def test_a_take_back_knows_the_wake_up_setpoint_only_while_it_is_held(
    holds: float, still_known: bool
) -> None:
    """A TRV turned away while it was the user's can be turned back afterwards."""
    bt = make_bt()
    bt.cooler_entity_id = None
    bt.released_trvs = set()
    bt.devices_released = False
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.return_value = _state(HVACMode.HEAT, holds)
    trv = bt.real_trvs[DEFAULT_TRV_ID]
    trv.awaiting_initialization = False
    trv.wake_up_setpoint = MAXIMUM

    hand_over_trv(bt, DEFAULT_TRV_ID, trv)

    assert trv.wake_up_setpoint == (MAXIMUM if still_known else None)
