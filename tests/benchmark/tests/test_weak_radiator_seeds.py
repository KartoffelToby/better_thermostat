"""A radiator weaker than the model gives no loss, whatever the sensor noise draws.

The weak radiator run of ticket 08 draws one realisation of the sensor
noise. A rule for when the baseline or the heating shortfall learns passed
that one and gave a false `detected` in every other draw: after the valve
shuts, the observer's disturbance climbs for hours, and the heating steps
of the next morning read against what it learned. Each draw runs the
learning phase and a day after it.
"""

from __future__ import annotations

import pytest

from ..scenarios import realised
from .committed_cycles import committed_cycles
from .test_heating_reference_closed_loop import DAY_S, _weak_radiator_days


@pytest.mark.parametrize("seed", range(8))
def test_a_weak_radiator_gives_no_loss_in_any_draw(seed: int) -> None:
    """No `detected` in the learning phase and the 24 hours after it."""
    cycles = committed_cycles(realised(_weak_radiator_days(34 / 24), seed))
    learned_from = next(cycle.t_s for cycle in cycles if cycle.reference_learned)

    assert cycles[-1].t_s - learned_from >= DAY_S
    assert not any(cycle.loss_found for cycle in cycles)
