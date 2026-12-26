"""The triggers and conditions an automation aims at rooms rather than devices.

Home Assistant resolves the target of such a trigger or condition itself: an
area or label brings in every climate entity it holds, the TRVs behind the
thermostat among them. The first half of these tests drives a running
thermostat through its sensors and TRVs, so each trigger is held to what the
thermostat really publishes. The second half writes the states of a registered
thermostat that is not running, which makes every transition the test's own.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
import json
from unittest.mock import patch

from homeassistant.components import automation
from homeassistant.const import (
    ATTR_TEMPERATURE,
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.helpers import (
    area_registry as ar,
    entity_registry as er,
    label_registry as lr,
)
from homeassistant.helpers.condition import (
    async_get_all_descriptions as async_get_condition_descriptions,
)
from homeassistant.helpers.trigger import (
    async_get_all_descriptions as async_get_trigger_descriptions,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM
import probatio as vol
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.better_thermostat.condition import CONDITIONS
from custom_components.better_thermostat.core.desired import HeatingBlock
from custom_components.better_thermostat.trigger import TRIGGERS
from custom_components.better_thermostat.utils import clock
from custom_components.better_thermostat.utils.automation_state import (
    SELECTABLE_HEATING_BLOCKS,
)
from custom_components.better_thermostat.utils.watcher import (
    STARTUP_CRITICAL_GRACE_PERIOD,
)

from .conftest import (
    BT_ENTITY,
    CRITICAL_GRACE,
    DOMAIN,
    SENSOR_ID,
    WINDOW_ID,
    WiredRoom,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, GROUP_OF_THREE, SEPARATE_COOLER, TRV_ID

FIRST = "climate.first_room"
SECOND = "climate.second_room"
FOREIGN = "climate.foreign"

ERROR = json.dumps(["climate.trv"])
NO_ERROR = "[]"

# A thermostat that heats a cold room with nothing wrong.
AT_WORK = {
    "current_temperature": 18.0,
    ATTR_TEMPERATURE: 21.0,
    "errors": NO_ERROR,
    "degraded_mode": False,
    "heating_blocked_by": None,
}

# The change each trigger watches for, and the condition that passes after it.
CASES = {
    "target_temperature_reached": (
        "is_target_temperature_reached",
        {"current_temperature": 21.0},
    ),
    "device_error_detected": ("has_device_error", {"errors": ERROR}),
    "degraded_mode_entered": ("is_degraded", {"degraded_mode": True}),
    "heating_blocked": ("is_heating_blocked", {"heating_blocked_by": "window"}),
}


async def _arm(hass, trigger_type, target, **options):
    """Arm an automation on a trigger and return the calls it makes."""
    calls = async_mock_service(hass, "test", "triggered")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": trigger_type,
                "triggers": {
                    "trigger": f"{DOMAIN}.{trigger_type}",
                    "target": target,
                    "options": options,
                },
                "actions": {
                    "action": "test.triggered",
                    "data": {"entity_id": "{{ trigger.entity_id }}"},
                },
            }
        },
    )
    await hass.async_block_till_done()
    (entity_id,) = hass.states.async_entity_ids(automation.DOMAIN)
    assert hass.states.get(entity_id).state == "on"
    return calls


async def _checker(hass, condition_type, target, **options):
    """Return a function that runs an automation guarded by a condition."""
    calls = async_mock_service(hass, "test", "passed")
    assert await async_setup_component(
        hass,
        automation.DOMAIN,
        {
            automation.DOMAIN: {
                "alias": condition_type,
                "triggers": {"trigger": "event", "event_type": "check"},
                "conditions": {
                    "condition": f"{DOMAIN}.{condition_type}",
                    "target": target,
                    "options": options,
                },
                "actions": {"action": "test.passed"},
            }
        },
    )
    await hass.async_block_till_done()
    (entity_id,) = hass.states.async_entity_ids(automation.DOMAIN)
    assert hass.states.get(entity_id).state == "on"

    async def passes() -> bool:
        before = len(calls)
        hass.bus.async_fire("check")
        await hass.async_block_till_done()
        return len(calls) > before

    return passes


async def _publish(hass, entity_id, mode="heat", **changes):
    """Publish a working thermostat's state with some attributes changed."""
    attributes = {**AT_WORK, **changes}
    hass.states.async_set(
        entity_id,
        mode,
        {name: value for name, value in attributes.items() if value is not Ellipsis},
    )
    await hass.async_block_till_done()


