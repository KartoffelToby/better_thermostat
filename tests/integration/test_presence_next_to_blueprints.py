"""The shipped blueprints run next to the presence of a thermostat.

The presence blueprint selects Away for the same absence, before or after the
thermostat does, and the weekly schedule goes on through it. Neither leaves a
room in Away once somebody is back.
"""

import asyncio
from datetime import timedelta
from pathlib import Path

from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import load_yaml_dict
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from .conftest import BT_ENTITY
from .presence_room import ANNA, MOTION, presence_room

BLUEPRINTS = Path(__file__).parents[2] / "blueprints"


async def _run_blueprint(hass, name: str, **inputs) -> None:
    """Set up an automation from a shipped blueprint for the thermostat."""
    path = BLUEPRINTS / name
    blueprint = Blueprint(
        load_yaml_dict(str(path)),
        path=name,
        expected_domain="automation",
        schema=BLUEPRINT_SCHEMA,
    )
    given = {"thermostat_target": {"entity_id": BT_ENTITY}} | inputs
    config = dict(
        BlueprintInputs(
            blueprint, {"use_blueprint": {"path": name, "input": given}}
        ).async_substitute()
    )
    config |= {"id": name, "alias": name}
    assert await async_setup_component(hass, "automation", {"automation": [config]})
    await hass.async_block_till_done()


async def _cycle_the_loop() -> None:
    """Let everything run that does not wait for the clock.

    ``async_block_till_done`` would wait forever for a run parked in the delay
    of the presence blueprint.
    """
    for _ in range(100):
        await asyncio.sleep(0)


async def _pass(room, *, minutes: int) -> None:
    """Move the time on minute by minute, with a run possibly parked."""
    for _ in range(minutes):
        room.clock.advance(60)
        room.elapsed += 60
        async_fire_time_changed(
            room.hass, room.start + timedelta(seconds=room.elapsed + 1)
        )
        await _cycle_the_loop()


async def _report(room, entity_id: str, state: str) -> None:
    """Let a source report, with a run possibly parked."""
    room.hass.states.async_set(entity_id, state)
    await _cycle_the_loop()


@pytest.mark.parametrize("away_delay", [0, 5, 10, 20])
@pytest.mark.parametrize("home_preset", ["none", "comfort"])
async def test_the_presence_blueprint_leaves_no_room_in_away(
    hass, away_delay, home_preset
):
    room = await presence_room(hass)
    await room.select("eco")
    await _run_blueprint(
        hass,
        "presence_away_preset.yaml",
        presence_entities=[ANNA],
        away_delay=away_delay,
        home_preset=home_preset,
    )

    await _report(room, ANNA, "not_home")
    await _pass(room, minutes=40)
    assert (room.shown[0], room.phase) == ("away", "away")
    await _report(room, ANNA, "home")

    assert room.phase == "present"
    assert room.shown[0] == "eco"


async def test_a_detection_ends_an_away_the_blueprint_selected_first(hass):
    """The blueprint knows the persons only, and hears of no guest."""
    room = await presence_room(hass, sensors=(MOTION,))
    await room.select("eco")
    await _run_blueprint(
        hass, "presence_away_preset.yaml", presence_entities=[ANNA], away_delay=0
    )

    await _report(room, MOTION, "off")
    await _report(room, ANNA, "not_home")
    await _pass(room, minutes=31)
    assert (room.shown[0], room.phase) == ("away", "away")
    await _report(room, MOTION, "on")

    assert (room.shown[0], room.phase) == ("eco", "present")


@pytest.mark.parametrize(("with_presence", "after"), [(False, "eco"), (True, "sleep")])
async def test_the_preset_of_the_schedule_applies_after_a_return(
    hass, with_presence, after
):
    """Slots change twice while nobody is home.

    With its own presence mode the schedule skips them and selects the slot of
    the moment on the arrival. Its templates read the real time, which stands
    still here, so that is the slot the test began in.
    """
    hours_to_noon = 12 - dt_util.utcnow().hour
    await hass.config.async_set_time_zone(f"Etc/GMT{-hours_to_noon:+d}")
    room = await presence_room(hass)
    await room.select("sleep")
    now = dt_util.now()
    slots = {}
    for index, (minutes, preset) in enumerate(
        ((-30, "sleep"), (20, "comfort"), (30, "eco"), (300, "comfort")), start=1
    ):
        at = (now + timedelta(minutes=minutes)).strftime("%H:%M:%S")
        for day in ("weekday", "saturday", "sunday"):
            slots[f"slot{index}_time_{day}"] = at
            slots[f"slot{index}_preset_{day}"] = preset
    await _run_blueprint(
        hass,
        "weekly_heating_schedule.yaml",
        **{"enable_presence_mode": with_presence, "presence_entity": [ANNA]},
        vacation_preset="away",
        **slots,
    )

    await _report(room, ANNA, "not_home")
    await _pass(room, minutes=25)
    assert room.shown[0] == "away"
    await _pass(room, minutes=10)
    assert room.shown[0] == "away"
    await _report(room, ANNA, "home")

    assert room.phase == "present"
    assert room.shown[0] == after
    await hass.services.async_call(
        "automation", "turn_off", {"entity_id": "all"}, blocking=True
    )
