"""The MPC v2 calibration tells the tracker how far it opened the valves.

The source flags read the room only while the radiator is at rest, and the
radiator rests once the commanded group valve opening has stayed at 0 %.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from custom_components.better_thermostat.calibration import _compute_mpc_v2_balance
from tests.unit.mpc_v2.test_dispatch import (
    _debug_number,
    _make_bt,
    _make_trv,
    _published_balance,
)


def test_each_observer_step_carries_the_commanded_group_opening() -> None:
    """The tracker gets the opening the calibration publishes for the group."""
    trv = _make_trv("climate.single", current_temperature=19.0, supports_valve=True)
    bt = _make_bt(real_trvs={"climate.single": trv})
    record = MagicMock()
    bt.anomaly_evidence.record_mpc_v2_diagnostics = record

    _compute_mpc_v2_balance(bt, "climate.single")

    group_valve_percent = _debug_number(
        _published_balance(bt.real_trvs["climate.single"]), "group_valve_pct"
    )
    assert group_valve_percent > 0.0
    assert record.call_args.kwargs["commanded_valve_percent"] == group_valve_percent
