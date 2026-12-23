"""The quirk that runs for every device without a file of its own.

Eleven models carry a quirk module; everything else is driven by this
one, which makes it the most-executed quirk code in the field. Its two
halves are tested apart because they promise different things:

* the ``fix_*`` and ``override_*`` functions promise to do nothing —
  they hand the value back untouched and decline every override, so the
  standard path runs. A quirk that starts changing values here changes
  them for the whole install base;
* ``initial_tweak`` promises to put a freshly adopted device into a
  known state: calibration back to zero, child lock following the
  configuration, the device's own away detection off, and its window
  detection off once Better Thermostat watches a window or door sensor
  itself. Each of those is optional, independent, and must not take the
  others down when it fails.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.lock import LockState
from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.model_fixes import default as default_quirk
from custom_components.better_thermostat.model_fixes.types import (
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.const import CalibrationOutput
from custom_components.better_thermostat.utils.entry_schema import (
    TrvAdvanced,
    _parse_advanced,
)
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    release_device,
    trv_record,
)

ENTITY_ID = "climate.trv"
DEVICE_ID = "device-1"

CALIBRATION_ENTITY = "number.trv_local_temperature_calibration"
ADOPTED_OFFSET = "number.trv_temperatur_offset"
CHILD_LOCK_SWITCH = "switch.trv_child_lock"
CHILD_LOCK_LOCK = "lock.trv_child_lock"
WINDOW_SWITCH = "switch.trv_window_detection"
AWAY_SWITCH = "switch.trv_away_mode"
WINDOW_SENSOR = "binary_sensor.window"
DOOR_SENSOR = "binary_sensor.door"

# Which of ``initial_tweak``'s four lookups a keyword list belongs to.
_LOOKUP_BY_KEYWORD = {
    "local_temperature_calibration": "calibration",
    "child_lock": "child_lock",
    "window_detection": "window",
    "away_mode": "away",
}


def _thermostat(
    child_lock: bool | None = None,
    states=None,
    window_sensor: str | None = WINDOW_SENSOR,
    door_sensor: str | None = None,
):
    """Build a thermostat whose service calls are recorded, not executed.

    Parameters
    ----------
    child_lock : bool or None
        The configured child lock as the parsed settings carry it, or None for
        a configuration that carries no such setting.
    states : dict or None
        Current state string per entity ID; an entity left out of it
        reads as unknown to Home Assistant.
    window_sensor : str or None
        The window sensor Better Thermostat watches, if any.
    door_sensor : str or None
        The door sensor Better Thermostat watches, if any.

    Returns
    -------
    MagicMock
        A stand-in for the Better Thermostat climate entity instance.
    """
    states = states or {}
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Test BT"
    thermostat.context = None
    thermostat.window_sensor_entity_id = window_sensor
    thermostat.door_sensor_entity_id = door_sensor
    thermostat.hass = MagicMock()
    thermostat.hass.services.async_call = AsyncMock()
    thermostat.hass.states.get = lambda requested: (
        State(requested, states[requested]) if requested in states else None
    )
    advanced: TrvAdvanced = {} if child_lock is None else {"child_lock": child_lock}
    thermostat.real_trvs = {
        ENTITY_ID: trv_record(entity_id=ENTITY_ID, advanced=advanced)
    }
    return thermostat


def _registry(device_id=DEVICE_ID, known=True):
    """An entity registry answering for one entity.

    Parameters
    ----------
    device_id : str or None
        The device the entity belongs to, or None for an entity that
        belongs to no device.
    known : bool
        Whether the registry knows the entity at all.
    """
    if not known:
        return make_entity_registry()
    return make_entity_registry(make_registry_entry(ENTITY_ID, device_id=device_id))


def _discovering(**found):
    """Stand in for the device-entity lookup with a fixed outcome.

    Parameters
    ----------
    **found
        Entity ID per lookup name (``calibration``, ``child_lock``,
        ``window``, ``away``); a lookup left out finds nothing.
    """

    def _find(_registry, _device_id, _domains, keywords, owner=None):
        for keyword in keywords:
            lookup = _LOOKUP_BY_KEYWORD.get(keyword)
            if lookup is not None:
                return found.get(lookup)
        return None

    return _find


async def _run_tweak(thermostat, registry=None, **found):
    """Run initial_tweak against a fixed registry and lookup outcome."""
    with (
        patch.object(
            default_quirk.er, "async_get", return_value=registry or _registry()
        ),
        patch.object(
            default_quirk, "find_device_entity", side_effect=_discovering(**found)
        ),
        patch.object(
            default_quirk,
            "find_child_lock_entity",
            side_effect=lambda _registry, _device_id: found.get("child_lock"),
        ),
    ):
        await default_quirk.initial_tweak(thermostat, ENTITY_ID)


def _calls(thermostat):
    """Service calls the run recorded, as (domain, service, payload)."""
    return [
        (call.args[0], call.args[1], call.args[2])
        for call in thermostat.hass.services.async_call.await_args_list
    ]


class TestTheDefaultQuirkChangesNothing:
    """The passthrough half: values come back as they went in."""

    @pytest.mark.parametrize("calibration_offset", [0.0, -2.5, 7.0])
    def test_a_local_calibration_is_handed_back_untouched(self, calibration_offset):
        """The offset reaches the device as it was calculated."""
        assert (
            default_quirk.fix_local_calibration(
                _thermostat(), ENTITY_ID, calibration_offset
            )
            == calibration_offset
        )

    @pytest.mark.parametrize("temperature", [5.0, 21.5, 30.0])
    def test_a_target_temperature_is_handed_back_untouched(self, temperature):
        """The setpoint reaches the device as it was calculated."""
        assert (
            default_quirk.fix_target_temperature_calibration(
                _thermostat(), ENTITY_ID, temperature
            )
            == temperature
        )

    @pytest.mark.asyncio
    async def test_the_hvac_mode_write_is_not_overridden(self):
        """Declining the override is what lets the adapter write."""
        assert (
            await default_quirk.override_set_hvac_mode(_thermostat(), ENTITY_ID, "heat")
            is False
        )

    @pytest.mark.asyncio
    async def test_the_temperature_write_is_not_overridden(self):
        """Declining the override is what lets the adapter write."""
        assert (
            await default_quirk.override_set_temperature(_thermostat(), ENTITY_ID, 21.0)
            is False
        )

    def test_no_valve_override_is_offered(self):
        """The valve override is absent, not a declining one.

        Callers probe for it with ``getattr`` and read a hit as "this
        model drives its valve directly". A declining implementation
        here would answer that probe for every device on this module.
        """
        assert not hasattr(default_quirk, "override_set_valve")


class TestAdoptionNeedsADevice:
    """Without a device there is nothing on it to look up."""

    @pytest.mark.asyncio
    async def test_an_entity_the_registry_does_not_know_is_left_alone(self):
        """A YAML entity carries no registry row and no device."""
        thermostat = _thermostat(child_lock=True)

        await _run_tweak(
            thermostat,
            registry=_registry(known=False),
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
        )

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_an_entity_without_a_device_is_left_alone(self):
        """A registry row without a device has no siblings to find."""
        thermostat = _thermostat(child_lock=True)

        await _run_tweak(
            thermostat,
            registry=_registry(device_id=None),
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
        )

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_a_device_offering_none_of_the_helpers_is_left_alone(self):
        """Every step is optional, so a bare device gets no calls."""
        thermostat = _thermostat(child_lock=True)

        await _run_tweak(thermostat)

        assert _calls(thermostat) == []


class TestCalibrationStartsFromZero:
    """A device's own offset is cleared before BT starts writing one."""

    @pytest.mark.asyncio
    async def test_a_discovered_calibration_entity_is_reset(self):
        """The device's residual offset would otherwise add to BT's."""
        thermostat = _thermostat()

        await _run_tweak(thermostat, calibration=CALIBRATION_ENTITY)

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0})
        ]

    @pytest.mark.parametrize(
        ("device_class", "zero"),
        [("temperature", 32.0), ("temperature_delta", 0.0), (None, 0.0)],
    )
    @pytest.mark.asyncio
    async def test_a_number_published_in_fahrenheit_is_reset_to_its_zero(
        self, device_class, zero
    ):
        """A zero offset is a zero on the device, whatever the number publishes.

        Home Assistant publishes a Celsius ``temperature`` number on a
        Fahrenheit system as an absolute temperature, so the device's 0 K
        reads 32 °F there, and a 0 written to it would be -17.8 K. A number
        that counts a difference is reset to 0 in any unit.
        """
        thermostat = _thermostat()
        attributes = {"unit_of_measurement": "°F", "min": 25.7, "max": 38.3}
        if device_class is not None:
            attributes["device_class"] = device_class
        thermostat.hass.states.get = lambda requested: (
            State(requested, str(zero), attributes)
            if requested == CALIBRATION_ENTITY
            else None
        )

        await _run_tweak(thermostat, calibration=CALIBRATION_ENTITY)

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": zero})
        ]

    @pytest.mark.asyncio
    async def test_the_offset_entity_the_adapter_adopted_is_reset(self):
        """The offset entity calibration writes to is the one set back to 0."""
        thermostat = _thermostat(states={ADOPTED_OFFSET: "1.5"})
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED
        thermostat.real_trvs[
            ENTITY_ID
        ].local_temperature_calibration_entity = ADOPTED_OFFSET
        registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, device_id=DEVICE_ID),
            make_registry_entry(
                ADOPTED_OFFSET,
                device_id=DEVICE_ID,
                translation_key="temperature_offset",
            ),
        )

        await _run_tweak(thermostat, registry, calibration=CALIBRATION_ENTITY)

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": ADOPTED_OFFSET, "value": 0})
        ]

    @pytest.mark.parametrize(
        ("calibration", "mode", "offset_ignored", "is_reset"),
        [
            (CalibrationOutput.LOCAL_BASED, "default", False, True),
            (CalibrationOutput.HYBRID, "default", False, True),
            (CalibrationOutput.LOCAL_BASED, "no_calibration", False, False),
            (CalibrationOutput.HYBRID, "no_calibration", False, False),
            (CalibrationOutput.TARGET_TEMP_BASED, "default", False, False),
            (CalibrationOutput.TARGET_TEMP_BASED, "no_calibration", False, False),
            (CalibrationOutput.DIRECT_VALVE_BASED, "default", False, False),
            (CalibrationOutput.TARGET_TEMP_BASED, "default", True, True),
            (CalibrationOutput.TARGET_TEMP_BASED, "no_calibration", True, True),
        ],
    )
    @pytest.mark.asyncio
    async def test_an_adopted_offset_nothing_writes_stays_the_users(
        self, calibration, mode, offset_ignored, is_reset
    ):
        """An offset Better Thermostat does not write keeps the user's value.

        A TRV that ignores its offset is reset all the same, since its valve
        still acts on the stale value.
        """
        thermostat = _thermostat(states={ADOPTED_OFFSET: "-2.0"})
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.local_temperature_calibration_entity = ADOPTED_OFFSET
        trv.calibration = calibration
        trv.calibration_offset_ignored = offset_ignored
        trv.advanced["calibration_mode"] = mode
        registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, device_id=DEVICE_ID),
            make_registry_entry(ADOPTED_OFFSET, device_id=DEVICE_ID),
        )

        await _run_tweak(thermostat, registry)

        reset = ("number", "set_value", {"entity_id": ADOPTED_OFFSET, "value": 0})
        assert _calls(thermostat) == ([reset] if is_reset else [])

    @pytest.mark.parametrize(
        ("adopted", "entry"),
        [
            ("number.not_registered", None),
            (
                "select.trv_temperature_offset",
                make_registry_entry(
                    "select.trv_temperature_offset", device_id=DEVICE_ID
                ),
            ),
            (
                ADOPTED_OFFSET,
                make_registry_entry(ADOPTED_OFFSET, device_id="another-device"),
            ),
            (
                ADOPTED_OFFSET,
                make_registry_entry(
                    ADOPTED_OFFSET,
                    device_id=DEVICE_ID,
                    disabled_by=er.RegistryEntryDisabler.USER,
                ),
            ),
        ],
        ids=["unregistered", "select", "other_device", "disabled"],
    )
    @pytest.mark.asyncio
    async def test_an_adopted_entity_the_reset_cannot_write_falls_back(
        self, adopted, entry
    ):
        """Only an enabled number of the TRV's device takes the reset."""
        thermostat = _thermostat(states={CALIBRATION_ENTITY: "1.5"})
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED
        thermostat.real_trvs[ENTITY_ID].local_temperature_calibration_entity = adopted
        entries = [make_registry_entry(ENTITY_ID, device_id=DEVICE_ID)]
        if entry is not None:
            entries.append(entry)

        await _run_tweak(
            thermostat, make_entity_registry(*entries), calibration=CALIBRATION_ENTITY
        )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0})
        ]

    @pytest.mark.parametrize(
        ("calibration", "offset_ignored"),
        [
            (CalibrationOutput.LOCAL_BASED, False),
            (CalibrationOutput.TARGET_TEMP_BASED, True),
        ],
        ids=["offset_calibration", "offset_ignored"],
    )
    @pytest.mark.asyncio
    async def test_an_unavailable_offset_is_left_for_the_next_initialisation(
        self, calibration, offset_ignored
    ):
        """Home Assistant would drop the reset, so it is not sent but raised.

        That holds where the offset counts: on a TRV calibrated through it,
        and on one whose valve takes a stale offset the TRV is said to
        ignore. The child lock, window and away tweaks do not depend on the
        offset, and nothing else writes them, so they run before the raise.
        """
        thermostat = _thermostat(
            child_lock=True,
            states={
                CALIBRATION_ENTITY: STATE_UNAVAILABLE,
                CHILD_LOCK_SWITCH: STATE_OFF,
                WINDOW_SWITCH: STATE_ON,
                AWAY_SWITCH: STATE_ON,
            },
        )
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.calibration = calibration
        trv.calibration_offset_ignored = offset_ignored

        with pytest.raises(OffsetResetNotSentError, match=CALIBRATION_ENTITY):
            await _run_tweak(
                thermostat,
                calibration=CALIBRATION_ENTITY,
                child_lock=CHILD_LOCK_SWITCH,
                window=WINDOW_SWITCH,
                away=AWAY_SWITCH,
            )

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH}),
        ]

    @pytest.mark.asyncio
    async def test_an_unavailable_hybrid_offset_does_not_block_initialisation(self):
        """Hybrid falls back to the target temperature instead of waiting.

        The climate entity is live, so control can continue without the
        offset. Offset calibration still raises, which the test above holds.
        """
        thermostat = _thermostat(
            child_lock=True,
            states={
                CALIBRATION_ENTITY: STATE_UNAVAILABLE,
                CHILD_LOCK_SWITCH: STATE_OFF,
                WINDOW_SWITCH: STATE_ON,
                AWAY_SWITCH: STATE_ON,
            },
        )
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.HYBRID

        await _run_tweak(
            thermostat,
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
            window=WINDOW_SWITCH,
            away=AWAY_SWITCH,
        )

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH}),
        ]

    @pytest.mark.parametrize(
        "calibration",
        [
            None,
            CalibrationOutput.TARGET_TEMP_BASED,
            CalibrationOutput.DIRECT_VALVE_BASED,
        ],
        ids=["no_calibration", "target_temperature", "direct_valve"],
    )
    @pytest.mark.asyncio
    async def test_an_unavailable_offset_that_does_not_count_is_passed_over(
        self, calibration
    ):
        """A TRV not calibrated through its offset is driven without it.

        An orphaned offset entity Home Assistant restores as unavailable
        holds nothing up: the reset is not sent and nothing is raised, and
        the remaining tweaks run.
        """
        thermostat = _thermostat(
            child_lock=True,
            states={
                CALIBRATION_ENTITY: STATE_UNAVAILABLE,
                CHILD_LOCK_SWITCH: STATE_OFF,
            },
        )
        thermostat.real_trvs[ENTITY_ID].calibration = calibration

        await _run_tweak(
            thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
        )

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH})
        ]

    @pytest.mark.asyncio
    async def test_an_offset_that_returns_during_the_tweaks_is_reset(self):
        """The offset is read again before an unsent reset is raised.

        It may come back while the child lock, window and away tweaks are
        written, and its return then fires before anything could listen
        for it; the reset goes out instead.
        """
        states = {CALIBRATION_ENTITY: STATE_UNAVAILABLE, CHILD_LOCK_SWITCH: STATE_OFF}
        thermostat = _thermostat(child_lock=True, states=states)
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        async def offset_returns(*_args, **_kwargs):
            states[CALIBRATION_ENTITY] = "1.5"

        thermostat.hass.services.async_call.side_effect = offset_returns

        await _run_tweak(
            thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
        )

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
        ]

    @pytest.mark.asyncio
    async def test_a_refused_reset_of_a_returned_offset_is_raised(self):
        """A returned offset the device refuses to reset stays unsent.

        Startup then holds the TRV back and tries it again, as it does while
        the offset is unavailable.
        """
        states = {CALIBRATION_ENTITY: STATE_UNAVAILABLE, CHILD_LOCK_SWITCH: STATE_OFF}
        thermostat = _thermostat(child_lock=True, states=states)
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        async def offset_returns_then_refuses(domain, *_args, **_kwargs):
            if domain == "number":
                raise RuntimeError("refused")
            states[CALIBRATION_ENTITY] = "1.5"

        thermostat.hass.services.async_call.side_effect = offset_returns_then_refuses

        with pytest.raises(OffsetResetNotSentError, match=CALIBRATION_ENTITY):
            await _run_tweak(
                thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
            )

    @pytest.mark.asyncio
    async def test_a_refused_hybrid_reset_falls_back_to_the_target_temperature(self):
        """Hybrid keeps the TRV in control when a live offset refuses the reset."""
        thermostat = _thermostat(
            child_lock=True,
            states={CALIBRATION_ENTITY: "1.5", CHILD_LOCK_SWITCH: STATE_OFF},
        )
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.HYBRID

        async def refuses_the_offset(domain, *_args, **_kwargs):
            if domain == "number":
                raise RuntimeError("refused")

        thermostat.hass.services.async_call.side_effect = refuses_the_offset

        await _run_tweak(
            thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
        )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
        ]

    @pytest.mark.asyncio
    async def test_a_refused_reset_that_counts_is_sent_again_and_raised(self):
        """An available offset the device refuses is not left stale.

        Where the offset counts, the reset is sent once more after the other
        tweaks, and raised when the device refuses it again, so startup holds
        the TRV back.
        """
        thermostat = _thermostat(
            child_lock=True,
            states={CALIBRATION_ENTITY: "1.5", CHILD_LOCK_SWITCH: STATE_OFF},
        )
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        async def refuses_the_offset(domain, *_args, **_kwargs):
            if domain == "number":
                raise RuntimeError("refused")

        thermostat.hass.services.async_call.side_effect = refuses_the_offset

        with pytest.raises(OffsetResetNotSentError, match=CALIBRATION_ENTITY):
            await _run_tweak(
                thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
            )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
        ]

    @pytest.mark.asyncio
    async def test_a_refused_reset_taken_on_the_second_send_is_not_raised(self):
        """A device that takes the reset sent again lets the TRV start."""
        thermostat = _thermostat(
            child_lock=True,
            states={CALIBRATION_ENTITY: "1.5", CHILD_LOCK_SWITCH: STATE_OFF},
        )
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED
        thermostat.hass.services.async_call = AsyncMock(
            side_effect=[RuntimeError("refused"), None, None]
        )

        await _run_tweak(
            thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
        )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
        ]

    @pytest.mark.asyncio
    async def test_a_returned_offset_of_a_trv_on_a_bound_sensor_is_left(self):
        """A remote sensor bound while the tweaks ran keeps the user's offset."""
        states = {CALIBRATION_ENTITY: STATE_UNAVAILABLE, CHILD_LOCK_SWITCH: STATE_OFF}
        thermostat = _thermostat(child_lock=True, states=states)
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        async def offset_returns(*_args, **_kwargs):
            states[CALIBRATION_ENTITY] = "1.5"

        thermostat.hass.services.async_call.side_effect = offset_returns

        with patch.object(
            default_quirk,
            "defers_to_bound_sensor",
            autospec=True,
            side_effect=[False, True],
        ):
            await _run_tweak(
                thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
            )

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH})
        ]

    @pytest.mark.asyncio
    async def test_an_offset_that_returns_for_a_released_device_is_left(self):
        """A device released during the last tweak gets no reset written."""
        states = {CALIBRATION_ENTITY: STATE_UNAVAILABLE, AWAY_SWITCH: STATE_ON}
        thermostat = _thermostat(states=states)
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        async def offset_returns_and_device_released(*_args, **_kwargs):
            states[CALIBRATION_ENTITY] = "1.5"
            release_device(thermostat, ENTITY_ID, RELEASE_SCOPES[0])

        thermostat.hass.services.async_call.side_effect = (
            offset_returns_and_device_released
        )

        await _run_tweak(thermostat, calibration=CALIBRATION_ENTITY, away=AWAY_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH})
        ]

    @pytest.mark.asyncio
    async def test_a_tweak_run_again_writes_only_what_differs(self):
        """A retried initialisation leaves settings that already match alone."""
        thermostat = _thermostat(
            child_lock=True,
            states={
                CALIBRATION_ENTITY: STATE_UNAVAILABLE,
                CHILD_LOCK_SWITCH: STATE_ON,
                WINDOW_SWITCH: STATE_OFF,
                AWAY_SWITCH: STATE_OFF,
            },
        )
        thermostat.real_trvs[ENTITY_ID].calibration = CalibrationOutput.LOCAL_BASED

        with pytest.raises(OffsetResetNotSentError):
            await _run_tweak(
                thermostat,
                calibration=CALIBRATION_ENTITY,
                child_lock=CHILD_LOCK_SWITCH,
                window=WINDOW_SWITCH,
                away=AWAY_SWITCH,
            )

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_an_offset_without_a_reading_yet_is_reset(self):
        """An entity that reports unknown is available and takes the reset."""
        thermostat = _thermostat(states={CALIBRATION_ENTITY: STATE_UNKNOWN})

        await _run_tweak(thermostat, calibration=CALIBRATION_ENTITY)

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0})
        ]

    @pytest.mark.asyncio
    async def test_a_failing_reset_does_not_stop_the_remaining_steps(self):
        """One unavailable helper must not abort the adoption."""
        thermostat = _thermostat(child_lock=True, states={CHILD_LOCK_SWITCH: STATE_OFF})
        thermostat.hass.services.async_call = AsyncMock(
            side_effect=[RuntimeError("entity unavailable"), None]
        )

        await _run_tweak(
            thermostat, calibration=CALIBRATION_ENTITY, child_lock=CHILD_LOCK_SWITCH
        )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
        ]


