"""Config flow for Zone Climate: house-level entry + per-zone subentries.

One config entry per house. Zones are config *subentries* (native "Add zone"
UI, scriptable), so a single coordinator in the house entry owns the damper
loop and the mode arbiter. An update listener reloads the entry whenever a
zone subentry or a house option changes (subentry changes do NOT auto-reload,
and ``async_update_reload_and_abort`` refuses to run while update listeners
exist — so zone edits use ``async_update_and_abort`` and let the listener
reload).
"""

from __future__ import annotations

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigSubentry,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector as sel
from homeassistant.util import slugify

from .const import (
    CONF_CONTROL_MODE,
    CONF_DAMPER_COVER,
    CONF_HOUSE_EMPTY_GROUP,
    CONF_HYSTERESIS,
    CONF_MAIN_CLIMATE_ENTITY,
    CONF_MAX_DAMPER,
    CONF_MIN_DAMPER,
    CONF_MODE_MEMORY,
    CONF_MODE_PREFERENCE_HELPER,
    CONF_PREFERRED_MODE,
    CONF_SCHEDULE_SENSOR,
    CONF_SCHEDULE_SETPOINT,
    CONF_SETBACK_TEMPERATURE,
    CONF_TEMPERATURE_SENSOR,
    CONF_WINDOW_GUARD_SENSOR,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ENABLED,
    CONF_ZONE_HYSTERESIS,
    CONF_ZONE_NAME,
    CONF_ZONE_SETPOINT,
    CONTROL_MODES,
    DEFAULT_CONTROL_MODE,
    DEFAULT_HYSTERESIS,
    DEFAULT_MAX_DAMPER,
    DEFAULT_MIN_DAMPER,
    DEFAULT_MODE_PREFERENCE_HELPER,
    DEFAULT_PREFERRED_MODE,
    DEFAULT_SETPOINT,
    DOMAIN,
    MAX_TEMP,
    MIN_TEMP,
    SUBENTRY_TYPE_ZONE,
    TEMP_STEP,
)


def _num(min_: float, max_: float, step: float, unit: str) -> sel.NumberSelector:
    return sel.NumberSelector(
        {"min": min_, "max": max_, "step": step, "mode": "box", "unit_of_measurement": unit}
    )


def house_schema(defaults: dict | None = None) -> vol.Schema:
    """House-level settings (config entry data + options flow)."""
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_MAIN_CLIMATE_ENTITY,
                default=d.get(CONF_MAIN_CLIMATE_ENTITY, "climate.ac"),
            ): sel.EntitySelector({"domain": ["climate"]}),
            vol.Required(
                CONF_HYSTERESIS, default=d.get(CONF_HYSTERESIS, DEFAULT_HYSTERESIS)
            ): _num(0.1, 3.0, 0.1, "°C"),
            vol.Required(
                CONF_CONTROL_MODE,
                default=d.get(CONF_CONTROL_MODE, DEFAULT_CONTROL_MODE),
            ): sel.SelectSelector(
                {"options": list(CONTROL_MODES), "custom_value": False}
            ),
            vol.Required(
                CONF_PREFERRED_MODE,
                default=d.get(CONF_PREFERRED_MODE, DEFAULT_PREFERRED_MODE),
            ): sel.SelectSelector({"options": ["cool", "heat"], "custom_value": False}),
            vol.Required(
                CONF_MODE_MEMORY, default=d.get(CONF_MODE_MEMORY, True)
            ): sel.BooleanSelector(),
            vol.Optional(
                CONF_MODE_PREFERENCE_HELPER,
                default=d.get(CONF_MODE_PREFERENCE_HELPER, DEFAULT_MODE_PREFERENCE_HELPER),
            ): sel.TextSelector(),
            vol.Optional(CONF_HOUSE_EMPTY_GROUP): sel.EntitySelector(
                {"domain": ["group", "binary_sensor", "person", "device_tracker"]}
            ),
            vol.Optional(CONF_SETBACK_TEMPERATURE): _num(MIN_TEMP, MAX_TEMP, TEMP_STEP, "°C"),
            vol.Optional(CONF_WINDOW_GUARD_SENSOR): sel.EntitySelector(
                {"domain": ["binary_sensor"]}
            ),
        }
    )


