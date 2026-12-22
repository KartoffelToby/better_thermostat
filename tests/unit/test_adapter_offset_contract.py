"""Every adapter answers a calibration offset write with a plain boolean.

The delegate keys the confirmation watchdog and the recorded intent on that
answer, so it has to separate "the write went out" from "this device has no
offset channel". A written offset cannot carry that: the legitimate value
0.0 reads the same as a device that wrote nothing.

The reads around that write answer to the same rule. Startup stores the
range and the granularity an adapter reports on the TRV record, and every
later write is clamped against them, so the three getters have one return
type and one answer for a device that declares nothing.
"""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.better_thermostat.adapters import (
    base,
    deconz,
    delegate,
    generic,
    mqtt,
    shelly,
    tado,
    zha,
    zwave_js,
)
from custom_components.better_thermostat.adapters.base import (
    wait_for_calibration_entity_or_timeout,
)
from custom_components.better_thermostat.utils import retry
from custom_components.better_thermostat.utils.const import CalibrationOutput
from custom_components.better_thermostat.utils.retry import DeviceCallTimeoutError
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    release_device,
    trv_record,
)

ENTITY_ID = "climate.trv"
CALIBRATION_ENTITY = "number.trv_local_temperature_calibration"
SELECT_CALIBRATION_ENTITY = "select.trv_local_temperature_calibration"
# A calibration select whose options sit on a 3 K grid, so a request that
# falls between two of them reaches the device as a neighbouring option.
SELECT_OPTIONS = ["-6.0k", "-3.0k", "0.0k", "3.0k", "6.0k"]

# Adapters that write through a discovered number entity, and therefore have
# an unsupported path when discovery found none.
ENTITY_ADAPTERS = (generic, mqtt, shelly, zha, zwave_js)
# Adapters whose offset rides on the ecosystem's own service call.
SERVICE_ADAPTERS = (deconz, tado)
# Calibration types that never put an offset on the wire.
NON_OFFSET_CALIBRATIONS = (
    CalibrationOutput.TARGET_TEMP_BASED,
    CalibrationOutput.DIRECT_VALVE_BASED,
)


def _mock_self(calibration_entity=CALIBRATION_ENTITY):
    """Build a thermostat whose service calls are recorded, not executed.

    Parameters
    ----------
    calibration_entity : str or None
        Entity ID of the discovered calibration number entity, or None to
        model a TRV for which discovery found none.

    Returns
    -------
    MagicMock
        A stand-in for the Better Thermostat climate entity instance.
    """
    mock_self = ThermostatStandIn()
    mock_self.device_name = "Test BT"
    mock_self.context = None
    mock_self.hass = MagicMock()
    mock_self.hass.services.async_call = AsyncMock()
    mock_self.hass.states.get = lambda requested: (
        State(CALIBRATION_ENTITY, "0.0", {"min": -5.0, "max": 5.0, "step": 0.5})
        if requested == CALIBRATION_ENTITY
        else State(ENTITY_ID, "heat", {"offset": 0.0, "offset_celsius": 0.0})
    )
    trv = trv_record(entity_id=ENTITY_ID, calibration=CalibrationOutput.LOCAL_BASED)
    trv.local_temperature_calibration_entity = calibration_entity
    trv.min_local_calibration = -5.0
    trv.max_local_calibration = 5.0
    mock_self.real_trvs = {ENTITY_ID: trv}
    return mock_self


class TestOffsetWriteReportsTrue:
    """A write that went out is reported as one, whatever value it carried."""

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.parametrize("calibration_offset", [0.0, -2.5])
    @pytest.mark.asyncio
    async def test_write_reports_true(self, adapter, calibration_offset):
        """The answer is True, not the offset that was written."""
        mock_self = _mock_self()

        result = await adapter.set_calibration_offset(
            mock_self, ENTITY_ID, calibration_offset
        )

        assert result is True
        assert mock_self.hass.services.async_call.await_count == 1

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.asyncio
    async def test_written_offset_is_recorded_as_the_command(self, adapter):
        """The value that went on the wire is kept apart from the answer."""
        mock_self = _mock_self()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.5)

        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -2.5


