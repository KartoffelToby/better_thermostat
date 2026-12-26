"""What a device reports while Better Thermostat is not listening to it.

Better Thermostat stops reading its devices in four states: while a control
cycle runs (the inbound handler stands down), while it waits for a device to
confirm a mode, a setpoint or a calibration offset (the matching watchdog holds
the channel), and for a setpoint inside the echo window of a value it wrote.
Each state is a window in which a report can mean two things: the device
repeats something Better Thermostat already knows, or the device carries
something newer, a press at the device or a newer command landing. Both
directions are driven here for every state, because a rule that is right for
the first is exactly the rule that swallows the second.

The simulated devices confirm every write at once and the sleeps are
compressed, so none of these windows exist in the harness on its own.
``write_hold`` opens them: a held write keeps the cycle running while the test
acts, and a deferred write is a slow device that keeps reporting what it held
before.
"""

import asyncio
from dataclasses import replace
from datetime import timedelta
from unittest.mock import patch

from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import Context
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.trv import (
    SWITCHBOT_WAKE_UP_SECONDS,
    SWITCHBOT_WAKE_UP_SETPOINT,
    WAKE_UP_SETPOINT_SECONDS,
    SupersededSetpoint,
)
from custom_components.better_thermostat.utils import controlling
from custom_components.better_thermostat.utils.controlling import (
    SUPERSEDED_SETPOINT_ECHO_SECONDS,
    WRITE_CONFIRM_TIMEOUT_S,
)

from .conftest import (
    BT_ENTITY,
    WINDOW_ID,
    WRITE_BUDGET,
    SimulatedClimate,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import (
    GENERIC_HEAT_TRV,
    GROUP_OF_THREE,
    INTEGER_GRID_TRV,
    MQTT_OFFSET_TRV,
    TRV_ID,
    DeviceProfile,
    GroupScenario,
)
from .write_hold import (
    CONFIRM_TIMEOUT,
    deferring_next_write,
    holding_next_write,
    poll_until,
)

SWITCHABLE_HEAD = GROUP_OF_THREE.profiles[0]
ALWAYS_ON_HEAD = replace(
    GROUP_OF_THREE.profiles[1],
    name="always_on_head",
    hvac_modes=(HVACMode.HEAT,),
    supported_features=ClimateEntityFeature.TARGET_TEMPERATURE,
)
MIXED_OFF_ROOM = GroupScenario(
    name="switchable_and_always_on", profiles=(SWITCHABLE_HEAD, ALWAYS_ON_HEAD)
)
"""A room with one head that can be switched off and one that cannot.

With the room off, the head without an off mode is still written to: it is
parked on its minimum setpoint. That write is what gives an off room a cycle
that can be held while the other head is operated.
"""

ALWAYS_ON_FIRST_ROOM = GroupScenario(
    name="always_on_and_switchable", profiles=(ALWAYS_ON_HEAD, SWITCHABLE_HEAD)
)
"""The mixed room with its heads the other way round.

The heads are driven one after the other in this order, so the head that can
be switched off is written after a write to the other head is held.
"""

TWO_HEADS = GroupScenario(
    name="two_heads", profiles=(GROUP_OF_THREE.profiles[0], GROUP_OF_THREE.profiles[1])
)
"""Two identical heads: one to hold a write on, one to operate meanwhile."""

TWO_ALWAYS_ON_HEADS = GroupScenario(
    name="two_always_on_heads",
    profiles=(
        ALWAYS_ON_HEAD,
        replace(
            GROUP_OF_THREE.profiles[2],
            name="second_always_on_head",
            hvac_modes=(HVACMode.HEAT,),
            supported_features=ClimateEntityFeature.TARGET_TEMPERATURE,
        ),
    ),
)
"""Two heads without an off mode, which an off room parks on their minimum."""

# Long enough for a watchdog that is going to end on the device's answer to
# have ended many times over; the confirmation timeout is out of reach while
# it runs, so nothing else can end it.
PROMPTLY_S = 2.0

# Long enough for a watchdog that is going to end without an answer to have
# done so, if it were going to.
SETTLE_S = 0.3


async def _start(hass, devices: DeviceProfile | GroupScenario, room: float = 18.0):
    """Set up an entry for ``devices`` and return the entity and the devices."""
    profiles = devices.profiles if isinstance(devices, GroupScenario) else (devices,)
    entities = await build_devices(hass, *profiles)
    set_room_sensor(hass, room)
    entry = make_entry(devices)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    return bt, entities


async def _settle(hass, bt) -> None:
    """Wait until no cycle runs and every device has confirmed its commands."""
    assert await wait_for(
        hass,
        lambda: (
            not bt.ignore_states
            and all(
                trv.system_mode_received
                and trv.target_temperature_received
                and trv.calibration_received
                for trv in bt.real_trvs.values()
            )
        ),
    )


async def _command(hass, **data) -> None:
    """Change the Better Thermostat entity the way a user in the UI does."""
    service = (
        SERVICE_SET_TEMPERATURE if "temperature" in data else SERVICE_SET_HVAC_MODE
    )
    await hass.services.async_call(
        CLIMATE_DOMAIN, service, {"entity_id": BT_ENTITY, **data}, blocking=True
    )


def _publish(device: SimulatedClimate) -> None:
    """Publish the device's state as a change that came from the device.

    An entity writes its state under the context of the service call that
    last reached it for a few seconds afterwards, so a write straight after
    one of Better Thermostat's commands would carry Better Thermostat's own
    context. A change made at the device carries a context of its own.
    """
    device.async_set_context(Context())
    device.async_write_ha_state()


def _operate(
    device: SimulatedClimate,
    *,
    hvac_mode: HVACMode | None = None,
    temperature: float | None = None,
) -> None:
    """Change the device at the device itself, and let it publish the change.

    A press at the device does not go through a service call: it reaches
    Home Assistant as a state the device publishes, and that is all Better
    Thermostat ever sees of it.
    """
    if hvac_mode is not None:
        device._attr_hvac_mode = hvac_mode
    if temperature is not None:
        device._attr_native_target_temperature = temperature
    _publish(device)


def _operate_within_own_context(
    device: SimulatedClimate,
    *,
    hvac_mode: HVACMode | None = None,
    temperature: float | None = None,
) -> None:
    """Change the device at the device within seconds of a command to it.

    An entity writes its state under the context of the service call that
    last reached it for a few seconds afterwards, and an integration that
    receives the device's reports over a radio or a broker sets no context of
    its own. A press in those seconds reaches Home Assistant under Better
    Thermostat's own context.
    """
    if hvac_mode is not None:
        device._attr_hvac_mode = hvac_mode
    if temperature is not None:
        device._attr_native_target_temperature = temperature
    device.async_write_ha_state()


def _report(device: SimulatedClimate) -> None:
    """Let the device publish its next routine report.

    The internal temperature moves a little, so the report is a state change
    Better Thermostat receives; everything else it carries is what the device
    already held.
    """
    device._attr_native_current_temperature = (
        device.native_current_temperature or 0.0
    ) + 0.1
    _publish(device)


async def _handled(hass, bt) -> None:
    """Wait until Better Thermostat has handled what the devices published.

    The state listener hands each device report to a task of the entity's own,
    which Home Assistant does not wait for when it settles.
    """
    await hass.async_block_till_done()
    assert await poll_until(
        hass,
        lambda: (
            not any(
                task.get_name().startswith("bt_trigger_trv_change")
                for task in bt._owned_tasks
            )
        ),
    )


async def _run_reconcile_tick(hass, bt) -> None:
    """Let the five-minute reconciler run, and the cycle it queues finish."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert await wait_for(hass, lambda: not bt.ignore_states)


async def _start_off_room(hass):
    """Return a mixed room that has been switched off and has settled."""
    bt, (switchable, always_on) = await _start(hass, MIXED_OFF_ROOM)
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, hvac_mode=HVACMode.OFF)
        assert await wait_for(hass, lambda: switchable.hvac_mode == HVACMode.OFF)
        assert await wait_for(
            hass, lambda: always_on.native_target_temperature == ALWAYS_ON_HEAD.min_temp
        )
        await _settle(hass, bt)
    assert bt.bt_hvac_mode == HVACMode.OFF
    return bt, switchable, always_on


# ---------------------------------------------------------------------------
# A running control cycle
# ---------------------------------------------------------------------------


async def test_a_held_write_keeps_the_cycle_that_sent_it_running(hass):
    """The harness halts a cycle for as long as the test holds its write.

    Everything below that drives a report into a running cycle rests on this:
    a cycle that carried on regardless would put the report after the cycle
    on a fast loop and inside it on a slow one.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(fake_trv, "async_set_temperature") as held:
            await _command(hass, temperature=23.0)
            await held.wait_reached(hass)
            assert (
                fake_trv.native_target_temperature
                == held.keyword_arguments["temperature"]
            )

            assert not await poll_until(hass, lambda: not bt.ignore_states, SETTLE_S)

            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)


