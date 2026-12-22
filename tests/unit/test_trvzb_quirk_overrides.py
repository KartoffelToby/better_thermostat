"""Tests for the TRVZB setpoint, HVAC mode and valve override quirks."""

import asyncio
import contextlib
import importlib
from unittest.mock import AsyncMock, MagicMock, create_autospec

from homeassistant.const import STATE_OFF, STATE_ON, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils import controlling, retry
from custom_components.better_thermostat.utils.write_log import log_quirk_write
from tests.factories import (
    RELEASE_SCOPES,
    ThermostatStandIn,
    logged_writes,
    make_entity_registry,
    make_registry_entry,
    release_device,
    trv_record,
    wall_clock_wait,
)

quirk = importlib.import_module("custom_components.better_thermostat.model_fixes.TRVZB")


@pytest.fixture(autouse=True)
def _bump_delay_on_the_wall_clock(monkeypatch):
    """Run the bump delay on the event loop; the mocked hass runs no timer."""
    monkeypatch.setattr(quirk, "wait_for_ha_timer", wall_clock_wait)


def _make_self():
    """Create a mock BetterThermostat with a spied service-call layer."""
    mock_self = ThermostatStandIn()
    mock_self.device_name = "test_thermostat"
    mock_self.context = MagicMock()
    mock_self.sensor_entity_id = "sensor.room_temperature"
    mock_self.hass.services.async_call = AsyncMock()
    return mock_self


class TestOverrideSetTemperature:
    """The quirk declines so the generic adapter performs the write."""

    @pytest.mark.asyncio
    async def test_returns_false_without_service_call(self):
        """The override returns False and issues no service call."""
        mock_self = _make_self()

        handled = await quirk.override_set_temperature(mock_self, "climate.trv1", 21.0)

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()


class TestOverrideSetHvacMode:
    """The quirk declines so the generic adapter performs the write."""

    @pytest.mark.asyncio
    async def test_returns_false_without_service_call(self):
        """The override returns False and issues no service call."""
        mock_self = _make_self()

        handled = await quirk.override_set_hvac_mode(mock_self, "climate.trv1", "heat")

        assert handled is False
        mock_self.hass.services.async_call.assert_not_awaited()


ENTITY = "climate.trv1"


def _make_valve_self(last_percent=40, *, in_maintenance=False):
    """Create a mock BetterThermostat whose TRV records a commanded valve percent."""
    mock_self = _make_self()
    mock_self.in_maintenance = in_maintenance
    mock_self.is_removed = False
    trv_state = trv_record(entity_id=ENTITY)
    trv_state.last_valve_percent = last_percent
    mock_self.real_trvs = {ENTITY: trv_state}
    return mock_self, trv_state


async def _settle(task):
    """Cancel a scheduled valve write, if there is one, and wait for it.

    ``Task.cancel()`` only requests cancellation, so a test that ends on it
    leaves the write pending into teardown. ``None`` stands for a call that
    scheduled nothing, which is a state several of these tests assert on.
    """
    if task is None:
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


@pytest.fixture
def writes(monkeypatch):
    """Record every valve percentage the quirk puts on the wire."""
    recorded = []

    async def _write(_self, _entity_id, percent):
        recorded.append(percent)
        return True

    monkeypatch.setattr(quirk, "maybe_set_sonoff_valve_percent", _write)
    return recorded


class TestOverrideSetValve:
    """The de-sticking bump must never cost the requested position."""

    @pytest.mark.asyncio
    async def test_a_close_bumps_open_and_defers_the_target(self, writes):
        """A close drives the valve open first and schedules the target."""
        mock_self, trv_state = _make_valve_self(last_percent=40)

        handled = await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = trv_state.extra.get("_trvzb_valve_bump_task")

        try:
            assert handled is True
            assert writes == [50]
            assert task is not None and not task.done()
        finally:
            await _settle(task)

    @pytest.mark.parametrize("taken", [True, False])
    @pytest.mark.asyncio
    async def test_the_write_log_holds_the_bump_and_the_target(
        self, monkeypatch, taken
    ):
        """Two positions go out, the second without a caller to log it."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self = _trvzb_with_numbers(monkeypatch, [_registry_entry(VALVE_OPENING)])
        mock_self.is_removed = False
        trv_state = mock_self.real_trvs[ENTITY]
        trv_state.last_valve_percent = 40

        async def _call(_domain, _service, data, **_kwargs):
            if data["value"] == 5 and not taken:
                raise HomeAssistantError("asleep")

        mock_self.hass.services.async_call = AsyncMock(side_effect=_call)

        await log_quirk_write(
            trv_state.write_log,
            "valve override",
            5,
            quirk.override_set_valve(mock_self, ENTITY, 5),
        )
        await asyncio.wait([trv_state.extra["_trvzb_valve_bump_task"]])

        assert logged_writes(trv_state, "valve override") == [
            ("sent", 50),
            ("sent" if taken else "failed", 5),
        ]

    @pytest.mark.parametrize("bump_taken", [True, False])
    @pytest.mark.asyncio
    async def test_a_target_sent_right_after_the_bump_leaves_the_bump_in_the_log(
        self, monkeypatch, bump_taken
    ):
        """The bump was refused in part, or no deferred write could start."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [_registry_entry(VALVE_OPENING), _registry_entry(VALVE_CLOSING)],
        )
        mock_self.is_removed = False
        trv_state = mock_self.real_trvs[ENTITY]
        trv_state.last_valve_percent = 40

        def _no_task(coro, **_kwargs):
            coro.close()

        mock_self.task_manager = MagicMock()
        mock_self.task_manager.create_task = _no_task
        mock_self.hass.services.async_call = AsyncMock(
            side_effect=[
                None,
                None if bump_taken else HomeAssistantError("asleep"),
                None,
                None,
            ]
        )

        assert await log_quirk_write(
            trv_state.write_log,
            "valve override",
            5,
            quirk.override_set_valve(mock_self, ENTITY, 5),
        )

        assert logged_writes(trv_state, "valve override") == [
            ("sent" if bump_taken else "failed", 50),
            ("sent", 5),
        ]

    @pytest.mark.asyncio
    async def test_a_position_taken_in_part_is_logged_as_failed(self, monkeypatch):
        """The opening degree went out, the closing degree was refused."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [_registry_entry(VALVE_OPENING), _registry_entry(VALVE_CLOSING)],
        )
        trv_state = mock_self.real_trvs[ENTITY]
        mock_self.hass.services.async_call = AsyncMock(
            side_effect=[None, HomeAssistantError("asleep")]
        )

        answer = await log_quirk_write(
            trv_state.write_log,
            "valve override",
            40,
            quirk.override_set_valve(mock_self, ENTITY, 40),
        )

        assert answer is False
        assert mock_self.hass.services.async_call.await_count == 2
        assert logged_writes(trv_state, "valve override") == [("failed", 40)]

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_released_device_takes_no_position(self, scope):
        """A fallback after a refused bump is not sent to the user's device."""
        mock_self, _trv_state = _make_valve_self(last_percent=40)
        release_device(mock_self, ENTITY, scope)

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 5) is False

        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_close_superseding_a_due_bump_writes_the_target(self, writes):
        """A close arriving before the deferred write lands goes out directly."""
        mock_self, trv_state = _make_valve_self(last_percent=40)
        await quirk.override_set_valve(mock_self, ENTITY, 5)
        first_task = trv_state.extra["_trvzb_valve_bump_task"]
        trv_state.last_valve_percent = 5

        handled = await quirk.override_set_valve(mock_self, ENTITY, 0)
        await asyncio.sleep(0)

        assert handled is True
        # 50 is the de-sticking bump of the first close; 0 is the new target.
        # A second bump would drive the valve open again and drop the target.
        assert writes == [50, 0]
        assert first_task.done()
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_repeated_closes_always_land_the_latest_target(
        self, writes, monkeypatch
    ):
        """Closes faster than the delay still put the newest position on the wire."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 30.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        for target in (5, 4, 3, 2):
            await quirk.override_set_valve(mock_self, ENTITY, target)
            trv_state.last_valve_percent = target
        await asyncio.sleep(0)

        await _settle(trv_state.extra.get("_trvzb_valve_bump_task"))

        assert writes[-1] == 2, "the newest requested position never reached the device"
        assert max(writes) == 50, "the valve was driven further open than any bump"

    @pytest.mark.asyncio
    async def test_a_completed_bump_does_not_suppress_the_next_de_stick(
        self, writes, monkeypatch
    ):
        """Once the deferred write has run, the next close bumps again."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        await trv_state.extra["_trvzb_valve_bump_task"]
        trv_state.last_valve_percent = 5

        await quirk.override_set_valve(mock_self, ENTITY, 0)
        await _settle(trv_state.extra.get("_trvzb_valve_bump_task"))

        assert writes == [50, 5, 15]

    @pytest.mark.asyncio
    async def test_an_opening_command_writes_directly(self, writes):
        """Opening needs no de-sticking, so the position goes out unchanged."""
        mock_self, trv_state = _make_valve_self(last_percent=40)

        handled = await quirk.override_set_valve(mock_self, ENTITY, 60)

        assert handled is True
        assert writes == [60]
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_valve_maintenance_writes_directly(self, writes):
        """Maintenance drives the valve itself and takes no deferred steps."""
        mock_self, trv_state = _make_valve_self(last_percent=40, in_maintenance=True)

        handled = await quirk.override_set_valve(mock_self, ENTITY, 0)

        assert handled is True
        assert writes == [0]
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_valve_maintenance_drops_a_deferred_close(self, writes, monkeypatch):
        """A close still due from before maintenance stays off the valve.

        Maintenance opens the valve fully and holds it there; the target a
        bump deferred just before would land in that hold and close it.
        """
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.01)
        mock_self, trv_state = _make_valve_self(last_percent=60)
        await quirk.override_set_valve(mock_self, ENTITY, 5)
        deferred = trv_state.extra["_trvzb_valve_bump_task"]

        mock_self.in_maintenance = True
        await quirk.override_set_valve(mock_self, ENTITY, 100)
        await asyncio.wait([deferred])
        await asyncio.sleep(0.02)

        assert writes == [70, 100]
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_an_unknown_last_position_writes_directly(self, writes):
        """With no recorded position there is nothing to close further from."""
        mock_self, trv_state = _make_valve_self(last_percent=None)

        handled = await quirk.override_set_valve(mock_self, ENTITY, 30)

        assert handled is True
        assert writes == [30]
        assert "_trvzb_valve_bump_task" not in trv_state.extra


