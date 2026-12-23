"""Tests for utils/valve_maintenance.py – pure valve-maintenance helpers.

Covers:
  - collect_maintenance_trvs  (filter enabled TRVs)
  - compute_next_maintenance  (interval + jitter)
  - compute_initial_maintenance (startup delay)
  - restored_maintenance_due  (schedule read back from a restored state)
  - first_maintenance_due     (schedule a startup takes up)
  - build_trv_snapshots       (snapshot builder)
  - open_step / close_step    (direct valve vs temperature-based)
  - restore_one               (temperature + mode restore)
  - run_valve_maintenance      (full 2-cycle orchestrator)
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.better_thermostat.adapters.base import AdapterCapabilities
from custom_components.better_thermostat.adapters.delegate import (
    set_temperature as delegate_set_temperature,
)
from custom_components.better_thermostat.model_fixes import default as default_quirk
from custom_components.better_thermostat.model_fixes.types import ModelQuirks
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.entry_schema import (
    TrvAdvanced,
    parse_settings,
)
from custom_components.better_thermostat.utils.valve_maintenance import (
    MaintenanceTrvInfo,
    build_trv_snapshots,
    close_step,
    collect_maintenance_trvs,
    compute_initial_maintenance,
    compute_next_maintenance,
    first_maintenance_due,
    mode_needs_restoring,
    open_step,
    pick_wake_mode,
    restore_one,
    restored_maintenance_due,
    run_valve_maintenance,
    wake_step,
)
from tests.factories import ThermostatStandIn, trv_record

_MAINTENANCE_LOGGER = "custom_components.better_thermostat.utils.valve_maintenance"

# ── Helpers ────────────────────────────────────────────────────────────────


def _trv(
    *,
    maintenance: bool = False,
    max_temp: float = 30,
    min_temp: float = 5,
    quirks: ModelQuirks = default_quirk,
    valve_entity: str | None = None,
    valve_writable: bool = True,
    calibration: str | None = None,
    calibration_mode: str | None = None,
) -> Trv:
    """Build a ``real_trvs[entity_id]`` entry for testing."""
    advanced: TrvAdvanced = {
        "valve_maintenance": maintenance,
        "calibration": calibration,
    }
    if calibration_mode is not None:
        advanced["calibration_mode"] = calibration_mode
    return trv_record(
        entity_id="climate.trv",
        advanced=advanced,
        max_temp=max_temp,
        min_temp=min_temp,
        model_quirks=quirks,
        valve_position_entity=valve_entity,
        valve_position_writable=valve_writable,
    )


def _state(entity_id: str, mode: str) -> State:
    """A ``State`` for ``entity_id``, which is a bare name in this module.

    ``State`` splits the id into a domain and an object id and rejects one
    without a domain, so a bare name is given the climate domain it stands
    for. Only the reported mode is read back.
    """
    return State(entity_id if "." in entity_id else f"climate.{entity_id}", mode)


def _reports(mode: str | None):
    """A ``hass.states.get`` stand-in reporting every TRV in ``mode``.

    ``None`` stands for a TRV that publishes no state at all.
    """

    def get_state(entity_id: str) -> State | None:
        return None if mode is None else _state(entity_id, mode)

    return get_state


def _reports_a_moved_mode(infos: list[MaintenanceTrvInfo]):
    """A state reader answering with a mode no TRV here was started in.

    The restore writes the mode back only when it moved, so this is the
    reading the tests below assume: they are about what the run does with
    a TRV whose mode has to go back, not about the guard itself.
    """
    moved = {
        info.entity_id: HVACMode.OFF if info.cur_mode != HVACMode.OFF else "heat"
        for info in infos
    }

    def get_state(entity_id: str) -> State | None:
        return _state(entity_id, moved.get(entity_id, HVACMode.OFF))

    return get_state


def _info(
    entity_id: str = "climate.trv1",
    cur_mode: str = "heat",
    setpoint: float | None = 21.0,
    use_direct_valve: bool = False,
    max_temp: float = 30,
    min_temp: float = 5,
    wake_mode: HVACMode | None = None,
) -> MaintenanceTrvInfo:
    """Create a MaintenanceTrvInfo with sensible defaults."""
    return MaintenanceTrvInfo(
        entity_id=entity_id,
        cur_mode=cur_mode,
        setpoint=setpoint,
        use_direct_valve=use_direct_valve,
        max_temp=max_temp,
        min_temp=min_temp,
        wake_mode=wake_mode,
    )


def _setpoint_on_a_celsius_system(state) -> float | None:
    """Read a TRV's setpoint as a Celsius system publishes it: unconverted."""
    return state.attributes.get("temperature")


def _ha_state(
    state: str = "heat", temperature: float = 21.0, hvac_modes: list[str] | None = None
) -> State:
    """A TRV's HA state carrying its setpoint and HVAC modes."""
    return State(
        "climate.trv",
        state,
        attributes={
            "temperature": temperature,
            "hvac_modes": ["off", "heat"] if hvac_modes is None else hvac_modes,
        },
    )


# ═══════════════════════════════════════════════════════════════════════════
# collect_maintenance_trvs
# ═══════════════════════════════════════════════════════════════════════════


class TestCollectMaintenanceTrvs:
    """Tests for collect maintenance trvs."""

    def test_empty_dict(self):
        """Test Empty dict."""
        assert collect_maintenance_trvs({}) == []

    def test_no_maintenance_enabled(self):
        """Test No maintenance enabled."""
        trvs = {"trv1": _trv(maintenance=False), "trv2": _trv(maintenance=False)}
        assert collect_maintenance_trvs(trvs) == []

    def test_single_enabled(self):
        """Test Single enabled."""
        trvs = {"trv1": _trv(maintenance=True)}
        assert collect_maintenance_trvs(trvs) == ["trv1"]

    def test_mixed(self):
        """Test Mixed."""
        trvs = {
            "trv1": _trv(maintenance=False),
            "trv2": _trv(maintenance=True),
            "trv3": _trv(maintenance=True),
        }
        result = collect_maintenance_trvs(trvs)
        assert set(result) == {"trv2", "trv3"}

    @pytest.mark.parametrize(
        ("stored", "enabled"),
        [("false", False), ("False", False), (0, False), ("true", True), (1, True)],
    )
    def test_a_stored_spelling_reads_as_the_options_flow_saves_it(
        self, stored, enabled
    ):
        """An older entry's ``"false"`` keeps the valve maintenance off."""
        settings = parse_settings(
            {
                "name": "bt",
                "thermostat": [
                    {
                        "trv": "trv1",
                        "integration": "mqtt",
                        "advanced": {"valve_maintenance": stored},
                    }
                ],
                "temperature_sensor": "sensor.room_temperature",
            }
        )
        advanced = settings["thermostat"][0].get("advanced", {})
        trvs = {"trv1": trv_record(entity_id="trv1", advanced=advanced)}
        assert collect_maintenance_trvs(trvs) == (["trv1"] if enabled else [])

    def test_missing_advanced_key(self):
        """TRV dict without 'advanced' should not crash."""
        trvs = {"trv1": trv_record(entity_id="trv1", max_temp=30)}
        assert collect_maintenance_trvs(trvs) == []