@pytest.fixture
async def area(hass):
    """Return an area that holds two thermostats and one foreign climate entity."""
    area_id = ar.async_get(hass).async_create("Upstairs").id
    label_id = lr.async_get(hass).async_create("Bedrooms").label_id
    registry = er.async_get(hass)
    for entity_id, platform in (
        (FIRST, DOMAIN),
        (SECOND, DOMAIN),
        (FOREIGN, "other_integration"),
    ):
        entry = registry.async_get_or_create(
            "climate",
            platform,
            entity_id,
            suggested_object_id=entity_id.removeprefix("climate."),
        )
        assert entry.entity_id == entity_id
        registry.async_update_entity(entity_id, area_id=area_id, labels={label_id})
        await _publish(hass, entity_id)
    return {"area_id": area_id}


# --- A running thermostat ---------------------------------------------------


async def test_a_room_that_warms_up_reaches_its_target(hass, fake_trv):
    """The trigger fires once when the measured room gets to the target."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    calls = await _arm(
        hass, "target_temperature_reached", {"entity_id": [BT_ENTITY, TRV_ID]}
    )
    target = hass.states.get(BT_ENTITY).attributes[ATTR_TEMPERATURE]
    assert hass.states.get(BT_ENTITY).attributes["current_temperature"] < target

    bt.last_external_sensor_change = dt_util.now() - timedelta(hours=1)
    set_room_sensor(hass, target + 0.5)

    assert await wait_for(hass, lambda: calls)
    assert [call.data["entity_id"] for call in calls] == [BT_ENTITY]


@pytest.mark.parametrize("device_role", [SEPARATE_COOLER], indirect=True, ids=str)
async def test_a_range_is_reached_at_its_heating_end(hass, device_role: WiredRoom):
    """With a cooler the lower end of the published range is the target."""
    set_room_sensor(hass, 15.0)
    entry = make_entry(device_role.scenario)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await bt.async_set_hvac_mode("heat_cool")
    assert await wait_for(
        hass, lambda: "target_temp_low" in hass.states.get(BT_ENTITY).attributes
    )
    attributes = hass.states.get(BT_ENTITY).attributes
    assert attributes.get(ATTR_TEMPERATURE) is None
    assert attributes["target_temp_low"] < attributes["target_temp_high"]
    calls = await _arm(hass, "target_temperature_reached", {"entity_id": BT_ENTITY})

    bt.last_external_sensor_change = dt_util.now() - timedelta(hours=1)
    set_room_sensor(hass, attributes["target_temp_low"])

    assert await wait_for(hass, lambda: calls)


async def test_an_open_window_blocks_the_heating(hass, fake_trv):
    """The block an open window causes fires the trigger for that reason."""
    set_room_sensor(hass, 18.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(GENERIC_HEAT_TRV, with_window=True)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    calls = await _arm(
        hass, "heating_blocked", {"entity_id": BT_ENTITY}, reason=["window"]
    )

    hass.states.async_set(WINDOW_ID, "on")

    assert await wait_for(hass, lambda: calls)


async def test_a_lost_room_sensor_enters_degraded_mode(hass, fake_trv):
    """A room sensor that drops out fires the degraded trigger."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    calls = await _arm(hass, "degraded_mode_entered", {"entity_id": BT_ENTITY})

    hass.states.async_set(SENSOR_ID, STATE_UNAVAILABLE)

    assert await wait_for(hass, lambda: calls)


