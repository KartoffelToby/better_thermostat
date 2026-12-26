"""Device binding for Better Thermostat.

Links a Better Thermostat device to the TRV device it controls in the Home
Assistant device registry. The link is single-valued, so a BT instance
carries it only while it manages exactly one TRV; for several TRVs the
thermostat's ``device_info`` clears it.
"""

from __future__ import annotations

import logging

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er

from . import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_bind_trv_device(
    hass: HomeAssistant, bt_unique_id: str, trv_entity_id: str, bt_entry_id: str
) -> bool:
    """Bind a BT instance to a TRV device in the HA device registry.

    Sets ``via_device_id`` on the BT device to point to the TRV device. On the
    HA device info page for the BT instance this renders as "via: <TRV name>",
    and the TRV device page lists the BT instance under "Connected devices".

    Parameters
    ----------
    hass : HomeAssistant
        Home Assistant instance holding the entity and device registries the
        link is resolved and written through.
    bt_unique_id : str
        Unique id of the BT instance; it names the device registry entry the
        link is written on, which this call creates when it is the first
        write to reach it.
    trv_entity_id : str
        Entity ID of the single TRV the instance manages. The device that
        entity belongs to is the one the link points at.
    bt_entry_id : str
        Config entry id the BT device is registered under.

    Returns
    -------
    bool
        True once the link went out, False when the TRV is not in the entity
        registry yet, its device is not registered, or that device is the BT
        device itself.
    """
    er_reg = er.async_get(hass)
    dr_reg = dr.async_get(hass)

    trv_reg_entry = er_reg.async_get(trv_entity_id)
    if trv_reg_entry is None or trv_reg_entry.device_id is None:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s not yet in entity registry; skipping device binding",
            bt_unique_id,
            trv_entity_id,
        )
        return False

    # Only a real device can be a via device: the registry rejects a child
    # device, and a composite id stands for a set of devices rather than one.
    # A TRV on either takes the same branch as a TRV with no device at all.
    trv_device = dr_reg.async_get(
        trv_reg_entry.device_id,
        include_child_devices=False,
        include_composite_devices=False,
    )
    if trv_device is None:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s has no device that can carry the link; skipping",
            bt_unique_id,
            trv_entity_id,
        )
        return False

    # The registry refuses a device as its own via device, which is what a TRV
    # entity sitting on this very BT device would ask for.
    if (DOMAIN, bt_unique_id) in trv_device.identifiers:
        _LOGGER.debug(
            "better_thermostat %s: TRV %s belongs to this BT device; skipping",
            bt_unique_id,
            trv_entity_id,
        )
        return False

    dr_reg.async_get_or_create(
        config_entry_id=bt_entry_id,
        identifiers={(DOMAIN, bt_unique_id)},
        via_device_id=trv_device.id,
    )

    _LOGGER.debug(
        "better_thermostat %s: bound to TRV device %s (%s)",
        bt_unique_id,
        trv_entity_id,
        trv_device.name_by_user or trv_device.name,
    )
    return True
