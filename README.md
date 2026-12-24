# Zone Climate

Per-room climate control for a zoned ducted AC (Advantage Air e-zone, 7 zones) as a
small Home Assistant custom integration. It replaces the monolithic
`automation.multi_zone_ac_hysteresis_control` ("Zone Auto Control") Jinja automation
with a proper controller:

- **One `climate.<zone>` entity per room** — a thermostat view (current temperature,
  setpoint, on/off) that drives that room's damper cover.
- **A per-zone damper control loop** — event-driven, with anti-chatter.
- **A central mode arbiter** — the only writer of the main `climate.ac` mode, with
  heat/cool conflict detection the old automation lacked.
- **A master Auto/Manual/Off control mode** — a kill switch (`off`) and a manual-remote
  mode (`manual`) where each room card drives its own damper, so you can disable automatic
  control entirely or take manual command. See [Master control mode](#master-control-mode-auto--manual--off).

It layers **on top of** the existing `advantage_air` integration using only HA
services and state (`cover.set_cover_position`, `climate.set_hvac_mode`, state reads).
It does **not** talk to the e-zone tablet API and does **not** modify `advantage_air`.

---

## How it works

### Zone climate entity (`climate.<zone>`)

Each zone subentry produces one climate entity:

| Attribute | Source |
|---|---|
| `current_temperature` | the zone's configured room temperature sensor |
| `temperature` (setpoint) | the zone setpoint (`set_temperature`, 16–32 °C, step 0.5) |
| `hvac_mode` | `off` = zone disabled, `heat_cool` = zone enabled |
| `hvac_action` | `cooling` / `heating` / `idle` (satisfied) / `off` (disabled) |

- **Setpoint step is 0.5, not 1.** The main AC's own setpoint is step 1 (hardware), but
  the *zone* setpoint is virtual — this integration never writes `climate.ac`'s
  temperature — and the existing helpers use half-degrees (e.g. Master 18.5). Step 0.5
  preserves those values unchanged at cutover. Range is 16–32 °C.
- **Zone on/off** = `set_hvac_mode`: `off` disables the zone (damper closed to 0%,
  excluded from demand); `heat_cool` enables it.

### Damper control loop

For each enabled zone, on every relevant state change (debounced ~2 s) and on a 90 s
polling safety net:

```
calling_cool = temp > setpoint + hysteresis      (room too warm)
calling_heat = temp < setpoint - hysteresis      (room too cold)

damper target:
  disabled            -> 0%    (closed, excluded from demand)
  window open         -> 0%    (closed until the window closes)
  calling (cool|heat) -> max_damper%
  satisfied           -> min(min_damper, max_damper)%   (trickle, never fully closed)
```

This mirrors the replaced automation exactly, plus the window guard. Anti-chatter: a
cover is only re-commanded when its target differs from its current position, and the
same target is not re-sent for 45 s (while the damper travels).

### Central mode arbiter

The arbiter is the only component that writes the main `climate.ac` mode:

| Situation | Action |
|---|---|
| `climate.ac` manually set to **off** or **dry** | **stand down** — no mode writes (dampers still follow demand, matching the old automation) |
| no enabled zone calling | set **`fan_only`** |
| a zone calls while the unit is on `fan_only` | resume the **preferred mode** (heat/cool memory) |
| a zone calls while the unit is already heat/cool | leave it alone (no thrash) |
| **conflict**: some zones call heat, others cool | **majority wins; tie → cool** (Perth climate); a **persistent notification** lists the conflicting zones |

**Mode memory:** when you manually set `climate.ac` to heat or cool, that choice is
remembered (written to the `mode_preference_helper` entity, default
`input_select.ac_mode_preference`) and resumed the next time a zone calls from
`fan_only`. Disable with the *Remember manual heat/cool choice* option.

**Conflict rule (documented default):** when heating and cooling demands coexist, the
integration picks the majority mode (tie → cool) and raises a persistent notification
naming the conflicting zones. It does not oscillate. The rule is currently fixed; making
it a config option is a noted future extension.

---

## Master control mode (Auto / Manual / Off)

A house-level **`select.control_mode`** entity — and the *Master control mode* field in the
house/options form — decides whether, and how, the integration controls anything. It defaults
to **`auto`**, so an existing install behaves **exactly** as before the upgrade.

| Mode | What the integration does |
|---|---|
| **`auto`** | Full automatic control — everything above (damper loop, mode arbiter, conflict notification, policy layer). |
| **`manual`** | **All automatic control stops.** No demand evaluation, no damper re-commands, and **no writes to `climate.ac` whatsoever** (no fan_only, no resume, no conflict logic, no notifications). Each zone climate card becomes a **manual remote**: turning a zone **on** (`heat_cool`) opens that damper to its configured **max %**; turning it **off** closes it to **0%**. Hand-set damper positions **stick** (nothing re-commands them). Setpoint changes are stored (persisted for the return to `auto`) but have no automatic effect. Current temperatures keep updating. |
| **`off`** | **Disabled completely.** Zero writes of any kind (mode, dampers, notifications); no auto-recovery. Zone climate cards are **passive**: `current_temperature` keeps updating, `hvac_mode` shows `off`, and control actions (setpoint, on/off) are safe no-ops. Switching to `off` changes **nothing physical** — dampers and the AC mode are left exactly as found. |

### Transitions

- **auto → manual / off**, and **manual → off**: no physical changes (dampers and the AC mode are left as found).
- **manual / off → auto**: the coordinator resumes; dampers move to their computed targets at the next evaluation — **hand-set damper positions may snap back** to the automatic target. This is expected.
- Mode changes take effect **immediately** (event-driven); no Home Assistant restart is required.

### Setting it

- **Dashboard / voice:** the `select.control_mode` entity — *"set the zone climate control mode
  to manual"*, *"turn zone climate off"*.
- **Options flow:** integration → **Configure** → *Master control mode*.

Both write the same house-level setting, so there is a single source of truth. The mode is
persisted and survives restarts and reloads.

> **`hvac_action` in each mode:** `manual` shows `idle` for an open (on) zone and `off` for a
> closed (off) zone — the damper state, not an automatic demand. `off` always shows `off`.
> `auto` shows the usual `cooling` / `heating` / `idle` / `off`.

---

## Installation (Marketplace / HACS custom repository)

This repo is laid out as a HACS custom-integration repository
(`custom_components/zone_climate/`). Install path used on this instance:

1. Marketplace (HACS) → ⋮ → **Custom repositories** → add
   `eatoff8/zone-climate`, category **Integration**.
2. Install **Zone Climate**.
3. **Restart Home Assistant** (a safe-mode boot disables custom integrations).
4. Settings → Devices & Services → **Add Integration** → *Zone Climate* → fill the
   house form (see below).
5. Add each room: open the integration → **Add Zone** (a zone subentry) → fill the
   zone form.

No YAML is required. Everything is configured through the UI.

### House form

| Field | Meaning |
|---|---|
| Main AC climate entity | the `climate.*` entity of the main unit (e.g. `climate.ac`) |
| Hysteresis (°C) | global demand band (default 0.5) |
| Master control mode | **Auto / Manual / Off** — see [Master control mode](#master-control-mode-auto--manual--off) (default `auto`) |
| Preferred mode | heat/cool resumed on demand (default cool) |
| Remember manual heat/cool choice | toggle mode memory |
| Mode-memory helper entity | where the remembered mode is stored (default `input_select.ac_mode_preference`) |
| House-occupied group | optional — see policy layer |
| House-empty setback setpoint | optional — see policy layer |
| House-wide window sensor | optional — see policy layer |

### Zone form

| Field | Meaning |
|---|---|
| Zone name | e.g. `Great Room` → entity `climate.great_room` |
| Room temperature sensor | the room's `sensor.*` temperature entity |
| Zone damper cover | the room's `cover.*` damper |
| Max damper (%) | opening while calling (default 100) |
| Trickle damper (%) | opening while satisfied (default 20) |
| Setpoint (°C) | initial setpoint |
| Enabled | zone on/off |
| Hysteresis override (°C) | blank = use house hysteresis |
| Schedule sensor / setpoint | optional policy layer |
| Window sensor | optional policy layer |

Edit a zone via the zone's **Configure** (reconfigure) action; remove it via **Delete**.

---

## Policy layer (all optional, all off by default)

### Schedule (per zone)

Set **Schedule sensor** to a `schedule.*`/`binary_sensor.*` entity that is *on* when a
scheduled setpoint should apply, and **Schedule setpoint** to that setpoint. While the
sensor is on, the zone is controlled toward the schedule setpoint instead of its own.

> **Design choice:** the schedule uses a *separate* setpoint value (it does not overwrite
> the zone's normal setpoint). When the schedule turns off, the zone reverts to its own
> setpoint.

### House-empty setback (house-wide)

Set **House-occupied group** to an entity that is *on* when anyone is home (a group of
`person` entities, a `binary_sensor`, etc.) and **House-empty setback setpoint** to the
temperature to hold. While the group is *off*/*not_home*, **all enabled zones** use the
setback setpoint. If the group entity is unavailable, the house is assumed *occupied*
(no setback) — a safe default.

Priority: **house-empty setback > zone schedule > zone setpoint.**

### Window guard (per zone or house-wide)

- **Per zone:** set the zone's **Window sensor** to a `binary_sensor` that is *on* when
  that room's window is open. While on, that zone's damper is held at 0% (closed) until
  the window closes.
- **House-wide:** set **House-wide window sensor**; while on, *every* zone's damper is
  held closed.

> **Design choice:** an open window *closes* the damper (0%), it does not merely setback.

---

## Usage notes

### Dashboard (climate card)

Add a **Climate** card (or the thermostat row in a section view) and pick the
`climate.<zone>` entities. Each behaves like a normal thermostat: tap to set the
setpoint, the power button toggles the zone on/off. `hvac_action` shows
cooling/heating/idle per room. A dedicated **Zone Climate** device is not created — the
entities appear under the integration; you can group them on a dashboard as needed.

### Voice exposure

`climate.*` entities are exposed to Assist/voice **automatically** — no extra config.
"Set the study to 21 degrees", "turn off the toy room", "what's the great room
temperature" all work against the zone entities.

### Pointing Study at a real sensor later

Study currently has no dedicated sensor and proxies the **lounge** sensor. When real
hardware is added: Settings → Devices & Services → Zone Climate → the **Study** zone →
**Configure** → change **Room temperature sensor** to the new sensor → submit. No
reinstall, no YAML.

### Tuning

Integration → **Configure** opens the options flow (hysteresis, preferred mode, mode
memory, policy sensors). Per-zone max/trickle damper and setpoint are edited via the
zone's **Configure** action.

> **Setpoint behaviour:** zone setpoints are normally adjusted live through the climate
> entity (dashboard / voice / `climate.set_temperature`); those changes persist across
> restarts. The zone form's *Setpoint* field is the **initial** value, used until a live
> setpoint has been set. If you edit the form's setpoint while a live one exists, the
> live value wins — change the setpoint on the climate entity itself.

---

## Migration / cutover

The cutover replicates the live helper values into the new integration, then retires the
old automation. Recorded in `migration/`:

- `cutover-values.json` — the exact setpoints / enabled flags / max-damper values read
  live from the old helpers, reshaped into zone-subentry config (plus house settings).
- `old-automation-backup.json` — the full config of
  `automation.multi_zone_ac_hysteresis_control` for rollback.

Cutover order (never run both controllers at once):

1. Deploy + configure `zone_climate`; verify control works (entities, damper response,
   mode arbitration, conflict notification).
2. **Only then** disable `automation.multi_zone_ac_hysteresis_control` (it was already
   disabled at capture time). Do **not** delete it.

The old `input_number.*_zone_setpoint`, `input_boolean.*_zone_enabled`,
`input_number.*_max_damper` helpers and `input_select.ac_mode_preference` are no longer
written by the new integration (except the mode-memory helper, which is reused by
default). They can be removed once you're confident, or kept as a reference.

### Rollback

To revert to the old automation:

1. Disable (or delete) the **Zone Climate** integration entry so it stops writing
   `climate.ac` and the covers.
2. Re-enable `automation.multi_zone_ac_hysteresis_control` (it still exists, disabled).
   If its config was lost, recreate it from `migration/old-automation-backup.json`
   (Settings → Automations → ⋮ → Edit in YAML, or restore from an HA backup).
3. Confirm the automation is enabled and controlling the zones again.

---

## Development

- `custom_components/zone_climate/logic.py` holds **all** decision logic as pure
  functions (no HA imports) — `compute_demand`, `effective_setpoint`, `damper_target`,
  `arbitrate_mode`, `control_mode_matrix`, `manual_zone_damper_target`.
- `tests/test_logic.py` unit-tests them. Run: `python3 tests/test_logic.py` (or pytest).
- `__init__.py` is the HA I/O around the logic (event loop, service calls, persistence);
  `climate.py` is the zone entity view; `select.py` is the master control-mode selector;
  `config_flow.py` is the house flow + zone subentry flow + options flow.

### Layout

```
custom_components/zone_climate/
  __init__.py        # setup, ZoneClimateManager (control loop + arbiter + mode gating), persistence
  climate.py         # ZoneClimateEntity (climate platform)
  select.py          # ControlModeSelect (master Auto/Manual/Off selector)
  config_flow.py     # house ConfigFlow + zone ConfigSubentryFlow + OptionsFlow
  logic.py           # pure decision functions (tested)
  const.py           # keys + defaults
  manifest.json
  strings.json / translations/en.json
migration/
  cutover-values.json
  old-automation-backup.json
tests/
  test_logic.py
```

## Out of scope (v1)

Direct tablet-API communication; MyScene buttons; replacing the `advantage_air` core
integration; physically fixing the Study sensor (configurable only); per-zone energy
statistics; a configurable conflict rule (fixed majority-wins/tie-cool for now).
