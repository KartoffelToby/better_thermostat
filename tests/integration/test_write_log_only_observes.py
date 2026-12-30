"""Confirming a write changes nothing about what is written next, or when.

Two rooms with the same TRV get the same sequence of reports and the same
changes of the target. One holds what its TRV reports of its valve and its
offset against the write log, the other does not. Whatever the sequence, both must send
their TRV the same commands in the same step: a report that reached a decision
through the write log would show as a difference between the two.

The rooms run on from one sequence to the next, so a sequence that fails is
reported as drawn: replayed on its own it would meet another room.
"""

from collections.abc import Callable
from dataclasses import dataclass, field, fields, replace
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

from homeassistant.core import Event, HomeAssistant, State
from homeassistant.util import dt as dt_util
from hypothesis import HealthCheck, Phase, given, settings, strategies as st
import pytest
from pytest_homeassistant.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.better_thermostat.adapters.delegate import set_calibration_offset
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.events.channel_reports import (
    note_offset_on_climate,
)
from custom_components.better_thermostat.trv import Trv

from .conftest import (
    CALL_SERVICE,
    WRITE_BUDGET,
    ServiceCallData,
    SimulatedClimate,
    build_devices,
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import (
    MQTT_OFFSET_TRV,
    TADO_OFFSET_TRV,
    VALVE_TRV,
    ZHA_TRVZB_VALVE_DEGREES,
)

CHANNEL_REPORTS = "custom_components.better_thermostat.climate.ChannelReports"
TWIN = "_twin"
type Command = tuple[str, str, dict[str, object]]
RECONCILE_INTERVAL = timedelta(minutes=6)


class _Deaf:
    """Stands in for the reports of a TRV nobody listens to."""

    def __init__(self, _thermostat, _trv) -> None:
        """Follow nothing."""

    def stop(self) -> None:
        """End nothing."""


@dataclass
class TwinRooms:
    """The listening room, its deaf twin and the commands both sent."""

    hass: HomeAssistant
    rooms: list[tuple[BetterThermostat, SimulatedClimate]]
    calls: list[Event[ServiceCallData]]
    now: datetime = field(default_factory=dt_util.utcnow)

    async def settle(self) -> None:
        """Let both rooms finish what the last step started."""
        for thermostat, _ in self.rooms:
            assert await writes_confirmed(self.hass, thermostat)
        await self.hass.async_block_till_done()

    async def target(self, temperature: float) -> None:
        """Set the target of both rooms."""
        for thermostat, _ in self.rooms:
            await self.hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": thermostat.entity_id, "temperature": temperature},
                blocking=True,
            )

    async def reconcile(self, _unused: float) -> None:
        """Let the periodic check compare each TRV with what was written."""
        self.now += RECONCILE_INTERVAL
        async_fire_time_changed(self.hass, self.now)

    async def report(self, share: float) -> None:
        """Let both TRVs report a value on every number of their own."""
        self._on_numbers(
            lambda number: (
                number.native_min_value
                + share * (number.native_max_value - number.native_min_value)
            )
        )

    async def echo(self, _unused: float) -> None:
        """Let both TRVs report the value last written once more."""
        self._on_numbers(
            lambda number: (
                number.set_value_calls[-1]
                if number.set_value_calls
                else number.native_value
            )
        )

    async def drop_off(self, _unused: float) -> None:
        """Take the numbers of both TRVs off the air and bring them back.

        Both within the step: a number that stays away has its write repeated
        on the compressed timer without a pause, so the two rooms would never
        rest at the same moment.
        """
        for number in self._all_numbers():
            for available in (False, True):
                number._attr_available = available
                number.async_write_ha_state()

    async def lose_the_next_write(self, _unused: float) -> None:
        """Let both TRVs lose the next write to each of their numbers."""
        for number in self._all_numbers():
            number.drop_next_write = True

    def _all_numbers(self) -> list[Any]:
        return [number for _, trv in self.rooms for number in _numbers(trv)]

    def _on_numbers(self, value_of: Callable[[Any], float]) -> None:
        for number in self._all_numbers():
            number._attr_native_value = value_of(number)
            number.async_write_ha_state()

    def take_commands(self) -> tuple[list[Command], list[Command]]:
        """Return what each room has sent since the last look, and forget it."""
        sent: tuple[list[Command], list[Command]] = ([], [])
        for event in self.calls:
            data = event.data["service_data"]
            entity_id = data.get("entity_id")
            if entity_id in {thermostat.entity_id for thermostat, _ in self.rooms}:
                continue
            is_twin = TWIN in str(entity_id)
            values = {key: value for key, value in data.items() if key != "entity_id"}
            sent[is_twin].append(
                (str(entity_id).replace(TWIN, ""), event.data["service"], values)
            )
        self.calls.clear()
        return sent

    def confirmed(self) -> list[bool]:
        """Return for each room whether its log confirms a valve or an offset."""
        return [
            "confirmed_at"
            in repr(
                {
                    channel: log
                    for channel, log in thermostat.real_trvs[trv.entity_id]
                    .write_log.export()
                    .items()
                    if channel not in ("temperature", "hvac_mode")
                }
            )
            for thermostat, trv in self.rooms
        ]


