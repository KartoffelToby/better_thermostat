"""Split one calibration correction across the offset and the setpoint.

Hybrid calibration writes the local temperature offset for as much of the
correction as the TRV's range can hold, and moves only the remainder onto
the target temperature. The two pieces are one correction: the setpoint
shift is the part of the offset the range did not take, so the offset is
never counted again, and a reading that jitters across the limit does not
flip the offset on and off.

The module decides and holds nothing. The caller passes the offset it
would write if the range were unlimited, the offset it wrote last time,
and the TRV's ranges.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

# A setpoint this close to a bound still fits. The read-back grid of a
# Home Assistant number is 0.01, and a difference inside that is the bound.
_SETPOINT_LIMIT_TOLERANCE = 0.01

# How close a previously written offset still sits on the limit it held.
_LIMIT_MATCH_TOLERANCE = 1e-6


@dataclass(frozen=True)
class HybridCompensation:
    """The offset and the setpoint that together apply one correction.

    Attributes
    ----------
    calibration_offset : float
        The offset in Kelvin to write, inside the TRV's range and on its
        step when the range itself cut the correction back.
    setpoint : float
        The target temperature in °C to write. It is the room target when
        the offset holds the whole correction.
    residual : float
        The part of the unlimited offset, in Kelvin, that the range did not
        hold. The setpoint is the room target minus this residual.
    calibration_offset_limit : float | None
        The limit of the offset range the offset sits on, or ``None`` when
        the offset is inside the range.
    setpoint_limit : float | None
        The target-temperature bound the setpoint lies past, or ``None``
        when the setpoint fits in the TRV's target range. Set only when a
        residual remains: a room target that is itself past the range is
        not a hybrid overflow.
    """

    calibration_offset: float
    setpoint: float
    residual: float
    calibration_offset_limit: float | None
    setpoint_limit: float | None


def _finite(value: float | None) -> float | None:
    """Return ``value`` when it is a finite number, else ``None``."""
    if value is None or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _ordered_bounds(lower: float, upper: float) -> tuple[float, float]:
    """Return ``lower, upper`` with the smaller one first."""
    if lower <= upper:
        return lower, upper
    return upper, lower


def _step_size(step: float) -> float:
    """Return ``step`` when it is a positive finite number, else ``0``."""
    if math.isfinite(step) and step > 0:
        return step
    return 0.0


def _on_step_inside(bound: float, step: float, *, low: bool) -> float:
    """Return the step inside the range nearest to ``bound``.

    A bound that already lies on the step is that step. A bound between
    two steps yields the step that is still inside the range, so the
    command never asks for an offset the range refuses.
    """
    if step <= 0:
        return bound
    if low:
        return math.ceil(bound / step - 1e-9) * step
    return math.floor(bound / step + 1e-9) * step


def _clamp_calibration_offset(
    calibration_offset: float, lower: float, upper: float, step: float
) -> float:
    """Hold ``calibration_offset`` inside ``[lower, upper]``.

    A value the range already contains is returned unchanged, on whatever
    step the caller rounded it to. A value past a bound is brought to the
    step of that bound that the range still contains.
    """
    lower, upper = _ordered_bounds(lower, upper)
    if calibration_offset < lower:
        snapped = _on_step_inside(lower, step, low=True)
    elif calibration_offset > upper:
        snapped = _on_step_inside(upper, step, low=False)
    else:
        return calibration_offset
    # A range narrower than one step can hold no point of the step grid.
    # The snapped value would then sit outside the range, so the applied
    # offset stays on the bound the range does contain.
    return min(max(snapped, lower), upper)


def _limit_held(
    calibration_offset: float, low_command: float, high_command: float
) -> float | None:
    """Return the commanded limit ``calibration_offset`` sits on, if either."""
    if abs(calibration_offset - low_command) <= _LIMIT_MATCH_TOLERANCE:
        return low_command
    if abs(calibration_offset - high_command) <= _LIMIT_MATCH_TOLERANCE:
        return high_command
    return None


def _holds_saturation(
    unlimited_calibration_offset: float, limit: float, step: float, *, low: bool
) -> bool:
    """Whether a saturated offset stays saturated for this correction.

    The offset stays at the limit until the correction is more than one
    step back inside the range. A reading that jitters across the limit
    then moves the setpoint by that jitter and leaves the offset where it
    is, which is the same correction either way.
    """
    if low:
        return unlimited_calibration_offset <= limit + step + 1e-9
    return unlimited_calibration_offset >= limit - step - 1e-9


def _setpoint_past_range(
    setpoint: float, min_setpoint: float | None, max_setpoint: float | None
) -> float | None:
    """Return the target bound ``setpoint`` lies past, or ``None``."""
    low = _finite(min_setpoint)
    high = _finite(max_setpoint)
    if low is not None and high is not None and low > high:
        low, high = high, low
    if low is not None and setpoint < low - _SETPOINT_LIMIT_TOLERANCE:
        return low
    if high is not None and setpoint > high + _SETPOINT_LIMIT_TOLERANCE:
        return high
    return None


def split_hybrid_compensation(
    *,
    unlimited_calibration_offset: float,
    heat_target_temperature: float,
    min_calibration_offset: float,
    max_calibration_offset: float,
    calibration_offset_step: float,
    previous_calibration_offset: float | None = None,
    min_setpoint: float | None = None,
    max_setpoint: float | None = None,
) -> HybridCompensation:
    """Split one unlimited offset into a range-limited offset and a setpoint.

    The setpoint is the room target minus whatever part of
    ``unlimited_calibration_offset`` the range does not hold. Applying the
    limited offset and that setpoint corrects the same amount as writing the
    unlimited offset with the room target unchanged, which is what offset
    calibration would do if the range allowed it.

    When the previous offset already sits on a limit, it stays there until
    the unlimited offset is more than one step back inside the range. The
    residual, and therefore the setpoint, still follows the unlimited offset
    on every call, so holding the limit does not count the offset twice.

    Parameters
    ----------
    unlimited_calibration_offset : float
        The offset in Kelvin offset calibration would write if the range
        were unlimited, already in Better Thermostat's convention and
        already rounded to the TRV's step.
    heat_target_temperature : float
        The room's heating target in °C.
    min_calibration_offset : float
        The lowest offset the TRV accepts, in Kelvin.
    max_calibration_offset : float
        The highest offset the TRV accepts, in Kelvin.
    calibration_offset_step : float
        The TRV's offset step in Kelvin. A step that is not a positive
        finite number does not move a clamped offset onto a grid.
    previous_calibration_offset : float | None
        The offset in Kelvin written last time, ``None`` before the first
        write. Saturation holds only from an offset that sits on a limit.
    min_setpoint : float | None
        The lowest target temperature the TRV accepts, in °C.
    max_setpoint : float | None
        The highest target temperature the TRV accepts, in °C.

    Returns
    -------
    HybridCompensation
        The offset to write, the setpoint to write, and whether either one
        sits past the range that can hold it.
    """
    step = _step_size(calibration_offset_step)
    lower = _finite(min_calibration_offset)
    upper = _finite(max_calibration_offset)
    if lower is None or upper is None:
        applied = unlimited_calibration_offset
        low_command = applied
        high_command = applied
    else:
        lower, upper = _ordered_bounds(lower, upper)
        low_command = _clamp_calibration_offset(lower - 1.0, lower, upper, step)
        high_command = _clamp_calibration_offset(upper + 1.0, lower, upper, step)
        applied = _clamp_calibration_offset(
            unlimited_calibration_offset, lower, upper, step
        )
        previous = _finite(previous_calibration_offset)
        if previous is not None:
            held = _limit_held(previous, low_command, high_command)
            if held is not None and _holds_saturation(
                unlimited_calibration_offset, held, step, low=held == low_command
            ):
                applied = held

    residual = unlimited_calibration_offset - applied
    setpoint = heat_target_temperature - residual
    calibration_offset_limit = None
    if lower is not None and upper is not None:
        calibration_offset_limit = _limit_held(applied, low_command, high_command)
    setpoint_limit = None
    if abs(residual) > _SETPOINT_LIMIT_TOLERANCE:
        setpoint_limit = _setpoint_past_range(setpoint, min_setpoint, max_setpoint)
    return HybridCompensation(
        calibration_offset=applied,
        setpoint=setpoint,
        residual=residual,
        calibration_offset_limit=calibration_offset_limit,
        setpoint_limit=setpoint_limit,
    )
