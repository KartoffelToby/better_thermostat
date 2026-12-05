"""Pure tests for the decision kernel — snapshot in, desired out, no HA."""

from datetime import timedelta

from custom_components.better_thermostat.core.decide import KernelState, decide
from custom_components.better_thermostat.core.desired import (
    SUPPRESSION_BLOCKS,
    HeatingBlock,
    Suppression,
)
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.core.fsm.lifecycle import (
    LifecyclePhase,
    LifecycleState,
)
from custom_components.better_thermostat.core.fsm.mode import ModeState
from custom_components.better_thermostat.core.fsm.window import WindowPhase, WindowState
from custom_components.better_thermostat.core.snapshot import (
    HvacMode,
    Preset,
    TrvReported,
)
from tests.factories import make_snapshot, make_state


class TestHeatingBlock:
    """The block a decision names is a closed list with fixed words."""

    def test_every_suppression_names_the_block_of_its_own_word(self):
        """Each suppression stands for exactly one block, spelled the same."""
        assert dict(SUPPRESSION_BLOCKS) == {
            Suppression.WINDOW: HeatingBlock.WINDOW,
            Suppression.DOOR: HeatingBlock.DOOR,
            Suppression.NO_CALL_FOR_HEAT: HeatingBlock.NO_CALL_FOR_HEAT,
        }
        assert all(
            block.value == suppression.value
            for suppression, block in SUPPRESSION_BLOCKS.items()
        )

    def test_the_block_words_are_the_published_contract(self):
        """Automations compare against these words; renaming one breaks them."""
        assert [block.value for block in HeatingBlock] == [
            "devices_released",
            "startup",
            "valve_maintenance",
            "hvac_off",
            "window",
            "door",
            "no_call_for_heat",
        ]

    def test_the_heating_rung_names_no_block(self):
        """A room that is heated towards its target is blocked by nothing."""
        desired, _ = decide(make_snapshot(), make_state())
        assert desired.trvs
        assert desired.heating_blocked_by is None


class TestLifecycleGate:
    """While startup runs, the kernel commands nothing."""

    def test_startup_produces_no_intent(self):
        """During startup (INITIALISING region) no TRV is addressed."""
        desired, _ = decide(make_snapshot(), make_state(lifecycle=LifecycleState()))
        assert dict(desired.trvs) == {}

    def test_startup_gate_beats_off_mode(self):
        """The lifecycle gate sits above the mode tier."""
        desired, _ = decide(
            make_snapshot(),
            make_state(
                lifecycle=LifecycleState(), mode=ModeState(hvac_mode=HvacMode.OFF)
            ),
        )
        assert dict(desired.trvs) == {}

    def test_starting_promotes_to_running_after_grace(self):
        """decide() ticks the lifecycle region without a dedicated caller.

        STARTING becomes RUNNING once the grace window has passed.
        """
        snapshot = make_snapshot()
        state = make_state(
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=snapshot.now - timedelta(seconds=1),
            )
        )
        _, state_after = decide(snapshot, state)
        assert state_after.lifecycle.phase == LifecyclePhase.RUNNING

    def test_starting_stays_within_grace(self):
        """STARTING holds while the grace deadline is in the future."""
        snapshot = make_snapshot()
        state = make_state(
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=snapshot.now + timedelta(minutes=5),
            )
        )
        _, state_after = decide(snapshot, state)
        assert state_after.lifecycle.phase == LifecyclePhase.STARTING


class TestReleasedDevices:
    """While the devices are released, the kernel commands nothing."""

    def test_the_regions_keep_tracking_while_the_devices_are_released(self):
        """The cycle after the release decides on what holds by then.

        Lifecycle and reachability advance on a released cycle as on any
        other, so taking the devices back does not start from regions that
        stood still for the length of the release.
        """
        snapshot = make_snapshot(
            devices_released=True,
            trvs={"climate.t": TrvReported(entity_id="climate.t", available=False)},
        )
        state = make_state(
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=snapshot.now - timedelta(seconds=1),
            )
        )
        desired, state_after = decide(snapshot, state)
        assert desired.devices_released is True
        assert dict(desired.trvs) == {}
        assert state_after.lifecycle.phase == LifecyclePhase.RUNNING
        assert state_after.reachability["climate.t"].online is False


