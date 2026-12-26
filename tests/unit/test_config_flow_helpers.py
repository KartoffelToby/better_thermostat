"""The config flow's helpers read stored and submitted values of any age.

An entry written by an older version, or a form Home Assistant redisplays
after an error, hands these helpers values in shapes the current flow never
produces itself: strings for booleans, a single thermostat instead of a list,
a missing tolerance, a retired ``balance_mode``. Each one has to come out as
the value the current flow would have stored.
"""

from collections.abc import Mapping
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import CONF_NAME, UnitOfTemperature
from homeassistant.core import State
import pytest
import voluptuous as vol

from custom_components.better_thermostat.adapters.base import DeviceChannels
from custom_components.better_thermostat.adapters.types import TrvAdapter
from custom_components.better_thermostat.config_flow import (
    _USER_FIELD_DEFAULTS,
    ConfigFlow,
    OptionsFlowHandler,
    _as_bool,
    _build_advanced_fields,
    _build_user_fields,
    _duration_dict_to_seconds,
    _load_adapter_info,
    _normalize_advanced_submission,
    _normalize_user_submission,
    _offset_selects_external_temperature,
    _prepare_advanced_context,
    _quirk_valve_support,
    _seconds_to_duration_dict,
    _stored_thermostats,
    _trv_supports_auto,
    _TrvDraft,
)
from custom_components.better_thermostat.utils.const import (
    CONF_CALIBRATION_MODE,
    CONF_HEAT_AUTO_SWAPPED,
    CONF_NO_OFF_SYSTEM_MODE,
    CONF_OFF_TEMPERATURE,
    CONF_TARGET_TEMP_MAX,
    CONF_TARGET_TEMP_MIN,
    CONF_TEMPERATURE_SENSOR,
    CONF_THERMOSTAT,
    CONF_TOLERANCE,
    CONF_WINDOW_OFF_DELAY,
    DEFAULT_CALIBRATION_MODE,
    TARGET_TEMP_BOUND_AUTO,
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.helpers import (
    configured_calibration_mode,
)

_MODULE = "custom_components.better_thermostat.config_flow"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("true", True),
        (" On ", True),
        ("1", True),
        ("false", False),
        ("off", False),
        ("0", False),
        ("", False),
        (1, True),
        (0, False),
    ],
)
def test_a_stored_flag_reads_as_the_boolean_it_spells(value, expected):
    assert _as_bool(value) is expected


def test_a_missing_flag_takes_the_default():
    assert _as_bool(None, default=True) is True


@pytest.mark.parametrize(
    ("duration", "seconds"),
    [
        (None, 0),
        (-5, 0),
        (90.7, 90),
        (float("nan"), 0),
        (float("inf"), 0),
        ({"minutes": 2, "seconds": 5}, 125),
        ({"minutes": "two"}, 0),
        ({"minutes": -2}, 0),
        ({"minutes": float("inf")}, 0),
        ("ninety", 0),
    ],
)
def test_a_delay_is_stored_as_whole_seconds_never_below_zero(duration, seconds):
    assert _duration_dict_to_seconds(duration) == seconds


def _offered_calibration_mode(stored):
    fields = _build_advanced_fields(
        sources=[stored],
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=False,
        has_auto=False,
        system_unit=UnitOfTemperature.CELSIUS,
    )
    marker = next(marker for marker in fields if marker == CONF_CALIBRATION_MODE)
    assert isinstance(marker, vol.Required)
    assert callable(marker.default)
    return marker.default()


def test_a_retired_pid_balance_mode_becomes_the_pid_calibration_mode():
    stored = {"balance_mode": "pid"}

    assert _offered_calibration_mode(stored) == CalibrationMode.PID_CALIBRATION.value
    assert stored == {"balance_mode": "pid"}


@pytest.mark.parametrize("balance_mode", ["heuristic", "none"])
def test_another_retired_balance_mode_falls_back_to_the_default_mode(balance_mode):
    stored = {"balance_mode": balance_mode}

    assert _offered_calibration_mode(stored) == DEFAULT_CALIBRATION_MODE.value
    assert stored == {"balance_mode": balance_mode}


