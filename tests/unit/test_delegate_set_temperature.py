"""Rounding in the delegate's set_temperature stays in Celsius.

The temperature handed to the delegate is Celsius, so every step it may round
by has to be a Celsius step. The step a device publishes in its state is in the
device's own unit and is therefore not one of them.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context, State
import pytest

from custom_components.better_thermostat.adapters import delegate, ramses_cc
from custom_components.better_thermostat.adapters.delegate import (
    set_temperature,
    setpoint_on_device_grid,
)
from tests.factories import (
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    trv_record,
)

ENTITY_ID = "climate.trv"


@pytest.fixture
def bt():
    """Mock thermostat whose TRV carries no step of its own."""
    mock = ThermostatStandIn()
    mock.device_name = "Test BT"
    mock.hass = MagicMock()
    mock.bt_target_temperature_step = None
    trv = trv_record(entity_id=ENTITY_ID, min_temp=5.0, max_temp=30.0)
    trv.adapter = MagicMock()
    trv.adapter.set_temperature = AsyncMock(return_value=True)
    mock.real_trvs = {ENTITY_ID: trv}
    mock.hass.states.get.return_value = State(
        ENTITY_ID, "heat", attributes={"target_temp_step": 1.0}
    )
    return mock


@pytest.mark.asyncio
async def test_device_step_attribute_is_not_used_for_celsius_rounding(bt):
    """With no Celsius step known, the 0.5 default rounds, not the attribute."""
    await set_temperature(bt, ENTITY_ID, 21.3)

    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_awaited_once_with(
        bt, ENTITY_ID, pytest.approx(21.5)
    )


@pytest.mark.asyncio
async def test_per_trv_step_rounds_the_setpoint(bt):
    """The TRV's own Celsius step rounds the outbound setpoint."""
    bt.real_trvs[ENTITY_ID].target_temp_step = 0.1

    await set_temperature(bt, ENTITY_ID, 21.34)

    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_awaited_once_with(
        bt, ENTITY_ID, pytest.approx(21.3)
    )


# The field the delegate records the outbound setpoint in on the TRV. It is
# read by name because `glossary.toml` retires this spelling as an identifier
# in favour of `trv.setpoint`.
_RECORDED_SETPOINT_FIELD = "commanded_setpoint"


@pytest.mark.asyncio
async def test_a_target_that_is_not_a_number_is_not_written(bt):
    """A stand-in reaches the device as if the user had asked for it.

    Substituting a value keeps the write going out: a device that reports
    a range receives its lower bound, one that reports none receives the
    stand-in itself, and either way the room is driven to a temperature
    nobody asked for.
    """
    answer = await set_temperature(bt, ENTITY_ID, "warm")

    assert answer is None
    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "target", [float("nan"), float("inf"), float("-inf")], ids=["nan", "inf", "-inf"]
)
async def test_a_target_that_is_not_finite_is_not_written(bt, target):
    """These pass `float()` and the clamp turns them into a bound.

    NaN is literally not a number, and the clamp does not reject it: it
    comes out as the device's maximum setpoint, so the room is driven to
    full heat by a value nobody could have meant.
    """
    answer = await set_temperature(bt, ENTITY_ID, target)

    assert answer is None
    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_target_of_none_is_not_written(bt):
    """A missing target is no more sendable than an unreadable one."""
    answer = await set_temperature(bt, ENTITY_ID, None)

    assert answer is None
    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_outbound_setpoint_is_recorded_before_it_goes_out(bt):
    """The echo suppression reads the record while the write is in flight.

    A TRV republishes what it was written, and Home Assistant can hand
    that state change to the TRV event handler before the service call
    returns. A record written only afterwards would still hold the
    previous value at that moment, so the device's own echo would read as
    someone turning the knob on the valve.
    """
    trv = bt.real_trvs[ENTITY_ID]
    recorded_while_writing = []

    async def note_the_record(_bt, _entity_id, _temperature):
        recorded_while_writing.append(vars(trv)[_RECORDED_SETPOINT_FIELD])

    trv.adapter.set_temperature = AsyncMock(side_effect=note_the_record)

    await set_temperature(bt, ENTITY_ID, 21.3)

    assert recorded_while_writing == [pytest.approx(21.5)]


