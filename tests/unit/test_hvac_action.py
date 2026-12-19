"""Tests for the pure HVAC action computation module.

Covers:
  - should_heat_with_tolerance  (hysteresis helper)
  - should_cool_with_tolerance  (hysteresis helper)
  - parse_hvac_action           (device report parsing)
  - compute_hvac_action         (main FSM, idempotency)
  - Hysteresis state transitions
"""

from homeassistant.components.climate.const import HVACAction, HVACMode
import pytest

from custom_components.better_thermostat.utils.hvac_action import (
    ToleranceHysteresis,
    compute_hvac_action,
    parse_hvac_action,
    should_cool_with_tolerance,
    should_heat_with_tolerance,
)

# ── Helpers ────────────────────────────────────────────────────────────────


def _default_kwargs(**overrides):
    """Return compute_hvac_action kwargs with sensible defaults."""
    base = {
        "hysteresis": ToleranceHysteresis(),
        "room_temperature": 20.0,
        "heat_target_temperature": 21.0,
        "cool_target_temperature": None,
        "hvac_mode": HVACMode.HEAT,
        "bt_hvac_mode": HVACMode.HEAT,
        "window_open": False,
        "tolerance": 0.5,
    }
    base.update(overrides)
    return base


# ═══════════════════════════════════════════════════════════════════════════
# Group 1: should_heat_with_tolerance
# ═══════════════════════════════════════════════════════════════════════════


class TestShouldHeatWithTolerance:
    """Tests for should heat with tolerance."""

    def test_starts_below_threshold(self):
        """Heating starts when temperature < target - tolerance."""
        assert should_heat_with_tolerance(20.4, 21.0, 0.5, HVACAction.IDLE) is True

    def test_no_start_in_band_when_idle(self):
        """No start in [target-tol, target) when previously IDLE."""
        assert should_heat_with_tolerance(20.7, 21.0, 0.5, HVACAction.IDLE) is False

    def test_no_start_at_threshold_when_idle(self):
        """Exactly target - tolerance does not start heating."""
        assert should_heat_with_tolerance(20.5, 21.0, 0.5, HVACAction.IDLE) is False

    def test_continues_in_band_when_heating(self):
        """Continue heating in band when already HEATING."""
        assert should_heat_with_tolerance(20.7, 21.0, 0.5, HVACAction.HEATING) is True

    def test_stops_at_target(self):
        """Test Stops at target."""
        assert should_heat_with_tolerance(21.0, 21.0, 0.5, HVACAction.HEATING) is False

    def test_stops_above_target(self):
        """Test Stops above target."""
        assert should_heat_with_tolerance(21.3, 21.0, 0.5, HVACAction.HEATING) is False

    def test_negative_tolerance_clamped(self):
        """Negative tolerance is clamped to 0 → same as zero tolerance."""
        # With tol=0, heat_on_threshold = target = 21.0; cur=20.9 < 21.0 → True
        assert should_heat_with_tolerance(20.9, 21.0, -1.0, HVACAction.IDLE) is True

    def test_zero_tolerance(self):
        """Zero tolerance: heat_on == heat_off == target."""
        assert should_heat_with_tolerance(20.99, 21.0, 0.0, HVACAction.IDLE) is True
        assert should_heat_with_tolerance(21.0, 21.0, 0.0, HVACAction.IDLE) is False

    def test_none_previous_action(self):
        """None previous_action treated as non-HEATING → strict threshold."""
        assert should_heat_with_tolerance(20.4, 21.0, 0.5, None) is True
        assert should_heat_with_tolerance(20.7, 21.0, 0.5, None) is False


# ═══════════════════════════════════════════════════════════════════════════
# Group 2: should_cool_with_tolerance
# ═══════════════════════════════════════════════════════════════════════════