def _registry_entry(entity_id, *, translation_key=None, device_id="dev1"):
    """A registry entry on the TRV's device; its domain is the entity id's."""
    return make_registry_entry(
        entity_id, translation_key=translation_key, device_id=device_id
    )


# The selector options Zigbee2MQTT publishes for a TRVZB from 2.14.2 on.
Z2M_2_14_2_OPTIONS = (
    "local_temperature",
    "remote_temperature",
    "remote_source_offline",
)


def _make_selector_self(
    state, options=("internal", "external"), *, entries=None, trv=None
):
    """A BT stand-in whose TRV device carries a sensor selector.

    ``state`` is what the selector currently reports; ``None`` stands for a
    selector that publishes no state. ``trv`` is the registry entry the
    lookup starts from, so a test can hand it one that belongs to no
    device; it is the first of ``entries`` unless given separately.
    """
    mock_self = _make_self()
    if trv is None:
        trv = _registry_entry("climate.trv1")
    selector = _registry_entry(
        "select.trv1_temperature_sensor_select",
        translation_key="temperature_sensor_select",
    )
    mock_self._registry = make_entity_registry(
        *(entries if entries is not None else [trv, selector])
    )

    selector_state = None
    if state is not None:
        selector_state = MagicMock()
        selector_state.state = state
        selector_state.attributes = {"options": list(options)}
    mock_self.hass.states.get.return_value = selector_state
    return mock_self


def _selector_calls(mock_self):
    """The select_option payloads the quirk dispatched."""
    return [
        call.args[2]
        for call in mock_self.hass.services.async_call.await_args_list
        if call.args[:2] == ("select", "select_option")
    ]


class TestMaybeSelectExternalSensor:
    """Which sensor the TRV regulates on while BT writes into its input.

    Writing the room temperature into the external input achieves nothing
    while the device regulates on its own sensor, and it lands there on its
    own: a TRVZB that is re-paired comes back on the internal sensor.
    """

    @pytest.mark.asyncio
    async def test_a_trv_on_its_internal_sensor_is_switched_over(self, monkeypatch):
        """The selector is moved onto the option BT writes for."""
        mock_self = _make_selector_self("internal")
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == [
            {"entity_id": "select.trv1_temperature_sensor_select", "option": "external"}
        ]

    @pytest.mark.asyncio
    async def test_a_trv_already_on_an_external_option_is_left_alone(self, monkeypatch):
        """Which external option it is stays its owner's choice.

        Devices offer more than one option naming an external sensor, and
        rewriting the plain one would take that choice back on every write.
        """
        mock_self = _make_selector_self(
            "external_ignore_internal",
            options=("internal", "external", "external_ignore_internal"),
        )
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_trv_on_its_local_sensor_is_switched_to_the_remote_one(
        self, monkeypatch
    ):
        """Zigbee2MQTT 2.14.2 names the options after the temperature source."""
        mock_self = _make_selector_self("local_temperature", options=Z2M_2_14_2_OPTIONS)
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == [
            {
                "entity_id": "select.trv1_temperature_sensor_select",
                "option": "remote_temperature",
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "selected", ["remote_temperature", "remote_source_offline"]
    )
    async def test_a_trv_on_the_remote_source_is_left_alone(
        self, monkeypatch, selected
    ):
        """A device that fell back while the remote value is gone returns by itself."""
        mock_self = _make_selector_self(selected, options=Z2M_2_14_2_OPTIONS)
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_selector_without_the_option_is_not_written(self, monkeypatch):
        """A device that names no external option keeps its selection."""
        mock_self = _make_selector_self("internal", options=("internal",))
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert (
            await quirk.maybe_select_external_sensor(mock_self, "climate.trv1") is False
        )

        assert _selector_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_trv_that_belongs_to_no_device_is_not_written(self, monkeypatch):
        """No device is no sibling, not "every entity without a device".

        A registry entry carrying no ``device_id`` would otherwise match
        every other entity that carries none, and the first one answering
        to the selector's translation key or id fragment would be written
        as if it sat on this TRV.
        """
        trv = _registry_entry("climate.trv1", device_id=None)
        stray = _registry_entry(
            "select.somewhere_else_temperature_sensor_select",
            translation_key="temperature_sensor_select",
            device_id=None,
        )
        mock_self = _make_selector_self("internal", entries=[trv, stray], trv=trv)
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert (
            await quirk.maybe_select_external_sensor(mock_self, "climate.trv1") is False
        )

        assert _selector_calls(mock_self) == []

    @pytest.mark.parametrize("reported", ["unavailable", "unknown"])
    @pytest.mark.asyncio
    async def test_a_selector_that_is_not_reporting_is_not_written(
        self, monkeypatch, reported
    ):
        """A selector naming no option is in no state to be given one.

        The device behind an unavailable or unknown selector is out of
        reach, so the write would fail; the options the entity still lists
        are the ones it had when it was last reachable.
        """
        mock_self = _make_selector_self(reported)
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert (
            await quirk.maybe_select_external_sensor(mock_self, "climate.trv1") is False
        )

        assert _selector_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_the_translation_key_wins_over_an_earlier_id_match(self, monkeypatch):
        """The key names the selector; the id fragment only guesses at it.

        A device can carry a second select whose id reads like the
        selector, a leftover from a rename. The registry hands that one
        out first, so matching per entry would write to it and never
        reach the entry that names itself.
        """
        trv = _registry_entry("climate.trv1")
        decoy = _registry_entry("select.trv1_temperature_sensor_select_old")
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_selector_self("internal", entries=[trv, decoy, selector])
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == [
            {"entity_id": "select.trv1_temperature_sensor_select", "option": "external"}
        ]

    @pytest.mark.asyncio
    async def test_a_selector_that_names_itself_nothing_is_found_by_its_id(
        self, monkeypatch
    ):
        """Not every integration publishes a translation key.

        The id is the only handle left on such an entry, so it stays the
        fallback for the siblings that carry no key.
        """
        trv = _registry_entry("climate.trv1")
        unnamed = _registry_entry("select.trv1_temperature_sensor_select")
        mock_self = _make_selector_self("internal", entries=[trv, unnamed])
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _selector_calls(mock_self) == [
            {"entity_id": "select.trv1_temperature_sensor_select", "option": "external"}
        ]

    @pytest.mark.asyncio
    async def test_a_sibling_that_names_something_else_is_left_alone(self, monkeypatch):
        """An entry with a key of its own has said what it is.

        Guessing at its id would write the sensor choice into whatever
        else the device exposes, so the fallback passes it by.
        """
        trv = _registry_entry("climate.trv1")
        named_otherwise = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="valve_opening_degree",
        )
        unrelated = _registry_entry("select.trv1_backlight")
        mock_self = _make_selector_self(
            "internal", entries=[trv, named_otherwise, unrelated]
        )
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert (
            await quirk.maybe_select_external_sensor(mock_self, "climate.trv1") is False
        )

        assert _selector_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_device_without_a_selector_is_not_written(self, monkeypatch):
        """Nothing on the device answers for the sensor choice."""
        trv = _registry_entry("climate.trv1")
        mock_self = _make_selector_self("internal", entries=[trv])
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert (
            await quirk.maybe_select_external_sensor(mock_self, "climate.trv1") is False
        )

        assert _selector_calls(mock_self) == []