class TestReleasedTrv:
    """A TRV the user released on its own receives no intent."""

    def test_a_released_trv_is_not_addressed_even_under_boost(self):
        """Under boost an unreachable TRV is commanded, a released one is not."""
        snapshot = make_snapshot(
            preset_mode=Preset.BOOST,
            room_temperature=18.0,
            trvs={
                "climate.by_hand": TrvReported(
                    entity_id="climate.by_hand", released=True
                ),
                "climate.away": TrvReported(entity_id="climate.away", available=False),
            },
        )
        desired, _ = decide(snapshot, make_state())
        assert set(desired.trvs) == {"climate.away"}
        assert desired.heating_blocked_by is None

    def test_every_trv_released_holds_above_the_gate_and_keeps_tracking(self):
        """With every TRV released the room is blocked as a released room is.

        The cooler is no TRV, so the decision does not release it, and the
        regions advance as on any cycle.
        """
        snapshot = make_snapshot(
            trvs={
                "climate.a": TrvReported(entity_id="climate.a", released=True),
                "climate.b": TrvReported(
                    entity_id="climate.b", available=False, released=True
                ),
            }
        )
        state = make_state(
            lifecycle=LifecycleState(
                phase=LifecyclePhase.STARTING,
                grace_until=snapshot.now - timedelta(seconds=1),
            )
        )
        desired, state_after = decide(snapshot, state)
        assert dict(desired.trvs) == {}
        assert desired.devices_released is False
        assert desired.heating_blocked_by is HeatingBlock.DEVICES_RELEASED
        assert desired.call_for_heat is snapshot.call_for_heat
        assert state_after.lifecycle.phase == LifecyclePhase.RUNNING
        assert state_after.reachability["climate.b"].online is False

    def test_a_room_without_trvs_is_not_released(self):
        """No TRV is not every TRV released: the heating rung names no block."""
        desired, _ = decide(make_snapshot(trvs={}), make_state())
        assert desired.heating_blocked_by is None


class TestModeOff:
    """OFF mode turns every TRV off."""

    def test_off_turns_all_trvs_off(self):
        """Both TRVs receive an OFF intent."""
        desired, _ = decide(
            make_snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.OFF))
        )
        assert set(desired.trvs) == {"climate.trv1", "climate.trv2"}
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_off_clears_call_for_heat(self):
        """OFF mode never calls for heat."""
        desired, _ = decide(
            make_snapshot(call_for_heat=True),
            make_state(mode=ModeState(hvac_mode=HvacMode.OFF)),
        )
        assert desired.call_for_heat is False

    def test_off_does_not_command_setpoints(self):
        """OFF intent carries no setpoint; translation is the shell's job."""
        desired, _ = decide(
            make_snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.OFF))
        )
        assert all(t.setpoint is None for t in desired.trvs.values())


