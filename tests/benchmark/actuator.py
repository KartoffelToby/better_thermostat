"""TRV actuator model with four valve-flow profiles.

EQUAL_PERCENTAGE is the most realistic of the four for typical TRV
hardware: a given fractional change in commanded valve position
produces the same fractional change in delivered flow, which gives
the controller a roughly constant loop gain across the operating
range. See DESIGN.md §8 (actuator modelling; Karlsson 1980).

flow = (percent/100)^alpha       (alpha ≈ 3 for typical residential TRVs)

QUADRATIC is a fixed curve, ``flow = (percent/100)^2`` — the alpha=2
special case of the power law, kept as a mild-curvature step between
LINEAR and EQUAL_PERCENTAGE. It ignores ``equal_percentage_exponent``.

LINEAR is the simplest reference profile and the default.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
import math


class ActuatorProfile(StrEnum):
    """Valve flow profile family."""

    LINEAR = "linear"
    THRESHOLD = "threshold"
    QUADRATIC = "quadratic"
    EQUAL_PERCENTAGE = "equal_percentage"
    QUICK_OPENING = "quick_opening"


@dataclass
class ActuatorParams:
    """Parameters describing actuator behaviour."""

    profile: ActuatorProfile = ActuatorProfile.LINEAR
    dead_zone_percent: float = 0.0
    hysteresis_percent: float = 0.0
    quantize_percent: float = 0.0  # 0 = continuous, e.g. 1.0 = integer percent
    # Exponent for equal-percentage profile; ignored by other profiles.
    # Typical values for residential TRVs: 2.5 - 4.0.
    equal_percentage_exponent: float = 3.0
    # Exponent n of the quick-opening profile, flow = 1 - (1 - x)^n;
    # ignored by other profiles. A thermostatic radiator valve passes most
    # of its flow in the first fifth of its lift: Oventrop's type A insert
    # gives 37 / 54 / 70 % of kvs at 0.22 / 0.33 / 0.44 mm (1 / 1.5 / 2 K
    # on a 0.22 mm/K head) of a 2 mm stroke, which n = 4 to 5 fits.
    quick_opening_exponent: float = 4.0
    # Generic deadband: commands strictly below this percent produce zero
    # flow regardless of the profile. Distinct from ``dead_zone_percent``,
    # which only applies inside the THRESHOLD profile.
    deadband_percent: float = 0.0

    def __post_init__(self) -> None:
        """Reject non-physical actuator parameters.

        Raises
        ------
        ValueError
            If a parameter is not finite, a percent-domain field is
            outside [0, 100], the threshold profile's dead zone reaches
            100 (no command would then give a flow between none and full),
            or the equal-percentage exponent is < 1.
        """
        for name in (
            "dead_zone_percent",
            "hysteresis_percent",
            "quantize_percent",
            "equal_percentage_exponent",
            "quick_opening_exponent",
            "deadband_percent",
        ):
            value = getattr(self, name)
            if not math.isfinite(value):
                raise ValueError(f"ActuatorParams {name} must be finite, got {value}")
        for name in (
            "dead_zone_percent",
            "hysteresis_percent",
            "quantize_percent",
            "deadband_percent",
        ):
            value = getattr(self, name)
            if not (0.0 <= value <= 100.0):
                raise ValueError(
                    f"ActuatorParams {name} must be in [0, 100], got {value}"
                )
        if (
            self.profile == ActuatorProfile.THRESHOLD
            and self.dead_zone_percent >= 100.0
        ):
            raise ValueError(
                "ActuatorParams dead_zone_percent must be below 100, got "
                f"{self.dead_zone_percent}"
            )
        if self.equal_percentage_exponent < 1.0:
            raise ValueError(
                "ActuatorParams equal_percentage_exponent must be >= 1, got "
                f"{self.equal_percentage_exponent}"
            )
        if self.quick_opening_exponent < 1.0:
            raise ValueError(
                "ActuatorParams quick_opening_exponent must be >= 1, got "
                f"{self.quick_opening_exponent}"
            )


class Actuator:
    """Maps a commanded valve percent to an effective flow in [0, 1]."""

    def __init__(self, params: ActuatorParams) -> None:
        self.params = params
        self._last_applied_percent: float = 0.0

    @property
    def applied_percent(self) -> float:
        """Return the position the valve last took, in percent."""
        return self._last_applied_percent

    def command_for_flow(self, flow: float) -> float:
        """Return the command percent whose profile gives ``flow`` in [0, 1].

        The inverse of the flow profile alone: quantisation, deadband and
        hysteresis act on the command afterwards, as in :meth:`apply`.
        """
        p = self.params
        flow = max(0.0, min(1.0, flow))
        if p.profile == ActuatorProfile.THRESHOLD:
            if flow == 0.0:
                return 0.0
            return p.dead_zone_percent + flow * (100.0 - p.dead_zone_percent)
        if p.profile == ActuatorProfile.QUADRATIC:
            return 100.0 * flow**0.5
        if p.profile == ActuatorProfile.EQUAL_PERCENTAGE:
            return 100.0 * flow ** (1.0 / p.equal_percentage_exponent)
        if p.profile == ActuatorProfile.QUICK_OPENING:
            if flow >= 1.0:
                return 100.0
            # expm1/log1p keep a steep curve from cancelling to zero.
            return -100.0 * math.expm1(math.log1p(-flow) / p.quick_opening_exponent)
        return 100.0 * flow

    def apply(self, command_percent: float) -> float:
        """Translate a commanded percent into an effective flow in [0, 1]."""
        percent, flow = self._resolve(command_percent)
        self._last_applied_percent = percent
        return flow

    def flow_for(self, command_percent: float) -> float:
        """Return the flow :meth:`apply` would give ``command_percent``, moving nothing."""
        return self._resolve(command_percent)[1]

    def hold(self, command_percent: float) -> float:
        """Place the valve where a long time at ``command_percent`` has left it.

        Hysteresis does not keep it from getting there, as it would on a
        single :meth:`apply` from where it stands. Returns its flow.
        """
        percent, flow = self._resolve(command_percent, hysteresis=False)
        self._last_applied_percent = percent
        return flow

    def _resolve(
        self, command_percent: float, hysteresis: bool = True
    ) -> tuple[float, float]:
        """Return the position the valve takes for a command, and its flow."""
        p = self.params
        percent = max(0.0, min(100.0, command_percent))

        # A close command drives the valve onto its seat, so hysteresis
        # holds intermediate positions only: a valve at 5 % commanded to
        # 0 % closes. The drive loop relies on this to close the valve
        # while a window is open.
        if hysteresis and p.hysteresis_percent > 0.0 and percent > 0.0:
            if abs(percent - self._last_applied_percent) < p.hysteresis_percent:
                percent = self._last_applied_percent

        if p.quantize_percent > 0.0:
            percent = round(percent / p.quantize_percent) * p.quantize_percent
            percent = max(0.0, min(100.0, percent))

        if p.deadband_percent > 0.0 and percent < p.deadband_percent:
            return percent, 0.0

        if p.profile == ActuatorProfile.THRESHOLD:
            if percent < p.dead_zone_percent:
                flow = 0.0
            else:
                span = 100.0 - p.dead_zone_percent
                flow = (percent - p.dead_zone_percent) / span if span > 0.0 else 1.0
        elif p.profile == ActuatorProfile.QUADRATIC:
            # Fixed quadratic curve (power law with alpha = 2).
            flow = (percent / 100.0) ** 2
        elif p.profile == ActuatorProfile.EQUAL_PERCENTAGE:
            # Realistic TRV characteristic: equal-percentage curve
            # (modified power-law approximation, exponent >= 1 enforced
            # at construction).
            flow = (percent / 100.0) ** p.equal_percentage_exponent
        elif p.profile == ActuatorProfile.QUICK_OPENING:
            opening = percent / 100.0
            flow = (
                1.0
                if opening >= 1.0
                else -math.expm1(p.quick_opening_exponent * math.log1p(-opening))
            )
        else:  # LINEAR
            flow = percent / 100.0

        return percent, max(0.0, min(1.0, flow))


def least_opening(actuator: Actuator) -> tuple[float, float]:
    """Return the least command a valve with a deadband opens at, and its flow.

    The command is the deadband, raised to the first position quantisation
    keeps at or above it and, on a threshold valve, above the dead zone
    that passes no water; ``(0, 0)`` without a deadband.
    """
    params = actuator.params
    deadband = params.deadband_percent
    if deadband <= 0.0:
        return 0.0, 0.0
    command = deadband
    if params.quantize_percent > 0.0:
        step = params.quantize_percent
        shut_through = (
            params.dead_zone_percent
            if params.profile == ActuatorProfile.THRESHOLD
            else -math.inf
        )
        position = math.ceil(deadband / step - 1e-9)
        command = min(100.0, position * step)
        # Floating-point rounding can leave the product a hair below the
        # deadband, where the valve stays shut: take the next position.
        while (command < deadband or command <= shut_through) and command < 100.0:
            position += 1
            command = min(100.0, position * step)
    valve = Actuator(replace(params, hysteresis_percent=0.0))
    return command, valve.flow_for(command)
