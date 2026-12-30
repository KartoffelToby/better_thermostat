"""Multi-TRV scenario runner.

Runs a scenario on a :class:`TrvGroup`, three radiators in one room each
behind a TRV of its own, with the same loop :func:`runner.run_scenario`
uses for a single radiator: the run starts from the steady state one
command to every TRV holds at the first setpoint, or next to it where a
deadband lets none hold it (:func:`shared_holding_state`), after a day
of holding, on the scenario's wall clock. A candidate's single command
goes to every TRV unchanged, as Better Thermostat sends a group's command
to each of its TRVs; each valve turns it into its own flow.

The reference (:class:`IdealOracleAdapter`) starts from that same state
and commands each TRV on its own from there.
"""

from __future__ import annotations

from collections.abc import Sequence

from .actuator import Actuator, ActuatorParams
from .adapters.base import ControllerAdapter
from .adapters.oracle import IdealOracleAdapter
from .metrics import MetricValues
from .multi_trv_plant import MultiTrvPlant, TrvGroup, shared_holding_state, trv_group
from .plant import PlantParams
from .reporter import ScenarioResult
from .rooms import valve_of
from .runner import (
    ADAPTER_FACTORIES,
    ORACLE_RUNS,
    flow_temperature_at,
    held_room_temperature,
    oracle_objective,
    reference_metrics,
    run_from_holding,
)
from .scenarios import ScenarioConfig


def group_in(
    room: PlantParams, layout: str, valve: ActuatorParams | None = None
) -> TrvGroup:
    """Return the group of ``layout`` in ``room``.

    Every TRV has ``valve``, the scenario's valve where it names one, else
    the fitted room's (``rooms.valve_of``), else a linear one; the layout
    adds its deadbands on top.
    """
    return trv_group(room, valve or valve_of(room) or ActuatorParams(), layout)


def make_multi_trv_adapter(name: str, group: TrvGroup) -> ControllerAdapter:
    """Build a benchmark adapter for a multi-TRV room.

    A reference run's label (``runner.ORACLE_RUNS``) gives the reference
    with that objective, built for the group. Every other controller gets
    its default constructor, and one that runs differently for a group, as
    MPC v2 does, offers ``as_group()`` for the group's variant.
    """
    objective = oracle_objective(name)
    if objective is not None:
        return IdealOracleAdapter(plant_params=group.plant, objective=objective)
    adapter = ADAPTER_FACTORIES[name]()
    as_group = getattr(adapter, "as_group", None)
    return as_group() if callable(as_group) else adapter


class TrvGroupRun:
    """A group's plant and valves, for the shared drive loop."""

    def __init__(self, plant: MultiTrvPlant, actuators: Sequence[Actuator]) -> None:
        if len(actuators) != plant.params.n_trvs:
            raise ValueError(
                f"{len(actuators)} valves for {plant.params.n_trvs} radiators"
            )
        self._plant = plant
        self._actuators = tuple(actuators)

    @property
    def plant(self) -> MultiTrvPlant:
        """The simulated room and radiators, for a reference that reads them."""
        return self._plant

    @property
    def actuators(self) -> tuple[Actuator, ...]:
        """The simulated valves, one per radiator."""
        return self._actuators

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
        valve_percent_per_trv: Sequence[float] | None = None,
    ) -> None:
        commands = (
            [valve_percent] * len(self._actuators)
            if valve_percent_per_trv is None
            else list(valve_percent_per_trv)
        )
        if len(commands) != len(self._actuators):
            raise ValueError(
                f"{len(commands)} commands for {len(self._actuators)} TRVs"
            )
        flows = [
            actuator.apply(command)
            for actuator, command in zip(self._actuators, commands, strict=True)
        ]
        self._plant.step(
            dt_s,
            flows,
            T_outdoor,
            Q_K_per_min=Q_K_per_min,
            flow_temperature=flow_temperature,
            heat_delivered=heat_delivered,
        )


def start_group_holding(
    scenario: ScenarioConfig, group: TrvGroup
) -> tuple[TrvGroupRun, float]:
    """Return the group at the steady state ``scenario`` starts from, and its command.

    The room sits at :func:`runner.held_room_temperature` under the
    scenario's initial outdoor temperature, flow temperature and sun,
    every TRV at the one command that holds it
    (:func:`shared_holding_state`): a controller of the group that repeats
    the command returned keeps the state. Where no single command holds
    that temperature, the room starts next to it.
    """
    Q_solar = (
        scenario.solar_intensity_schedule(0.0) * scenario.solar_max_K_per_min
        if scenario.solar_intensity_schedule is not None
        else 0.0
    )
    state, command = shared_holding_state(
        group,
        held_room_temperature(scenario),
        scenario.outdoor_schedule(0.0),
        flow_temperature=flow_temperature_at(scenario, 0.0),
        Q_K_per_min=Q_solar,
    )
    actuators = [Actuator(valve) for valve in group.valves]
    for actuator in actuators:
        actuator.hold(command)
    return TrvGroupRun(MultiTrvPlant(group.plant, state), actuators), command


def run_multi_trv_scenario(
    adapter: ControllerAdapter,
    scenario: ScenarioConfig,
    group: TrvGroup,
    step_s: float = 30.0,
    learned_sensor: bool = False,
) -> ScenarioResult:
    """Run a scenario on a TRV group, as :func:`runner.run_scenario` on one radiator.

    Raises
    ------
    ValueError
        If ``step_s`` is not positive.
    """
    return run_from_holding(
        adapter,
        scenario,
        lambda s: start_group_holding(s, group),
        nominal_flow_temperature=group.plant.T_water,
        losses=group.plant,
        step_s=step_s,
        learned_sensor=learned_sensor,
    )


def run_group_reference(
    scenario: ScenarioConfig, group: TrvGroup, step_s: float = 30.0
) -> MetricValues:
    """Run the reference runs of ``scenario`` on ``group``; return what candidates are scored against."""
    return reference_metrics(
        run_multi_trv_scenario(
            make_multi_trv_adapter(label, group), scenario, group, step_s=step_s
        ).metrics
        for label in ORACLE_RUNS.values()
    )