class TestWindowOpen:
    """An open window suppresses heating without changing the mode."""

    def test_window_open_turns_all_trvs_off(self):
        """Both TRVs receive an OFF intent while the window is open."""
        desired, _ = decide(
            make_snapshot(), make_state(window=WindowState(phase=WindowPhase.OPEN))
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_window_open_keeps_call_for_heat(self):
        """The room may still want heat; only the command is suppressed."""
        desired, _ = decide(
            make_snapshot(call_for_heat=True),
            make_state(window=WindowState(phase=WindowPhase.OPEN)),
        )
        assert desired.call_for_heat is True

    def test_mode_off_wins_over_window(self):
        """OFF mode (call_for_heat False) has precedence over the window tier."""
        desired, _ = decide(
            make_snapshot(),
            make_state(
                mode=ModeState(hvac_mode=HvacMode.OFF),
                window=WindowState(phase=WindowPhase.OPEN),
            ),
        )
        assert desired.call_for_heat is False


class TestDoorOpen:
    """An open door suppresses heating just like an open window."""

    def test_door_open_turns_all_trvs_off(self):
        """Both TRVs receive an OFF intent while the door is open."""
        desired, _ = decide(
            make_snapshot(), make_state(door=WindowState(phase=WindowPhase.OPEN))
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_door_open_is_marked_as_door_suppression(self):
        """An open door is annunciated with the DOOR suppression reason."""
        desired, _ = decide(
            make_snapshot(), make_state(door=WindowState(phase=WindowPhase.OPEN))
        )
        assert all(t.suppression == Suppression.DOOR for t in desired.trvs.values())

    def test_window_reason_wins_when_both_open(self):
        """With window and door both open the window reason is reported."""
        desired, _ = decide(
            make_snapshot(),
            make_state(
                window=WindowState(phase=WindowPhase.OPEN),
                door=WindowState(phase=WindowPhase.OPEN),
            ),
        )
        assert all(t.suppression == Suppression.WINDOW for t in desired.trvs.values())


class TestPurity:
    """decide() is a pure function of its inputs."""

    def test_decide_does_not_mutate_the_input_state(self):
        """The pre-decide state stays pristine; the result is a new object.

        The flight recorder relies on this: it records the input state
        after the decision and must see the state before it.
        """
        state = make_state()
        snapshot = make_snapshot()
        _, new_state = decide(snapshot, state)
        assert state.reachability == {}
        assert new_state is not state
        assert set(new_state.reachability) == {"climate.trv1", "climate.trv2"}

    def test_same_inputs_same_output(self):
        """Two identical calls produce equal DesiredStates."""
        a, _ = decide(
            make_snapshot(), make_state(window=WindowState(phase=WindowPhase.OPEN))
        )
        b, _ = decide(
            make_snapshot(), make_state(window=WindowState(phase=WindowPhase.OPEN))
        )
        assert a == b

    def test_state_is_returned(self):
        """A successor state carrying the input regions is handed back."""
        state = make_state()
        _, state_out = decide(make_snapshot(), state)
        assert isinstance(state_out, KernelState)
        assert state_out is not state
        assert state_out.mode is state.mode
        assert state_out.window is state.window

    def test_default_result_is_the_heating_branch(self):
        """With no upper tier firing, the kernel asks the TRVs to heat."""
        desired, _ = decide(make_snapshot(), make_state())
        assert desired.call_for_heat is True
        assert all(t.hvac_mode == HvacMode.HEAT for t in desired.trvs.values())


class TestMaintenancePreempt:
    """Valve maintenance pre-empts control entirely."""

    def _running_maintenance(self):
        from custom_components.better_thermostat.core.fsm.maintenance import (
            DUE_AT_FIRST_TICK,
            MaintenanceRunning,
        )

        return MaintenanceRunning(running_since=900.0, next_due=DUE_AT_FIRST_TICK)

    def test_maintenance_produces_no_intent(self):
        """During maintenance no TRV is addressed."""
        desired, _ = decide(
            make_snapshot(), make_state(maintenance=self._running_maintenance())
        )
        assert dict(desired.trvs) == {}

    def test_maintenance_beats_off_mode(self):
        """Even OFF mode is not commanded while maintenance owns the valves."""
        desired, _ = decide(
            make_snapshot(),
            make_state(
                maintenance=self._running_maintenance(),
                mode=ModeState(hvac_mode=HvacMode.OFF),
            ),
        )
        assert dict(desired.trvs) == {}


class TestReachability:
    """Unreachable TRVs receive no intent."""

    def _snapshot(self, **overrides):
        return make_snapshot(
            trvs={
                "climate.up": TrvReported(entity_id="climate.up", available=True),
                "climate.down": TrvReported(entity_id="climate.down", available=False),
            },
            **overrides,
        )

    def test_offline_trv_is_skipped_in_off_mode(self):
        """Only the reachable TRV is addressed when the mode is OFF."""
        desired, _ = decide(
            self._snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.OFF))
        )
        assert set(desired.trvs) == {"climate.up"}

    def test_offline_trv_is_skipped_on_open_window(self):
        """Only the reachable TRV is addressed while the window is open."""
        desired, _ = decide(
            self._snapshot(), make_state(window=WindowState(phase=WindowPhase.OPEN))
        )
        assert set(desired.trvs) == {"climate.up"}

    def test_boost_keeps_commanding_offline_trvs(self):
        """Active boost heating overrides the reachability skip."""
        desired, _ = decide(
            self._snapshot(
                preset_mode=Preset.BOOST,
                room_temperature=18.0,
                heat_target_temperature=22.0,
            ),
            make_state(window=WindowState(phase=WindowPhase.OPEN)),
        )
        assert set(desired.trvs) == {"climate.up", "climate.down"}

    def test_boost_without_heat_demand_does_not_override(self):
        """Boost at/above target does not force-command offline TRVs."""
        desired, _ = decide(
            self._snapshot(
                preset_mode=Preset.BOOST,
                room_temperature=22.5,
                heat_target_temperature=22.0,
            ),
            make_state(window=WindowState(phase=WindowPhase.OPEN)),
        )
        assert set(desired.trvs) == {"climate.up"}


