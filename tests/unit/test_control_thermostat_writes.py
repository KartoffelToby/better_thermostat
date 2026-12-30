"""Which reports of the control thermostat answer a write of Better Thermostat.

A report that answers a write is no turn at the device. An answer retires the
write it answers and the writes before it, and a write is answered for
``ECHO_MEMORY_SECONDS`` only, so a turn is not mistaken for an answer for
longer than the device can take to give one.
"""

from custom_components.better_thermostat.events.control_thermostat import (
    ECHO_MEMORY_SECONDS,
    ControlThermostatWrites,
)

WINDOW = 0.49


def test_a_report_of_a_written_value_answers_the_write():
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)

    assert writes.settle(21.0, WINDOW, now=101.0)


def test_a_report_of_another_value_answers_no_write():
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)

    assert not writes.settle(22.0, WINDOW, now=101.0)


def test_a_write_is_answered_once():
    """The second report of the value is a turn back to it."""
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)
    writes.settle(21.0, WINDOW, now=101.0)

    assert not writes.settle(21.0, WINDOW, now=102.0)


def test_the_answer_to_a_later_write_retires_the_writes_before_it():
    """The device answers in order, so it has moved past the earlier write."""
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)
    writes.remember(23.0, now=101.0)
    writes.settle(23.0, WINDOW, now=102.0)

    assert not writes.settle(21.0, WINDOW, now=103.0)


def test_the_answer_to_an_earlier_write_keeps_the_later_one():
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)
    writes.remember(23.0, now=101.0)
    writes.settle(21.0, WINDOW, now=102.0)

    assert writes.settle(23.0, WINDOW, now=103.0)


def test_a_value_written_twice_is_answered_twice():
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)
    writes.remember(23.0, now=101.0)
    writes.remember(21.0, now=102.0)

    assert [
        writes.settle(value, WINDOW, now=103.0) for value in (21.0, 23.0, 21.0, 21.0)
    ] == [True, True, True, False]


def test_a_write_is_not_answered_after_the_echo_memory():
    writes = ControlThermostatWrites()
    writes.remember(21.0, now=100.0)

    assert not writes.settle(21.0, WINDOW, now=100.0 + ECHO_MEMORY_SECONDS + 1.0)


def test_every_write_within_the_echo_memory_is_remembered():
    """Many writes in a row do not push out one the device can still answer."""
    writes = ControlThermostatWrites()
    for index in range(12):
        writes.remember(10.0 + index, now=100.0 + index)

    assert writes.settle(10.0, WINDOW, now=113.0)


def test_a_new_write_drops_the_writes_past_the_echo_memory():
    writes = ControlThermostatWrites()
    old = writes.remember(21.0, now=100.0)
    later = 100.0 + ECHO_MEMORY_SECONDS + 1.0
    new = writes.remember(22.0, now=later)

    assert [sent for sent, _ in writes.sent] == [22.0]
    assert not writes.wrote_under(old, now=later)
    assert writes.wrote_under(new, now=later)