class TestTheChildLockFollowsTheConfiguration:
    """The device's lock is brought to the configured state, once."""

    @pytest.mark.parametrize(
        ("configured", "current", "service"),
        [(True, STATE_OFF, "turn_on"), (False, STATE_ON, "turn_off")],
    )
    @pytest.mark.asyncio
    async def test_a_switch_away_from_the_configured_state_is_moved(
        self, configured, current, service
    ):
        """A Zigbee2MQTT child lock is a switch."""
        thermostat = _thermostat(
            child_lock=configured, states={CHILD_LOCK_SWITCH: current}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH)

        assert _calls(thermostat) == [
            ("switch", service, {"entity_id": CHILD_LOCK_SWITCH})
        ]

    @pytest.mark.parametrize(
        ("configured", "current"), [(True, STATE_ON), (False, STATE_OFF)]
    )
    @pytest.mark.asyncio
    async def test_a_switch_already_in_the_configured_state_is_left_alone(
        self, configured, current
    ):
        """Adoption does not write what the device already reports."""
        thermostat = _thermostat(
            child_lock=configured, states={CHILD_LOCK_SWITCH: current}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH)

        assert _calls(thermostat) == []

    @pytest.mark.parametrize(
        ("configured", "current", "service"),
        [
            (True, LockState.UNLOCKED.value, "lock"),
            (False, LockState.LOCKED.value, "unlock"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_lock_away_from_the_configured_state_is_moved(
        self, configured, current, service
    ):
        """Other ecosystems expose the same lock in the lock domain."""
        thermostat = _thermostat(
            child_lock=configured, states={CHILD_LOCK_LOCK: current}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_LOCK)

        assert _calls(thermostat) == [("lock", service, {"entity_id": CHILD_LOCK_LOCK})]

    @pytest.mark.parametrize(
        ("configured", "current"),
        [(True, LockState.LOCKED.value), (False, LockState.UNLOCKED.value)],
    )
    @pytest.mark.asyncio
    async def test_a_lock_already_in_the_configured_state_is_left_alone(
        self, configured, current
    ):
        """Adoption does not write what the device already reports."""
        thermostat = _thermostat(
            child_lock=configured, states={CHILD_LOCK_LOCK: current}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_LOCK)

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_an_unreadable_lock_entity_is_left_alone(self):
        """A helper that reports nothing yet is not written blindly."""
        thermostat = _thermostat(child_lock=True)

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH)

        assert _calls(thermostat) == []

    @pytest.mark.parametrize(
        ("stored", "current", "service"),
        [("false", STATE_ON, "turn_off"), ("true", STATE_OFF, "turn_on")],
    )
    @pytest.mark.asyncio
    async def test_a_stored_spelling_reads_as_the_options_flow_saves_it(
        self, stored, current, service
    ):
        """An older entry's ``"false"`` unlocks the device rather than locking it."""
        advanced = _parse_advanced({"child_lock": stored}, "")
        thermostat = _thermostat(
            child_lock=advanced.get("child_lock"), states={CHILD_LOCK_SWITCH: current}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH)

        assert _calls(thermostat) == [
            ("switch", service, {"entity_id": CHILD_LOCK_SWITCH})
        ]

    @pytest.mark.asyncio
    async def test_a_configuration_without_the_setting_looks_for_no_lock(self):
        """Nothing is assumed about a lock the user never configured."""
        thermostat = _thermostat(states={CHILD_LOCK_SWITCH: STATE_OFF})

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH)

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_a_failing_child_lock_write_does_not_stop_the_remaining_steps(self):
        """One unavailable helper must not abort the adoption."""
        thermostat = _thermostat(
            child_lock=True,
            states={CHILD_LOCK_SWITCH: STATE_OFF, WINDOW_SWITCH: STATE_ON},
        )
        thermostat.hass.services.async_call = AsyncMock(
            side_effect=[RuntimeError("entity unavailable"), None]
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_SWITCH, window=WINDOW_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
        ]


class TestTheDeviceStopsDetectingOnItsOwn:
    """Window and away detection are Better Thermostat's job, not the TRV's."""

    @pytest.mark.parametrize(
        ("lookup", "entity"), [("window", WINDOW_SWITCH), ("away", AWAY_SWITCH)]
    )
    @pytest.mark.asyncio
    async def test_an_enabled_detection_is_switched_off(self, lookup, entity):
        """Both detections would otherwise fight Better Thermostat's."""
        thermostat = _thermostat(states={entity: STATE_ON})

        await _run_tweak(thermostat, **{lookup: entity})

        assert _calls(thermostat) == [("switch", "turn_off", {"entity_id": entity})]

    @pytest.mark.parametrize(
        ("lookup", "entity"), [("window", WINDOW_SWITCH), ("away", AWAY_SWITCH)]
    )
    @pytest.mark.asyncio
    async def test_a_detection_already_off_is_left_alone(self, lookup, entity):
        """Adoption does not write what the device already reports."""
        thermostat = _thermostat(states={entity: STATE_OFF})

        await _run_tweak(thermostat, **{lookup: entity})

        assert _calls(thermostat) == []

    @pytest.mark.parametrize(
        ("lookup", "entity"), [("window", WINDOW_SWITCH), ("away", AWAY_SWITCH)]
    )
    @pytest.mark.asyncio
    async def test_an_unreadable_detection_is_left_alone(self, lookup, entity):
        """A helper that reports nothing yet is not written blindly."""
        thermostat = _thermostat()

        await _run_tweak(thermostat, **{lookup: entity})

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_a_failing_window_write_does_not_stop_the_away_step(self):
        """The two detections are independent of each other."""
        thermostat = _thermostat(
            states={WINDOW_SWITCH: STATE_ON, AWAY_SWITCH: STATE_ON}
        )
        thermostat.hass.services.async_call = AsyncMock(
            side_effect=[RuntimeError("entity unavailable"), None]
        )

        await _run_tweak(thermostat, window=WINDOW_SWITCH, away=AWAY_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH}),
        ]

    @pytest.mark.asyncio
    async def test_a_failing_away_write_is_swallowed(self):
        """The last step fails as quietly as the ones before it."""
        thermostat = _thermostat(states={AWAY_SWITCH: STATE_ON})
        thermostat.hass.services.async_call = AsyncMock(
            side_effect=RuntimeError("entity unavailable")
        )

        await _run_tweak(thermostat, away=AWAY_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH})
        ]