@pytest.mark.asyncio
async def test_the_delegate_leaves_the_echo_setpoints_alone(bt):
    """Only the control path remembers what it wrote.

    Valve maintenance and other callers reach the device through this
    delegate with setpoints no watchdog confirms. A knob turned onto one of
    those values has to stay a press, so the delegate records the outbound
    value and nothing more.
    """
    trv = bt.real_trvs[ENTITY_ID]
    trv.remember_setpoint_written(21.0)

    await set_temperature(bt, ENTITY_ID, 30.0)

    assert vars(trv)[_RECORDED_SETPOINT_FIELD] == 30.0
    assert trv.echo_setpoint_values() == [21.0]


@pytest.mark.asyncio
async def test_a_target_above_the_range_goes_out_as_the_maximum(bt):
    """The TRV holds no setpoint above its range, so the maximum is written."""
    await set_temperature(bt, ENTITY_ID, 35.0)

    bt.real_trvs[ENTITY_ID].adapter.set_temperature.assert_awaited_once_with(
        bt, ENTITY_ID, pytest.approx(30.0)
    )


@pytest.mark.parametrize("target", [float("nan"), float("inf"), float("-inf")])
def test_a_target_that_is_not_finite_is_compared_as_it_is(bt, target):
    """A non-finite target has no place on the grid and is returned unchanged."""
    held = setpoint_on_device_grid(bt, ENTITY_ID, target)

    assert held is target


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("min_off_temperature", "min_exposed_temperature", "requested", "expected"),
    [
        (5.0, 5.0, 5.0, 5.5),  # Standard zone
        (6.0, 6.0, 6.0, 6.5),  # Custom OFF threshold
        (5.0, 7.0, 7.0, 7.0),  # Exposed min above OFF threshold
        (5.0, 4.0, 5.0, 5.5),  # Exposed min below OFF threshold
        (5.0, 5.0, 6.0, 6.0),  # Normal heating
    ],
)
async def test_ramses_heating_floor_is_recorded_and_dispatched(
    bt, min_off_temperature, min_exposed_temperature, requested, expected
):
    """RAMSES heating writes and recorded setpoints use the same floor."""
    trv = bt.real_trvs[ENTITY_ID]
    trv.integration = "ramses_cc"
    trv.min_temp = min_exposed_temperature
    trv.target_temp_step = 0.5

    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.return_value = State(
        ENTITY_ID,
        "heat",
        attributes={
            "config": {"min_temp": min_off_temperature, "max_temp": 35.0},
            "target_temp_step": 0.5,
        },
    )

    async def verify_recorded_before_write(_bt, _entity_id, value):
        assert vars(trv)[_RECORDED_SETPOINT_FIELD] == value

    trv.adapter.set_temperature.side_effect = verify_recorded_before_write

    assert setpoint_on_device_grid(bt, ENTITY_ID, requested) == expected

    await set_temperature(bt, ENTITY_ID, requested)

    assert vars(trv)[_RECORDED_SETPOINT_FIELD] == expected
    trv.adapter.set_temperature.assert_awaited_once_with(bt, ENTITY_ID, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(("requested", "expected"), [(6.0, 7.0), (33.0, 30.0)])
async def test_ramses_uses_live_bounds_instead_of_cached_limits(
    bt, requested, expected
):
    """Record and dispatch live RAMSES limits, not the cached TRV limits."""
    from unittest.mock import patch

    from custom_components.better_thermostat.adapters import ramses_cc

    trv = bt.real_trvs[ENTITY_ID]
    trv.integration = "ramses_cc"
    trv.min_temp = 5.0  # Stale: actual RAMSES minimum is 7.0.
    trv.max_temp = 35.0  # Stale: actual RAMSES maximum is 30.0.
    trv.target_temp_step = 0.5

    bounds = ramses_cc.ZoneBounds(heat_off=5.0, heat_min=7.0, heat_max=30.0)

    with patch.object(
        ramses_cc, "resolve_zone_bounds", return_value=bounds
    ) as mock_resolver:
        assert setpoint_on_device_grid(bt, ENTITY_ID, requested) == expected
        await set_temperature(bt, ENTITY_ID, requested)

    mock_resolver.assert_called()
    assert all(
        call.args == (bt.hass, ENTITY_ID) and not call.kwargs
        for call in mock_resolver.call_args_list
    )

    assert trv.commanded_setpoint == expected
    trv.adapter.set_temperature.assert_awaited_once_with(bt, ENTITY_ID, expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("min_at_write", "expected_payload"),
    [
        (7.0, 7.0),  # Bounds unchanged: send normalized setpoint
        (8.0, None),  # Bounds changed: withhold the write
    ],
)
async def test_ramses_delegate_service_payload_on_bounds_change(
    bt, min_at_write, expected_payload
):
    """The adapter must never send a different setpoint than BT recorded."""
    trv = bt.real_trvs[ENTITY_ID]
    trv.integration = "ramses_cc"
    trv.adapter = ramses_cc
    trv.min_temp = 5.0  # Stale cached minimum
    trv.max_temp = 35.0
    trv.target_temp_step = 0.5

    bt.context = Context()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.services.has_service.return_value = True
    bt.hass.services.async_call = AsyncMock()

    registry = make_entity_registry(
        make_registry_entry(ENTITY_ID, platform="ramses_cc")
    )

    def zone_state(min_temp):
        return State(
            ENTITY_ID,
            "heat",
            {
                "zone_index": 0,
                "config": {"min_temp": 5.0, "max_temp": 35.0},
                "setpoint_bounds": {"min_temp": min_temp, "max_temp": 30.0},
                "target_temp_step": 0.5,
            },
        )

    # Delegate initially sees a heating minimum of 7°C.
    bt.hass.states.get.return_value = zone_state(7.0)

    original_write = delegate._write_on_channel

    async def write_after_bounds_change(host, entity_id, channel, what, write, value):
        # Simulate controller bounds changing before dispatch.
        bt.hass.states.get.return_value = zone_state(min_at_write)
        return await original_write(host, entity_id, channel, what, write, value)

    with (
        patch.object(ramses_cc.er, "async_get", return_value=registry),
        patch.object(
            delegate, "_write_on_channel", side_effect=write_after_bounds_change
        ),
    ):
        await set_temperature(bt, ENTITY_ID, 6.0)

    # Delegate normalized 6°C to 7°C before recording.
    assert trv.commanded_setpoint == 7.0

    if expected_payload is None:
        # Updated bounds invalidate the recorded command.
        bt.hass.services.async_call.assert_not_awaited()
    else:
        # RAMSES receives exactly the recorded command.
        bt.hass.services.async_call.assert_awaited_once_with(
            "ramses_cc",
            "set_zone_mode",
            {
                "entity_id": ENTITY_ID,
                "mode": "permanent_override",
                "setpoint": expected_payload,
            },
            blocking=True,
            context=bt.context,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cached_max", "live_max", "held_max", "heat_off", "heat_min", "expected"),
    [
        (35.0, 30.0, None, 5.0, 5.5, 30.0),  # Live maximum
        (30.0, 30.0, 29.5, 5.0, 5.5, 29.5),  # Learned ceiling
        (30.0, 35.0, 29.5, 5.0, 5.5, 35.0),  # Old ceiling must not apply
        (30.0, 30.0, 29.5, 29.5, 30.0, 30.0),  # Ceiling below heating minimum
    ],
)
async def test_ramses_respects_learned_setpoint_ceiling(
    bt, cached_max, live_max, held_max, heat_off, heat_min, expected
):
    """Preserve learned ceilings only when valid for the live heating range."""
    trv = bt.real_trvs[ENTITY_ID]
    trv.integration = "ramses_cc"
    trv.min_temp = 5.0
    trv.max_temp = cached_max
    trv.target_temp_step = 0.5
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS

    if held_max is not None:
        assert trv.learn_setpoint_ceiling(cached_max, held_max, 0.5)

    bounds = ramses_cc.ZoneBounds(
        heat_off=heat_off, heat_min=heat_min, heat_max=live_max
    )

    with patch.object(
        ramses_cc, "resolve_zone_bounds", return_value=bounds
    ) as mock_resolver:
        assert setpoint_on_device_grid(bt, ENTITY_ID, 35.0) == expected
        await set_temperature(bt, ENTITY_ID, 35.0)

    mock_resolver.assert_called()
    assert all(
        call.args == (bt.hass, ENTITY_ID) and not call.kwargs
        for call in mock_resolver.call_args_list
    )

    assert trv.commanded_setpoint == expected
    trv.adapter.set_temperature.assert_awaited_once_with(bt, ENTITY_ID, expected)
