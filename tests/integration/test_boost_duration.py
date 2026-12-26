"""A boost ends by itself once its duration has passed.

The thermostat then returns to the preset it had before the boost, or to the
user's own target without one, and says that the boost ended by itself.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context, Event
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.translation import async_get_translations
import pytest
from pytest_homeassistant.common import async_capture_events

from custom_components.better_thermostat.logbook import async_describe_events
from custom_components.better_thermostat.utils.const import (
    EVENT_MODE_CHANGED,
    EVENT_TARGET_CHANGED,
)

from .boost_room import (
    BOOST_TARGET,
    ECO_TARGET,
    TimeMachine,
    boost_entry,
    boost_room,
    call,
    select_preset,
    setpoint_of,
    shown,
)
from .conftest import (
    BT_ENTITY,
    DOMAIN,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import GENERIC_HEAT_TRV, ROOM_AC_COOLER, SEPARATE_COOLER


def _attribute(hass, name: str):
    return hass.states.get(BT_ENTITY).attributes[name]


async def test_a_boost_returns_to_the_preset_before_it(hass):
    """An hour of boost over eco ends in eco, and the TRV is turned back down."""
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert shown(hass) == ("boost", BOOST_TARGET)
    assert await writes_confirmed(hass, bt)
    boosted = setpoint_of(device)

    await time_machine.let_pass(minutes=59)
    assert shown(hass) == ("boost", BOOST_TARGET)

    await time_machine.let_pass(minutes=1)
    assert shown(hass) == ("eco", ECO_TARGET)
    assert setpoint_of(device) < boosted


async def test_a_boost_without_a_preset_returns_to_the_users_target(hass):
    """The target set by hand before the boost comes back after it."""
    bt, _, _ = await boost_room(hass, minutes=30)
    await call(hass, "set_temperature", temperature=20.5)
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")

    await time_machine.let_pass(minutes=31)

    assert shown(hass) == ("none", 20.5)


async def test_a_boost_with_a_cooler_returns_to_both_targets(hass):
    """The cooling target before the boost comes back with the heating one."""
    await build_devices(hass, GENERIC_HEAT_TRV, ROOM_AC_COOLER)
    set_room_sensor(hass, 20.0)
    entry = boost_entry(SEPARATE_COOLER, minutes=30)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await call(hass, "set_hvac_mode", hvac_mode=HVACMode.HEAT_COOL)
    await call(hass, "set_temperature", target_temp_low=20.5, target_temp_high=25.5)
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    assert _attribute(hass, "target_temp_low") == BOOST_TARGET
    assert _attribute(hass, "target_temp_high") != 25.5

    await time_machine.let_pass(minutes=31)

    assert _attribute(hass, "preset_mode") == "none"
    assert _attribute(hass, "target_temp_low") == 20.5
    assert _attribute(hass, "target_temp_high") == 25.5


@pytest.mark.parametrize("minutes", [0, None], ids=["zero", "not_stored"])
async def test_a_boost_without_a_duration_lasts_until_the_user_ends_it(hass, minutes):
    """A day later the boost still runs, and no end is shown."""
    bt, _, _ = await boost_room(hass, minutes=minutes)
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")

    await time_machine.let_pass(minutes=24 * 60)

    assert shown(hass) == ("boost", BOOST_TARGET)
    assert _attribute(hass, "boost_ends_at") is None


async def test_a_preset_selected_during_a_boost_stays(hass):
    """The end of the boost it replaced does not take the preset away."""
    bt, _, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=10)
    await select_preset(hass, "away")

    await time_machine.let_pass(minutes=120)

    assert shown(hass)[0] == "away"


async def test_a_target_set_during_a_boost_stays(hass):
    """A manual target leaves the boost, and its old end changes nothing."""
    bt, _, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await call(hass, "set_temperature", temperature=21.5)
    assert shown(hass) == ("none", 21.5)
    assert _attribute(hass, "boost_ends_at") is None

    await time_machine.let_pass(minutes=120)

    assert shown(hass) == ("none", 21.5)


async def test_a_turn_at_the_device_during_a_boost_stays(hass):
    """A TRV turned by hand leaves the boost, and its old end changes nothing."""
    bt, device, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=5)

    device._attr_native_target_temperature = 21.5
    device.async_set_context(Context())
    device.async_write_ha_state()
    assert await wait_for(hass, lambda: shown(hass) == ("none", 21.5))

    await time_machine.let_pass(minutes=120)

    assert shown(hass) == ("none", 21.5)


async def test_the_end_of_a_boost_is_shown_while_it_runs(hass):
    """The attribute names the moment the boost ends, and nothing otherwise."""
    bt, _, _ = await boost_room(hass, minutes=45)
    assert _attribute(hass, "boost_ends_at") is None
    time_machine = TimeMachine(hass, bt)

    await select_preset(hass, "boost")
    ends_at = datetime.fromisoformat(_attribute(hass, "boost_ends_at"))
    assert ends_at == time_machine.start + timedelta(minutes=45)

    await time_machine.let_pass(minutes=46)
    assert _attribute(hass, "boost_ends_at") is None


def _change_sensor(hass, bt, kind: str):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{bt.unique_id}_{kind}_change"
    )
    assert entity_id is not None
    return hass.states.get(entity_id)


async def test_the_change_sensors_and_the_logbook_name_the_end(hass, hass_admin_user):
    """The end is Better Thermostat's own, not the user's who pressed Boost."""
    bt, _, _ = await boost_room(hass, minutes=60)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost", Context(user_id=hass_admin_user.id))
    target_events = async_capture_events(hass, EVENT_TARGET_CHANGED)
    mode_events = async_capture_events(hass, EVENT_MODE_CHANGED)

    await time_machine.let_pass(minutes=61)

    for kind in ("target", "mode"):
        state = _change_sensor(hass, bt, kind)
        assert state.state == "boost_ended"
        assert state.attributes["actor"] == "better_thermostat"
        assert state.attributes["user_id"] is None
    assert _change_sensor(hass, bt, "mode").attributes["preset_after"] == "eco"

    await async_get_translations(hass, "en", "entity", {DOMAIN})
    describers: dict[str, Callable[[Event], dict[str, str]]] = {}
    async_describe_events(
        hass,
        lambda _domain, event_type, describe: describers.update({event_type: describe}),
    )
    for event_type, events in (
        (EVENT_TARGET_CHANGED, target_events),
        (EVENT_MODE_CHANGED, mode_events),
    ):
        (event,) = events
        message = describers[str(event_type)](Event(str(event_type), dict(event.data)))[
            "message"
        ]
        assert message.endswith("(Boost ended, Better Thermostat)")