class TestDegradedIsAnnunciationOnly:
    """Characterization: degraded annunciation does not alter the control law.

    Unavailable optional sensors are annunciated through the
    control-mode region; only the ladder rung (HOLD) has an effect.
    """

    def _degraded_region(self):
        return ControlModeState(unavailable_sensors=("sensor.outdoor",))

    def test_degraded_changes_nothing_in_off_mode(self):
        """The OFF decision is identical with and without degraded."""
        a, _ = decide(
            make_snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.OFF))
        )
        b, _ = decide(
            make_snapshot(),
            make_state(
                mode=ModeState(hvac_mode=HvacMode.OFF),
                control_mode=self._degraded_region(),
            ),
        )
        assert a == b

    def test_degraded_changes_nothing_in_heating_branch(self):
        """The default decision is identical with and without degraded."""
        a, _ = decide(make_snapshot(), make_state())
        b, _ = decide(make_snapshot(), make_state(control_mode=self._degraded_region()))
        assert a == b


class TestCallForHeat:
    """Without heat demand every addressed TRV is turned off."""

    def test_no_call_for_heat_turns_trvs_off(self):
        """call_for_heat False yields OFF intents."""
        desired, _ = decide(make_snapshot(call_for_heat=False), make_state())
        assert desired.call_for_heat is False
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_window_tier_wins_over_call_for_heat(self):
        """An open window decides before the call-for-heat tier."""
        desired, _ = decide(
            make_snapshot(call_for_heat=False),
            make_state(window=WindowState(phase=WindowPhase.OPEN)),
        )
        # Window tier reports the room's heat demand unchanged.
        assert desired.call_for_heat is False
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())


class TestHeatingBranch:
    """With heat demand the addressed TRVs are asked to heat to the target."""

    def test_heating_intent_carries_mode_and_target(self):
        """Each reachable TRV heats towards the room target."""
        desired, _ = decide(make_snapshot(), make_state())
        assert desired.call_for_heat is True
        assert set(desired.trvs) == {"climate.trv1", "climate.trv2"}
        for trv in desired.trvs.values():
            assert trv.hvac_mode == HvacMode.HEAT
            assert trv.setpoint == 21.0

    def test_heating_skips_unreachable_trvs(self):
        """Unreachable TRVs get no heating intent."""
        desired, _ = decide(
            make_snapshot(
                trvs={
                    "climate.up": TrvReported(entity_id="climate.up", available=True),
                    "climate.down": TrvReported(
                        entity_id="climate.down", available=False
                    ),
                }
            ),
            make_state(),
        )
        assert set(desired.trvs) == {"climate.up"}

    def test_heat_cool_mode_is_passed_through(self):
        """HEAT_COOL intent reaches the TRVs unchanged."""
        desired, _ = decide(
            make_snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.HEAT_COOL))
        )
        assert all(t.hvac_mode == HvacMode.HEAT_COOL for t in desired.trvs.values())


