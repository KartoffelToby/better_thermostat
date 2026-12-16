"""Two Matter heads apply less of their calibration offset than their entity takes.

Home Assistant's Matter integration publishes the local temperature
calibration of every Matter thermostat with the range the cluster allows,
-12.7 to 12.7 °C, and registers the device with its Matter product id as the
model id. The Aqara W600 (product id 18437) applies an offset from -5.0 to
5.0 °C only; the IKEA LILJEBAGGE (product id 20480) applies none at all on
firmware before 1.1.12, and -2.5 to 2.5 °C from that firmware on.

The offset calibration computes each correction on top of the offset the
device holds, on the assumption that the reported temperature carries that
offset. On either head the reading stays where it was, so without the quirks
the offset runs to the end of the entity's range. With them Better
Thermostat keeps either head inside the range it applies, and on firmware
that applies none neither offers the offset calibration for the LILJEBAGGE
nor writes an offset to it.

The Kasa KE100 behind the Kasa hub is a bridged Matter device without a
product id, registered by its model. Over Matter it applies no offset either;
through the TP-Link integration it does, so its quirk answers by platform.

The Tink Basics TRV (product id 38) reports a temperature without its offset
and takes a negative offset as a positive one. Product id 38 is not unique
across vendors, so its quirk answers by the manufacturer the device registry
names.
"""

from __future__ import annotations

