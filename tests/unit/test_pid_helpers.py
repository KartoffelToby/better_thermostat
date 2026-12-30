"""Tests for the shared PID-key helpers and the loop entry."""

from types import SimpleNamespace

import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils.calibration.pid import (
    DEFAULT_PID_KD,
    DEFAULT_PID_KI,
    DEFAULT_PID_KP,
    PIDParams,
    PIDState,
    pid_bucket_prefix,
    pid_cycle_params,
    pid_cycle_state,
    pid_gain_in_use,
    pid_loop_state,
    resolve_unique_id,
    settle_pid_cycle,
)


class TestResolveUniqueId:
    """resolve_unique_id keys state by the entity's unique id, else ``bt``."""

    def test_uses_the_unique_id(self):
        """An entity with a unique id keys its state under it."""
        assert resolve_unique_id(SimpleNamespace(unique_id="entry_1")) == "entry_1"

    @pytest.mark.parametrize("unique_id", [None, ""])
    def test_an_entity_without_a_unique_id_falls_back_to_bt(self, unique_id):
        """No unique id, or an empty one, keys state under ``bt``."""
        assert resolve_unique_id(SimpleNamespace(unique_id=unique_id)) == "bt"

    def test_a_thermostat_keys_by_its_config_entry(self):
        """The thermostat's unique id is the one its constructor received."""
        bt = BetterThermostat.__new__(BetterThermostat)
        bt._unique_id = "entry_1"
        assert resolve_unique_id(bt) == "entry_1"


_LOOP = "uid:climate.trv"


class TestLoopState:
    """pid_loop_state returns the TRV's loop entry, carried over if missing."""

    def test_returns_the_stored_entry(self):
        """A stored loop entry is returned as it is."""
        loop = PIDState(pid_integral=5.0)
        assert pid_loop_state({_LOOP: loop}, _LOOP) is loop

    def test_without_any_entry_starts_empty(self):
        """A TRV with nothing stored starts from a fresh state."""
        assert pid_loop_state({}, _LOOP) == PIDState()

    def test_continues_from_the_bucket_that_ran_last(self):
        """A store with bucket entries only continues from the latest one.

        Its integral and output carry over, so the first cycle does not
        restart the integrator; gains no one set by hand are dropped.
        """
        states = {
            f"{_LOOP}:t20.0": PIDState(pid_integral=10.0, pid_last_time=100.0),
            f"{_LOOP}:t21.0": PIDState(
                pid_integral=40.0, last_percent=55.0, pid_last_time=900.0, pid_kp=80.0
            ),
            "uid:climate.other:t21.0": PIDState(pid_integral=70.0, pid_last_time=1e6),
        }

        loop = pid_loop_state(states, _LOOP)

        assert loop.pid_integral == 40.0
        assert loop.last_percent == 55.0
        assert loop.pid_kp is None
        assert loop.auto_tune is False
        assert _LOOP not in states

    @pytest.mark.parametrize("flag", [True, None])
    def test_drops_the_gains_auto_tuning_learned(self, flag):
        """A bucket with auto-tuning on, or no flag, carries learned gains.

        They are dropped and the defaults apply; the integral carries over.
        """
        states = {
            f"{_LOOP}:t21.0": PIDState(
                auto_tune=flag,
                pid_kp=180.0,
                pid_ki=0.001,
                pid_kd=9000.0,
                pid_integral=12.0,
                pid_last_time=900.0,
            )
        }

        loop = pid_loop_state(states, _LOOP)

        assert (loop.pid_kp, loop.pid_ki, loop.pid_kd) == (None, None, None)
        assert loop.auto_tune is False
        assert loop.pid_integral == 12.0
        assert pid_gain_in_use(loop, "kp") == DEFAULT_PID_KP

    def test_carries_the_gains_set_by_hand_over(self):
        """A bucket whose auto-tuning flag is off holds gains set by hand.

        They become the gains of the loop entry. A bucket without the flag
        ran with the defaults and is not where they come from; the integral
        still continues from it.
        """
        states = {
            f"{_LOOP}:t21.0": PIDState(
                auto_tune=False,
                pid_kp=150.0,
                pid_ki=0.02,
                pid_kd=900.0,
                pid_last_time=900.0,
            ),
            f"{_LOOP}:t19.0": PIDState(
                pid_integral=33.0, pid_last_time=950.0, pid_kp=60.0
            ),
        }

        loop = pid_loop_state(states, _LOOP)

        assert (loop.pid_kp, loop.pid_ki, loop.pid_kd) == (150.0, 0.02, 900.0)
        assert loop.auto_tune is False
        assert loop.pid_integral == 33.0
        assert pid_gain_in_use(loop, "kp") == 150.0

    def test_continues_from_the_current_target_over_a_later_stamp(self):
        """The bucket of the current target is where the controller ran last.

        The stamps come from the monotonic clock, which a host reboot
        restarts: a bucket last run before a reboot can carry a larger
        stamp than the one the controller ran at afterwards.
        """
        states = {
            f"{_LOOP}:t19.0": PIDState(pid_integral=10.0, pid_last_time=900_000.0),
            f"{_LOOP}:t21.0": PIDState(pid_integral=40.0, pid_last_time=500.0),
        }

        loop = pid_loop_state(states, _LOOP, f"{_LOOP}:t21.0")

        assert loop.pid_integral == 40.0

    def test_takes_the_hand_set_gains_from_the_current_target(self):
        """The gains set by hand come from the current target too."""
        states = {
            f"{_LOOP}:t19.0": PIDState(
                auto_tune=False, pid_kp=90.0, pid_last_time=900_000.0
            ),
            f"{_LOOP}:t21.0": PIDState(
                auto_tune=False, pid_kp=150.0, pid_last_time=500.0
            ),
        }

        loop = pid_loop_state(states, _LOOP, f"{_LOOP}:t21.0")

        assert loop.pid_kp == 150.0

    def test_a_current_target_that_never_ran_falls_back_to_the_stamps(self):
        """A bucket without a cycle carries no state to continue from."""
        states = {
            f"{_LOOP}:t19.0": PIDState(pid_integral=10.0, pid_last_time=900.0),
            f"{_LOOP}:t21.0": PIDState(pid_kp=70.0),
        }

        loop = pid_loop_state(states, _LOOP, f"{_LOOP}:t21.0")

        assert loop.pid_integral == 10.0