class TestOffsetBoundsComeFromTheCalibrationEntity:
    """The bounds an entity-backed adapter reports are the entity's own.

    The calibration control clamps its request against these, so an adapter
    that answers from a table instead of from the discovered entity lets the
    control aim at offsets the device will never take.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        ("getter", "expected"),
        [
            ("get_min_calibration_offset", -5.0),
            ("get_max_calibration_offset", 5.0),
            ("get_calibration_offset_step", 0.5),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_entity_attributes_are_what_is_reported(
        self, adapter, getter, expected
    ):
        """Each bound is read off the calibration entity that was discovered."""
        mock_self = _mock_self()

        assert await getattr(adapter, getter)(mock_self, ENTITY_ID) == expected


def _mock_self_with_select(options=SELECT_OPTIONS, reported="0.0k"):
    """Build a thermostat whose calibration entity is a select.

    Parameters
    ----------
    options : list of str
        Options the select entity offers, as it publishes them.
    reported : str
        The option the select currently reports as its state.

    Returns
    -------
    MagicMock
        A stand-in for the Better Thermostat climate entity instance.
    """
    mock_self = ThermostatStandIn()
    mock_self.device_name = "Test BT"
    mock_self.context = None
    mock_self.hass = MagicMock()
    mock_self.hass.services.async_call = AsyncMock()
    mock_self.hass.states.get = lambda requested: (
        State(SELECT_CALIBRATION_ENTITY, reported, {"options": list(options)})
        if requested == SELECT_CALIBRATION_ENTITY
        else State(ENTITY_ID, "heat", {})
    )
    trv = trv_record(entity_id=ENTITY_ID, calibration=CalibrationOutput.LOCAL_BASED)
    trv.local_temperature_calibration_entity = SELECT_CALIBRATION_ENTITY
    mock_self.real_trvs = {ENTITY_ID: trv}
    return mock_self


def _selected_option(mock_self):
    """Return the option the recorded service call carried."""
    return mock_self.hass.services.async_call.await_args.args[2]["option"]


def _called_service(mock_self):
    """Return the (domain, service) pair the recorded service call addressed."""
    return mock_self.hass.services.async_call.await_args.args[:2]


class TestSelectOffsetRecordsWhatItSelected:
    """A select write records the offset the chosen option carries.

    Discovery accepts a calibration helper in the ``number`` or the ``select``
    domain, so every adapter that writes through a discovered entity can be
    handed a select and has to address it as one. A select ignores
    ``number.set_value``, so a write sent there never reaches the device while
    still reporting success, and the offset control never converges.

    The confirmation compares the device's report against the recorded
    command, so a command that never went on the wire would leave the two
    permanently apart and re-assert the write every cycle.

    The service adapters are absent from this axis on purpose: their offset
    rides on the ecosystem's own service call and never addresses an entity.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_write_addresses_the_select_service(self, adapter):
        """The option goes out through the service a select answers to."""
        mock_self = _mock_self_with_select()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.0)

        assert _called_service(mock_self) == ("select", "select_option")

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_request_between_options_reaches_the_closest_one(self, adapter):
        """The option nearest the request is what the device is told."""
        mock_self = _mock_self_with_select()

        result = await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.0)

        assert result is True
        assert _selected_option(mock_self) == "-3.0k"

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_snapped_option_is_the_recorded_command(self, adapter):
        """The command is the snapped option's value, not the request."""
        mock_self = _mock_self_with_select()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.0)

        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -3.0

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_adapter_leaves_the_requested_intent_alone(self, adapter):
        """Recording the intent stays the delegate's business."""
        mock_self = _mock_self_with_select()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.0)

        assert mock_self.real_trvs[ENTITY_ID].last_calibration_requested is None

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_an_offered_option_is_recorded_as_it_is(self, adapter):
        """A request the select offers verbatim needs no correction."""
        mock_self = _mock_self_with_select()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -3.0)

        assert _selected_option(mock_self) == "-3.0k"
        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -3.0

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_option_format_decides_the_command(self, adapter):
        """An option carries one decimal, so that is what was commanded."""
        mock_self = _mock_self_with_select(options=["-2.3k", "-2.2k"])

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.26)

        assert _selected_option(mock_self) == "-2.3k"
        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -2.3

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_request_is_held_to_what_the_options_offer(self, adapter):
        """A request beyond the offered range reaches the outermost option."""
        mock_self = _mock_self_with_select()

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, -12.0)

        assert _selected_option(mock_self) == "-6.0k"
        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -6.0


class TestSelectOffsetIsReadBackAsKelvin:
    """The offset a select reports is read as the number its option carries.

    The confirmation and the calibration control both read this value back. An
    adapter that cannot parse the Kelvin suffix reads every select as 0.0 and
    keeps re-asserting a write the device already carries out.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_reported_option_is_read_as_its_offset(self, adapter):
        """The device's own option is what the reading reports."""
        mock_self = _mock_self_with_select(reported="-3.0k")

        assert await adapter.get_calibration_offset(mock_self, ENTITY_ID) == -3.0