class TestTheWindowDetectionFollowsTheConfiguredSensors:
    """The device's window detection only gives way to a sensor BT watches."""

    @pytest.mark.parametrize(
        ("window_sensor", "door_sensor"),
        [(WINDOW_SENSOR, None), (None, DOOR_SENSOR), (WINDOW_SENSOR, DOOR_SENSOR)],
        ids=["window", "door", "both"],
    )
    @pytest.mark.asyncio
    async def test_a_watched_sensor_takes_over_from_the_device(
        self, window_sensor, door_sensor
    ):
        """Better Thermostat reacts to the opening, so the device need not."""
        thermostat = _thermostat(
            states={WINDOW_SWITCH: STATE_ON},
            window_sensor=window_sensor,
            door_sensor=door_sensor,
        )

        await _run_tweak(thermostat, window=WINDOW_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH})
        ]

    @pytest.mark.asyncio
    async def test_without_a_sensor_the_device_keeps_its_detection(self):
        """Nothing else in the room would notice an open window."""
        thermostat = _thermostat(
            states={WINDOW_SWITCH: STATE_ON}, window_sensor=None, door_sensor=None
        )

        await _run_tweak(thermostat, window=WINDOW_SWITCH)

        assert _calls(thermostat) == []

    @pytest.mark.asyncio
    async def test_without_a_sensor_the_away_detection_still_goes_off(self):
        """Only the window step depends on the configured sensors."""
        thermostat = _thermostat(
            states={WINDOW_SWITCH: STATE_ON, AWAY_SWITCH: STATE_ON},
            window_sensor=None,
            door_sensor=None,
        )

        await _run_tweak(thermostat, window=WINDOW_SWITCH, away=AWAY_SWITCH)

        assert _calls(thermostat) == [
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH})
        ]