def test_a_retired_balance_mode_leaves_a_chosen_calibration_mode_alone():
    stored = {"balance_mode": "heuristic", CONF_CALIBRATION_MODE: "tpi_calibration"}

    assert _offered_calibration_mode(stored) == "tpi_calibration"


def test_a_retired_pid_balance_mode_overrides_a_stored_calibration_mode():
    stored = {"balance_mode": "pid", CONF_CALIBRATION_MODE: "tpi_calibration"}

    assert _offered_calibration_mode(stored) == CalibrationMode.PID_CALIBRATION.value


def test_without_a_thermostat_there_is_no_auto_mode_to_offer():
    assert _trv_supports_auto(ConfigFlow(), None) is False


async def test_a_model_that_cannot_be_read_does_not_claim_valve_support():
    with patch(
        f"{_MODULE}.get_device_model", AsyncMock(side_effect=RuntimeError("no model"))
    ):
        assert await _quirk_valve_support(ConfigFlow(), "climate.trv") is False


async def test_a_thermostat_without_an_integration_reports_no_channels():
    with patch(f"{_MODULE}._quirk_valve_support", AsyncMock(return_value=False)):
        adapter, info = await _load_adapter_info(ConfigFlow(), None, "climate.trv")

    assert (adapter, info) == (None, DeviceChannels())


async def test_an_adapter_that_cannot_be_loaded_reports_no_channels():
    with (
        patch(
            f"{_MODULE}.load_adapter", autospec=True, side_effect=RuntimeError("gone")
        ),
        patch(f"{_MODULE}._quirk_valve_support", AsyncMock(return_value=False)),
    ):
        adapter, info = await _load_adapter_info(ConfigFlow(), "mqtt", "climate.trv")

    assert (adapter, info) == (None, DeviceChannels())


async def test_an_adapter_without_capabilities_reports_no_channels():
    adapter = MagicMock(spec=TrvAdapter)
    del adapter.get_info
    with patch(f"{_MODULE}._quirk_valve_support", AsyncMock(return_value=False)):
        loaded, info = await _load_adapter_info(
            ConfigFlow(), "mqtt", "climate.trv", existing_adapter=adapter
        )

    assert (loaded, info) == (adapter, DeviceChannels())


async def test_an_adapter_whose_capability_query_fails_reports_no_channels():
    failing_adapter = MagicMock(spec=TrvAdapter)
    failing_adapter.get_info.side_effect = RuntimeError("device offline")

    with patch(f"{_MODULE}._quirk_valve_support", AsyncMock(return_value=False)):
        _adapter, info = await _load_adapter_info(
            ConfigFlow(), "mqtt", "climate.trv", existing_adapter=failing_adapter
        )

    failing_adapter.get_info.assert_awaited_once()

    assert info == DeviceChannels()


def _spirit_offset_flow(state):
    flow = ConfigFlow()
    flow.hass = MagicMock()
    flow.hass.states.get = MagicMock(return_value=state)
    return flow


_RESERVED_OFFSET = State(
    "number.trv_offset", "-128", {"reserved_values": {"-128": "External temperature"}}
)


def _device_model(registry_model=None):
    """Resolve a model the way get_device_model does, from a stubbed registry."""

    async def resolve(_flow, _entity_id, *, configured_model=None):
        return registry_model or configured_model or "generic"

    return AsyncMock(side_effect=resolve)


@pytest.mark.parametrize(
    ("integration", "model", "expected"),
    [
        ("zwave_js", "Spirit", True),
        ("zwave_js", "ZWA021", True),
        ("zwave_js", "Generic TRV", False),
        ("mqtt", "Spirit", False),
    ],
)
async def test_only_a_zwave_spirit_offset_selects_the_external_temperature(
    integration, model, expected
):
    flow = _spirit_offset_flow(_RESERVED_OFFSET)
    trv = _TrvDraft(
        entity_id="climate.trv",
        integration=integration,
        adapter=None,
        stored={"model": model},
    )
    with (
        patch(f"{_MODULE}.get_device_model", _device_model()),
        patch(
            f"{_MODULE}.find_local_calibration_entity",
            AsyncMock(return_value="number.trv_offset"),
        ),
    ):
        assert await _offset_selects_external_temperature(flow, trv) is expected


