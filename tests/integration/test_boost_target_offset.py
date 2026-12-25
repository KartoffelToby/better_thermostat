"""The room is warm for the end of a boost when it is warm for the heating.

With a target offset the thermostat heats to the target plus that offset, so
that is the temperature a boosted room has to reach.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest

from .boost_room import BOOST_TARGET, ECO_TARGET, boost_room, select_preset, shown
from .conftest import WRITE_BUDGET, set_room_sensor, wait_for, writes_confirmed


@pytest.mark.parametrize("target_offset", [2.0, -2.0])
async def test_the_target_offset_moves_the_warm_end(hass, target_offset):
    """Just below the target with its offset the boost runs, at it the boost ends."""
    bt, _, _ = await boost_room(hass, minutes=600)
    await select_preset(hass, "eco")
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.bt_test_target_offset", "value": target_offset},
        blocking=True,
    )
    await select_preset(hass, "boost")

    for celsius, expected in (
        (BOOST_TARGET + target_offset - 0.5, ("boost", BOOST_TARGET)),
        (BOOST_TARGET + target_offset, ("eco", ECO_TARGET)),
    ):
        # The reading before is an hour old, so this one is no flicker.
        bt.last_external_sensor_change -= timedelta(hours=1)
        with patch(WRITE_BUDGET, 0.0):
            set_room_sensor(hass, celsius)
            assert await wait_for(hass, lambda c=celsius: bt.room_temperature == c)
            assert await writes_confirmed(hass, bt)
        assert shown(hass) == expected
