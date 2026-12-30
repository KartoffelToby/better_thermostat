"""A target a TRV's narrower range moves names the TRV and its report.

The range bounds the target, so Better Thermostat stands behind the move. The
report that narrowed the range is still what the move traces back to: the
sensor names the reporting TRV and the context of its report, as the
documentation of ``source_entity_id`` and ``context_id`` says.
"""

from unittest.mock import patch

from homeassistant.core import Context

from . import test_target_change_source as source
from .conftest import WRITE_BUDGET, wait_for


async def test_a_narrower_range_names_the_trv_that_reported_it(hass):
    bt, device = await source._room(hass)
    report = Context()
    with patch(WRITE_BUDGET, 0.0):
        await source._set_target(hass, 24.0, Context())
        await source._settle(hass, bt)

        device._attr_max_temp = 22.0
        device.async_set_context(report)
        device.async_write_ha_state()
        await hass.async_block_till_done()

        assert await wait_for(hass, lambda: bt.heat_target_temperature == 22.0)
    state = hass.states.get(source._sensor_id(hass, bt))
    assert state.state == "range"
    assert state.attributes["actor"] == "better_thermostat"
    assert state.attributes["source_entity_id"] == device.entity_id
    assert state.attributes["context_id"] == report.id