@pytest.mark.parametrize(
    ("stored", "registry_model", "expected"),
    [
        ({"model": "generic"}, "Spirit", True),
        ({"model": "Spirit"}, None, True),
        ({}, None, False),
    ],
)
async def test_the_registry_model_wins_and_the_stored_model_is_the_fallback(
    stored, registry_model, expected
):
    flow = _spirit_offset_flow(_RESERVED_OFFSET)
    trv = _TrvDraft(
        entity_id="climate.trv", integration="zwave_js", adapter=None, stored=stored
    )
    with (
        patch(f"{_MODULE}.get_device_model", _device_model(registry_model)) as model,
        patch(
            f"{_MODULE}.find_local_calibration_entity",
            AsyncMock(return_value="number.trv_offset"),
        ),
    ):
        assert await _offset_selects_external_temperature(flow, trv) is expected

    model.assert_awaited_once_with(
        flow, "climate.trv", configured_model=stored.get("model")
    )


@pytest.mark.parametrize(
    ("offset_entity", "state"),
    [
        (None, _RESERVED_OFFSET),
        ("number.trv_offset", None),
        (
            "number.trv_offset",
            State(
                "number.trv_offset",
                "unavailable",
                {"reserved_values": {"-128": "External temperature"}},
            ),
        ),
    ],
)
async def test_a_spirit_offset_that_cannot_be_read_selects_nothing(
    offset_entity, state
):
    flow = _spirit_offset_flow(state)
    trv = _TrvDraft(
        entity_id="climate.trv",
        integration="zwave_js",
        adapter=None,
        stored={"model": "Spirit"},
    )
    with (
        patch(f"{_MODULE}.get_device_model", _device_model()),
        patch(
            f"{_MODULE}.find_local_calibration_entity",
            AsyncMock(return_value=offset_entity),
        ),
    ):
        assert await _offset_selects_external_temperature(flow, trv) is False


@pytest.mark.parametrize(
    ("calibration_value", "reserved", "new_entry", "expected"),
    [
        ("-128", True, True, CalibrationMode.NO_CALIBRATION),
        ("0", True, True, DEFAULT_CALIBRATION_MODE),
        ("-128", False, True, DEFAULT_CALIBRATION_MODE),
        ("-128", True, False, DEFAULT_CALIBRATION_MODE),
    ],
)
async def test_new_spirit_entry_defaults_to_no_calibration_only_for_reserved_offset(
    calibration_value, reserved, new_entry, expected
):
    flow = ConfigFlow()
    flow.hass = MagicMock()
    flow.hass.states.get = MagicMock(
        return_value=State(
            "number.trv_offset",
            calibration_value,
            {"reserved_values": {"-128": "External temperature"}} if reserved else {},
        )
    )
    trv = _TrvDraft(
        entity_id="climate.trv",
        integration="zwave_js",
        adapter=None,
        stored={"model": "Spirit"},
    )
    with (
        patch(
            f"{_MODULE}._load_adapter_info",
            AsyncMock(return_value=(None, DeviceChannels(offset_write=True))),
        ),
        patch(f"{_MODULE}.regulates_on_bound_sensor", return_value=False),
        patch(f"{_MODULE}._trv_supports_auto", return_value=False),
        patch(f"{_MODULE}.get_device_model", _device_model()),
        patch(
            f"{_MODULE}.find_local_calibration_entity",
            AsyncMock(return_value="number.trv_offset"),
        ),
    ):
        context = await _prepare_advanced_context(flow, trv, new_entry=new_entry)

    assert context.default_calibration_mode is expected