@pytest.mark.parametrize("trv_group", [GROUP_OF_THREE], indirect=True, ids=str)
async def test_a_trv_that_drops_out_is_a_device_error(hass, trv_group):
    """One lost TRV of a group fires the error trigger."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(trv_group.scenario)
    with patch(CRITICAL_GRACE, timedelta(0)):
        await setup_entry(hass, entry)
        await wait_for_startup(hass, entry)
        calls = await _arm(hass, "device_error_detected", {"entity_id": BT_ENTITY})
        assert json.loads(hass.states.get(BT_ENTITY).attributes["errors"]) == []

        trv_group[0].set_available(False)

        assert await wait_for(hass, lambda: calls)


@pytest.mark.parametrize("trv_group", [GROUP_OF_THREE], indirect=True, ids=str)
async def test_a_trv_still_missing_after_a_reload_is_a_device_error_again(
    hass, trv_group
):
    """A reload empties the error list, and the end of the grace period refills it."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(trv_group.scenario)
    with patch(CRITICAL_GRACE, timedelta(0)):
        await setup_entry(hass, entry)
        await wait_for_startup(hass, entry)
        calls = await _arm(hass, "device_error_detected", {"entity_id": BT_ENTITY})
        trv_group[0].set_available(False)
        assert await wait_for(hass, lambda: calls)

    grace = STARTUP_CRITICAL_GRACE_PERIOD.total_seconds()
    ends_of_grace: list[Callable[[datetime], None]] = []
    call_later = clock.async_call_later

    def hold_the_end_of_grace(hass, delay, action):
        """Keep the timer that ends the grace period for the test to fire."""
        if grace - 10 < delay <= grace:
            ends_of_grace.append(action)
            return lambda: None
        return call_later(hass, delay, action)

    with patch.object(clock, "async_call_later", new=hold_the_end_of_grace):
        assert await hass.config_entries.async_reload(entry.entry_id)
        # The startup waits one grace period for the missing TRV and arms
        # another one when it goes on without it.
        entry.runtime_data.climate._critical_grace_until = dt_util.utcnow()
        bt = await wait_for_startup(hass, entry)
        await hass.async_block_till_done()
    assert json.loads(hass.states.get(BT_ENTITY).attributes["errors"]) == []
    assert len(calls) == 1
    (end_grace,) = ends_of_grace

    after_grace = dt_util.now() + STARTUP_CRITICAL_GRACE_PERIOD
    with patch.object(bt.clock, "now", return_value=after_grace):
        end_grace(after_grace)
        assert await wait_for(hass, lambda: len(calls) == 2)


