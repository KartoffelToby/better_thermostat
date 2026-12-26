"""Send-on-delta for valve openings, shared by the controllers.

Every new opening starts the valve motor, and a battery-powered TRV pays for
each start. A change of a percent or two moves the room by less than its
sensor resolves, so a controller keeps the opening it last sent until the new
one is far enough away. The error such a held change leaves keeps feeding the
controller's integral or observer, which carries it over the threshold if it
lasts.
"""

from __future__ import annotations

from typing import Final

# Smallest change of the opening worth a motor start, in percentage points.
MIN_WRITE_DELTA_PERCENT: Final = 3.0


def is_held_by_delta(
    opening: int, last_sent: int, max_opening: int, min_delta: float
) -> bool:
    """Return whether ``opening`` stays unsent because its change is small.

    The opening last sent is kept when the new one differs from it by at
    least one percent but less than ``min_delta``. A move to fully closed or
    to the maximum opening is sent whatever its size, and so is any opening
    after one above the maximum.
    """
    if last_sent > max_opening:
        return False
    if not 1 <= abs(opening - last_sent) < min_delta:
        return False
    return 0 < opening < max_opening
