"""Climate platform for Zone Climate.

Creates one ``climate.<zone>`` entity per zone subentry. The entity is a thin
view over the manager's per-zone state (``manager.zones[subentry_id]``): the
manager owns the control loop and pushes ``async_write_ha_state`` refreshes;
the entity forwards ``set_temperature`` / ``set_hvac_mode`` to the manager.
"""

from __future__ import annotations

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature
from homeassistant.components.climate.const import HVACAction, HVACMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .logic import demand_to_action


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    manager = hass.data[DOMAIN][entry.entry_id]
    entities = [
        ZoneClimateEntity(manager, subentry)
        for subentry in entry.subentries.values()
        if subentry.subentry_type == "zone" and subentry.subentry_id in manager.zones
    ]
    async_add_entities(entities)


class ZoneClimateEntity(ClimateEntity):
    """A single zone thermostat. Drives one damper cover toward a setpoint."""

    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT_COOL]
    _attr_min_temp = 16.0
    _attr_max_temp = 32.0
    _attr_target_temp_step = 0.5
    _attr_precision = 1
    _attr_should_poll = False

    def __init__(self, manager, subentry) -> None:
        self._manager = manager
        self._subentry_id = subentry.subentry_id
        self._zone = manager.zones[self._subentry_id]
        self._attr_name = self._zone.name
        self._attr_unique_id = subentry.subentry_id

    # --- views over manager state ---
    @property
    def current_temperature(self) -> float | None:
        return self._zone.current_temperature

    @property
    def temperature(self) -> float | None:
        return self._zone.setpoint

    @property
    def hvac_mode(self) -> HVACMode:
        return HVACMode.OFF if not self._zone.enabled else HVACMode.HEAT_COOL

    @property
    def hvac_action(self) -> HVACAction:
        return HVACAction(demand_to_action(self._zone.demand))

    @property
    def extra_state_attributes(self) -> dict:
        z = self._zone
        return {
            "effective_setpoint": z.effective_setpoint,
            "demand": z.demand,
            "calling_cool": z.calling_cool,
            "calling_heat": z.calling_heat,
            "hysteresis": z.hysteresis_used,
            "target_damper_position": z.target_position,
            "window_open": z.window_open,
            "schedule_active": z.schedule_active,
            "house_empty": z.house_empty,
            "damper_cover": z.cover,
            "temperature_sensor": z.sensor,
        }

    # --- commands -> manager ---
    async def async_set_temperature(self, temperature=None, **kwargs) -> None:
        if temperature is not None:
            await self._manager.async_set_setpoint(self._subentry_id, float(temperature))

    async def async_set_hvac_mode(self, hvac_mode) -> None:
        await self._manager.async_set_enabled(
            self._subentry_id, hvac_mode != HVACMode.OFF
        )

    # --- lifecycle ---
    async def async_added_to_hass(self) -> None:
        self._manager.register_refresh(self._subentry_id, self.async_write_ha_state)

    async def async_will_remove_from_hass(self) -> None:
        self._manager.unregister_refresh(self._subentry_id)