class TestExternalTemperatureWriteSelectsTheSensor:
    """The write and the sensor choice belong to the same intent."""

    @pytest.mark.asyncio
    async def test_writing_the_input_also_points_the_selector_at_it(self, monkeypatch):
        """A value written into an input the device ignores changes nothing.

        This pins the wiring rather than either half: the selector check
        has to happen on the path that writes the value, because that is
        the only path that knows a value was written.
        """
        trv = _registry_entry("climate.trv1")
        number = _registry_entry(
            "number.trv1_external_temperature_input",
            translation_key="external_temperature_input",
        )
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_selector_self("internal", entries=[trv, number, selector])
        mock_self.real_trvs = {
            "climate.trv1": trv_record(entity_id="climate.trv1", model="TRVZB")
        }
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.42
        )

        payloads = [
            call.args[2] for call in mock_self.hass.services.async_call.await_args_list
        ]
        assert payloads == [
            {"entity_id": "number.trv1_external_temperature_input", "value": 21.4},
            {
                "entity_id": "select.trv1_temperature_sensor_select",
                "option": "external",
            },
        ]


class TestExternalTemperatureIsNotMirroredIntoItsOwnSource:
    """A reading the TRV took itself is not written back into it (#2751)."""

    @staticmethod
    def _trv_with_room_sensor(
        monkeypatch, room_sensor, selected="internal", options=("internal", "external")
    ):
        trv = _registry_entry("climate.trv1")
        number = _registry_entry(
            "number.trv1_external_temperature_input",
            translation_key="external_temperature_input",
        )
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_selector_self(
            selected, options, entries=[trv, number, selector, room_sensor]
        )
        mock_self.sensor_entity_id = room_sensor.entity_id
        mock_self.real_trvs = {
            "climate.trv1": trv_record(entity_id="climate.trv1", model="TRVZB")
        }
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )
        return mock_self

    @pytest.mark.asyncio
    async def test_a_room_sensor_on_the_trv_itself_is_not_written_back(
        self, monkeypatch
    ):
        """On the remote option the TRV reports the written value as its own.

        Mirroring its own reading into it, and switching it over to that
        input, freezes the reading at the value of the first write.
        """
        mock_self = self._trv_with_room_sensor(
            monkeypatch, _registry_entry("sensor.trv1_temperature")
        )

        assert (
            await quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.4)
            is False
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.parametrize(
        ("selected", "options", "internal"),
        [
            ("external", ("internal", "external"), "internal"),
            ("remote_temperature", Z2M_2_14_2_OPTIONS, "local_temperature"),
            ("remote_source_offline", Z2M_2_14_2_OPTIONS, "local_temperature"),
        ],
    )
    @pytest.mark.asyncio
    async def test_a_selector_left_on_the_remote_option_is_moved_back(
        self, monkeypatch, selected, options, internal
    ):
        """A TRV an earlier write left on its fed value regulates on its own again.

        Otherwise it keeps reporting the last value written into it.
        """
        mock_self = self._trv_with_room_sensor(
            monkeypatch, _registry_entry("sensor.trv1_temperature"), selected, options
        )

        assert (
            await quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.4)
            is False
        )
        assert _number_writes(mock_self) == []
        assert _selector_calls(mock_self) == [
            {"entity_id": "select.trv1_temperature_sensor_select", "option": internal}
        ]

    @pytest.mark.asyncio
    async def test_a_selector_offering_no_internal_option_is_left_alone(
        self, monkeypatch
    ):
        """Without an option to go back to, nothing is selected."""
        mock_self = self._trv_with_room_sensor(
            monkeypatch,
            _registry_entry("sensor.trv1_temperature"),
            "external",
            ("external",),
        )

        assert (
            await quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.4)
            is False
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_a_room_sensor_on_another_device_is_still_mirrored(self, monkeypatch):
        """Only the TRV's own reading is held back."""
        mock_self = self._trv_with_room_sensor(
            monkeypatch,
            _registry_entry("sensor.living_room_temperature", device_id="dev2"),
        )

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.4
        )
        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_external_temperature_input", "value": 21.4}
        ]


VALVE_OPENING = "number.trv1_valve_opening_degree"
VALVE_CLOSING = "number.trv1_valve_closing_degree"
VALVE_GENERIC = "number.trv1_valve_position"

WRITE_REFUSALS = [
    HomeAssistantError("device did not answer"),
    ServiceValidationError("value is out of range"),
    OSError("connection reset"),
]
WRITE_REFUSAL_IDS = ["unreachable", "out_of_range", "transport"]


def _valve_number(entity_id, translation_key=None):
    """A number entity on the TRV's device that the valve write can pick up."""
    return _registry_entry(entity_id, translation_key=translation_key)


class TestValveWriteTheDeviceRefuses:
    """A refused valve write is reported, not raised.

    Batteries sleep, devices go out of reach, an integration reloads its
    config entry, and a number entity may declare a narrower range than the
    percentage handed to it. All of these answer a blocking service call with
    a ``HomeAssistantError``. Raising it strands the caller in two ways: the
    complement of a written opening degree never goes out, leaving the valve
    on a range nobody asked for, and the deferred half of the de-sticking bump
    runs in a background task where nothing is left to catch it.
    """

    @staticmethod
    def _trvzb_carrying(monkeypatch, numbers):
        """A TRVZB whose device carries the given number entities."""
        trv = _registry_entry(ENTITY)
        registry = make_entity_registry(trv, *numbers)
        monkeypatch.setattr(quirk.er, "async_get", lambda hass: registry, raising=True)

        mock_self = _make_self()
        mock_self.in_maintenance = False
        mock_self.is_removed = False
        mock_self.real_trvs = {ENTITY: trv_record(entity_id=ENTITY, model="TRVZB")}
        return mock_self

    @pytest.mark.parametrize(
        "refused_entity", [VALVE_OPENING, VALVE_CLOSING], ids=["opening", "closing"]
    )
    @pytest.mark.parametrize("refusal", WRITE_REFUSALS, ids=WRITE_REFUSAL_IDS)
    @pytest.mark.asyncio
    async def test_a_refusal_is_reported_rather_than_raised(
        self, monkeypatch, refused_entity, refusal
    ):
        """Either degree may be refused; both yield False."""
        mock_self = self._trvzb_carrying(
            monkeypatch,
            [
                _valve_number(VALVE_OPENING, "valve_opening_degree"),
                _valve_number(VALVE_CLOSING, "valve_closing_degree"),
            ],
        )

        async def _refuse(_domain, _service, data, **_kwargs):
            if data["entity_id"] == refused_entity:
                raise refusal

        mock_self.hass.services.async_call = AsyncMock(side_effect=_refuse)

        assert (
            await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30) is False
        )

    @pytest.mark.parametrize("refusal", WRITE_REFUSALS, ids=WRITE_REFUSAL_IDS)
    @pytest.mark.asyncio
    async def test_a_refused_fallback_write_is_reported_too(self, monkeypatch, refusal):
        """A device naming neither degree is written through the same handler."""
        mock_self = self._trvzb_carrying(monkeypatch, [_valve_number(VALVE_GENERIC)])
        mock_self.hass.services.async_call = AsyncMock(side_effect=refusal)

        assert (
            await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30) is False
        )

    @pytest.mark.parametrize("refusal", WRITE_REFUSALS, ids=WRITE_REFUSAL_IDS)
    @pytest.mark.asyncio
    async def test_a_refused_deferred_write_does_not_strand_its_task(
        self, monkeypatch, refusal
    ):
        """The write carrying the requested position has no caller left.

        The de-sticking bump has already driven the valve further open by the
        time it goes out, and the commanded position is recorded as taken. An
        error escaping the background task leaves the valve on the bump.
        """
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self = self._trvzb_carrying(
            monkeypatch, [_valve_number(VALVE_OPENING, "valve_opening_degree")]
        )
        mock_self.real_trvs[ENTITY].last_valve_percent = 40

        async def _refuse(_domain, _service, data, **_kwargs):
            if data["value"] == 5:
                raise refusal

        mock_self.hass.services.async_call = AsyncMock(side_effect=_refuse)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = mock_self.real_trvs[ENTITY].extra["_trvzb_valve_bump_task"]
        await asyncio.wait([task])

        assert task.exception() is None