@pytest.mark.parametrize(
    ("submitted_mode", "expected"),
    [
        (None, CalibrationMode.NO_CALIBRATION.value),
        (CalibrationMode.DEFAULT.value, CalibrationMode.DEFAULT.value),
    ],
)
def test_new_spirit_default_is_persisted_without_overriding_a_user_choice(
    submitted_mode, expected
):
    submitted = (
        {} if submitted_mode is None else {CONF_CALIBRATION_MODE: submitted_mode}
    )
    advanced = _normalize_advanced_submission(
        submitted,
        default_calibration=CalibrationOutput.LOCAL_BASED,
        default_calibration_mode=CalibrationMode.NO_CALIBRATION,
        homematic=False,
        has_auto=False,
    )

    assert advanced[CONF_CALIBRATION_MODE] == expected


def _default_of(fields, key):
    return next(marker.default() for marker in fields if marker == key)


@pytest.mark.parametrize(
    ("source", "expected"),
    [(None, CalibrationMode.NO_CALIBRATION.value), ("default", "default")],
)
def test_no_calibration_default_does_not_override_a_saved_or_submitted_mode(
    source, expected
):
    fields = _build_advanced_fields(
        sources=({"calibration_mode": source} if source is not None else {},),
        default_calibration=CalibrationOutput.LOCAL_BASED,
        default_calibration_mode=CalibrationMode.NO_CALIBRATION,
        homematic=False,
        has_auto=False,
        channels=DeviceChannels(offset_write=True),
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert _default_of(fields, CONF_CALIBRATION_MODE) == expected


def test_a_stored_value_the_form_cannot_show_is_offered_as_its_default():
    """A tolerance or threshold that does not parse is replaced, not shown."""
    fields = _build_user_fields(
        mode="update",
        current={CONF_TOLERANCE: "warm", CONF_OFF_TEMPERATURE: "cold"},
        system_unit="°C",
    )

    assert _default_of(fields, CONF_TOLERANCE) == _USER_FIELD_DEFAULTS[CONF_TOLERANCE]
    assert _default_of(fields, CONF_OFF_TEMPERATURE) == 20


def test_a_delay_stored_as_a_duration_is_offered_unchanged():
    stored = {"hours": 0, "minutes": 1, "seconds": 0}

    fields = _build_user_fields(
        mode="update", current={CONF_WINDOW_OFF_DELAY: stored}, system_unit="°C"
    )

    assert _default_of(fields, CONF_WINDOW_OFF_DELAY) == stored


def _submission(**overrides):
    return {CONF_NAME: "Room", CONF_TEMPERATURE_SENSOR: "sensor.temp"} | overrides


@pytest.mark.parametrize(
    ("heaters", "expected"),
    [
        (None, []),
        ("climate.trv", ["climate.trv"]),
        (
            [{"trv": "climate.a"}, {"trv": ""}, {"trv": "climate.b"}],
            ["climate.a", "climate.b"],
        ),
    ],
)
def test_the_thermostats_come_out_as_a_list_of_entity_ids(heaters, expected):
    normalized = _normalize_user_submission(
        _submission(**{CONF_THERMOSTAT: heaters}),
        mode="create",
        base=None,
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert normalized[CONF_THERMOSTAT] == expected


@pytest.mark.parametrize("value", [None, "warm"])
def test_a_cleared_threshold_and_tolerance_take_their_defaults(value):
    normalized = _normalize_user_submission(
        _submission(**{CONF_OFF_TEMPERATURE: value, CONF_TOLERANCE: value}),
        mode="create",
        base=None,
        system_unit="°C",
    )

    assert normalized[CONF_OFF_TEMPERATURE] == 20
    assert normalized[CONF_TOLERANCE] == _USER_FIELD_DEFAULTS[CONF_TOLERANCE]


@pytest.mark.parametrize("bound", [None, ""])
def test_a_missing_range_bound_is_stored_as_auto(bound):
    normalized = _normalize_user_submission(
        _submission(**{CONF_TARGET_TEMP_MIN: bound, CONF_TARGET_TEMP_MAX: bound}),
        mode="create",
        base=None,
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert normalized[CONF_TARGET_TEMP_MIN] == TARGET_TEMP_BOUND_AUTO
    assert normalized[CONF_TARGET_TEMP_MAX] == TARGET_TEMP_BOUND_AUTO


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, set()),
        ({CONF_THERMOSTAT: [{"advanced": {}}]}, {DEFAULT_CALIBRATION_MODE}),
        (
            {CONF_THERMOSTAT: [{"advanced": {CONF_CALIBRATION_MODE: None}}]},
            {DEFAULT_CALIBRATION_MODE},
        ),
        (
            {CONF_THERMOSTAT: [{"advanced": {CONF_CALIBRATION_MODE: 0}}]},
            {CalibrationMode.DEFAULT},
        ),
        (
            {
                CONF_THERMOSTAT: [
                    {"advanced": {CONF_CALIBRATION_MODE: " PID_Calibration "}}
                ]
            },
            {CalibrationMode.PID_CALIBRATION},
        ),
        ({CONF_THERMOSTAT: "climate.trv"}, set()),
        ({CONF_THERMOSTAT: ["climate.trv", {"advanced": None}]}, set()),
        ({CONF_THERMOSTAT: [{"advanced": {CONF_CALIBRATION_MODE: "retired"}}]}, set()),
        (
            {
                CONF_THERMOSTAT: [
                    {
                        "advanced": {
                            CONF_CALIBRATION_MODE: CalibrationMode.PID_CALIBRATION
                        }
                    }
                ]
            },
            {CalibrationMode.PID_CALIBRATION},
        ),
        (
            {
                CONF_THERMOSTAT: [
                    {"advanced": {CONF_CALIBRATION_MODE: "tpi_calibration"}}
                ]
            },
            {CalibrationMode.TPI_CALIBRATION},
        ),
    ],
)
def test_the_algorithms_in_use_are_read_from_any_stored_shape(config, expected):
    """A TRV counts with the mode it runs, the default when it names none."""
    assert OptionsFlowHandler._get_active_algorithms(config) == expected


