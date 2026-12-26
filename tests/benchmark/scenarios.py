"""Scenario library.

A scenario is an immutable description of one benchmark run: initial
conditions, plant parameters, input schedules, disturbance schedules
and acceptance criteria.

The library covers setpoint dynamics, outdoor/load disturbances, cold
starts, sensor and actuator faults, HVAC topologies, schedule-driven
weeks and synthetic-weather weeks; ``ALL_SCENARIOS`` at the bottom of
the module is the authoritative registry.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
import zlib

from . import schedules
from .actuator import ActuatorParams, ActuatorProfile
from .metrics import COMFORT_BAND_K
from .plant import (
    PROFILE_BOILER_LIMITED,
    PROFILE_COLD_CLIMATE,
    PROFILE_HEAT_PUMP_CURVE,
    PROFILE_MEASURED_P50,
    PROFILE_PIPE_DELAY,
    PROFILE_UNDERFLOOR,
    PlantParams,
)
from .sensor import REALISTIC_SENSOR_PARAMS, TRV_SENSOR_RAD_FRACTION, SensorParams
from .weather.synthetic import CHICAGO_LIKE, DENVER_LIKE, ClimateParams, make_schedules


@dataclass(frozen=True)
class ScenarioConfig:
    """Immutable description of one benchmark scenario.

    Attributes
    ----------
    name : str
        Registry key and report label.
    description : str
        Human-readable one-line summary.
    duration_minutes : int
        Scenario duration in minutes, the same in every room.
    plant : PlantParams
        Thermal plant the scenario runs against.
    setpoint_schedule : Callable[[float], float]
        ``t_s -> T_setpoint``.
    outdoor_schedule : Callable[[float], float]
        ``t_s -> T_outdoor``.
    transient_start_s : float
        Time from which transient metrics are evaluated.
    """

    name: str
    description: str
    duration_minutes: int
    plant: PlantParams
    setpoint_schedule: Callable[[float], float]  # t_s → T_setpoint
    outdoor_schedule: Callable[[float], float]  # t_s → T_outdoor
    transient_start_s: float = 0.0
    # The temperature the room has been held at before the run. The run
    # starts from the steady state that holds it at the initial outdoor
    # temperature. ``None`` holds the initial setpoint, and the controller
    # starts as one that has held it for a day. Any temperature named here
    # starts the controller cold, the initial setpoint's own value too
    # (``runner.starts_holding``): omit the field to get the day of holding.
    initial_room_temperature: float | None = None

    # --- Optional disturbance and sensor schedules ---
    # If None, the runner treats the channel as inactive (no window event,
    # no solar gain, default sensor).
    window_open_schedule: Callable[[float], bool] | None = None
    solar_intensity_schedule: Callable[[float], float] | None = None
    # Independent solar signal *seen* by the controller. When ``None`` the
    # controller sees the same value as the plant; setting it to a
    # different schedule models a wrong weather forecast.
    controller_solar_schedule: Callable[[float], float] | None = None
    window_loss_K_per_min: float = 0.5  # heat lost per minute while window is open
    solar_max_K_per_min: float = 0.03  # plant-side heat gain at full solar (1.0)
    # Heat source. ``flow_temperature_schedule`` (t_s -> °C) replaces the
    # plant's ``T_water``, as a heating curve moves it with the outdoor
    # temperature; ``heat_delivery_schedule`` (t_s -> bool) is ``False``
    # while the source delivers no heat, as while a heat pump heats hot
    # water. ``None`` keeps a constant ``T_water`` that never stops.
    flow_temperature_schedule: Callable[[float], float] | None = None
    heat_delivery_schedule: Callable[[float], bool] | None = None
    sensor_params: SensorParams | None = None
    # Share of the radiator's excess the TRV's own sensor picks up.
    trv_sensor_rad_fraction: float = TRV_SENSOR_RAD_FRACTION
    actuator_params: ActuatorParams | None = None
    # If set, the runner simulates an HA restart once when ``t`` first
    # reaches this value: persisted controller state is snapshotted via
    # ``export_state()`` and rehydrated through ``reset(prior=...)``;
    # in-RAM-only state is lost.
    controller_restart_t_s: float | None = None
    # Realisation of the sensor's noise and jitter. ``0`` is the
    # scenario's own; other values draw an independent one. Use
    # :func:`realised`, which also draws the scenario's random events anew.
    noise_seed: int = 0
    # Anomaly and physical fault simulation extensions (default inactive so
    # the 38-scenario baseline remains byte-identical).
    controller_sees_window: bool = True
    valve_floor_percent: Callable[[float], float] | float = 0.0
    extra_disturbance_schedule: Callable[[float], float] | None = None
    anomaly_detection: bool = False
    anomaly_suppression: bool = False


#: The room a scenario runs in unless it pins a heat source or emitter of
#: its own. The default matrix runs every such scenario in each measured
#: room; a single run without a plant override uses the median one.
DEFAULT_ROOM = PROFILE_MEASURED_P50


def runs_in_every_room(scenario: ScenarioConfig) -> bool:
    """Return whether ``scenario`` runs in each room of a room set.

    A scenario that pins a plant of its own (underfloor heating, a
    low-temperature supply, a pipe delay, a heat pump) carries that plant's
    intent and runs on it alone.
    """
    return scenario.plant is DEFAULT_ROOM


def scores_settling(scenario: ScenarioConfig) -> bool:
    """Return whether ``scenario`` scores how fast the room settles.

    It does where its scored phase opens with the setpoint moving away from
    the temperature the room has been held at by more than the comfort
    band: a setpoint step at the start of the scored phase, or a cold start.
    Elsewhere the room starts in the band, and the time until it enters the
    band for good measures only when the last disturbance has passed, which
    discomfort already counts.
    """
    start = scenario.transient_start_s
    if start > 0.0:
        before = scenario.setpoint_schedule(start - 1.0)
    elif scenario.initial_room_temperature is not None:
        before = scenario.initial_room_temperature
    else:
        before = scenario.setpoint_schedule(0.0)
    return abs(scenario.setpoint_schedule(start) - before) > COMFORT_BAND_K


# --- Scenarios ---


S01_SETPOINT_STEP_SMALL = ScenarioConfig(
    name="S01_setpoint_step_small",
    description="Setpoint step 20.0 → 21.0 °C after 30 min, scored for a day",
    duration_minutes=24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)


S02_SETPOINT_STEP_LARGE = ScenarioConfig(
    name="S02_setpoint_step_large",
    description="Setpoint step 19.0 → 23.0 °C after 30 min, scored for 5 d",
    duration_minutes=5 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 19.0, 23.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)


S03_FROST_TO_COMFORT = ScenarioConfig(
    name="S03_frost_to_comfort",
    description="Cold home: 12 → 21 °C with cold outdoor (-2 °C)",
    duration_minutes=9 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 12.0, 21.0),
    outdoor_schedule=schedules.constant(-2.0),
    transient_start_s=30 * 60.0,
)


S04_SETPOINT_DROP = ScenarioConfig(
    name="S04_setpoint_drop",
    description="Downward setpoint step 22 → 19 °C — heat-off recovery",
    duration_minutes=6 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 22.0, 19.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)


S06_SETPOINT_DURING_HEATING = ScenarioConfig(
    name="S06_setpoint_during_heating",
    description="Multi-step setpoint: 20 → 22 → 21 °C while controller is active",
    duration_minutes=8 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [(60 * 60.0, 22.0), (180 * 60.0, 21.0)], initial=20.0
    ),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=60 * 60.0,
)


S07_OUTDOOR_STEP_COLD = ScenarioConfig(
    name="S07_outdoor_step_cold",
    description="Outdoor temperature step 5 → -5 °C while holding setpoint 21",
    duration_minutes=300,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.step(60 * 60.0, 5.0, -5.0),
    transient_start_s=60 * 60.0,
)


S08_OUTDOOR_RAMP_WARM = ScenarioConfig(
    name="S08_outdoor_ramp_warm",
    description="Outdoor warms slowly from 5 to 12 °C over 6 h, setpoint constant 21",
    duration_minutes=420,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.ramp(60 * 60.0, 60 * 60.0 + 6 * 3600.0, 5.0, 12.0),
    transient_start_s=60 * 60.0,
)


S09_WINDOW_OPEN_SHORT = ScenarioConfig(
    name="S09_window_open_short",
    description="5-minute window-open event at t=60 min, setpoint 21",
    duration_minutes=12 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    window_open_schedule=schedules.pulse_bool(60 * 60.0, 65 * 60.0),
    transient_start_s=60 * 60.0,
)


S10_WINDOW_OPEN_LONG = ScenarioConfig(
    name="S10_window_open_long",
    description="20-minute window-open event at t=60 min, setpoint 21",
    duration_minutes=2 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    window_open_schedule=schedules.pulse_bool(60 * 60.0, 80 * 60.0),
    transient_start_s=60 * 60.0,
)


S11_SOLAR_GAIN_MORNING = ScenarioConfig(
    name="S11_solar_gain_morning",
    description="Solar trapezoid (rise 60 min, plateau 60 min, fall 60 min) at full intensity",
    duration_minutes=300,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(8.0),
    solar_intensity_schedule=schedules.solar_trapezoid(
        60 * 60.0, 120 * 60.0, 180 * 60.0, 240 * 60.0, peak=1.0
    ),
    transient_start_s=60 * 60.0,
)


S12_SENSOR_DROPOUT = ScenarioConfig(
    name="S12_sensor_dropout",
    description="10-minute sensor dropout at t=60-70 min, setpoint 21",
    duration_minutes=240,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=60 * 60.0,
    sensor_params=replace(
        REALISTIC_SENSOR_PARAMS, dropout_from_t_s=60 * 60.0, dropout_until_t_s=70 * 60.0
    ),
)


S13_COLD_START = ScenarioConfig(
    name="S13_cold_start",
    description="Cold start: room held at 15 °C, no prior controller state, setpoint 20",
    duration_minutes=5 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(20.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=0.0,
    initial_room_temperature=15.0,
)


S05_SLOW_RADIATOR = ScenarioConfig(
    name="S05_slow_radiator",
    description="Setpoint step 20 → 21 °C on an underfloor heating plant",
    duration_minutes=2 * 24 * 60,
    plant=PROFILE_UNDERFLOOR,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(8.0),
    transient_start_s=30 * 60.0,
)


S14_NIGHTLY_SETBACK = ScenarioConfig(
    name="S14_nightly_setback",
    description="Setback 18 °C → wake-up 21 °C after 30 min → setback 18 °C at 10 h",
    duration_minutes=12 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [(30 * 60.0, 21.0), (10 * 3600.0, 18.0)], initial=18.0
    ),
    outdoor_schedule=schedules.constant(-2.0),
    transient_start_s=30 * 60.0,
)


S15_DAILY_CYCLE = ScenarioConfig(
    name="S15_daily_cycle",
    description="24 h day: morning warmup, daytime away, evening, night setback",
    duration_minutes=24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [
            (2 * 3600.0, 19.0),  # 08:00 daytime away
            (11 * 3600.0, 21.0),  # 17:00 evening occupied
            (16 * 3600.0, 18.0),  # 22:00 night setback
        ],
        initial=21.0,  # 06:00 morning, already on the wakeup setpoint
    ),
    outdoor_schedule=schedules.sinus_diurnal(
        min_value=1.0, max_value=8.0, phase_min_h=0.0
    ),
    transient_start_s=0.0,
)


S17_SENSOR_BIAS = ScenarioConfig(
    name="S17_sensor_bias",
    description="Steady-state with constant sensor bias +0.5 K (room ends 0.5 K below SP)",
    duration_minutes=8 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    sensor_params=replace(REALISTIC_SENSOR_PARAMS, bias_K=0.5),
    transient_start_s=30 * 60.0,
)


S18_SENSOR_DRIFT = ScenarioConfig(
    name="S18_sensor_drift",
    description="Slow sensor drift +0.05 K/h over 12 h (alters perceived ss_err)",
    duration_minutes=12 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    sensor_params=replace(REALISTIC_SENSOR_PARAMS, drift_K_per_h=0.05),
    transient_start_s=30 * 60.0,
)


S19_VALVE_STICTION = ScenarioConfig(
    name="S19_valve_stiction",
    description="Steady-state under 5 % valve stiction (stick-slip hysteresis)",
    duration_minutes=6 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    actuator_params=ActuatorParams(
        profile=ActuatorProfile.EQUAL_PERCENTAGE,
        equal_percentage_exponent=3.0,
        hysteresis_percent=5.0,
    ),
    transient_start_s=30 * 60.0,
)


S20_VALVE_DEADBAND = ScenarioConfig(
    name="S20_valve_deadband",
    description="Small setpoint step (20 → 21) on a valve with 3 % deadband",
    duration_minutes=5 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    actuator_params=ActuatorParams(
        profile=ActuatorProfile.EQUAL_PERCENTAGE,
        equal_percentage_exponent=3.0,
        deadband_percent=3.0,
    ),
    transient_start_s=30 * 60.0,
)


S23_BOILER_LIMITED = ScenarioConfig(
    name="S23_boiler_limited",
    description="Cold start (15 → 21 °C) on a 42 °C heat-pump supply at +8 °C outdoor",
    duration_minutes=6 * 24 * 60,
    plant=PROFILE_BOILER_LIMITED,
    setpoint_schedule=schedules.step(30 * 60.0, 15.0, 21.0),
    outdoor_schedule=schedules.constant(8.0),
    transient_start_s=30 * 60.0,
)


def _random_windows(seed: int) -> Callable[[float], bool]:
    """Return S21's three window openings of 3 to 8 min in 12 h, drawn from ``seed``."""
    return schedules.stochastic_windows(
        seed=seed,
        count=3,
        duration_s=12 * 3600.0,
        min_duration_s=3 * 60.0,
        max_duration_s=8 * 60.0,
    )


