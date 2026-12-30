"""A head whose offset works only from a later firmware on is written an offset.

An IKEA LILJEBAGGE under Matter ignores its offset on firmware before 1.1.12
and applies it from then on. The firmware is read off the device registry
entry, so these tests run the head with the version its entry reports.
"""

from unittest.mock import patch

import pytest

from .conftest import (
    WRITE_BUDGET,
    assert_profile_adopted,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import MATTER_FIRMWARE_OFFSET_TRV, TRV_ID


@pytest.fixture(autouse=True)
def immediate_writes():
    """Write every change at once instead of spacing writes per channel."""
    with patch(WRITE_BUDGET, 0.0):
        yield


@pytest.mark.parametrize("fake_trv", [MATTER_FIRMWARE_OFFSET_TRV], indirect=True)
@pytest.mark.parametrize(
    ("room_reading", "written"),
    [
        pytest.param(21.0, 2.0, id="within the range the head applies"),
        pytest.param(23.0, 2.5, id="beyond the range the head applies"),
    ],
)
async def test_the_offset_reaches_the_number_entity(
    hass, fake_trv, room_reading, written
):
    """The number entity receives the correction, up to the 2.5 K the head applies.

    The head reads 19 °C, so a room at 21 °C asks for 2 K. A room at 23 °C asks
    for 4 K, which the number entity would take and the head would not apply.
    """
    profile = fake_trv.profile
    set_room_sensor(hass, room_reading)
    entry = make_entry(profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert_profile_adopted(bt, profile)
    offset_number = fake_trv.offset_number
    assert offset_number is not None

    assert await wait_for(
        hass,
        lambda: (
            offset_number.set_value_calls
            and offset_number.set_value_calls[-1] == pytest.approx(written)
        ),
    ), offset_number.set_value_calls
    assert bt.real_trvs[TRV_ID].last_calibration == pytest.approx(written)
    assert max(offset_number.set_value_calls) <= 2.5