class TestForcedZeroAddressesTheEntitysOwnDomain:
    """A calibration helper that never showed up is zeroed through its own service.

    The startup wait gives up after its retries and writes a zero to nudge the
    entity into reporting. That write is fire-and-forget, so a request sent to
    the wrong domain leaves no trace at all: the helper keeps its old offset
    and nothing says so.
    """

    @pytest.mark.parametrize(
        ("calibration_entity", "expected_service", "expected_payload"),
        [
            (
                CALIBRATION_ENTITY,
                ("number", "set_value"),
                {"entity_id": CALIBRATION_ENTITY, "value": 0},
            ),
            (
                SELECT_CALIBRATION_ENTITY,
                ("select", "select_option"),
                {"entity_id": SELECT_CALIBRATION_ENTITY, "option": "0.0k"},
            ),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_zero_goes_out_through_the_matching_service(
        self, calibration_entity, expected_service, expected_payload
    ):
        """Each domain is addressed through the service it answers to."""
        mock_self = _mock_self_with_select()
        mock_self.hass.states.get = lambda requested: State(
            calibration_entity, "unavailable", {"options": list(SELECT_OPTIONS)}
        )

        with patch(
            "custom_components.better_thermostat.adapters.base.asyncio.sleep",
            AsyncMock(),
        ):
            await base.wait_for_calibration_entity_or_timeout(
                mock_self, ENTITY_ID, calibration_entity
            )

        assert _called_service(mock_self) == expected_service
        assert mock_self.hass.services.async_call.await_args.args[2] == expected_payload

    @pytest.mark.asyncio
    async def test_a_select_without_options_is_told_the_kelvin_spelling_of_zero(self):
        """With no option list to go by, zero Kelvin is spelled out."""
        mock_self = _mock_self_with_select()
        mock_self.hass.states.get = lambda requested: None

        with patch(
            "custom_components.better_thermostat.adapters.base.asyncio.sleep",
            AsyncMock(),
        ):
            await base.wait_for_calibration_entity_or_timeout(
                mock_self, ENTITY_ID, SELECT_CALIBRATION_ENTITY
            )

        assert _selected_option(mock_self) == "0.0k"

    @pytest.mark.asyncio
    async def test_the_zero_option_the_device_offers_is_the_one_used(self):
        """A device that spells zero its own way is told its own spelling."""
        mock_self = _mock_self_with_select()
        mock_self.hass.states.get = lambda requested: State(
            SELECT_CALIBRATION_ENTITY, "unavailable", {"options": ["-3k", "0k", "3k"]}
        )

        with patch(
            "custom_components.better_thermostat.adapters.base.asyncio.sleep",
            AsyncMock(),
        ):
            await base.wait_for_calibration_entity_or_timeout(
                mock_self, ENTITY_ID, SELECT_CALIBRATION_ENTITY
            )

        assert _selected_option(mock_self) == "0k"

    @pytest.mark.asyncio
    async def test_a_number_published_as_fahrenheit_temperature_gets_its_zero(self):
        """The device's 0 K reads 32 °F on a Celsius ``temperature`` number.

        Home Assistant publishes the unit and device class of an entity that
        is unavailable as well, so the zero goes out in the published unit.
        """
        mock_self = _mock_self_with_select()
        mock_self.hass.states.get = lambda requested: State(
            CALIBRATION_ENTITY,
            "unavailable",
            {"unit_of_measurement": "°F", "device_class": "temperature"},
        )

        with patch(
            "custom_components.better_thermostat.adapters.base.asyncio.sleep",
            AsyncMock(),
        ):
            await base.wait_for_calibration_entity_or_timeout(
                mock_self, ENTITY_ID, CALIBRATION_ENTITY
            )

        assert mock_self.hass.services.async_call.await_args.args[2] == {
            "entity_id": CALIBRATION_ENTITY,
            "value": 32.0,
        }


class TestNoZeroForReleasedDevices:
    """The wait for the calibration helper takes up to 25 seconds.

    The devices can be released meanwhile, and the zero that ends the wait
    is not written to them then.
    """

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_release_during_the_wait_writes_no_zero(self, scope):
        """Released devices get no zero, also when the wait is what they interrupt."""
        mock_self = _mock_self_with_select()
        mock_self.hass.states.get = lambda requested: State(
            CALIBRATION_ENTITY, "unavailable", {}
        )
        waits = 0

        async def released_during_the_third_wait(_seconds):
            nonlocal waits
            waits += 1
            if waits == 3:
                release_device(mock_self, ENTITY_ID, scope)

        with patch(
            "custom_components.better_thermostat.adapters.base.asyncio.sleep",
            AsyncMock(side_effect=released_during_the_third_wait),
        ):
            await base.wait_for_calibration_entity_or_timeout(
                mock_self, ENTITY_ID, CALIBRATION_ENTITY
            )

        assert waits == 3
        mock_self.hass.services.async_call.assert_not_awaited()


def _mock_self_reporting(hvac_mode, last_hvac_mode):
    """Build a thermostat whose TRV reports ``hvac_mode`` after the offset write.

    Parameters
    ----------
    hvac_mode : str
        Mode the TRV entity reports once its offset was written.
    last_hvac_mode : str
        Mode Better Thermostat last sent the TRV.

    Returns
    -------
    ThermostatStandIn
        A stand-in for the Better Thermostat climate entity instance.
    """
    mock_self = _mock_self()
    mock_self.hass.states.get = lambda requested: (
        State(CALIBRATION_ENTITY, "0.0", {"min": -5.0, "max": 5.0, "step": 0.5})
        if requested == CALIBRATION_ENTITY
        else State(ENTITY_ID, hvac_mode, {})
    )
    mock_self.real_trvs[ENTITY_ID].last_hvac_mode = last_hvac_mode
    return mock_self


async def _write_offset_through_the_delegate(mock_self, adapter):
    """Write an offset the way the control cycle does, through the delegate.

    The delegate's guards for a disabled calibration entity and a bound
    sensor read registries the stand-in does not carry; neither applies to
    the TRV written here.
    """
    mock_self.real_trvs[ENTITY_ID].adapter = adapter
    with (
        patch.object(delegate, "calibration_entity_disabled", return_value=False),
        patch.object(delegate, "defers_to_bound_sensor", return_value=False),
    ):
        return await delegate.set_calibration_offset(mock_self, ENTITY_ID, -2.0)


class TestModeAfterAnOffsetWrite:
    """The mode follows an offset write only to a head that left it.

    Some heads drop out of their mode when their offset is written, and get
    the mode Better Thermostat last sent them back. A head still in that mode
    is not told it again, because a mode write makes some heads fall back to
    a setpoint of their own, which would then read as a press at the device.
    The mode goes out once the offset is written and recorded, so nothing
    that happens to the mode undoes the offset.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_head_still_in_its_mode_is_not_told_it_again(self, adapter):
        """Only the offset goes out to a head that kept its mode."""
        mock_self = _mock_self_reporting("heat_cool", last_hvac_mode="heat_cool")
        with (
            patch.object(delegate, "wait_for_ha_timer", AsyncMock()),
            patch.object(
                delegate, "write_hvac_mode", autospec=True, return_value=True
            ) as mode_write,
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        assert result is True
        mode_write.assert_not_awaited()

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_head_that_left_its_mode_gets_it_back(self, adapter):
        """The last mode sent goes out again to a head that reports another."""
        mock_self = _mock_self_reporting("auto", last_hvac_mode="heat")
        with (
            patch.object(delegate, "wait_for_ha_timer", AsyncMock()),
            patch.object(
                delegate, "write_hvac_mode", autospec=True, return_value=True
            ) as mode_write,
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        assert result is True
        mode_write.assert_awaited_once_with(mock_self, ENTITY_ID, "heat")

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_model_quirk_writes_the_mode_it_handles(self, adapter):
        """A quirk that handles the mode writes it, the adapter does not.

        Some models reach a mode through a preset and take the plain mode as
        something else, so the mode sent again goes the way the control
        cycle sends it.
        """
        mock_self = _mock_self_reporting("auto", last_hvac_mode="heat")
        quirk_mode_write = AsyncMock(return_value=True)
        mock_self.real_trvs[ENTITY_ID].model_quirks = SimpleNamespace(
            override_set_hvac_mode=quirk_mode_write
        )

        with (
            patch.object(delegate, "wait_for_ha_timer", AsyncMock()),
            patch.object(
                delegate, "set_hvac_mode", autospec=True, return_value=True
            ) as adapter_mode_write,
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        assert result is True
        quirk_mode_write.assert_awaited_once_with(mock_self, ENTITY_ID, "heat")
        adapter_mode_write.assert_not_awaited()

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_model_without_a_mode_quirk_gets_the_adapter_write(self, adapter):
        """The default quirk leaves the mode to the adapter's write."""
        mock_self = _mock_self_reporting("auto", last_hvac_mode="heat")

        with (
            patch.object(delegate, "wait_for_ha_timer", AsyncMock()),
            patch.object(
                delegate, "set_hvac_mode", autospec=True, return_value=True
            ) as adapter_mode_write,
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        assert result is True
        adapter_mode_write.assert_awaited_once_with(mock_self, ENTITY_ID, "heat")

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        "mode_error",
        [
            HomeAssistantError("preset refused"),
            DeviceCallTimeoutError("preset write timed out"),
        ],
        ids=["refused", "timed_out"],
    )
    @pytest.mark.asyncio
    async def test_a_failed_quirk_mode_write_keeps_the_offset_written(
        self, adapter, mode_error, caplog
    ):
        """A quirk's refused or unanswered mode call is logged, the offset still counts.

        The offset channel retries a write that raises, so an error from the
        mode sent after the offset would write the offset again.
        """
        mock_self = _mock_self_reporting("auto", last_hvac_mode="heat")
        mock_self.real_trvs[ENTITY_ID].model_quirks = SimpleNamespace(
            override_set_hvac_mode=AsyncMock(side_effect=mode_error)
        )

        with (
            patch.object(delegate, "wait_for_ha_timer", AsyncMock()),
            caplog.at_level(logging.WARNING),
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        assert result is True
        assert mock_self.real_trvs[ENTITY_ID].last_calibration_requested == -2.0
        assert "did not take the mode heat sent again after its offset" in caplog.text

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_slow_mode_write_leaves_the_offset_written(self, adapter):
        """The mode write runs past the offset write's deadline, the offset counts.

        The offset write is bounded by a device-call deadline. The mode sent
        after it is not part of that write, so a mode write that takes longer
        than the deadline neither cancels the written offset nor marks the
        offset channel out of reach.
        """
        mock_self = _mock_self_reporting("auto", last_hvac_mode="heat")

        async def slow_mode_write(*_args: object) -> bool:
            # A loop timer rather than a sleep: the suite shortens sleeps.
            answered = asyncio.get_running_loop().create_future()
            asyncio.get_running_loop().call_later(0.05, answered.set_result, True)
            return await answered

        with (
            patch.object(retry, "DEVICE_CALL_TIMEOUT_S", 0.01),
            patch.object(delegate, "OFFSET_MODE_SETTLE_S", 0.0),
            patch.object(
                delegate, "write_hvac_mode", autospec=True, side_effect=slow_mode_write
            ),
        ):
            result = await _write_offset_through_the_delegate(mock_self, adapter)

        trv = mock_self.real_trvs[ENTITY_ID]
        assert result is True
        assert trv.last_calibration_requested == -2.0
        assert "offset" not in trv.unreachable_write_channels


class TestNoOffsetChannelReportsFalse:
    """A TRV without a calibration entity gets no write and no false claim."""

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_missing_calibration_entity_reports_false(self, adapter):
        """Nothing is written and nothing is claimed to have been."""
        mock_self = _mock_self(calibration_entity=None)
        mock_self.real_trvs[ENTITY_ID].last_calibration = 1.5

        result = await adapter.set_calibration_offset(mock_self, ENTITY_ID, -2.0)

        assert result is False
        mock_self.hass.services.async_call.assert_not_awaited()
        assert mock_self.real_trvs[ENTITY_ID].last_calibration == 1.5


def _reject_anything_but_an_entity_id(requested):
    """Stand in for ``StateMachine.get``, which lower-cases what it is given.

    Parameters
    ----------
    requested : object
        Whatever the adapter passed as the entity id.

    Returns
    -------
    None
        No state, for any entity id.

    Raises
    ------
    AttributeError
        When the adapter passed something other than an entity id, exactly as
        Home Assistant's own state machine does.
    """
    if not isinstance(requested, str):
        raise AttributeError(
            f"'{type(requested).__name__}' object has no attribute 'lower'"
        )


class TestNoOffsetChannelIsNeverLookedUp:
    """A TRV without a calibration entity is not looked up in the state machine.

    Discovery leaves the entity id at None when it finds no calibration
    helper, and the state machine takes an entity id. An adapter that hands
    it that None raises instead of answering, and the raise reaches the
    startup read that fills the calibration bounds.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        "getter",
        [
            "get_calibration_offset",
            "get_calibration_offset_step",
            "get_min_calibration_offset",
            "get_max_calibration_offset",
        ],
    )
    @pytest.mark.asyncio
    async def test_getter_answers_its_no_channel_default(self, adapter, getter):
        """The answer is the one the adapter gives for an entity without state.

        Both cases mean the same thing to the caller: this TRV offers no
        offset reading, so fall back to the adapter's declared bounds.
        """
        undiscovered = _mock_self(calibration_entity=None)
        undiscovered.hass.states.get = _reject_anything_but_an_entity_id
        stateless = _mock_self()
        stateless.hass.states.get = lambda requested: None

        assert await getattr(adapter, getter)(undiscovered, ENTITY_ID) == await getattr(
            adapter, getter
        )(stateless, ENTITY_ID)


# The reads that fill the calibration bounds at startup.
BOUND_GETTERS = (
    "get_calibration_offset_step",
    "get_min_calibration_offset",
    "get_max_calibration_offset",
)


def _stateless(calibration_entity=CALIBRATION_ENTITY):
    """Build a thermostat whose state machine knows no entity at all."""
    thermostat = _mock_self(calibration_entity=calibration_entity)
    thermostat.hass.states.get = lambda requested: None
    return thermostat


class TestTheBoundsAreOneInterface:
    """The three getters answer the same type, whatever the ecosystem.

    Startup writes what they answer onto the TRV record, which declares
    plain numbers, and the offset write clamps against them. An adapter
    that answers ``None`` hands the shell a value it has to repair before
    anything can be computed with it, and one that answers an ``int``
    hands the next arithmetic a different type than its neighbour does.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.parametrize("getter", BOUND_GETTERS)
    @pytest.mark.asyncio
    async def test_a_bound_read_off_a_device_is_a_float(self, adapter, getter):
        """A TRV whose calibration entity reports gets a float."""
        assert isinstance(
            await getattr(adapter, getter)(_mock_self(), ENTITY_ID), float
        )

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.parametrize("getter", BOUND_GETTERS)
    @pytest.mark.asyncio
    async def test_an_undeclared_bound_is_a_float_too(self, adapter, getter):
        """A TRV that declares nothing gets a number, not an absence."""
        undiscovered = _stateless(calibration_entity=None)
        undiscovered.hass.states.get = _reject_anything_but_an_entity_id

        assert isinstance(
            await getattr(adapter, getter)(undiscovered, ENTITY_ID), float
        )

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_bounds_span_an_interval(self, adapter):
        """The lower bound is below the upper one, so the clamp holds."""
        thermostat = _stateless()

        assert await adapter.get_min_calibration_offset(
            thermostat, ENTITY_ID
        ) < await adapter.get_max_calibration_offset(thermostat, ENTITY_ID)

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS + SERVICE_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_step_is_a_usable_grid(self, adapter):
        """A step of zero or less would divide the rounding by nothing."""
        assert await adapter.get_calibration_offset_step(_stateless(), ENTITY_ID) > 0


class TestTheUndeclaredBoundsAreOneTable:
    """An entity that declares no range means the same in every ecosystem.

    Which adapter found a calibration entity says nothing about the device
    behind it, so the answer for an entity that publishes no range may not
    depend on it. Two adapters disagreeing here give the same hardware two
    different clamps.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize("getter", BOUND_GETTERS)
    @pytest.mark.asyncio
    async def test_a_stateless_entity_answers_alike_everywhere(self, adapter, getter):
        """No state, so no published range: one answer for all of them."""
        assert await getattr(adapter, getter)(_stateless(), ENTITY_ID) == await getattr(
            generic, getter
        )(_stateless(), ENTITY_ID)

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize("getter", BOUND_GETTERS)
    @pytest.mark.asyncio
    async def test_an_undiscovered_entity_answers_alike_everywhere(
        self, adapter, getter
    ):
        """A TRV without a calibration entity is the same case again."""
        undiscovered = _stateless(calibration_entity=None)
        undiscovered.hass.states.get = _reject_anything_but_an_entity_id
        reference = _stateless(calibration_entity=None)
        reference.hass.states.get = _reject_anything_but_an_entity_id

        assert await getattr(adapter, getter)(undiscovered, ENTITY_ID) == await getattr(
            generic, getter
        )(reference, ENTITY_ID)


class TestTheBoundsOfASelectComeFromItsOptions:
    """A select names its range by the options it offers.

    Discovery accepts a select as a calibration entity for every
    ecosystem, and a select publishes no ``min`` and no ``max`` at all, so
    an adapter that only reads those two attributes reports a range the
    device never named and the shell then clamps against it.

    Home Assistant passes an entity's attributes on as the integration
    published them, so the options are not guaranteed to be strings and
    not guaranteed to carry a number each. Both are read the way the write
    path reads them, which parses every option it can and ignores the
    rest; a read that assumed otherwise would raise out of the startup
    pass that fills the bounds and leave the TRV without any.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        ("getter", "expected"),
        [("get_min_calibration_offset", -6.0), ("get_max_calibration_offset", 6.0)],
    )
    @pytest.mark.asyncio
    async def test_the_options_name_the_range(self, adapter, getter, expected):
        """The offered options are the range, in every ecosystem."""
        mock_self = _mock_self_with_select()

        assert await getattr(adapter, getter)(mock_self, ENTITY_ID) == expected

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        ("getter", "expected"),
        [("get_min_calibration_offset", -6.0), ("get_max_calibration_offset", 6.0)],
    )
    @pytest.mark.asyncio
    async def test_options_published_as_numbers_still_name_the_range(
        self, adapter, getter, expected
    ):
        """An option that is not a string is read for its number anyway."""
        mock_self = _mock_self_with_select(options=[-6, -3, 0, 3, 6])

        assert await getattr(adapter, getter)(mock_self, ENTITY_ID) == expected

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        ("getter", "expected"),
        [("get_min_calibration_offset", -3.0), ("get_max_calibration_offset", 3.0)],
    )
    @pytest.mark.asyncio
    async def test_an_option_without_a_number_is_left_out(
        self, adapter, getter, expected
    ):
        """The options that do carry one still name the range."""
        mock_self = _mock_self_with_select(options=["off", "-3.0k", "3.0k"])

        assert await getattr(adapter, getter)(mock_self, ENTITY_ID) == expected

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize(
        ("getter", "expected"),
        [("get_min_calibration_offset", -10.0), ("get_max_calibration_offset", 10.0)],
    )
    @pytest.mark.asyncio
    async def test_options_that_name_no_range_fall_back_to_the_default(
        self, adapter, getter, expected
    ):
        """A select of named modes declares no offset range at all."""
        mock_self = _mock_self_with_select(options=["off", "auto"])

        assert await getattr(adapter, getter)(mock_self, ENTITY_ID) == expected