from collections.abc import Mapping
import importlib
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import State
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.better_thermostat import climate, config_flow
from custom_components.better_thermostat.adapters import delegate, generic
from custom_components.better_thermostat.adapters.base import (
    AdapterCapabilities,
    DeviceChannels,
)
from custom_components.better_thermostat.adapters.types import TrvAdapter
from custom_components.better_thermostat.calibration import calculate_calibration_local
from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.desired import DesiredState, TrvDesired
from custom_components.better_thermostat.core.safety import clamp
from custom_components.better_thermostat.core.snapshot import TrvReported
from custom_components.better_thermostat.model_fixes import default, model_quirks
from custom_components.better_thermostat.model_fixes.types import (
    IgnoredOffsetQuirk,
    InitialTweakQuirk,
    ModelQuirks,
    OffsetConventionHost,
    OffsetRangeQuirk,
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.helpers import get_device_model
from custom_components.better_thermostat.utils.quick_setup_rules import (
    detected_calibration_output,
)
from custom_components.better_thermostat.utils.trv_facts import TrvFacts
from tests.factories import (
    DEFAULT_DEVICE_ID,
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    make_snapshot,
    make_state,
    trv_record,
)


def _quirk_module(model: str) -> ModelQuirks:
    """Import the quirk module of a model whose name is no Python identifier."""
    module: object = importlib.import_module(
        f"custom_components.better_thermostat.model_fixes.{model}"
    )
    assert isinstance(module, ModelQuirks)
    return module


W600 = _quirk_module("18437")
LILJEBAGGE = _quirk_module("20480")
KE100 = _quirk_module("KE100")
TINK = _quirk_module("38")

ENTITY_ID = "climate.radiator_thermostat"
OFFSET_ENTITY_ID = "number.radiator_thermostat_temperature_offset"
MATTER_LOWEST_OFFSET = -12.7
MATTER_HIGHEST_OFFSET = 12.7
MEASURED = 22.0
COLD_ROOM = 15.0
WARM_ROOM = 29.0


class SimulatedMatterHead:
    """A Matter head whose offset entity takes the whole range Matter allows.

    Parameters
    ----------
    lowest_applied, highest_applied : float
        The offsets the head applies to the temperature it reports. An
        offset outside them is held by the entity and changes nothing.
    """

    def __init__(self, *, lowest_applied: float, highest_applied: float) -> None:
        self.lowest_applied = lowest_applied
        self.highest_applied = highest_applied
        self.calibration_offset = 0.0
        self.applied_offset = 0.0
        self.written: list[float] = []

    def reading(self) -> float:
        """The temperature the head reports."""
        return round(MEASURED + self.applied_offset, 1)

    def offset_state(self) -> State:
        """The state its offset number entity publishes."""
        return State(
            OFFSET_ENTITY_ID,
            str(self.calibration_offset),
            {
                "min": MATTER_LOWEST_OFFSET,
                "max": MATTER_HIGHEST_OFFSET,
                "step": 0.1,
                "unit_of_measurement": UnitOfTemperature.CELSIUS,
            },
        )

    async def handle_service(
        self, domain: str, service: str, data: Mapping[str, object], **_kwargs: object
    ) -> None:
        """Take the offset a ``number.set_value`` call writes."""
        assert (domain, service) == ("number", "set_value")
        assert data["entity_id"] == OFFSET_ENTITY_ID
        self.calibration_offset = round(float(str(data["value"])), 1)
        self.written.append(self.calibration_offset)
        if self.lowest_applied <= self.calibration_offset <= self.highest_applied:
            self.applied_offset = self.calibration_offset


class _InvertedNarrowRangeQuirks:
    """A quirk surface for a head that negates its offset and applies -2 to 4 K."""

    fix_local_calibration = staticmethod(default.fix_local_calibration)
    fix_target_temperature_calibration = staticmethod(
        default.fix_target_temperature_calibration
    )
    override_set_hvac_mode = staticmethod(default.override_set_hvac_mode)
    override_set_temperature = staticmethod(default.override_set_temperature)
    MIN_CALIBRATION_OFFSET = -2.0
    MAX_CALIBRATION_OFFSET = 4.0

    @staticmethod
    def local_calibration_inverted(host: OffsetConventionHost, entity_id: str) -> bool:
        """The head subtracts its offset."""
        return True


def _w600() -> SimulatedMatterHead:
    return SimulatedMatterHead(lowest_applied=-5.0, highest_applied=5.0)


def _liljebagge() -> SimulatedMatterHead:
    return SimulatedMatterHead(lowest_applied=-2.5, highest_applied=2.5)


def _matter_device(
    manufacturer: str, model: str, product_id: str, sw_version: str | None = None
) -> dr.DeviceEntry:
    """A device registry entry the way Home Assistant's Matter integration makes it."""
    return dr.DeviceEntry(
        id=DEFAULT_DEVICE_ID,
        config_entry_id="matter_entry",
        identifiers={("matter", f"deviceid_0000000000000001-{product_id}")},
        manufacturer=manufacturer,
        model=model,
        model_id=product_id,
        name=model,
        sw_version=sw_version,
    )


def _host(
    monkeypatch: pytest.MonkeyPatch,
    head: SimulatedMatterHead,
    quirks: ModelQuirks,
    *,
    model: str = "18437",
    room: float = COLD_ROOM,
    platform: str = "matter",
) -> ThermostatStandIn:
    """A thermostat driving ``head`` through the generic adapter."""
    entity_registry = make_entity_registry(
        make_registry_entry(ENTITY_ID, platform=platform),
        make_registry_entry(
            OFFSET_ENTITY_ID, platform=platform, translation_key="temperature_offset"
        ),
    )
    monkeypatch.setattr(er, "async_get", lambda _hass: entity_registry)

    bt = ThermostatStandIn()
    bt.kernel_state = make_state()
    bt.name = "better_thermostat"
    bt.device_name = "Test BT"
    bt.tolerance = 0.0
    bt.attr_hvac_action = None
    bt.hvac_action = None
    bt.room_temperature = room
    bt.heat_target_temperature = room
    bt.context = None
    bt.hass = MagicMock()
    bt.hass.states.get = lambda requested: (
        head.offset_state() if requested == OFFSET_ENTITY_ID else None
    )
    bt.hass.services.async_call = AsyncMock(side_effect=head.handle_service)
    bt.real_trvs = {
        ENTITY_ID: trv_record(
            entity_id=ENTITY_ID,
            model=model,
            adapter=generic,
            model_quirks=quirks,
            calibration_offset_ignored=model_quirks.quirk_ignores_calibration_offset(
                quirks, bt, ENTITY_ID
            ),
            calibration=CalibrationOutput.LOCAL_BASED,
            calibration_received=True,
            advanced={"calibration_mode": CalibrationMode.DEFAULT},
            local_temperature_calibration_entity=OFFSET_ENTITY_ID,
            current_temperature=head.reading(),
            local_calibration_step=0.1,
            target_temp_step=0.5,
            min_temp=5.0,
            max_temp=30.0,
        )
    }
    return bt


async def _start(bt: ThermostatStandIn) -> None:
    """Read the offset and its bounds the way startup does."""
    trv = bt.real_trvs[ENTITY_ID]
    trv.last_calibration = await delegate.get_calibration_offset(bt, ENTITY_ID)
    trv.min_local_calibration = await delegate.get_min_calibration_offset(bt, ENTITY_ID)
    trv.max_local_calibration = await delegate.get_max_calibration_offset(bt, ENTITY_ID)


def _through_the_safety_hull(bt: ThermostatStandIn, calibration_offset: float) -> float:
    """Clamp an offset to the TRV's bounds the way the command boundary does."""
    trv = bt.real_trvs[ENTITY_ID]
    snapshot = make_snapshot(
        trvs={
            ENTITY_ID: TrvReported(
                entity_id=ENTITY_ID,
                min_local_calibration=trv.min_local_calibration,
                max_local_calibration=trv.max_local_calibration,
            )
        }
    )
    desired = DesiredState(
        trvs={
            ENTITY_ID: TrvDesired(
                entity_id=ENTITY_ID, calibration_offset=calibration_offset
            )
        }
    )
    clamped = clamp(desired, snapshot).trvs[ENTITY_ID].calibration_offset
    assert clamped is not None
    return clamped


async def _control_cycle(bt: ThermostatStandIn, head: SimulatedMatterHead) -> None:
    """Calibrate once, write the offset and let the head report again."""
    trv = bt.real_trvs[ENTITY_ID]
    calibration_offset = calculate_calibration_local(bt, ENTITY_ID)
    assert calibration_offset is not None
    await delegate.set_calibration_offset(
        bt, ENTITY_ID, _through_the_safety_hull(bt, calibration_offset)
    )
    trv.current_temperature = head.reading()


class TestTheModelIsTheMatterProductId:
    """The quirk modules are named after the model id Matter registers."""

    @pytest.mark.parametrize(
        ("manufacturer", "model", "product_id"),
        [
            ("Aqara", "Radiator Thermostat W600", "18437"),
            ("IKEA of Sweden", "LILJEBAGGE radiator thermostat", "20480"),
            ("Tink GmbH", "TRV", "38"),
        ],
    )
    @pytest.mark.asyncio
    async def test_the_product_id_is_the_model(self, manufacturer, model, product_id):
        device = _matter_device(manufacturer, model, product_id)
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter")
        )
        device_registry = MagicMock(spec=dr.DeviceRegistry)
        device_registry.async_get.side_effect = {DEFAULT_DEVICE_ID: device}.get
        bt = ThermostatStandIn()
        bt.hass = MagicMock()
        bt.device_name = "Test BT"

        with (
            patch.object(er, "async_get", return_value=entity_registry),
            patch.object(dr, "async_get", return_value=device_registry),
        ):
            assert await get_device_model(bt, ENTITY_ID) == product_id

    @pytest.mark.parametrize(
        ("model", "module"), [("18437", W600), ("20480", LILJEBAGGE), ("38", TINK)]
    )
    @pytest.mark.asyncio
    async def test_the_loader_imports_the_module_of_the_product_id(self, model, module):
        bt = ThermostatStandIn()
        bt.device_name = "Test BT"

        async def _import(_hass: object, name: str) -> ModuleType:
            return importlib.import_module(name)

        with patch.object(model_quirks, "async_import_module", side_effect=_import):
            loaded = await model_quirks.load_model_quirks(bt, model, ENTITY_ID)

        assert loaded is module


