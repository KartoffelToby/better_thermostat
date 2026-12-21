"""The PID numbers read and write state through the StateManager.

The numbers keep the gains set by hand on the TRV's loop entry and show
the gains in use from it; without a manager (startup failure) they fall
back to defaults and refuse writes instead of crashing.
"""

from unittest.mock import MagicMock

import pytest

from custom_components.better_thermostat.number import BetterThermostatPIDNumber
from custom_components.better_thermostat.utils.calibration.pid import (
    DEFAULT_PID_KD,
    DEFAULT_PID_KI,
    DEFAULT_PID_KP,
    PIDState,
    set_pid_gain,
)
from tests.factories import ThermostatStandIn

_KEY = "uid:climate.trv:t21.0"
_LOOP = "uid:climate.trv"


class _StateMgrStub:
    """Minimal stand-in for the StateManager's PID surface."""

    def __init__(self) -> None:
        self.pid: dict[str, PIDState] = {}
        self.dirty = False

    @property
    def state(self):
        return self

    def get_pid(self, key: str) -> PIDState:
        return self.pid.setdefault(key, PIDState())

    def set_pid(self, key: str, pid: PIDState) -> None:
        self.pid[key] = pid
        self.dirty = True

    def reset_pid_states(self, prefix: str) -> int:
        keys = [key for key in self.pid if key.startswith(prefix)]
        for key in keys:
            del self.pid[key]
        if keys:
            self.dirty = True
        return len(keys)

    def mark_dirty(self) -> None:
        self.dirty = True


def _make_bt() -> MagicMock:
    bt = ThermostatStandIn()
    bt.unique_id = "uid"
    bt.heat_target_temperature = 21.0
    bt.schedule_save_state = MagicMock()
    bt.state_mgr = _StateMgrStub()
    bt.state_loaded = True
    return bt


class TestPidNumber:
    """BetterThermostatPIDNumber reads and writes via the StateManager."""

    def _make(self, bt) -> BetterThermostatPIDNumber:
        number = BetterThermostatPIDNumber(bt, "climate.trv", "kp", False)
        number.async_write_ha_state = MagicMock()
        return number

    def test_reads_the_gain_set_by_hand(self):
        """A gain set by hand on the loop entry is exposed as the number value."""
        bt = _make_bt()
        bt.state_mgr.pid[_LOOP] = PIDState(pid_kp=123.0)
        assert self._make(bt).native_value == 123.0

    def test_missing_state_falls_back_to_default(self):
        """Without a stored state the default value is exposed."""
        bt = _make_bt()
        assert self._make(bt).native_value == DEFAULT_PID_KP

    def test_state_not_loaded_yet_falls_back_to_default(self):
        """Before the stored state is loaded the default value is exposed."""
        bt = _make_bt()
        bt.state_mgr.pid[_LOOP] = PIDState(pid_kp=123.0)
        bt.state_loaded = False
        assert self._make(bt).native_value == DEFAULT_PID_KP

    @pytest.mark.parametrize(
        ("gain", "default", "bounds"),
        [
            ("kp", DEFAULT_PID_KP, (0.0, 1000.0, 0.1)),
            ("ki", DEFAULT_PID_KI, (0.0, 100.0, 0.001)),
            ("kd", DEFAULT_PID_KD, (0.0, 10000.0, 1.0)),
        ],
    )
    def test_a_gain_not_set_shows_its_own_default(self, gain, default, bounds):
        """A state that holds other gains shows this one at its default.

        Each gain offers its own range and step: their scales differ by
        orders of magnitude.
        """
        bt = _make_bt()
        state = PIDState(pid_kp=7.0, pid_ki=7.0, pid_kd=7.0)
        set_pid_gain(state, gain, None)
        bt.state_mgr.pid[_LOOP] = state
        number = BetterThermostatPIDNumber(bt, "climate.trv", gain, False)

        assert number.native_value == default
        assert (
            number.native_min_value,
            number.native_max_value,
            number.native_step,
        ) == bounds

    @pytest.mark.asyncio
    async def test_set_writes_the_loop_entry_only(self):
        """Setting a gain writes the TRV's loop entry and nothing else.

        The TRV's bucket entries from an older release go; another TRV's
        entries stay.
        """
        bt = _make_bt()
        bt.state_mgr.pid[_KEY] = PIDState(pid_kp=1.0)
        bt.state_mgr.pid["uid:climate.other:t21.0"] = PIDState(pid_kp=2.0)
        number = self._make(bt)

        await number.async_set_native_value(55.0)

        assert bt.state_mgr.pid[_LOOP].pid_kp == 55.0
        assert _KEY not in bt.state_mgr.pid
        assert bt.state_mgr.pid["uid:climate.other:t21.0"].pid_kp == 2.0
        assert bt.state_mgr.dirty is True
        bt.schedule_save_state.assert_called_once()

    @pytest.mark.asyncio
    async def test_a_gain_set_by_hand_shows_at_every_target(self):
        """A gain set by hand holds at every target."""
        bt = _make_bt()
        number = self._make(bt)

        await number.async_set_native_value(150.0)
        for target in (19.0, 21.0, 23.0):
            bt.heat_target_temperature = target
            assert number.native_value == 150.0

    def test_after_an_upgrade_shows_the_gain_set_by_hand(self):
        """Before the first cycle the number resolves the stored buckets.

        A store without a loop entry holds the hand-set gain on a bucket
        whose auto-tuning flag is off; the bucket of the current target
        holds a gain auto-tuning learned, which does not show.
        """
        bt = _make_bt()
        bt.state_mgr.pid["uid:climate.trv:t19.0"] = PIDState(
            auto_tune=False, pid_kp=150.0, pid_last_time=900.0
        )
        bt.state_mgr.pid[_KEY] = PIDState(pid_kp=60.0, pid_last_time=950.0)

        assert self._make(bt).native_value == 150.0
        assert _LOOP not in bt.state_mgr.pid

    def test_after_an_upgrade_a_learned_gain_shows_the_default(self):
        """A gain auto-tuning learned does not show; the default does."""
        bt = _make_bt()
        bt.state_mgr.pid[_KEY] = PIDState(
            auto_tune=True, pid_kp=180.0, pid_last_time=950.0
        )

        assert self._make(bt).native_value == DEFAULT_PID_KP

    @pytest.mark.asyncio
    async def test_set_before_the_state_is_loaded_is_a_noop(self):
        """Setting before the load neither writes nor schedules a save."""
        bt = _make_bt()
        bt.state_loaded = False
        number = self._make(bt)

        await number.async_set_native_value(55.0)

        assert bt.state_mgr.pid == {}
        bt.schedule_save_state.assert_not_called()
