"""What one control cycle spends on a device write that does not go through.

Every write to a TRV runs under the room's control lock, so the time one
write spends on attempts is time every other TRV of the room waits. A
single dropped message is worth the retry chain; a device that stays out of
reach is not worth it on every cycle, because the next cycle asks again
anyway. The same holds for all four channels a cycle writes: setpoint,
mode, offset and valve.
"""

from datetime import UTC, datetime
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context, State
from homeassistant.exceptions import HomeAssistantError
import probatio as vol
import pytest

from custom_components.better_thermostat.adapters import (
    deconz,
    delegate,
    generic,
    mqtt,
    shelly,
    tado,
    zha,
    zwave_js,
)
from custom_components.better_thermostat.adapters.base import AdapterCapabilities
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    release_device,
    trv_record,
)

ENTITY_ID = "climate.trv"
VALVE_ENTITY = "number.trv_valve_position"
CALIBRATION_ENTITY = "number.trv_local_temperature_calibration"

_RETRY = "custom_components.better_thermostat.utils.retry"
_DELEGATE = "custom_components.better_thermostat.adapters.delegate"
_LOGGERS = (_DELEGATE, _RETRY)

# Attempts one write is worth while its channel is not known to be out of
# reach: the first one plus the delegate's retries.
FULL_ATTEMPTS = 6

CHANNELS = ("temperature", "hvac_mode", "offset", "valve")


@pytest.fixture(autouse=True)
def _helper_entities_registered_and_enabled():
    """The registry holds the TRV's helper entities as enabled entries."""
    registry = make_entity_registry(
        make_registry_entry(VALVE_ENTITY), make_registry_entry(CALIBRATION_ENTITY)
    )
    with patch(
        "custom_components.better_thermostat.utils.helpers.er.async_get",
        return_value=registry,
    ):
        yield


def _thermostat(adapter, quirks=None):
    """A thermostat with one TRV whose four write channels are ready."""
    thermostat = ThermostatStandIn()
    thermostat.device_name = "Test BT"
    thermostat.bt_target_temperature_step = 0.5
    trv = trv_record(entity_id=ENTITY_ID)
    trv.valve_position_entity = VALVE_ENTITY
    trv.valve_position_writable = True
    trv.adapter = adapter
    # Without quirks of its own, the model's quirk handles no write: its mode
    # override, which every TRV mode write asks first, leaves the mode to the
    # adapter.
    trv.model_quirks = (
        quirks
        if quirks is not None
        else SimpleNamespace(override_set_hvac_mode=AsyncMock(return_value=False))
    )
    thermostat.real_trvs = {ENTITY_ID: trv}
    return thermostat


def _adapter(**writes):
    """An adapter whose writes are the given mocks, answering ok otherwise."""
    return SimpleNamespace(
        CAPABILITIES=AdapterCapabilities(offset_write=True, valve_write=True),
        set_temperature=writes.get("temperature", AsyncMock(return_value=None)),
        set_hvac_mode=writes.get("hvac_mode", AsyncMock(return_value=None)),
        set_calibration_offset=writes.get("offset", AsyncMock(return_value=True)),
        set_valve=writes.get("valve", AsyncMock(return_value=None)),
    )


async def _write(channel, thermostat):
    """Run one cycle's write on ``channel``; the answer, or the exception."""
    try:
        if channel == "temperature":
            return await delegate.set_temperature(thermostat, ENTITY_ID, 21.0)
        if channel == "hvac_mode":
            return await delegate.set_hvac_mode(thermostat, ENTITY_ID, "heat")
        if channel == "offset":
            return await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)
        return await delegate.set_valve(thermostat, ENTITY_ID, 50)
    except HomeAssistantError as exc:
        return exc


def _unreachable():
    return HomeAssistantError("Failed to send request: device did not respond")


