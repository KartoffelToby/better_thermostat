"""What the config flow detects on one TRV, as a value a setup rule reads."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class TrvFacts:
    """The detected facts of one TRV.

    ``offset_write`` and ``valve_write`` are the channels a calibration can
    write after the model quirks are applied. ``valve_only`` is a TRV whose
    valve is its sole actuator. ``bound_sensor`` is a TRV that regulates on a
    sensor bound to it. ``external_offset`` is a Spirit/ZWA021 whose offset
    already selects its external sensor. ``homematic`` is a TRV of a
    HomematicIP integration. ``offers_off_mode`` is a TRV that offers the off
    mode. ``heats_only_in_auto`` is a TRV that offers AUTO but neither HEAT
    nor HEAT_COOL, so AUTO is its heating mode. A TRV nothing was detected on has every fact ``False``.
    """

    offset_write: bool = False
    valve_write: bool = False
    valve_only: bool = False
    bound_sensor: bool = False
    external_offset: bool = False
    homematic: bool = False
    offers_off_mode: bool = False
    heats_only_in_auto: bool = False
