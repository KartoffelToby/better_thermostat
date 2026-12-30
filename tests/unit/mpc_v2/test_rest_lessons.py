"""MPC v2 learns from the nights its valve rested through."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
import json
import math

import numpy as np
import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    ControllerSnapshot,
    MpcV2Input,
    MpcV2Params,
    MpcV2PlantPreset,
    MpcV2State,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.plant import (
    PlantModelRC2,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.rest_lessons import (
    RestState,
)

PARAMS = MpcV2Params(plant=make_plant_prior(MpcV2PlantPreset.AUTO))
CYCLE_S = 300.0
TARGET = 20.0
OUTDOOR = 2.0
EVENING_CYCLES = 60
NIGHT_CYCLES = 84


@dataclass
class Bedroom:
    """A room that loses more heat, or less, once the night begins.

    ``night_rate`` is that difference in K/min. The evening gives the
    controller no hint of it.
    """

    night_rate: float
    state: MpcV2State = field(default_factory=MpcV2State)
    now: float = 1_000_000.0
    x: np.ndarray = field(default_factory=lambda: np.array([TARGET, 30.0]))
    opening: float = 0.0

    @property
    def room(self) -> float:
        """Return the room temperature as a sensor reports it."""
        return round(float(self.x[0]), 2)

    @property
    def learned(self) -> float:
        """Return the correction the controller has learned, in K/min."""
        assert self.state.controller is not None
        return self.state.controller.rest_lessons.correction_K_per_min

    def cycle(self, rate: float = 0.0, **overrides) -> None:
        """Run one control cycle and let the room answer it."""
        out, self.state = compute_mpc_v2(
            replace(
                MpcV2Input(
                    key="uid:climate.trv:t20.0",
                    target_temperature=TARGET,
                    room_temperature=self.room,
                    trv_temperature=float(self.x[1]),
                    outdoor_temperature=OUTDOOR,
                ),
                **overrides,
            ),
            PARAMS,
            self.state,
            now=self.now,
        )
        if out is not None:
            self.opening = float(out.valve_percent)
        self.x = PlantModelRC2(PARAMS.plant, dt_s=30.0).propagate(
            self.x, self.opening / 100.0, OUTDOOR, CYCLE_S, rate
        )
        self.now += CYCLE_S

    def evening(self, cycles: int = EVENING_CYCLES) -> None:
        """Heat the room as by day."""
        for _ in range(cycles):
            self.cycle()

    def fall_asleep(self) -> float:
        """Make the setting of the night and return it."""
        self.cycle(self.night_rate, plans_to_rest=True)
        return self.opening

    def rest(self, cycles: int = NIGHT_CYCLES, **overrides) -> None:
        """Let the valve rest on its opening."""
        for _ in range(cycles):
            self.cycle(self.night_rate, resting_valve_percent=self.opening, **overrides)

    def day_at_another_target(self) -> None:
        """Pass a day another controller runs, which leaves the room at the target."""
        self.now += 17 * 3600.0
        self.x = np.array([TARGET, 30.0])

    def nights(
        self, count: int, *, own_target: bool = False
    ) -> Iterator[tuple[float, float]]:
        """Yield the opening of each night and how far from the target it ended."""
        for night in range(count):
            if not own_target:
                self.evening()
            elif night:
                self.day_at_another_target()
            opening = self.fall_asleep()
            self.rest()
            yield opening, self.room - TARGET


@pytest.mark.parametrize("own_target", [False, True])
@pytest.mark.parametrize("night_rate", [-0.004, 0.004])
def test_the_nights_end_closer_to_the_target(night_rate, own_target):
    """A room that ended too cold is given more on the next evening, and the reverse.

    A Sleep temperature of its own has a controller of its own, which runs at
    night only.
    """
    nights = list(Bedroom(night_rate).nights(5, own_target=own_target))

    (first_opening, first_miss), (last_opening, last_miss) = nights[0], nights[-1]
    assert abs(first_miss) > 0.5
    assert abs(last_miss) < abs(first_miss) / 3
    assert (last_opening > first_opening) == (night_rate < 0)


def test_a_room_at_its_target_teaches_nothing():
    """The opening was right, so the next evening chooses the same way."""
    room = Bedroom(0.0)
    room.evening()
    room.fall_asleep()

    room.rest(room_temperature=TARGET)

    assert abs(room.learned) < 0.0001


def _after_a_night(
    *, reads: float, cycles: int = NIGHT_CYCLES, night_rate: float = 0.0
) -> Bedroom:
    """Return a room whose first night kept it at ``reads``."""
    room = Bedroom(night_rate)
    room.evening()
    room.fall_asleep()
    room.rest(cycles, room_temperature=reads)
    return room


def test_one_odd_night_is_forgotten_by_the_nights_after_it():
    """A guest, a door left open: the next nights are as usual."""
    room = Bedroom(-0.004)
    list(room.nights(1))
    odd = room.learned
    room.night_rate = 0.0

    list(room.nights(4))

    assert odd < 0.0
    assert abs(room.learned) < abs(odd) / 2


def test_a_rest_of_less_than_two_hours_teaches_nothing():
    """The radiator has not settled by then."""
    assert _after_a_night(reads=TARGET - 0.8, cycles=23).learned == 0.0
    assert _after_a_night(reads=TARGET - 0.8, cycles=26).learned < 0.0


def test_the_morning_teaches_nothing_about_the_night():
    """After eight hours the sun may warm the room."""
    room = _after_a_night(reads=TARGET - 0.5, cycles=98)
    night = room.learned
    assert night < 0.0

    room.rest(24, room_temperature=TARGET + 1.5)

    assert room.learned == night


def test_the_lesson_is_bounded():
    """A night this far off is a fault of the heating, not a habit of the room."""
    room = Bedroom(0.0)
    for _ in range(6):
        room.evening()
        room.fall_asleep()
        room.rest(30, room_temperature=TARGET - 4.0)

    assert room.learned == pytest.approx(-6.0 / PARAMS.plant.tau_room_min)


FAULTS = {
    "learning is held": {"learning_paused": True},
    "the room sensor fails": {"room_temperature_from_trvs": True},
}
AIRINGS = {
    "a window opens": {"window_open": True},
    "a window the heating ignores opens": {"room_airs": True},
}


@pytest.mark.parametrize("fault", FAULTS.values(), ids=FAULTS)
def test_a_fault_takes_the_lesson_of_the_night_back(fault):
    """It may have moved the room for a while before it was noticed."""
    room = _after_a_night(reads=TARGET - 0.8)
    earlier = room.learned
    room.day_at_another_target()
    room.fall_asleep()
    room.rest(room_temperature=TARGET - 1.0)
    assert room.learned < earlier

    room.cycle(resting_valve_percent=room.opening, **fault)

    assert room.learned == earlier


@pytest.mark.parametrize("airing", AIRINGS.values(), ids=AIRINGS)
def test_an_airing_keeps_what_the_night_showed_before_it(airing):
    """A bedroom is aired in the morning; what the room does then does not count."""
    room = _after_a_night(reads=TARGET - 0.8, cycles=72)
    learned = room.learned
    assert learned < 0.0

    for _ in range(4):
        room.cycle(
            room_temperature=TARGET - 3.0, resting_valve_percent=room.opening, **airing
        )
    room.rest(36, room_temperature=TARGET - 2.0)

    assert room.learned == learned


@pytest.mark.parametrize(
    "event", [*FAULTS.values(), *AIRINGS.values()], ids=[*FAULTS, *AIRINGS]
)
def test_the_next_evening_does_not_touch_the_lesson(event):
    """The Sleep controller stood still all day; its first cycle meets an airing."""
    room = _after_a_night(reads=TARGET - 0.8)
    learned = room.learned
    assert learned < 0.0
    room.day_at_another_target()

    for _ in range(4):
        room.cycle(resting_valve_percent=room.opening, **event)

    assert room.learned == learned


def _aired(room: Bedroom) -> None:
    for _ in range(7):
        room.cycle(window_open=True)


def _switched_off_and_on(room: Bedroom) -> None:
    for _ in range(7):
        room.cycle(heating_allowed=False)


def _held_for_a_cycle(room: Bedroom) -> None:
    room.cycle(resting_valve_percent=room.opening, learning_paused=True)


def _stood_still(room: Bedroom) -> None:
    room.now += 1800.0


def _restarted(room: Bedroom) -> None:
    room.state = import_mpc_v2_state(_stored(room), PARAMS)


def _clock_set_back(room: Bedroom) -> None:
    room.now -= 2 * 3600.0


@pytest.mark.parametrize(
    "interruption",
    [
        _aired,
        _switched_off_and_on,
        _held_for_a_cycle,
        _stood_still,
        _restarted,
        _clock_set_back,
    ],
)
def test_an_interruption_does_not_begin_another_night(interruption):
    """By then the observer sees the night, so its opening is no evening's choice."""
    taught, untaught = (_after_a_night(reads=TARGET, cycles=40) for _ in range(2))
    for room, correction in ((taught, -0.004), (untaught, 0.0)):
        assert room.state.controller is not None
        lessons = room.state.controller.rest_lessons
        lessons.restore(replace(lessons.state, correction_K_per_min=correction))
        interruption(room)

    openings = [room.fall_asleep() for room in (taught, untaught)]
    taught.rest(40, room_temperature=TARGET - 0.9)

    assert openings[0] == openings[1]
    assert taught.learned == -0.004