class TestTheW600IsCalibratedInsideTheRangeItApplies:
    def test_the_quirk_declares_five_kelvin_either_way(self):
        quirks: object = W600
        assert isinstance(quirks, OffsetRangeQuirk)
        assert (quirks.MIN_CALIBRATION_OFFSET, quirks.MAX_CALIBRATION_OFFSET) == (
            -5.0,
            5.0,
        )

    @pytest.mark.asyncio
    async def test_the_bounds_are_the_range_the_head_applies(self, monkeypatch):
        bt = _host(monkeypatch, _w600(), W600)

        assert await delegate.get_min_calibration_offset(bt, ENTITY_ID) == -5.0
        assert await delegate.get_max_calibration_offset(bt, ENTITY_ID) == 5.0

    @pytest.mark.asyncio
    async def test_a_head_without_the_quirk_keeps_the_published_bounds(
        self, monkeypatch
    ):
        bt = _host(monkeypatch, _w600(), default)

        assert (
            await delegate.get_min_calibration_offset(bt, ENTITY_ID)
            == MATTER_LOWEST_OFFSET
        )
        assert (
            await delegate.get_max_calibration_offset(bt, ENTITY_ID)
            == MATTER_HIGHEST_OFFSET
        )

    @pytest.mark.parametrize(
        ("room", "bound"), [(COLD_ROOM, -5.0), (WARM_ROOM, 5.0)], ids=["cold", "warm"]
    )
    @pytest.mark.asyncio
    async def test_a_correction_beyond_the_range_rests_on_its_bound(
        self, monkeypatch, room, bound
    ):
        """Every offset written is one the head applies, and the last one holds.

        The room needs a correction of 7 K, more than the head applies; the
        offset goes to the bound, the head reports the reading it moved to,
        and the next cycles leave the offset there.
        """
        head = _w600()
        bt = _host(monkeypatch, head, W600, room=room)
        await _start(bt)

        for _cycle in range(5):
            await _control_cycle(bt, head)

        assert head.written
        assert all(-5.0 <= written <= 5.0 for written in head.written)
        assert head.calibration_offset == bound
        assert head.applied_offset == bound
        assert bt.real_trvs[ENTITY_ID].last_calibration == bound

    @pytest.mark.asyncio
    async def test_the_range_of_a_head_that_negates_its_offset_is_negated_too(
        self, monkeypatch
    ):
        """The quirk's bounds are the head's own, so they turn with its convention."""
        bt = _host(monkeypatch, _w600(), _InvertedNarrowRangeQuirks())

        assert await delegate.get_min_calibration_offset(bt, ENTITY_ID) == -4.0
        assert await delegate.get_max_calibration_offset(bt, ENTITY_ID) == 2.0

    @pytest.mark.parametrize(
        ("quirks", "left_in_place", "bounds"),
        [
            (W600, (-7.0, 7.0), (-5.0, 5.0)),
            (W600, (-3.0, 4.0), (-3.0, 4.0)),
            (default, (-7.0, 7.0), (-7.0, 7.0)),
            (_InvertedNarrowRangeQuirks(), (-7.0, 7.0), (-4.0, 2.0)),
        ],
        ids=["w600_unread", "w600_read", "default", "inverted_narrow"],
    )
    def test_the_startup_fallback_keeps_the_bounds_inside_the_range_the_head_applies(
        self, monkeypatch, quirks, left_in_place, bounds
    ):
        """A failed bound read leaves no bound the head ignores.

        Startup falls back when the offset or its bounds cannot be read, and
        the TRV then still holds the generic range it was created with.
        """
        bt = _host(monkeypatch, _w600(), quirks)
        trv = bt.real_trvs[ENTITY_ID]
        trv.min_local_calibration, trv.max_local_calibration = left_in_place

        BetterThermostat._set_trv_calibration_defaults(bt, ENTITY_ID)

        assert (trv.min_local_calibration, trv.max_local_calibration) == bounds

    def test_the_safety_hull_holds_a_w600_on_fallback_bounds_inside_its_range(
        self, monkeypatch
    ):
        bt = _host(monkeypatch, _w600(), W600)

        BetterThermostat._set_trv_calibration_defaults(bt, ENTITY_ID)

        assert _through_the_safety_hull(bt, 6.0) == 5.0
        assert _through_the_safety_hull(bt, -6.0) == -5.0


