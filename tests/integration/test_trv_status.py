"""The room says whether its TRVs take what Better Thermostat writes.

The *TRV status* sensor shows the most severe state among the TRVs and
each TRV's state in its ``trvs`` attribute, and it follows the end of every
control cycle as well as the thermostat's state.
"""

from datetime import UTC, datetime
from unittest.mock import patch

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send

from custom_components.better_thermostat.adapters.delegate import WriteOutage
from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.better_thermostat.entity import CYCLE_DONE_SIGNAL
from custom_components.better_thermostat.utils import controlling
from custom_components.better_thermostat.utils.scheduler import request_control_cycle

from .conftest import (
    DOMAIN,
    WRITE_BUDGET,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, MQTT_OFFSET_TRV


async def _room(hass, profile=GENERIC_HEAT_TRV):
    (device,) = await build_devices(hass, profile)
    set_room_sensor(hass, 19.0)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    sensor_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{bt.unique_id}_trv_status"
    )
    assert sensor_id is not None
    return bt, device, sensor_id


async def test_a_room_whose_trv_follows_is_ok(hass):
    _, device, sensor_id = await _room(hass)

    state = hass.states.get(sensor_id)
    assert state.state == "ok"
    assert state.attributes["trvs"] == {device.entity_id: {"status": "ok"}}


async def test_an_unavailable_trv_is_offline_not_unavailable(hass):
    """The sensor stays available and names the TRV ``offline``."""
    _, device, sensor_id = await _room(hass)

    hass.states.async_set(device.entity_id, STATE_UNAVAILABLE)
    await hass.async_block_till_done()

    assert await wait_for(hass, lambda: hass.states.get(sensor_id).state == "offline")
    trvs = hass.states.get(sensor_id).attributes["trvs"]
    assert trvs[device.entity_id]["status"] == "offline"


async def test_the_end_of_a_cycle_publishes_what_it_left(hass):
    bt, device, sensor_id = await _room(hass)

    bt.real_trvs[device.entity_id].refused_valve_writes = 2
    async_dispatcher_send(hass, CYCLE_DONE_SIGNAL.format(bt.unique_id))
    await hass.async_block_till_done()

    state = hass.states.get(sensor_id)
    assert state.state == "valve_refused"
    assert state.attributes["trvs"][device.entity_id]["refused_valve_writes"] == 2


async def test_every_control_cycle_announces_its_end(hass):
    bt, _, _ = await _room(hass)

    with (
        patch(WRITE_BUDGET, 0.0),
        patch.object(controlling, "announce_cycle_done") as announce,
    ):
        set_room_sensor(hass, 16.0)
        await hass.async_block_till_done()
        assert await wait_for(hass, lambda: announce.call_count > 0)

    announce.assert_called_with(hass, bt.unique_id)


async def test_the_diagnostics_carry_the_trv_status(hass):
    bt, device, _ = await _room(hass)
    bt.real_trvs[device.entity_id].refused_valve_writes = 1

    download = await async_get_config_entry_diagnostics(
        hass, hass.config_entries.async_entries(DOMAIN)[0]
    )

    assert download["trv_status"] == {
        "room": "valve_refused",
        "trvs": {
            device.entity_id: {"status": "valve_refused", "refused_valve_writes": 1}
        },
    }


async def test_a_failed_write_the_trv_took_anyway_ends_with_the_next_cycle(hass):
    """A write that timed out but landed leaves no lasting ``write_failing``."""
    bt, device, sensor_id = await _room(hass)
    trv = bt.real_trvs[device.entity_id]
    with patch(WRITE_BUDGET, 0.0):
        assert await wait_for(
            hass,
            lambda: (
                not bt.ignore_states
                and trv.system_mode_received
                and trv.target_temperature_received
            ),
        )
    since = datetime(2026, 12, 7, 8, tzinfo=UTC)
    trv.unreachable_write_channels = {
        "hvac_mode": WriteOutage(since=since, reported_at=0.0),
        "temperature": WriteOutage(since=since, reported_at=0.0),
    }

    with patch(WRITE_BUDGET, 0.0):
        request_control_cycle(bt)
        assert await wait_for(hass, lambda: not trv.unreachable_write_channels)
        assert await wait_for(hass, lambda: hass.states.get(sensor_id).state == "ok")


async def test_an_offset_the_trv_holds_ends_its_outage_without_a_write(hass):
    """A TRV that holds the offset the room asks for has no failing offset."""
    bt, device, sensor_id = await _room(hass, MQTT_OFFSET_TRV)
    trv = bt.real_trvs[device.entity_id]
    with patch(WRITE_BUDGET, 0.0):
        assert await wait_for(
            hass, lambda: not bt.ignore_states and trv.calibration_received is True
        )
    trv.unreachable_write_channels = {
        "offset": WriteOutage(
            since=datetime(2026, 12, 7, 8, tzinfo=UTC), reported_at=0.0
        )
    }

    with patch(WRITE_BUDGET, 0.0):
        request_control_cycle(bt)
        assert await wait_for(hass, lambda: not trv.unreachable_write_channels)
        assert await wait_for(hass, lambda: hass.states.get(sensor_id).state == "ok")


async def test_an_unavailable_offset_entity_leaves_the_outage_in_place(hass):
    """The 0.0 an adapter reads off an unavailable entity confirms nothing."""
    bt, device, _ = await _room(hass, MQTT_OFFSET_TRV)
    trv = bt.real_trvs[device.entity_id]
    with patch(WRITE_BUDGET, 0.0):
        assert await wait_for(
            hass, lambda: not bt.ignore_states and trv.calibration_received is True
        )
    offset_entity = trv.local_temperature_calibration_entity
    assert offset_entity is not None
    hass.states.async_set(offset_entity, STATE_UNAVAILABLE)
    trv.unreachable_write_channels = {
        "offset": WriteOutage(
            since=datetime(2026, 12, 7, 8, tzinfo=UTC), reported_at=0.0
        )
    }
    cycles_done: list[None] = []
    announce = controlling.announce_cycle_done

    def count_cycle(hass, unique_id):
        cycles_done.append(None)
        announce(hass, unique_id)

    with (
        patch(WRITE_BUDGET, 0.0),
        patch.object(controlling, "announce_cycle_done", side_effect=count_cycle),
    ):
        request_control_cycle(bt)
        assert await wait_for(hass, lambda: bool(cycles_done))

    assert set(trv.unreachable_write_channels) == {"offset"}


async def test_a_cycle_announces_its_end_after_its_writes(hass):
    """The end of a cycle is announced with what the cycle's writes left."""
    bt, device, _ = await _room(hass)
    trv = bt.real_trvs[device.entity_id]
    with patch(WRITE_BUDGET, 0.0):
        assert await wait_for(
            hass,
            lambda: (
                not bt.ignore_states
                and trv.system_mode_received
                and trv.target_temperature_received
            ),
        )
    since = datetime(2026, 12, 7, 8, tzinfo=UTC)
    trv.unreachable_write_channels = {
        "hvac_mode": WriteOutage(since=since, reported_at=0.0),
        "temperature": WriteOutage(since=since, reported_at=0.0),
    }
    outages_announced: list[set[str]] = []
    announce = controlling.announce_cycle_done

    def record_outages(hass, unique_id):
        outages_announced.append(set(trv.unreachable_write_channels))
        announce(hass, unique_id)

    with (
        patch(WRITE_BUDGET, 0.0),
        patch.object(controlling, "announce_cycle_done", side_effect=record_outages),
    ):
        request_control_cycle(bt)
        assert await wait_for(hass, lambda: bool(outages_announced))

    assert outages_announced[0] == set()