S21_STOCHASTIC_WINDOWS = ScenarioConfig(
    name="S21_stochastic_windows",
    description="12 h with 3 randomised window-open events (Annex-79-style)",
    duration_minutes=12 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(0.0),
    window_open_schedule=_random_windows(42),
    window_loss_K_per_min=0.3,
    transient_start_s=30 * 60.0,
)


S24_CONTROLLER_RESTART = ScenarioConfig(
    name="S24_controller_restart",
    description="Steady-state, then controller reset() at t=2h (HA restart sim)",
    duration_minutes=4 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(0.0),
    transient_start_s=120 * 60.0,
    controller_restart_t_s=120 * 60.0,
)


S25_DEMAND_RESPONSE = ScenarioConfig(
    name="S25_demand_response",
    description="Grid demand-response: pre-heat +2 K, then setback -1 K, back to normal",
    duration_minutes=8 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [
            (2 * 3600.0, 22.0),  # DR pre-heat
            (4 * 3600.0, 19.0),  # DR peak setback
            (6 * 3600.0, 20.0),  # back to normal
        ],
        initial=20.0,
    ),
    outdoor_schedule=schedules.constant(0.0),
    transient_start_s=2 * 3600.0,
)


S16_VACATION = ScenarioConfig(
    name="S16_vacation",
    description="5 d vacation at 8 °C frost-protect, then 13 d back at 20 °C",
    duration_minutes=18 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [
            (2 * 3600.0, 8.0),  # vacation setback after 2 h
            (5 * 24 * 3600.0, 20.0),  # return after 5 d
        ],
        initial=20.0,
    ),
    outdoor_schedule=schedules.constant(-5.0),
    transient_start_s=5 * 24 * 3600.0,  # measure the return transient
)