def _with_liljebagge(monkeypatch: pytest.MonkeyPatch, sw_version: str | None) -> None:
    """Register the TRV's device as a LILJEBAGGE running ``sw_version``."""
    device = _matter_device("IKEA of Sweden", "LILJEBAGGE", "20480", sw_version)
    device_registry = MagicMock(spec=dr.DeviceRegistry)
    device_registry.async_get.side_effect = {DEFAULT_DEVICE_ID: device}.get
    monkeypatch.setattr(dr, "async_get", lambda _hass: device_registry)


class TestTheLiljebaggeIsNotCalibratedByOffset:
    def test_the_quirk_declares_the_offset_ignored(self, monkeypatch):
        quirks: object = LILJEBAGGE
        assert isinstance(quirks, IgnoredOffsetQuirk)
        bt = _host(monkeypatch, _w600(), LILJEBAGGE, model="20480")

        assert (
            model_quirks.quirk_ignores_calibration_offset(LILJEBAGGE, bt, ENTITY_ID)
            is True
        )

    @pytest.mark.parametrize("quirks", [default, W600])
    def test_every_other_module_applies_the_offset(self, monkeypatch, quirks):
        bt = _host(monkeypatch, _w600(), quirks)

        assert (
            model_quirks.quirk_ignores_calibration_offset(quirks, bt, ENTITY_ID)
            is False
        )

    def test_a_module_answering_the_offset_applied_applies_it(self, monkeypatch):
        quirks = SimpleNamespace(
            calibration_offset_ignored=lambda _host, _entity_id: False
        )
        bt = _host(monkeypatch, _w600(), default)

        assert (
            model_quirks.quirk_ignores_calibration_offset(quirks, bt, ENTITY_ID)
            is False
        )

    @pytest.mark.asyncio
    async def test_no_offset_is_written_to_it(self, monkeypatch):
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        bt = _host(monkeypatch, head, LILJEBAGGE, model="20480")

        assert await delegate.set_calibration_offset(bt, ENTITY_ID, -3.0) is False

        assert head.written == []
        assert bt.real_trvs[ENTITY_ID].last_calibration_requested is None

    @pytest.mark.asyncio
    async def test_the_offset_does_not_run_away_over_cycles(self, monkeypatch):
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        bt = _host(monkeypatch, head, LILJEBAGGE, model="20480")
        await _start(bt)

        for _cycle in range(5):
            await _control_cycle(bt, head)

        assert head.calibration_offset == 0.0
        assert bt.real_trvs[ENTITY_ID].last_calibration == 0.0

    def test_its_offset_entity_is_no_offset_channel(self):
        trv = trv_record(
            entity_id=ENTITY_ID,
            adapter=generic,
            model_quirks=LILJEBAGGE,
            calibration_offset_ignored=True,
            local_temperature_calibration_entity=OFFSET_ENTITY_ID,
        )

        assert trv.capabilities().supports_offset_write is False

    def test_the_offset_entity_of_another_head_is_an_offset_channel(self):
        trv = trv_record(
            entity_id=ENTITY_ID,
            adapter=generic,
            model_quirks=default,
            local_temperature_calibration_entity=OFFSET_ENTITY_ID,
        )

        assert trv.capabilities().supports_offset_write is True

    @pytest.mark.parametrize(
        ("quirks", "offered"),
        [(LILJEBAGGE, False), (default, True), (None, True)],
        ids=["liljebagge", "default", "unreadable_model"],
    )
    @pytest.mark.asyncio
    async def test_the_setup_form_offers_the_offset_calibration_only_where_it_applies(
        self, quirks, offered
    ):
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=True, valve_write=False)
        )
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()

        with (
            patch.object(
                config_flow, "get_device_model", autospec=True, return_value="20480"
            ),
            patch.object(
                config_flow,
                "load_model_quirks",
                autospec=True,
                return_value=quirks,
                side_effect=None if quirks is not None else ImportError("no module"),
            ),
        ):
            _adapter, channels = await config_flow._load_adapter_info(
                flow, "matter", ENTITY_ID, existing_adapter=adapter
            )

        assert channels.offset_write is offered
        assert (
            detected_calibration_output(
                TrvFacts(
                    offset_write=channels.offset_write, valve_write=channels.valve_write
                )
            )
            is CalibrationOutput.LOCAL_BASED
        ) is offered

    @pytest.mark.asyncio
    async def test_the_options_form_reads_the_stored_model_when_the_registry_has_none(
        self,
    ):
        """The form probes the model the running thermostat loads its quirk for."""
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=True, valve_write=False)
        )
        adapter.CAPABILITIES = AdapterCapabilities(offset_write=True)
        draft = config_flow._TrvDraft(
            entity_id=ENTITY_ID,
            integration="matter",
            adapter=adapter,
            stored={
                "trv": ENTITY_ID,
                "integration": "matter",
                "model": "20480",
                "adapter": None,
            },
        )
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()
        flow.hass.states.get.return_value = None

        async def _registry_without_model(
            _flow: object, _entity_id: str, *, configured_model: str | None = None
        ) -> str:
            return configured_model or "generic"

        async def _quirks_of(_flow: object, model: str, _entity_id: str) -> ModelQuirks:
            return LILJEBAGGE if model == "20480" else default

        with (
            patch.object(
                config_flow,
                "get_device_model",
                autospec=True,
                side_effect=_registry_without_model,
            ),
            patch.object(
                config_flow, "load_model_quirks", autospec=True, side_effect=_quirks_of
            ),
            patch.object(
                config_flow,
                "regulates_on_bound_sensor",
                autospec=True,
                return_value=False,
            ),
        ):
            context = await config_flow._prepare_advanced_context(flow, draft)

        assert context.channels.offset_write is False
        assert context.default_calibration is CalibrationOutput.TARGET_TEMP_BASED

    @pytest.mark.asyncio
    async def test_the_valve_probe_reads_the_stored_model_when_the_registry_has_none(
        self,
    ):
        """The valve channel a quirk adds is found under the stored model too."""
        valve_quirks = object()
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=False, valve_write=False)
        )

        async def _registry_without_model(
            _flow: object, _entity_id: str, *, configured_model: str | None = None
        ) -> str:
            return configured_model or "generic"

        async def _quirks_of(_flow: object, model: str, _entity_id: str) -> object:
            return valve_quirks if model == "valve_head" else default

        with (
            patch.object(
                config_flow,
                "get_device_model",
                autospec=True,
                side_effect=_registry_without_model,
            ),
            patch.object(
                config_flow, "load_model_quirks", autospec=True, side_effect=_quirks_of
            ),
            patch.object(
                config_flow,
                "quirk_writes_valve",
                autospec=True,
                side_effect=lambda quirks: quirks is valve_quirks,
            ),
        ):
            _adapter, channels = await config_flow._load_adapter_info(
                config_flow.ConfigFlow(),
                "mqtt",
                ENTITY_ID,
                existing_adapter=adapter,
                configured_model="valve_head",
            )

        assert channels.valve_write is True


