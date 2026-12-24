"""Zone Climate — per-room ducted-AC control.

Replaces the `multi_zone_ac_hysteresis_control` Jinja automation with a small
event-driven Python controller:

* one ``climate.<zone>`` entity per zone subentry (damper + setpoint thermostat),
* a per-zone damper control loop (open to max when calling, trickle when
  satisfied, closed when disabled / window open),
* a central mode arbiter that is the only writer of the main ``climate.ac``
  mode (fan_only when idle, resume preferred heat/cool on demand, stand down on
  manual off/dry, majority-wins heat/cool conflict resolution + notification).

All decisions live in pure functions in ``logic.py``; this module is the HA
I/O around them.
"""

from __future__ import annotations

import logging
import time
from datetime import timedelta
from typing import Any, Callable

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EVENT_STATE_CHANGED,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import storage
from homeassistant.helpers.event import async_call_later, async_track_time_interval

from .const import (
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
    COVER_RECOMMAND_SECONDS,
    DEFAULT_HYSTERESIS,
    DEFAULT_MAX_DAMPER,
    DEFAULT_MIN_DAMPER,
    DEFAULT_MODE_PREFERENCE_HELPER,
    DEFAULT_PREFERRED_MODE,
    DEFAULT_SETPOINT,
    DEMAND_COOL,
    DEMAND_HEAT,
    DEMAND_IDLE,
    DEMAND_OFF,
    DOMAIN,
    EVAL_DEBOUNCE_SECONDS,
    MAX_TEMP,
    MIN_TEMP,
    POLL_SECONDS,
    STORAGE_VERSION,
    SUBENTRY_TYPE_ZONE,
    TEMP_STEP,
)
from .logic import arbitrate_mode, compute_demand, damper_target, effective_setpoint

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[str] = ["climate"]

CONFLICT_NOTIFICATION_ID = f"{DOMAIN}_conflict"


class ZoneState:
    """Config (from the subentry) + live state (computed by the manager)."""

    def __init__(self, subentry) -> None:
        d = dict(subentry.data)
        self.key: str = subentry.subentry_id
        self.name: str = str(d.get(CONF_ZONE_NAME) or self.key)
        self.sensor: str = d[CONF_TEMPERATURE_SENSOR]
        self.cover: str = d[CONF_DAMPER_COVER]
        self.max_damper: int = int(d.get(CONF_MAX_DAMPER, DEFAULT_MAX_DAMPER))
        self.min_damper: int = int(d.get(CONF_MIN_DAMPER, DEFAULT_MIN_DAMPER))
        self.setpoint_cfg: float = float(d.get(CONF_ZONE_SETPOINT, DEFAULT_SETPOINT))
        self.enabled_cfg: bool = bool(d.get(CONF_ZONE_ENABLED, True))
        self.hysteresis_override: float | None = d.get(CONF_ZONE_HYSTERESIS)
        self.schedule_sensor: str | None = d.get(CONF_SCHEDULE_SENSOR)
        self.schedule_setpoint: float | None = d.get(CONF_SCHEDULE_SETPOINT)
        self.window_sensor: str | None = d.get(CONF_WINDOW_SENSOR)

        # --- live state (overwritten every evaluation) ---
        self.setpoint: float = self.setpoint_cfg
        self.enabled: bool = self.enabled_cfg
        self.current_temperature: float | None = None
        self.demand: str = DEMAND_OFF if not self.enabled else DEMAND_IDLE
        self.calling_cool: bool = False
        self.calling_heat: bool = False
        self.target_position: int = 0
        self.effective_setpoint: float = self.setpoint
        self.hysteresis_used: float = DEFAULT_HYSTERESIS
        self.window_open: bool = False
        self.schedule_active: bool = False
        self.house_empty: bool = False


