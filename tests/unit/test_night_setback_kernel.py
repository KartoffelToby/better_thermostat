"""Examples at the kernel: ``decide()`` steps the night setback region.

The region reads the room-level no-heat anomaly the same step computed, and
the local wall clock of the snapshot.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, time
from zoneinfo import ZoneInfo

from custom_components.better_thermostat.core.decide import KernelState, decide
from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackWindow,
    SupplyEpisode,
)
from custom_components.better_thermostat.core.snapshot import TrvReported, WorldSnapshot
from tests.factories import make_snapshot, make_state

BERLIN = ZoneInfo("Europe/Berlin")
NIGHT_START = datetime(2026, 12, 3, 3, 0, tzinfo=BERLIN)
NIGHT_END = datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN)


def _cold_radiators(now: datetime, now_monotonic: float) -> WorldSnapshot:
    """Return a snapshot in which both TRVs are asked for heat and stay cold."""
    return make_snapshot(
        now=now,
        now_monotonic=now_monotonic,
        room_temperature=18.5,
        room_temperature_filtered=18.5,
        temperature_slope=-0.005,
        trvs={
            entity_id: TrvReported(
                entity_id=entity_id,
                valve_percent=85.0,
                raw_temperature=18.8,
                raw_temperature_slope_kelvin_per_min=0.0,
            )
            for entity_id in ("climate.trv1", "climate.trv2")
        },
    )


def _supply_missing_state(**overrides: object) -> KernelState:
    return make_state(
        anomaly_detection=True,
        anomaly=AnomalyState(
            no_heat_delivery=FaultSlot(phase=FaultPhase.SUSPECT, since=-20000.0)
        ),
        **overrides,
    )


def test_decide_records_an_active_room_level_no_heat_anomaly_as_a_supply_episode():
    _, during = decide(_cold_radiators(NIGHT_START, 1000.0), _supply_missing_state())
    assert during.anomaly.no_heat_delivery.is_visible
    assert during.night_setback.active_episode_start == NIGHT_START

    _, after = decide(
        make_snapshot(now=NIGHT_END, now_monotonic=12400.0),
        replace(during, anomaly=AnomalyState()),
    )

    assert after.night_setback.active_episode_start is None
    assert after.night_setback.episodes == (
        SupplyEpisode(start=NIGHT_START, end=NIGHT_END),
    )


def test_with_anomaly_detection_off_the_region_holds_nothing_like_the_anomaly_region():
    learned = NightSetbackState(
        window=SetbackWindow(
            start=time(2, 55), end=time(6, 32), last_confirmed=NIGHT_END
        ),
        episodes=(SupplyEpisode(start=NIGHT_START, end=NIGHT_END),),
    )
    state = _supply_missing_state(night_setback=learned)

    _, post = decide(
        _cold_radiators(NIGHT_START, 1000.0), replace(state, anomaly_detection=False)
    )

    assert post.anomaly == AnomalyState()
    assert post.night_setback == NightSetbackState()