class TestTheLiljebaggeIsCalibratedByOffsetFromFirmware1112:
    """The LILJEBAGGE applies its offset from firmware 1.1.12 on."""

    @pytest.mark.parametrize(
        ("sw_version", "ignored"),
        [
            ("1.1.6", True),
            ("1.1.11", True),
            ("1.1.12", False),
            ("1.1.13", False),
            ("1.2.0", False),
            ("2.0.0", False),
            (None, True),
            ("", True),
            ("unknown", True),
        ],
    )
    def test_the_answer_follows_the_firmware(self, monkeypatch, sw_version, ignored):
        _with_liljebagge(monkeypatch, sw_version)
        bt = _host(monkeypatch, _w600(), LILJEBAGGE, model="20480")

        assert (
            model_quirks.quirk_ignores_calibration_offset(LILJEBAGGE, bt, ENTITY_ID)
            is ignored
        )

    def test_an_entity_the_registry_does_not_know_ignores_the_offset(self, monkeypatch):
        """Without a firmware to read, no offset is written that could run away."""
        _with_liljebagge(monkeypatch, "1.1.12")
        bt = _host(monkeypatch, _w600(), LILJEBAGGE, model="20480")

        assert (
            model_quirks.quirk_ignores_calibration_offset(
                LILJEBAGGE, bt, "climate.not_registered"
            )
            is True
        )

    def test_an_entity_without_a_device_ignores_the_offset(self, monkeypatch):
        _with_liljebagge(monkeypatch, "1.1.12")
        bt = _host(monkeypatch, _w600(), LILJEBAGGE, model="20480")
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter", device_id=None)
        )
        monkeypatch.setattr(er, "async_get", lambda _hass: entity_registry)

        assert (
            model_quirks.quirk_ignores_calibration_offset(LILJEBAGGE, bt, ENTITY_ID)
            is True
        )

    @pytest.mark.parametrize(
        ("sw_version", "written"), [("1.1.6", []), ("1.1.12", [2.0])]
    )
    @pytest.mark.asyncio
    async def test_the_offset_is_written_to_it_on_the_fixed_firmware_only(
        self, monkeypatch, sw_version, written
    ):
        _with_liljebagge(monkeypatch, sw_version)
        head = SimulatedMatterHead(lowest_applied=-12.7, highest_applied=12.7)
        bt = _host(monkeypatch, head, LILJEBAGGE, model="20480")

        await delegate.set_calibration_offset(bt, ENTITY_ID, 2.0)

        assert head.written == written

    @pytest.mark.asyncio
    async def test_the_bounds_are_the_range_the_head_applies(self, monkeypatch):
        _with_liljebagge(monkeypatch, "1.1.12")
        bt = _host(monkeypatch, _liljebagge(), LILJEBAGGE, model="20480")

        assert isinstance(LILJEBAGGE, OffsetRangeQuirk)
        assert await delegate.get_min_calibration_offset(bt, ENTITY_ID) == -2.5
        assert await delegate.get_max_calibration_offset(bt, ENTITY_ID) == 2.5

    @pytest.mark.parametrize(
        ("room", "bound"), [(COLD_ROOM, -2.5), (WARM_ROOM, 2.5)], ids=["cold", "warm"]
    )
    @pytest.mark.asyncio
    async def test_a_correction_beyond_the_range_rests_on_its_bound(
        self, monkeypatch, room, bound
    ):
        """The room needs more than the head applies, and the offset stays put."""
        _with_liljebagge(monkeypatch, "1.1.12")
        head = _liljebagge()
        bt = _host(monkeypatch, head, LILJEBAGGE, room=room, model="20480")
        await _start(bt)

        for _cycle in range(5):
            await _control_cycle(bt, head)

        assert head.written
        assert all(-2.5 <= written <= 2.5 for written in head.written)
        assert head.calibration_offset == bound
        assert bt.real_trvs[ENTITY_ID].last_calibration == bound

    @pytest.mark.parametrize(
        ("sw_version", "offered"), [("1.1.6", False), ("1.1.12", True)]
    )
    @pytest.mark.asyncio
    async def test_the_setup_form_offers_the_offset_calibration_on_the_fixed_firmware(
        self, monkeypatch, sw_version, offered
    ):
        _with_liljebagge(monkeypatch, sw_version)
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=True, valve_write=False)
        )
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter")
        )
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()

        with (
            patch.object(er, "async_get", return_value=entity_registry),
            patch.object(
                config_flow, "get_device_model", autospec=True, return_value="20480"
            ),
            patch.object(
                config_flow, "load_model_quirks", autospec=True, return_value=LILJEBAGGE
            ),
        ):
            _adapter, channels = await config_flow._load_adapter_info(
                flow, "matter", ENTITY_ID, existing_adapter=adapter
            )

        assert channels.offset_write is offered

    @pytest.mark.asyncio
    async def test_a_firmware_update_is_taken_up_by_the_next_initialisation(
        self, monkeypatch
    ):
        _with_liljebagge(monkeypatch, "1.1.6")
        bt = _host(monkeypatch, _w600(), LILJEBAGGE, model="20480")
        trv = bt.real_trvs[ENTITY_ID]
        assert trv.calibration_offset_ignored is True

        _with_liljebagge(monkeypatch, "1.1.12")
        with patch.object(
            climate, "get_device_model", autospec=True, return_value="20480"
        ):
            await climate._refresh_trv_model(bt, ENTITY_ID)

        assert trv.calibration_offset_ignored is False
        assert trv.capabilities().supports_offset_write is True