async def test_a_head_switched_on_while_a_cycle_drives_another_head_is_adopted(hass):
    """A head the user switches on during a cycle switches the room on.

    The handler stands down while the cycle runs, so the press is read on the
    head's next report instead. It is the user's intent whenever it arrives:
    the room has to follow the head, and the reconciler must not switch the
    head back off.
    """
    bt, switchable, always_on = await _start_off_room(hass)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(always_on, "async_set_temperature") as held:
            # The room is off, so the knob turn on the always-on head is not
            # adopted, and the cycle parks the head on its minimum again.
            _operate(always_on, temperature=20.0)
            set_room_sensor(hass, 18.2)
            await held.wait_reached(hass)
            assert bt.ignore_states

            _operate(switchable, hvac_mode=HVACMode.HEAT)
            assert bt.ignore_states, "the press has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        _report(switchable)
        await _handled(hass, bt)
        assert bt.bt_hvac_mode == HVACMode.HEAT

        await _run_reconcile_tick(hass, bt)

    assert switchable.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_a_head_switched_on_during_a_cycle_survives_the_next_cycle(hass):
    """A head switched on during a cycle switches the room on before the next cycle runs.

    The next cycle may start before the head reports again, here the
    five-minute reconciler, and it must not switch the head back off before
    anyone has read the press.
    """
    bt, switchable, always_on = await _start_off_room(hass)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(always_on, "async_set_temperature") as held:
            _operate(always_on, temperature=20.0)
            set_room_sensor(hass, 18.2)
            await held.wait_reached(hass)
            assert bt.ignore_states

            _operate(switchable, hvac_mode=HVACMode.HEAT)
            assert bt.ignore_states, "the press has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        await _run_reconcile_tick(hass, bt)
        _report(switchable)
        await _handled(hass, bt)

    assert switchable.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_a_head_switched_back_on_during_the_cycle_that_switched_it_off_is_adopted(
    hass,
):
    """A head switched back on right after the room switched it off turns the room on.

    The press comes after Better Thermostat's command, so it is the newest
    word on the head's mode. The mode watchdog may hold it off until it has
    given up on its own command, but not beyond that.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]
    assert bt.bt_hvac_mode == HVACMode.HEAT

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(fake_trv, "async_set_hvac_mode") as held:
            await _command(hass, hvac_mode=HVACMode.OFF)
            await held.wait_reached(hass)
            assert fake_trv.hvac_mode == HVACMode.OFF

            _operate(fake_trv, hvac_mode=HVACMode.HEAT)
            assert bt.ignore_states, "the press has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        assert await wait_for(hass, lambda: trv.system_mode_received)
        _report(fake_trv)
        await _handled(hass, bt)
        assert bt.bt_hvac_mode == HVACMode.HEAT

        await _run_reconcile_tick(hass, bt)

    assert fake_trv.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_a_head_still_reporting_the_mode_it_was_switched_out_of_is_not_adopted(
    hass,
):
    """A head that has not yet taken the room's off command does not turn the room on.

    A slow head keeps reporting heat after the cycle that switched the room
    off has ended. That is the mode Better Thermostat commanded it out of,
    not a press, so the room stays off and the head follows once the command
    lands.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0):
        async with deferring_next_write(fake_trv, "async_set_hvac_mode") as deferred:
            await _command(hass, hvac_mode=HVACMode.OFF)
            assert await wait_for(hass, lambda: deferred.apply is not None)
            assert await wait_for(hass, lambda: not bt.ignore_states)

            _report(fake_trv)
            await _handled(hass, bt)
            assert fake_trv.hvac_mode == HVACMode.HEAT
            assert bt.bt_hvac_mode == HVACMode.OFF

            await deferred.land()
            assert await wait_for(hass, lambda: trv.system_mode_received)

    assert fake_trv.hvac_mode == HVACMode.OFF
    assert bt.bt_hvac_mode == HVACMode.OFF