class TestSuppression:
    """OFF intents carry why they are OFF.

    The shell needs the distinction to pick between a literal OFF
    (suppression) and the device-specific remap of the BT mode; it must
    not re-derive it from the kernel's regions.
    """

    def test_window_off_is_marked_as_suppression(self):
        """An open window suppresses heating."""
        desired, _ = decide(
            make_snapshot(), make_state(window=WindowState(phase=WindowPhase.OPEN))
        )
        assert all(t.suppression == Suppression.WINDOW for t in desired.trvs.values())

    def test_no_heat_demand_is_marked_as_suppression(self):
        """Missing heat demand suppresses heating."""
        desired, _ = decide(make_snapshot(call_for_heat=False), make_state())
        assert all(
            t.suppression == Suppression.NO_CALL_FOR_HEAT for t in desired.trvs.values()
        )

    def test_mode_off_is_not_a_suppression(self):
        """OFF as the selected mode is the mode, not a suppression."""
        desired, _ = decide(
            make_snapshot(), make_state(mode=ModeState(hvac_mode=HvacMode.OFF))
        )
        assert all(t.suppression is None for t in desired.trvs.values())

    def test_heating_carries_no_suppression(self):
        """Heating intents carry no suppression."""
        desired, _ = decide(make_snapshot(), make_state())
        assert all(t.suppression is None for t in desired.trvs.values())