class TestShouldCoolWithTolerance:
    """Tests for should cool with tolerance."""

    def test_starts_at_the_upper_edge(self):
        """Cooling starts when temperature >= cool_target_temperature + tolerance."""
        assert should_cool_with_tolerance(24.5, 24.0, 0.5, False) is True

    def test_no_start_in_band_when_idle(self):
        """No start in [cool_target_temperature, cool_target_temperature+tol) when not yet cooling."""
        assert should_cool_with_tolerance(24.4, 24.0, 0.5, False) is False

    def test_continues_in_band_when_cooling(self):
        """Continue cooling inside the band when already cooling."""
        assert should_cool_with_tolerance(24.4, 24.0, 0.5, True) is True
        assert should_cool_with_tolerance(24.1, 24.0, 0.5, True) is True

    def test_holds_at_the_cooling_target(self):
        """The satisfied-side edge is the cooling target itself."""
        assert should_cool_with_tolerance(24.0, 24.0, 0.5, True) is True

    def test_stops_below_the_cooling_target(self):
        """Cooling ends once the room is below the cooling target."""
        assert should_cool_with_tolerance(23.9, 24.0, 0.5, True) is False

    def test_min_band_wider_than_tolerance_lowers_the_hold_edge(self):
        """A too-narrow band takes the missing width from below the target."""
        assert should_cool_with_tolerance(23.9, 24.0, 0.1, True, min_band=0.3) is True
        assert should_cool_with_tolerance(23.7, 24.0, 0.1, True, min_band=0.3) is False
        # min_band 0.5, tolerance 0.2 → hold edge at 24.0 - 0.3 = 23.7
        assert should_cool_with_tolerance(23.8, 24.0, 0.2, True, min_band=0.5) is True
        assert should_cool_with_tolerance(23.6, 24.0, 0.2, True, min_band=0.5) is False

    def test_min_band_leaves_the_switch_on_edge_alone(self):
        """The guard buys decision stability, not a colder room."""
        assert should_cool_with_tolerance(24.1, 24.0, 0.1, False, min_band=0.3) is True
        assert should_cool_with_tolerance(24.0, 24.0, 0.1, False, min_band=0.3) is False
        assert should_cool_with_tolerance(24.2, 24.0, 0.2, False, min_band=0.5) is True
        assert should_cool_with_tolerance(24.1, 24.0, 0.2, False, min_band=0.5) is False

    def test_min_band_narrower_than_tolerance_is_ignored(self):
        """A band the tolerance already fills keeps both edges untouched."""
        assert should_cool_with_tolerance(24.0, 24.0, 0.5, True, min_band=0.2) is True
        assert should_cool_with_tolerance(23.99, 24.0, 0.5, True, min_band=0.2) is False
        assert should_cool_with_tolerance(23.9, 24.0, 0.5, True, min_band=0.2) is False
        assert should_cool_with_tolerance(24.5, 24.0, 0.5, False, min_band=0.2) is True

    def test_negative_tolerance_clamped(self):
        """Negative tolerance is clamped to 0 → same as zero tolerance."""
        assert should_cool_with_tolerance(24.0, 24.0, -1.0, False) is True
        assert should_cool_with_tolerance(23.99, 24.0, -1.0, False) is False
        assert should_cool_with_tolerance(23.9, 24.0, -1.0, False) is False

    def test_negative_tolerance_clamped_before_the_min_band(self):
        """A clamped tolerance still leaves min_band its full width to give."""
        # tolerance clamped to 0, min_band 0.4 → hold edge at 24.0 - 0.4 = 23.6
        assert should_cool_with_tolerance(23.7, 24.0, -1.0, True, min_band=0.4) is True
        assert should_cool_with_tolerance(23.5, 24.0, -1.0, True, min_band=0.4) is False

    def test_zero_tolerance(self):
        """Zero tolerance: both edges collapse onto the cooling target."""
        assert should_cool_with_tolerance(24.0, 24.0, 0.0, False) is True
        assert should_cool_with_tolerance(23.99, 24.0, 0.0, False) is False
        assert should_cool_with_tolerance(23.99, 24.0, 0.0, True) is False

    def test_zero_tolerance_with_a_min_band(self):
        """A min_band alone is enough to keep a zero-tolerance decision stable."""
        assert should_cool_with_tolerance(23.9, 24.0, 0.0, True, min_band=0.2) is True
        assert should_cool_with_tolerance(23.9, 24.0, 0.0, False, min_band=0.2) is False


