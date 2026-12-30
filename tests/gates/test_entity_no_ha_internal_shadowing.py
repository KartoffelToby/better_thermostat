"""Guard: Better Thermostat entities do not shadow Home Assistant internals.

Home Assistant's ``Entity`` classes define internal properties and cached
properties such as ``_name_translation_key`` and ``_device_class_name``.
Defining a plain class attribute under the same name shadows that descriptor
and breaks entity naming or registration.
"""

from __future__ import annotations

import inspect

from homeassistant.helpers.entity import Entity

from custom_components.better_thermostat import (
    binary_sensor,
    climate,
    number,
    sensor,
    switch,
)

_PLATFORM_MODULES = (climate, sensor, binary_sensor, switch, number)


def _is_descriptor_property(value: object) -> bool:
    """Return whether ``value`` is a ``property`` or ``cached_property``."""
    return isinstance(value, property) or type(value).__name__ == "cached_property"


def test_entity_subclasses_do_not_shadow_ha_properties() -> None:
    """Subclass attributes match descriptor kind on Home Assistant bases."""
    offenders: list[str] = []
    for module in _PLATFORM_MODULES:
        for _, cls in inspect.getmembers(module, inspect.isclass):
            if not issubclass(cls, Entity) or cls.__module__ != module.__name__:
                continue
            for attr_name, sub_val in cls.__dict__.items():
                if attr_name.startswith("__") or attr_name.startswith("_attr_"):
                    continue
                for base in cls.__mro__[1:]:
                    if (
                        base.__module__.startswith("homeassistant.")
                        and attr_name in base.__dict__
                    ):
                        base_val = base.__dict__[attr_name]
                        if _is_descriptor_property(base_val) != _is_descriptor_property(
                            sub_val
                        ):
                            offenders.append(
                                f"{module.__name__}.{cls.__name__}.{attr_name} "
                                f"({type(sub_val).__name__}) shadows "
                                f"{base.__name__}.{attr_name} "
                                f"({type(base_val).__name__}): overwriting a Home "
                                f"Assistant Entity property breaks entity behavior "
                                f"such as translated names and entity IDs. Rename "
                                f"the subclass attribute so it does not collide "
                                f"with {base.__name__}.{attr_name}."
                            )
                        break

    assert offenders == [], "\n".join(offenders)