class TestHoldRung:
    """Under HOLD the kernel keeps the mode but adjusts nothing."""

    def test_hold_emits_raw_target_passthrough(self):
        """The heating tier locks the raw user target under HOLD.

        No calibration numbers (valve, offset) — but the setpoint
        carries the last known target so the device stays locked on it
        and a device-side loss heals; the safety hull enforces the
        frost floor.
        """
        desired, _ = decide(
            make_snapshot(),
            make_state(control_mode=ControlModeState(mode=ControlMode.HOLD)),
        )
        assert set(desired.trvs) == {"climate.trv1", "climate.trv2"}
        for trv in desired.trvs.values():
            assert trv.hvac_mode == HvacMode.HEAT
            assert trv.setpoint == 21.0
            assert trv.valve_percent is None
            assert trv.calibration_offset is None

    def test_hold_keeps_mode_suppression(self):
        """The OFF/window tiers stay above the rung."""
        desired, _ = decide(
            make_snapshot(),
            make_state(
                window=WindowState(phase=WindowPhase.OPEN),
                control_mode=ControlModeState(mode=ControlMode.HOLD),
            ),
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_sensor_fallback_keeps_the_setpoint(self):
        """SENSOR_FALLBACK still adjusts — only HOLD pauses the numbers."""
        desired, _ = decide(
            make_snapshot(),
            make_state(control_mode=ControlModeState(mode=ControlMode.SENSOR_FALLBACK)),
        )
        assert all(t.setpoint == 21.0 for t in desired.trvs.values())


class TestRegionIntegration:
    """decide() consumes the FSM regions threaded through KernelState."""

    def test_reachability_regions_are_advanced(self):
        """Each TRV's reachability region is stepped from the snapshot."""
        state = make_state()
        snapshot = make_snapshot(
            trvs={
                "climate.up": TrvReported(entity_id="climate.up", available=True),
                "climate.down": TrvReported(entity_id="climate.down", available=False),
            }
        )
        _, state = decide(snapshot, state)
        assert state.reachability["climate.up"].online is True
        assert state.reachability["climate.down"].online is False
        assert state.reachability["climate.down"].offline_since == 1000.0

    def test_recovered_trv_resets_its_region(self):
        """A TRV reporting available again resets its reachability region."""
        state = make_state()
        offline = make_snapshot(
            trvs={"climate.t": TrvReported(entity_id="climate.t", available=False)}
        )
        _, state = decide(offline, state)
        assert state.reachability["climate.t"].online is False

        online = make_snapshot(
            trvs={"climate.t": TrvReported(entity_id="climate.t", available=True)}
        )
        _, state = decide(online, state)
        assert state.reachability["climate.t"].online is True

    def test_window_region_suppresses_heating(self):
        """An OPEN window region turns the TRVs off."""
        state = make_state(window=WindowState(phase=WindowPhase.OPEN))
        desired, _ = decide(make_snapshot(), state)
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_stale_maintenance_run_stops_blocking(self):
        """The maintenance liveness invariant reaches the kernel gate."""
        from custom_components.better_thermostat.core.fsm.maintenance import (
            DUE_AT_FIRST_TICK,
            MaintenanceRunning,
        )

        running = MaintenanceRunning(
            running_since=-10_000.0, next_due=DUE_AT_FIRST_TICK
        )
        state = make_state(maintenance=running)
        desired, _ = decide(make_snapshot(), state)
        # running_since is 11000 s before now_monotonic=1000 -> stale -> not blocking
        assert desired.trvs != {}

    def test_fresh_maintenance_run_blocks(self):
        """A live RUNNING maintenance region pre-empts control."""
        from custom_components.better_thermostat.core.fsm.maintenance import (
            DUE_AT_FIRST_TICK,
            MaintenanceRunning,
        )

        running = MaintenanceRunning(running_since=900.0, next_due=DUE_AT_FIRST_TICK)
        state = make_state(maintenance=running)
        desired, _ = decide(make_snapshot(), state)
        assert dict(desired.trvs) == {}


class TestOpenContactTemperature:
    """A window or door with an open temperature holds it instead of off."""

    OPEN = WindowState(phase=WindowPhase.OPEN)

    def test_window_holds_its_temperature(self):
        """An open window with a temperature keeps the mode and sets it."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=12.0), make_state(window=self.OPEN)
        )
        assert all(t.hvac_mode == HvacMode.HEAT for t in desired.trvs.values())
        assert all(t.setpoint == 12.0 for t in desired.trvs.values())
        assert all(t.suppression == Suppression.WINDOW for t in desired.trvs.values())

    def test_door_holds_its_temperature(self):
        """An open door with a temperature keeps the mode and sets it."""
        desired, _ = decide(
            make_snapshot(door_open_temperature=15.0), make_state(door=self.OPEN)
        )
        assert all(t.setpoint == 15.0 for t in desired.trvs.values())
        assert all(t.suppression == Suppression.DOOR for t in desired.trvs.values())

    def test_door_temperature_does_not_apply_to_a_window(self):
        """Only the door has a temperature, so an open window still turns off."""
        desired, _ = decide(
            make_snapshot(door_open_temperature=15.0), make_state(window=self.OPEN)
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_contact_without_temperature_turns_off_when_both_open(self):
        """The open contact with no temperature wins and turns the TRVs off."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=12.0),
            make_state(window=self.OPEN, door=self.OPEN),
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_lowest_temperature_wins_when_both_open(self):
        """With both contacts open and set, the lower temperature rules."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=12.0, door_open_temperature=16.0),
            make_state(window=self.OPEN, door=self.OPEN),
        )
        assert all(t.setpoint == 12.0 for t in desired.trvs.values())

    def test_hold_never_exceeds_the_room_target(self):
        """A hold temperature above the room target is capped at the target."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=25.0, heat_target_temperature=10.0),
            make_state(window=self.OPEN),
        )
        assert all(t.setpoint == 10.0 for t in desired.trvs.values())

    def test_no_heat_demand_keeps_the_trvs_off(self):
        """Without a call for heat an open contact does not start heating."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=12.0, call_for_heat=False),
            make_state(window=self.OPEN),
        )
        assert all(t.hvac_mode == HvacMode.OFF for t in desired.trvs.values())

    def test_detection_off_ignores_the_temperature(self):
        """With window detection off the target rules as usual."""
        desired, _ = decide(
            make_snapshot(window_open_temperature=12.0),
            make_state(window=self.OPEN, window_detection=False),
        )
        assert all(t.setpoint == 21.0 for t in desired.trvs.values())
