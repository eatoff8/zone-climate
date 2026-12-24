"""Constants for the Zone Climate integration."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "zone_climate"

# --- House-level config keys (config entry data) ---
CONF_MAIN_CLIMATE_ENTITY: Final = "main_climate_entity"
CONF_HYSTERESIS: Final = "hysteresis"
CONF_CONTROL_MODE: Final = "control_mode"
CONF_PREFERRED_MODE: Final = "preferred_mode"
CONF_MODE_MEMORY: Final = "mode_memory"
CONF_MODE_PREFERENCE_HELPER: Final = "mode_preference_helper"
CONF_HOUSE_EMPTY_GROUP: Final = "house_empty_group"
CONF_SETBACK_TEMPERATURE: Final = "setback_temperature"
CONF_WINDOW_GUARD_SENSOR: Final = "window_guard_sensor"

# --- Zone subentry keys (subentry data) ---
SUBENTRY_TYPE_ZONE: Final = "zone"
CONF_ZONE_NAME: Final = "name"
CONF_TEMPERATURE_SENSOR: Final = "temperature_sensor"
CONF_DAMPER_COVER: Final = "damper_cover"
CONF_MAX_DAMPER: Final = "max_damper"
CONF_MIN_DAMPER: Final = "min_damper"
CONF_ZONE_HYSTERESIS: Final = "hysteresis"
CONF_ZONE_ENABLED: Final = "enabled"
CONF_ZONE_SETPOINT: Final = "setpoint"
CONF_SCHEDULE_SENSOR: Final = "schedule_sensor"
CONF_SCHEDULE_SETPOINT: Final = "schedule_setpoint"
CONF_WINDOW_SENSOR: Final = "window_sensor"

# --- Defaults ---
DEFAULT_HYSTERESIS: Final = 0.5
DEFAULT_PREFERRED_MODE: Final = "cool"
DEFAULT_MAX_DAMPER: Final = 100
DEFAULT_MIN_DAMPER: Final = 20
DEFAULT_SETPOINT: Final = 21.0
DEFAULT_MODE_PREFERENCE_HELPER: Final = "input_select.ac_mode_preference"

# --- Master control mode (house-level kill switch / manual remote) ---
# auto   = full automatic control (v1.0.x behaviour, unchanged)
# manual = no automatic control; zone climate cards act as manual remotes
# off    = fully inert; zero writes of any kind, no auto-recovery
CONTROL_MODE_AUTO: Final = "auto"
CONTROL_MODE_MANUAL: Final = "manual"
CONTROL_MODE_OFF: Final = "off"
CONTROL_MODES: Final = (CONTROL_MODE_AUTO, CONTROL_MODE_MANUAL, CONTROL_MODE_OFF)
# Existing installs upgrade to `auto` so behaviour is preserved exactly.
DEFAULT_CONTROL_MODE: Final = CONTROL_MODE_AUTO

# Climate entity temperature bounds (virtual zone setpoints).
# Step is 0.5 (not the AC hardware's 1) so half-degree setpoints such as the
# existing 18.5 survive cutover unchanged; the zone setpoint is virtual — this
# integration never writes climate.ac's own temperature.
MIN_TEMP: Final = 16.0
MAX_TEMP: Final = 32.0
TEMP_STEP: Final = 0.5

# --- Control-loop tuning ---
EVAL_DEBOUNCE_SECONDS: Final = 2.0  # coalesce bursty state changes
POLL_SECONDS: Final = 90  # polling safety net
COVER_RECOMMAND_SECONDS: Final = 45.0  # don't re-command the same target while it travels

# Demand states
DEMAND_OFF: Final = "off"
DEMAND_COOL: Final = "cool"
DEMAND_HEAT: Final = "heat"
DEMAND_IDLE: Final = "idle"

# Persistent-storage version/key suffix
STORAGE_VERSION: Final = 1