class TestExternalTemperatureWriteTheDeviceRefuses:
    """A refused write is reported, not raised.

    Batteries sleep, devices go out of reach, an integration reloads its
    config entry, and a device may declare a narrower range than the clamp
    the quirk applies. All of these answer a blocking service call with a
    ``HomeAssistantError``. Raising it here would abandon the caller's own
    work on the room temperature it just accepted, so the quirk reports the
    write as declined instead.
    """

    @staticmethod
    def _device_on_the_internal_sensor(monkeypatch):
        """A TRVZB whose device carries both the input and the selector."""
        trv = _registry_entry("climate.trv1")
        number = _registry_entry(
            "number.trv1_external_temperature_input",
            translation_key="external_temperature_input",
        )
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_selector_self("internal", entries=[trv, number, selector])
        mock_self.real_trvs = {
            "climate.trv1": trv_record(entity_id="climate.trv1", model="TRVZB")
        }
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )
        return mock_self

    @pytest.mark.parametrize("failing_domain", ["number", "select"])
    @pytest.mark.parametrize(
        "refusal",
        [
            HomeAssistantError("device did not answer"),
            ServiceValidationError("value is out of range"),
            OSError("connection reset"),
        ],
        ids=["unreachable", "out_of_range", "transport"],
    )
    @pytest.mark.asyncio
    async def test_a_refusal_is_reported_rather_than_raised(
        self, monkeypatch, failing_domain, refusal
    ):
        """The answer and the write log say whether the input took the value."""
        mock_self = self._device_on_the_internal_sensor(monkeypatch)

        async def _refuse(domain, *args, **kwargs):
            if domain == failing_domain:
                raise refusal

        mock_self.hass.services.async_call = AsyncMock(side_effect=_refuse)

        trv_state = mock_self.real_trvs["climate.trv1"]
        input_took_it = failing_domain == "select"

        answer = await log_quirk_write(
            trv_state.write_log,
            "external_temperature",
            21.42,
            quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.42),
        )

        assert answer is input_took_it
        assert logged_writes(trv_state, "external_temperature") == [
            ("sent" if input_took_it else "failed", 21.4)
        ]


def _trvzb_with_numbers(monkeypatch, numbers, *, model="TRVZB"):
    """A TRVZB whose device carries ``numbers`` and accepts every write."""
    registry = make_entity_registry(_registry_entry(ENTITY), *numbers)
    monkeypatch.setattr(quirk.er, "async_get", lambda hass: registry, raising=True)
    mock_self = _make_self()
    mock_self.in_maintenance = False
    mock_self.real_trvs = {ENTITY: trv_record(entity_id=ENTITY, model=model)}
    return mock_self


def _number_writes(mock_self):
    """The number.set_value payloads the quirk dispatched, in order."""
    return [
        call.args[2]
        for call in mock_self.hass.services.async_call.await_args_list
        if call.args[:2] == ("number", "set_value")
    ]


class TestValveNumbersWithoutATranslationKey:
    """A valve number that carries no key is found by the names it does carry."""

    @pytest.mark.parametrize(
        ("opening", "closing"),
        [
            (_registry_entry(VALVE_OPENING), _registry_entry(VALVE_CLOSING)),
            (
                make_registry_entry(
                    "number.radiator_a",
                    unique_id="0x1234_valve_opening_degree",
                    device_id="dev1",
                ),
                make_registry_entry(
                    "number.radiator_b",
                    unique_id="0x1234_valve_closing_degree",
                    device_id="dev1",
                ),
            ),
            (
                make_registry_entry(
                    "number.radiator_a",
                    original_name="Valve opening degree",
                    device_id="dev1",
                ),
                make_registry_entry(
                    "number.radiator_b",
                    original_name="Valve closing degree",
                    device_id="dev1",
                ),
            ),
        ],
        ids=["entity_id", "unique_id", "original_name"],
    )
    @pytest.mark.asyncio
    async def test_the_opening_and_its_complement_are_written(
        self, monkeypatch, opening, closing
    ):
        """The opening degree takes the position, the closing degree the rest."""
        mock_self = _trvzb_with_numbers(monkeypatch, [opening, closing])

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30)

        assert _number_writes(mock_self) == [
            {"entity_id": opening.entity_id, "value": 30},
            {"entity_id": closing.entity_id, "value": 70},
        ]

    @pytest.mark.asyncio
    async def test_a_generic_valve_number_is_preferred_over_a_position(
        self, monkeypatch
    ):
        """Without either degree, a number naming the valve takes the position."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [
                _valve_number("number.trv1_motor_degree"),
                _valve_number("number.trv1_position_limit"),
                _valve_number("number.trv1_valve_target"),
            ],
        )

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30)

        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_valve_target", "value": 30}
        ]

    @pytest.mark.asyncio
    async def test_a_position_number_is_preferred_over_any_other_match(
        self, monkeypatch
    ):
        """Among generic matches that do not name the valve, position comes first."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [
                _valve_number("number.trv1_motor_degree"),
                _valve_number("number.trv1_position_limit"),
            ],
        )

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30)

        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_position_limit", "value": 30}
        ]

    @pytest.mark.asyncio
    async def test_a_number_keyed_as_something_else_is_no_valve(self, monkeypatch):
        """The external temperature input is a number, but no valve channel."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [
                _registry_entry(
                    "number.trv1_external_temperature_input",
                    translation_key="external_temperature_input",
                )
            ],
        )

        assert quirk.has_valve_channel(mock_self, ENTITY) is False
        assert (
            await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30) is False
        )
        assert _number_writes(mock_self) == []


class TestOverrideSetValveEdges:
    """The valve override around its de-sticking bump."""

    @pytest.mark.asyncio
    async def test_a_trv_bt_does_not_hold_is_declined(self, writes):
        """Without the TRV's record there is no position to start from."""
        mock_self, _ = _make_valve_self(last_percent=40)
        mock_self.real_trvs = dict[str, Trv]()

        assert await quirk.override_set_valve(mock_self, ENTITY, 30) is False
        assert writes == []

    @pytest.mark.asyncio
    async def test_a_position_that_is_no_number_is_declined(self, writes):
        """The adapter's own valve channel is left to handle it."""
        mock_self, _ = _make_valve_self(last_percent=40)

        assert await quirk.override_set_valve(mock_self, ENTITY, "half") is False
        assert writes == []

    @pytest.mark.asyncio
    async def test_a_refused_bump_still_writes_the_target(self, monkeypatch):
        """A device that did not take the bump is handed the target directly."""
        recorded = []

        async def _write(_self, _entity_id, percent):
            recorded.append(percent)
            return percent != 50

        monkeypatch.setattr(quirk, "maybe_set_sonoff_valve_percent", _write)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        assert await quirk.override_set_valve(mock_self, ENTITY, 5) is True

        assert recorded == [50, 5]
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_a_bump_the_loop_can_no_longer_cancel_is_no_pending_write(
        self, writes
    ):
        """A reference left behind by a closed loop does not stand in for a bump.

        Cancelling a task whose loop is closed raises; the close that
        follows is then treated as the first one and bumps again.
        """
        stale = create_autospec(asyncio.Task, instance=True)
        stale.done.return_value = False
        stale.cancel.side_effect = RuntimeError("Event loop is closed")
        mock_self, trv_state = _make_valve_self(last_percent=40)
        trv_state.extra["_trvzb_valve_bump_task"] = stale

        handled = await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = trv_state.extra.get("_trvzb_valve_bump_task")

        try:
            assert handled is True
            assert writes == [50]
            assert task is not None and task is not stale
        finally:
            await _settle(task)