def test_a_nap_and_the_night_after_it_are_two():
    """The valve was moved for more than four hours in between."""
    room = _after_a_night(reads=TARGET - 0.8, cycles=30)
    nap = room.learned
    room.evening(50)

    room.fall_asleep()
    room.rest(30, room_temperature=TARGET - 0.8)

    assert room.learned < nap < 0.0


def test_getting_up_early_does_not_turn_the_lesson_around():
    """A quarter of an hour of a warmer room is not what the night was like."""
    room = _after_a_night(reads=TARGET - 0.8, cycles=78)
    night = room.learned

    room.rest(3, room_temperature=TARGET + 0.5)

    assert room.learned < night / 2


def test_a_clock_set_back_does_not_shorten_the_night():
    """The same rest teaches the same, whatever the clock did in between."""
    steady, turned = (_after_a_night(reads=TARGET - 0.8, cycles=30) for _ in range(2))
    turned.now -= 2 * 3600.0

    for room in (steady, turned):
        room.rest(40, room_temperature=TARGET - 0.8)

    assert turned.learned == pytest.approx(steady.learned, rel=0.1)


def test_heating_switched_off_in_the_morning_keeps_the_lesson():
    """The night was over; nothing speaks against what it showed."""
    room = _after_a_night(reads=TARGET - 0.8)
    learned = room.learned

    room.cycle(heating_allowed=False)
    room.evening(3)

    assert learned < 0.0
    assert room.learned == learned


