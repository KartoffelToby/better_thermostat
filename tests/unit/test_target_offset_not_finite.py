"""A target offset that is no finite number shifts no target."""

from types import SimpleNamespace

import pytest

from custom_components.better_thermostat.utils.helpers import target_offset_of


@pytest.mark.parametrize("target_offset", [float("nan"), float("inf"), None, "1.0"])
def test_a_value_that_is_no_finite_number_counts_as_zero(target_offset) -> None:
    """The regulation target stays the heating target."""
    assert target_offset_of(SimpleNamespace(target_offset=target_offset)) == 0.0