def _build_synthetic_weather_scenario(
    name: str,
    climate: ClimateParams,
    seed: int,
    start_day_of_year: int = 14,
    duration_h: int = 168,
    setpoint: float = 21.0,
) -> ScenarioConfig:
    """Build a constant-setpoint, weather-driven scenario.

    The outdoor and solar schedules are generated by
    :mod:`weather.synthetic` from the supplied ``climate`` preset plus a
    seed — fully reproducible, no external data.

    Parameters
    ----------
    name : str
        Scenario registry key.
    climate : ClimateParams
        Climate preset for the synthetic weather generator.
    seed : int
        RNG seed for the weather generator.
    start_day_of_year : int
        Day of year at which the weather slice starts.
    duration_h : int
        Scenario length in hours.
    setpoint : float
        Constant setpoint in °C.

    Returns
    -------
    ScenarioConfig
        Fully-populated weather-driven scenario.
    """
    outdoor, solar = make_schedules(
        climate, start_day_of_year=start_day_of_year, duration_h=duration_h, seed=seed
    )
    return ScenarioConfig(
        name=name,
        description=(
            f"{duration_h // 24} d {climate.name} winter slice "
            f"(seed={seed}), setpoint {setpoint} °C"
        ),
        duration_minutes=duration_h * 60,
        # The winter slices reach about -15 °C, so the radiator is sized
        # for that design temperature.
        plant=PROFILE_COLD_CLIMATE,
        setpoint_schedule=schedules.constant(setpoint),
        outdoor_schedule=outdoor,
        solar_intensity_schedule=solar,
        transient_start_s=0.0,
    )


