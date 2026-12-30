"""Shared builders for unit-test fixtures.

The canonical home of the recurring mock shapes: kernel inputs
(``make_snapshot``/``make_state``), the entity mock for the control path
(``make_bt``), the one for the reported state attributes
(``make_state_attributes_bt``) and the entity registry with its entries
(``make_registry_entry``/``make_entity_registry``). Tests import from here
instead of re-declaring the MagicMock shape per file.
"""

from __future__ import annotations

import ast
import asyncio
from collections import deque
from collections.abc import Callable, Mapping
import copy
from dataclasses import replace
from datetime import UTC, datetime
import functools
import inspect
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.helpers import entity_registry as er

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.decide import (
    KernelState,
    running_kernel_state,
)
from custom_components.better_thermostat.core.fsm import anomaly
from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    ContactRecovery,
    step as contact_recovery_step,
)
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.fsm.quiet_valve import (
    DEFAULT_TOLERANCE_KELVIN,
)
from custom_components.better_thermostat.core.recorder import FlightRecorder
from custom_components.better_thermostat.core.snapshot import (
    HvacMode as CoreHvacMode,
    ObserverReading,
    ThermalEvidence,
    TrvReported,
    WorldSnapshot,
)
from custom_components.better_thermostat.model_fixes import default as default_quirk
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.absence import RoomAbsence
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.command_context import CommandContexts
from custom_components.better_thermostat.utils.const import (
    GENERIC_MODEL,
    CalibrationMode,
)
from custom_components.better_thermostat.utils.controlling import TaskManager
from custom_components.better_thermostat.utils.preset_manager import PresetManager
from custom_components.better_thermostat.utils.target_changes import ChangeLog
from custom_components.better_thermostat.utils.telemetry import CalibrationBalance
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatingCycle,
    HeatingStats,
    LossCycle,
    LossStats,
)
from custom_components.better_thermostat.utils.write_log import RoomWriteLogs
from tests import stub_adapter

DEFAULT_TRV_ID = "climate.trv"
DEFAULT_CONFIG_ENTRY_ID = "config_entry_1"
DEFAULT_DEVICE_ID = "device_1"


def make_state(**overrides) -> KernelState:
    """Return a post-startup KernelState; overridable per test.

    Parameters
    ----------
    **overrides
        Field values applied via ``dataclasses.replace``.

    Returns
    -------
    KernelState
        A running kernel state with the requested overrides.
    """
    return replace(running_kernel_state(), **overrides)


def make_snapshot(**overrides) -> WorldSnapshot:
    """Return a heating-mode snapshot with two TRVs; overridable per test.

    Parameters
    ----------
    **overrides
        Field values that replace the snapshot defaults.

    Returns
    -------
    WorldSnapshot
        A heating-mode snapshot with the requested overrides.
    """
    defaults = {
        "now": datetime(2026, 1, 2, 8, 30, tzinfo=UTC),
        "now_monotonic": 1000.0,
        "heat_target_temperature": 21.0,
        "hvac_mode": CoreHvacMode.HEAT,
        "room_temperature": 19.5,
        "call_for_heat": True,
        "tolerance": 0.3,
        "trvs": {
            "climate.trv1": TrvReported(entity_id="climate.trv1"),
            "climate.trv2": TrvReported(entity_id="climate.trv2"),
        },
    }
    defaults.update(overrides)
    return WorldSnapshot(**defaults)


PASSIVE_COOLING_KELVIN_PER_MIN = -0.0023
LOSS_ROOM_TARGET = 21.5
LOSS_ROOM_TEMPERATURE = 21.1
LOSS_ROOM_TRVS = ("climate.trv1", "climate.trv2")


