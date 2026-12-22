"""Every write the delegate sends is in the TRV's write log, and only those."""

import asyncio
import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import EVENT_STATE_CHANGED, UnitOfTemperature
from homeassistant.core import Event, EventStateChangedData, State
import pytest

from custom_components.better_thermostat.adapters import (
    deconz,
    delegate,
    ramses_cc,
    shelly,
    tado,
)
from custom_components.better_thermostat.events.trv import note_trv_report
from custom_components.better_thermostat.utils.retry import WriteWithheldError
from tests.factories import make_bt

TRV = "climate.trv"
_RETRY = "custom_components.better_thermostat.utils.retry"


@pytest.fixture
def bt():
    """A room of one TRV without a cooler."""
    room = make_bt()
    room.cooler_entity_id = None
    room.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    return room


@pytest.fixture(autouse=True)
def _no_backoff():
    with patch(f"{_RETRY}.asyncio.sleep", new=AsyncMock()):
        yield


async def _put(
    bt, write, channel: delegate.WritePath = "temperature", value: Any = 21.0
):
    return await delegate._write_on_channel(bt, TRV, channel, "a write", write, value)


def _entries(bt, channel="temperature"):
    exported = bt.real_trvs[TRV].write_log.export()
    return exported[channel]["entries"] if channel in exported else []


class TestTheDelegate:
    async def test_a_retried_write_is_one_write_with_its_attempts(self, bt):
        await _put(bt, AsyncMock(side_effect=[OSError, None]))
        (entry,) = _entries(bt)
        assert (entry["event"], entry["attempts"]) == ("sent", 2)

    async def test_a_write_nobody_took_names_its_error(self, bt):
        with pytest.raises(OSError):
            await _put(bt, AsyncMock(side_effect=OSError("host 10.0.0.1")))
        (entry,) = _entries(bt)
        assert (entry["event"], entry["attempts"]) == ("failed", 6)
        assert entry["error"] == "OSError"

    @pytest.mark.parametrize("lands", [True, False])
    async def test_a_retry_after_an_attempt_that_logs_its_own_is_logged(
        self, bt, lands
    ):
        """The first attempt takes its entry back, the ones after it do not."""
        answers = iter([OSError(), *([None] if lands else [OSError()] * 5)])
        attempts = 0

        async def write(*_):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                bt.real_trvs[TRV].write_log.nothing_sent("valve override")
            answer = next(answers)
            if answer is not None:
                raise answer
            return True

        with contextlib.nullcontext() if lands else pytest.raises(OSError):
            await _put(bt, write, "valve override", 5)
        (entry,) = _entries(bt, "valve override")
        assert (entry["event"], entry["value"], entry["attempts"]) == (
            ("sent", 5, 1) if lands else ("failed", 5, 5)
        )

    async def test_a_cancelled_write_is_logged_as_such(self, bt):
        started = asyncio.Event()

        async def hang(*_):
            started.set()
            await asyncio.Event().wait()

        task = asyncio.ensure_future(_put(bt, hang))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert _entries(bt)[0]["event"] == "cancelled"

    async def test_a_write_withheld_from_a_released_trv_is_not_logged(self, bt):
        bt.released_trvs = {TRV}
        with pytest.raises(WriteWithheldError):
            await _put(bt, AsyncMock())
        assert _entries(bt) == []

    async def test_a_trv_released_between_two_attempts_did_get_one(self, bt):
        async def fail_and_release(*_):
            bt.released_trvs = {TRV}
            raise OSError

        with pytest.raises(WriteWithheldError):
            await _put(bt, fail_and_release)
        (entry,) = _entries(bt)
        assert (entry["event"], entry["attempts"]) == ("failed", 1)
        assert entry["error"] == "OSError"

    async def test_a_write_the_adapter_withholds_is_not_logged(self, bt):
        with pytest.raises(WriteWithheldError):
            await _put(bt, AsyncMock(side_effect=WriteWithheldError("not ready")))
        assert bt.real_trvs[TRV].write_log.export() == {}

    async def test_a_mode_ramses_leaves_to_the_setpoint_is_not_logged(self, bt):
        await _put(bt, ramses_cc.set_hvac_mode, "hvac_mode", "heat")
        assert _entries(bt, "hvac_mode") == []

    @pytest.mark.parametrize(
        ("write", "channel", "value"),
        [
            (shelly.set_hvac_mode, "hvac_mode", "heat"),
            (shelly.set_temperature, "temperature", 21.0),
        ],
    )
    async def test_a_thermostat_command_a_valve_driven_shelly_skips_is_not_logged(
        self, bt, write, channel, value
    ):
        with patch.object(type(bt.real_trvs[TRV]), "uses_valve_only_control", new=True):
            await _put(bt, write, channel, value)
        assert _entries(bt, channel) == []

    @pytest.mark.parametrize(
        ("module", "asked", "commanded"),
        [(tado, 25.0, tado.OFFSET_MAX), (deconz, 1.234, 1.23)],
    )
    async def test_an_offset_is_logged_as_the_service_call_carries_it(
        self, bt, module, asked, commanded
    ):
        bt.hass.services.async_call = AsyncMock()
        await _put(bt, module.set_calibration_offset, "offset", asked)
        assert _entries(bt, "offset")[0]["value"] == commanded

    @pytest.mark.parametrize("channel", ["offset", "valve override"])
    async def test_a_write_the_device_has_no_channel_for_is_not_logged(
        self, bt, channel
    ):
        await _put(bt, AsyncMock(return_value=False), channel)
        assert _entries(bt, channel) == []

    @pytest.mark.parametrize("quirk_took_it", [True, False])
    async def test_a_mode_is_logged_once_whoever_wrote_it(self, bt, quirk_took_it):
        trv = bt.real_trvs[TRV]
        trv.adapter = SimpleNamespace(set_hvac_mode=AsyncMock())
        trv.model_quirks = SimpleNamespace(
            override_set_hvac_mode=AsyncMock(return_value=quirk_took_it)
        )
        assert await delegate.write_hvac_mode(bt, TRV, "heat") is True
        (entry,) = _entries(bt, "hvac_mode")
        assert entry["value"] == "heat"
        assert "count" not in entry