@pytest.mark.parametrize(
    ("reasons", "fired"),
    [(["hvac_off"], 2), (["hvac_off", "valve_maintenance"], 1)],
    ids=["interrupted", "bridged"],
)
@pytest.mark.parametrize(
    "fake_trv",
    [replace(GENERIC_HEAT_TRV, valve_maintenance=True)],
    indirect=True,
    ids=str,
)
async def test_valve_maintenance_interrupts_a_reason_unless_it_is_chosen(
    hass, fake_trv, reasons, fired
):
    """A run hides that the thermostat is off, which ends the reason for a while."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    calls = await _arm(
        hass, "heating_blocked", {"entity_id": BT_ENTITY}, reason=reasons
    )
    await bt.async_set_hvac_mode("off")
    assert await wait_for(hass, lambda: calls)
    changes = async_capture_events(hass, EVENT_STATE_CHANGED)

    await bt._run_valve_maintenance([TRV_ID])
    await hass.async_block_till_done()

    blocks = [
        state.attributes["heating_blocked_by"]
        for change in changes
        if (state := change.data["new_state"]) is not None
        and state.entity_id == BT_ENTITY
    ]
    assert "valve_maintenance" in blocks
    assert blocks[-1] == "hvac_off"
    assert len(calls) == fired


# --- Targets ----------------------------------------------------------------


@pytest.mark.parametrize("trigger_type", CASES)
async def test_an_area_trigger_watches_its_thermostats_only(hass, area, trigger_type):
    """Of the climate entities in an area, only Better Thermostats trigger."""
    _condition, change = CASES[trigger_type]
    calls = await _arm(hass, trigger_type, area)

    await _publish(hass, FOREIGN, **change)
    assert calls == []

    await _publish(hass, FIRST, **change)
    await _publish(hass, SECOND, **change)
    assert [call.data["entity_id"] for call in calls] == [FIRST, SECOND]


@pytest.mark.parametrize("trigger_type", CASES)
async def test_a_condition_on_an_area_tests_its_thermostats_only(
    hass, area, trigger_type
):
    """A foreign climate entity neither passes nor blocks a condition."""
    condition_type, change = CASES[trigger_type]
    passes = await _checker(hass, condition_type, area)

    await _publish(hass, FOREIGN, **change)
    assert not await passes()

    await _publish(hass, FIRST, **change)
    assert await passes()


@pytest.mark.parametrize("trigger_type", CASES)
async def test_all_thermostats_of_an_area_have_to_match(hass, area, trigger_type):
    """With ``all``, one thermostat that does not match holds the condition."""
    condition_type, change = CASES[trigger_type]
    passes = await _checker(hass, condition_type, area, behavior="all")

    await _publish(hass, FIRST, **change)
    assert not await passes()

    await _publish(hass, SECOND, **change)
    assert await passes()


async def test_a_foreign_entity_named_outright_does_not_trigger(hass, area):
    """Naming a foreign climate entity does not make it a Better Thermostat."""
    calls = await _arm(hass, "heating_blocked", {"entity_id": FOREIGN})

    await _publish(hass, FOREIGN, heating_blocked_by="window")

    assert calls == []


async def test_a_label_reaches_the_thermostats_that_carry_it(hass, area):
    """A label is as good a target as an area."""
    (label,) = lr.async_get(hass).async_list_labels()
    calls = await _arm(hass, "heating_blocked", {"label_id": label.label_id})

    await _publish(hass, FIRST, heating_blocked_by="door")

    assert len(calls) == 1


async def test_the_last_thermostat_of_an_area_triggers_for_all(hass, area):
    """With ``all``, the trigger waits for the last thermostat of the area."""
    calls = await _arm(hass, "target_temperature_reached", area, behavior="all")

    await _publish(hass, FIRST, current_temperature=22.0)
    assert calls == []

    await _publish(hass, SECOND, current_temperature=22.0)
    assert len(calls) == 1


# --- Transitions ------------------------------------------------------------


@pytest.mark.parametrize("trigger_type", CASES)
@pytest.mark.parametrize("gone", [STATE_UNAVAILABLE, STATE_UNKNOWN])
async def test_coming_back_is_not_the_change(hass, area, trigger_type, gone):
    """A thermostat that returns with the state already there does not trigger."""
    _condition, change = CASES[trigger_type]
    calls = await _arm(hass, trigger_type, {"entity_id": FIRST})
    hass.states.async_set(FIRST, gone, {})
    await hass.async_block_till_done()

    await _publish(hass, FIRST, **change)

    assert calls == []


@pytest.mark.parametrize("trigger_type", CASES)
async def test_a_thermostat_that_first_appears_does_not_trigger(
    hass, area, trigger_type
):
    """The first state of a thermostat is no change."""
    _condition, change = CASES[trigger_type]
    calls = await _arm(hass, trigger_type, {"entity_id": FIRST})
    hass.states.async_remove(FIRST)
    await hass.async_block_till_done()

    await _publish(hass, FIRST, **change)

    assert calls == []


@pytest.mark.parametrize("trigger_type", CASES)
async def test_a_state_that_lasts_triggers_once(hass, area, trigger_type):
    """Further updates while the state lasts do not trigger again."""
    _condition, change = CASES[trigger_type]
    calls = await _arm(hass, trigger_type, {"entity_id": FIRST})

    await _publish(hass, FIRST, **change)
    await _publish(hass, FIRST, current_humidity=50, **change)
    assert len(calls) == 1

    await _publish(hass, FIRST)
    await _publish(hass, FIRST, **change)
    assert len(calls) == 2


@pytest.mark.parametrize("trigger_type", CASES)
async def test_an_unavailable_thermostat_passes_no_condition(hass, area, trigger_type):
    """A thermostat that is gone neither has an error nor a warm room."""
    condition_type, change = CASES[trigger_type]
    passes = await _checker(hass, condition_type, {"entity_id": FIRST})
    await _publish(hass, FIRST, mode=STATE_UNAVAILABLE, **change)

    assert not await passes()


@pytest.mark.parametrize(
    ("before", "after", "fires"),
    [
        ({"current_temperature": 20.9}, {"current_temperature": 20.9}, False),
        ({"current_temperature": 20.9}, {"current_temperature": 21.0}, True),
        ({"current_temperature": 20.0}, {ATTR_TEMPERATURE: 17.0}, True),
        ({"current_temperature": None}, {"current_temperature": 22.0}, False),
        ({ATTR_TEMPERATURE: None}, {"current_temperature": 22.0}, False),
        ({"current_temperature": 20.0}, {"current_temperature": None}, False),
    ],
    ids=[
        "still_below",
        "warmed_to_it",
        "target_lowered",
        "reading_returns",
        "target_returns",
        "reading_lost",
    ],
)
async def test_the_target_is_reached_from_a_known_temperature_below(
    hass, area, before, after, fires
):
    """Only a room known to be below its target can reach it."""
    calls = await _arm(hass, "target_temperature_reached", {"entity_id": FIRST})
    await _publish(hass, FIRST, **before)

    await _publish(hass, FIRST, **after)

    assert bool(calls) is fires


async def test_a_thermostat_without_a_reading_does_not_hold_up_a_trigger(hass, area):
    """With ``all``, the trigger leaves out a thermostat with nothing to compare."""
    await _publish(hass, SECOND, current_temperature=None)
    calls = await _arm(hass, "target_temperature_reached", area, behavior="all")

    await _publish(hass, FIRST, current_temperature=21.0)

    assert len(calls) == 1


async def test_a_thermostat_without_a_reading_does_not_hold_up_a_condition(hass, area):
    """With ``all``, the condition leaves out a thermostat with nothing to compare."""
    await _publish(hass, SECOND, current_temperature=None)
    passes = await _checker(hass, "is_target_temperature_reached", area, behavior="all")

    await _publish(hass, FIRST, current_temperature=21.0)

    assert await passes()


async def test_fahrenheit_readings_compare_like_celsius(hass, area):
    """Room and target share the unit the thermostat publishes in."""
    hass.config.units = US_CUSTOMARY_SYSTEM
    unit = {"temperature_unit": UnitOfTemperature.FAHRENHEIT}
    calls = await _arm(hass, "target_temperature_reached", {"entity_id": FIRST})
    await _publish(
        hass, FIRST, current_temperature=69.0, **{ATTR_TEMPERATURE: 70.0}, **unit
    )
    assert calls == []

    await _publish(
        hass, FIRST, current_temperature=70.0, **{ATTR_TEMPERATURE: 70.0}, **unit
    )

    assert len(calls) == 1


@pytest.mark.parametrize("errors", ["", "{", "{}", "null", None, Ellipsis])
async def test_an_unreadable_error_list_is_no_error(hass, area, errors):
    """A list that cannot be read neither triggers nor lets the next one trigger."""
    calls = await _arm(hass, "device_error_detected", {"entity_id": FIRST})

    await _publish(hass, FIRST, errors=errors)
    await _publish(hass, FIRST, errors=ERROR)

    assert calls == []


async def test_a_second_error_is_the_same_trouble(hass, area):
    """A TRV that joins another in error does not trigger again."""
    calls = await _arm(hass, "device_error_detected", {"entity_id": FIRST})

    await _publish(hass, FIRST, errors=ERROR)
    await _publish(hass, FIRST, errors=json.dumps(["climate.trv", "climate.other"]))

    assert len(calls) == 1


# --- Reasons ----------------------------------------------------------------


@pytest.mark.parametrize("reason", SELECTABLE_HEATING_BLOCKS)
async def test_every_reason_counts_without_a_choice(hass, area, reason):
    """Without a choice, whatever blocks the heating triggers."""
    calls = await _arm(hass, "heating_blocked", {"entity_id": FIRST})

    await _publish(hass, FIRST, heating_blocked_by=reason)

    assert len(calls) == 1


async def test_a_reason_that_was_not_chosen_does_not_count(hass, area):
    """Only the chosen reasons trigger, whichever block came before."""
    calls = await _arm(
        hass, "heating_blocked", {"entity_id": FIRST}, reason=["door", "hvac_off"]
    )

    await _publish(hass, FIRST, heating_blocked_by="window")
    assert calls == []
    await _publish(hass, FIRST, heating_blocked_by="door")
    assert len(calls) == 1
    await _publish(hass, FIRST, heating_blocked_by="hvac_off")
    assert len(calls) == 1


async def test_the_condition_reads_the_chosen_reason(hass, area):
    """A single reason may be given as a plain word."""
    passes = await _checker(
        hass, "is_heating_blocked", {"entity_id": FIRST}, reason="door"
    )

    await _publish(hass, FIRST, heating_blocked_by="window")
    assert not await passes()
    await _publish(hass, FIRST, heating_blocked_by="door")
    assert await passes()


@pytest.mark.parametrize("reason", [[], ["rain"], ["startup"]])
@pytest.mark.parametrize("kind", ["trigger", "condition"])
async def test_a_reason_that_can_never_come_is_refused(hass, area, kind, reason):
    """An automation on a reason nobody publishes is reported, not armed."""
    schema = {
        "trigger": TRIGGERS["heating_blocked"],
        "condition": CONDITIONS["is_heating_blocked"],
    }[kind]
    with pytest.raises(vol.Invalid, match="reason"):
        await schema.async_validate_config(
            hass, {"target": {"entity_id": FIRST}, "options": {"reason": reason}}
        )


# --- Durations --------------------------------------------------------------


async def test_a_trigger_waits_out_its_duration(hass, area):
    """A block that ends before the duration is over does not trigger."""
    calls = await _arm(
        hass, "heating_blocked", {"entity_id": FIRST}, **{"for": {"minutes": 5}}
    )
    await _publish(hass, FIRST, heating_blocked_by="window")
    await _publish(hass, FIRST)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert calls == []

    await _publish(hass, FIRST, heating_blocked_by="window")
    assert calls == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("reasons", "fired"),
    [(["hvac_off"], 0), (["hvac_off", "valve_maintenance"], 1)],
    ids=["starts_over", "bridged"],
)
async def test_the_duration_runs_on_only_between_chosen_reasons(
    hass, area, freezer, reasons, fired
):
    """A maintenance run in between restarts the duration unless it is chosen."""
    calls = await _arm(
        hass,
        "heating_blocked",
        {"entity_id": FIRST},
        reason=reasons,
        **{"for": {"minutes": 5}},
    )
    await _publish(hass, FIRST, heating_blocked_by="hvac_off")
    freezer.tick(timedelta(minutes=4))
    await _publish(hass, FIRST, heating_blocked_by="valve_maintenance")
    await _publish(hass, FIRST, heating_blocked_by="hvac_off")

    freezer.tick(timedelta(minutes=2))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    assert len(calls) == fired

    freezer.tick(timedelta(minutes=4))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1


@pytest.mark.parametrize("trigger_type", CASES)
async def test_a_condition_counts_from_the_change_it_names(
    hass, area, freezer, trigger_type
):
    """The duration starts with the change, however long the mode has lasted."""
    condition_type, change = CASES[trigger_type]
    freezer.tick(timedelta(hours=1))
    await _publish(hass, FIRST, **change)
    passes = await _checker(
        hass, condition_type, {"entity_id": FIRST}, **{"for": {"minutes": 5}}
    )
    assert not await passes()

    freezer.tick(timedelta(minutes=6))
    assert await passes()


# --- What the editor offers -------------------------------------------------


async def test_the_editor_describes_every_trigger_and_condition(hass, fake_trv):
    """A loaded thermostat is enough for the editor to list and describe them all."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(GENERIC_HEAT_TRV)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    assert await async_setup_component(hass, automation.DOMAIN, {})
    await hass.async_block_till_done()
    triggers = await async_get_trigger_descriptions(hass)
    conditions = await async_get_condition_descriptions(hass)
    thermostat_triggers = (
        "degraded_mode_entered",
        "device_error_detected",
        "heating_blocked",
        "target_temperature_reached",
    )
    assert set(thermostat_triggers) <= set(TRIGGERS)
    described = {
        **{name: triggers[f"{DOMAIN}.{name}"] for name in thermostat_triggers},
        **{name: conditions[f"{DOMAIN}.{name}"] for name in CONDITIONS},
    }
    for name, description in described.items():
        assert description is not None, name
        (entity_filter,) = description["target"]["entity"]
        assert entity_filter["domain"] == ["climate"], name
        assert entity_filter["integration"] == DOMAIN, name
    for name in ("heating_blocked", "is_heating_blocked"):
        description = described[name]
        assert description is not None
        options = description["fields"]["reason"]["selector"]["select"]["options"]
        assert tuple(options) == SELECTABLE_HEATING_BLOCKS
    assert set(HeatingBlock) - set(SELECTABLE_HEATING_BLOCKS) == {HeatingBlock.STARTUP}