class TestADeviceThatStaysOutOfReach:
    """The second failing cycle costs one attempt, not the retry chain."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_the_next_cycle_gets_one_attempt_and_no_backoff(self, channel):
        """The other TRVs of the room are not kept waiting on a lost device."""
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        sleeps = AsyncMock()

        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            await _write(channel, thermostat)
            first_cycle = write.await_count
            first_backoff = sleeps.await_count
            await _write(channel, thermostat)

        assert first_cycle == FULL_ATTEMPTS
        assert write.await_count - first_cycle == 1
        assert sleeps.await_count == first_backoff

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_write_that_gets_through_restores_the_retry(self, channel):
        """A device back in reach is worth the full chain on its next miss."""
        write = AsyncMock(
            side_effect=[_unreachable()] * FULL_ATTEMPTS
            + [None if channel != "offset" else True]
            + [_unreachable()] * FULL_ATTEMPTS
        )
        thermostat = _thermostat(_adapter(**{channel: write}))

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await _write(channel, thermostat)
            await _write(channel, thermostat)
            before_third = write.await_count
            await _write(channel, thermostat)

        assert before_third == FULL_ATTEMPTS + 1
        assert write.await_count - before_third == FULL_ATTEMPTS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_single_dropped_message_is_still_retried(self, channel):
        """A transient failure is covered inside the cycle it happens in."""
        answer_ok = True if channel == "offset" else None
        write = AsyncMock(side_effect=[_unreachable(), answer_ok])
        thermostat = _thermostat(_adapter(**{channel: write}))

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            answer = await _write(channel, thermostat)

        assert write.await_count == 2
        assert not isinstance(answer, Exception)
        assert answer is not False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_the_outage_is_reported_once_not_every_cycle(self, channel, caplog):
        """One warning names the outage; repeating it every cycle is noise."""
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))

        with (
            caplog.at_level(logging.DEBUG),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            await _write(channel, thermostat)
            first = [
                r
                for r in caplog.records
                if r.name in _LOGGERS and r.levelno >= logging.WARNING
            ]
            caplog.clear()
            await _write(channel, thermostat)
            second = [
                r
                for r in caplog.records
                if r.name in _LOGGERS and r.levelno >= logging.WARNING
            ]

        assert first
        assert second == []

    @pytest.mark.asyncio
    async def test_one_channel_out_of_reach_leaves_the_others_their_retry(self):
        """A valve helper that fails says nothing about the setpoint write."""
        valve = AsyncMock(side_effect=_unreachable())
        temperature = AsyncMock(side_effect=[_unreachable(), None])
        thermostat = _thermostat(_adapter(valve=valve, temperature=temperature))

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await _write("valve", thermostat)
            await _write("temperature", thermostat)

        assert temperature.await_count == 2


class TestAValveQuirkThatRaises:
    """A quirk that raises leaves the adapter's valve channel to try."""

    @pytest.mark.asyncio
    async def test_the_adapter_channel_takes_the_position(self):
        """The quirk's failure is not the valve's failure."""
        quirks = SimpleNamespace(
            override_set_valve=AsyncMock(side_effect=RuntimeError("quirk broke"))
        )
        adapter = _adapter(valve=AsyncMock(return_value=None))
        thermostat = _thermostat(adapter, quirks=quirks)

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            answer = await delegate.set_valve(thermostat, ENTITY_ID, 40)

        trv = thermostat.real_trvs[ENTITY_ID]
        assert answer is True
        adapter.set_valve.assert_awaited_once_with(thermostat, ENTITY_ID, 40)
        assert trv.last_valve_percent == 40
        assert trv.last_valve_method == "adapter"

    @pytest.mark.asyncio
    async def test_both_channels_failing_answer_false(self):
        """Only once every channel failed is the position reported as missed."""
        quirks = SimpleNamespace(
            override_set_valve=AsyncMock(side_effect=RuntimeError("quirk broke"))
        )
        adapter = _adapter(valve=AsyncMock(side_effect=_unreachable()))
        thermostat = _thermostat(adapter, quirks=quirks)

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            answer = await delegate.set_valve(thermostat, ENTITY_ID, 40)

        assert answer is False
        assert adapter.set_valve.await_count == FULL_ATTEMPTS
        assert thermostat.real_trvs[ENTITY_ID].last_valve_percent is None


MODE_ADAPTERS = {
    "deconz": deconz,
    "generic": generic,
    "mqtt": mqtt,
    "shelly": shelly,
    "tado": tado,
    "zha": zha,
    "zwave_js": zwave_js,
}


