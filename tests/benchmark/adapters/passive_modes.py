"""BT's offset-family calibration modes — passive (no smart controller).

These three modes do not run an inner controller (no MPC, PID, TPI or
heating-power learner). They configure the TRV's own sensor-offset and
then let the TRV's internal P-loop close the loop.

In production:

* **DEFAULT** — BT pushes ``bt_target`` to the TRV unchanged and sends a
  calibration offset of ``(external - trv_internal)``. The TRV's
  internal regulator then effectively tracks the external sensor:
  ``valve = p_gain · (bt_target - external)``.
* **AGGRESSIVE_CALIBRATION** (UI: *Fix Calibration*) — same as DEFAULT
  plus a −2.5 K bias on the offset while heating, so the TRV thinks
  it's 2.5 K colder than it is and opens the valve more aggressively.
* **NO_CALIBRATION** — BT pushes only ``bt_target``, no offset. The
  TRV's regulator tracks **its own internal sensor**, not the external
  one: ``valve = p_gain · (bt_target - trv_internal_temp)``. Performs
  badly whenever the TRV's body temperature diverges from the room
  (radiator backsplash, sensor offsets, multi-TRV rooms).

The benchmark models these directly as P-controllers without an
``IndirectTrvAdapter`` wrapper because the *adapter itself* already
encodes the TRV-side P-loop that these modes rely on. Wrapping would
double-apply the regulator.

The default ``p_gain = 30 %/K`` matches the Tado/Sonoff family preset
in :mod:`adapters.indirect_trv`. Override via the ``p_gain`` constructor
argument to model softer (Tuya, Bosch) hardware.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .base import BenchmarkContext, BenchmarkOutput, ControllerFamily, RadioChannel
from .trv_motor import MOTOR_DEADBAND_PERCENT, TrvMotor

# Production constants from ``utils/calibration.py``.
_AGGRESSIVE_BOOST_K: float = 2.5

# Representative TRV-internal P-gain (mirrors ``TADO_PARAMS.internal_p_gain``).
_DEFAULT_TRV_P_GAIN: float = 30.0


@dataclass
class PassiveModeParams:
    """Parameters shared across the offset-family adapters."""

    p_gain: float = _DEFAULT_TRV_P_GAIN
    clamp_min_percent: float = 0.0
    clamp_max_percent: float = 100.0
    # How far the opening the TRV's loop wants must move before its motor
    # starts, in percent (``trv_motor.TrvMotor``); the value every indirect
    # TRV family shares.
    motor_deadband_percent: float = MOTOR_DEADBAND_PERCENT


class _SelfRegulatingTrv:
    """The TRV's loop and motor that every offset mode ends in.

    BT writes these modes' calibration offset and target, not the valve;
    the benchmark models the TRV's resulting loop, not the offset writes,
    so their radio commands go unrecorded (``radio_channel``).
    """

    family: ControllerFamily = "valve"
    radio_channel: RadioChannel = "offset"

    def __init__(self, params: PassiveModeParams | None = None) -> None:
        self._params = params if params is not None else PassiveModeParams()
        self._motor = TrvMotor(self._params.motor_deadband_percent)

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        """Take where the valve stands from ``prior``, or forget it."""
        self._motor.restore(prior)

    def export_state(self) -> dict[str, Any]:
        """Return where the valve stands; the loop itself keeps no state."""
        return self._motor.export_state()

    def _output(
        self, ctx: BenchmarkContext, wanted_percent: float, diagnostics: dict[str, Any]
    ) -> BenchmarkOutput:
        """Return the opening the motor holds for ``wanted_percent``.

        An open window switches the TRV off, which closes the valve.
        """
        wanted = 0.0 if ctx.window_open else wanted_percent
        return BenchmarkOutput(
            valve_percent=self._motor.drive(wanted, ctx.last_valve_percent),
            diagnostics=diagnostics,
        )


def _proportional(error_K: float, params: PassiveModeParams) -> float:
    """Clamp ``p_gain · error_K`` to the saturation band."""
    return max(
        params.clamp_min_percent, min(params.clamp_max_percent, params.p_gain * error_K)
    )


class DefaultCalibrationAdapter(_SelfRegulatingTrv):
    """``CalibrationMode.DEFAULT`` — TRV tracks external sensor via offset calibration."""

    name: str = "default"

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Output ``p_gain · (target - external)`` clamped to [0, 100] %."""
        error_K = ctx.target_temperature - ctx.room_temperature
        valve = _proportional(error_K, self._params)
        return self._output(
            ctx, valve, {"error_K": round(error_K, 3), "p_gain": self._params.p_gain}
        )


class AggressiveCalibrationAdapter(_SelfRegulatingTrv):
    """``CalibrationMode.AGGRESSIVE_CALIBRATION`` — DEFAULT + −2.5 K boost while heating.

    The boost adds ``p_gain · 2.5`` to the proportional valve command on
    every step where the room is below the target (positive error),
    mirroring production's downward offset bias while heating. It is not
    latched — it tracks the error sign step by step.
    """

    name: str = "aggressive"

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Add ``p_gain · 2.5`` to the proportional output while heating."""
        error_K = ctx.target_temperature - ctx.room_temperature
        # The boost is active whenever BT considers itself "heating" — we
        # use ``error_K > 0`` (room below target) as the proxy for the
        # production ``HVACAction.HEATING`` trigger.
        boost = self._params.p_gain * _AGGRESSIVE_BOOST_K if error_K > 0.0 else 0.0
        raw_percent = self._params.p_gain * error_K + boost
        valve = max(
            self._params.clamp_min_percent,
            min(self._params.clamp_max_percent, raw_percent),
        )
        return self._output(
            ctx, valve, {"error_K": round(error_K, 3), "boost_pct": round(boost, 2)}
        )


class NoCalibrationAdapter(_SelfRegulatingTrv):
    """``CalibrationMode.NO_CALIBRATION`` — TRV tracks its own internal sensor.

    BT pushes ``bt_target`` straight through with no offset. The TRV's
    P-loop closes against ``trv_temperature`` (the TRV's own sensor on the
    radiator), not against the room sensor — so the controller's error
    reference reads warm while the radiator heats.
    """

    name: str = "no_calibration"

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Output ``p_gain · (target - trv_internal)``, clamped."""
        # The TRV regulates on its internal measurement, before it rounds
        # its report. Fall back to the external sensor only when the
        # scenario lacks a TRV temperature (sensorless plant variants).
        trv_T = next(
            (
                v
                for v in (ctx.trv_internal_temperature, ctx.trv_temperature)
                if v is not None
            ),
            ctx.room_temperature,
        )
        error_K = ctx.target_temperature - trv_T
        valve = _proportional(error_K, self._params)
        return self._output(
            ctx,
            valve,
            {"error_K": round(error_K, 3), "trv_temperature_used": round(trv_T, 3)},
        )
