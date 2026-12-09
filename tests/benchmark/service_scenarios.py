"""Multi-day scenarios for the service runs.

A service run keeps one controller for days, so what it learns on one day
shapes the next. These scenarios repeat a daily schedule for that whole
horizon. They are not part of ``ALL_SCENARIOS``: a scenario run starts
every controller after a single day of holding and scores one event,
which does not fit a run that is scored day by day.
"""

from __future__ import annotations

from collections.abc import Callable
import math

from .scenarios import DEFAULT_ROOM, ScenarioConfig, event_seed
from .weather.synthetic import CHICAGO_LIKE, make_schedules

SECONDS_PER_DAY = 86400.0

#: The setpoint while the room is in use, from ``COMFORT_START_HOUR`` to
#: ``COMFORT_END_HOUR``, and the setback outside those hours, in °C.
COMFORT_TEMPERATURE = 21.0
SETBACK_TEMPERATURE = 18.0
COMFORT_START_HOUR = 6.0
COMFORT_END_HOUR = 22.0

#: The daily airing in ``winter_weather``: the hour the window opens and
#: how many minutes it stays open.
AIRING_HOUR = 8.0
AIRING_MINUTES = 15.0

#: The weather ``winter_weather`` reuses: S37's climate, seed and start day.
WINTER_WEATHER_SEED = 37
WINTER_WEATHER_START_DAY_OF_YEAR = 14


def _hour_of_day(t: float) -> float:
    return (t / 3600.0) % 24.0


def daily_setback(t: float) -> float:
    """Return the setpoint at ``t`` seconds: comfort by day, setback by night."""
    hour = _hour_of_day(t)
    if COMFORT_START_HOUR <= hour < COMFORT_END_HOUR:
        return COMFORT_TEMPERATURE
    return SETBACK_TEMPERATURE


def sine_outdoor(t: float) -> float:
    """Return a 4 K daily swing around 0 °C, coldest shortly after midnight."""
    return 4.0 * math.sin(2.0 * math.pi * (t / SECONDS_PER_DAY - 0.4))


def daily_airing(t: float) -> bool:
    """Return whether the window is open at ``t``: once a day for a few minutes."""
    hour = _hour_of_day(t)
    return AIRING_HOUR <= hour < AIRING_HOUR + AIRING_MINUTES / 60.0


def setback_sine(days: int, realisation: int = 0) -> ScenarioConfig:
    """Return ``days`` of a nightly setback under a mild daily outdoor swing.

    The room starts held at the setback. Nothing in it is random, so every
    ``realisation`` is the same.
    """
    _ = realisation
    return ScenarioConfig(
        name="setback_sine",
        description=(
            f"{days} d, {COMFORT_TEMPERATURE:g} °C from 06:00 to 22:00 and "
            f"{SETBACK_TEMPERATURE:g} °C otherwise, outdoor 0 ± 4 °C daily"
        ),
        duration_minutes=days * 24 * 60,
        plant=DEFAULT_ROOM,
        setpoint_schedule=daily_setback,
        outdoor_schedule=sine_outdoor,
    )


def winter_weather(days: int, realisation: int = 0) -> ScenarioConfig:
    """Return ``days`` of S37's winter weather with the setback and a daily airing.

    The weather is the synthetic humid-continental slice S37 runs on, with
    its solar gain; the window opens every morning at 08:00. A
    ``realisation`` other than 0 draws other weather of the same climate.
    """
    outdoor, solar = make_schedules(
        CHICAGO_LIKE,
        start_day_of_year=WINTER_WEATHER_START_DAY_OF_YEAR,
        duration_h=days * 24,
        seed=event_seed("winter_weather", realisation, WINTER_WEATHER_SEED),
    )
    return ScenarioConfig(
        name="winter_weather",
        description=(
            f"{days} d {CHICAGO_LIKE.name} winter weather, the nightly setback "
            f"and a {AIRING_MINUTES:g}-min airing at 08:00"
        ),
        duration_minutes=days * 24 * 60,
        plant=DEFAULT_ROOM,
        setpoint_schedule=daily_setback,
        outdoor_schedule=outdoor,
        solar_intensity_schedule=solar,
        window_open_schedule=daily_airing,
    )


#: Each service scenario by name, built for a number of days and a
#: realisation of its random events.
SERVICE_SCENARIOS: dict[str, Callable[[int, int], ScenarioConfig]] = {
    "setback_sine": setback_sine,
    "winter_weather": winter_weather,
}