def test_a_pause_of_the_heating_ends_the_lesson():
    """The valve was closed meanwhile, whichever opening it returns to."""
    room = Bedroom(-0.004)
    room.evening()
    opening = room.fall_asleep()
    room.rest(30)
    learned = room.learned
    assert learned < 0.0

    # Switching the heating off and on runs cycles between two ticks.
    room.now -= 0.8 * CYCLE_S
    room.cycle(room.night_rate, heating_allowed=False)
    room.now -= 0.8 * CYCLE_S
    room.fall_asleep()
    room.opening = opening
    room.rest(40)

    assert room.learned == learned


def test_an_opening_capped_in_the_night_ends_the_lesson():
    """The colder room answers the cap, not the opening chosen in the evening."""
    room = Bedroom(-0.004)
    room.evening()
    room.fall_asleep()
    room.rest(30)
    learned = room.learned

    room.opening /= 2
    room.rest(40, max_opening_percent=room.opening)

    assert room.learned == learned


def test_an_opening_chosen_in_the_night_neither_takes_nor_gives_a_lesson():
    """By then the observer sees what the night is like."""
    learned = _after_a_night(reads=TARGET - 0.8)
    untaught = _after_a_night(reads=TARGET - 0.8)
    assert learned.state.controller is not None
    assert untaught.state.controller is not None
    untaught.state.controller.rest_lessons.forget()
    before = learned.learned

    corrections = [room.fall_asleep() for room in (learned, untaught)]
    learned.opening += 7.0
    learned.rest(30, room_temperature=TARGET + 1.0)

    assert corrections[0] == corrections[1]
    assert learned.learned == before


def test_a_target_changed_on_going_to_bed_starts_the_rest_again():
    """The second opening is as much an answer to the evening as the first."""
    room = Bedroom(0.0)
    room.evening()
    room.fall_asleep()
    room.rest(3, room_temperature=TARGET)
    room.fall_asleep()
    room.opening += 10.0

    room.rest(room_temperature=TARGET - 0.8)

    assert room.learned < 0.0


def _asleep_with(correction: float, *, chosen_for: float = TARGET) -> Bedroom:
    """Return a room that learned ``correction`` and has gone to bed."""
    room = Bedroom(0.0)
    for _ in range(24):
        room.cycle(room_temperature=chosen_for)
    assert room.state.controller is not None
    room.state.controller.rest_lessons.restore(RestState(correction))
    room.cycle(room_temperature=chosen_for, plans_to_rest=True)
    return room


def test_a_closed_valve_cannot_close_further():
    """A room that stays warm behind it teaches nothing, one that gets cold does."""
    warm, cold = (_asleep_with(0.002, chosen_for=TARGET + 3.0) for _ in range(2))
    assert warm.opening == cold.opening == 0.0

    warm.rest(room_temperature=TARGET + 0.9)
    cold.rest(room_temperature=TARGET - 0.8)

    assert warm.learned == 0.002
    assert cold.learned < 0.002