def make_loss_room_snapshot(
    *,
    now_monotonic: float,
    disturbance_shift_kelvin_per_min: float,
    cooling_residual_kelvin_per_min: float | None,
    room_temperature: float = LOSS_ROOM_TEMPERATURE,
    normalised_innovation: float = 0.0,
    disturbance_at_bound: bool = False,
    demand: bool = False,
    delivery: bool = False,
) -> WorldSnapshot:
    """Return a snapshot of a room below its target the observer reads.

    The room cools at ``PASSIVE_COOLING_KELVIN_PER_MIN`` plus the cooling
    residual. Both TRVs are asked for heat when ``demand`` holds and stand
    hot above the room when ``delivery`` holds.

    Parameters
    ----------
    now_monotonic : float
        Monotonic timestamp of the snapshot.
    disturbance_shift_kelvin_per_min : float
        Observer disturbance; its slow baseline is zero.
    cooling_residual_kelvin_per_min : float | None
        The room's cooling over the last hour less the expected one,
        ``None`` when not known.
    room_temperature : float, optional
        Room temperature in degrees Celsius.
    normalised_innovation : float, optional
        Observer innovation in standard deviations.
    disturbance_at_bound : bool, optional
        Whether the observer disturbance sits at its bound.
    demand : bool, optional
        Whether both TRVs report a fully open valve.
    delivery : bool, optional
        Whether both TRVs report a radiator hot above the room.

    Returns
    -------
    WorldSnapshot
        The room's snapshot.
    """
    residual = cooling_residual_kelvin_per_min or 0.0
    trv_temperature = room_temperature + (5.0 if delivery else 0.0)
    return make_snapshot(
        now_monotonic=now_monotonic,
        heat_target_temperature=LOSS_ROOM_TARGET,
        room_temperature=room_temperature,
        temperature_slope=PASSIVE_COOLING_KELVIN_PER_MIN + residual,
        trvs={
            entity_id: TrvReported(
                entity_id=entity_id,
                valve_percent=100.0 if demand else 0.0,
                raw_temperature=trv_temperature,
                raw_temperature_slope_kelvin_per_min=0.0,
            )
            for entity_id in LOSS_ROOM_TRVS
        },
        thermal_evidence=ThermalEvidence(
            cooling_residual_kelvin_per_min=cooling_residual_kelvin_per_min,
            expected_passive_slope_kelvin_per_min=PASSIVE_COOLING_KELVIN_PER_MIN,
            observer=ObserverReading(
                age_seconds=30.0,
                normalised_innovation=normalised_innovation,
                disturbance_kelvin_per_min=disturbance_shift_kelvin_per_min,
                disturbance_at_bound=disturbance_at_bound,
                room_time_constant_minutes=900.0,
                disturbance_baseline_kelvin_per_min=0.0,
            ),
        ),
    )


def step_loss_watch(
    state: anomaly.AnomalyState, snapshot: WorldSnapshot
) -> tuple[anomaly.AnomalyState, anomaly.ParasiticLossWatch]:
    """Step the anomaly region on a heated room and read the loss watch.

    Parameters
    ----------
    state : anomaly.AnomalyState
        Anomaly region state before the snapshot.
    snapshot : WorldSnapshot
        Snapshot of a room under Better Thermostat's control.

    Returns
    -------
    tuple[anomaly.AnomalyState, anomaly.ParasiticLossWatch]
        The successor state and the watch the user sees.
    """
    stepped = anomaly.step(
        state,
        snapshot,
        control_mode=ControlMode.OPTIMAL,
        heating_blocked_by=None,
        contact_open=False,
        addressed_trvs=tuple(snapshot.trvs),
    )
    watch = anomaly.parasitic_loss_watch(
        stepped,
        snapshot,
        control_mode=ControlMode.OPTIMAL,
        heating_blocked_by=None,
        contact_open=False,
        addressed_trvs=tuple(snapshot.trvs),
    )
    return stepped, watch


# A TRV record of the generic model whose device takes every write; a test
# names the fields it is about.
trv_record = functools.partial(
    Trv, model=GENERIC_MODEL, adapter=stub_adapter, model_quirks=default_quirk
)


def make_trv(entity_id: str = DEFAULT_TRV_ID) -> Trv:
    """Return a Trv with the default model quirks.

    The default quirks pass calibration offsets and target temperatures
    through unchanged. A test that needs other values builds on the
    result with ``dataclasses.replace``.

    Parameters
    ----------
    entity_id : str
        Entity id for the built TRV.

    Returns
    -------
    Trv
        A TRV with the default quirks and the factory's defaults.
    """
    return trv_record(
        entity_id=entity_id,
        current_temperature=21.0,
        last_calibration=0.0,
        local_calibration_step=0.1,
        min_local_calibration=-5.0,
        max_local_calibration=5.0,
        target_temp_step=0.1,
        min_temp=5.0,
        max_temp=30.0,
    )


