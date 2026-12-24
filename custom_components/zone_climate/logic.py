"""Pure control logic for Zone Climate.

No Home Assistant imports here on purpose: every decision the integration makes
(demand, effective setpoint, damper target, mode arbitration) lives in these
plain functions so it can be unit-tested without a HA runtime (tests/test_logic.py).
The manager in __init__.py is thin I/O around these.
"""

from __future__ import annotations

from typing import Literal

from .const import (
    CONTROL_MODE_AUTO,
    CONTROL_MODE_MANUAL,
    CONTROL_MODE_OFF,
    DEMAND_COOL,
    DEMAND_HEAT,
    DEMAND_IDLE,
    DEMAND_OFF,
)

Demand = Literal["off", "cool", "heat", "idle"]


def compute_demand(
    current_temp: float | None,
    effective_setpoint: float,
    hysteresis: float,
) -> tuple[bool, bool]:
    """Return (calling_cool, calling_heat) for a zone.

    Mirrors the replaced automation exactly:
      calling_cool = temp > setpoint + hysteresis   (room too warm)
      calling_heat = temp < setpoint - hysteresis   (room too cold)
    A None/unavailable temperature calls for nothing (matches the old
    `temp is not none` guards).
    """
    if current_temp is None:
        return False, False
    return (
        current_temp > effective_setpoint + hysteresis,
        current_temp < effective_setpoint - hysteresis,
    )


def effective_setpoint(
    zone_setpoint: float,
    schedule_active: bool,
    schedule_setpoint: float | None,
    house_empty: bool,
    setback_temperature: float | None,
) -> float:
    """Setpoint actually used for demand, after the optional policy layer.

    Priority (highest first):
      1. house-empty setback   (nobody home -> all enabled zones use setback temp)
      2. zone schedule         (schedule helper on -> separate schedule setpoint)
      3. the zone's own setpoint

    Each override only applies when it is actually configured.
    """
    if house_empty and setback_temperature is not None:
        return setback_temperature
    if schedule_active and schedule_setpoint is not None:
        return schedule_setpoint
    return zone_setpoint


def damper_target(
    enabled: bool,
    calling: bool,
    window_open: bool,
    max_damper: int,
    min_damper: int,
) -> int:
    """Target damper position (0-100) for one zone.

    Mirrors the replaced automation, plus the window guard:
      disabled            -> 0 (closed, excluded from demand)
      window open         -> 0 (closed until the window closes)
      calling (cool|heat) -> max_damper
      satisfied           -> min(min_damper, max_damper)  (trickle, never 0)
    """
    if not enabled:
        return 0
    if window_open:
        return 0
    if calling:
        return int(max_damper)
    return int(min(min_damper, max_damper))


def arbitrate_mode(
    ac_state: str,
    cool_zones: list[str],
    heat_zones: list[str],
    preferred_mode: str,
) -> dict:
    """Decide what (if anything) to do with the main climate entity's mode.

    Returns a dict:
      action: "stand_down" | "fan_only" | "set_mode" | "none"
      mode:   the mode to set (for "set_mode")
      conflict: bool — both heat- and cool-calling zones present
      winner:   "cool"|"heat" on conflict (majority wins, tie -> cool)

    Rules (documented in README):
      * unit manually set to off/dry  -> stand down entirely (no mode writes)
      * no enabled zone calling       -> fan_only
      * conflict (heat AND cool)      -> majority wins, tie -> cool
      * demand, unit on fan_only      -> resume preferred mode (heat/cool memory)
      * demand, unit already heat/cool-> leave it alone (no thrash)
    """
    if ac_state in ("off", "dry"):
        return {"action": "stand_down", "mode": None, "conflict": False, "winner": None}

    conflict = bool(cool_zones and heat_zones)
    winner = None
    if conflict:
        # Majority wins; tie -> cool (Perth climate). Deterministic: no thrash.
        winner = "cool" if len(cool_zones) >= len(heat_zones) else "heat"

    if not cool_zones and not heat_zones:
        if ac_state != "fan_only":
            return {"action": "fan_only", "mode": "fan_only", "conflict": conflict, "winner": winner}
        return {"action": "none", "mode": None, "conflict": conflict, "winner": winner}

    # There is demand.
    target = winner if conflict else preferred_mode
    if ac_state == "fan_only":
        return {"action": "set_mode", "mode": target, "conflict": conflict, "winner": winner}
    # Already heating or cooling: leave the mode alone to avoid thrash, but a
    # conflict is still worth reporting.
    return {"action": "none", "mode": None, "conflict": conflict, "winner": winner}


def demand_to_action(demand: Demand) -> str:
    """Map a zone demand state to the climate entity's hvac_action."""
    return {
        DEMAND_OFF: "off",
        DEMAND_COOL: "cooling",
        DEMAND_HEAT: "heating",
        DEMAND_IDLE: "idle",
    }[demand]


# ---------------- master control mode (v1.1.0) ----------------


def control_mode_matrix(mode: str) -> dict:
    """What each control path does for a master control mode.

    Pure and testable: the manager gates every automatic path on these flags so
    the whole mode x control-path matrix can be unit-tested without a HA
    runtime. ``sense`` (reading current temperatures) is always on so the zone
    cards keep displaying; everything else depends on the mode.

      auto   -> full automatic control (v1.0.x behaviour, unchanged)
      manual -> no automatic control; zone on/off drives that damper directly
      off    -> fully inert; zone commands are safe no-ops, zero writes
    """
    auto = mode == CONTROL_MODE_AUTO
    return {
        "sense": True,  # current temperatures keep updating in every mode
        "demand_eval": auto,  # hysteresis demand computation
        "damper_loop": auto,  # automatic damper re-commands
        "arbiter": auto,  # main climate.ac mode writes
        "conflict_notify": auto,  # heat/cool conflict notification
        "mode_memory": auto,  # remember a manual heat/cool choice
        "zone_commands": mode != CONTROL_MODE_OFF,  # zone on/off + setpoint honoured
        "manual_remote": mode == CONTROL_MODE_MANUAL,  # zone on/off drives the damper
    }


def manual_zone_damper_target(enabled: bool, max_damper: int) -> int:
    """Damper target for a zone under manual remote control.

    In ``manual`` mode the zone climate card is a remote: zone on (heat_cool)
    opens the damper to its configured max, zone off closes it to 0%. No
    hysteresis, window guard or trickle is applied — the user is in control.
    """
    return int(max_damper) if enabled else 0