class TestTheDeferredValveWrite:
    """The target a bump deferred lands only while it is still the newest."""

    @pytest.mark.asyncio
    async def test_it_lands_after_the_delay(self, writes, monkeypatch):
        """The baseline: the deferred target follows the bump."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert writes == [50, 5]

    @pytest.mark.asyncio
    async def test_a_trv_removed_meanwhile_is_not_written(self, writes, monkeypatch):
        """A TRV that left the thermostat during the delay takes no write."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        mock_self.real_trvs = dict[str, Trv]()
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert writes == [50]

    @pytest.mark.asyncio
    async def test_a_thermostat_removed_meanwhile_does_not_write(
        self, writes, monkeypatch
    ):
        """A thermostat removed during the delay leaves the valve alone."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        mock_self.is_removed = True
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert writes == [50]

    @pytest.mark.asyncio
    async def test_the_removal_cancels_the_waiting_write(self, writes, monkeypatch):
        """The deferred write is the thermostat's own work and ends with it."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.01)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = trv_state.extra["_trvzb_valve_bump_task"]
        cancelled = mock_self.task_manager.cancel_all()
        await asyncio.wait(cancelled)
        await asyncio.sleep(0.02)

        assert task in cancelled
        assert writes == [50]

    @pytest.mark.asyncio
    async def test_a_removed_thermostat_closes_without_deferring(self, writes):
        """Once the removal has closed the task owner, the close goes out at once.

        The bump has already opened the valve; with no deferred write to
        follow it, leaving the valve there would hold it further open than
        asked for.
        """
        mock_self, trv_state = _make_valve_self(last_percent=40)
        mock_self.task_manager.cancel_all()

        assert await quirk.override_set_valve(mock_self, ENTITY, 5) is True

        assert writes == [50, 5]
        assert "_trvzb_valve_bump_task" not in trv_state.extra

    @pytest.mark.asyncio
    async def test_a_superseded_write_is_dropped(self, writes, monkeypatch):
        """A newer bump sequence owns the valve; the older target stays off it."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        trv_state.extra["_trvzb_valve_bump_seq"] += 1
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert writes == [50]

    @pytest.mark.asyncio
    async def test_a_write_cancelled_during_the_delay_never_lands(
        self, writes, monkeypatch
    ):
        """Cancelling the waiting task drops the target it carried."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.01)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = trv_state.extra["_trvzb_valve_bump_task"]
        await asyncio.sleep(0)
        task.cancel()
        await asyncio.wait([task])
        await asyncio.sleep(0.02)

        assert writes == [50]

    @pytest.mark.asyncio
    async def test_a_failing_write_is_logged_not_raised(self, monkeypatch, caplog):
        """Nothing awaits the background task, so its error goes to the log."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)

        async def _write(_self, _entity_id, percent):
            if percent == 5:
                raise RuntimeError("integration is shutting down")
            return True

        monkeypatch.setattr(quirk, "maybe_set_sonoff_valve_percent", _write)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        with caplog.at_level("DEBUG", logger=quirk.__name__):
            await quirk.override_set_valve(mock_self, ENTITY, 5)
            task = trv_state.extra["_trvzb_valve_bump_task"]
            await asyncio.wait([task])

        assert task.exception() is None
        assert "did not reach" in caplog.text
        assert "integration is shutting down" in caplog.text

    @staticmethod
    async def _close_whose_target_fails(monkeypatch, failure):
        """Close 40 to 5, record 5 as the delegate does, and run the deferred write."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)

        async def _write(_self, _entity_id, percent):
            if percent == 5:
                if isinstance(failure, Exception):
                    raise failure
                return False
            return True

        monkeypatch.setattr(quirk, "maybe_set_sonoff_valve_percent", _write)
        mock_self, trv_state = _make_valve_self(last_percent=40)
        assert await quirk.override_set_valve(mock_self, ENTITY, 5) is True
        trv_state.last_valve_percent = 5
        return mock_self, trv_state

    @pytest.mark.parametrize(
        "failure",
        [False, RuntimeError("integration is shutting down")],
        ids=["refused", "raised"],
    )
    @pytest.mark.asyncio
    async def test_a_failed_write_drops_the_recorded_position(
        self, monkeypatch, caplog, failure
    ):
        """A target the device did not take is written again on the next cycle.

        The close was reported as taken when the bump went out, so the
        record has to drop it; otherwise the next cycle finds the valve at
        the target and leaves it on the bump opening.
        """
        mock_self, trv_state = await self._close_whose_target_fails(
            monkeypatch, failure
        )

        with caplog.at_level("WARNING", logger=quirk.__name__):
            await trv_state.extra["_trvzb_valve_bump_task"]

        assert trv_state.last_valve_percent is None
        assert controlling._valve_repeat_readback(mock_self, ENTITY, 5) is None
        # The quirk's own warnings: asyncio adds one for a slow step.
        warnings = [
            r
            for r in caplog.records
            if r.levelname == "WARNING" and r.name == quirk.__name__
        ]
        assert len(warnings) == 1
        assert "did not reach" in warnings[0].getMessage()

    @pytest.mark.asyncio
    async def test_a_failed_write_already_superseded_keeps_the_record(
        self, monkeypatch
    ):
        """A write that started while the failing one was on the wire owns the record."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)

        async def _write(bt, entity_id, percent):
            if percent == 5:
                bt.real_trvs[entity_id].extra["_trvzb_valve_bump_seq"] += 1
                return False
            return True

        monkeypatch.setattr(quirk, "maybe_set_sonoff_valve_percent", _write)
        mock_self, trv_state = _make_valve_self(last_percent=40)
        await quirk.override_set_valve(mock_self, ENTITY, 5)
        trv_state.last_valve_percent = 5

        await trv_state.extra["_trvzb_valve_bump_task"]

        assert trv_state.last_valve_percent == 5

    @pytest.mark.asyncio
    async def test_a_landed_write_keeps_the_record(self, writes, monkeypatch):
        """The target the device took stays on record."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self, trv_state = _make_valve_self(last_percent=40)

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        trv_state.last_valve_percent = 5
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert writes == [50, 5]
        assert trv_state.last_valve_percent == 5


class TestWhichClosesBump:
    """Only a close that lands at a small opening takes the bump."""

    @pytest.mark.parametrize(
        ("last", "target", "bump"), [(40, 5, 50), (40, 0, 50), (6, 5, 16), (89, 0, 99)]
    )
    @pytest.mark.asyncio
    async def test_a_close_to_a_small_opening_bumps(self, writes, last, target, bump):
        """The bump opens the valve by the delta before the target follows."""
        mock_self, trv_state = _make_valve_self(last_percent=last)

        await quirk.override_set_valve(mock_self, ENTITY, target)
        task = trv_state.extra.get("_trvzb_valve_bump_task")

        try:
            assert writes == [bump]
            assert task is not None and not task.done()
        finally:
            await _settle(task)

    @pytest.mark.parametrize(
        ("last", "target"), [(61, 45), (45, 25), (40, 6), (90, 0), (95, 5), (100, 0)]
    )
    @pytest.mark.asyncio
    async def test_any_other_close_goes_out_directly(self, writes, last, target):
        """A close to a larger opening, or one the bump would drive to the end stop.

        A bump from 90 % or more could open the valve no further than its
        end stop, so the target goes out at once.
        """
        mock_self, trv_state = _make_valve_self(last_percent=last)

        assert await quirk.override_set_valve(mock_self, ENTITY, target) is True

        assert writes == [target]
        assert "_trvzb_valve_bump_task" not in trv_state.extra