class TestBucketPrefix:
    """pid_bucket_prefix names a TRV's bucket entries and no other TRV's."""

    def test_matches_the_buckets_of_the_trv_only(self):
        """The loop key itself and a TRV whose id extends it do not match."""
        prefix = pid_bucket_prefix(_LOOP)
        assert f"{_LOOP}:t21.0".startswith(prefix)
        assert not _LOOP.startswith(prefix)
        assert not "uid:climate.trv2:t21.0".startswith(prefix)


class TestGainsInUse:
    """The gain in use is the one set by hand, else the default."""

    def test_defaults_without_any_value(self):
        """Nothing stored: the defaults apply."""
        assert pid_gain_in_use(None, "kp") == DEFAULT_PID_KP
        assert pid_gain_in_use(PIDState(), "ki") == DEFAULT_PID_KI
        assert pid_gain_in_use(PIDState(), "kd") == DEFAULT_PID_KD

    def test_a_gain_set_by_hand_applies(self):
        """A gain set by hand, zero included, replaces the default."""
        loop = PIDState(pid_kp=150.0, pid_kd=0.0)
        assert pid_gain_in_use(loop, "kp") == 150.0
        assert pid_gain_in_use(loop, "kd") == 0.0
        assert pid_gain_in_use(loop, "ki") == DEFAULT_PID_KI

    def test_the_cycle_runs_with_the_gains_in_use(self):
        """pid_cycle_params carries the gains in use."""
        params = pid_cycle_params(PIDState(pid_kp=150.0))
        assert (params.kp, params.ki, params.kd) == (
            150.0,
            DEFAULT_PID_KI,
            DEFAULT_PID_KD,
        )


class TestCycleSplit:
    """A cycle runs on the loop entry and settles back into it."""

    def test_the_cycle_state_carries_the_gains_in_use(self):
        """The cycle state holds the gains it runs with; the loop is untouched."""
        loop = PIDState(pid_integral=20.0, pid_kp=150.0)
        params = pid_cycle_params(loop)

        cycle = pid_cycle_state(loop, params)

        assert (cycle.pid_kp, cycle.pid_ki, cycle.pid_kd) == (
            150.0,
            DEFAULT_PID_KI,
            DEFAULT_PID_KD,
        )
        assert cycle.pid_integral == 20.0
        assert loop.pid_ki is None

    def test_settling_keeps_the_gains_set_by_hand(self):
        """The loop entry takes what the cycle moved and keeps its own gains.

        A gain the cycle ran with at its default stays unset, so a later
        change of the default reaches the TRV.
        """
        loop = PIDState(pid_integral=20.0, pid_kp=150.0, auto_tune=True)
        cycle = pid_cycle_state(loop, PIDParams(kp=150.0))
        cycle.pid_integral = 25.0
        cycle.last_percent = 40.0

        new_loop = settle_pid_cycle(loop, cycle)

        assert new_loop.pid_kp == 150.0
        assert new_loop.pid_ki is None
        assert new_loop.pid_kd is None
        assert new_loop.pid_integral == 25.0
        assert new_loop.last_percent == 40.0
        assert new_loop.auto_tune is False
