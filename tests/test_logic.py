"""Unit tests for the pure control logic (logic.py).

logic.py has no Home Assistant imports, so it is loaded here through a tiny
fake package (``zcpkg``) that supplies ``const`` without importing the real
``custom_components.zone_climate.__init__`` (which does import HA). Run with
either pytest or plain ``python3 tests/test_logic.py``.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import types

PKG_DIR = pathlib.Path(__file__).resolve().parents[1] / "custom_components" / "zone_climate"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, PKG_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Build the fake package so logic.py's `from .const import ...` resolves.
pkg = types.ModuleType("zcpkg")
pkg.__path__ = [str(PKG_DIR)]
sys.modules["zcpkg"] = pkg
const = _load("zcpkg.const", "const.py")
logic = _load("zcpkg.logic", "logic.py")

compute_demand = logic.compute_demand
effective_setpoint = logic.effective_setpoint
damper_target = logic.damper_target
arbitrate_mode = logic.arbitrate_mode
demand_to_action = logic.demand_to_action


# ---------------- compute_demand ----------------

def test_compute_demand_cool():
    assert compute_demand(25.0, 22.0, 0.5) == (True, False)   # 25 > 22.5


def test_compute_demand_heat():
    assert compute_demand(18.0, 22.0, 0.5) == (False, True)   # 18 < 21.5


def test_compute_demand_idle_inside_band():
    assert compute_demand(22.0, 22.0, 0.5) == (False, False)
    assert compute_demand(22.4, 22.0, 0.5) == (False, False)  # within +hyst
    assert compute_demand(21.6, 22.0, 0.5) == (False, False)  # within -hyst


def test_compute_demand_band_edges_strict():
    # exactly at the boundary is NOT calling (strict > / <)
    assert compute_demand(22.5, 22.0, 0.5) == (False, False)
    assert compute_demand(21.5, 22.0, 0.5) == (False, False)
    # just past the boundary is calling
    assert compute_demand(22.51, 22.0, 0.5) == (True, False)
    assert compute_demand(21.49, 22.0, 0.5) == (False, True)


def test_compute_demand_none_temp_calls_nothing():
    assert compute_demand(None, 22.0, 0.5) == (False, False)


def test_compute_demand_matches_legacy_half_degree_setpoint():
    # master bedroom lives at 18.5 with 0.5 hysteresis in the live system
    assert compute_demand(18.5, 18.5, 0.5) == (False, False)
    assert compute_demand(19.1, 18.5, 0.5) == (True, False)
    assert compute_demand(17.9, 18.5, 0.5) == (False, True)


# ---------------- effective_setpoint ----------------

def test_effective_setpoint_plain():
    assert effective_setpoint(21.0, False, None, False, None) == 21.0


def test_effective_setpoint_schedule():
    assert effective_setpoint(21.0, True, 17.0, False, None) == 17.0


def test_effective_setpoint_house_empty_beats_schedule():
    assert effective_setpoint(21.0, True, 17.0, True, 16.0) == 16.0


def test_effective_setpoint_overrides_need_config():
    # schedule active but no schedule setpoint configured -> normal setpoint
    assert effective_setpoint(21.0, True, None, False, None) == 21.0
    # house empty but no setback configured -> normal setpoint
    assert effective_setpoint(21.0, False, None, True, None) == 21.0


# ---------------- damper_target ----------------

def test_damper_disabled_is_zero():
    assert damper_target(False, True, False, 100, 20) == 0


def test_damper_window_open_is_zero_even_when_calling():
    assert damper_target(True, True, True, 100, 20) == 0


def test_damper_calling_opens_to_max():
    assert damper_target(True, True, False, 70, 20) == 70
    assert damper_target(True, True, False, 100, 20) == 100


def test_damper_satisfied_trickles():
    assert damper_target(True, False, False, 100, 20) == 20
    assert damper_target(True, False, False, 70, 20) == 20


def test_damper_trickle_never_exceeds_max():
    # min_damper larger than max_damper -> clamp to max
    assert damper_target(True, False, False, 10, 20) == 10


def test_damper_trickle_legacy_min20():
    # legacy automation used min(20, max_damper); defaults reproduce it
    assert damper_target(True, False, False, 100, 20) == min(20, 100)
    assert damper_target(True, False, False, 15, 20) == min(20, 15)


# ---------------- arbitrate_mode ----------------

def test_arbitrate_stand_down_on_off_and_dry():
    assert arbitrate_mode("off", ["A"], [], "cool")["action"] == "stand_down"
    assert arbitrate_mode("dry", ["A"], [], "cool")["action"] == "stand_down"
    # stand down even with no demand
    assert arbitrate_mode("off", [], [], "cool")["action"] == "stand_down"


def test_arbitrate_no_demand_sets_fan_only():
    d = arbitrate_mode("cool", [], [], "cool")
    assert d["action"] == "fan_only" and d["mode"] == "fan_only"
    d = arbitrate_mode("heat", [], [], "cool")
    assert d["action"] == "fan_only" and d["mode"] == "fan_only"


def test_arbitrate_no_demand_already_fan_only_is_none():
    assert arbitrate_mode("fan_only", [], [], "cool")["action"] == "none"


def test_arbitrate_resume_preferred_on_demand_from_fan_only():
    d = arbitrate_mode("fan_only", ["A"], [], "cool")
    assert d["action"] == "set_mode" and d["mode"] == "cool" and not d["conflict"]
    d = arbitrate_mode("fan_only", [], ["B"], "heat")
    assert d["action"] == "set_mode" and d["mode"] == "heat"


def test_arbitrate_already_heating_cooling_leaves_mode():
    # demand but unit already in heat/cool -> no thrash
    assert arbitrate_mode("cool", ["A"], [], "cool")["action"] == "none"
    assert arbitrate_mode("heat", [], ["B"], "heat")["action"] == "none"


def test_arbitrate_conflict_majority_wins():
    # 2 cool vs 1 heat -> cool
    d = arbitrate_mode("fan_only", ["A", "B"], ["C"], "heat")
    assert d["conflict"] and d["winner"] == "cool"
    assert d["action"] == "set_mode" and d["mode"] == "cool"
    # 2 heat vs 1 cool -> heat
    d = arbitrate_mode("fan_only", ["A"], ["B", "C"], "cool")
    assert d["conflict"] and d["winner"] == "heat"
    assert d["action"] == "set_mode" and d["mode"] == "heat"


def test_arbitrate_conflict_tie_goes_cool():
    d = arbitrate_mode("fan_only", ["A"], ["B"], "heat")
    assert d["conflict"] and d["winner"] == "cool"
    assert d["action"] == "set_mode" and d["mode"] == "cool"


def test_arbitrate_conflict_when_already_in_mode_reports_but_no_change():
    d = arbitrate_mode("cool", ["A"], ["B"], "cool")
    assert d["conflict"] and d["action"] == "none"  # notified, but mode left alone


# ---------------- demand_to_action ----------------

def test_demand_to_action():
    assert demand_to_action("off") == "off"
    assert demand_to_action("cool") == "cooling"
    assert demand_to_action("heat") == "heating"
    assert demand_to_action("idle") == "idle"


# ---------------- runner ----------------

def _run_all():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"PASS {t.__name__}")
        except AssertionError as e:
            failed += 1
            print(f"FAIL {t.__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return failed


if __name__ == "__main__":
    sys.exit(1 if _run_all() else 0)
