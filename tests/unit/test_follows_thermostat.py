"""An entity that reads the thermostat is published whenever the values change."""

from unittest.mock import MagicMock, patch

from custom_components.better_thermostat.entity import (
    LEARNED_STATE_SIGNAL,
    FollowsThermostat,
    announce_thermostat_renamed,
    async_track_thermostat_state,
)
from tests.factories import ThermostatStandIn


def _following(entity_id: str | None):
    bt_climate = ThermostatStandIn()
    bt_climate.unique_id = "test_bt"
    bt_climate.entity_id = entity_id
    entity = FollowsThermostat()
    entity._bt_climate = bt_climate
    entity.hass = MagicMock()
    on_remove = MagicMock()
    entity.async_on_remove = on_remove
    with (
        patch(
            "custom_components.better_thermostat.entity.async_track_state_change_event"
        ) as track,
        patch(
            "custom_components.better_thermostat.entity.async_dispatcher_connect"
        ) as connect,
    ):
        entity._follow_thermostat()
    return on_remove, track, connect


def test_the_entity_is_not_polled():
    assert FollowsThermostat().should_poll is False


def test_the_entity_follows_the_thermostat_state_and_its_announcements():
    on_remove, track, connect = _following("climate.bt")

    assert track.call_args.args[1] == ["climate.bt"]
    assert connect.call_args.args[1] == LEARNED_STATE_SIGNAL.format("test_bt")
    assert on_remove.call_count == 2


def test_a_thermostat_without_an_entity_id_still_announces_to_the_entity():
    """Before the thermostat is registered only its announcements can reach it."""
    on_remove, track, connect = _following(None)

    track.assert_not_called()
    assert connect.call_args.args[1] == LEARNED_STATE_SIGNAL.format("test_bt")
    assert on_remove.call_count == 1


async def test_a_subscription_ended_after_a_rename_is_silent(hass, caplog):
    """Ending the subscription ends it under every id the thermostat has had."""
    thermostat = ThermostatStandIn()
    thermostat.unique_id = "test_bt"
    thermostat.entity_id = "climate.old"
    action = MagicMock()
    stop = async_track_thermostat_state(hass, thermostat, action, also=["select.trv"])
    thermostat.entity_id = "climate.new"
    announce_thermostat_renamed(hass, "test_bt")
    hass.states.async_set("climate.new", "heat")
    hass.states.async_set("select.trv", "external")
    await hass.async_block_till_done()
    assert action.call_count == 2

    stop()
    announce_thermostat_renamed(hass, "test_bt")
    for entity_id in ("climate.old", "climate.new", "select.trv"):
        hass.states.async_set(entity_id, "changed")
    await hass.async_block_till_done()

    assert action.call_count == 2
    assert [r for r in caplog.records if r.levelname == "ERROR"] == []