S37_WINTER_WEEK_HUMID_CONT = _build_synthetic_weather_scenario(
    name="S37_winter_week_humid_continental",
    climate=CHICAGO_LIKE,
    seed=37,
    start_day_of_year=14,  # mid-January
)


S38_WINTER_WEEK_SEMI_ARID = _build_synthetic_weather_scenario(
    name="S38_winter_week_semi_arid", climate=DENVER_LIKE, seed=38, start_day_of_year=14
)


def _heat_pump_flow(outdoor: Callable[[float], float]) -> Callable[[float], float]:
    """Return the heat pump's heating curve over ``outdoor``."""
    return schedules.heating_curve(outdoor, slope=0.6, minimum=25.0, maximum=45.0)


def _build_heat_pump_week(
    name: str, description: str, hot_water: Callable[[float], bool] | None
) -> ScenarioConfig:
    """Build a winter week on a heat pump whose heating curve moves the flow.

    The curve rises 0.6 K per kelvin of frost below 21 °C, so the flow
    temperature follows the synthetic weather between about 30 and 45 °C.
    The plant's ``T_water`` stays at the nominal 35 °C.
    """
    week = _build_synthetic_weather_scenario(
        name=name, climate=CHICAGO_LIKE, seed=39, start_day_of_year=14
    )
    return replace(
        week,
        description=description,
        plant=PROFILE_HEAT_PUMP_CURVE,
        flow_temperature_schedule=_heat_pump_flow(week.outdoor_schedule),
        heat_delivery_schedule=hot_water,
    )