class TestExternalTemperatureIsOnlyWrittenWhereItCanLand:
    """The input is written for a Sonoff device and a numeric reading only."""

    @staticmethod
    def _device_with_input(monkeypatch, model):
        number = _registry_entry(
            "number.trv1_external_temperature_input",
            translation_key="external_temperature_input",
        )
        return _trvzb_with_numbers(monkeypatch, [number], model=model)

    @pytest.mark.parametrize("model", ["TS0601", "", None])
    @pytest.mark.asyncio
    async def test_a_device_of_another_model_is_not_written(self, monkeypatch, model):
        """An input of the same name on another device means something else."""
        mock_self = self._device_with_input(monkeypatch, model)

        assert (
            await quirk.maybe_set_external_temperature(mock_self, ENTITY, 21.0) is False
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.parametrize("reading", [None, "unknown"])
    @pytest.mark.asyncio
    async def test_a_reading_that_is_no_number_is_not_written(
        self, monkeypatch, reading
    ):
        """Without a room temperature the input keeps its last value."""
        mock_self = self._device_with_input(monkeypatch, "TRVZB")

        assert (
            await quirk.maybe_set_external_temperature(mock_self, ENTITY, reading)
            is False
        )
        mock_self.hass.services.async_call.assert_not_awaited()

    @pytest.mark.parametrize(("reading", "written"), [(-3.0, 0.0), (120.0, 99.9)])
    @pytest.mark.asyncio
    async def test_the_reading_is_clamped_to_the_input_range(
        self, monkeypatch, reading, written
    ):
        """The input takes 0 to 99.9 degrees."""
        mock_self = self._device_with_input(monkeypatch, "TRVZB")

        assert await quirk.maybe_set_external_temperature(mock_self, ENTITY, reading)

        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_external_temperature_input", "value": written}
        ]


class TestNothingFollowsTheRelease:
    """A write under way when the devices are released is the last one.

    The bump and the external input are written first, and what follows
    them, the deferred target and the sensor selector, are writes of their
    own that the released devices do not get.
    """

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_target_a_bump_deferred_is_not_sent(self, monkeypatch, scope):
        """The valve stays on the bump; the user owns it from the release on."""
        monkeypatch.setattr(quirk, "_TRVZB_CLOSE_BUMP_DELAY_S", 0.0)
        mock_self = _trvzb_with_numbers(
            monkeypatch, [_valve_number(VALVE_OPENING, "valve_opening_degree")]
        )
        mock_self.is_removed = False
        trv_state = mock_self.real_trvs[ENTITY]
        trv_state.last_valve_percent = 40

        assert await quirk.override_set_valve(mock_self, ENTITY, 5) is True
        release_device(mock_self, ENTITY, scope)
        await trv_state.extra["_trvzb_valve_bump_task"]

        assert _number_writes(mock_self) == [{"entity_id": VALVE_OPENING, "value": 50}]
        assert trv_state.last_valve_percent == 40

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_the_selector_is_not_moved_after_the_input(self, monkeypatch, scope):
        """The input went out; the selector that would follow it does not."""
        device = TestExternalTemperatureWriteTheDeviceRefuses
        mock_self = device._device_on_the_internal_sensor(monkeypatch)

        async def released_during_the_input(domain, *_args, **_kwargs):
            if domain == "number":
                release_device(mock_self, "climate.trv1", scope)

        mock_self.hass.services.async_call = AsyncMock(
            side_effect=released_during_the_input
        )

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.4
        )
        assert len(_number_writes(mock_self)) == 1
        assert _selector_calls(mock_self) == []


def _paired_trvzb(monkeypatch, reported_opening):
    """A TRVZB with both degrees whose opening degree reports ``reported_opening``."""
    mock_self = _trvzb_with_numbers(
        monkeypatch,
        [
            _valve_number(VALVE_OPENING, "valve_opening_degree"),
            _valve_number(VALVE_CLOSING, "valve_closing_degree"),
        ],
    )
    mock_self.real_trvs[ENTITY].last_valve_percent = 40
    states = {VALVE_OPENING: State(VALVE_OPENING, reported_opening)}
    mock_self.hass.states.get = states.get
    return mock_self


class TestTheValvePair:
    """The two degrees of one position go out one at a time.

    The closing degree governs the valve while the TRV idles, the opening
    degree while it heats. A position below the reported opening most likely
    lands in a warm room the TRV idles in, so the closing degree goes first;
    any other position writes the opening degree first.
    """

    @pytest.mark.parametrize(
        ("reported", "percent", "expected"),
        [
            ("60", 0, [(VALVE_CLOSING, 100), (VALVE_OPENING, 0)]),
            ("60", 30, [(VALVE_CLOSING, 70), (VALVE_OPENING, 30)]),
            ("20", 60, [(VALVE_OPENING, 60), (VALVE_CLOSING, 40)]),
            ("30", 30, [(VALVE_OPENING, 30), (VALVE_CLOSING, 70)]),
            (STATE_UNAVAILABLE, 0, [(VALVE_OPENING, 0), (VALVE_CLOSING, 100)]),
            (STATE_UNKNOWN, 0, [(VALVE_OPENING, 0), (VALVE_CLOSING, 100)]),
            ("not a number", 0, [(VALVE_OPENING, 0), (VALVE_CLOSING, 100)]),
        ],
        ids=[
            "closing",
            "closing_part_way",
            "opening",
            "unchanged",
            "unavailable",
            "unknown",
            "not_a_number",
        ],
    )
    @pytest.mark.asyncio
    async def test_the_degree_the_device_most_likely_acts_on_goes_first(
        self, monkeypatch, reported, percent, expected
    ):
        """A close leads with the closing degree, anything else with the opening."""
        mock_self = _paired_trvzb(monkeypatch, reported)

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, percent)

        assert _number_writes(mock_self) == [
            {"entity_id": entity_id, "value": value} for entity_id, value in expected
        ]

    @pytest.mark.asyncio
    async def test_the_second_degree_waits_for_the_pause(self, monkeypatch):
        """One pause on Home Assistant's timer separates the two writes."""
        mock_self = _paired_trvzb(monkeypatch, "20")
        events = []

        async def _wait(_hass, seconds):
            events.append(("wait", seconds))

        async def _write(_domain, _service, data, **_kwargs):
            events.append(("write", data["entity_id"]))

        monkeypatch.setattr(quirk, "wait_for_ha_timer", _wait)
        mock_self.hass.services.async_call = AsyncMock(side_effect=_write)

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 60)

        assert events == [
            ("write", VALVE_OPENING),
            ("wait", quirk._TRVZB_VALVE_PAIR_PAUSE_S),
            ("write", VALVE_CLOSING),
        ]
        assert quirk._TRVZB_VALVE_PAIR_PAUSE_S == 2.0

    @pytest.mark.parametrize("refusal", WRITE_REFUSALS, ids=WRITE_REFUSAL_IDS)
    @pytest.mark.asyncio
    async def test_a_position_taken_in_part_is_forgotten(self, monkeypatch, refusal):
        """The device holds neither the recorded position nor the requested one.

        With the record gone, the next control cycle writes the valve even
        when its target has not moved.
        """
        mock_self = _paired_trvzb(monkeypatch, "60")

        async def _refuse_the_opening(_domain, _service, data, **_kwargs):
            if data["entity_id"] == VALVE_OPENING:
                raise refusal

        mock_self.hass.services.async_call = AsyncMock(side_effect=_refuse_the_opening)

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 0) is False

        assert _number_writes(mock_self) == [
            {"entity_id": VALVE_CLOSING, "value": 100},
            {"entity_id": VALVE_OPENING, "value": 0},
        ]
        assert mock_self.real_trvs[ENTITY].last_valve_percent is None

    @pytest.mark.parametrize("refusal", WRITE_REFUSALS, ids=WRITE_REFUSAL_IDS)
    @pytest.mark.asyncio
    async def test_a_position_refused_whole_keeps_the_record(
        self, monkeypatch, refusal
    ):
        """Nothing reached the device, so it still holds the recorded position."""
        mock_self = _paired_trvzb(monkeypatch, "60")
        mock_self.hass.services.async_call = AsyncMock(side_effect=refusal)

        assert await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 0) is False

        assert len(_number_writes(mock_self)) == 1
        assert mock_self.real_trvs[ENTITY].last_valve_percent == 40

    @pytest.mark.asyncio
    async def test_a_second_degree_cut_off_by_the_deadline_is_forgotten(
        self, monkeypatch
    ):
        """A write the deadline cancels leaves the position taken in part."""
        monkeypatch.setattr(retry, "DEVICE_CALL_TIMEOUT_S", 0.05)
        mock_self = _paired_trvzb(monkeypatch, "60")

        async def _the_second_never_answers(_domain, _service, data, **_kwargs):
            if data["entity_id"] == VALVE_OPENING:
                await asyncio.Event().wait()

        mock_self.hass.services.async_call = AsyncMock(
            side_effect=_the_second_never_answers
        )

        with pytest.raises(retry.DeviceCallTimeoutError):
            async with retry.device_call_deadline():
                await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 0)

        assert mock_self.real_trvs[ENTITY].last_valve_percent is None

    @pytest.mark.parametrize("scope", RELEASE_SCOPES)
    @pytest.mark.asyncio
    async def test_a_release_during_the_pause_withholds_the_second_degree(
        self, monkeypatch, scope
    ):
        """The device is the user's from the release on."""
        mock_self = _paired_trvzb(monkeypatch, "20")

        async def _release(_hass, _seconds):
            release_device(mock_self, ENTITY, scope)

        monkeypatch.setattr(quirk, "wait_for_ha_timer", _release)

        assert (
            await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 60) is False
        )

        assert _number_writes(mock_self) == [{"entity_id": VALVE_OPENING, "value": 60}]