class TestAdoptionRunsEveryStep:
    """A device offering all four helpers gets all four visited."""

    @pytest.mark.asyncio
    async def test_a_fully_equipped_device_is_brought_into_a_known_state(self):
        """One adoption, four independent commands, in order."""
        thermostat = _thermostat(
            child_lock=True,
            states={
                CHILD_LOCK_SWITCH: STATE_OFF,
                WINDOW_SWITCH: STATE_ON,
                AWAY_SWITCH: STATE_ON,
            },
        )

        await _run_tweak(
            thermostat,
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
            window=WINDOW_SWITCH,
            away=AWAY_SWITCH,
        )

        assert _calls(thermostat) == [
            ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
            ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
            ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
            ("switch", "turn_off", {"entity_id": AWAY_SWITCH}),
        ]

    @pytest.mark.asyncio
    async def test_every_step_waits_for_the_device_to_answer(self):
        """A refusal only reaches the caller when the call blocks.

        `ServiceRegistry.async_call` defaults to fire-and-forget and runs a
        failing handler in a background task. Without `blocking=True` the
        `except` around each step here can never see a device refuse, so the
        warnings below it would never be reached and adoption would report a
        device brought into a known state it never took.
        """
        thermostat = _thermostat(
            child_lock=True,
            states={
                CHILD_LOCK_SWITCH: STATE_OFF,
                WINDOW_SWITCH: STATE_ON,
                AWAY_SWITCH: STATE_ON,
            },
        )

        await _run_tweak(
            thermostat,
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
            window=WINDOW_SWITCH,
            away=AWAY_SWITCH,
        )

        waited = [
            (call.kwargs.get("blocking"), call.kwargs.get("context"))
            for call in thermostat.hass.services.async_call.await_args_list
        ]
        assert waited == [(True, thermostat.context)] * 4

    @pytest.mark.asyncio
    async def test_a_lock_step_waits_for_the_device_to_answer(self):
        """The lock branch is the one step the equipped-device run does not take."""
        thermostat = _thermostat(
            child_lock=True, states={CHILD_LOCK_LOCK: LockState.UNLOCKED}
        )

        await _run_tweak(thermostat, child_lock=CHILD_LOCK_LOCK)

        call = thermostat.hass.services.async_call.await_args_list[0]
        assert call.kwargs["blocking"] is True
        assert call.kwargs["context"] is thermostat.context