class TestTheKe100IsNotCalibratedByOffsetOverMatterOnly:
    """The KE100 ignores its offset over Matter and applies it through TP-Link."""

    @pytest.mark.parametrize(
        ("platform", "ignored"), [("matter", True), ("tplink", False)]
    )
    def test_the_answer_follows_the_integration(self, monkeypatch, platform, ignored):
        quirks: object = KE100
        assert isinstance(quirks, IgnoredOffsetQuirk)
        bt = _host(monkeypatch, _w600(), KE100, model="KE100", platform=platform)

        assert (
            model_quirks.quirk_ignores_calibration_offset(KE100, bt, ENTITY_ID)
            is ignored
        )

    def test_an_entity_the_registry_does_not_know_applies_the_offset(self, monkeypatch):
        bt = _host(monkeypatch, _w600(), KE100, model="KE100")

        assert (
            model_quirks.quirk_ignores_calibration_offset(
                KE100, bt, "climate.not_registered"
            )
            is False
        )

    @pytest.mark.asyncio
    async def test_the_loader_imports_its_module(self):
        bt = ThermostatStandIn()
        bt.device_name = "Test BT"

        async def _import(_hass: object, name: str) -> ModuleType:
            return importlib.import_module(name)

        with patch.object(model_quirks, "async_import_module", side_effect=_import):
            loaded = await model_quirks.load_model_quirks(bt, "KE100", ENTITY_ID)

        assert loaded is KE100

    @pytest.mark.asyncio
    async def test_no_offset_is_written_to_it_on_matter(self, monkeypatch):
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        bt = _host(monkeypatch, head, KE100, model="KE100", platform="matter")

        assert await delegate.set_calibration_offset(bt, ENTITY_ID, 2.5) is False

        assert head.written == []

    @pytest.mark.asyncio
    async def test_the_offset_is_written_to_it_through_tplink(self, monkeypatch):
        head = SimulatedMatterHead(lowest_applied=-12.7, highest_applied=12.7)
        bt = _host(monkeypatch, head, KE100, model="KE100", platform="tplink")

        assert await delegate.set_calibration_offset(bt, ENTITY_ID, 2.0) is True

        assert head.written == [2.0]

    @pytest.mark.parametrize(
        ("platform", "offered"), [("matter", False), ("tplink", True)]
    )
    @pytest.mark.asyncio
    async def test_the_setup_form_offers_the_offset_calibration_off_matter_only(
        self, platform, offered
    ):
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=True, valve_write=False)
        )
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform=platform)
        )
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()

        with (
            patch.object(er, "async_get", return_value=entity_registry),
            patch.object(
                config_flow, "get_device_model", autospec=True, return_value="KE100"
            ),
            patch.object(
                config_flow, "load_model_quirks", autospec=True, return_value=KE100
            ),
        ):
            _adapter, channels = await config_flow._load_adapter_info(
                flow, platform, ENTITY_ID, existing_adapter=adapter
            )

        assert channels.offset_write is offered
        assert (
            detected_calibration_output(
                TrvFacts(
                    offset_write=channels.offset_write, valve_write=channels.valve_write
                )
            )
            is CalibrationOutput.LOCAL_BASED
        ) is offered

    @pytest.mark.parametrize(
        ("platform", "offset_write"), [("matter", False), ("tplink", True)]
    )
    @pytest.mark.asyncio
    async def test_a_model_found_late_takes_up_the_answer(
        self, monkeypatch, platform, offset_write
    ):
        """The TRV record keeps the answer its capabilities read."""
        bt = _host(monkeypatch, _w600(), default, model="generic", platform=platform)

        with (
            patch.object(
                climate, "get_device_model", autospec=True, return_value="KE100"
            ),
            patch.object(
                climate, "load_model_quirks", autospec=True, return_value=KE100
            ),
        ):
            await climate._refresh_trv_model(bt, ENTITY_ID)

        trv = bt.real_trvs[ENTITY_ID]
        assert trv.calibration_offset_ignored is not offset_write
        assert trv.capabilities().supports_offset_write is offset_write

    @pytest.mark.asyncio
    async def test_the_initialisation_settles_the_answer_on_an_unchanged_model(
        self, monkeypatch
    ):
        """A model refresh sets the offset answer from the model's quirks, not the stale record."""
        bt = _host(monkeypatch, _w600(), KE100, model="KE100", platform="matter")
        trv = bt.real_trvs[ENTITY_ID]
        trv.calibration_offset_ignored = False

        with patch.object(
            climate, "get_device_model", autospec=True, return_value="KE100"
        ):
            await climate._refresh_trv_model(bt, ENTITY_ID)

        assert trv.calibration_offset_ignored is True
        assert trv.capabilities().supports_offset_write is False

    def test_the_default_initialisation_still_runs(self):
        """Child lock, window and away setup stay as the default has them."""
        quirks: object = KE100
        assert isinstance(quirks, InitialTweakQuirk)
        assert quirks.initial_tweak is default.initial_tweak