def make_calibration_balance(
    controller: CalibrationMode,
    debug: Mapping[str, object] | None = None,
    *,
    valve_percent: float = 0.0,
    apply_valve: bool = False,
) -> CalibrationBalance:
    """Return a calibration balance as the calibration ``controller`` writes it.

    Parameters
    ----------
    controller : CalibrationMode
        The calibration that wrote the balance.
    debug : Mapping[str, object] | None
        The debug payload of that calibration; empty when not given.
    valve_percent : float
        Device valve percentage the balance commands.
    apply_valve : bool
        Whether the TRV takes a direct valve write.

    Returns
    -------
    CalibrationBalance
        The balance, tagged with ``controller``.
    """
    return cast(
        "CalibrationBalance",
        {
            "valve_percent": valve_percent,
            "apply_valve": apply_valve,
            "controller": controller,
            "debug": {} if debug is None else dict(debug),
        },
    )


def _thermostat_state_names() -> frozenset[str]:
    """Return the state a BetterThermostat holds.

    That is every attribute the class assigns on ``self`` without a class
    default, every name its body declares without a value, and every
    property it defines. Each property derives from the entity's state,
    so a mock cannot answer one any more truthfully than the state itself.
    Methods and what Home Assistant's base classes define are left out.
    """
    source = Path(inspect.getfile(BetterThermostat)).read_text(encoding="utf-8")
    cls = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == BetterThermostat.__name__
    )
    names: set[str] = set()
    for node in cls.body:
        if isinstance(node, ast.AnnAssign) and node.value is None:
            if isinstance(node.target, ast.Name):
                names.add(node.target.id)
        elif isinstance(node, ast.FunctionDef) and isinstance(
            inspect.getattr_static(BetterThermostat, node.name, None), property
        ):
            names.add(node.name)
    for node in ast.walk(cls):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign | ast.AugAssign):
            targets = [node.target]
        else:
            continue
        names.update(
            target.attr
            for target in targets
            if isinstance(target, ast.Attribute)
            and isinstance(target.value, ast.Name)
            and target.value.id == "self"
            and not hasattr(BetterThermostat, target.attr)
        )
    return frozenset(names)


THERMOSTAT_STATE = _thermostat_state_names()


def _constructor_literals() -> dict[str, object]:
    """Return what ``BetterThermostat.__init__`` assigns as a plain literal.

    Only an assignment of ``None``, a number, a string, a bool or an empty
    container counts, so the value can be rebuilt without the arguments
    the constructor takes.
    """
    source = Path(inspect.getfile(BetterThermostat)).read_text(encoding="utf-8")
    cls = next(
        node
        for node in ast.parse(source).body
        if isinstance(node, ast.ClassDef) and node.name == BetterThermostat.__name__
    )
    init = next(
        node
        for node in cls.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    literals: dict[str, object] = {}
    for node in ast.walk(init):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
                and target.attr not in literals
            ):
                try:
                    literals[target.attr] = ast.literal_eval(value)
                except ValueError:
                    continue
    return literals


# Bookkeeping every constructed thermostat carries and no test leaves out
# on purpose: the stand-in answers these with the value the constructor
# assigns. Leaving one out exercises the same branch a fresh thermostat
# takes, so it hides no state the test forgot.
_CONSTRUCTOR_DEFAULTED = (
    "unavailable_sensors",
    "_outdoor_check_lock",
    "_temperature_filter_lock",
    "control_cycle_started_monotonic",
    "dispatched_control_cycle",
    "devices_released",
    "released_trvs",
    "heating_blocked_by",
    "announced_contact_open",
    "last_user_change_monotonic",
    "off_from_reported_minimum",
    "learning_paused",
    "learning_held",
    "learning_pause_changes",
    "heat_loss_rate",
    "_anomaly_followup_due",
    "_anomaly_followup_task",
    "_cooler_last_sent",
    "_saved_state",
    "context",
)
_CONSTRUCTOR_LITERALS = _constructor_literals()
STAND_IN_DEFAULTS: dict[str, Callable[[], object]] = {
    **{
        name: functools.partial(copy.copy, _CONSTRUCTOR_LITERALS[name])
        for name in _CONSTRUCTOR_DEFAULTED
    },
    # The tracker the constructor builds has learned no time constant yet.
    "cooling_time_constant_minutes": lambda: None,
    # The constructor arms no critical grace window: its end has passed.
    "_critical_grace_until": lambda: datetime.min.replace(tzinfo=UTC),
    # Built from config the constructor takes; these are the values of a
    # thermostat configured without a temperature step, a window sensor, an
    # availability guard, a presence source, a boost duration and a sleep
    # valve tolerance, before Home Assistant assigned it a unique id.
    "flight_recorder": FlightRecorder,
    "contact_recovery": ContactRecovery,
    "anomaly_evidence": AnomalyEvidenceTracker,
    "control_hold_changed": asyncio.Event,
    # The constructor builds a system clock; the stand-in's stands still.
    "clock": FakeClock,
    "command_contexts": CommandContexts,
    "target_changes": ChangeLog,
    "write_logs": RoomWriteLogs,
    "task_manager": TaskManager,
    "bt_target_temperature_step": lambda: None,
    "availability_guard_entity_id": lambda: None,
    "absence": RoomAbsence,
    "person_entity_ids": tuple,
    "presence_sensor_entity_ids": tuple,
    "window_sensor_entity_id": lambda: None,
    # A thermostat configured without a window and without a door sensor.
    "has_contact_sensor": lambda: False,
    "boost_duration_minutes": lambda: 0.0,
    "sleep_valve_tolerance_kelvin": lambda: DEFAULT_TOLERANCE_KELVIN,
    # A thermostat on no preset.
    "sleep_is_quiet": lambda: False,
    "control_thermostat_entity_id": lambda: None,
    "_unique_id": lambda: None,
}