# ═══════════════════════════════════════════════════════════════════════════
# compute_next_maintenance
# ═══════════════════════════════════════════════════════════════════════════


class TestComputeNextMaintenance:
    """Tests for compute next maintenance."""

    def test_default_168h(self):
        """Without quirks the interval should be ~168 h (± 7 % jitter)."""
        trvs = {"trv1": _trv(maintenance=True)}
        now = datetime(2026, 1, 1)
        result = compute_next_maintenance(trvs, ["trv1"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        assert 168 <= delta_h <= 168 + 168 * 0.07 + 1

    def test_quirks_shorter_interval(self):
        """Test Quirks shorter interval."""
        quirks = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=24)
        trvs = {"trv1": _trv(maintenance=True, quirks=quirks)}
        now = datetime(2026, 1, 1)
        result = compute_next_maintenance(trvs, ["trv1"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        # 24h + up to ~7% jitter
        assert 24 <= delta_h <= 24 + 24 * 0.07 + 1

    def test_minimum_across_trvs(self):
        """Test Minimum across trvs."""
        q12 = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=12)
        q48 = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=48)
        trvs = {
            "trv1": _trv(maintenance=True, quirks=q12),
            "trv2": _trv(maintenance=True, quirks=q48),
        }
        now = datetime(2026, 1, 1)
        result = compute_next_maintenance(trvs, ["trv1", "trv2"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        # Should use 12h (minimum)
        assert 12 <= delta_h <= 12 + 12 * 0.07 + 1

    def test_a_trv_whose_quirks_set_no_interval_leaves_the_others_to_decide(self):
        """A TRV whose quirks name no interval counts with the default one."""
        q12 = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=12)
        trvs = {
            "trv1": _trv(maintenance=True, quirks=SimpleNamespace()),
            "trv2": _trv(maintenance=True, quirks=q12),
        }
        now = datetime(2026, 1, 1)
        result = compute_next_maintenance(trvs, ["trv1", "trv2"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        assert 12 <= delta_h <= 12 + 12 * 0.07 + 1


# ═══════════════════════════════════════════════════════════════════════════
# compute_initial_maintenance
# ═══════════════════════════════════════════════════════════════════════════


class TestComputeInitialMaintenance:
    """Tests for compute initial maintenance."""

    def test_default_range(self):
        """Test Default range."""
        trvs = {"trv1": _trv(maintenance=True)}
        now = datetime(2026, 1, 1)
        result = compute_initial_maintenance(trvs, ["trv1"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        assert 1 <= delta_h <= 24 * 5

    def test_short_quirk_constrains_delay(self):
        """Test Short quirk constrains delay."""
        quirks = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=6)
        trvs = {"trv1": _trv(maintenance=True, quirks=quirks)}
        now = datetime(2026, 1, 1)
        result = compute_initial_maintenance(trvs, ["trv1"], now=now)
        delta_h = (result - now).total_seconds() / 3600
        # max_delay_hours = min(120, 6) = 6 → randint(1, max(2, 6))
        assert 1 <= delta_h <= 6


# ═══════════════════════════════════════════════════════════════════════════
# restored_maintenance_due / first_maintenance_due
# ═══════════════════════════════════════════════════════════════════════════

_RESTART = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


class TestRestoredMaintenanceDue:
    """The schedule comes back from the ISO 8601 string the state carries."""

    def test_the_published_string_reads_back_as_the_same_time(self):
        """What the attribute publishes is what a restore reads."""
        due = datetime(2026, 1, 3, 7, 30, tzinfo=UTC)
        assert restored_maintenance_due(due.isoformat()) == due

    @pytest.mark.parametrize(
        "raw",
        [
            None,
            "",
            "next tuesday",
            "2026-01-03T07:30:00",
            "2026-02-30T12:00:00+00:00",
            1767425400,
            ["x"],
        ],
        ids=[
            "missing",
            "empty",
            "not_a_time",
            "no_time_zone",
            "no_such_day",
            "number",
            "list",
        ],
    )
    def test_anything_but_a_zoned_time_reads_as_no_schedule(self, raw):
        """A value that names no definite moment restores nothing."""
        assert restored_maintenance_due(raw) is None


class TestFirstMaintenanceDue:
    """A startup keeps the schedule it restores and rolls one only without it."""

    @pytest.mark.parametrize(
        "lead",
        [timedelta(minutes=1), timedelta(hours=100), timedelta(hours=168 + 11)],
        ids=["imminent", "days_out", "at_the_horizon"],
    )
    def test_a_restored_future_schedule_is_kept(self, lead):
        """A restart does not move a date that is still ahead."""
        trvs = {"trv1": _trv(maintenance=True)}
        restored = _RESTART + lead
        assert first_maintenance_due(trvs, ["trv1"], restored, now=_RESTART) == restored

    @pytest.mark.parametrize(
        "lag",
        [timedelta(minutes=1), timedelta(days=30)],
        ids=["just_missed", "long_overdue"],
    )
    def test_a_restored_past_schedule_stays_overdue(self, lag):
        """A date that passed while stopped is run by the first tick."""
        trvs = {"trv1": _trv(maintenance=True)}
        restored = _RESTART - lag
        assert first_maintenance_due(trvs, ["trv1"], restored, now=_RESTART) == restored

    def test_restarting_repeatedly_never_moves_the_schedule(self):
        """Each restart restores what the previous one published.

        A startup that rolled anew would put the date back 1 to 120 hours
        every time, and a home restarted more often than that would never
        see a run.
        """
        trvs = {"trv1": _trv(maintenance=True)}
        due = first_maintenance_due(trvs, ["trv1"], None, now=_RESTART)
        now = _RESTART
        published = due
        for _ in range(50):
            now += timedelta(minutes=30)
            published = first_maintenance_due(
                trvs, ["trv1"], restored_maintenance_due(published.isoformat()), now=now
            )
        assert published == due

    def test_without_a_restored_schedule_the_startup_delay_is_rolled(self):
        """A first start draws its delay from 1 h to 5 d."""
        trvs = {"trv1": _trv(maintenance=True)}
        result = first_maintenance_due(trvs, ["trv1"], None, now=_RESTART)
        assert timedelta(hours=1) <= result - _RESTART <= timedelta(days=5)

    def test_a_schedule_beyond_any_run_is_rolled_anew(self):
        """No run schedules further out than its interval plus jitter.

        The default interval of 168 h carries up to 11 h of jitter; a
        restored date past that comes from nothing this code wrote and is
        replaced by the startup delay.
        """
        trvs = {"trv1": _trv(maintenance=True)}
        restored = _RESTART + timedelta(hours=168 + 11, minutes=1)
        result = first_maintenance_due(trvs, ["trv1"], restored, now=_RESTART)
        assert timedelta(hours=1) <= result - _RESTART <= timedelta(days=5)

    def test_a_schedule_a_run_wrote_over_fewer_trvs_is_kept(self):
        """A run leaves released TRVs out when it schedules the next one.

        With a released TRV on a 24 h interval and a serviced one on the
        default 168 h, the run schedules 168 h out; the restart that counts
        every TRV with maintenance enabled keeps that date.
        """
        quirks = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=24)
        trvs = {
            "released": _trv(maintenance=True, quirks=quirks),
            "serviced": _trv(maintenance=True),
        }
        restored = _RESTART + timedelta(hours=168 + 11)
        assert (
            first_maintenance_due(
                trvs, ["released", "serviced"], restored, now=_RESTART
            )
            == restored
        )

    def test_the_horizon_follows_the_longest_interval(self):
        """Every TRV on a 24 h interval bounds a restored date at 24 h plus 1 h."""
        quirks = SimpleNamespace(VALVE_MAINTENANCE_INTERVAL_HOURS=24)
        trvs = {
            "trv1": _trv(maintenance=True, quirks=quirks),
            "trv2": _trv(maintenance=True, quirks=quirks),
        }
        kept = _RESTART + timedelta(hours=25)
        dropped = _RESTART + timedelta(hours=25, minutes=1)
        assert first_maintenance_due(trvs, ["trv1", "trv2"], kept, now=_RESTART) == kept
        result = first_maintenance_due(trvs, ["trv1", "trv2"], dropped, now=_RESTART)
        assert timedelta(hours=1) <= result - _RESTART <= timedelta(hours=24)


# ═══════════════════════════════════════════════════════════════════════════
# build_trv_snapshots
# ═══════════════════════════════════════════════════════════════════════════


class TestBuildTrvSnapshots:
    """Tests for build trv snapshots."""

    def test_state_none_skipped(self):
        """Test State none skipped."""
        trvs = {"trv1": _trv(maintenance=True)}
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: None,
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result == []

    def test_basic_snapshot(self):
        """Test Basic snapshot."""
        trvs = {"trv1": _trv(maintenance=True, max_temp=28, min_temp=6)}

        def get_state(eid):
            return _ha_state("heat", 22.0)

        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            get_state,
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert len(result) == 1
        assert result[0].entity_id == "trv1"
        assert result[0].cur_mode == "heat"
        assert result[0].setpoint == 22.0
        assert result[0].max_temp == 28
        assert result[0].min_temp == 6
        assert result[0].use_direct_valve is False

    def test_the_setpoint_to_restore_is_the_one_the_reader_returns(self):
        """The snapshot holds the setpoint in Celsius, as the reader converts it.

        A TRV state carries its setpoint in the system unit, and the restore
        writes the snapshot back as Celsius, so the snapshot takes the
        reader's value, not the raw attribute: 68 °F is restored as 20 °C.
        """
        trvs = {"trv1": _trv(maintenance=True)}

        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state("heat", 68.0),
            "Test",
            read_setpoint=lambda state: (state.attributes["temperature"] - 32) / 1.8,
        )

        assert result[0].setpoint == pytest.approx(20.0)

    def test_direct_valve_detection(self):
        """Test Direct valve detection."""
        quirks = SimpleNamespace(override_set_valve=lambda: None)
        trvs = {
            "trv1": _trv(
                maintenance=True, quirks=quirks, calibration="direct_valve_based"
            )
        }
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].use_direct_valve is True

    def test_a_model_without_a_valve_quirk_is_not_direct(self):
        """A model with no quirk file of its own runs on the default one.

        Direct valve mode makes a maintenance cycle write valve
        percentages and skip the setpoint sweep altogether, so a device
        that has no valve channel would sit through a run that commands
        nothing at all.
        """
        trvs = {
            "trv1": _trv(
                maintenance=True, quirks=default_quirk, calibration="direct_valve_based"
            )
        }
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].use_direct_valve is False

    def test_valve_entity_direct(self):
        """Test Valve entity direct."""
        trvs = {
            "trv1": _trv(
                maintenance=True,
                valve_entity="number.valve",
                calibration="direct_valve_based",
            )
        }
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].use_direct_valve is True

    @pytest.mark.parametrize(
        "calibration_mode", ["default", "fix_calibration", "no_calibration"]
    )
    def test_a_mode_that_only_sends_setpoints_keeps_the_valve_free(
        self, calibration_mode
    ):
        """A direct-valve TRV whose mode only sends setpoints is swept by setpoint.

        Under these modes the control loop never writes the valve, so a run
        that ends on a valve close leaves the valve closed for good: a Sonoff
        TRVZB keeps that 0 % as its opening limit and cannot heat the room
        whatever setpoint it is sent afterwards.
        """
        trvs = {
            "trv1": _trv(
                maintenance=True,
                valve_entity="number.valve",
                calibration="direct_valve_based",
                calibration_mode=calibration_mode,
            )
        }
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].use_direct_valve is False

    def test_a_valve_only_device_keeps_its_valve_cycle_under_any_mode(self):
        """A device whose only actuator is its valve is exercised through it.

        It has no thermostat of its own to sweep, and the control loop
        writes its valve under every mode, a 0 % one for a mode that
        computes no opening.
        """
        trvs = {
            "trv1": trv_record(
                entity_id="climate.trv",
                advanced={
                    "valve_maintenance": True,
                    "calibration": "direct_valve_based",
                    "calibration_mode": "default",
                },
                adapter=SimpleNamespace(
                    CAPABILITIES=AdapterCapabilities(valve_write=True, valve_only=True)
                ),
                valve_position_entity="number.valve",
                valve_position_writable=True,
            )
        }
        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].use_direct_valve is True

    def test_wake_mode_from_enum_repr_capabilities(self):
        """An off TRV spelling its capabilities as ``HVACMode.*`` still wakes."""
        trvs = {"trv1": _trv(maintenance=True)}

        def get_state(_):
            return _ha_state("off", 21.0, ["HVACMode.OFF", "HVACMode.HEAT"])

        result = build_trv_snapshots(
            trvs,
            ["trv1"],
            get_state,
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert result[0].wake_mode == HVACMode.HEAT


# ═══════════════════════════════════════════════════════════════════════════
# open_step / close_step
# ═══════════════════════════════════════════════════════════════════════════


class TestOpenStep:
    """Tests for open step."""

    @pytest.mark.asyncio
    async def test_direct_valve_sets_100(self):
        """Test Direct valve sets 100."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        info = _info(use_direct_valve=True)
        await open_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        valve_fn.assert_awaited_once_with("climate.trv1", 100)
        temperature_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_temperature_based_sets_maximum(self):
        """Test Temp based sets max."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        info = _info(use_direct_valve=False, max_temp=28)
        await open_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        temperature_fn.assert_awaited_once_with("climate.trv1", 28)
        valve_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_off_mode_no_call(self):
        """Test Off mode no call."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        info = _info(cur_mode="off", use_direct_valve=False)
        await open_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        valve_fn.assert_not_awaited()
        temperature_fn.assert_not_awaited()


class TestCloseStep:
    """Tests for close step."""

    @pytest.mark.asyncio
    async def test_direct_valve_sets_0(self):
        """Test Direct valve sets 0."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        info = _info(use_direct_valve=True)
        await close_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        valve_fn.assert_awaited_once_with("climate.trv1", 0)
        temperature_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_temperature_based_sets_minimum(self):
        """Test Temp based sets min."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        info = _info(use_direct_valve=False, min_temp=4)
        await close_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        temperature_fn.assert_awaited_once_with("climate.trv1", 4)
        valve_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_off_mode_no_call(self):
        """Test Off mode no call."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        info = _info(cur_mode="off", use_direct_valve=False)
        await close_step(info, set_valve_fn=valve_fn, set_temperature_fn=temperature_fn)
        valve_fn.assert_not_awaited()
        temperature_fn.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
# restore_one
# ═══════════════════════════════════════════════════════════════════════════


class TestRestoreOne:
    """Tests for restore one."""

    @pytest.mark.asyncio
    async def test_restores_temperature_and_mode(self):
        """Test Restores temperature and mode."""
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        info = _info(setpoint=22.5, cur_mode="heat")
        await restore_one(
            info,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode([info]),
        )
        temperature_fn.assert_awaited_once_with("climate.trv1", 22.5)
        mode_fn.assert_awaited_once_with("climate.trv1", "heat")

    @pytest.mark.asyncio
    async def test_no_setpoint_skips_the_setpoint_restore(self):
        """Without a recorded setpoint nothing is written back."""
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        info = _info(setpoint=None)
        await restore_one(
            info,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode([info]),
        )
        temperature_fn.assert_not_awaited()
        mode_fn.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_temperature_exception_still_sets_mode(self):
        """Test Temp exception still sets mode."""
        temperature_fn = AsyncMock(side_effect=RuntimeError("fail"))
        mode_fn = AsyncMock()
        info = _info(setpoint=20.0, cur_mode="heat")
        await restore_one(
            info,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode([info]),
        )
        mode_fn.assert_awaited_once_with("climate.trv1", "heat")

    @pytest.mark.asyncio
    async def test_failed_restores_are_traced(self, caplog):
        """Both restore writes report the TRV they could not reach."""
        temperature_fn = AsyncMock(side_effect=RuntimeError("fail"))
        mode_fn = AsyncMock(side_effect=HomeAssistantError("fail"))
        info = _info(setpoint=20.0, cur_mode="heat")
        with caplog.at_level(logging.DEBUG, logger=_MAINTENANCE_LOGGER):
            await restore_one(
                info,
                set_temperature_fn=temperature_fn,
                set_hvac_mode_fn=mode_fn,
                get_state=_reports_a_moved_mode([info]),
            )
        assert "restoring the setpoint of climate.trv1 failed" in caplog.text
        assert "restoring the HVAC mode of climate.trv1 failed" in caplog.text
        assert all(record.exc_info for record in caplog.records)

    @pytest.mark.asyncio
    async def test_successful_restore_is_not_traced(self, caplog):
        """A restore that lands reports nothing."""
        info = _info(setpoint=20.0, cur_mode="heat")
        with caplog.at_level(logging.DEBUG, logger=_MAINTENANCE_LOGGER):
            await restore_one(
                info,
                set_temperature_fn=AsyncMock(),
                set_hvac_mode_fn=AsyncMock(),
                get_state=_reports_a_moved_mode([info]),
            )
        assert "failed" not in caplog.text


# ═══════════════════════════════════════════════════════════════════════════
# run_valve_maintenance (full orchestrator)
# ═══════════════════════════════════════════════════════════════════════════


class TestRunValveMaintenance:
    """Tests for run valve maintenance."""

    @pytest.mark.asyncio
    async def test_two_cycles_open_close(self):
        """Each TRV should get 2 open + 2 close calls."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [_info(entity_id="trv1", use_direct_valve=True)]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # 2 opens (100) + 2 closes (0) = 4 valve calls
        assert valve_fn.await_count == 4
        calls = [c.args for c in valve_fn.await_args_list]
        assert calls == [("trv1", 100), ("trv1", 0), ("trv1", 100), ("trv1", 0)]

    @pytest.mark.asyncio
    async def test_the_writes_of_a_run_are_not_remembered_as_echoes(self):
        """A maintenance run leaves the setpoints a report may echo alone.

        The run drives a setpoint-controlled TRV to its maximum, its minimum
        and back to the restored target through the delegate, and no
        watchdog confirms any of those writes. Were they remembered, a knob
        turned down to the device minimum afterwards would read as an echo.
        """
        bt = ThermostatStandIn()
        bt.device_name = "Test"
        bt.bt_target_temperature_step = 0.5
        trv = trv_record(entity_id="climate.trv1", min_temp=5.0, max_temp=30.0)
        trv.adapter = MagicMock()
        trv.adapter.set_temperature = AsyncMock(return_value=True)
        trv.remember_setpoint_written(21.0)
        bt.real_trvs = {"climate.trv1": trv}

        async def write_through_the_delegate(
            entity_id: str, temperature: float
        ) -> None:
            await delegate_set_temperature(bt, entity_id, temperature)

        infos = [_info(entity_id="climate.trv1", setpoint=21.0)]
        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(return_value=True),
            set_temperature_fn=write_through_the_delegate,
            set_hvac_mode_fn=AsyncMock(),
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        sent = [c.args[2] for c in trv.adapter.set_temperature.await_args_list]
        assert sent == [30.0, 5.0, 30.0, 5.0, 21.0]
        assert trv.commanded_setpoint == 21.0
        assert trv.echo_setpoint_values() == [21.0]

    @pytest.mark.asyncio
    async def test_multiple_trvs(self):
        """Test Multiple trvs."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(entity_id="trv1", use_direct_valve=True),
            _info(entity_id="trv2", use_direct_valve=True),
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # 2 TRVs × (2 open + 2 close) = 8 valve calls
        assert valve_fn.await_count == 8

    @pytest.mark.asyncio
    async def test_temperature_based_cycles(self):
        """Test Temp based cycles."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(entity_id="trv1", use_direct_valve=False, max_temp=30, min_temp=5)
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # 2 opens (max) + 2 closes (min) = 4 temperature calls, plus 1 restore = 5
        assert temperature_fn.await_count == 5
        valve_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_restores_after_cycles(self):
        """Test Restores after cycles."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(
                entity_id="trv1", setpoint=22.0, cur_mode="heat", use_direct_valve=True
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # restore calls temperature + mode
        temperature_fn.assert_awaited_once_with("trv1", 22.0)
        mode_fn.assert_awaited_once_with("trv1", "heat")

    @pytest.mark.asyncio
    async def test_empty_infos_noop(self):
        """No TRVs → no calls, no crash."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()

        await run_valve_maintenance(
            [],
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode([]),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        valve_fn.assert_not_awaited()
        temperature_fn.assert_not_awaited()
        mode_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_off_trv_without_wake_mode_is_skipped_in_temperature_mode(self):
        """An OFF TRV offering no usable wake mode still gets no open/close calls."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=False,
                setpoint=20.0,
                wake_mode=None,
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # open/close skipped, but restore still sets temperature + mode
        assert temperature_fn.await_count == 1  # only restore
        mode_fn.assert_awaited_once_with("trv1", "off")

    @pytest.mark.asyncio
    async def test_off_trv_is_woken_exercised_and_switched_back_off(self):
        """An OFF TRV with a wake mode runs the full cycle and ends up off again."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=False,
                setpoint=20.0,
                max_temp=30.0,
                min_temp=5.0,
                wake_mode=HVACMode.HEAT,
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        # Woken first, restored to off last.
        assert [c.args for c in mode_fn.await_args_list] == [
            ("trv1", "heat"),
            ("trv1", "off"),
        ]
        # 2 cycles x (open + close) + restore
        assert temperature_fn.await_count == 5
        assert [c.args[1] for c in temperature_fn.await_args_list] == [
            30.0,
            5.0,
            30.0,
            5.0,
            20.0,
        ]

    @pytest.mark.asyncio
    async def test_failed_wake_skips_the_temperature_cycle(self):
        """A TRV that would not wake is left out of the cycle, not written to."""
        valve_fn = AsyncMock()
        temperature_fn = AsyncMock()

        async def mode_fn(entity_id, mode):
            if entity_id == "trv1" and mode == "heat":
                raise HomeAssistantError("device did not accept the mode")

        mode_mock = AsyncMock(side_effect=mode_fn)
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=False,
                setpoint=20.0,
                max_temp=30.0,
                min_temp=5.0,
                wake_mode=HVACMode.HEAT,
            ),
            _info(
                entity_id="trv2",
                cur_mode="heat",
                use_direct_valve=False,
                setpoint=21.0,
                max_temp=30.0,
                min_temp=5.0,
            ),
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_mock,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        by_entity = [c.args for c in temperature_fn.await_args_list]
        # trv1 sees its restore write only, never a cycle extreme.
        assert [args[1] for args in by_entity if args[0] == "trv1"] == [20.0]
        # trv2 is unaffected and runs both cycles plus its restore.
        assert [args[1] for args in by_entity if args[0] == "trv2"] == [
            30.0,
            5.0,
            30.0,
            5.0,
            21.0,
        ]
        # Both are still restored to their pre-maintenance mode.
        assert ("trv1", "off") in [c.args for c in mode_mock.await_args_list]
        assert ("trv2", "heat") in [c.args for c in mode_mock.await_args_list]

    @pytest.mark.asyncio
    async def test_no_cycle_waits_when_nothing_can_be_exercised(self):
        """With an empty cycle set the run restores without sitting out sleeps."""
        slept: list[float] = []

        async def _record_sleep(seconds):
            slept.append(seconds)

        temperature_fn = AsyncMock()
        mode_mock = AsyncMock(
            side_effect=HomeAssistantError("device did not accept the mode")
        )
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=False,
                setpoint=20.0,
                wake_mode=HVACMode.HEAT,
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(),
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_mock,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=_record_sleep,
            cycle_sleep=30,
        )

        assert slept == []
        # The restore still runs for the TRV that could not be woken.
        temperature_fn.assert_awaited_once_with("trv1", 20.0)

    @pytest.mark.asyncio
    async def test_no_cycle_waits_for_an_unreachable_off_trv(self):
        """An off TRV that offered no wake mode is not worth waiting for."""
        slept: list[float] = []

        async def _record_sleep(seconds):
            slept.append(seconds)

        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=False,
                setpoint=20.0,
                wake_mode=None,
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(),
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=_record_sleep,
            cycle_sleep=30,
        )

        assert slept == []
        # Never woken, never cycled, but still restored.
        temperature_fn.assert_awaited_once_with("trv1", 20.0)
        mode_fn.assert_awaited_once_with("trv1", "off")

    @pytest.mark.asyncio
    async def test_no_cycle_waits_without_any_trv(self):
        """An empty snapshot list is the same case and must not wait either."""
        slept: list[float] = []

        async def _record_sleep(seconds):
            slept.append(seconds)

        await run_valve_maintenance(
            [],
            set_valve_fn=AsyncMock(),
            set_temperature_fn=AsyncMock(),
            set_hvac_mode_fn=AsyncMock(),
            get_state=_reports_a_moved_mode([]),
            device_name="Test",
            wait_fn=_record_sleep,
            cycle_sleep=30,
        )

        assert slept == []

    @pytest.mark.asyncio
    async def test_off_trv_on_direct_valve_is_not_woken(self):
        """A valve-driven TRV is exercised through the valve without being woken."""
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [
            _info(
                entity_id="trv1",
                cur_mode="off",
                use_direct_valve=True,
                setpoint=20.0,
                wake_mode=None,
            )
        ]

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        assert [c.args[1] for c in valve_fn.await_args_list] == [100, 0, 100, 0]
        mode_fn.assert_awaited_once_with("trv1", "off")

    @pytest.mark.asyncio
    async def test_exception_in_valve_fn_doesnt_crash(self):
        """Exceptions in callbacks should be caught (return_exceptions=True)."""
        valve_fn = AsyncMock(side_effect=RuntimeError("hardware fault"))
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        infos = [_info(entity_id="trv1", use_direct_valve=True)]

        # Should not raise
        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports_a_moved_mode(infos),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )


class TestARunCancelledPartWay:
    """A run cancelled part-way puts its TRVs back before it ends.

    Unloading or removing the thermostat cancels a run wherever it is. The
    TRVs it drove would otherwise stay on their maximum setpoint, woken out
    of ``off``, or with the valve fully open, and no thermostat is left to
    put them back.
    """

    @staticmethod
    def _devices():
        """Recording write callbacks and the event that marks the open hold."""
        writes: list[tuple[str, str, object]] = []
        opened = asyncio.Event()

        async def set_valve(entity_id: str, percent: int) -> bool:
            writes.append(("valve", entity_id, percent))
            if percent == 100:
                opened.set()
            return True

        async def set_temperature(entity_id: str, temperature: float) -> None:
            writes.append(("temperature", entity_id, temperature))

        async def set_mode(entity_id: str, mode: str) -> None:
            writes.append(("mode", entity_id, mode))

        return writes, opened, set_valve, set_temperature, set_mode

    @staticmethod
    def _infos() -> list[MaintenanceTrvInfo]:
        """A TRV woken out of ``off`` for the cycle and a valve-driven one."""
        return [
            _info(
                entity_id="trv_off",
                cur_mode=HVACMode.OFF,
                setpoint=5.0,
                wake_mode=HVACMode.HEAT,
            ),
            _info(entity_id="trv_valve", setpoint=20.0, use_direct_valve=True),
        ]

    @pytest.mark.asyncio
    async def test_a_run_cancelled_while_held_open_restores_every_trv(self):
        """The open valve closes, the setpoints and the woken mode go back."""
        writes, opened, set_valve, set_temperature, set_mode = self._devices()
        infos = self._infos()
        run = asyncio.create_task(
            run_valve_maintenance(
                infos,
                set_valve_fn=set_valve,
                set_temperature_fn=set_temperature,
                set_hvac_mode_fn=set_mode,
                get_state=_reports_a_moved_mode(infos),
                device_name="Test",
                wait_fn=asyncio.sleep,
                cycle_sleep=3600,
            )
        )
        await opened.wait()
        writes.clear()

        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

        assert ("valve", "trv_valve", 0) in writes
        assert ("temperature", "trv_off", 5.0) in writes
        assert ("temperature", "trv_valve", 20.0) in writes
        assert ("mode", "trv_off", HVACMode.OFF) in writes

    @pytest.mark.asyncio
    async def test_a_run_cancelled_while_held_closed_writes_no_second_close(self):
        """A valve the cycle has already closed is not written again."""
        writes, _opened, set_valve, set_temperature, set_mode = self._devices()
        closed = asyncio.Event()

        async def set_valve_marking_the_close(entity_id: str, percent: int) -> bool:
            await set_valve(entity_id, percent)
            if percent == 0:
                closed.set()
            return True

        infos = self._infos()
        run = asyncio.create_task(
            run_valve_maintenance(
                infos,
                set_valve_fn=set_valve_marking_the_close,
                set_temperature_fn=set_temperature,
                set_hvac_mode_fn=set_mode,
                get_state=_reports_a_moved_mode(infos),
                device_name="Test",
                wait_fn=asyncio.sleep,
                cycle_sleep=3600,
            )
        )
        await closed.wait()
        # Let the close step return, so the run is in the closed hold.
        await asyncio.sleep(0.01)
        writes.clear()

        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

        assert [w for w in writes if w[0] == "valve"] == []
        assert ("temperature", "trv_valve", 20.0) in writes

    @pytest.mark.asyncio
    async def test_a_run_cancelled_during_its_own_restore_still_restores(self):
        """A cancel landing on the final restore still puts the mode back."""
        writes, _opened, set_valve, set_temperature, set_mode = self._devices()
        restoring = asyncio.Event()
        held_once = False

        async def set_temperature_holding_the_first_restore(
            entity_id: str, temperature: float
        ) -> None:
            nonlocal held_once
            await set_temperature(entity_id, temperature)
            if entity_id == "trv_off" and temperature == 12.0 and not held_once:
                held_once = True
                restoring.set()
                await asyncio.Event().wait()

        infos = [
            _info(
                entity_id="trv_off",
                cur_mode=HVACMode.OFF,
                setpoint=12.0,
                wake_mode=HVACMode.HEAT,
            ),
            _info(entity_id="trv_valve", setpoint=20.0, use_direct_valve=True),
        ]
        run = asyncio.create_task(
            run_valve_maintenance(
                infos,
                set_valve_fn=set_valve,
                set_temperature_fn=set_temperature_holding_the_first_restore,
                set_hvac_mode_fn=set_mode,
                get_state=_reports_a_moved_mode(infos),
                device_name="Test",
                wait_fn=asyncio.sleep,
                cycle_sleep=0,
            )
        )
        await restoring.wait()
        writes.clear()

        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            await run

        assert ("temperature", "trv_off", 12.0) in writes
        assert ("mode", "trv_off", HVACMode.OFF) in writes

    @pytest.mark.asyncio
    async def test_a_restore_that_never_returns_is_given_up(self, monkeypatch):
        """The removal waiting for the run is held for a bounded time only."""
        monkeypatch.setattr(
            "custom_components.better_thermostat.utils.valve_maintenance."
            "RESTORE_AFTER_STOP_TIMEOUT_S",
            0.05,
        )
        _writes, opened, set_valve, _set_temperature, set_mode = self._devices()

        async def set_temperature_that_hangs(_entity_id: str, _value: float) -> None:
            await asyncio.Event().wait()

        infos = self._infos()
        run = asyncio.create_task(
            run_valve_maintenance(
                infos,
                set_valve_fn=set_valve,
                set_temperature_fn=set_temperature_that_hangs,
                set_hvac_mode_fn=set_mode,
                get_state=_reports_a_moved_mode(infos),
                device_name="Test",
                wait_fn=asyncio.sleep,
                cycle_sleep=3600,
            )
        )
        await opened.wait()

        run.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(5):
                await run


# ═══════════════════════════════════════════════════════════════════════════
# pick_wake_mode / wake_step
# ═══════════════════════════════════════════════════════════════════════════


class TestPickWakeMode:
    """Tests for choosing the mode an off TRV is exercised in."""

    def test_running_trv_needs_no_wake(self):
        """A TRV that is not off is already reachable through setpoints."""
        assert pick_wake_mode("heat", False, ["off", "heat"]) is None

    def test_direct_valve_trv_is_never_woken(self):
        """Valve writes reach the device while it is off."""
        assert pick_wake_mode("off", True, ["off", "heat"]) is None

    def test_prefers_heat(self):
        """HEAT wins when the device offers several usable modes."""
        assert pick_wake_mode("off", False, ["off", "auto", "heat"]) == "heat"

    def test_falls_back_to_auto(self):
        """AUTO is used by devices that report no HEAT mode."""
        assert pick_wake_mode("off", False, ["off", "auto"]) == "auto"

    def test_falls_back_to_heat_cool(self):
        """HEAT_COOL is the last usable candidate."""
        assert pick_wake_mode("off", False, ["off", "heat_cool"]) == "heat_cool"

    def test_no_usable_mode(self):
        """A device offering nothing to wake into stays untouched."""
        assert pick_wake_mode("off", False, ["off", "fan_only"]) is None

    def test_missing_hvac_modes_attribute(self):
        """A device that reports no mode list stays untouched."""
        assert pick_wake_mode("off", False, None) is None

    def test_enum_members_are_matched(self):
        """A device reporting HVACMode members is understood."""
        assert (
            pick_wake_mode("off", False, [HVACMode.OFF, HVACMode.HEAT]) == HVACMode.HEAT
        )

    def test_enum_repr_spelling_is_matched(self):
        """``HVACMode.HEAT`` spelled out as a string still wakes the TRV."""
        assert (
            pick_wake_mode("off", False, ["HVACMode.OFF", "HVACMode.HEAT"])
            == HVACMode.HEAT
        )

    def test_enum_repr_spelling_keeps_the_preference_order(self):
        """Preference is read on normalized values, not on the raw spelling."""
        assert (
            pick_wake_mode("off", False, ["HVACMode.AUTO", "HVACMode.HEAT"])
            == HVACMode.HEAT
        )

    def test_enum_repr_spelling_falls_back(self):
        """A spelled-out list without HEAT falls through to the next candidate."""
        assert (
            pick_wake_mode("off", False, ["HVACMode.OFF", "HVACMode.HEAT_COOL"])
            == HVACMode.HEAT_COOL
        )


class TestWakeStep:
    """Tests for the wake step itself."""

    @pytest.mark.asyncio
    async def test_sets_wake_mode(self):
        """The step switches the device into its wake mode."""
        mode_fn = AsyncMock()
        await wake_step(
            _info(entity_id="trv1", wake_mode=HVACMode.HEAT), set_hvac_mode_fn=mode_fn
        )
        mode_fn.assert_awaited_once_with("trv1", "heat")

    @pytest.mark.asyncio
    async def test_noop_without_wake_mode(self):
        """No wake mode means no mode write."""
        mode_fn = AsyncMock()
        await wake_step(
            _info(entity_id="trv1", wake_mode=None), set_hvac_mode_fn=mode_fn
        )
        mode_fn.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
# mode_needs_restoring
# ═══════════════════════════════════════════════════════════════════════════


class TestModeNeedsRestoring:
    """Which TRVs get their HVAC mode written back after a run.

    A device that reports a single HVAC mode implements no setter for it,
    so Home Assistant's climate component raises ``NotImplementedError`` on
    a write of the mode the device is already in. The run has no reason to
    make that write: it never moved the mode of such a device.
    """

    def test_a_woken_trv_is_restored_whatever_it_reports(self):
        """The wake mode alone decides; a stale reading cannot undo it.

        ``wake_step`` wrote the mode, so it has to go back. The device may
        not have published the change yet, and a reading that still shows
        the mode the run started from would otherwise leave the TRV in the
        mode it was woken into.
        """
        info = _info(cur_mode=HVACMode.OFF, wake_mode=HVACMode.HEAT)
        assert mode_needs_restoring(info, _reports(HVACMode.OFF), woken=True) is True

    def test_a_trv_still_in_its_own_mode_is_left_alone(self):
        """Nothing moved the mode, so writing it back buys nothing."""
        info = _info(cur_mode="heat", wake_mode=None)
        assert mode_needs_restoring(info, _reports("heat"), woken=False) is False

    def test_a_mode_that_moved_without_the_wake_step_is_restored(self):
        """A device that switched itself on is put back.

        A valve-driven TRV is never woken, and a device that answers a
        valve write by leaving ``off`` moved a mode the run has to undo.
        """
        info = _info(cur_mode=HVACMode.OFF, use_direct_valve=True, wake_mode=None)
        assert mode_needs_restoring(info, _reports("heat"), woken=False) is True

    def test_a_wake_that_never_landed_decides_nothing(self):
        """A selected wake mode is an intention, not a write that happened.

        ``wake_step`` can raise, and the orchestrator already drops such a
        TRV from the cycle. Its mode is then still the one the snapshot was
        taken in, so repeating the write that just failed buys nothing.
        """
        info = _info(cur_mode=HVACMode.OFF, wake_mode=HVACMode.HEAT)
        assert mode_needs_restoring(info, _reports(HVACMode.OFF), woken=False) is False

    def test_a_trv_without_a_state_is_restored(self):
        """No reading is no evidence that the mode is where it belongs."""
        info = _info(cur_mode="heat", wake_mode=None)
        assert mode_needs_restoring(info, _reports(None), woken=False) is True


class TestRestoreLeavesAnUnmovedModeAlone:
    """The guard as the restore applies it, setpoint included."""

    @pytest.mark.asyncio
    async def test_setpoint_is_restored_and_the_mode_is_not_written(self):
        """A single-mode TRV gets its setpoint back and no mode write."""
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()
        info = _info(setpoint=21.5, cur_mode="heat", wake_mode=None)
        await restore_one(
            info,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports("heat"),
        )
        temperature_fn.assert_awaited_once_with("climate.trv1", 21.5)
        mode_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_full_run_writes_no_mode_to_a_trv_that_kept_it(self):
        """End to end: the run leaves such a TRV's mode untouched.

        The valve cycle drives the TRV through a number entity, so nothing
        in the run asks its mode to move.
        """
        mode_fn = AsyncMock()
        infos = [_info(entity_id="trv1", cur_mode="heat", use_direct_valve=True)]
        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(return_value=True),
            set_temperature_fn=AsyncMock(),
            set_hvac_mode_fn=mode_fn,
            get_state=_reports("heat"),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )
        mode_fn.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
# TRVs whose state cannot be read
# ═══════════════════════════════════════════════════════════════════════════


def _unreadable_ha_state(state: str) -> State:
    """A TRV state carrying no attributes, as an offline device publishes."""
    return State("climate.trv1", state)


class TestUnreadableTrvStates:
    """A TRV reporting ``unavailable`` or ``unknown`` names nothing to restore."""

    @pytest.mark.parametrize("reported", [STATE_UNAVAILABLE, STATE_UNKNOWN])
    def test_the_snapshot_leaves_it_out(self, reported, caplog):
        """No snapshot is taken, and the skip says which state caused it."""
        trvs = {"climate.trv1": _trv(maintenance=True)}
        with caplog.at_level(logging.DEBUG, logger=_MAINTENANCE_LOGGER):
            result = build_trv_snapshots(
                trvs,
                ["climate.trv1"],
                lambda _: _unreadable_ha_state(reported),
                "Test",
                read_setpoint=_setpoint_on_a_celsius_system,
            )
        assert result == []
        assert f"maintenance skip climate.trv1 (reports {reported}" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("reported", [STATE_UNAVAILABLE, STATE_UNKNOWN])
    async def test_a_full_run_writes_nothing_to_it(self, reported):
        """It is neither driven nor restored, so nothing is written to it.

        The run writes back what a snapshot names, and a TRV without a
        readable state names neither a mode nor a setpoint.
        """
        trvs = {"climate.trv1": _trv(maintenance=True)}
        infos = build_trv_snapshots(
            trvs,
            ["climate.trv1"],
            lambda _: _unreadable_ha_state(reported),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        valve_fn = AsyncMock(return_value=True)
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()

        await run_valve_maintenance(
            infos,
            set_valve_fn=valve_fn,
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports("heat"),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        valve_fn.assert_not_awaited()
        temperature_fn.assert_not_awaited()
        mode_fn.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_trv_that_drops_out_mid_run_gets_its_snapshot_state_back(self):
        """A TRV readable at the snapshot is restored to what it reported then.

        Going offline during the cycle changes nothing about the target:
        the snapshot names a real mode and a real setpoint, and both are
        written back.
        """
        trvs = {"climate.trv1": _trv(maintenance=True)}
        infos = build_trv_snapshots(
            trvs,
            ["climate.trv1"],
            lambda _: _ha_state("heat", 21.0),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()

        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(return_value=True),
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports(STATE_UNAVAILABLE),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        assert temperature_fn.await_args_list[-1].args == ("climate.trv1", 21.0)
        mode_fn.assert_awaited_once_with("climate.trv1", "heat")

    @pytest.mark.asyncio
    async def test_a_trv_that_comes_back_before_the_restore_keeps_its_mode(self):
        """Back in the mode the snapshot was taken in, only the setpoint moves."""
        trvs = {"climate.trv1": _trv(maintenance=True)}
        infos = build_trv_snapshots(
            trvs,
            ["climate.trv1"],
            lambda _: _ha_state("heat", 21.0),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()

        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(return_value=True),
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports("heat"),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        assert temperature_fn.await_args_list[-1].args == ("climate.trv1", 21.0)
        mode_fn.assert_not_awaited()


# ═══════════════════════════════════════════════════════════════════════════
# TRVs that are not set up yet
# ═══════════════════════════════════════════════════════════════════════════


def _not_set_up(**kwargs) -> Trv:
    """A TRV startup went ahead without and whose setup has not completed."""
    trv = _trv(maintenance=True, **kwargs)
    trv.awaiting_initialization = True
    return trv


class TestATrvThatIsNotSetUpYet:
    """A TRV still awaiting its setup is left to that setup, not exercised.

    Its range, calibration and valve channel are unknown until it is set up,
    and the setup is what brings it into the room. Maintenance leaves it
    alone; it is exercised on the first run after it has been set up.
    """

    def test_the_snapshot_leaves_it_out(self):
        """Only the TRVs that are set up get a snapshot."""
        trvs = {"climate.trv1": _trv(maintenance=True), "climate.trv2": _not_set_up()}
        result = build_trv_snapshots(
            trvs,
            ["climate.trv1", "climate.trv2"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        assert [info.entity_id for info in result] == ["climate.trv1"]

    @pytest.mark.asyncio
    async def test_a_full_run_writes_nothing_to_it(self):
        """It is neither driven nor restored, while the other TRV is exercised."""
        trvs = {"climate.trv1": _trv(maintenance=True), "climate.trv2": _not_set_up()}
        infos = build_trv_snapshots(
            trvs,
            ["climate.trv1", "climate.trv2"],
            lambda _: _ha_state(),
            "Test",
            read_setpoint=_setpoint_on_a_celsius_system,
        )
        temperature_fn = AsyncMock()
        mode_fn = AsyncMock()

        await run_valve_maintenance(
            infos,
            set_valve_fn=AsyncMock(return_value=True),
            set_temperature_fn=temperature_fn,
            set_hvac_mode_fn=mode_fn,
            get_state=_reports("heat"),
            device_name="Test",
            wait_fn=asyncio.sleep,
            cycle_sleep=0,
        )

        written = {
            call.args[0]
            for call in (*temperature_fn.await_args_list, *mode_fn.await_args_list)
        }
        assert written == {"climate.trv1"}
