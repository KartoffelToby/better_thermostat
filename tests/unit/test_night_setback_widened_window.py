"""A confirmation that widens the window updates the hours "Heat supply" shows."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackWindow,
    step,
)
from custom_components.better_thermostat.sensor import BetterThermostatHeatSupplySensor
from tests.factories import make_state
from tests.unit.test_sensor import _make_bt_climate

BERLIN = ZoneInfo("Europe/Berlin")
LEARNED = NightSetbackState(
    window=SetbackWindow(
        start=time(2, 55),
        end=time(6, 32),
        last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
    )
)


def _hours(region: NightSetbackState) -> dict[str, object]:
    bt = _make_bt_climate()
    bt.kernel_state = make_state(anomaly_detection=True, night_setback=region)
    return dict(BetterThermostatHeatSupplySensor(bt).extra_state_attributes)


def test_a_widening_confirmation_updates_the_hours_of_the_sensor():
    assert _hours(LEARNED) == {"setback_start": "02:55", "setback_end": "06:32"}
    night = step(
        LEARNED, now=datetime(2026, 12, 3, 2, 17, tzinfo=BERLIN), supply_missing=True
    )

    widened = step(
        night, now=datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN), supply_missing=False
    )

    assert _hours(widened) == {"setback_start": "02:17", "setback_end": "06:32"}