class TestValveReadings:
    """The numbers a valve write set are the ones its position is read back from."""

    @staticmethod
    def _serve(mock_self, states):
        mock_self.hass.states.get.side_effect = states.get

    @pytest.mark.asyncio
    async def test_the_opening_and_closing_degree_are_read_back(self, monkeypatch):
        """Each degree is named with the value the write gave it."""
        opening = _valve_number(VALVE_OPENING, "valve_opening_degree")
        closing = _valve_number(VALVE_CLOSING, "valve_closing_degree")
        mock_self = _trvzb_with_numbers(monkeypatch, [opening, closing])
        states = {
            VALVE_OPENING: State(VALVE_OPENING, "30"),
            VALVE_CLOSING: State(VALVE_CLOSING, "70"),
        }
        self._serve(mock_self, states)

        await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30)
        readings = quirk.valve_readings(mock_self, ENTITY, 30)

        written = {
            payload["entity_id"]: payload["value"]
            for payload in _number_writes(mock_self)
        }
        assert {
            reading.state.entity_id: reading.expected_value for reading in readings
        } == written
        assert [reading.state for reading in readings] == [
            states[VALVE_OPENING],
            states[VALVE_CLOSING],
        ]

    @pytest.mark.asyncio
    async def test_a_generic_number_is_read_back_where_it_was_written(
        self, monkeypatch
    ):
        """Without either degree, the number that took the position is read."""
        mock_self = _trvzb_with_numbers(
            monkeypatch,
            [
                _valve_number("number.trv1_position_limit"),
                _valve_number("number.trv1_valve_target"),
            ],
        )
        self._serve(
            mock_self,
            {
                entity_id: State(entity_id, "30")
                for entity_id in (
                    "number.trv1_position_limit",
                    "number.trv1_valve_target",
                )
            },
        )

        await quirk.maybe_set_sonoff_valve_percent(mock_self, ENTITY, 30)
        readings = quirk.valve_readings(mock_self, ENTITY, 30)

        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_valve_target", "value": 30}
        ]
        assert [
            (reading.state.entity_id, reading.expected_value) for reading in readings
        ] == [("number.trv1_valve_target", 30.0)]

    @pytest.mark.asyncio
    async def test_nothing_is_read_back_while_the_bump_write_is_due(
        self, monkeypatch, writes
    ):
        """The bump opening is held on purpose until the deferred write goes out."""
        opening = _valve_number(VALVE_OPENING, "valve_opening_degree")
        mock_self = _trvzb_with_numbers(monkeypatch, [opening])
        mock_self.is_removed = False
        trv_state = mock_self.real_trvs[ENTITY]
        trv_state.last_valve_percent = 40
        self._serve(mock_self, {VALVE_OPENING: State(VALVE_OPENING, "50")})

        await quirk.override_set_valve(mock_self, ENTITY, 5)
        task = trv_state.extra.get("_trvzb_valve_bump_task")
        try:
            assert task is not None and not task.done()
            assert quirk.valve_readings(mock_self, ENTITY, 5) == []
        finally:
            await _settle(task)

        assert len(quirk.valve_readings(mock_self, ENTITY, 5)) == 1

    def test_a_trv_without_valve_numbers_names_none(self, monkeypatch):
        """No number to read means nothing to compare against."""
        mock_self = _trvzb_with_numbers(monkeypatch, [])
        assert quirk.valve_readings(mock_self, ENTITY, 30) == []


