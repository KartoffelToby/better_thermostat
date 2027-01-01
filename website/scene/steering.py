"""Calculate how a room gets warm, with the valve alone and with Better Thermostat.

Run it from the root of the repository:

    uv run python website/scene/steering.py

It uses the simulator of ``tests/benchmark`` with the controller that the
integration ships, in the median of the rooms measured in real homes. The home
page draws the two curves, and ``shots.py`` opens the valve as far as the
controller did.
"""

from collections.abc import Sequence
from dataclasses import replace
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parents[2]))

from tests.benchmark import schedules
from tests.benchmark.runner import (
    ADAPTER_FACTORIES,
    PLANT_PROFILES,
    run_scenario_with_series,
)
from tests.benchmark.scenarios import S14_NIGHTLY_SETBACK

FRAMES = 109
"""As many as the film has for each shot, see ``timeline.ts``."""

HOURS = 12
BEFORE = 30 * 60.0
"""The seconds before somebody asks for more warmth."""

COLD, COMFORTABLE, OUTDOORS = 18.0, 21.0, 5.0
FILE = Path(__file__).parents[1] / "src/story/steering.json"

morning = replace(
    S14_NIGHTLY_SETBACK,
    name="home_page_morning",
    description=f"{COLD} to {COMFORTABLE} °C on a mild winter day",
    duration_minutes=HOURS * 60 + round(BEFORE / 60),
    plant=PLANT_PROFILES["measured_p50"],
    setpoint_schedule=schedules.step(BEFORE, COLD, COMFORTABLE),
    outdoor_schedule=schedules.constant(OUTDOORS),
    transient_start_s=BEFORE,
)


def curve(controller: str) -> dict[str, list[float]]:
    """Return how warm the room is and how far the valve is open at every frame.

    Parameters
    ----------
    controller : str
        Its name in the benchmark.
    """
    _, series = run_scenario_with_series(ADAPTER_FACTORIES[controller](), morning)

    def at_every_frame(values: Sequence[float], digits: int) -> list[float]:
        seconds = [
            BEFORE + HOURS * 3600 * frame / (FRAMES - 1) for frame in range(FRAMES)
        ]
        step = series.t_s[1] - series.t_s[0]
        return [round(values[round(second / step)], digits) for second in seconds]

    return {
        "room": at_every_frame(series.T_room, 2),
        "valve": at_every_frame(series.valve_percent, 0),
    }


if __name__ == "__main__":
    notes = {
        "hours": HOURS,
        "target": COMFORTABLE,
        "outdoors": OUTDOORS,
        "alone": curve("no_calibration"),
        "better": curve("mpc_v2"),
    }
    FILE.write_text(json.dumps(notes) + "\n")
