"""The presence in the store reads back, and a store without it still loads."""

from datetime import UTC, datetime
import json

import pytest

from custom_components.better_thermostat.core.expected_return import AbsenceSample
from custom_components.better_thermostat.utils.presence_memory import (
    NO_PRESENCE,
    PresenceMemory,
)
from custom_components.better_thermostat.utils.state_manager import (
    CURRENT_VERSION,
    RuntimeState,
    ThermalStats,
    _deserialize,
    _serialize,
)

LEFT_AT = datetime(2026, 1, 5, 8, 0, tzinfo=UTC)
MEMORY = PresenceMemory(
    absence_ran=True,
    started_at=LEFT_AT,
    persons_gone_since=LEFT_AT,
    room_empty_since=None,
    person_returned_at=datetime(2026, 1, 4, 18, 0, tzinfo=UTC),
    answers={"person.anna": False, "binary_sensor.motion": True},
    samples=(AbsenceSample(datetime(2026, 1, 4, 8, 0), 540.5),),
)
THERMAL = ThermalStats(heating_power=0.0125, heat_loss_rate=0.004)


def _on_disk(presence: PresenceMemory) -> dict[str, object]:
    return json.loads(
        json.dumps(_serialize(RuntimeState(presence=presence, thermal=THERMAL)))
    )


def test_the_presence_reads_back_as_written():
    assert _deserialize(_on_disk(MEMORY)).presence == MEMORY


def test_a_store_from_before_loads_without_presence():
    stored = _on_disk(NO_PRESENCE)

    assert "presence" not in stored
    state = _deserialize(stored)
    assert (state.presence, state.thermal) == (NO_PRESENCE, THERMAL)


def test_an_older_release_reads_everything_else():
    """It knows no section of this name, and the version it checks is its own."""
    stored = _on_disk(MEMORY)
    assert stored["version"] == CURRENT_VERSION == 1
    del stored["presence"]

    assert stored == _on_disk(NO_PRESENCE)


@pytest.mark.parametrize("section", [None, [], "gone", 3])
def test_a_section_of_the_wrong_shape_costs_only_itself(section):
    poisoned: list[str] = []

    state = _deserialize(_on_disk(MEMORY) | {"presence": section}, poisoned=poisoned)

    assert (state.presence, state.thermal) == (NO_PRESENCE, THERMAL)
    assert poisoned == ["presence"]
