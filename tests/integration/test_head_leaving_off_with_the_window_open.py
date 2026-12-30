"""A head that keeps leaving OFF while the window is open, end to end.

The head below shows OFF as soon as it is told so and reports its old HEAT
again a moment later, as a HomematicIP head behind a busy access point does:
the integration shows the commanded value at once, and the head's next status
message still carries the value it held before. Each OFF Better Thermostat
writes for the open window is another radio message, so the writes it answers
those reports with have to slow down rather than follow every report.
"""

import asyncio

from homeassistant.components.climate import HVACMode
from homeassistant.core import Context

from .conftest import (
    WINDOW_ID,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV

# Reports of the old HEAT the head sends after the window opened.
FLAPS = 12


async def test_off_written_for_the_window_is_not_repeated_on_every_report(hass):
    """The head's reports back to HEAT do not each draw another OFF.

    The first report back to HEAT is answered at once, as a press at the head
    would be. Every further one within the write interval waits for it, so
    the reports of a few seconds draw no more than those two writes.
    """
    (head,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, head.profile.current_temperature - 2.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(head.profile, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert head.hvac_mode == HVACMode.HEAT

    hass.states.async_set(WINDOW_ID, "on")
    assert await wait_for(
        hass, lambda: head.hvac_mode == HVACMode.OFF and not bt.ignore_states
    )
    for _ in range(FLAPS):
        await wait_for(hass, lambda: not bt.ignore_states, timeout_seconds=2.0)
        head._attr_hvac_mode = HVACMode.HEAT
        head.async_set_context(Context())
        head.async_write_ha_state()
        await hass.async_block_till_done()
        await wait_for(
            hass,
            lambda: head.hvac_mode == HVACMode.OFF and not bt.ignore_states,
            timeout_seconds=0.3,
        )
        await asyncio.sleep(0.01)
        await hass.async_block_till_done()

    assert head.set_hvac_mode_calls.count(HVACMode.OFF) == 2, head.set_hvac_mode_calls
