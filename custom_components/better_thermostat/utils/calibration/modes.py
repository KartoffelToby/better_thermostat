"""The calibration choices a TRV is configured with."""

from __future__ import annotations

from enum import StrEnum


class CalibrationOutput(StrEnum):
    """What BT writes to a TRV to calibrate it: setpoint, offset, both or valve."""

    TARGET_TEMP_BASED = "target_temp_based"
    LOCAL_BASED = "local_calibration_based"
    HYBRID = "hybrid"
    DIRECT_VALVE_BASED = "direct_valve_based"


class CalibrationMode(StrEnum):
    """The algorithm that computes the calibration."""

    DEFAULT = "default"
    AGGRESSIVE_CALIBRATION = "fix_calibration"
    HEATING_POWER_CALIBRATION = "heating_power_calibration"
    NO_CALIBRATION = "no_calibration"
    MPC_CALIBRATION = "mpc_calibration"
    MPC_V2_CALIBRATION = "mpc_v2_calibration"
    TPI_CALIBRATION = "tpi_calibration"
    PID_CALIBRATION = "pid_calibration"
