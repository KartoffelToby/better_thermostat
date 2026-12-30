"""Every ecosystem adapter module, typed as the adapter it has to be.

Production loads an adapter lazily through :func:`.delegate.load_adapter`,
which keeps the imports off the event loop and checks only that each
member is present. Binding every adapter module to :class:`.TrvAdapter`
here lets the type checker hold each module's signatures against the
protocol, so an adapter that drifts from it fails the type check rather
than a call on a live device. Nothing in production imports this module.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from . import deconz, esphome, generic, mqtt, ramses_cc, shelly, tado, zha, zwave_js
from .types import OffsetOnClimateAdapter, TrvAdapter

ECOSYSTEM_ADAPTERS: Final[Mapping[str, TrvAdapter]] = {
    "deconz": deconz,
    "esphome": esphome,
    "generic": generic,
    "mqtt": mqtt,
    "ramses_cc": ramses_cc,
    "shelly": shelly,
    "tado": tado,
    "zha": zha,
    "zwave_js": zwave_js,
}

OFFSET_ON_CLIMATE_ADAPTERS: Final[Mapping[str, OffsetOnClimateAdapter]] = {
    "deconz": deconz,
    "tado": tado,
}