S39_HEAT_PUMP_HEATING_CURVE = _build_heat_pump_week(
    name="S39_heat_pump_heating_curve",
    description="7 d winter week on a heat pump whose heating curve moves the flow temperature",
    hot_water=None,
)


S40_HEAT_PUMP_HOT_WATER = _build_heat_pump_week(
    name="S40_heat_pump_hot_water",
    description="S39 with the heat pump heating hot water for 45 min at 06:00 and 18:00",
    hot_water=schedules.daily_interruptions((6.0, 18.0), duration_min=45.0),
)


S28_INDIRECT_TRV_TADO = ScenarioConfig(
    name="S28_indirect_trv_tado",
    description=(
        "SP step 19 → 21 as the nominal pairing scenario for the "
        "indirect-TRV wrapper controllers (Tado-style 0.5 K steps, "
        "internal P-loop); the wrapping itself is selected by the "
        "controller registry, not by this config"
    ),
    duration_minutes=3 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 19.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=30 * 60.0,
)


S30_FROST_DRIFT_RECOVERY = ScenarioConfig(
    name="S30_frost_drift_recovery",
    description="7 d frost-protection at 12 °C, then 14 d recovery to 21 °C — only recovery is scored",
    duration_minutes=21 * 24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step([(7 * 24 * 3600.0, 21.0)], initial=12.0),
    outdoor_schedule=schedules.constant(-5.0),
    transient_start_s=7 * 24 * 3600.0,
)


S32_FORECAST_MISMATCH_SOLAR = ScenarioConfig(
    name="S32_forecast_mismatch_solar",
    description="Controller sees solar=1.0 (wrong forecast) while plant gets solar=0.0",
    duration_minutes=8 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(-5.0),
    solar_intensity_schedule=schedules.constant(0.0),  # plant truth: no sun
    controller_solar_schedule=schedules.constant(1.0),  # controller lie: full sun
    transient_start_s=30 * 60.0,
)


