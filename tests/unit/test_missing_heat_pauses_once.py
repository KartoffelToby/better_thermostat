"""An outage pauses the sustained loss watch once, until heat arrives.

The room sensor reports 0.1 K steps, so the slope of a room without heat moves
across the limit of a held room at each step. The loss signature came and went
with it, and one outage read "Paused" four times in four hours.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from custom_components.better_thermostat.core.fsm import anomaly as an
from custom_components.better_thermostat.core.snapshot import HeatingReference
from tests.factories import LOSS_ROOM_TARGET, make_loss_room_snapshot, step_loss_watch
from tests.heated_room import entries
from tests.measured_room import Series, loss_watches, ramp

Watch = an.ParasiticLossWatch

TARGET = 21.0
OUTAGE_MINUTES = 5 * 60


def _outage(
    *,
    fall: float,
    heat_loss_rate: float,
    trv: Series,
    trv_step: float = 0.1,
    minutes: int = OUTAGE_MINUTES,
    valve_percent: Series = lambda minute: 0.0 if minute < 0 else 60.0,
) -> list[Watch]:
    """Return the watch of each cycle after a valve opened onto a cold radiator.

    The room falls by ``fall`` K/min from its target. The observer reads the
    heat that is missing within an hour.
    """
    return list(
        loss_watches(
            minutes=minutes,
            room=lambda minute: TARGET - fall * max(0.0, minute),
            trvs=(trv,),
            disturbance=ramp(0.002, -0.03, 60),
            valve_percent=valve_percent,
            target=lambda _: TARGET,
            heat_loss_rate=heat_loss_rate,
            trv_step=trv_step,
        ).values()
    )


@pytest.mark.parametrize("fall", [0.0013, 0.002, 0.0025, 0.003])
@pytest.mark.parametrize("heat_loss_rate", [0.0013, 0.0024, 0.0049])
@pytest.mark.parametrize("trv_step", [0.1, 0.6])
def test_an_outage_pauses_the_watch_once(
    fall: float, heat_loss_rate: float, trv_step: float
) -> None:
    """The TRV reads the room, in steps of 0.1 K or as coarse as room A's."""
    watches = _outage(
        fall=fall,
        heat_loss_rate=heat_loss_rate,
        trv=lambda minute: TARGET + 0.3 - fall * max(0.0, minute),
        trv_step=trv_step,
    )

    assert entries(watches, Watch.PAUSED) == 1
    assert Watch.DETECTED not in watches
    assert Watch.CHECKING not in watches
    assert watches[-1] is Watch.PAUSED


def test_a_step_of_the_trv_sensor_is_no_heat_that_arrives() -> None:
    """The TRV reads 0.1 K more every 40 minutes for one cycle each."""
    watches = _outage(
        fall=0.002,
        heat_loss_rate=0.0024,
        trv=lambda minute: TARGET - 0.5 + (0.1 if minute % 40 == 20 else 0.0),
    )

    assert entries(watches, Watch.PAUSED) == 1
    assert Watch.CHECKING not in watches


def test_the_pause_ends_when_the_valve_shuts() -> None:
    """No heat is missing any more, whatever the room does."""
    watches = _outage(
        fall=0.002,
        heat_loss_rate=0.0024,
        trv=lambda minute: TARGET - 0.002 * max(0.0, minute),
        valve_percent=lambda minute: 60.0 if 0 <= minute < 180 else 0.0,
    )

    assert watches[180 // 5] is Watch.PAUSED
    assert Watch.PAUSED not in watches[200 // 5 :]


def test_the_loss_is_found_once_heat_arrives_and_the_room_still_reads_one() -> None:
    """The supply comes back after 3 hours, and the observer keeps reading a loss."""
    watches = _outage(
        fall=0.0005,
        heat_loss_rate=0.0024,
        trv=lambda minute: ramp(TARGET, 35.0, 30)(minute - 180),
    )

    found = watches.index(Watch.DETECTED) * 5
    assert 180 < found <= 180 + 25
    assert entries(watches, Watch.PAUSED) == 1
    assert Watch.CHECKING not in watches


def test_a_suspected_outage_pauses_the_watch_once_while_the_room_creeps() -> None:
    """The room stands 1 K below its target, and its sensor steps up now and then.

    Each step ends the suspicion of the no-heat detector for a while. Nothing
    reads a loss, and no heat has arrived either.
    """
    state = an.AnomalyState()
    watches: list[Watch] = []
    for minute in range(0, 4 * 60, 5):
        room = make_loss_room_snapshot(
            now_monotonic=1000.0 + minute * 60.0,
            disturbance_shift_kelvin_per_min=0.0,
            cooling_residual_kelvin_per_min=0.0,
            room_temperature=LOSS_ROOM_TARGET - 1.0,
            demand=True,
        )
        assert room.thermal_evidence is not None
        assert room.thermal_evidence.observer is not None
        reference = HeatingReference(
            disturbance_kelvin_per_min=0.0,
            heating_shortfall_kelvin_per_min=0.0,
            commanded_valve_percent=100.0,
            learned=True,
        )
        state, watch = step_loss_watch(
            state,
            replace(
                room,
                temperature_slope=0.004 if minute % 60 == 30 else 0.0,
                thermal_evidence=replace(
                    room.thermal_evidence,
                    observer=replace(
                        room.thermal_evidence.observer, heating_reference=reference
                    ),
                ),
            ),
        )
        watches.append(watch)

    assert set(watches[1:]) == {Watch.PAUSED}