TINK_MANUFACTURER = "Tink GmbH"


def _with_device(monkeypatch: pytest.MonkeyPatch, manufacturer: str | None) -> None:
    """Register the TRV's device as a Matter device with product id 38."""
    device_registry = MagicMock(spec=dr.DeviceRegistry)
    devices = (
        {}
        if manufacturer is None
        else {DEFAULT_DEVICE_ID: _matter_device(manufacturer, "TRV", "38")}
    )
    device_registry.async_get.side_effect = devices.get
    monkeypatch.setattr(dr, "async_get", lambda _hass: device_registry)


class TestTheTinkTrvIsNotCalibratedByOffset:
    """Product id 38 ignores its offset only on a device Tink made."""

    @pytest.mark.parametrize(
        ("manufacturer", "ignored"),
        [(TINK_MANUFACTURER, True), ("Other Vendor", False), (None, False)],
        ids=["tink", "other_vendor", "no_device"],
    )
    def test_the_answer_follows_the_manufacturer(
        self, monkeypatch, manufacturer, ignored
    ):
        quirks: object = TINK
        assert isinstance(quirks, IgnoredOffsetQuirk)
        _with_device(monkeypatch, manufacturer)
        bt = _host(monkeypatch, _w600(), TINK, model="38")

        assert (
            model_quirks.quirk_ignores_calibration_offset(TINK, bt, ENTITY_ID)
            is ignored
        )

    def test_an_entity_the_registry_does_not_know_applies_the_offset(self, monkeypatch):
        _with_device(monkeypatch, TINK_MANUFACTURER)
        bt = _host(monkeypatch, _w600(), TINK, model="38")

        assert (
            model_quirks.quirk_ignores_calibration_offset(
                TINK, bt, "climate.not_registered"
            )
            is False
        )

    def test_an_entity_without_a_device_applies_the_offset(self, monkeypatch):
        _with_device(monkeypatch, TINK_MANUFACTURER)
        bt = _host(monkeypatch, _w600(), TINK, model="38")
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter", device_id=None)
        )
        monkeypatch.setattr(er, "async_get", lambda _hass: entity_registry)

        assert (
            model_quirks.quirk_ignores_calibration_offset(TINK, bt, ENTITY_ID) is False
        )

    @pytest.mark.asyncio
    async def test_no_offset_is_written_to_it(self, monkeypatch):
        _with_device(monkeypatch, TINK_MANUFACTURER)
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        bt = _host(monkeypatch, head, TINK, model="38")

        assert await delegate.set_calibration_offset(bt, ENTITY_ID, -3.0) is False

        assert head.written == []
        assert bt.real_trvs[ENTITY_ID].last_calibration_requested is None

    @pytest.mark.asyncio
    async def test_the_offset_does_not_run_away_over_cycles(self, monkeypatch):
        _with_device(monkeypatch, TINK_MANUFACTURER)
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        bt = _host(monkeypatch, head, TINK, model="38")
        await _start(bt)

        for _cycle in range(5):
            await _control_cycle(bt, head)

        assert head.calibration_offset == 0.0
        assert head.written == []

    @pytest.mark.asyncio
    async def test_another_vendors_device_takes_the_offset(self, monkeypatch):
        _with_device(monkeypatch, "Other Vendor")
        head = SimulatedMatterHead(lowest_applied=-12.7, highest_applied=12.7)
        bt = _host(monkeypatch, head, TINK, model="38")

        assert await delegate.set_calibration_offset(bt, ENTITY_ID, 2.0) is True

        assert head.written == [2.0]

    @pytest.mark.parametrize(
        ("manufacturer", "offered"),
        [(TINK_MANUFACTURER, False), ("Other Vendor", True)],
        ids=["tink", "other_vendor"],
    )
    @pytest.mark.asyncio
    async def test_the_setup_form_offers_the_offset_calibration_off_tink_only(
        self, monkeypatch, manufacturer, offered
    ):
        _with_device(monkeypatch, manufacturer)
        adapter = MagicMock(spec=TrvAdapter)
        adapter.get_info = AsyncMock(
            return_value=DeviceChannels(offset_write=True, valve_write=False)
        )
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter")
        )
        flow = config_flow.ConfigFlow()
        flow.hass = MagicMock()

        with (
            patch.object(er, "async_get", return_value=entity_registry),
            patch.object(
                config_flow, "get_device_model", autospec=True, return_value="38"
            ),
            patch.object(
                config_flow, "load_model_quirks", autospec=True, return_value=TINK
            ),
        ):
            _adapter, channels = await config_flow._load_adapter_info(
                flow, "matter", ENTITY_ID, existing_adapter=adapter
            )

        assert channels.offset_write is offered
        assert (
            detected_calibration_output(
                TrvFacts(
                    offset_write=channels.offset_write, valve_write=channels.valve_write
                )
            )
            is CalibrationOutput.LOCAL_BASED
        ) is offered

    def test_the_default_initialisation_runs(self):
        quirks: object = TINK
        assert isinstance(quirks, InitialTweakQuirk)
        assert quirks.initial_tweak is default.initial_tweak