S29_HEATPUMP_STEADY_STATE = ScenarioConfig(
    name="S29_heatpump_steady_state",
    description="24 h on a 42 °C supply with diurnal outdoor; evaluate valve sweet-spot residency",
    duration_minutes=24 * 60,
    plant=PROFILE_BOILER_LIMITED,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.sinus_diurnal(
        min_value=9.0, max_value=15.0, phase_min_h=6.0
    ),
    transient_start_s=0.0,
)


S33_UFH_ASYMMETRIC = ScenarioConfig(
    name="S33_ufh_asymmetric",
    description="Underfloor SP step 20 → 21; asymmetric overshoot/undershoot accounting",
    duration_minutes=2 * 24 * 60,
    plant=PROFILE_UNDERFLOOR,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(10.0),
    transient_start_s=30 * 60.0,
)


S31_BOILER_CYCLE_STRESS = ScenarioConfig(
    name="S31_boiler_cycle_stress",
    description="Multi-step SP wobble on a 20 % deadband valve — boiler cycle stress",
    duration_minutes=6 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [(60 * 60.0, 21.0), (120 * 60.0, 20.8), (180 * 60.0, 21.2), (240 * 60.0, 21.0)],
        initial=21.0,
    ),
    outdoor_schedule=schedules.constant(5.0),
    actuator_params=ActuatorParams(
        profile=ActuatorProfile.EQUAL_PERCENTAGE,
        equal_percentage_exponent=3.0,
        deadband_percent=20.0,
        hysteresis_percent=3.0,
    ),
    transient_start_s=0.0,
)


S35_SAMPLE_JITTER = ScenarioConfig(
    name="S35_sample_jitter",
    description="SP step 20 → 21 with sensor sample interval jittering ±45 s around 120 s",
    duration_minutes=24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 20.0, 21.0),
    outdoor_schedule=schedules.constant(5.0),
    sensor_params=replace(
        REALISTIC_SENSOR_PARAMS, sample_interval_s=120.0, jitter_std_s=45.0
    ),
    transient_start_s=30 * 60.0,
)


S36_USER_OVERRIDE = ScenarioConfig(
    name="S36_user_override",
    description="SP whipped via API every 8 minutes — controller must not drop updates",
    duration_minutes=2 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.piecewise_step(
        [
            (8 * 60.0, 22.0),
            (16 * 60.0, 19.5),
            (24 * 60.0, 21.0),
            (32 * 60.0, 20.0),
            (40 * 60.0, 22.5),
            (48 * 60.0, 19.0),
            (56 * 60.0, 21.0),
        ],
        initial=20.0,
    ),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=0.0,
)


S27_PIPE_FILL_AFTER_IDLE = ScenarioConfig(
    name="S27_pipe_fill_after_idle",
    description="SP step 20 → 22 at 2 h through a 120 s pipe-transport delay",
    duration_minutes=2 * 24 * 60,
    plant=PROFILE_PIPE_DELAY,
    setpoint_schedule=schedules.step(120 * 60.0, 20.0, 22.0),
    outdoor_schedule=schedules.constant(2.0),
    transient_start_s=120 * 60.0,
)


S22_DIURNAL_OUTDOOR = ScenarioConfig(
    name="S22_diurnal_outdoor",
    description="Constant 21 °C setpoint under a 24 h diurnal outdoor cycle (-5..+3 °C)",
    duration_minutes=24 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.sinus_diurnal(
        min_value=-5.0, max_value=3.0, phase_min_h=0.0
    ),
    transient_start_s=0.0,
)