class TestAServiceWriteStaysInsideTheDeclaredRange:
    """An ecosystem that names its own range writes inside it.

    deCONZ and Tado report a fixed range instead of discovering one, and
    startup stores exactly that as the TRV's calibration bounds. A write
    that left it would contradict the bounds the same adapter reported a
    moment earlier.
    """

    @pytest.mark.parametrize("adapter", SERVICE_ADAPTERS)
    @pytest.mark.parametrize("requested", [-99.0, 99.0])
    @pytest.mark.asyncio
    async def test_a_request_beyond_the_range_reaches_the_bound(
        self, adapter, requested
    ):
        """What goes out is the nearest offset the ecosystem accepts."""
        mock_self = _mock_self()
        bound = await (
            adapter.get_min_calibration_offset(mock_self, ENTITY_ID)
            if requested < 0
            else adapter.get_max_calibration_offset(mock_self, ENTITY_ID)
        )

        await adapter.set_calibration_offset(mock_self, ENTITY_ID, requested)

        assert mock_self.real_trvs[ENTITY_ID].last_calibration == bound


def _deconz_thermostat(reported=0):
    """Build a thermostat whose deCONZ TRV reports ``reported`` as its offset.

    Parameters
    ----------
    reported : int
        The value the deCONZ integration publishes on the climate entity,
        which is the ``config/offset`` of the deCONZ resource itself.

    Returns
    -------
    MagicMock
        A stand-in for the Better Thermostat climate entity instance.
    """
    mock_self = _mock_self(calibration_entity=None)
    mock_self.hass.states.get = lambda requested: State(
        ENTITY_ID, "heat", {"offset": reported}
    )
    return mock_self