def _thermostat_on(adapter_module, service_call):
    thermostat = _thermostat(adapter_module)
    thermostat.context = Context()
    thermostat.hass = MagicMock()
    thermostat.hass.services.async_call = service_call
    return thermostat


class TestARefusedModeChange:
    """A mode change the device refuses is retried and reported."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", sorted(MODE_ADAPTERS))
    async def test_the_refusal_is_retried_and_answered_false(self, name, caplog):
        """A TRV left in the wrong mode must not read as switched."""
        service_call = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat_on(MODE_ADAPTERS[name], service_call)

        with (
            caplog.at_level(logging.DEBUG),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            answer = await delegate.set_hvac_mode(thermostat, ENTITY_ID, "heat")

        assert answer is False
        assert service_call.await_count == FULL_ATTEMPTS
        assert any(
            r.levelno >= logging.WARNING and r.name in _LOGGERS for r in caplog.records
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("name", sorted(MODE_ADAPTERS))
    async def test_an_accepted_mode_change_answers_true(self, name):
        """The answer tells a written mode from a refused one."""
        service_call = AsyncMock(return_value=None)
        thermostat = _thermostat_on(MODE_ADAPTERS[name], service_call)

        answer = await delegate.set_hvac_mode(thermostat, ENTITY_ID, "heat")

        assert answer is True
        service_call.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_an_offset_written_before_a_refused_mode_counts_as_written(self):
        """The offset went out; the mode re-assertion after it is its own write.

        Reporting the offset as failed would send it again and again, each
        time followed by the same refused mode write.
        """
        calls = []

        async def service_call(domain, service, data, **kwargs):
            calls.append((domain, service))
            if domain == "climate":
                raise _unreachable()

        thermostat = _thermostat_on(generic, service_call)
        thermostat.hass.states.get = MagicMock(return_value=None)
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.local_temperature_calibration_entity = CALIBRATION_ENTITY
        trv.last_hvac_mode = "heat"

        with (
            patch("asyncio.sleep", new=AsyncMock()),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            answer = await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)

        assert answer is True
        assert calls.count(("number", "set_value")) == 1
        assert trv.last_calibration_requested == 1.0


def _reports(thermostat, state):
    """The TRV's climate entity publishes ``state`` in a Celsius system."""
    thermostat.hass.states.get = MagicMock(return_value=state)
    thermostat.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS


def _ok(channel):
    return True if channel == "offset" else None