ALL_SCENARIOS: dict[str, ScenarioConfig] = {
    S01_SETPOINT_STEP_SMALL.name: S01_SETPOINT_STEP_SMALL,
    S02_SETPOINT_STEP_LARGE.name: S02_SETPOINT_STEP_LARGE,
    S03_FROST_TO_COMFORT.name: S03_FROST_TO_COMFORT,
    S04_SETPOINT_DROP.name: S04_SETPOINT_DROP,
    S05_SLOW_RADIATOR.name: S05_SLOW_RADIATOR,
    S06_SETPOINT_DURING_HEATING.name: S06_SETPOINT_DURING_HEATING,
    S07_OUTDOOR_STEP_COLD.name: S07_OUTDOOR_STEP_COLD,
    S08_OUTDOOR_RAMP_WARM.name: S08_OUTDOOR_RAMP_WARM,
    S09_WINDOW_OPEN_SHORT.name: S09_WINDOW_OPEN_SHORT,
    S10_WINDOW_OPEN_LONG.name: S10_WINDOW_OPEN_LONG,
    S11_SOLAR_GAIN_MORNING.name: S11_SOLAR_GAIN_MORNING,
    S12_SENSOR_DROPOUT.name: S12_SENSOR_DROPOUT,
    S13_COLD_START.name: S13_COLD_START,
    S14_NIGHTLY_SETBACK.name: S14_NIGHTLY_SETBACK,
    S15_DAILY_CYCLE.name: S15_DAILY_CYCLE,
    S16_VACATION.name: S16_VACATION,
    S17_SENSOR_BIAS.name: S17_SENSOR_BIAS,
    S18_SENSOR_DRIFT.name: S18_SENSOR_DRIFT,
    S19_VALVE_STICTION.name: S19_VALVE_STICTION,
    S20_VALVE_DEADBAND.name: S20_VALVE_DEADBAND,
    S21_STOCHASTIC_WINDOWS.name: S21_STOCHASTIC_WINDOWS,
    S22_DIURNAL_OUTDOOR.name: S22_DIURNAL_OUTDOOR,
    S23_BOILER_LIMITED.name: S23_BOILER_LIMITED,
    S24_CONTROLLER_RESTART.name: S24_CONTROLLER_RESTART,
    S25_DEMAND_RESPONSE.name: S25_DEMAND_RESPONSE,
    S27_PIPE_FILL_AFTER_IDLE.name: S27_PIPE_FILL_AFTER_IDLE,
    S31_BOILER_CYCLE_STRESS.name: S31_BOILER_CYCLE_STRESS,
    S35_SAMPLE_JITTER.name: S35_SAMPLE_JITTER,
    S36_USER_OVERRIDE.name: S36_USER_OVERRIDE,
    S33_UFH_ASYMMETRIC.name: S33_UFH_ASYMMETRIC,
    S29_HEATPUMP_STEADY_STATE.name: S29_HEATPUMP_STEADY_STATE,
    S32_FORECAST_MISMATCH_SOLAR.name: S32_FORECAST_MISMATCH_SOLAR,
    S30_FROST_DRIFT_RECOVERY.name: S30_FROST_DRIFT_RECOVERY,
    S28_INDIRECT_TRV_TADO.name: S28_INDIRECT_TRV_TADO,
    S37_WINTER_WEEK_HUMID_CONT.name: S37_WINTER_WEEK_HUMID_CONT,
    S38_WINTER_WEEK_SEMI_ARID.name: S38_WINTER_WEEK_SEMI_ARID,
    S39_HEAT_PUMP_HEATING_CURVE.name: S39_HEAT_PUMP_HEATING_CURVE,
    S40_HEAT_PUMP_HOT_WATER.name: S40_HEAT_PUMP_HOT_WATER,
}


S40_BOILER_OUTAGE = ScenarioConfig(
    name="S40_boiler_outage",
    description="3 h boiler supply outage (30..210 min) under heat demand followed by boiler recovery",
    duration_minutes=270,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 19.5, 21.0),
    outdoor_schedule=schedules.constant(2.0),
    transient_start_s=30 * 60.0,
    heat_delivery_schedule=lambda t: not (30 * 60.0 <= t < 210 * 60.0),
    trv_sensor_rad_fraction=0.25,
    anomaly_detection=True,
)


S41_STUCK_OPEN_VALVE = ScenarioConfig(
    name="S41_stuck_open_valve",
    description="Valve mechanically stuck at 40% after setpoint drop 21 -> 18 °C at 30 min",
    duration_minutes=180,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.step(30 * 60.0, 21.0, 18.0),
    outdoor_schedule=schedules.constant(8.0),
    transient_start_s=30 * 60.0,
    valve_floor_percent=lambda t: 40.0 if 30 * 60.0 <= t < 120 * 60.0 else 0.0,
    trv_sensor_rad_fraction=0.25,
    anomaly_detection=True,
)