# ═══════════════════════════════════════════════════════════════════════════
# Group 3: compute_hvac_action
# ═══════════════════════════════════════════════════════════════════════════


class TestComputeHvacAction:
    """Tests for compute hvac action."""

    # --- early exits -------------------------------------------------------

    def test_none_temps_idle(self):
        """Test None temps idle."""
        r = compute_hvac_action(**_default_kwargs(room_temperature=None))
        assert r.action == HVACAction.IDLE

    def test_off_mode_returns_off(self):
        """Test Off mode returns off."""
        r = compute_hvac_action(**_default_kwargs(hvac_mode=HVACMode.OFF))
        assert r.action == HVACAction.OFF

    def test_bt_off_mode_returns_off(self):
        """Test Bt off mode returns off."""
        r = compute_hvac_action(**_default_kwargs(bt_hvac_mode=HVACMode.OFF))
        assert r.action == HVACAction.OFF

    def test_off_mode_reports_off_without_a_room_temperature(self):
        """A thermostat switched off reports off, room temperature known or not."""
        r = compute_hvac_action(
            **_default_kwargs(hvac_mode=HVACMode.OFF, room_temperature=None)
        )
        assert r.action == HVACAction.OFF
        assert r.tolerance_decision == HVACAction.OFF

    def test_window_open_returns_idle(self):
        """Test Window open returns idle."""
        r = compute_hvac_action(**_default_kwargs(window_open=True))
        assert r.action == HVACAction.IDLE

    # --- heating decision --------------------------------------------------

    def test_heating_below_threshold(self):
        """Test Heating below threshold."""
        r = compute_hvac_action(**_default_kwargs(room_temperature=20.4))
        assert r.action == HVACAction.HEATING

    def test_idle_in_band(self):
        """Test Idle in band."""
        r = compute_hvac_action(**_default_kwargs(room_temperature=20.7))
        assert r.action == HVACAction.IDLE

    def test_continues_heating_in_band(self):
        """Test Continues heating in band."""
        hyst = ToleranceHysteresis(last_action=HVACAction.HEATING)
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=20.7)
        )
        assert r.action == HVACAction.HEATING

    def test_stops_at_target(self):
        """Test Stops at target."""
        hyst = ToleranceHysteresis(last_action=HVACAction.HEATING)
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=21.0)
        )
        assert r.action == HVACAction.IDLE

    def test_mode_without_heating_neither_heats_nor_holds(self):
        """A mode that allows no heating stays idle and holds no band."""
        r = compute_hvac_action(
            **_default_kwargs(hvac_mode=HVACMode.COOL, room_temperature=18.0)
        )
        assert r.action == HVACAction.IDLE
        assert r.tolerance_decision == HVACAction.IDLE
        assert r.new_hold_active is False

    # --- cooling -----------------------------------------------------------

    def test_cooling_in_heat_cool(self):
        """Test Cooling in heat cool."""
        r = compute_hvac_action(
            **_default_kwargs(
                hvac_mode=HVACMode.HEAT_COOL,
                bt_hvac_mode=HVACMode.HEAT,
                room_temperature=27.0,
                cool_target_temperature=25.0,
                tolerance=0.5,
            )
        )
        assert r.action == HVACAction.COOLING

    def test_no_cooling_within_tolerance(self):
        """Test No cooling within tolerance."""
        r = compute_hvac_action(
            **_default_kwargs(
                hvac_mode=HVACMode.HEAT_COOL,
                bt_hvac_mode=HVACMode.HEAT,
                room_temperature=25.3,
                cool_target_temperature=25.0,
                tolerance=0.5,
            )
        )
        assert r.action != HVACAction.COOLING

    # --- idempotency -------------------------------------------------------

    def test_hysteresis_not_mutated(self):
        """Calling compute_hvac_action must NOT mutate the hysteresis input."""
        hyst = ToleranceHysteresis(last_action=HVACAction.HEATING, hold_active=True)
        compute_hvac_action(**_default_kwargs(hysteresis=hyst, room_temperature=21.0))
        assert hyst.last_action == HVACAction.HEATING
        assert hyst.hold_active is True

    def test_result_is_frozen(self):
        """Test Result is frozen."""
        r = compute_hvac_action(**_default_kwargs())
        with pytest.raises(AttributeError):
            setattr(r, "action", HVACAction.OFF)