class TestAnAssumedSensorSelector:
    """A selector whose state is assumed shows what was sent, not the device."""

    @staticmethod
    def _assumed_selector(monkeypatch, shown, options):
        mock_self = _make_selector_self(shown, options)
        mock_self.hass.states.get.return_value = State(
            "select.trv1_temperature_sensor_select",
            shown,
            {"options": list(options), "assumed_state": True},
        )
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )
        return mock_self

    @pytest.mark.asyncio
    async def test_the_external_option_shown_is_sent_again(self, monkeypatch):
        """The owner's external option is re-sent, not swapped for another."""
        mock_self = self._assumed_selector(
            monkeypatch, "remote_temperature", Z2M_2_14_2_OPTIONS
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")
        assert _selector_calls(mock_self) == [
            {
                "entity_id": "select.trv1_temperature_sensor_select",
                "option": "remote_temperature",
            }
        ]

    @pytest.mark.asyncio
    async def test_the_offline_report_is_replaced_by_the_external_option(
        self, monkeypatch
    ):
        """``remote_source_offline`` is no choice, so the external option goes out."""
        mock_self = self._assumed_selector(
            monkeypatch, "remote_source_offline", Z2M_2_14_2_OPTIONS
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")
        assert _selector_calls(mock_self) == [
            {
                "entity_id": "select.trv1_temperature_sensor_select",
                "option": "remote_temperature",
            }
        ]

    @pytest.mark.asyncio
    async def test_a_reported_external_option_is_left_alone(self, monkeypatch):
        """A state the device reported confirms the choice; nothing is sent."""
        mock_self = self._assumed_selector(
            monkeypatch, "remote_temperature", Z2M_2_14_2_OPTIONS
        )
        mock_self.hass.states.get.return_value = State(
            "select.trv1_temperature_sensor_select",
            "remote_temperature",
            {"options": list(Z2M_2_14_2_OPTIONS)},
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")
        assert _selector_calls(mock_self) == []


def test_a_trv_the_thermostat_does_not_hold_has_no_valve_readings():
    """Nothing is named for a TRV the thermostat does not control."""
    mock_self = _make_self()
    mock_self.real_trvs = dict[str, Trv]()
    assert quirk.valve_readings(mock_self, ENTITY, 30) == []


ZHA_INPUT = "number.trv1_external_temperature_sensor_value"
ZHA_SWITCH = "switch.trv1_external_temperature_sensor"


def _make_zha_self(monkeypatch, switch_state, *, extra=(), room_sensor=None):
    """A BT stand-in whose TRVZB is paired through ZHA.

    ZHA names the input ``external_temperature_sensor_value`` and offers the
    sensor choice as the ``external_temperature_sensor`` switch. Each entity
    reports its own state; ``switch_state`` is the switch's, ``None`` for a
    switch that publishes none.
    """
    entries = [
        _registry_entry("climate.trv1"),
        _registry_entry(ZHA_INPUT, translation_key="external_temperature_sensor_value"),
        _registry_entry(ZHA_SWITCH, translation_key="external_temperature_sensor"),
        *extra,
    ]
    if room_sensor is not None:
        entries.append(room_sensor)
    mock_self = _make_self()
    mock_self._registry = make_entity_registry(*entries)
    states = {ZHA_INPUT: State(ZHA_INPUT, "20.0", {"min": 0.0, "max": 99.9})}
    if switch_state is not None:
        states[ZHA_SWITCH] = State(ZHA_SWITCH, switch_state)
    mock_self.hass.states.get.side_effect = states.get
    mock_self._states = states
    if room_sensor is not None:
        mock_self.sensor_entity_id = room_sensor.entity_id
    mock_self.real_trvs = {
        "climate.trv1": trv_record(entity_id="climate.trv1", model="TRVZB")
    }
    monkeypatch.setattr(
        quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
    )
    return mock_self


def _service_calls(mock_self):
    """Every service call the quirk dispatched, as (domain, service, data)."""
    return [
        call.args[:3] for call in mock_self.hass.services.async_call.await_args_list
    ]


class TestATrvzbPairedThroughZha:
    """ZHA exposes the input and the sensor choice under its own names."""

    @pytest.mark.asyncio
    async def test_the_room_temperature_reaches_the_input_and_the_switch_is_turned_on(
        self, monkeypatch
    ):
        """The input is found under ZHA's key, and the switch has it read."""
        mock_self = _make_zha_self(monkeypatch, STATE_OFF)

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.42
        )

        assert _service_calls(mock_self) == [
            ("number", "set_value", {"entity_id": ZHA_INPUT, "value": 21.4}),
            ("switch", "turn_on", {"entity_id": ZHA_SWITCH}),
        ]

    @pytest.mark.asyncio
    async def test_a_switch_already_on_is_left_alone(self, monkeypatch):
        """Only the value goes out to a device already reading the input."""
        mock_self = _make_zha_self(monkeypatch, STATE_ON)

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.42
        )

        assert _service_calls(mock_self) == [
            ("number", "set_value", {"entity_id": ZHA_INPUT, "value": 21.4})
        ]
        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

    @pytest.mark.parametrize("switch_state", [None, STATE_UNAVAILABLE, STATE_UNKNOWN])
    @pytest.mark.asyncio
    async def test_a_switch_not_reporting_is_not_switched(
        self, monkeypatch, switch_state
    ):
        """A device whose switch reports nothing is in no state to take a command."""
        mock_self = _make_zha_self(monkeypatch, switch_state)

        assert not await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")
        assert not await quirk.maybe_select_internal_sensor(mock_self, "climate.trv1")

        assert _service_calls(mock_self) == []

    @pytest.mark.asyncio
    async def test_a_device_with_a_select_is_switched_through_the_select(
        self, monkeypatch
    ):
        """The switch only stands in for a select the device does not carry."""
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_zha_self(monkeypatch, STATE_OFF, extra=[selector])
        mock_self._states[selector.entity_id] = State(
            selector.entity_id, "internal", {"options": ["internal", "external"]}
        )

        assert await quirk.maybe_select_external_sensor(mock_self, "climate.trv1")

        assert _service_calls(mock_self) == [
            (
                "select",
                "select_option",
                {"entity_id": selector.entity_id, "option": "external"},
            )
        ]

    @pytest.mark.asyncio
    async def test_a_room_sensor_on_the_trv_itself_turns_the_switch_off(
        self, monkeypatch
    ):
        """A TRV left on its own fed reading regulates on its own sensor again."""
        mock_self = _make_zha_self(
            monkeypatch,
            STATE_ON,
            room_sensor=_registry_entry("sensor.trv1_temperature"),
        )

        assert (
            await quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.4)
            is False
        )

        assert _service_calls(mock_self) == [
            ("switch", "turn_off", {"entity_id": ZHA_SWITCH})
        ]

    @pytest.mark.parametrize(
        ("switch_state", "switched"), [(STATE_ON, True), (STATE_OFF, False)]
    )
    @pytest.mark.asyncio
    async def test_turning_back_reports_whether_this_call_switched(
        self, monkeypatch, switch_state, switched
    ):
        """A switch already off takes no command and reports no move."""
        mock_self = _make_zha_self(monkeypatch, switch_state)

        assert (
            await quirk.maybe_select_internal_sensor(mock_self, "climate.trv1")
            is switched
        )

        assert len(_service_calls(mock_self)) == int(switched)


def _keeping(record: Trv, keep: bool) -> Trv:
    """Return ``record`` with its ``keep_sensor_selection`` option set to ``keep``."""
    record.advanced = {**record.advanced, "keep_sensor_selection": keep}
    return record


class TestTheUserKeepsTheSensorSelection:
    """With ``keep_sensor_selection`` on, the sensor choice stays the user's.

    A user who regulates each TRV on its own sensor, so the TRVs' readings
    differ, picks the internal option on purpose. The room temperature still
    goes into the input, so a device switched to it later starts from a
    current value, but the selector or the switch is not touched.
    """

    @staticmethod
    def _z2m_device_on_its_local_sensor(monkeypatch, keep):
        trv = _registry_entry("climate.trv1")
        number = _registry_entry(
            "number.trv1_external_temperature_input",
            translation_key="external_temperature_input",
        )
        selector = _registry_entry(
            "select.trv1_temperature_sensor_select",
            translation_key="temperature_sensor_select",
        )
        mock_self = _make_selector_self(
            "local_temperature", Z2M_2_14_2_OPTIONS, entries=[trv, number, selector]
        )
        mock_self.devices_released = False
        mock_self.released_trvs = set()
        mock_self.real_trvs = {
            "climate.trv1": _keeping(
                trv_record(entity_id="climate.trv1", model="TRVZB"), keep
            )
        }
        monkeypatch.setattr(
            quirk.er, "async_get", lambda hass: mock_self._registry, raising=True
        )
        return mock_self

    @pytest.mark.parametrize(
        ("keep", "selected"), [(True, []), (False, ["remote_temperature"])]
    )
    @pytest.mark.asyncio
    async def test_a_local_selection_stays_while_the_input_is_written(
        self, monkeypatch, keep, selected
    ):
        """The input is written either way; only without the option is it selected."""
        mock_self = self._z2m_device_on_its_local_sensor(monkeypatch, keep)

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.42
        )

        assert _number_writes(mock_self) == [
            {"entity_id": "number.trv1_external_temperature_input", "value": 21.4}
        ]
        assert [call["option"] for call in _selector_calls(mock_self)] == selected

    @pytest.mark.parametrize(
        ("keep", "switched"), [(True, []), (False, [("switch", "turn_on")])]
    )
    @pytest.mark.asyncio
    async def test_a_zha_switch_left_off_stays_off(self, monkeypatch, keep, switched):
        """ZHA's sensor switch is the selector there, and it is kept the same way."""
        mock_self = _make_zha_self(monkeypatch, STATE_OFF)
        mock_self.devices_released = False
        mock_self.released_trvs = set()
        _keeping(mock_self.real_trvs["climate.trv1"], keep)

        assert await quirk.maybe_set_external_temperature(
            mock_self, "climate.trv1", 21.42
        )

        calls = _service_calls(mock_self)
        assert calls[0] == (
            "number",
            "set_value",
            {"entity_id": ZHA_INPUT, "value": 21.4},
        )
        assert [call[:2] for call in calls[1:]] == switched

    @pytest.mark.parametrize(
        ("keep", "selected"), [(True, []), (False, ["local_temperature"])]
    )
    @pytest.mark.asyncio
    async def test_a_room_sensor_on_the_trv_leaves_a_kept_selection_alone(
        self, monkeypatch, keep, selected
    ):
        """No value goes out, and a kept remote selection is not moved back."""
        mock_self = (
            TestExternalTemperatureIsNotMirroredIntoItsOwnSource._trv_with_room_sensor(
                monkeypatch,
                _registry_entry("sensor.trv1_temperature"),
                "remote_temperature",
                Z2M_2_14_2_OPTIONS,
            )
        )
        _keeping(mock_self.real_trvs["climate.trv1"], keep)

        assert (
            await quirk.maybe_set_external_temperature(mock_self, "climate.trv1", 21.4)
            is False
        )

        assert _number_writes(mock_self) == []
        assert [call["option"] for call in _selector_calls(mock_self)] == selected