@pytest.mark.parametrize(
    "stored",
    [{}, {CONF_CALIBRATION_MODE: 0}, {CONF_CALIBRATION_MODE: " TPI_Calibration "}],
)
def test_resaving_an_entry_in_the_same_mode_changes_no_algorithm(stored):
    """The form saves the mode the TRV already runs, so no sensor set changes.

    The dynamic sensors follow ``configured_calibration_mode``; comparing the
    stored entry the same way keeps a resave that writes the mode out in its
    canonical spelling from announcing a change.
    """
    mode = configured_calibration_mode(stored)
    assert mode is not None
    old = {CONF_THERMOSTAT: [{"advanced": stored}]}
    new = {CONF_THERMOSTAT: [{"advanced": {CONF_CALIBRATION_MODE: mode.value}}]}

    assert OptionsFlowHandler._get_active_algorithms(
        old
    ) == OptionsFlowHandler._get_active_algorithms(new)


@pytest.mark.parametrize(
    "stored", ["soon", "", None, -5, "-5", float("inf"), "inf", "nan"]
)
def test_a_delay_that_is_no_duration_is_offered_as_no_delay(stored):
    assert _seconds_to_duration_dict(stored) == {"hours": 0, "minutes": 0, "seconds": 0}


@pytest.mark.parametrize("stored", [100, 100.7, "100", "100.7", "1e2"])
def test_a_delay_is_offered_as_the_setup_reads_it(stored):
    """Saving the form unchanged keeps the whole seconds the setup runs on."""
    offered = _seconds_to_duration_dict(stored)

    assert offered == {"hours": 0, "minutes": 1, "seconds": 40}
    assert _duration_dict_to_seconds(offered) == 100


