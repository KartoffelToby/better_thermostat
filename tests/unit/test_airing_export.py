"""An airing survives the flight recorder's export in every phase."""

from datetime import UTC, datetime
import json

import pytest

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringReason,
    AiringRunning,
    HumiditySample,
)
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    replay,
    state_from_dict,
)
from tests.factories import make_snapshot, make_state

OPENED_AT = datetime(2026, 1, 10, 7, 0, tzinfo=UTC)
FINISHED_AT = datetime(2026, 1, 10, 7, 12, tzinfo=UTC)


def _export(airing):
    """Return the exported decision of a room in this phase of an airing."""
    snapshot, state = make_snapshot(), make_state(airing=airing)
    recorder = FlightRecorder()
    recorder.record(snapshot, state, decide(snapshot, state)[0])
    return json.loads(json.dumps(recorder.export()))[0]


@pytest.mark.parametrize(
    "airing",
    [
        AiringClosed(),
        AiringRunning(started_at=OPENED_AT, started_monotonic=900.0),
        AiringRunning(
            started_at=OPENED_AT,
            started_monotonic=900.0,
            start_temperature=21.5,
            highest_humidity=HumiditySample(960.0, 12.5),
            humidity_samples=(
                HumiditySample(960.0, 12.5),
                HumiditySample(1020.0, 11.75),
            ),
        ),
        *(
            AiringFinished(started_at=OPENED_AT, finished_at=FINISHED_AT, reason=reason)
            for reason in AiringReason
        ),
    ],
    ids=str,
)
def test_an_airing_reads_back_from_its_export(airing):
    """The diagnostics download names the phase and what belongs to it."""
    entry = _export(airing)

    assert entry["state"]["airing"]["phase"] == airing.phase
    assert state_from_dict(entry["state"]).airing == airing
    assert replay(entry)[0]


def test_an_export_from_before_the_airing_reads_as_closed():
    """An older diagnostics download stays readable."""
    entry = _export(AiringClosed())
    del entry["state"]["airing"]

    assert state_from_dict(entry["state"]).airing == AiringClosed()


def test_a_damaged_humidity_history_is_refused():
    """An export somebody edited is reported instead of read as another airing."""
    entry = _export(AiringRunning(started_at=OPENED_AT, started_monotonic=900.0))
    entry["state"]["airing"]["humidity_samples"] = "none"

    with pytest.raises(ValueError, match="expected a list"):
        state_from_dict(entry["state"])
