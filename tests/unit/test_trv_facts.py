"""The detected facts of a TRV are one value a setup rule can read.

A rule picks settings from what the TRV can do, so the facts carry no Home
Assistant object: the flow detects them and hands the value on.
"""

from dataclasses import FrozenInstanceError, fields

import pytest

from custom_components.better_thermostat.utils.trv_facts import TrvFacts

FACT_NAMES = (
    "offset_write",
    "valve_write",
    "valve_only",
    "bound_sensor",
    "external_offset",
    "homematic",
    "offers_off_mode",
    "heats_only_in_auto",
)


def test_the_facts_name_channels_valve_only_bound_sensor_offset_homematic_off_and_auto():
    assert tuple(field.name for field in fields(TrvFacts)) == FACT_NAMES


def test_a_trv_nothing_was_detected_on_has_every_fact_false():
    facts = TrvFacts()

    assert all(getattr(facts, name) is False for name in FACT_NAMES)


def test_detected_facts_stay_as_detected():
    facts = TrvFacts(offset_write=True)

    with pytest.raises(FrozenInstanceError):
        facts.offset_write = False  # type: ignore[misc]