# ═══════════════════════════════════════════════════════════════════════════
# Group 4: Hysteresis state transitions
# ═══════════════════════════════════════════════════════════════════════════


class TestHysteresisTransitions:
    """Tests for hysteresis transitions."""

    def test_hold_active_set_in_band(self):
        """Test Hold active set in band."""
        r = compute_hvac_action(**_default_kwargs(room_temperature=20.7))
        assert r.new_hold_active is True

    def test_hold_active_false_when_heating(self):
        """Test Hold active false when heating."""
        r = compute_hvac_action(**_default_kwargs(room_temperature=20.4))
        assert r.new_hold_active is False

    def test_hold_active_false_when_cooling(self):
        """Test Hold active false when cooling."""
        r = compute_hvac_action(
            **_default_kwargs(
                hvac_mode=HVACMode.HEAT_COOL,
                bt_hvac_mode=HVACMode.HEAT,
                room_temperature=27.0,
                cool_target_temperature=25.0,
            )
        )
        assert r.new_hold_active is False

    def test_100_dashboard_reads_no_drift(self):
        """Repeated reads with same hysteresis must produce identical results."""
        hyst = ToleranceHysteresis(last_action=HVACAction.IDLE)
        kwargs = _default_kwargs(hysteresis=hyst, room_temperature=20.7)
        first = compute_hvac_action(**kwargs)
        for _ in range(100):
            r = compute_hvac_action(**kwargs)
            assert r == first
        # Hysteresis unchanged
        assert hyst.last_action == HVACAction.IDLE
        assert hyst.hold_active is False

    def test_full_cycle_heat_stop_band_restart(self):
        """Full cycle: cold → heat → reach target → band → cold → restart."""
        hyst = ToleranceHysteresis()

        # 1) Cold start → HEATING
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=20.0)
        )
        assert r.action == HVACAction.HEATING
        hyst.last_action = r.new_last_action
        hyst.hold_active = r.new_hold_active

        # 2) In band, still heating (hysteresis)
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=20.7)
        )
        assert r.action == HVACAction.HEATING
        hyst.last_action = r.new_last_action
        hyst.hold_active = r.new_hold_active

        # 3) Reach target → IDLE
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=21.0)
        )
        assert r.action == HVACAction.IDLE
        hyst.last_action = r.new_last_action
        hyst.hold_active = r.new_hold_active

        # 4) Drop into band → still IDLE (hysteresis prevents restart)
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=20.7)
        )
        assert r.action == HVACAction.IDLE
        hyst.last_action = r.new_last_action
        hyst.hold_active = r.new_hold_active

        # 5) Drop below band → HEATING again
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, room_temperature=20.4)
        )
        assert r.action == HVACAction.HEATING

    def test_off_resets_hysteresis(self):
        """OFF mode should reset hysteresis to IDLE."""
        hyst = ToleranceHysteresis(last_action=HVACAction.HEATING, hold_active=True)
        r = compute_hvac_action(
            **_default_kwargs(hysteresis=hyst, hvac_mode=HVACMode.OFF)
        )
        assert r.new_last_action == HVACAction.IDLE
        assert r.new_hold_active is False


# ═══════════════════════════════════════════════════════════════════════════
# Group 5: parse_hvac_action
# ═══════════════════════════════════════════════════════════════════════════


class TestParseHvacAction:
    """Tests for parse hvac action."""

    @pytest.mark.parametrize("reported", ["heating", "HEATING", " heating "])
    def test_matches_regardless_of_case_and_whitespace(self, reported):
        """A reported action in another spelling still names the HVAC action."""
        assert parse_hvac_action(reported) is HVACAction.HEATING

    @pytest.mark.parametrize("reported", ["lock", "", None])
    def test_value_naming_no_action_yields_none(self, reported):
        """A value that names no HVAC action leaves the action unknown."""
        assert parse_hvac_action(reported) is None