class TestAMarkThatNoLongerHolds:
    """A TRV that shows its outage is over gets one attempt, not the chain.

    Only a write that goes through proves the channel; until then a device
    that keeps coming back, or keeps taking a write while raising, costs one
    attempt per write.
    """

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("channel", "mode", "attributes"),
        [("hvac_mode", "heat", {}), ("temperature", "off", {"temperature": 21.0})],
        ids=["hvac_mode", "temperature"],
    )
    async def test_a_write_that_landed_despite_its_error_gets_one_attempt(
        self, channel, mode, attributes
    ):
        """A device that takes writes while raising is not worth a chain each."""
        stale = datetime(2026, 1, 1, tzinfo=UTC)
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        _reports(thermostat, State(ENTITY_ID, "off", last_changed=stale))

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await _write(channel, thermostat)
            _reports(thermostat, State(ENTITY_ID, mode, attributes, last_changed=stale))
            await _write(channel, thermostat)

        assert write.await_count == FULL_ATTEMPTS + 1

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_device_back_from_an_outage_gets_one_attempt(self, channel):
        """A TRV that drops out and returns does not buy a chain per return."""
        before = datetime(2026, 1, 1, tzinfo=UTC)
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        _reports(thermostat, State(ENTITY_ID, "unavailable", last_changed=before))

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await _write(channel, thermostat)
            for _ in range(3):
                _reports(thermostat, State(ENTITY_ID, "off", {"temperature": 5.0}))
                await _write(channel, thermostat)

        assert write.await_count == FULL_ATTEMPTS + 3

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_write_that_goes_through_ends_the_outage_once(
        self, channel, caplog
    ):
        """The end of an outage is named once, and the chain is back."""
        before = datetime(2026, 1, 1, tzinfo=UTC)
        write = AsyncMock(
            side_effect=[_unreachable()] * FULL_ATTEMPTS
            + [_ok(channel), _ok(channel)]
            + [_unreachable()] * FULL_ATTEMPTS
        )
        thermostat = _thermostat(_adapter(**{channel: write}))
        _reports(thermostat, State(ENTITY_ID, "unavailable", last_changed=before))

        with (
            caplog.at_level(logging.DEBUG),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            await _write(channel, thermostat)
            _reports(thermostat, State(ENTITY_ID, "off", {"temperature": 5.0}))
            await _write(channel, thermostat)
            await _write(channel, thermostat)
            before_miss = write.await_count
            await _write(channel, thermostat)

        ends = [
            r
            for r in caplog.records
            if r.name == _DELEGATE and "back in reach" in r.getMessage()
        ]
        assert [r.levelno for r in ends] == [logging.INFO]
        assert write.await_count - before_miss == FULL_ATTEMPTS

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_return_that_fails_again_stays_quiet(self, channel, caplog):
        """A flapping device is not named at every return."""
        before = datetime(2026, 1, 1, tzinfo=UTC)
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        _reports(thermostat, State(ENTITY_ID, "unavailable", last_changed=before))

        with (
            caplog.at_level(logging.DEBUG),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            await _write(channel, thermostat)
            caplog.clear()
            for _ in range(3):
                _reports(thermostat, State(ENTITY_ID, "off", {"temperature": 5.0}))
                await _write(channel, thermostat)

        assert [
            r
            for r in caplog.records
            if r.name in _LOGGERS and r.levelno >= logging.WARNING
        ] == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_device_that_holds_its_old_value_stays_out_of_reach(self, channel):
        """A refused write leaves the device as it was; the bound holds."""
        before = datetime(2026, 1, 1, tzinfo=UTC)
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        _reports(
            thermostat,
            State(ENTITY_ID, "off", {"temperature": 5.0}, last_changed=before),
        )

        with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
            await _write(channel, thermostat)
            await _write(channel, thermostat)

        assert write.await_count == FULL_ATTEMPTS + 1


class TestAnOngoingOutage:
    """An outage that lasts is named again from time to time."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_it_is_reported_again_once_an_hour(self, channel, caplog):
        """A radiator left unreachable for a day is not silent for a day."""
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))
        clock = MagicMock(return_value=1000.0)

        def loud():
            found = [
                r
                for r in caplog.records
                if r.name in _LOGGERS and r.levelno >= logging.WARNING
            ]
            caplog.clear()
            return found

        with (
            caplog.at_level(logging.DEBUG),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
            patch(f"{_DELEGATE}.time.monotonic", clock),
        ):
            await _write(channel, thermostat)
            loud()
            clock.return_value = 1000.0 + 1800
            await _write(channel, thermostat)
            half_hour = loud()
            clock.return_value = 1000.0 + 3601
            await _write(channel, thermostat)
            hour = loud()
            clock.return_value = 1000.0 + 3700
            await _write(channel, thermostat)
            just_after = loud()

        assert half_hour == []
        assert len(hour) == 1
        assert just_after == []


class TestTheModeRestoredAfterAnOffset:
    """The offset channel restores the mode through the mode channel."""

    def _offset_thermostat(self, service_call):
        thermostat = _thermostat_on(generic, service_call)
        thermostat.hass.states.get = MagicMock(return_value=None)
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.local_temperature_calibration_entity = CALIBRATION_ENTITY
        trv.last_hvac_mode = "heat"
        return thermostat

    @pytest.mark.asyncio
    async def test_a_restored_mode_takes_the_mode_channel_out_of_its_outage(self):
        """A mode that went out proves the mode channel is back in reach."""
        thermostat = self._offset_thermostat(AsyncMock(return_value=None))
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.unreachable_write_channels["hvac_mode"] = delegate.WriteOutage(
            since=datetime(2026, 1, 1, tzinfo=UTC), reported_at=0.0
        )

        with patch("asyncio.sleep", new=AsyncMock()):
            assert (
                await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)
                is True
            )

        assert "hvac_mode" not in trv.unreachable_write_channels

    @pytest.mark.asyncio
    async def test_a_refused_restore_is_reported_once_per_outage(self, caplog):
        """Every offset write re-asserts the mode; the log names it once."""

        async def service_call(domain, service, data, **kwargs):
            if domain == "climate":
                raise _unreachable()

        thermostat = self._offset_thermostat(service_call)

        with (
            caplog.at_level(logging.DEBUG),
            patch("asyncio.sleep", new=AsyncMock()),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)
            caplog.clear()
            answer = await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.5)

        assert answer is True
        assert [
            r
            for r in caplog.records
            if r.levelno >= logging.WARNING and "better_thermostat" in r.name
        ] == []

    @pytest.mark.asyncio
    async def test_a_restore_refused_as_invalid_leaves_the_offset_written(self):
        """A payload Home Assistant rejects does not unwrite the offset."""

        async def service_call(domain, service, data, **kwargs):
            if domain == "climate":
                raise vol.Invalid("not a valid mode")

        thermostat = self._offset_thermostat(service_call)

        with (
            patch("asyncio.sleep", new=AsyncMock()),
            patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()),
        ):
            answer = await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)

        assert answer is True
        assert thermostat.real_trvs[ENTITY_ID].last_calibration_requested == 1.0


class TestNothingIsSentOnceTheDevicesAreReleased:
    """A write under way when the devices are released sends nothing further.

    The write that is already out completes. A retry due after the release,
    the next valve channel and the mode an offset write restores are writes
    of their own, and none of them goes out.
    """

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    @pytest.mark.parametrize("channel", CHANNELS)
    async def test_a_retry_due_after_the_release_is_not_sent(self, channel, scope):
        """The backoff the release lands in is the last thing the write does."""
        write = AsyncMock(side_effect=_unreachable())
        thermostat = _thermostat(_adapter(**{channel: write}))

        async def released_during_the_backoff(_seconds):
            release_device(thermostat, ENTITY_ID, scope)

        sleeps = AsyncMock(side_effect=released_during_the_backoff)
        with patch(f"{_RETRY}.asyncio.sleep", new=sleeps):
            answer = await _write(channel, thermostat)

        assert write.await_count == 1
        assert sleeps.await_count == 1
        assert answer is (None if channel == "temperature" else False)
        assert thermostat.real_trvs[ENTITY_ID].unreachable_write_channels == {}

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_adapter_valve_channel_is_not_tried_after_the_release(
        self, scope
    ):
        """A quirk that declines the position leaves nothing to the adapter."""

        async def declined_while_released(_thermostat, _entity_id, _percent):
            release_device(thermostat, ENTITY_ID, scope)
            return False

        quirks = SimpleNamespace(
            override_set_valve=AsyncMock(side_effect=declined_while_released)
        )
        adapter = _adapter(valve=AsyncMock(return_value=None))
        thermostat = _thermostat(adapter, quirks=quirks)

        answer = await delegate.set_valve(thermostat, ENTITY_ID, 40)

        assert answer is False
        quirks.override_set_valve.assert_awaited_once()
        adapter.set_valve.assert_not_awaited()
        assert thermostat.real_trvs[ENTITY_ID].last_valve_percent is None

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_mode_after_an_offset_is_not_restored_once_released(self, scope):
        """The head that left its mode is the user's by the time it is told."""
        calls: list[str] = []

        async def service_call(domain, service, data, **kwargs):
            calls.append(domain)
            if domain == "number":
                release_device(thermostat, ENTITY_ID, scope)

        thermostat = _thermostat_on(generic, service_call)
        thermostat.hass.states.get = MagicMock(return_value=None)
        trv = thermostat.real_trvs[ENTITY_ID]
        trv.local_temperature_calibration_entity = CALIBRATION_ENTITY
        trv.last_hvac_mode = "heat"

        with patch("asyncio.sleep", new=AsyncMock()):
            answer = await delegate.set_calibration_offset(thermostat, ENTITY_ID, 1.0)

        assert answer is True
        assert calls == ["number"]