def _state(mode="heat", setpoint: float | None = 21.0):
    return State(TRV, mode, {"temperature": setpoint})


def _report(bt, old, new, entity_id=TRV):
    note_trv_report(
        bt,
        Event(
            EVENT_STATE_CHANGED,
            EventStateChangedData(entity_id=entity_id, old_state=old, new_state=new),
        ),
    )


class TestReports:
    @pytest.fixture(autouse=True)
    async def _written(self, bt):
        await _put(bt, AsyncMock())
        await _put(bt, AsyncMock(), "hvac_mode", "heat")

    async def test_the_trv_showing_both_values_confirms_both(self, bt):
        _report(bt, _state("off", 5.0), _state())
        assert "confirmed_at" in _entries(bt)[0]
        assert "confirmed_at" in _entries(bt, "hvac_mode")[0]

    async def test_a_setpoint_nobody_wrote_is_logged(self, bt):
        _report(bt, _state(), _state(setpoint=26.0))
        assert _entries(bt)[-1]["event"] == "reported"
        assert _entries(bt)[-1]["value"] == 26.0
        assert len(_entries(bt, "hvac_mode")) == 1

    async def test_an_unknown_mode_is_no_mode(self, bt):
        _report(bt, _state(), _state("unknown", 26.0))
        assert len(_entries(bt, "hvac_mode")) == 1
        assert len(_entries(bt)) == 2

    async def test_a_report_without_a_setpoint_says_nothing_about_it(self, bt):
        _report(bt, _state(), _state("off", None))
        assert len(_entries(bt)) == 1
        assert _entries(bt, "hvac_mode")[-1]["value"] == "off"

    @pytest.mark.parametrize(
        ("new", "entity_id", "released"),
        [
            (None, TRV, False),
            (_state("unavailable", 26.0), TRV, False),
            (_state("off", 26.0), "climate.other", False),
            (_state("off", 26.0), TRV, True),
        ],
        ids=["removed", "unavailable", "another_entity", "released"],
    )
    async def test_what_is_no_answer_to_a_write_is_not_logged(
        self, bt, new, entity_id, released
    ):
        bt.released_trvs = {TRV} if released else set()
        _report(bt, _state(), new, entity_id)
        assert len(_entries(bt)) == len(_entries(bt, "hvac_mode")) == 1

    async def test_a_trv_never_sent_a_setpoint_has_none_to_compare(self, bt):
        fresh = make_bt()
        fresh.cooler_entity_id = None
        fresh.hass = MagicMock()
        _report(fresh, _state(), _state(setpoint=26.0))
        assert fresh.real_trvs[TRV].write_log.export() == {}