# Names that only repeat another attribute, answered from it: the property
# ``unique_id`` and the config entry id the constructor copies from it, and
# ``native_current_temperature``, which publishes the room temperature.
_PROPERTY_SOURCES = {
    "unique_id": "_unique_id",
    "_config_entry_id": "_unique_id",
    "native_current_temperature": "room_temperature",
}


# Properties that only combine state the stand-in answers anyway: they are
# read off the entity's own code, so a test sets what they are made of.
_DERIVED_PROPERTIES = frozenset(
    {"airing_holds_learning", "lasting_learning_held", "learning_interval_held"}
)


# What holds the control loop on the entity; setting one wakes the loop.
_CONTROL_HOLDS = frozenset(
    {"ignore_states", "kernel_state", "in_maintenance", "startup_running"}
)


class NeverAiredRoom(SimpleNamespace):
    """A thermostat namespace whose room no contact ever opened.

    The learners then wait for ``learning_held`` alone, as they do on the
    entity.
    """

    learning_held: bool
    airing_holds_learning = False

    @property
    def lasting_learning_held(self) -> bool:
        """Return whether the learners of lasting values hold."""
        return self.learning_held

    @property
    def learning_interval_held(self) -> bool:
        """Return whether the time since the last cycle teaches nothing."""
        return self.learning_held


class ThermostatStandIn(MagicMock):
    """A BetterThermostat stand-in that refuses to invent state.

    A plain ``MagicMock`` answers an attribute nobody set with a truthy
    mock, so a missing ``in_maintenance`` reads as maintenance running and
    the test exercises a branch it never meant to. This stand-in raises
    for any state attribute or property the test did not set and still
    answers methods with mocks. Production reads thermostat state
    directly, so a test sets every attribute the path it drives reads.

    The exceptions are the attributes in ``STAND_IN_DEFAULTS``, which a
    thermostat holds from construction on: the stand-in answers them with
    the constructor's value, built fresh per stand-in. ``unique_id`` and
    ``_config_entry_id`` answer from ``_unique_id``, as the property and
    the constructor do. Its children are
    plain ``MagicMock``s, so ``bt.hass.config`` stays as permissive as
    before.
    """

    def __getattr__(self, name: str):
        """Refuse thermostat state the test did not set."""
        if (default := STAND_IN_DEFAULTS.get(name)) is not None:
            value = default()
            setattr(self, name, value)
            return value
        if (source := _PROPERTY_SOURCES.get(name)) is not None:
            return getattr(self, source)
        if name in _DERIVED_PROPERTIES:
            return getattr(BetterThermostat, name).fget(self)
        if name in THERMOSTAT_STATE:
            raise AttributeError(
                f"the stand-in has no {name!r}; set it on the stand-in "
                "instead of letting MagicMock invent a truthy value"
            )
        return super().__getattr__(name)

    def __setattr__(self, name: str, value: Any) -> None:
        """Set an attribute and wake a held control loop, as the entity does.

        On the entity, ``ignore_states`` and ``kernel_state`` set the event in
        their setters and the other holds derive from ``kernel_state``. A test
        sets the derived holds directly, so they wake the loop as well.
        """
        super().__setattr__(name, value)
        if name in _CONTROL_HOLDS:
            self.control_hold_changed.set()

    def _get_child_mock(self, **kw):
        """Build children as plain mocks; only the thermostat itself is strict.

        Under a ``spec``, a coroutine method of the spec class stays
        awaitable, as it does on a plain ``MagicMock(spec=...)``.
        """
        if kw.get("_new_name") in self.__dict__.get("_spec_asyncs", ()):
            return AsyncMock(**kw)
        return MagicMock(**kw)