#: The door of S42 opens once the anomaly evidence tracker has learned how
#: far the disturbance falls while the room heats: 6 hours of heating steps,
#: and a margin.
S42_DOOR_OPENS_S = 8 * 3600.0

S42_OPEN_INTERIOR_DOOR = ScenarioConfig(
    name="S42_open_interior_door",
    description=(
        "Sustained parasitic loss (-0.015 K/min) from an open interior door, "
        "the heating makes up for it; the door opens at 8 h, after the learning phase"
    ),
    duration_minutes=12 * 60,
    plant=DEFAULT_ROOM,
    setpoint_schedule=schedules.constant(21.0),
    outdoor_schedule=schedules.constant(5.0),
    transient_start_s=S42_DOOR_OPENS_S,
    extra_disturbance_schedule=lambda t: -0.015 if t >= S42_DOOR_OPENS_S else 0.0,
    anomaly_detection=True,
)


ANOMALY_FAULT_SCENARIOS: dict[str, ScenarioConfig] = {
    S40_BOILER_OUTAGE.name: S40_BOILER_OUTAGE,
    S41_STUCK_OPEN_VALVE.name: S41_STUCK_OPEN_VALVE,
    S42_OPEN_INTERIOR_DOOR.name: S42_OPEN_INTERIOR_DOOR,
}


# --- Realisations ---

#: The seed each scenario with random events draws them from in its own
#: realisation, and the climate of a weather week. The two heat-pump weeks
#: share one weather draw, so S40 stays S39 with hot-water pauses.
_WINDOW_SEEDS: dict[str, int] = {S21_STOCHASTIC_WINDOWS.name: 42}
_WEATHER: dict[str, tuple[str, ClimateParams, int]] = {
    S37_WINTER_WEEK_HUMID_CONT.name: (
        S37_WINTER_WEEK_HUMID_CONT.name,
        CHICAGO_LIKE,
        37,
    ),
    S38_WINTER_WEEK_SEMI_ARID.name: (S38_WINTER_WEEK_SEMI_ARID.name, DENVER_LIKE, 38),
    S39_HEAT_PUMP_HEATING_CURVE.name: ("heat_pump_week", CHICAGO_LIKE, 39),
    S40_HEAT_PUMP_HOT_WATER.name: ("heat_pump_week", CHICAGO_LIKE, 39),
}


def draws_events(scenario: ScenarioConfig) -> bool:
    """Return whether a realisation of ``scenario`` draws random events.

    Such a scenario opens windows or brings weather at random, so each
    realisation runs another sequence of events, not only other sensor
    noise.
    """
    return scenario.name in _WINDOW_SEEDS or scenario.name in _WEATHER


def event_seed(key: str, realisation: int, own: int) -> int:
    """Return the seed of a realisation's events; realisation 0 keeps ``own``."""
    if realisation == 0:
        return own
    return zlib.crc32(f"{key}#{realisation}".encode())


def realised(scenario: ScenarioConfig, realisation: int) -> ScenarioConfig:
    """Return ``scenario`` in one realisation of its sensor noise and random events.

    Realisation ``0`` is the scenario as listed. Any other draws the
    sensor's noise and jitter, the window openings of S21 and the weather of
    S37 to S40 from seeds of their own, so two realisations share none of
    them. Every other field, a sensor or actuator a caller set included,
    stays as it is.
    """
    if realisation == 0:
        return scenario
    name = scenario.name
    scenario = replace(scenario, noise_seed=realisation)
    if name in _WINDOW_SEEDS:
        seed = event_seed(name, realisation, _WINDOW_SEEDS[name])
        return replace(scenario, window_open_schedule=_random_windows(seed))
    if name in _WEATHER:
        key, climate, own = _WEATHER[name]
        outdoor, solar = make_schedules(
            climate,
            start_day_of_year=14,
            duration_h=scenario.duration_minutes // 60,
            seed=event_seed(key, realisation, own),
        )
        scenario = replace(
            scenario, outdoor_schedule=outdoor, solar_intensity_schedule=solar
        )
        if scenario.flow_temperature_schedule is not None:
            scenario = replace(
                scenario, flow_temperature_schedule=_heat_pump_flow(outdoor)
            )
    return scenario