def _written_config(mock_self):
    """The payload the recorded deCONZ configure call carried."""
    return mock_self.hass.services.async_call.await_args.args[2]["data"]


class TestTheDeconzOffsetTravelsInHundredthsOfADegree:
    """deCONZ carries a thermostat's offset in hundredths of a degree.

    ``config/offset`` sits in the same resource as ``heatsetpoint`` and the
    measured temperature and shares their encoding, so 250 is 2.5 K. The
    configure service hands the payload to the REST API unaltered, and the
    API scales it down to the 0.1 K steps the device itself takes; a plain
    Kelvin float therefore arrives a hundred times too small and leaves the
    device uncalibrated. The same scale governs the read, because the
    attribute the integration publishes is that resource value.
    """

    @pytest.mark.parametrize(
        ("kelvin", "expected"),
        [(0.0, 0), (0.5, 50), (2.5, 250), (-2.5, -250), (-6.0, -600)],
    )
    @pytest.mark.asyncio
    async def test_the_write_carries_the_offset_deconz_expects(self, kelvin, expected):
        """What goes on the wire is the Kelvin request in deCONZ's units."""
        mock_self = _mock_self()

        await deconz.set_calibration_offset(mock_self, ENTITY_ID, kelvin)

        assert _written_config(mock_self) == {"offset": expected}

    @pytest.mark.asyncio
    async def test_the_recorded_command_stays_in_kelvin(self):
        """The scale belongs to the wire, not to the TRV record.

        Every comparison the shell makes against ``last_calibration`` is in
        Kelvin, so the value stored there is the one that was asked for.
        """
        mock_self = _mock_self()

        await deconz.set_calibration_offset(mock_self, ENTITY_ID, -2.5)

        assert mock_self.real_trvs[ENTITY_ID].last_calibration == -2.5

    @pytest.mark.parametrize(
        ("reported", "expected"), [(0, 0.0), (250, 2.5), (-250, -2.5), (-600, -6.0)]
    )
    @pytest.mark.asyncio
    async def test_the_read_answers_in_kelvin(self, reported, expected):
        """A device resting at 2.5 K reports 250 and reads back as 2.5."""
        assert (
            await deconz.get_calibration_offset(_deconz_thermostat(reported), ENTITY_ID)
            == expected
        )

    @pytest.mark.asyncio
    async def test_the_write_and_the_read_share_one_scale(self):
        """A device echoing the write back reports the offset that was sent.

        The confirmation watchdog compares the two, so a read and a write
        that disagreed on the scale would leave them permanently apart and
        re-assert the offset every cycle.
        """
        writing = _mock_self()
        await deconz.set_calibration_offset(writing, ENTITY_ID, -2.5)
        echoed = _written_config(writing)["offset"]

        assert await deconz.get_calibration_offset(
            _deconz_thermostat(echoed), ENTITY_ID
        ) == pytest.approx(-2.5)