class TestTheInitialisationResetsAnIgnoredMatterOffset:
    """An offset left on a head that ignores it is set back to 0 at startup.

    Home Assistant's Matter integration names the offset number by its
    translation key ``temperature_offset`` and gives it the unique id
    ``<device>-<endpoint>-TemperatureOffset-513-16``; neither, nor an entity
    id in another language, carries the word calibration.
    """

    @pytest.mark.parametrize(
        ("quirks", "model", "manufacturer"),
        [(LILJEBAGGE, "20480", "IKEA of Sweden"), (TINK, "38", TINK_MANUFACTURER)],
        ids=["liljebagge", "tink"],
    )
    @pytest.mark.asyncio
    async def test_a_nonzero_offset_is_written_back_to_zero(
        self, monkeypatch, quirks, model, manufacturer
    ):
        _with_device(monkeypatch, manufacturer)
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        head.calibration_offset = -3.0
        bt = _host(monkeypatch, head, quirks, model=model)
        entity_registry = make_entity_registry(
            make_registry_entry(ENTITY_ID, platform="matter"),
            make_registry_entry(
                OFFSET_ENTITY_ID,
                unique_id="0000000000000001-0000000000000026-MatterNodeDevice-1-TemperatureOffset-513-16",
                platform="matter",
                translation_key="temperature_offset",
            ),
        )
        monkeypatch.setattr(er, "async_get", lambda _hass: entity_registry)
        bt.window_sensor_entity_id = None
        bt.door_sensor_entity_id = None
        assert bt.real_trvs[ENTITY_ID].calibration_offset_ignored is True

        await quirks.initial_tweak(bt, ENTITY_ID)

        assert head.written == [0.0]
        assert head.calibration_offset == 0.0
        assert await delegate.set_calibration_offset(bt, ENTITY_ID, -3.0) is False
        assert head.written == [0.0]

    @pytest.mark.asyncio
    async def test_an_unavailable_offset_keeps_the_reset_for_later(self, monkeypatch):
        """Home Assistant would drop the reset; it is raised, not lost."""
        _with_device(monkeypatch, TINK_MANUFACTURER)
        head = SimulatedMatterHead(lowest_applied=1.0, highest_applied=-1.0)
        head.calibration_offset = -3.0
        bt = _host(monkeypatch, head, TINK, model="38")
        bt.hass.states.get = lambda requested: (
            State(OFFSET_ENTITY_ID, STATE_UNAVAILABLE)
            if requested == OFFSET_ENTITY_ID
            else None
        )
        bt.window_sensor_entity_id = None
        bt.door_sensor_entity_id = None

        quirks: object = TINK
        assert isinstance(quirks, InitialTweakQuirk)

        with pytest.raises(OffsetResetNotSentError):
            await quirks.initial_tweak(bt, ENTITY_ID)

        assert head.written == []
