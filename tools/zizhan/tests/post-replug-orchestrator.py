#!/usr/bin/env python3
"""Host unit tests for post-replug-orchestrator.py (zero device access)."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
ORCH_PATH = ROOT / "tools/zizhan/mac/post-replug-orchestrator.py"

spec = importlib.util.spec_from_file_location("post_replug_orchestrator", ORCH_PATH)
assert spec and spec.loader
orch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(orch)


def test_cooldown_gate_policy() -> None:
    # 1. Exact 41m cooldown PASS
    g_ok = orch.evaluate_cooldown_gate(
        uptime_s=2460, wired_usb_adb=True, lan_android_ok=True, batt_temp_c=27.5
    )
    assert g_ok["eligible"] is True and g_ok["remaining_cooldown_s"] == 0, g_ok

    # 2. Under 41m rejected with exact remaining_cooldown_s
    g_short = orch.evaluate_cooldown_gate(
        uptime_s=1200, wired_usb_adb=True, lan_android_ok=True, batt_temp_c=27.5
    )
    assert g_short["eligible"] is False and g_short["remaining_cooldown_s"] == 1260, g_short
    assert any("cooldown_not_met" in r for r in g_short["reasons"]), g_short

    # 3. Missing wired USB ADB rejected even with 60m uptime
    g_noadb = orch.evaluate_cooldown_gate(
        uptime_s=3600, wired_usb_adb=False, lan_android_ok=True, batt_temp_c=27.0
    )
    assert g_noadb["eligible"] is False and "wired_usb_adb_missing" in g_noadb["reasons"], g_noadb

    # 4. Warm battery rejected
    g_hot = orch.evaluate_cooldown_gate(
        uptime_s=3600, wired_usb_adb=True, lan_android_ok=True, batt_temp_c=38.4
    )
    assert g_hot["eligible"] is False and any("battery_too_warm" in r for r in g_hot["reasons"]), g_hot


def test_stop_rule_on_no_fastboot() -> None:
    abort, reason = orch.should_abort_sequence(
        1, {"usb_attach_rc": 1, "usb_attach_out": "NO_FASTBOOT needs_physical_replug=true"}
    )
    assert abort is True and "NO_FASTBOOT" in reason, (abort, reason)

    abort2, reason2 = orch.should_abort_sequence(
        0, {"usb_attach_rc": 2, "usb_attach_out": "seen_fastboot_objects=false"}
    )
    assert abort2 is True, (abort2, reason2)

    abort3, reason3 = orch.should_abort_sequence(0, {"usb_attach_rc": 0, "usb_attach_out": "PASS"})
    assert abort3 is False and reason3 == "ok", (abort3, reason3)


def test_plan_structure_and_run_refusal_without_confirm() -> None:
    with tempfile.TemporaryDirectory(prefix="post-replug-test-") as td:
        root = Path(td)
        plan = orch.build_wave_plan(root, version="phase54-v46")
        assert len(plan["waves"]) == 3, plan
        assert [w["id"] for w in plan["waves"]] == ["wave1-o2", "wave2-os-and-cam", "wave3-daily-combo"]
        assert "phase54-v46-o2-silent" in plan["waves"][0]["image"]
        assert "phase54-v46-cam-silent" in plan["waves"][1]["image"]
        assert "phase54-v46-default-silent" in plan["waves"][2]["image"]
        assert "--ui" in plan["waves"][1]["pre_os_refresh_cmd"]

        # Running --run without --confirm-replugged MUST refuse with exit code 2
        cp = subprocess.run(
            [sys.executable, str(ORCH_PATH), "--src-root", str(root), "--run"],
            capture_output=True, text=True, check=False,
        )
        assert cp.returncode == 2, f"expected rc=2, got {cp.returncode}: {cp.stdout}\n{cp.stderr}"
        out = json.loads(cp.stdout)
        assert "REFUSED" in out.get("error", ""), out


def main() -> int:
    test_cooldown_gate_policy()
    test_stop_rule_on_no_fastboot()
    test_plan_structure_and_run_refusal_without_confirm()
    print("PASS: post-replug-orchestrator (3/3 tests: 41m cooldown gate, NO_FASTBOOT stop-rule, --confirm-replugged guard)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
