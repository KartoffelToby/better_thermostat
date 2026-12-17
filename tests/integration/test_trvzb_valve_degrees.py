"""A Sonoff TRVZB takes a valve position only as its two degrees together.

The opening degree holds the valve while the TRV's own controller heats, the
closing degree while it idles, and the TRVZB quirk writes the closing degree
as the complement of the opening. A battery TRV often lets the second of two
writes sent back to back time out. Written through the adapter's channel,
the opening degree would go out alone and be recorded as the position,
while a closing degree left at 0 keeps the valve fully open whenever the TRV
idles.
"""

from dataclasses import replace
from unittest.mock import patch

from homeassistant.exceptions import HomeAssistantError
import pytest

from custom_components.better_thermostat.utils.const import (
    SERVICE_RUN_VALVE_MAINTENANCE,
)

from .conftest import (
    DOMAIN,
    WRITE_BUDGET,
    SimulatedValveDegree,
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import TRV_ID, ZHA_TRVZB_VALVE_DEGREES


def _reading(hass, number) -> float:
    return float(hass.states.get(number.entity_id).state)


@pytest.mark.parametrize(
    "fake_trv", [ZHA_TRVZB_VALVE_DEGREES], indirect=True, ids=profile_id
)
async def test_a_closing_degree_refused_once_reaches_the_device_on_the_next_cycle(
    hass, fake_trv
):
    """The valve stays closed in the target; the closing degree catches up.

    The device holds an opening degree of 0 and a closing degree of 0, the
    state a close leaves behind when only its opening degree went through:
    closed while heating, fully open while idle. The room is warm, so the
    target is 0 % throughout and never moves. The closing degree refuses its
    first write. The next cycle writes the position again and the closing
    degree reaches 100, while the opening degree is only ever written
    together with it, never on its own through the adapter.
    """
    opening = fake_trv.valve_opening_degree
    closing = fake_trv.valve_closing_degree
    assert opening is not None
    assert closing is not None
    closing._attr_native_value = 0.0
    closing.async_write_ha_state()

    refusals = [0]
    original = SimulatedValveDegree.async_set_native_value

    async def refuse_the_first_closing_write(number, value):
        if number is closing and refusals[0] == 0:
            refusals[0] += 1
            number.set_value_calls.append(value)
            raise HomeAssistantError("Failed to write attribute: timeout")
        await original(number, value)

    set_room_sensor(hass, 24.0)
    entry = make_entry(fake_trv.profile)
    with (
        patch(WRITE_BUDGET, 0.0),
        patch.object(
            SimulatedValveDegree,
            "async_set_native_value",
            refuse_the_first_closing_write,
        ),
    ):
        await setup_entry(hass, entry)
        bt = await wait_for_startup(hass, entry)

        assert await wait_for(hass, lambda: _reading(hass, closing) == 100.0), (
            opening.set_value_calls,
            closing.set_value_calls,
        )

    trv = bt.real_trvs[TRV_ID]
    assert refusals == [1]
    assert _reading(hass, opening) == 0.0
    assert trv.valve_position_writable is False
    assert trv.last_valve_method == "override"
    assert trv.last_valve_percent == 0
    # Every opening write went out beside a closing write.
    assert len(opening.set_value_calls) == len(closing.set_value_calls)
    assert set(opening.set_value_calls) == {0.0}
    assert set(closing.set_value_calls) == {100.0}


@pytest.mark.parametrize(
    "fake_trv", [ZHA_TRVZB_VALVE_DEGREES], indirect=True, ids=profile_id
)
async def test_the_adapter_offers_no_valve_channel_of_its_own(hass, fake_trv):
    """The opening degree is read back, but only the quirk writes the valve."""
    set_room_sensor(hass, 24.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)

    trv = bt.real_trvs[TRV_ID]
    assert trv.valve_position_entity == fake_trv.valve_opening_degree.entity_id
    assert trv.valve_position_writable is False
    assert trv.capabilities().supports_valve_write is True


@pytest.mark.parametrize(
    "fake_trv",
    [replace(ZHA_TRVZB_VALVE_DEGREES, valve_maintenance=True)],
    indirect=True,
    ids=profile_id,
)
async def test_a_maintenance_close_the_device_refuses_is_written_after_the_run(
    hass, fake_trv
):
    """Maintenance ends on a close whose closing degree times out.

    The run opens and closes the valve twice. The closing degree refuses the
    last close, which leaves the valve on the run's last opening. The room is
    warm, so the target after the run is 0 % as it was before it, and the
    control cycle that follows the run closes the valve.
    """
    opening = fake_trv.valve_opening_degree
    closing = fake_trv.valve_closing_degree
    assert opening is not None
    assert closing is not None
    set_room_sensor(hass, 24.0)
    entry = make_entry(fake_trv.profile)

    with patch(WRITE_BUDGET, 0.0):
        await setup_entry(hass, entry)
        bt = await wait_for_startup(hass, entry)
        assert await wait_for(hass, lambda: _reading(hass, closing) == 100.0)

        maintenance_closes = [0]
        original = SimulatedValveDegree.async_set_native_value

        async def refuse_the_last_maintenance_close(number, value):
            if number is closing and value == 100.0 and bt.in_maintenance:
                maintenance_closes[0] += 1
                if maintenance_closes[0] == 2:
                    number.set_value_calls.append(value)
                    raise HomeAssistantError("Failed to write attribute: timeout")
            await original(number, value)

        with patch.object(
            SimulatedValveDegree,
            "async_set_native_value",
            refuse_the_last_maintenance_close,
        ):
            await hass.services.async_call(
                DOMAIN,
                SERVICE_RUN_VALVE_MAINTENANCE,
                {"entity_id": bt.entity_id},
                blocking=True,
            )
            assert maintenance_closes == [2]

            assert await wait_for(
                hass,
                lambda: (
                    _reading(hass, closing) == 100.0 and _reading(hass, opening) == 0.0
                ),
            ), (opening.set_value_calls, closing.set_value_calls)

    assert bt.real_trvs[TRV_ID].last_valve_percent == 0
