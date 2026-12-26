"""The temperature an airing counts from, and the time of its report."""

from datetime import UTC, datetime, timedelta
import json

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringObservation,
    AiringParams,
    AiringRunning,
    step,
)
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    state_from_dict,
)
from tests.factories import make_snapshot, make_state

OPENED_AT = datetime(2026, 1, 15, 8, 0, tzinfo=UTC)


def _seen(minute: int, temperature: float | None, **fields) -> AiringObservation:
    now = OPENED_AT + timedelta(minutes=minute)
    return AiringObservation(
        now=now,
        now_monotonic=minute * 60.0,
        would_heat=True,
        room_temperature=temperature,
        room_temperature_reported_at=now,
        **fields,
    )


def test_the_first_temperature_keeps_the_time_of_its_report():
    """A report without a temperature gives no time, a later one changes none."""
    params = AiringParams()

    opened = step(AiringClosed(), _seen(0, None, window_open=True), params)
    assert isinstance(opened, AiringRunning)
    assert opened.start_temperature_reported_at is None

    first = step(opened, _seen(2, 21.0), params)
    later = step(first, _seen(4, 20.0), params)
    assert isinstance(later, AiringRunning)
    assert later.start_temperature == 21.0
    assert later.start_temperature_reported_at == OPENED_AT + timedelta(minutes=2)


def test_the_time_of_the_first_temperature_reads_back_from_an_export():
    """A replayed airing counts from the same report as the recorded one."""
    airing = AiringRunning(
        started_at=OPENED_AT,
        started_monotonic=900.0,
        start_temperature=21.5,
        start_temperature_reported_at=OPENED_AT + timedelta(minutes=2),
    )
    snapshot, state = make_snapshot(), make_state(airing=airing)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, decide(snapshot, state)[0])
    exported = json.loads(json.dumps(recorder.export()))[0]

    assert state_from_dict(exported["state"]).airing == airing