class TestAdoptionStopsAtTheRelease:
    """The devices can be released while one of the four steps is under way.

    That step's write completes, and the steps after it send nothing.
    """

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.parametrize(
        "released_by", [0, 1, 2], ids=["calibration", "lock", "window"]
    )
    @pytest.mark.asyncio
    async def test_the_steps_after_the_release_send_nothing(self, released_by, scope):
        """Every write up to the release goes out, and none after it."""
        thermostat = _thermostat(
            child_lock=True,
            states={
                CHILD_LOCK_SWITCH: STATE_OFF,
                WINDOW_SWITCH: STATE_ON,
                AWAY_SWITCH: STATE_ON,
            },
        )

        async def released_by_one_step(*_args, **_kwargs):
            if thermostat.hass.services.async_call.await_count == released_by + 1:
                release_device(thermostat, ENTITY_ID, scope)

        thermostat.hass.services.async_call = AsyncMock(
            side_effect=released_by_one_step
        )

        await _run_tweak(
            thermostat,
            calibration=CALIBRATION_ENTITY,
            child_lock=CHILD_LOCK_SWITCH,
            window=WINDOW_SWITCH,
            away=AWAY_SWITCH,
        )

        assert (
            _calls(thermostat)
            == [
                ("number", "set_value", {"entity_id": CALIBRATION_ENTITY, "value": 0}),
                ("switch", "turn_on", {"entity_id": CHILD_LOCK_SWITCH}),
                ("switch", "turn_off", {"entity_id": WINDOW_SWITCH}),
            ][: released_by + 1]
        )