def test_a_valve_shut_for_a_warm_room_teaches_nothing():
    """The controller had chosen another opening, which nobody has tried."""
    room = _asleep_with(0.002)
    assert room.opening > 0.0
    room.opening = 0.0

    room.rest(room_temperature=TARGET - 0.8)

    assert room.learned == 0.002


@pytest.mark.parametrize("held_at", [100.0, 65.0], ids=["one TRV", "a group with caps"])
def test_a_fully_open_valve_is_not_asked_for_more(held_at):
    """A room that stays cold behind an open valve teaches nothing."""
    cold, warm = (_asleep_with(0.0, chosen_for=TARGET - 8.0) for _ in range(2))
    assert cold.opening == warm.opening == 100.0
    cold.opening = warm.opening = held_at

    cold.rest(room_temperature=TARGET - 1.0)
    warm.rest(room_temperature=TARGET + 1.0)

    assert cold.learned == 0.0
    assert warm.learned > 0.0


@pytest.mark.parametrize(
    ("correction", "reads", "left"),
    [(0.004, -1.1, 0.002), (0.004, 1.1, 0.004), (-0.004, 1.1, -0.002)],
)
def test_a_correction_that_spoils_the_night_early_is_halved(correction, reads, left):
    """Set again after an hour and a half, the rest is too short to teach."""
    room = _asleep_with(correction)
    room.rest(18, room_temperature=TARGET + reads)
    room.cycle(room_temperature=TARGET + reads, plans_to_rest=True)
    room.opening += 5.0

    room.rest(3, room_temperature=TARGET + reads)

    assert room.learned == pytest.approx(left)


def _stored(room: Bedroom) -> dict[str, object]:
    """Return what the store holds of the room's controller, as JSON gives it back."""
    exported = export_mpc_v2_state(room.state)
    assert exported is not None
    return json.loads(json.dumps(exported))


def test_the_lesson_survives_a_restart():
    """Also one that comes in the middle of the night."""
    room = _after_a_night(reads=TARGET - 0.8)
    learned = room.learned

    room.state = import_mpc_v2_state(_stored(room), PARAMS)

    assert learned < 0.0
    assert room.learned == learned


@pytest.mark.parametrize(
    ("stored", "learned"), [(None, 0.0), (1.0, 6.0 / PARAMS.plant.tau_room_min)]
)
def test_a_stored_lesson_is_checked_on_the_way_in(stored, learned):
    """A store from before the lessons has none; a value out of range is cut."""
    room = _after_a_night(reads=TARGET - 0.8)
    payload = _stored(room)
    snapshot = payload["snapshot"]
    assert isinstance(snapshot, dict)
    if stored is None:
        del snapshot["rest_correction_K_per_min"]
    else:
        snapshot["rest_correction_K_per_min"] = stored

    room.state = import_mpc_v2_state(payload, PARAMS)

    assert room.learned == pytest.approx(learned)
    assert room.state.controller is not None
    assert float(room.state.controller.kalman.x_hat[0]) != 0.0


def test_a_night_stored_without_its_end_is_over():
    """Otherwise it would go on for ever, and no later night would teach."""
    room = _after_a_night(reads=TARGET, cycles=20)
    payload = _stored(room)
    snapshot = payload["snapshot"]
    assert isinstance(snapshot, dict)
    snapshot["rest_rested_s"] = None

    room.state = import_mpc_v2_state(payload, PARAMS)
    room.day_at_another_target()
    room.fall_asleep()
    room.rest(room_temperature=TARGET - 0.8)

    assert room.learned < 0.0


@pytest.mark.parametrize("broken", [math.nan, math.inf, "warm", None])
def test_a_broken_stored_lesson_drops_the_snapshot(broken):
    """As any other broken number of the snapshot does."""
    payload = _stored(_after_a_night(reads=TARGET - 0.8))
    snapshot = payload["snapshot"]
    assert isinstance(snapshot, dict)
    snapshot["rest_correction_K_per_min"] = broken

    assert ControllerSnapshot.from_mapping(snapshot) is None


def test_another_room_size_keeps_the_lesson():
    """The lesson is about the room, not about the model it was seen with."""
    room = _after_a_night(reads=TARGET - 0.8)
    learned = room.learned
    room.evening(1)

    _, room.state = compute_mpc_v2(
        MpcV2Input(
            key="uid:climate.trv:t20.0",
            target_temperature=TARGET,
            room_temperature=TARGET,
            outdoor_temperature=OUTDOOR,
        ),
        MpcV2Params(plant=make_plant_prior(MpcV2PlantPreset.LARGE_ROOM)),
        room.state,
        now=room.now,
    )

    assert room.learned == learned