RELEASE_SCOPES = ("room", "trv")
"""The two ways a device is the user's: with the room's devices, or on its own."""


def logged_writes(trv: Trv, channel: str) -> list[tuple[str, Any]]:
    """Return the outcome and the value of every entry on a write-log channel."""
    exported: Any = trv.write_log.export()
    return [
        (entry["event"], entry["value"])
        for entry in exported.get(channel, {}).get("entries", [])
    ]


def release_device(host: Any, entity_id: str, scope: str) -> None:
    """Hand ``entity_id`` to the user the way ``scope`` names.

    ``"room"`` turns on the room's Release devices switch, ``"trv"`` releases
    the TRV on its own and leaves every other TRV of the room controlled.
    """
    if scope == "room":
        host.devices_released = True
    else:
        host.released_trvs = {entity_id}


def aired_since(opened_at: float) -> ContactRecovery:
    """Return the recovery of a room whose contact opened then and stands open."""
    return contact_recovery_step(
        ContactRecovery(),
        ContactReading(reported_open=True, confirmed_open=True),
        opened_at,
    )


def make_bt(
    *,
    trv_ids: tuple[str, ...] = (DEFAULT_TRV_ID,),
    hvac_action=HVACAction.IDLE,
    room_temperature: float | None = 20.0,
    heat_target_temperature: float | None = 21.0,
    tolerance: float = 0.3,
) -> MagicMock:
    """Return the recurring entity mock: clock, kernel regions, queues, TRVs.

    Parameters
    ----------
    trv_ids : tuple of str
        Entity ids for the TRVs to build on the mock.
    hvac_action : HVACAction
        Initial HVAC action reported by the mock.
    room_temperature : float | None
        Current room temperature.
    heat_target_temperature : float | None
        Target temperature.
    tolerance : float
        Control tolerance band.

    Returns
    -------
    MagicMock
        The entity mock with clock, kernel regions, queues and TRVs.
    """
    bt = ThermostatStandIn()
    bt.name = "better_thermostat"
    bt.device_name = "Test BT"
    bt.tolerance = tolerance
    bt.hvac_action = hvac_action
    bt.room_temperature = room_temperature
    bt.heat_target_temperature = heat_target_temperature
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.window_sensor_entity_id = None
    bt.door_sensor_entity_id = None
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.window_open = False
    bt.call_for_heat = True
    bt.ignore_states = False
    bt.clock = FakeClock()
    bt.kernel_state = running_kernel_state()
    bt.control_queue_task = asyncio.Queue(maxsize=1)
    bt.window_queue_task = asyncio.Queue(maxsize=1)
    bt.real_trvs = {entity_id: make_trv(entity_id) for entity_id in trv_ids}
    return bt