async def test_a_knob_turned_while_a_cycle_drives_another_head_is_adopted(hass):
    """A setpoint the user turns during a cycle becomes the room's target.

    The handler stands down while the cycle runs, so the turn is read once
    the cycle ends, and the head's next report still carries a value Better
    Thermostat never wrote.
    """
    bt, (turned, held_head) = await _start(hass, TWO_HEADS)
    turned_trv = bt.real_trvs[turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            assert await poll_until(
                hass, lambda: turned_trv.target_temperature_received
            )

            _operate(turned, temperature=25.0)
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        _report(turned)
        await _handled(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)


async def test_a_knob_turned_during_a_cycle_survives_the_next_cycle(hass):
    """A setpoint turned during a cycle is the room's target before the next cycle runs.

    The handler stands down while the cycle runs, so the turn is not read
    when it happens. The next cycle may start before the head reports again,
    here the five-minute reconciler, and it must not write the turn away
    before anyone has read it.
    """
    bt, (turned, held_head) = await _start(hass, TWO_HEADS)
    turned_trv = bt.real_trvs[turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            assert await poll_until(
                hass, lambda: turned_trv.target_temperature_received
            )

            _operate(turned, temperature=25.0)
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        await _run_reconcile_tick(hass, bt)
        _report(turned)
        await _handled(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)


async def test_a_knob_turned_before_the_cycle_writes_its_head_is_adopted(hass):
    """A turn at a head the cycle has yet to write is not written over.

    The cycle decides what each head gets before it writes the first one, and
    writes them one after the other. A turn at a later head in between is not
    in that decision, and writing it would leave the end of the cycle a head
    that holds Better Thermostat's value instead of the turn.
    """
    bt, (held_head, turned) = await _start(hass, TWO_HEADS)
    assert list(bt.real_trvs) == [held_head.entity_id, turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            written_before_turn = len(turned.set_temperature_calls)

            _operate(turned, temperature=25.0)
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)
    assert all(
        written >= 25.0
        for written in turned.set_temperature_calls[written_before_turn:]
        if isinstance(written, float)
    )


async def test_a_head_switched_on_before_the_cycle_writes_it_is_adopted(hass):
    """A head switched on during a cycle, before the cycle writes it, switches the room on.

    The cycle decided to keep the room off before the head was switched on,
    so writing that decision to it would switch it off again before anyone
    has read the press.
    """
    bt, (always_on, switchable) = await _start(hass, ALWAYS_ON_FIRST_ROOM)
    assert list(bt.real_trvs) == [always_on.entity_id, switchable.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, hvac_mode=HVACMode.OFF)
        assert await wait_for(hass, lambda: switchable.hvac_mode == HVACMode.OFF)
        await _settle(hass, bt)
        written_before = len(switchable.set_hvac_mode_calls)

        async with holding_next_write(always_on, "async_set_temperature") as held:
            _operate(always_on, temperature=20.0)
            set_room_sensor(hass, 18.2)
            await held.wait_reached(hass)
            assert bt.ignore_states

            _operate(switchable, hvac_mode=HVACMode.HEAT)
            assert bt.ignore_states, "the press has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)
        assert switchable.set_hvac_mode_calls[written_before:] == []

        await _run_reconcile_tick(hass, bt)

    assert switchable.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_a_head_that_leaves_its_mode_during_an_offset_write_is_put_back(hass):
    """A head that leaves its mode while its offset is written gets the mode back.

    Some heads drop out of their mode when their offset is written, so Better
    Thermostat sends the mode again a few seconds after an offset write. The
    head reports nothing that tells that drop from a switch at the device, so
    the mode goes out to a head that reports any other mode by then.
    """
    bt, (fake_trv,) = await _start(hass, MQTT_OFFSET_TRV)
    assert fake_trv.offset_number is not None
    assert bt.bt_hvac_mode == HVACMode.HEAT

    with patch(WRITE_BUDGET, 0.0):
        written_before = len(fake_trv.set_hvac_mode_calls)
        async with holding_next_write(
            fake_trv.offset_number, "async_set_native_value"
        ) as held:
            set_room_sensor(hass, 21.0)
            await held.wait_reached(hass)

            _operate(fake_trv, hvac_mode=HVACMode.OFF)
            assert bt.ignore_states, "the drop has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert fake_trv.set_hvac_mode_calls[written_before:] == [HVACMode.HEAT]
    assert fake_trv.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


@pytest.mark.parametrize("then", ["switched_off", "dropped_off_the_air"])
async def test_a_knob_turned_during_a_cycle_is_adopted_whatever_follows_it(hass, then):
    """A turn followed by a switch-off or a dropout in the same cycle is adopted.

    The end of the cycle reads the state the head holds then. A head switched
    off after the turn no longer reports a setpoint the room takes, and one
    that dropped off the air and came back is read as a return, so the turn
    is read on its own first, as the handler reads it outside a cycle.
    """
    bt, (turned, held_head) = await _start(hass, TWO_HEADS)
    turned_trv = bt.real_trvs[turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            assert await poll_until(
                hass, lambda: turned_trv.target_temperature_received
            )

            _operate(turned, temperature=25.0)
            if then == "switched_off":
                _operate(turned, hvac_mode=HVACMode.OFF)
            else:
                turned.set_available(False)
                turned.set_available(True)
            assert bt.ignore_states, "both reports have to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)


async def test_a_knob_turned_right_after_a_write_is_adopted(hass):
    """A turn that reaches Home Assistant under Better Thermostat's context is a turn.

    The device's next report after a write carries Better Thermostat's
    context for a few seconds. The value it carries says whether it is the
    write coming back; a value Better Thermostat never wrote is the user's.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)

    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=21.0)
        await _settle(hass, bt)

        _operate_within_own_context(fake_trv, temperature=25.0)
        assert hass.states.get(TRV_ID).context == bt.context
        await _handled(hass, bt)
        assert bt.heat_target_temperature == pytest.approx(25.0)

        set_room_sensor(hass, 18.3)
        await hass.async_block_till_done()
        await _settle(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)
    assert fake_trv.native_target_temperature is not None
    assert fake_trv.native_target_temperature >= 25.0


async def test_a_knob_turned_during_a_cycle_right_after_a_write_is_adopted(hass):
    """A turn under Better Thermostat's context during a cycle is read at its end."""
    bt, (turned, held_head) = await _start(hass, TWO_HEADS)
    turned_trv = bt.real_trvs[turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            assert await poll_until(
                hass, lambda: turned_trv.target_temperature_received
            )

            _operate_within_own_context(turned, temperature=25.0)
            assert hass.states.get(turned.entity_id).context == bt.context
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(25.0)


def _without_off_mode(bt, device: SimulatedClimate) -> None:
    """Configure ``device`` as one that carries the room's off on its setpoint."""
    trv = bt.real_trvs[device.entity_id]
    trv.advanced = {**(trv.advanced or {}), "no_off_system_mode": True}


async def test_a_head_turned_while_a_window_opens_is_parked_all_the_same(hass):
    """A head without an off mode is parked on its minimum when a window opens.

    Parking is how that head is switched off, and an open window switches
    the room off whatever was turned on a head meanwhile, so a turn during
    the cycle does not keep the head from being parked.
    """
    switched, parked = await build_devices(hass, *TWO_HEADS.profiles)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(TWO_HEADS, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    _without_off_mode(bt, parked)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(switched, "async_set_hvac_mode") as held:
            hass.states.async_set(WINDOW_ID, "on")
            await held.wait_reached(hass)

            _operate(parked, temperature=25.0)
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert parked.native_target_temperature == pytest.approx(
        TWO_HEADS.profiles[1].min_temp
    )


async def test_a_head_switched_on_by_the_cycle_gets_the_room_setpoint_in_that_cycle(
    hass,
):
    """The cycle that switches a head on writes the room's setpoint to it as well.

    Some heads report a placeholder setpoint while they are off and a
    setpoint of their own when the cycle switches them on. That report is the
    cycle's own mode write coming back, not a turn, so the setpoint the cycle
    decided on goes out after it.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, hvac_mode=HVACMode.OFF)
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.OFF)
        await _settle(hass, bt)
        _operate(fake_trv, temperature=GENERIC_HEAT_TRV.min_temp)
        await _handled(hass, bt)
        await _settle(hass, bt)

    own_setpoint = 17.0
    switch_mode = fake_trv.async_set_hvac_mode

    async def switch_on_to_own_setpoint(hvac_mode) -> None:
        if hvac_mode != HVACMode.OFF:
            fake_trv._attr_native_target_temperature = own_setpoint
        await switch_mode(hvac_mode)

    real_control_trv = controlling.control_trv
    held_after_each_cycle: list[float | None] = []

    async def recorded(self, entity_id, cycle=None):
        result = await real_control_trv(self, entity_id, cycle=cycle)
        held_after_each_cycle.append(fake_trv.native_target_temperature)
        return result

    with (
        patch.object(fake_trv, "async_set_hvac_mode", switch_on_to_own_setpoint),
        patch.object(controlling, "control_trv", recorded),
        patch(WRITE_BUDGET, 0.0),
    ):
        await _command(hass, hvac_mode=HVACMode.HEAT)
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.HEAT)
        await _settle(hass, bt)

    assert held_after_each_cycle
    assert held_after_each_cycle[0] != pytest.approx(own_setpoint)
    assert fake_trv.native_target_temperature != pytest.approx(own_setpoint)


async def _start_room_without_off_modes(hass, *, carries_room_mode: bool):
    """Return an off room of two heads without an off mode, settled.

    With ``carries_room_mode`` the second head is configured to carry the
    room's mode on its setpoint, so a turn on it switches the room on.
    """
    bt, (held_head, turned) = await _start(hass, TWO_ALWAYS_ON_HEADS)
    if carries_room_mode:
        _without_off_mode(bt, turned)
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, hvac_mode=HVACMode.OFF)
        for device in (held_head, turned):
            assert await wait_for(
                hass,
                lambda device=device: (
                    device.native_target_temperature == ALWAYS_ON_HEAD.min_temp
                ),
            )
        await _settle(hass, bt)
    assert bt.bt_hvac_mode == HVACMode.OFF
    return bt, held_head, turned


async def _turn_during_an_off_cycle(hass, bt, held_head, turned) -> None:
    """Turn ``turned`` to 25 while a cycle of the off room parks ``held_head``."""
    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            _operate(held_head, temperature=20.0)
            set_room_sensor(hass, 18.2)
            await held.wait_reached(hass)
            assert bt.ignore_states

            _operate(turned, temperature=25.0)
            assert bt.ignore_states, "the turn has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)


async def test_a_head_turned_while_the_room_is_off_is_parked_all_the_same(hass):
    """A head without an off mode is parked on its minimum while the room is off.

    A turn on that head does not switch the room on, so the cycle that parks
    it writes over the turn instead of leaving the head on it.
    """
    bt, held_head, turned = await _start_room_without_off_modes(
        hass, carries_room_mode=False
    )

    await _turn_during_an_off_cycle(hass, bt, held_head, turned)

    assert turned.native_target_temperature == pytest.approx(ALWAYS_ON_HEAD.min_temp)
    assert bt.bt_hvac_mode == HVACMode.OFF


async def test_a_head_carrying_the_room_mode_turned_while_the_room_is_off_switches_it_on(
    hass,
):
    """A turn on a head that carries the room's mode switches an off room on.

    That head is switched off by parking it on its minimum, so a turn off the
    minimum is a press that switches the room on, during a cycle as outside
    one, and the cycle does not park the head before the press is read.
    """
    bt, held_head, turned = await _start_room_without_off_modes(
        hass, carries_room_mode=True
    )

    await _turn_during_an_off_cycle(hass, bt, held_head, turned)

    assert bt.bt_hvac_mode == HVACMode.HEAT
    assert bt.heat_target_temperature == pytest.approx(25.0)


async def test_a_head_switched_to_auto_while_a_window_opens_is_switched_off(hass):
    """A head switched to a mode Better Thermostat ignores is switched off all the same.

    An open window switches the room off whatever was switched on a head
    meanwhile, and the end of the cycle reads nothing from a mode it ignores.
    """
    switched, other = await build_devices(hass, *TWO_HEADS.profiles)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(TWO_HEADS, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(switched, "async_set_hvac_mode") as held:
            hass.states.async_set(WINDOW_ID, "on")
            await held.wait_reached(hass)

            _operate(other, hvac_mode=HVACMode.AUTO)
            assert bt.ignore_states, "the switch has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert other.hvac_mode == HVACMode.OFF


async def test_a_head_switched_to_auto_while_the_room_is_switched_off_is_switched_off(
    hass,
):
    """A head switched to a mode Better Thermostat ignores does not keep the room on.

    The end of the cycle reads nothing from that mode and asks for no cycle,
    so a write skipped for it would leave the head heating in an off room.
    """
    bt, (held_head, switched) = await _start(hass, TWO_HEADS)

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_hvac_mode") as held:
            hass.async_create_task(_command(hass, hvac_mode=HVACMode.OFF))
            await held.wait_reached(hass)

            _operate(switched, hvac_mode=HVACMode.AUTO)
            assert bt.ignore_states, "the switch has to land inside the cycle"
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)
        await _handled(hass, bt)

    assert switched.hvac_mode == HVACMode.OFF


async def _count_cycles(hass, bt, *, answer=None, window_seconds: float = 3.0) -> int:
    """Count the TRV cycles that run in ``window_seconds`` after the room sensor moves.

    ``answer`` is called at the start of every TRV cycle, which is where a
    device that answers late lands its report.
    """
    real_control_trv = controlling.control_trv
    cycles = 0

    async def counted(self, entity_id, cycle=None):
        nonlocal cycles
        cycles += 1
        if answer is not None:
            answer()
            for _ in range(5):
                await asyncio.sleep(0)
        return await real_control_trv(self, entity_id, cycle=cycle)

    with patch.object(controlling, "control_trv", counted), patch(WRITE_BUDGET, 0.0):
        set_room_sensor(hass, 18.3)
        deadline = hass.loop.time() + window_seconds
        while hass.loop.time() < deadline:
            await asyncio.sleep(0.01)
            await hass.async_block_till_done()
    return cycles


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param("heating_action_flips", id="heating_action_flips"),
        pytest.param("routine_report_without_off_mode", id="no_off_routine_report"),
    ],
)
async def test_a_device_answering_inside_every_cycle_does_not_keep_the_room_cycling(
    hass, answer
):
    """A report inside a cycle that moves nothing a cycle acts on starts no cycle.

    The device answers every cycle with a report of its own. Its heating
    action flips, or it is a device without an off mode repeating the
    setpoint it holds; neither is a reason to control the room again, so
    the one change of the room sensor stays one cycle or two.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    fake_trv._attr_hvac_action = HVACAction.IDLE
    _publish(fake_trv)
    await _handled(hass, bt)
    if answer == "routine_report_without_off_mode":
        _without_off_mode(bt, fake_trv)
    heating = False

    def answer_inside_the_cycle() -> None:
        nonlocal heating
        if answer == "heating_action_flips":
            heating = not heating
            fake_trv._attr_hvac_action = (
                HVACAction.HEATING if heating else HVACAction.IDLE
            )
            _publish(fake_trv)
        else:
            _report(fake_trv)

    cycles = await _count_cycles(hass, bt, answer=answer_inside_the_cycle)

    assert 1 <= cycles <= 2


async def test_routine_reports_of_a_device_without_off_mode_start_no_cycle(hass):
    """A device without an off mode repeating its setpoint does not control the room.

    Its setpoint carries the room's mode, so a report is a reason for a cycle
    where it moves that mode. A routine report of the setpoint it already
    holds moves nothing.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    _without_off_mode(bt, fake_trv)
    real_control_trv = controlling.control_trv
    cycles = 0

    async def counted(self, entity_id, cycle=None):
        nonlocal cycles
        cycles += 1
        return await real_control_trv(self, entity_id, cycle=cycle)

    with patch.object(controlling, "control_trv", counted), patch(WRITE_BUDGET, 0.0):
        for _ in range(5):
            _report(fake_trv)
            await _handled(hass, bt)
            assert await wait_for(hass, lambda: not bt.ignore_states)

    # The first report carries a new internal temperature past its debounce,
    # which is a reason of its own; the ones after it carry nothing.
    assert cycles <= 1


# ---------------------------------------------------------------------------
# The mode watchdog
# ---------------------------------------------------------------------------


async def test_the_mode_watchdog_waits_while_the_device_reports_its_previous_mode(hass):
    """A mode command stays open until the device reports it, and closes then.

    The device still reporting the mode it held before is no answer; the
    command landing is, and it ends the wait without the timeout.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(fake_trv, "async_set_hvac_mode") as deferred:
            await _command(hass, hvac_mode=HVACMode.OFF)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            await poll_until(hass, lambda: trv.system_mode_received, SETTLE_S)
            assert fake_trv.hvac_mode == HVACMode.HEAT
            assert trv.system_mode_received is False

            await deferred.land()
            assert await poll_until(hass, lambda: trv.system_mode_received, PROMPTLY_S)

    assert fake_trv.hvac_mode == HVACMode.OFF


async def test_the_mode_watchdog_ends_once_the_device_holds_the_newer_intent(hass):
    """A mode command the room has taken back no longer holds the device's channel.

    The room is switched off and straight back on before the slow device has
    taken the off command. The device holds heat, which is what the room now
    wants, so there is nothing left to wait for, and a knob turn at the device
    is the user's again.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(fake_trv, "async_set_hvac_mode") as deferred:
            await _command(hass, hvac_mode=HVACMode.OFF)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            await _command(hass, hvac_mode=HVACMode.HEAT)
            assert await poll_until(hass, lambda: not bt.ignore_states)
            assert fake_trv.hvac_mode == HVACMode.HEAT

            assert await poll_until(hass, lambda: trv.system_mode_received, PROMPTLY_S)
            _operate(fake_trv, temperature=25.0)
            await poll_until(hass, lambda: bt.heat_target_temperature == 25.0, SETTLE_S)

    assert bt.heat_target_temperature == pytest.approx(25.0)


async def test_a_mode_command_the_room_took_back_does_not_switch_the_room_when_it_lands(
    hass,
):
    """A slow device applying a mode command the room has taken back is no press.

    The room is switched off and straight back on before the slow device has
    taken the off command, and the device applies it long after. That is
    Better Thermostat's own command landing late: the room stays on, and the
    device is brought back to the mode the room wants.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(fake_trv, "async_set_hvac_mode") as deferred:
            await _command(hass, hvac_mode=HVACMode.OFF)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            await _command(hass, hvac_mode=HVACMode.HEAT)
            assert await poll_until(hass, lambda: not bt.ignore_states)
            assert await poll_until(hass, lambda: trv.system_mode_received, PROMPTLY_S)

            # Long after the command went out, the device's report no longer
            # carries the context of Better Thermostat's service call.
            fake_trv.async_set_context(Context())
            await deferred.land()
            await _handled(hass, bt)
            assert fake_trv.hvac_mode == HVACMode.OFF
            assert bt.bt_hvac_mode == HVACMode.HEAT

        await _run_reconcile_tick(hass, bt)

    assert fake_trv.hvac_mode == HVACMode.HEAT
    assert bt.bt_hvac_mode == HVACMode.HEAT


async def test_a_press_after_the_withdrawn_command_had_its_time_is_adopted(hass):
    """A withdrawn mode command stops speaking for the device once its time is up.

    The room is switched off and straight back on before the slow device has
    taken the off command, and the device drops it. Once a device has had as
    long to apply the command as any command gets, an off at the device is
    the user's press and switches the room off.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0):
        async with deferring_next_write(fake_trv, "async_set_hvac_mode") as deferred:
            await _command(hass, hvac_mode=HVACMode.OFF)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            await _command(hass, hvac_mode=HVACMode.HEAT)
            assert await poll_until(hass, lambda: not bt.ignore_states)
            assert await poll_until(hass, lambda: trv.system_mode_received, PROMPTLY_S)

        system_monotonic = bt.clock.monotonic
        with patch.object(
            bt.clock,
            "monotonic",
            lambda: system_monotonic() + WRITE_CONFIRM_TIMEOUT_S + 1,
        ):
            _operate(fake_trv, hvac_mode=HVACMode.OFF)
            await _handled(hass, bt)

    assert bt.bt_hvac_mode == HVACMode.OFF


# ---------------------------------------------------------------------------
# The setpoint watchdog
# ---------------------------------------------------------------------------


async def test_the_setpoint_watchdog_waits_while_the_device_reports_its_previous_setpoint(
    hass,
):
    """A setpoint command stays open until the device reports it, and closes then.

    The device still reporting the setpoint it held before is no answer; the
    command landing is, it ends the wait without the timeout, and it is the
    value the device is then known to hold.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]
    previous = fake_trv.native_target_temperature

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(fake_trv, "async_set_temperature") as deferred:
            await _command(hass, temperature=21.0)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            written = deferred.keyword_arguments["temperature"]
            assert written != previous
            await poll_until(hass, lambda: trv.target_temperature_received, SETTLE_S)
            assert fake_trv.native_target_temperature == previous
            assert trv.target_temperature_received is False

            await deferred.land()
            assert await poll_until(
                hass, lambda: trv.target_temperature_received, PROMPTLY_S
            )

    assert trv.confirmed_setpoint == pytest.approx(written)


async def test_the_setpoint_watchdog_ends_once_the_device_confirms_a_newer_write(hass):
    """A setpoint write a newer one replaced no longer holds the device's channel.

    The slow device never takes the first write; the second one lands and the
    device reports it. That is the newest command confirmed, so the wait is
    over, and a knob turn at the device is the user's again.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV)
    trv = bt.real_trvs[TRV_ID]

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(fake_trv, "async_set_temperature") as deferred:
            await _command(hass, temperature=21.0)
            assert await poll_until(hass, lambda: deferred.apply is not None)
            first = deferred.keyword_arguments["temperature"]

            await _command(hass, temperature=22.0)
            assert await poll_until(
                hass, lambda: fake_trv.set_temperature_calls[-1] != first
            )
            second = fake_trv.set_temperature_calls[-1]
            assert fake_trv.native_target_temperature == second

            assert await poll_until(
                hass, lambda: trv.target_temperature_received, PROMPTLY_S
            )
            # The turn has to land after the cycle that wrote the second
            # setpoint: a turn inside a cycle is read when the cycle ends,
            # which is a case of its own.
            assert await poll_until(hass, lambda: not bt.ignore_states)
            _operate(fake_trv, temperature=25.0)
            await poll_until(hass, lambda: bt.heat_target_temperature == 25.0, SETTLE_S)

    assert bt.heat_target_temperature == pytest.approx(25.0)


# ---------------------------------------------------------------------------
# The calibration watchdog
# ---------------------------------------------------------------------------


async def test_the_calibration_gate_stays_shut_while_the_device_reports_its_previous_offset(
    hass,
):
    """An offset command holds the channel until the device reports it, and not longer.

    While the device still reports the offset it held before, no second
    offset goes out however the room moves; the command landing reopens the
    channel without the timeout.
    """
    bt, (fake_trv,) = await _start(hass, MQTT_OFFSET_TRV, room=21.0)
    trv = bt.real_trvs[TRV_ID]
    offset_number = fake_trv.offset_number
    assert offset_number is not None
    previous = offset_number.native_value

    with patch(WRITE_BUDGET, 0.0), patch(CONFIRM_TIMEOUT, 10**9):
        async with deferring_next_write(
            offset_number, "async_set_native_value"
        ) as deferred:
            set_room_sensor(hass, 23.0)
            assert await poll_until(
                hass,
                lambda: deferred.apply is not None and not trv.calibration_received,
            )
            written_so_far = len(offset_number.set_value_calls)

            set_room_sensor(hass, 24.0)
            await poll_until(hass, lambda: trv.calibration_received, SETTLE_S)
            assert offset_number.native_value == previous
            assert trv.calibration_received is False
            assert len(offset_number.set_value_calls) == written_so_far

            await deferred.land()
            assert await poll_until(hass, lambda: trv.calibration_received, PROMPTLY_S)


# ---------------------------------------------------------------------------
# The echo window
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "turn",
    [
        pytest.param("none", id="device_repeats_the_written_setpoint"),
        pytest.param("away", id="knob_turned_away_from_the_target"),
        pytest.param("toward", id="knob_turned_toward_the_target"),
    ],
)
async def test_a_setpoint_is_an_echo_only_when_it_is_what_was_written(hass, turn):
    """A reported setpoint is an echo when it is the value written, and a turn otherwise.

    The room target is 20.3 on a whole-degree device, so the value written is
    a whole degree next to it. The device repeating that value is Better
    Thermostat's own write; any other value on the grid is a knob turn and
    becomes the room's target, whichever side of the target it lands on.
    """
    bt, (fake_trv,) = await _start(
        hass, INTEGER_GRID_TRV, room=INTEGER_GRID_TRV.current_temperature
    )
    trv = bt.real_trvs[TRV_ID]
    target = 20.3

    written_before = len(fake_trv.set_temperature_calls)
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=target)
        assert await wait_for(
            hass, lambda: len(fake_trv.set_temperature_calls) > written_before
        )
        await _settle(hass, bt)
    written = fake_trv.native_target_temperature
    assert written is not None
    step = INTEGER_GRID_TRV.target_temperature_step
    assert bt.heat_target_temperature == pytest.approx(target)
    assert written != pytest.approx(target)
    assert trv.commanded_setpoint == pytest.approx(written)

    toward = written - step if written > target else written + step
    away = written + step if written > target else written - step
    # The premise of the toward case: the turn lands closer to the target
    # than one step, which is the width of the echo window.
    assert abs(toward - target) < step
    reported = {"none": written, "away": away, "toward": toward}[turn]

    if turn == "none":
        # The routine report carries the setpoint unchanged, so it is a state
        # change for its temperature alone.
        _report(fake_trv)
        await _handled(hass, bt)
    else:
        # The turn comes once the setpoint the device held before the write
        # is no longer one it may still report: the toward value can be that
        # setpoint.
        system_monotonic = bt.clock.monotonic
        with patch.object(
            bt.clock,
            "monotonic",
            lambda: system_monotonic() + SUPERSEDED_SETPOINT_ECHO_SECONDS + 1.0,
        ):
            _operate(fake_trv, temperature=reported)
            await _handled(hass, bt)
    assert fake_trv.native_target_temperature == pytest.approx(reported)

    expected = target if turn == "none" else reported
    assert bt.heat_target_temperature == pytest.approx(expected)


async def test_a_wake_up_jump_after_window_close_does_not_become_the_room_target(hass):
    """Waking a TRV from off does not adopt its wake-up default setpoint.

    When a window closes, Better Thermostat switches the TRV back from off to
    heat. A TRV that briefly publishes a frost-protection setpoint and then
    jumps to its maximum before settling keeps the room target untouched.
    """
    (fake_trv,) = await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 14.5)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(GENERIC_HEAT_TRV, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)

    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=18.0)
        await _settle(hass, bt)
        hass.states.async_set(WINDOW_ID, "on")
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.OFF)
        await _settle(hass, bt)

        switch_mode = fake_trv.async_set_hvac_mode

        async def wake_with_two_setpoints(hvac_mode) -> None:
            if hvac_mode != HVACMode.OFF:
                fake_trv._attr_native_target_temperature = 7.0
                await switch_mode(hvac_mode)
                _operate(fake_trv, temperature=25.5)
                return
            await switch_mode(hvac_mode)

        with patch.object(fake_trv, "async_set_hvac_mode", wake_with_two_setpoints):
            hass.states.async_set(WINDOW_ID, "off")
            assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.HEAT)
            await _settle(hass, bt)

        await _run_reconcile_tick(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(18.0)
    assert fake_trv.native_target_temperature != pytest.approx(25.5)


async def _reopen_after_window(hass, bt, devices, *, call_seconds=0.0, clock=None):
    """Open and shut the room's window and return once its heads heat again.

    With ``call_seconds`` the call that switches the first head on takes that
    long on ``clock``.
    """
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=18.0)
        await _settle(hass, bt)
        hass.states.async_set(WINDOW_ID, "on")
        assert await wait_for(
            hass, lambda: all(head.hvac_mode == HVACMode.OFF for head in devices)
        )
        await _settle(hass, bt)
    if clock is not None:
        # Past every write budget, so the switch-on spends a fresh one.
        clock.ahead_by += 5000.0
    switch_mode = devices[0].async_set_hvac_mode

    async def wake(hvac_mode) -> None:
        if hvac_mode != HVACMode.OFF:
            devices[0]._attr_native_target_temperature = 7.0
            if clock is not None:
                clock.ahead_by += call_seconds
        await switch_mode(hvac_mode)

    with patch.object(devices[0], "async_set_hvac_mode", wake):
        hass.states.async_set(WINDOW_ID, "off")
        assert await wait_for(
            hass, lambda: all(head.hvac_mode == HVACMode.HEAT for head in devices)
        )
        await _settle(hass, bt)


class _ShiftedClock:
    """The entity's monotonic clock, moved ahead by ``ahead_by`` seconds."""

    def __init__(self, bt) -> None:
        self.ahead_by = 0.0
        self._real = bt.clock.monotonic

    def __call__(self) -> float:
        return self._real() + self.ahead_by


async def _start_with_window(hass, devices: DeviceProfile | GroupScenario):
    """Set up an entry with a shut window in a cold room."""
    profiles = devices.profiles if isinstance(devices, GroupScenario) else (devices,)
    heads = await build_devices(hass, *profiles)
    set_room_sensor(hass, 14.5)
    hass.states.async_set(WINDOW_ID, "off")
    entry = make_entry(devices, with_window=True)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    await _settle(hass, bt)
    return bt, heads


# A head whose maximum no calibrated setpoint of an 18 °C room reaches.
WAKING_HEAD = replace(GENERIC_HEAT_TRV, name="waking_head", max_temp=35.0)
WAKE_UP_MAXIMUM = WAKING_HEAD.max_temp
IS_SWITCHBOT = "custom_components.better_thermostat.events.trv.is_switchbot_matter_trv"
WAKING_PAIR = GroupScenario(
    name="waking_pair",
    profiles=tuple(replace(head, max_temp=35.0) for head in TWO_HEADS.profiles),
)


@pytest.fixture
def switchbot_heads():
    """Let every head pass for a SwitchBot TRV under Matter."""
    with patch(IS_SWITCHBOT, return_value=True):
        yield


@pytest.mark.usefixtures("switchbot_heads")
@pytest.mark.parametrize(
    ("elapsed", "reported", "adopted"),
    [
        (0.0, WAKE_UP_MAXIMUM, False),
        (0.0, 22.0, True),
        (WAKE_UP_SETPOINT_SECONDS + 1.0, WAKE_UP_MAXIMUM, True),
        (2.0, SWITCHBOT_WAKE_UP_SETPOINT, False),
        (37.0, SWITCHBOT_WAKE_UP_SETPOINT, False),
        (2.0, SWITCHBOT_WAKE_UP_SETPOINT + 0.5, True),
        (SWITCHBOT_WAKE_UP_SECONDS + 1.0, SWITCHBOT_WAKE_UP_SETPOINT, True),
    ],
    ids=[
        "maximum_while_waking_up",
        "a_turn_while_waking_up",
        "maximum_once_awake",
        "default_while_waking_up",
        "default_late_while_waking_up",
        "a_turn_next_to_the_default",
        "default_once_awake",
    ],
)
async def test_only_a_setpoint_a_head_wakes_with_is_no_press(
    hass, elapsed, reported, adopted
):
    """A SwitchBot head reporting its maximum or 26 °C soon after waking is written back.

    When a window closes, Better Thermostat switches the TRV on. Some TRVs
    report one of the two several seconds later, when the cycle has ended and
    the setpoint write counts as confirmed. Any other setpoint, and either of
    them once its wake-up time is over, is a turn at the knob.
    """
    bt, (fake_trv,) = await _start_with_window(hass, WAKING_HEAD)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [fake_trv])
        assert fake_trv.native_target_temperature != pytest.approx(reported)
        clock.ahead_by += elapsed
        with patch(WRITE_BUDGET, 0.0):
            _operate(fake_trv, temperature=reported)
            await _handled(hass, bt)
            if not adopted:
                assert await wait_for(
                    hass, lambda: fake_trv.native_target_temperature != reported
                )
            await _settle(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(reported if adopted else 18.0)


async def test_26_degrees_on_any_other_head_is_a_press(hass):
    """Only a SwitchBot TRV under Matter wakes with 26 °C."""
    bt, (fake_trv,) = await _start_with_window(hass, WAKING_HEAD)
    await _reopen_after_window(hass, bt, [fake_trv])
    with patch(WRITE_BUDGET, 0.0):
        _operate(fake_trv, temperature=SWITCHBOT_WAKE_UP_SETPOINT)
        await _handled(hass, bt)
        await _settle(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(SWITCHBOT_WAKE_UP_SETPOINT)


@pytest.mark.usefixtures("switchbot_heads")
async def test_heads_that_wake_with_the_default_time_and_again_keep_the_target(hass):
    """Two heads report 26 °C, are written back and report it once more."""
    bt, heads = await _start_with_window(hass, WAKING_PAIR)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, heads)
        with patch(WRITE_BUDGET, 0.0):
            for elapsed in (5.0, 32.0):
                clock.ahead_by += elapsed
                for head in heads:
                    _operate(head, temperature=SWITCHBOT_WAKE_UP_SETPOINT)
                await _handled(hass, bt)
                assert await wait_for(
                    hass,
                    lambda: all(
                        head.native_target_temperature != SWITCHBOT_WAKE_UP_SETPOINT
                        for head in heads
                    ),
                )
                await _settle(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(18.0)


async def test_a_wake_up_maximum_stays_no_press_until_it_is_written_over(hass):
    """The write budget defers the write back past the wake-up window.

    The routine reports in between still carry the maximum.
    """
    bt, (fake_trv,) = await _start_with_window(hass, WAKING_HEAD)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [fake_trv], clock=clock)
        with patch(WRITE_BUDGET, 600.0):
            _operate(fake_trv, temperature=WAKE_UP_MAXIMUM)
            await _handled(hass, bt)
            clock.ahead_by += WAKE_UP_SETPOINT_SECONDS + 1.0
            _report(fake_trv)
            await _handled(hass, bt)
            assert fake_trv.native_target_temperature == pytest.approx(WAKE_UP_MAXIMUM)
            assert bt.heat_target_temperature == pytest.approx(18.0)


@pytest.mark.parametrize("held_for", [4.0, WAKE_UP_SETPOINT_SECONDS + 5.0])
async def test_a_wake_up_maximum_held_by_a_later_cycle_is_written_over(hass, held_for):
    """The report is judged by when it arrived, and the cycle's end answers it."""
    bt, (waking, other) = await _start_with_window(hass, WAKING_PAIR)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [waking, other])
        trv = bt.real_trvs[waking.entity_id]
        with patch(WRITE_BUDGET, 0.0):
            async with holding_next_write(other, "async_set_temperature") as held:
                command = hass.async_create_task(_command(hass, temperature=19.0))
                await held.wait_reached(hass)
                assert await poll_until(hass, lambda: trv.target_temperature_received)
                trv.unread_report = None
                _operate(waking, temperature=WAKE_UP_MAXIMUM)
                assert await poll_until(hass, lambda: trv.unread_report is not None)
                assert bt.ignore_states, "the report has to land inside the cycle"
                clock.ahead_by += held_for
                held.release()
                await command
            assert await wait_for(
                hass, lambda: waking.native_target_temperature != WAKE_UP_MAXIMUM
            )
            await _handled(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(19.0)


@pytest.mark.usefixtures("switchbot_heads")
@pytest.mark.parametrize(
    ("reports", "superseded", "target"),
    [
        ([(0.0, 22.0), (0.0, WAKE_UP_MAXIMUM)], None, 22.0),
        ([(0.0, 22.0), (0.0, SWITCHBOT_WAKE_UP_SETPOINT)], None, 22.0),
        (
            [
                (0.0, 22.0),
                (0.0, SWITCHBOT_WAKE_UP_SETPOINT),
                (SWITCHBOT_WAKE_UP_SECONDS, SWITCHBOT_WAKE_UP_SETPOINT + 0.1),
            ],
            None,
            22.0,
        ),
        ([(0.0, 22.0), (0.0, SWITCHBOT_WAKE_UP_SETPOINT)], 22.0, 19.0),
        ([(0.0, 22.0)], 22.0, 19.0),
        ([(0.0, 22.0), (0.0, 23.0)], 23.0, 22.0),
    ],
    ids=[
        "maximum",
        "default",
        "default_reported_again_late",
        "a_late_echo",
        "a_late_echo_reported_last",
        "a_turn_before_a_late_echo",
    ],
)
async def test_a_held_wake_up_report_hides_a_turn_but_no_echo(
    hass, reports, superseded, target
):
    """A turn during a cycle holds against a wake-up report or an echo after it.

    A setpoint the head held before a confirmed write is no turn, also when
    the cycle ends after the time such a report is expected in.
    """
    bt, (waking, other) = await _start_with_window(hass, WAKING_PAIR)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock), patch(WRITE_BUDGET, 0.0):
        await _reopen_after_window(hass, bt, [waking, other])
        trv = bt.real_trvs[waking.entity_id]
        async with holding_next_write(other, "async_set_temperature") as held:
            command = hass.async_create_task(_command(hass, temperature=19.0))
            await held.wait_reached(hass)
            assert await poll_until(hass, lambda: trv.target_temperature_received)
            if superseded is not None:
                trv.superseded_setpoints.append(
                    SupersededSetpoint(superseded, clock() + 10.0)
                )
            for elapsed, setpoint in reports:
                clock.ahead_by += elapsed
                _operate(waking, temperature=setpoint)
                await poll_until(hass, lambda: not bt._owned_tasks, timeout_seconds=0.5)
            assert trv.unread_report is not None
            assert bt.ignore_states, "the reports have to land inside the cycle"
            clock.ahead_by += 11.0
            held.release()
            await command
        woke_with = reports[-1][1]
        assert await wait_for(
            hass, lambda: waking.native_target_temperature != woke_with
        )
        await _handled(hass, bt)
        await _settle(hass, bt)
    assert trv.held_echo is None
    assert bt.heat_target_temperature == pytest.approx(target)
    assert waking.native_target_temperature != pytest.approx(woke_with)


@pytest.mark.usefixtures("switchbot_heads")
async def test_a_fine_step_head_may_report_the_default_a_little_off(hass):
    """The default reported again as 26.1 °C is still the one the head woke with."""
    bt, (fake_trv,) = await _start_with_window(
        hass,
        replace(
            WAKING_HEAD,
            target_temperature_step=0.1,
            configured_target_temperature_step="0.1",
        ),
    )
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [fake_trv])
        _operate(fake_trv, temperature=SWITCHBOT_WAKE_UP_SETPOINT)
        await _handled(hass, bt)
        clock.ahead_by += SWITCHBOT_WAKE_UP_SECONDS
        with patch(WRITE_BUDGET, 0.0):
            _operate(fake_trv, temperature=SWITCHBOT_WAKE_UP_SETPOINT + 0.1)
            await _handled(hass, bt)
            assert await wait_for(
                hass, lambda: (fake_trv.native_target_temperature or 0.0) < 26.0
            )
            await _settle(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(18.0)


async def test_the_wake_up_window_starts_when_the_mode_call_returns(hass):
    """A slow mode call does not use up the time the head has to wake."""
    bt, (fake_trv,) = await _start_with_window(hass, WAKING_HEAD)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [fake_trv], call_seconds=25.0, clock=clock)
        clock.ahead_by += 15.0
        _operate(fake_trv, temperature=WAKE_UP_MAXIMUM)
        await _handled(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(18.0)


async def test_the_wake_up_window_starts_when_a_slow_head_shows_the_switch(hass):
    """A sleeping head that switches on late still wakes up from then."""
    bt, (fake_trv,) = await _start_with_window(hass, WAKING_HEAD)
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock), patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=18.0)
        await _settle(hass, bt)
        hass.states.async_set(WINDOW_ID, "on")
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.OFF)
        await _settle(hass, bt)
        with patch(CONFIRM_TIMEOUT, 10**9):
            async with deferring_next_write(fake_trv, "async_set_hvac_mode") as write:
                hass.states.async_set(WINDOW_ID, "off")
                assert await poll_until(hass, lambda: write.apply is not None)
                assert await poll_until(hass, lambda: not bt.ignore_states)
                clock.ahead_by += 25.0
                await write.land()
                await _handled(hass, bt)
                await _settle(hass, bt)
        clock.ahead_by += 21.0
        _operate(fake_trv, temperature=WAKE_UP_MAXIMUM)
        await _handled(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(18.0)


async def test_a_mode_correction_starts_no_wake_up_window(hass):
    """Only a switch from off wakes a head, not a write from another mode."""
    bt, (fake_trv,) = await _start_with_window(
        hass,
        replace(WAKING_HEAD, hvac_modes=(HVACMode.HEAT, HVACMode.AUTO, HVACMode.OFF)),
    )
    clock = _ShiftedClock(bt)
    with patch.object(bt.clock, "monotonic", clock):
        await _reopen_after_window(hass, bt, [fake_trv])
        clock.ahead_by += 5000.0
        with patch(WRITE_BUDGET, 0.0):
            _operate(fake_trv, hvac_mode=HVACMode.AUTO)
            await _handled(hass, bt)
            await _command(hass, temperature=19.0)
            assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.HEAT)
            await _settle(hass, bt)
            _operate(fake_trv, temperature=WAKE_UP_MAXIMUM)
            await _handled(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(WAKE_UP_MAXIMUM)


@pytest.mark.usefixtures("switchbot_heads")
@pytest.mark.parametrize("woke_with", [WAKE_UP_MAXIMUM, SWITCHBOT_WAKE_UP_SETPOINT])
async def test_a_wake_up_setpoint_is_known_on_a_fahrenheit_system(hass, woke_with):
    """The head publishes its maximum and 26 °C in whole degrees Fahrenheit.

    The bound writes keep to lies inward of the published maximum.
    """
    bt, (fake_trv,) = await _start_with_window(
        hass, replace(WAKING_HEAD, system_unit=UnitOfTemperature.FAHRENHEIT)
    )
    assert bt.real_trvs[fake_trv.entity_id].max_temp < WAKE_UP_MAXIMUM - 0.1
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=64.0)
        await _settle(hass, bt)
        held = bt.heat_target_temperature
        hass.states.async_set(WINDOW_ID, "on")
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.OFF)
        await _settle(hass, bt)
        hass.states.async_set(WINDOW_ID, "off")
        assert await wait_for(hass, lambda: fake_trv.hvac_mode == HVACMode.HEAT)
        await _settle(hass, bt)
        _operate(fake_trv, temperature=woke_with)
        await _handled(hass, bt)
        await _settle(hass, bt)
    assert bt.heat_target_temperature == pytest.approx(held)


