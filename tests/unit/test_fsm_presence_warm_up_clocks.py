"""A warm-up takes as long as it takes on a night the clocks change."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from custom_components.better_thermostat.core.fsm.presence import (
    PresencePhase,
    PresenceState,
    warm_up,
)

BERLIN = ZoneInfo("Europe/Berlin")
AWAY = PresenceState(phase=PresencePhase.AWAY)
# The clocks go from 02:00 to 03:00, and from 03:00 back to 02:00.
FORWARD = datetime(2026, 3, 29, 4, 0, tzinfo=BERLIN)
BACK = datetime(2026, 10, 25, 4, 0, tzinfo=BERLIN)


@pytest.mark.parametrize("expected", [FORWARD, BACK], ids=["forward", "back"])
@pytest.mark.parametrize("hours", [3, 4])
def test_the_lead_is_real_time(expected, hours):
    starts_at = expected.astimezone(UTC) - timedelta(hours=hours)

    def phase_at(now):
        return warm_up(
            AWAY, now=now, expected=expected, lead=timedelta(hours=hours)
        ).phase

    assert phase_at(starts_at - timedelta(minutes=1)) == PresencePhase.AWAY
    assert phase_at(starts_at) == PresencePhase.PREHEATING


@pytest.mark.parametrize(
    "expected",
    [
        datetime(2026, 3, 29, 1, 30, tzinfo=BERLIN),
        datetime(2026, 10, 25, 2, 30, tzinfo=BERLIN),
    ],
    ids=["forward", "back"],
)
@pytest.mark.parametrize("phase", [PresencePhase.AWAY, PresencePhase.PREHEATING])
def test_the_room_waits_a_real_hour_for_a_late_return(expected, phase):
    state = PresenceState(phase=phase)
    gives_up_at = expected.astimezone(UTC) + timedelta(minutes=60)

    def phase_at(now):
        return warm_up(state, now=now, expected=expected, lead=timedelta(0)).phase

    assert phase_at(gives_up_at - timedelta(minutes=1)) == PresencePhase.PREHEATING
    assert phase_at(gives_up_at) == PresencePhase.AWAY
