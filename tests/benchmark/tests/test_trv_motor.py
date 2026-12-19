"""Tests for the motor of a self-regulating TRV."""

from __future__ import annotations

import math

import pytest

from tests.benchmark.adapters.trv_motor import TrvMotor


def test_the_first_drive_starts_where_the_valve_stands():
    motor = TrvMotor(5.0)
    assert motor.position is None
    assert motor.drive(32.0, standing_percent=30.0) == 30.0
    assert motor.position == 30.0


def test_the_motor_moves_only_from_a_deadband_away():
    motor = TrvMotor(5.0)
    motor.drive(30.0, standing_percent=30.0)
    assert motor.drive(34.9) == 30.0
    assert motor.drive(25.1) == 30.0
    assert motor.drive(35.0) == 35.0
    assert motor.drive(31.0) == 35.0


@pytest.mark.parametrize("end", [0.0, 100.0])
def test_the_ends_of_the_stroke_are_driven_at_once(end: float):
    motor = TrvMotor(5.0)
    motor.drive(
        end + (2.0 if end == 0.0 else -2.0),
        standing_percent=end + (2.0 if end == 0.0 else -2.0),
    )
    assert motor.drive(end) == end


def test_a_motor_without_deadband_follows_every_opening():
    motor = TrvMotor(0.0)
    assert [motor.drive(p) for p in (10.0, 10.1, 10.2)] == [10.0, 10.1, 10.2]


def test_export_and_restore_keep_the_position():
    motor = TrvMotor(5.0)
    motor.drive(40.0, standing_percent=40.0)
    other = TrvMotor(5.0)
    other.restore(motor.export_state())
    assert other.position == 40.0
    other.restore(None)
    assert other.position is None


@pytest.mark.parametrize("deadband", [-1.0, math.inf, math.nan])
def test_an_invalid_deadband_is_rejected(deadband: float):
    with pytest.raises(ValueError, match="deadband"):
        TrvMotor(deadband)