async def test_an_optimistic_write_followed_by_a_stale_report_is_not_adopted(hass):
    """A delayed stale setpoint arriving right after an optimistic write is ignored.

    Better Thermostat lowers a room whose TRV still sits warm, writing a
    calibrated setpoint. The optimistic state briefly shows that new value,
    then a delayed packet carries the old setpoint during the settle pause
    before the device finally confirms the new setpoint.
    """
    bt, (fake_trv,) = await _start(hass, GENERIC_HEAT_TRV, room=17.5)
    with patch(WRITE_BUDGET, 0.0):
        await _command(hass, temperature=19.5)
        await _settle(hass, bt)

    old_setpoint = fake_trv.native_target_temperature
    assert old_setpoint is not None
    new_setpoint: float | None = None
    injected_stale = False
    confirmed_late = False
    real_sleep = asyncio.sleep
    set_temperature_orig = fake_trv.async_set_temperature

    async def capture_written(**kwargs) -> None:
        nonlocal new_setpoint
        if "temperature" in kwargs and isinstance(kwargs["temperature"], float | int):
            new_setpoint = float(kwargs["temperature"])
        await set_temperature_orig(**kwargs)

    async def scaled_sleep(delay: float, result=None):
        nonlocal injected_stale, confirmed_late
        if not delay or delay <= 0:
            await real_sleep(0)
            return result
        if delay >= controlling.WRITE_CONFIRM_SETTLE_SECONDS:
            ticks = 6
        elif delay == controlling.TRV_STATE_SETTLE_S:
            ticks = 3
        elif delay >= 2:
            ticks = 2
        else:
            ticks = 1
        for tick in range(ticks):
            await real_sleep(0.005)
            if (
                delay == controlling.TRV_STATE_SETTLE_S
                and tick == 0
                and not injected_stale
            ):
                injected_stale = True
                _operate(fake_trv, temperature=old_setpoint)
            if injected_stale and not confirmed_late and new_setpoint is not None:
                if (
                    fake_trv.native_target_temperature == old_setpoint
                    and not bt.ignore_states
                ):
                    confirmed_late = True
                    _operate(fake_trv, temperature=new_setpoint)
        return result

    async def polled_wait(_hass, _entity_ids, until, **_kwargs) -> bool:
        # The device's script runs on the pauses it is given; a watchdog
        # wait is one second of them and reports a change, a settle window
        # runs its length and passes without one.
        if isinstance(until, float | int):
            await scaled_sleep(until)
            return False
        await scaled_sleep(1)
        return True

    with (
        patch(WRITE_BUDGET, 0.0),
        patch(CONFIRM_TIMEOUT, 10**9),
        patch.object(fake_trv, "async_set_temperature", capture_written),
        patch.object(controlling.asyncio, "sleep", scaled_sleep),
        patch.object(
            controlling,
            "wait_for_ha_timer",
            lambda _hass, seconds: scaled_sleep(seconds),
        ),
        patch.object(controlling, "wait_for_change", polled_wait),
    ):
        await _command(hass, temperature=15.0)
        assert await poll_until(
            hass,
            lambda: (
                injected_stale
                and not bt.ignore_states
                and bt.real_trvs[TRV_ID].target_temperature_received
            ),
        )
        await _handled(hass, bt)

    assert injected_stale
    assert bt.heat_target_temperature == pytest.approx(15.0)


async def test_a_user_target_during_a_cycle_supersedes_an_earlier_held_trv_report(hass):
    """A room target set during a cycle discards earlier held TRV reports.

    While one head's write keeps the cycle running, another head reports a
    lower setpoint and then the user sets a new room target in Home Assistant
    before the cycle finishes. The newer room target stands once the cycle ends.
    """
    bt, (turned, held_head) = await _start(hass, TWO_HEADS)
    turned_trv = bt.real_trvs[turned.entity_id]

    with patch(WRITE_BUDGET, 0.0):
        async with holding_next_write(held_head, "async_set_temperature") as held:
            await _command(hass, temperature=21.0)
            await held.wait_reached(hass)
            assert await poll_until(
                hass, lambda: turned_trv.target_temperature_received
            )

            _operate(turned, temperature=16.0)
            assert bt.ignore_states, "the TRV report has to land inside the cycle"
            await _command(hass, temperature=22.0)
            held.release()
            assert await poll_until(hass, lambda: not bt.ignore_states)

        await _handled(hass, bt)
        await _run_reconcile_tick(hass, bt)

    assert bt.heat_target_temperature == pytest.approx(22.0)
