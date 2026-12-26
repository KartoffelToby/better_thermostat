"""The ``trv_entities`` attribute lists the TRVs a thermostat controls.

The device registry holds one via link per device, so a multi-TRV thermostat
names no TRV on its device page. The attribute names all of them instead. It
stays out of the recorder: the list changes only with the configuration.
"""

from custom_components.better_thermostat.climate import BetterThermostat
from tests.factories import make_state_attributes_bt, trv_record


def _extra_state_attributes(bt: BetterThermostat) -> dict[str, object]:
    getter = BetterThermostat.extra_state_attributes.fget
    assert getter is not None
    return getter(bt)


def test_trv_entities_lists_every_controlled_trv_sorted():
    bt = make_state_attributes_bt(
        real_trvs={
            "climate.trv_b": trv_record(entity_id="climate.trv_b"),
            "climate.trv_a": trv_record(entity_id="climate.trv_a"),
        }
    )

    assert _extra_state_attributes(bt)["trv_entities"] == [
        "climate.trv_a",
        "climate.trv_b",
    ]


def test_trv_entities_is_not_recorded():
    assert "trv_entities" in BetterThermostat._unrecorded_attributes
