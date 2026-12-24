"""Select platform for Zone Climate: the house-level master control mode.

One ``select`` entity exposing the Auto/Manual/Off master control mode so it
works on dashboards and with voice ("set the zone climate control mode to
manual"). Changing it calls the manager, which persists the mode to the Store
and applies it immediately — no HA restart and no config-entry reload. The mode
is also settable from the integration's options flow (which routes to the same
manager method), so there is a single source of truth.
"""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONTROL_MODES, DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([ControlModeSelect(manager, entry)])


class ControlModeSelect(SelectEntity):
    """The house-level Auto/Manual/Off master control mode selector."""

    _attr_name = "Control Mode"
    _attr_icon = "mdi:state-machine"
    _attr_options = list(CONTROL_MODES)
    _attr_should_poll = False

    def __init__(self, manager, entry: ConfigEntry) -> None:
        self._manager = manager
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_control_mode"

    @property
    def current_option(self) -> str | None:
        return self._manager.control_mode

    async def async_select_option(self, option: str) -> None:
        if option not in self._attr_options:
            return
        # The manager persists + applies the mode; refresh so this entity shows
        # the new state immediately (it is not part of the zone refresh hooks).
        await self._manager.async_set_control_mode(option)
        self.async_write_ha_state()