def zone_schema(defaults: dict | None = None) -> vol.Schema:
    """Per-zone settings (subentry data)."""
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required(CONF_ZONE_NAME, default=d.get(CONF_ZONE_NAME, "")): sel.TextSelector(),
            vol.Required(CONF_TEMPERATURE_SENSOR): sel.EntitySelector({"domain": ["sensor"]}),
            vol.Required(CONF_DAMPER_COVER): sel.EntitySelector({"domain": ["cover"]}),
            vol.Required(
                CONF_MAX_DAMPER, default=d.get(CONF_MAX_DAMPER, DEFAULT_MAX_DAMPER)
            ): _num(0, 100, 5, "%"),
            vol.Required(
                CONF_MIN_DAMPER, default=d.get(CONF_MIN_DAMPER, DEFAULT_MIN_DAMPER)
            ): _num(0, 100, 5, "%"),
            vol.Required(
                CONF_ZONE_SETPOINT, default=d.get(CONF_ZONE_SETPOINT, DEFAULT_SETPOINT)
            ): _num(MIN_TEMP, MAX_TEMP, TEMP_STEP, "°C"),
            vol.Required(CONF_ZONE_ENABLED, default=d.get(CONF_ZONE_ENABLED, True)): sel.BooleanSelector(),
            vol.Optional(CONF_ZONE_HYSTERESIS): _num(0.1, 3.0, 0.1, "°C"),
            # Optional policy layer (off unless configured)
            vol.Optional(CONF_SCHEDULE_SENSOR): sel.EntitySelector(
                {"domain": ["binary_sensor", "schedule"]}
            ),
            vol.Optional(CONF_SCHEDULE_SETPOINT): _num(MIN_TEMP, MAX_TEMP, TEMP_STEP, "°C"),
            vol.Optional(CONF_WINDOW_SENSOR): sel.EntitySelector({"domain": ["binary_sensor"]}),
        }
    )


class ZoneClimateConfigFlow(ConfigFlow, domain=DOMAIN):
    """House-level config flow."""

    VERSION = 1

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TYPE_ZONE: ZoneSubentryFlow}

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return ZoneClimateOptionsFlow()

    async def async_step_user(self, user_input=None):
        errors: dict[str, str] = {}
        if user_input is not None:
            return self.async_create_entry(
                title="Zone Climate",
                data=dict(user_input),
            )
        return self.async_show_form(
            step_id="user", data_schema=house_schema(), errors=errors
        )


class ZoneSubentryFlow(ConfigSubentryFlow):
    """Add / edit a single zone (subentry)."""

    async def async_step_user(self, user_input=None):
        if user_input is not None:
            name = str(user_input[CONF_ZONE_NAME]).strip()
            return self.async_create_entry(
                title=name,
                data=dict(user_input),
                unique_id=slugify(name) or None,
            )
        return self.async_show_form(step_id="user", data_schema=zone_schema())

    async def async_step_reconfigure(self, user_input=None):
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        if user_input is not None:
            name = str(user_input[CONF_ZONE_NAME]).strip()
            # NOTE: async_update_and_abort (not _reload_) — the entry's update
            # listener schedules the reload; _reload_ raises while listeners exist.
            return self.async_update_and_abort(
                entry,
                subentry,
                title=name,
                data=dict(user_input),
            )
        return self.async_show_form(
            step_id="reconfigure", data_schema=zone_schema(dict(subentry.data))
        )


class ZoneClimateOptionsFlow(OptionsFlow):
    """Tune house-level settings (zones are managed as subentries).

    Uses the base ``self.config_entry`` (available in steps, not __init__).
    """

    async def async_step_init(self, user_input=None):
        entry = self.config_entry
        current = {**entry.data, **entry.options}
        if user_input is not None:
            return self.async_create_entry(data=dict(user_input))
        return self.async_show_form(
            step_id="init", data_schema=house_schema(current)
        )