_FIND_CALIBRATION = (
    "custom_components.better_thermostat.adapters.generic.find_local_calibration_entity"
)
_WAIT_FOR_CALIBRATION = (
    "custom_components.better_thermostat.adapters.generic."
    "wait_for_calibration_entity_or_timeout"
)
_FIND_VALVE = (
    "custom_components.better_thermostat.adapters.valve_entity.find_valve_entity"
)


class TestATrvWithoutACalibrationEntityIsNamedAtStartup:
    """Discovery that finds nothing is reported, and nothing is waited for.

    These TRVs are configured for local calibration, so one without an
    entity to write to has no channel at all and its owner has to be told
    which TRV it is. The wait that follows a successful discovery takes an
    entity id, so running it on the absence only reports the absence a
    second time and costs the startup budget nothing but time.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_the_trv_is_named_and_no_wait_is_started(self, adapter, caplog):
        """One warning names the TRV; the wait is not entered."""
        mock_self = _mock_self(calibration_entity=None)
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.WARNING),
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=None)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_not_awaited()
        assert f"no local calibration entity found for '{ENTITY_ID}'" in caplog.text

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_discovered_entity_is_waited_for(self, adapter, caplog):
        """The TRV that has one is not reported as missing it."""
        mock_self = _mock_self(calibration_entity=None)
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.WARNING),
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=CALIBRATION_ENTITY)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_awaited_once_with(mock_self, ENTITY_ID, CALIBRATION_ENTITY)
        assert "no local calibration entity found" not in caplog.text

    @pytest.mark.asyncio
    async def test_the_wait_itself_refuses_an_absent_entity(self, caplog):
        """The helper the adapters share holds the same line.

        It polls an entity id, and an absent entity gives it nothing to
        poll, so it says so instead of spending the startup budget on six
        rounds of waiting for an entity that was never found.
        """
        mock_self = _mock_self(calibration_entity=None)

        with caplog.at_level(logging.WARNING):
            await wait_for_calibration_entity_or_timeout(mock_self, ENTITY_ID, None)

        assert f"calibration_entity is None for '{ENTITY_ID}'" in caplog.text
        mock_self.hass.services.async_call.assert_not_awaited()


class TestOnlyAnOffsetTrvWaitsForItsCalibrationEntity:
    """Every calibrated TRV adopts its entity; only an offset TRV needs it.

    The calibration entity is part of what the TRV is, and its offset
    capability describes it whatever the calibration type. Only the offset
    calibration writes to it, though, so a TRV calibrated through its
    setpoint or its valve neither waits for the entity to report nor is
    named in the log when it has none.
    """

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize("calibration", NON_OFFSET_CALIBRATIONS)
    @pytest.mark.asyncio
    async def test_a_present_entity_is_adopted_without_a_wait(
        self, adapter, calibration
    ):
        """The entity lands on the record and the offset capability holds."""
        mock_self = _mock_self(calibration_entity=None)
        trv = mock_self.real_trvs[ENTITY_ID]
        trv.calibration = calibration
        trv.adapter = adapter
        waiting = AsyncMock()

        with (
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=CALIBRATION_ENTITY)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_not_awaited()
        assert trv.local_temperature_calibration_entity == CALIBRATION_ENTITY
        assert trv.capabilities().supports_offset_write is True

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.parametrize("calibration", NON_OFFSET_CALIBRATIONS)
    @pytest.mark.asyncio
    async def test_an_absent_entity_is_not_reported(self, adapter, calibration, caplog):
        """No warning about a missing entity, and nothing is waited for."""
        mock_self = _mock_self(calibration_entity=None)
        mock_self.real_trvs[ENTITY_ID].calibration = calibration
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.WARNING),
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=None)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_not_awaited()
        assert (
            mock_self.real_trvs[ENTITY_ID].local_temperature_calibration_entity is None
        )
        assert "no local calibration entity found" not in caplog.text

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_an_offset_trv_adopts_and_waits_for_its_entity(self, adapter):
        """The offset TRV keeps its entity and waits for it to report."""
        mock_self = _mock_self(calibration_entity=None)
        waiting = AsyncMock()

        with (
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=CALIBRATION_ENTITY)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_awaited_once_with(mock_self, ENTITY_ID, CALIBRATION_ENTITY)
        assert (
            mock_self.real_trvs[ENTITY_ID].local_temperature_calibration_entity
            == CALIBRATION_ENTITY
        )

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_an_uncalibrated_trv_is_not_looked_up(self, adapter, caplog):
        """A TRV configured for no calibration skips the lookup altogether."""
        mock_self = _mock_self(calibration_entity=None)
        mock_self.real_trvs[ENTITY_ID].calibration = None
        finding = AsyncMock(return_value=CALIBRATION_ENTITY)
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.WARNING),
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, finding),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        finding.assert_not_awaited()
        waiting.assert_not_awaited()
        assert "no local calibration entity found" not in caplog.text

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_a_hybrid_trv_waits_for_its_calibration_entity(self, adapter):
        """Hybrid writes the offset, so it waits for the entity like offset calibration."""
        mock_self = _mock_self(calibration_entity=None)
        mock_self.real_trvs[ENTITY_ID].calibration = CalibrationOutput.HYBRID
        waiting = AsyncMock()

        with (
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=CALIBRATION_ENTITY)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_awaited_once_with(mock_self, ENTITY_ID, CALIBRATION_ENTITY)

    @pytest.mark.parametrize("adapter", ENTITY_ADAPTERS)
    @pytest.mark.asyncio
    async def test_hybrid_without_an_entity_falls_back_without_a_warning(
        self, adapter, caplog
    ):
        """No calibration entity: hybrid says so at info and does not wait."""
        mock_self = _mock_self(calibration_entity=None)
        mock_self.real_trvs[ENTITY_ID].calibration = CalibrationOutput.HYBRID
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.INFO),
            patch(_FIND_VALVE, AsyncMock(return_value=None)),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=None)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await adapter.init(mock_self, ENTITY_ID)

        waiting.assert_not_awaited()
        assert "uses the target temperature" in caplog.text
        assert not any(record.levelno >= logging.WARNING for record in caplog.records)

    @pytest.mark.parametrize("adapter", SERVICE_ADAPTERS)
    @pytest.mark.asyncio
    async def test_hybrid_on_a_service_offset_does_not_ask_for_an_entity(
        self, adapter, caplog
    ):
        """An offset written by a service call needs no calibration entity."""
        mock_self = _mock_self(calibration_entity=None)
        trv = mock_self.real_trvs[ENTITY_ID]
        trv.calibration = CalibrationOutput.HYBRID
        trv.adapter = adapter
        waiting = AsyncMock()

        with (
            caplog.at_level(logging.INFO),
            patch(_FIND_CALIBRATION, AsyncMock(return_value=None)),
            patch(_WAIT_FOR_CALIBRATION, waiting),
        ):
            await generic.discover_calibration_entity(mock_self, ENTITY_ID)

        waiting.assert_not_awaited()
        assert "uses the target temperature" not in caplog.text
