"""Multi-TRV scenario runner.

Wraps :class:`MultiTrvPlant` with the same simulation loop that
:func:`runner.run_scenario` uses for single-TRV plants, but with one
extra step: the controller's u_total goes to every parallel radiator
unchanged, as BT sends a group's command to each of its TRVs.

This way the simulator measures how a single-output controller drives
radiators that differ in size, coupling and actuator, which is the actual
production behaviour, not an idealised perfect-allocation scenario.
"""

from __future__ import annotations

from .adapters.base import BenchmarkContext, ControllerAdapter
from .adapters.baselines import IdealOracleAdapter
from .adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from .metrics import compute_metrics
from .multi_trv_plant import MultiTrvPlant, MultiTrvPlantParams, MultiTrvPlantState
from .plant import PlantParams
from .reporter import ScenarioResult
from .runner import (
    _drive_adapter,
    _plant_time_scale,
    flow_temperature_at,
    heat_delivered_at,
)
from .scenarios import ScenarioConfig


def _equivalent_single_plant(params: MultiTrvPlantParams) -> PlantParams:
    """Build an equivalent single-TRV plant for time-scale + oracle parametrisation.

    Aggregates gains as a sum (parallel radiators contribute additively)
    and uses the per-TRV time constants directly.
    """
    return PlantParams(
        tau_room_min=params.tau_room_min,
        tau_rad_min=params.tau_rad_min,
        gain_heater=sum(params.gain_heaters),
        coupling_rad_room=sum(params.coupling_rad_room),
        T_water=params.T_water,
        tau_wall_min=params.tau_wall_min,
        r_room_wall=params.r_room_wall,
    )


def make_multi_trv_adapter(
    name: str, plant_params: MultiTrvPlantParams
) -> ControllerAdapter:
    """Build a benchmark adapter pre-configured for a multi-TRV plant.

    Plant-aware adapters (currently only ``ideal_oracle``) receive an
    aggregated equivalent plant — sum of gain_heater, sum of
    coupling_rad_room — so their steady-state math is well-posed.
    ``mpc_v2`` runs as it ships for a group; other controllers get their
    default constructor.
    """
    from .runner import _make_adapter

    if name == "mpc_v2":
        return MpcV2ProductionAdapter.for_a_group()
    return _make_adapter(name, _equivalent_single_plant(plant_params))


def _stabilise_multi_trv(
    plant: MultiTrvPlant,
    scenario: ScenarioConfig,
    stabilisation_min: float,
    step_s: float,
) -> None:
    """Pre-warm the multi-TRV plant via the IdealOracle.

    The oracle is parametrised with the *equivalent* single-TRV plant
    (sum of gains, coupling) so its steady-state inversion is reasonable.
    Every radiator gets the oracle's command, as in the scenario itself.
    """
    if stabilisation_min <= 0.0:
        return
    pre_setpoint = scenario.setpoint_schedule(0.0)
    pre_outdoor = scenario.outdoor_schedule(0.0)
    pre_flow = flow_temperature_at(scenario, 0.0)
    pre_heat_delivered = heat_delivered_at(scenario, 0.0)
    equiv = _equivalent_single_plant(plant.params)
    oracle = IdealOracleAdapter(plant_params=equiv)
    steps = round(stabilisation_min * 60.0 / step_s)
    for _ in range(steps):
        ctx = BenchmarkContext(
            t=0.0,
            dt=step_s,
            target_temperature=pre_setpoint,
            room_temperature=plant.state.T_room,
            raw_room_temperature=plant.state.T_room,
            trv_temperature=sum(plant.state.T_rads) / plant.params.n_trvs,
            outdoor_temperature=pre_outdoor,
            flow_temperature=pre_flow,
            heat_delivered=pre_heat_delivered,
        )
        out = oracle.step(ctx)
        u_total = (out.valve_percent or 0.0) / 100.0
        # Even pre-warm splits the way the scenario does, so the radiator
        # state diverges naturally with the radiators' gains and couplings.
        u_per_trv = _distribute(u_total * 100.0, plant)
        plant.step(
            step_s,
            u_per_trv,
            pre_outdoor,
            flow_temperature=pre_flow,
            heat_delivered=pre_heat_delivered,
        )


def _distribute(u_total_percent: float, plant: MultiTrvPlant) -> list[float]:
    """Return the group command as every radiator's u in [0,1]."""
    u = max(0.0, min(100.0, u_total_percent)) / 100.0
    return [u] * plant.params.n_trvs


class _MultiTrvFacade:
    """Wrap :class:`MultiTrvPlant` for the shared ``_drive_adapter`` loop."""

    def __init__(self, plant: MultiTrvPlant) -> None:
        self._plant = plant

    @property
    def T_room(self) -> float:
        return self._plant.state.T_room

    @property
    def T_rad(self) -> float:
        # Single-radiator view = mean over the parallel radiators.
        return sum(self._plant.state.T_rads) / self._plant.params.n_trvs

    @property
    def heat_to_room_K_per_min(self) -> float:
        return self._plant.heat_to_room_K_per_min

    def apply(
        self,
        dt_s: float,
        valve_percent: float,
        T_outdoor: float,
        Q_K_per_min: float,
        flow_temperature: float | None,
        heat_delivered: bool,
    ) -> None:
        u_per_trv = _distribute(valve_percent, self._plant)
        self._plant.step(
            dt_s,
            u_per_trv,
            T_outdoor,
            Q_K_per_min=Q_K_per_min,
            flow_temperature=flow_temperature,
            heat_delivered=heat_delivered,
        )


def run_multi_trv_scenario(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    plant_params: MultiTrvPlantParams,
    initial_state: MultiTrvPlantState,
    step_s: float = 30.0,
    stabilisation_min: float = 60.0,
) -> ScenarioResult:
    """Run a scenario against a multi-TRV plant that gives every radiator u_total."""
    if step_s <= 0.0:
        raise ValueError("step_s must be > 0")
    plant = MultiTrvPlant(plant_params, initial_state)
    effective_stabilisation_min = (
        scenario.stabilisation_min
        if scenario.stabilisation_min is not None
        else stabilisation_min
    )
    _stabilise_multi_trv(plant, scenario, effective_stabilisation_min, step_s)

    equiv = _equivalent_single_plant(plant_params)
    time_scale = _plant_time_scale(equiv)
    duration_s = max(
        scenario.duration_minutes * 60.0, scenario.duration_minutes * 60.0 * time_scale
    )
    facade = _MultiTrvFacade(plant)
    # The multi-TRV driver never fires the restart protocol
    # (handle_controller_restart=False); restart scenarios are excluded
    # from the multi-TRV block in the runner for that reason.
    series = _drive_adapter(
        adapter,
        facade,
        scenario,
        step_s,
        duration_s,
        handle_controller_restart=False,
        nominal_flow_temperature=plant.params.T_water,
    )
    return ScenarioResult(
        controller=adapter.name,
        scenario=scenario.name + " [multi-TRV]",
        metrics=compute_metrics(series, scenario.transient_start_s),
    )