def _numbers(trv: SimulatedClimate) -> list[Any]:
    numbers = (
        trv.valve_number,
        trv.offset_number,
        trv.valve_opening_degree,
        trv.valve_closing_degree,
    )
    return [number for number in numbers if number is not None]


@pytest.fixture
async def twin_rooms(hass, request):
    """Bring both rooms up on the same sensor and leave them at rest."""
    profile = request.param
    twin = replace(
        profile,
        entity_id=f"{profile.entity_id}{TWIN}",
        entity_name=f"{profile.entity_name} twin",
    )
    devices = await build_devices(hass, profile, twin)
    set_room_sensor(hass, 18.0)
    rooms = []
    with patch(WRITE_BUDGET, 0.0):
        for device, name in zip(devices, ("Listening", "Deaf"), strict=True):
            entry = make_entry(device.profile, name=name)
            if name == "Deaf":
                with patch(CHANNEL_REPORTS, _Deaf):
                    await setup_entry(hass, entry)
                    rooms.append((await wait_for_startup(hass, entry), device))
            else:
                await setup_entry(hass, entry)
                rooms.append((await wait_for_startup(hass, entry), device))
        twins = TwinRooms(hass, rooms, async_capture_events(hass, CALL_SERVICE))
        await twins.target(22.0)
        await twins.settle()
        twins.take_commands()
        assert twins.confirmed() == [True, False]
        yield twins


STEPS = st.one_of(
    st.tuples(st.just("target"), st.sampled_from([17.0, 19.0, 21.5, 24.0])),
    st.tuples(st.just("report"), st.sampled_from([0.0, 0.25, 0.5, 0.52, 1.0])),
    st.tuples(
        st.sampled_from(["echo", "drop_off", "lose_the_next_write", "reconcile"]),
        st.just(0.0),
    ),
)


@pytest.mark.parametrize(
    "twin_rooms",
    [VALVE_TRV, MQTT_OFFSET_TRV, ZHA_TRVZB_VALVE_DEGREES],
    indirect=True,
    ids=profile_id,
)
@settings(
    max_examples=25,
    deadline=None,
    phases=[Phase.explicit, Phase.reuse, Phase.generate],
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(steps=st.lists(STEPS, min_size=1, max_size=8))
async def test_no_sequence_of_reports_changes_the_writes(twin_rooms, steps):
    """Both rooms send the same commands in every step."""
    for name, value in steps:
        await getattr(twin_rooms, name)(value)
        await twin_rooms.settle()
        listening, deaf = twin_rooms.take_commands()
        assert listening == deaf, (name, value)


@pytest.fixture
async def room_at_rest(hass, fake_trv):
    """Bring up a room whose TRV takes its offset through a service of Tado."""
    async_mock_service(hass, "tado", "set_climate_temperature_offset")
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    return bt


@pytest.mark.parametrize("fake_trv", [TADO_OFFSET_TRV], indirect=True, ids=profile_id)
@settings(
    max_examples=100,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(reported=st.one_of(st.floats(-12.0, 12.0), st.sampled_from([2.5, None, "x"])))
async def test_an_offset_on_the_climate_entity_only_reaches_the_log(
    hass, fake_trv, room_at_rest, reported
):
    """Tado reports the offset with the climate entity, which starts a cycle.

    Two rooms would not run those cycles in step, so this holds the TRV's
    record itself against what it was before the report.
    """
    bt = room_at_rest
    trv = bt.real_trvs[fake_trv.entity_id]
    assert await set_calibration_offset(bt, trv.entity_id, 2.5)
    before = _record_beside_the_log(trv)
    queued = bt.control_queue_task.qsize()
    calls = async_capture_events(hass, CALL_SERVICE)

    note_offset_on_climate(
        bt, trv, State(fake_trv.entity_id, "heat", {"offset_celsius": reported})
    )

    assert _record_beside_the_log(trv) == before
    assert (bt.control_queue_task.qsize(), calls) == (queued, [])
    if reported == 2.5:
        assert "confirmed_at" in repr(trv.write_log.export()["offset"])


def _record_beside_the_log(trv: Trv) -> dict[str, str]:
    return {
        each.name: repr(getattr(trv, each.name))
        for each in fields(trv)
        if each.name != "write_log"
    }