def make_state_attributes_bt(**overrides) -> MagicMock:
    """Return the entity mock ``extra_state_attributes`` can be read from.

    The property JSON-encodes several of the values it reads, so the
    collections it serialises have to be real containers rather than
    MagicMock children.

    Parameters
    ----------
    **overrides
        Attribute values applied on top of the defaults.

    Returns
    -------
    MagicMock
        The entity mock with every attribute the property touches.
    """
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.window_open = False
    bt.heat_target_temperature = 21.0
    bt.target_offset = 0.0
    bt.heating_power_normalized = None
    bt.call_for_heat = True
    bt._current_humidity = None
    bt.humidity_sensor_entity_id = None
    bt.last_main_hvac_mode = HVACMode.HEAT
    bt.off_temperature = None
    bt.tolerance = 0.5
    bt.bt_target_temperature_step = 0.5
    bt.heating_power = 0.1
    bt.heat_loss_rate = 0.0
    bt.devices_errors = list[str]()
    bt.devices_states = dict[str, dict[str, str | None]]()
    bt.room_temperature_filtered = 20.5
    bt.degraded_mode = False
    bt.unavailable_sensors = list[str]()
    bt.real_trvs = dict[str, Trv]()
    bt.heating_cycles = deque[HeatingCycle]()
    bt.loss_cycles = deque[LossCycle]()
    bt.last_heating_power_stats = deque[HeatingStats]()
    bt.last_heat_loss_stats = deque[LossStats]()
    bt._preset_cool_temperatures = dict[str, float]()
    bt._preset_cool_temperature = None
    bt.preset_mgr = PresetManager(temperatures={})
    bt.door_open = False
    bt.has_contact_sensor = False
    bt.kernel_state = running_kernel_state()
    bt.clock = FakeClock()
    bt.temperature_slope = None
    for name, value in overrides.items():
        setattr(bt, name, value)
    return bt


def make_registry_entry(
    entity_id: str,
    *,
    unique_id: str | None = None,
    platform: str = "mqtt",
    config_entry_id: str | None = DEFAULT_CONFIG_ENTRY_ID,
    device_id: str | None = DEFAULT_DEVICE_ID,
    disabled_by: er.RegistryEntryDisabler | None = None,
    translation_key: str | None = None,
    original_name: str | None = None,
    original_device_class: str | None = None,
    device_class: str | None = None,
    unit_of_measurement: str | None = None,
) -> er.RegistryEntry:
    """Return a real entity registry entry; overridable per test.

    A ``MagicMock`` in its place answers every field it was not told
    about with a truthy mock, so ``disabled_by`` would read as disabled
    and a missing ``translation_key`` as a key that matches nothing. The
    real type answers ``None`` for both, as Home Assistant does.

    Parameters
    ----------
    entity_id : str
        Entity id of the entry; the entry derives its domain from it.
    unique_id : str | None
        Unique id; the entity id when not given.
    platform : str
        Integration that registered the entity.
    config_entry_id : str | None
        Config entry the entity belongs to.
    device_id : str | None
        Device the entity belongs to; ``None`` for an entity without one.
    disabled_by : er.RegistryEntryDisabler | None
        Who disabled the entity; ``None`` for an enabled one.
    translation_key : str | None
        The integration's language-independent name for the entity.
    original_name : str | None
        The name the integration gave the entity.
    original_device_class : str | None
        The device class the integration gave the entity.
    device_class : str | None
        The device class the user set.
    unit_of_measurement : str | None
        The unit the entity publishes its value in.

    Returns
    -------
    er.RegistryEntry
        The entry with the requested fields and HA's defaults otherwise.
    """
    return er.RegistryEntry(
        entity_id=entity_id,
        unique_id=unique_id if unique_id is not None else entity_id,
        platform=platform,
        capabilities=None,
        config_entry_id=config_entry_id,
        config_subentry_id=None,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        device_class=device_class,
        device_id=device_id,
        disabled_by=disabled_by,
        entity_category=None,
        has_entity_name=False,
        hidden_by=None,
        id=None,
        object_id_base=None,
        options=None,
        original_device_class=original_device_class,
        original_icon=None,
        original_name=original_name,
        suggested_object_id=None,
        supported_features=0,
        translation_key=translation_key,
        unit_of_measurement=unit_of_measurement,
    )


def make_entity_registry(*entries: er.RegistryEntry) -> MagicMock:
    """Return an entity registry holding ``entries``.

    The registry itself is a mock specced on ``er.EntityRegistry``, so a
    call outside its surface fails instead of answering with a mock. Its
    ``entities`` is HA's own container, so ``entities.values()``,
    ``entities.get()`` and ``async_entries_for_config_entry`` answer from
    the entries exactly as they do in Home Assistant, disabled ones
    included. ``async_get`` resolves an entity id through that container.

    Parameters
    ----------
    *entries : er.RegistryEntry
        The entries the registry holds, in registration order.

    Returns
    -------
    MagicMock
        The registry, answering from ``entries``.
    """
    items = er.EntityRegistryItems(MagicMock())
    for entry in entries:
        items[entry.entity_id] = entry
    registry = MagicMock(spec=er.EntityRegistry)
    registry.entities = items
    registry.async_get.side_effect = items.get
    return registry