class ZoneClimateManager:
    """Owns the control loop, damper commands and the mode arbiter."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.zones: dict[str, ZoneState] = {}
        self._refresh_cbs: dict[str, Callable[[], None]] = {}
        self._last_cmd: dict[str, tuple[int, float]] = {}
        self._watched: set[str] = set()
        self._pending_eval: Callable[[], None] | None = None
        self._conflict_notified = False
        self._unsub_bus: Callable[[], None] | None = None
        self._unsub_poll: Callable[[], None] | None = None
        self._store: storage.Store | None = None
        self._preferred_mode_mem: str | None = None
        self._load_house_config()

    # ---- config access (options override data) ----
    def _cfg(self, key: str, default: Any = None) -> Any:
        if key in self.entry.options:
            return self.entry.options[key]
        return self.entry.data.get(key, default)

    def _load_house_config(self) -> None:
        self.main_climate: str = self._cfg(CONF_MAIN_CLIMATE_ENTITY, "climate.ac")
        self.house_hysteresis: float = float(
            self._cfg(CONF_HYSTERESIS, DEFAULT_HYSTERESIS)
        )
        self.preferred_mode_cfg: str = self._cfg(
            CONF_PREFERRED_MODE, DEFAULT_PREFERRED_MODE
        )
        self.mode_memory: bool = bool(self._cfg(CONF_MODE_MEMORY, True))
        self.mode_pref_helper: str | None = self._cfg(
            CONF_MODE_PREFERENCE_HELPER, DEFAULT_MODE_PREFERENCE_HELPER
        )
        self.house_empty_group: str | None = self._cfg(CONF_HOUSE_EMPTY_GROUP)
        setback = self._cfg(CONF_SETBACK_TEMPERATURE)
        self.setback_temperature: float | None = (
            float(setback) if setback is not None else None
        )
        self.house_window_sensor: str | None = self._cfg(CONF_WINDOW_GUARD_SENSOR)

    # ---- setup / shutdown ----
    async def async_setup(self) -> None:
        self.zones = {}
        for subentry in self.entry.subentries.values():
            if subentry.subentry_type == SUBENTRY_TYPE_ZONE:
                zs = ZoneState(subentry)
                self.zones[zs.key] = zs

        self._store = storage.Store(
            self.hass, str(STORAGE_VERSION), f"{DOMAIN}_{self.entry.entry_id}"
        )
        stored = await self._store.async_load() or {}
        for key, zs in self.zones.items():
            rt = (stored.get("zones") or {}).get(key) or {}
            if "setpoint" in rt:
                zs.setpoint = float(rt["setpoint"])
            if "enabled" in rt:
                zs.enabled = bool(rt["enabled"])

        self._rebuild_watched()
        self._unsub_bus = self.hass.bus.async_listen(
            EVENT_STATE_CHANGED, self._async_state_changed
        )
        self._unsub_poll = async_track_time_interval(
            self.hass, self._async_poll, timedelta(seconds=POLL_SECONDS)
        )
        await self._evaluate()

    async def async_shutdown(self) -> None:
        for unsub in (self._unsub_bus, self._unsub_poll, self._pending_eval):
            if unsub is not None:
                unsub()
        self._unsub_bus = self._unsub_poll = self._pending_eval = None
        self._refresh_cbs.clear()

    def _rebuild_watched(self) -> None:
        watched = {self.main_climate}
        for zs in self.zones.values():
            watched.add(zs.sensor)
            watched.add(zs.cover)
            if zs.schedule_sensor:
                watched.add(zs.schedule_sensor)
            if zs.window_sensor:
                watched.add(zs.window_sensor)
        if self.house_empty_group:
            watched.add(self.house_empty_group)
        if self.house_window_sensor:
            watched.add(self.house_window_sensor)
        self._watched = watched

    # ---- event handling ----
    @callback
    def _async_state_changed(self, event: Event) -> None:
        entity_id = event.data.get("entity_id")
        if entity_id == self.main_climate and self.mode_memory:
            new_state = event.data.get("new_state")
            if new_state is not None and new_state.state in ("heat", "cool"):
                self.hass.async_create_task(
                    self._async_remember_mode(new_state.state)
                )
        if entity_id in self._watched:
            self._schedule_eval()

    @callback
    def _schedule_eval(self) -> None:
        if self._pending_eval is not None:
            return  # coalesce the burst; one eval already queued

        async def _run(_now):
            self._pending_eval = None
            await self._evaluate()

        # hass.async_call_later was removed in HA 2026.x — use the helper.
        self._pending_eval = async_call_later(
            self.hass, EVAL_DEBOUNCE_SECONDS, _run
        )

    async def _async_poll(self, now=None) -> None:
        await self._evaluate()

    # ---- state readers ----
    def _read_float(self, entity_id: str) -> float | None:
        st = self.hass.states.get(entity_id)
        if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return None
        try:
            return float(st.state)
        except (TypeError, ValueError):
            return None

    def _is_on(self, entity_id: str) -> bool:
        st = self.hass.states.get(entity_id)
        return st is not None and st.state == "on"

    def _check_house_empty(self) -> bool:
        if not self.house_empty_group:
            return False
        st = self.hass.states.get(self.house_empty_group)
        if st is None:
            return False  # unknown presence -> assume occupied (no setback)
        return st.state in ("off", "not_home")

    def _check_window(self, zs: ZoneState) -> bool:
        if self.house_window_sensor and self._is_on(self.house_window_sensor):
            return True
        return bool(zs.window_sensor and self._is_on(zs.window_sensor))

    # ---- the control loop ----
    async def _evaluate(self) -> None:
        if not self.zones:
            return
        house_empty = self._check_house_empty()
        for zs in self.zones.values():
            zs.house_empty = house_empty
            zs.current_temperature = self._read_float(zs.sensor)
            zs.schedule_active = bool(zs.schedule_sensor and self._is_on(zs.schedule_sensor))
            zs.effective_setpoint = effective_setpoint(
                zs.setpoint,
                zs.schedule_active,
                zs.schedule_setpoint,
                house_empty,
                self.setback_temperature,
            )
            zs.hysteresis_used = (
                zs.hysteresis_override
                if zs.hysteresis_override is not None
                else self.house_hysteresis
            )
            if not zs.enabled:
                zs.calling_cool = zs.calling_heat = False
                zs.demand = DEMAND_OFF
            else:
                cc, ch = compute_demand(
                    zs.current_temperature, zs.effective_setpoint, zs.hysteresis_used
                )
                zs.calling_cool, zs.calling_heat = cc, ch
                zs.demand = DEMAND_COOL if cc else DEMAND_HEAT if ch else DEMAND_IDLE
            zs.window_open = self._check_window(zs)
            zs.target_position = damper_target(
                zs.enabled,
                zs.calling_cool or zs.calling_heat,
                zs.window_open,
                zs.max_damper,
                zs.min_damper,
            )
            await self._command_cover(zs)
            self._refresh(zs.key)
        await self._arbitrate()

    async def _command_cover(self, zs: ZoneState) -> None:
        st = self.hass.states.get(zs.cover)
        if st is None or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            return
        current = st.attributes.get("current_position")
        try:
            current = int(current) if current is not None else None
        except (TypeError, ValueError):
            current = None
        target = zs.target_position
        if current is not None and current == target:
            self._last_cmd.pop(zs.cover, None)  # reached target
            return
        last = self._last_cmd.get(zs.cover)
        now = time.monotonic()
        if last is not None and last[0] == target and (now - last[1]) < COVER_RECOMMAND_SECONDS:
            return  # anti-chatter: still travelling toward the same target
        try:
            await self.hass.services.async_call(
                "cover",
                "set_cover_position",
                {"entity_id": zs.cover, "position": target},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "zone %s: failed to set %s to %s%%: %s", zs.name, zs.cover, target, err
            )
            return
        self._last_cmd[zs.cover] = (target, now)

    # ---- mode arbiter ----
    def _get_preferred_mode(self) -> str:
        if self.mode_pref_helper:
            st = self.hass.states.get(self.mode_pref_helper)
            if st is not None and st.state in ("heat", "cool"):
                return st.state
        if self._preferred_mode_mem in ("heat", "cool"):
            return self._preferred_mode_mem
        return self.preferred_mode_cfg

    async def _async_remember_mode(self, mode: str) -> None:
        if mode not in ("heat", "cool"):
            return
        self._preferred_mode_mem = mode
        if not self.mode_memory or not self.mode_pref_helper:
            return
        st = self.hass.states.get(self.mode_pref_helper)
        if st is None:
            return
        options = st.attributes.get("options") or []
        if mode in options and st.state != mode:
            try:
                await self.hass.services.async_call(
                    "input_select",
                    "select_option",
                    {"entity_id": self.mode_pref_helper, "option": mode},
                    blocking=True,
                )
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("could not update mode-preference helper: %s", err)

    async def _arbitrate(self) -> None:
        st = self.hass.states.get(self.main_climate)
        if st is None:
            return
        cool_zones = [z.name for z in self.zones.values() if z.calling_cool]
        heat_zones = [z.name for z in self.zones.values() if z.calling_heat]
        decision = arbitrate_mode(
            st.state, cool_zones, heat_zones, self._get_preferred_mode()
        )

        if decision["conflict"]:
            if not self._conflict_notified:
                await self._notify_conflict(cool_zones, heat_zones, decision["winner"])
                self._conflict_notified = True
        elif self._conflict_notified:
            await self._dismiss_conflict()
            self._conflict_notified = False

        if decision["action"] == "fan_only":
            await self._set_ac_mode("fan_only")
        elif decision["action"] == "set_mode":
            await self._set_ac_mode(decision["mode"])
        # "stand_down" (manual off/dry) and "none" -> leave the unit alone

    async def _set_ac_mode(self, mode: str) -> None:
        st = self.hass.states.get(self.main_climate)
        if st is not None and st.state == mode:
            return
        try:
            await self.hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": self.main_climate, "hvac_mode": mode},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning(
                "could not set %s to %s: %s", self.main_climate, mode, err
            )

    async def _notify_conflict(
        self, cool_zones: list[str], heat_zones: list[str], winner: str | None
    ) -> None:
        msg = (
            "Some zones are calling for different modes. "
            f"Calling cool: {', '.join(cool_zones) or 'none'}. "
            f"Calling heat: {', '.join(heat_zones) or 'none'}. "
            f"Applying '{winner}' (majority wins; ties go to cool). "
            "Adjust a zone setpoint or disable a zone to resolve."
        )
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "create",
                {
                    "notification_id": CONFLICT_NOTIFICATION_ID,
                    "title": "Zone Climate: heating/cooling conflict",
                    "message": msg,
                },
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("could not raise conflict notification: %s", err)

    async def _dismiss_conflict(self) -> None:
        try:
            await self.hass.services.async_call(
                "persistent_notification",
                "dismiss",
                {"notification_id": CONFLICT_NOTIFICATION_ID},
                blocking=True,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("could not dismiss conflict notification: %s", err)

    # ---- entity refresh hooks ----
    def register_refresh(self, zone_key: str, cb: Callable[[], None]) -> None:
        self._refresh_cbs[zone_key] = cb

    def unregister_refresh(self, zone_key: str) -> None:
        self._refresh_cbs.pop(zone_key, None)

    def _refresh(self, zone_key: str) -> None:
        cb = self._refresh_cbs.get(zone_key)
        if cb is not None:
            cb()

    # ---- commands from climate entities ----
    async def async_set_setpoint(self, zone_key: str, value: float) -> None:
        zs = self.zones.get(zone_key)
        if zs is None:
            return
        value = max(MIN_TEMP, min(MAX_TEMP, float(value)))
        value = round(value / TEMP_STEP) * TEMP_STEP
        zs.setpoint = value
        await self._save_runtime()
        await self._evaluate()

    async def async_set_enabled(self, zone_key: str, enabled: bool) -> None:
        zs = self.zones.get(zone_key)
        if zs is None:
            return
        zs.enabled = bool(enabled)
        await self._save_runtime()
        await self._evaluate()

    async def _save_runtime(self) -> None:
        if self._store is None:
            return
        data = {
            "zones": {
                key: {"setpoint": zs.setpoint, "enabled": zs.enabled}
                for key, zs in self.zones.items()
            }
        }
        try:
            await self._store.async_save(data)
        except Exception as err:  # noqa: BLE001
            _LOGGER.debug("could not save runtime state: %s", err)


# ---- config entry lifecycle ----


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = ZoneClimateManager(hass, entry)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    await manager.async_setup()
    # Subentry/option changes fire update listeners but do NOT auto-reload;
    # reload here so new/edited/removed zones take effect. (Zone edits use
    # async_update_and_abort, which relies on this listener.)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_entry_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    manager = hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    if manager is not None:
        await manager.async_shutdown()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