def test_a_range_bound_that_is_not_a_number_raises_no_range_error():
    """Only two numeric bounds can contradict each other."""
    errors: dict[str, str] = {}

    _normalize_user_submission(
        _submission(**{CONF_TARGET_TEMP_MIN: "cold", CONF_TARGET_TEMP_MAX: "15"}),
        mode="create",
        base=None,
        errors=errors,
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert errors == {}


def test_a_choice_that_is_not_a_scalar_takes_its_default():
    advanced = _normalize_advanced_submission(
        {"calibration": ["local_calibration_based"], "calibration_mode": None},
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=False,
        has_auto=False,
    )

    assert advanced["calibration"] == "target_temp_based"
    assert advanced["calibration_mode"] is None
    assert "mpc_v2_plant_preset" not in advanced
    draft = _TrvDraft(
        entity_id="climate.trv", integration=None, adapter=None, stored={}
    )
    draft.advanced = advanced
    stored_advanced = draft.to_stored()["advanced"]
    assert isinstance(stored_advanced, Mapping)
    assert "mpc_v2_plant_preset" not in stored_advanced


def test_a_preset_list_keeps_only_preset_names():
    normalized = _normalize_user_submission(
        _submission(presets=["eco", 3]),
        mode="update",
        base=None,
        system_unit=UnitOfTemperature.CELSIUS,
    )
    assert normalized["presets"] == ["eco"]

    normalized = _normalize_user_submission(
        _submission(presets="eco"),
        mode="update",
        base=None,
        system_unit=UnitOfTemperature.CELSIUS,
    )
    assert normalized["presets"] is None


def test_a_thermostat_not_yet_through_its_advanced_step_is_stored_as_it_was():
    stored: dict[str, object] = {
        "trv": "climate.trv",
        "integration": "mqtt",
        "advanced": {"x": 1},
    }
    draft = _TrvDraft(
        entity_id="climate.trv", integration="mqtt", adapter=None, stored=stored
    )

    assert draft.to_stored() == stored | {"adapter": None}
    assert stored == {"trv": "climate.trv", "integration": "mqtt", "advanced": {"x": 1}}


def test_the_stored_advanced_options_of_a_draft_must_be_a_mapping():
    draft = _TrvDraft(
        entity_id="climate.trv",
        integration=None,
        adapter=None,
        stored={"advanced": "broken"},
    )

    assert draft.stored_advanced() is None


@pytest.mark.parametrize("value", [None, "climate.trv", {"trv": "climate.trv"}])
def test_an_entry_without_a_thermostat_list_has_no_stored_thermostats(value):
    assert _stored_thermostats(value) == {}


def test_only_stored_thermostats_with_an_entity_id_are_found():
    found: dict[str, object] = {"trv": "climate.a", "advanced": {}}

    assert _stored_thermostats([found, {"trv": ""}, {"trv": 5}, "climate.b"]) == {
        "climate.a": found
    }


@pytest.mark.parametrize("option", [CONF_NO_OFF_SYSTEM_MODE, CONF_HEAT_AUTO_SWAPPED])
@pytest.mark.parametrize("configured", [True, False])
def test_ramses_mode_options_are_always_disabled(configured, option):
    """A RAMSES zone takes neither setpoint-based OFF nor swapped modes."""
    advanced = _normalize_advanced_submission(
        {option: configured},
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=False,
        has_auto=False,
        ramses=True,
    )

    assert dict(advanced)[option] is False


@pytest.mark.parametrize("option", [CONF_NO_OFF_SYSTEM_MODE, CONF_HEAT_AUTO_SWAPPED])
@pytest.mark.parametrize("ramses", [True, False])
def test_ramses_mode_option_visibility(ramses, option):
    """Only non-RAMSES thermostats offer setpoint-based OFF and swapped modes."""
    fields = _build_advanced_fields(
        sources=[{option: True}],
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=False,
        has_auto=False,
        system_unit=UnitOfTemperature.CELSIUS,
        ramses=ramses,
    )

    assert any(marker == option for marker in fields) is not ramses


def test_no_advanced_field_carries_a_validation_message_of_its_own():
    """A field's error is voluptuous' own, not another field's name."""
    fields = _build_advanced_fields(
        sources=[{}],
        default_calibration=CalibrationOutput.TARGET_TEMP_BASED,
        homematic=False,
        has_auto=False,
        system_unit=UnitOfTemperature.CELSIUS,
    )

    assert {str(marker): marker.msg for marker in fields if marker.msg} == {}
