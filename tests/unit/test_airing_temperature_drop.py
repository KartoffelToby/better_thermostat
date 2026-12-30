"""An airing ends when the room has cooled by as much as the user allows."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from homeassistant.const import UnitOfTemperature
import pytest

from custom_components.better_thermostat.climate import (
    _configured_airing_temperature_drop,
)
from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringObservation,
    AiringParams,
    AiringPhase,
    AiringReason,
    AiringState,
    step,
)

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
FREEZING = 0.0


def _air(
    temperatures: Sequence[float | None],
    *,
    humidities: list[float] | None = None,
    would_heat: bool = True,
    params: AiringParams | None = None,
) -> AiringState:
    """Return the region after one reading a minute, the first at the opening."""
    state: AiringState = AiringClosed()
    for minute, temperature in enumerate(temperatures):
        state = step(
            state,
            AiringObservation(
                now=OPENED_AT + timedelta(minutes=minute),
                now_monotonic=minute * 60.0,
                would_heat=would_heat,
                window_open=True if minute == 0 else None,
                room_temperature=temperature,
                relative_humidity=None if humidities is None else humidities[minute],
                outdoor_temperature=FREEZING,
            ),
            params or AiringParams(),
        )
    return state


def test_the_drop_counts_from_the_opening():
    """By default a room may cool by 4 K from where it was at the opening."""
    assert _air([21.9, 20.5, 19.0, 18.0]).phase is AiringPhase.AIRING

    state = _air([21.9, 20.5, 19.0, 17.9])

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TEMPERATURE_DROP


def test_a_room_that_warms_up_first_still_counts_from_the_opening():
    """The highest temperature of the airing is no start."""
    assert _air([20.0, 22.0, 18.0]).phase is AiringPhase.AIRING


def test_the_limit_is_the_users():
    """A smaller limit ends the airing sooner."""
    params = AiringParams(temperature_drop_kelvin=1.5)

    assert _air([21.0, 20.0], params=params).phase is AiringPhase.AIRING
    assert _air([21.0, 19.5], params=params).phase is AiringPhase.FINISHED


def test_the_drop_wins_over_moisture_that_still_leaves():
    """The user's limit holds while the humidity is still falling fast."""
    state = _air([21.9, 20.0, 17.9], humidities=[80.0, 70.0, 60.0])

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TEMPERATURE_DROP


def test_the_drop_is_named_before_the_time():
    """An airing that both limits end names the drop."""
    state = _air([*[22.0] * 10, 18.0])

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TEMPERATURE_DROP


def test_a_missing_temperature_leaves_the_other_reasons():
    """Without a room temperature the time limit still ends the airing."""
    assert _air([21.0, None, None]).phase is AiringPhase.AIRING

    state = _air([None] * 11)

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TIME


def test_a_temperature_that_comes_later_is_where_the_room_starts():
    """A room sensor that was silent at the opening counts from its first reading."""
    assert _air([None, 20.0, 16.5]).phase is AiringPhase.AIRING

    state = _air([None, 20.0, 16.0])

    assert isinstance(state, AiringFinished)
    assert state.reason is AiringReason.TEMPERATURE_DROP


@pytest.mark.parametrize("temperatures", [[21.0, 15.0], [21.0, 15.0, 14.0]])
def test_a_room_that_would_not_heat_may_cool(temperatures):
    """On a summer night the cool air is wanted."""
    assert _air(temperatures, would_heat=False).phase is AiringPhase.AIRING


@pytest.mark.parametrize(
    ("stored", "unit", "kelvin"),
    [
        (None, UnitOfTemperature.CELSIUS, 4.0),
        (None, UnitOfTemperature.FAHRENHEIT, 4.0),
        ("2.5", UnitOfTemperature.CELSIUS, 2.5),
        (9.0, UnitOfTemperature.FAHRENHEIT, 5.0),
        ("far", UnitOfTemperature.CELSIUS, 4.0),
        ("nan", UnitOfTemperature.CELSIUS, 4.0),
        (0.0, UnitOfTemperature.CELSIUS, 1.0),
        (50.0, UnitOfTemperature.CELSIUS, 10.0),
    ],
)
def test_the_stored_limit_is_read_into_kelvin(stored, unit, kelvin):
    """No value and an unreadable one mean 4 K; any other stays in the range."""
    read = _configured_airing_temperature_drop(stored, "Test BT", unit)

    assert read == pytest.approx(kelvin)