async def wall_clock_wait(_hass: object, seconds: float) -> None:
    """Stand in for ``wait_for_ha_timer`` against a mocked ``hass``.

    A mocked ``hass`` runs no timer, so the wait would never end. This one
    waits the seconds on the event loop instead, which a test keeps short.
    """
    await asyncio.sleep(seconds)


OBSERVER_STEP_SECONDS = 300.0
RESTING_ROOM_TEMPERATURE = 20.0


def _commit_room_that_follows(
    tracker: AnomalyEvidenceTracker,
    now_monotonic: float,
    disturbance_kelvin_per_min: float,
) -> float:
    """Commit a room that moved by the disturbance since its last reading.

    The room is expected to hold its temperature, so its cooling residual
    settles on the disturbance: the room confirms the gain.
    """
    window = tracker._cooling_window
    room_temperature = (
        window[-1].room_temperature
        + disturbance_kelvin_per_min * (now_monotonic - window[-1].monotonic) / 60.0
        if window
        else RESTING_ROOM_TEMPERATURE
    )
    evidence, _ = tracker.observe_snapshot(
        now_monotonic=now_monotonic,
        room_temperature=room_temperature,
        room_temperature_filtered=room_temperature,
        outdoor_temperature=RESTING_ROOM_TEMPERATURE,
        temperature_slope_kelvin_per_min=None,
        heat_loss_rate_kelvin_per_min=1e-9,
        cooling_time_constant_minutes=None,
        trv_raw_temperatures={},
    )
    tracker.commit_cycle(
        make_snapshot(
            now_monotonic=now_monotonic,
            room_temperature=room_temperature,
            room_temperature_filtered=room_temperature,
            thermal_evidence=evidence,
        ),
        anomaly.AnomalyState(),
        addressed_trvs=(),
    )
    return room_temperature


def record_observer_step(
    tracker: AnomalyEvidenceTracker,
    *,
    now_monotonic: float,
    disturbance_kelvin_per_min: float,
    commanded_valve_percent: float | None,
    learning_held: bool = True,
    contact_open: bool = False,
    room_follows: bool = False,
) -> None:
    """Record one MPC v2 observer step of a quiet room.

    With ``learning_held`` the disturbance baseline stays where it is, so a
    fresh tracker reads the disturbance itself as the deviation. With
    ``room_follows`` the room's temperature moves by the disturbance and is
    committed, so the room confirms a heat gain; without it nothing is known
    about the room's cooling.
    """
    room_temperature = (
        _commit_room_that_follows(tracker, now_monotonic, disturbance_kelvin_per_min)
        if room_follows
        else RESTING_ROOM_TEMPERATURE
    )
    tracker.record_mpc_v2_diagnostics(
        now_monotonic=now_monotonic,
        room_temperature_hat=20.0,
        radiator_temperature_hat=20.0,
        disturbance_kelvin_per_min=disturbance_kelvin_per_min,
        disturbance_at_bound=False,
        normalised_innovation=0.0,
        room_time_constant_minutes=480.0,
        k_rad_room_per_min=0.001,
        k_loss_per_min=1.0 / 480.0,
        learning_held=learning_held,
        room_temperature=room_temperature,
        contact_open=contact_open,
        commanded_valve_percent=commanded_valve_percent,
    )


def record_at_rest(
    tracker: AnomalyEvidenceTracker,
    disturbance_kelvin_per_min: float,
    *,
    until_monotonic: float,
    hours: float = 8.0,
    learning_held: bool = True,
    room_follows: bool = False,
) -> float:
    """Record ``hours`` of control cycles with the valve shut, ending at ``until``.

    Eight hours bring the radiator to rest and let the smoothed deviation
    settle on the disturbance. A second call whose ``until_monotonic`` lies
    ``hours`` later goes on where the first one stopped.

    Returns
    -------
    float
        The monotonic time of the last step.
    """
    steps = round(hours * 3600.0 / OBSERVER_STEP_SECONDS)
    for index in range(steps):
        record_observer_step(
            tracker,
            now_monotonic=until_monotonic - (steps - 1 - index) * OBSERVER_STEP_SECONDS,
            disturbance_kelvin_per_min=disturbance_kelvin_per_min,
            commanded_valve_percent=0.0,
            learning_held=learning_held,
            room_follows=room_follows,
        )
    return until_monotonic
