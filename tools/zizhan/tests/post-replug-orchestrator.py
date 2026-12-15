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

    # 5. Optional clean-reboot requirement blocks when unverified and passes when verified
    g_unclean = orch.evaluate_cooldown_gate(
        uptime_s=3000,
        wired_usb_adb=True,
        lan_android_ok=True,
        batt_temp_c=27.0,
        require_clean_reboot=True,
        clean_reboot_verified=False,
    )
    assert g_unclean["eligible"] is False and "clean_reboot_required_before_cooldown" in g_unclean["reasons"], g_unclean
    g_clean = orch.evaluate_cooldown_gate(
        uptime_s=3000,
        wired_usb_adb=True,
        lan_android_ok=True,
        batt_temp_c=27.0,
        require_clean_reboot=True,
        clean_reboot_verified=True,
    )
    assert g_clean["eligible"] is True, g_clean


def test_clean_reboot_after_abl_gate() -> None:
    # 1. Fresh Android boot launched by `lan-rescue.py reboot` (boot_epoch = 1020 vs reboot_ts = 1000)
    ok = orch.evaluate_clean_reboot_gate(now_ts=3480.0, uptime_s=2460, last_clean_reboot_ts=1000.0)
    assert ok["verified"] is True and ok["needs_clean_reboot"] is False and ok["reason"] == "ok", ok

    # 2. ABL timeout returned to Android much later without a clean LAN reboot
    abl = orch.evaluate_clean_reboot_gate(now_ts=7360.0, uptime_s=2460, last_clean_reboot_ts=1000.0)
    assert abl["verified"] is False and abl["needs_clean_reboot"] is True, abl
    assert "android_boot_newer_than_last_clean_reboot" in abl["reason"], abl

    # 3. Missing marker requires clean reboot
    miss = orch.evaluate_clean_reboot_gate(now_ts=3480.0, uptime_s=2460, last_clean_reboot_ts=None)
    assert miss["verified"] is False and miss["needs_clean_reboot"] is True, miss
    assert miss["reason"] == "missing_clean_reboot_marker", miss

    # 4. Old boot while clean reboot is still pending does not double-trigger reboot
    pend = orch.evaluate_clean_reboot_gate(now_ts=2000.0, uptime_s=1500, last_clean_reboot_ts=1995.0)
    assert pend["verified"] is False and pend["needs_clean_reboot"] is False, pend
    assert "clean_reboot_pending_old_boot" in pend["reason"], pend

    # 5. Bounded ensure_clean_reboot_before_cooldown executes exactly 1x LAN reboot and waits quietly
    with tempfile.TemporaryDirectory(prefix="post-replug-clean-") as td:
        root = Path(td)
        calls = {"reboot": 0, "probe": 0}

        def fake_probe(_src: Path, *, require_clean_reboot: bool = False, check_adb: bool = True) -> dict:
            assert check_adb is False, "clean reboot waiter must not poll ADB"
            calls["probe"] += 1
            if calls["probe"] == 1:
                return {
                    "lan_android_ok": True,
                    "uptime_s": 2500,
                    "clean_reboot_gate": {"verified": False, "needs_clean_reboot": True, "reason": "abl_return"},
                }
            return {
                "lan_android_ok": True,
                "uptime_s": 24,
                "clean_reboot_gate": {"verified": True, "needs_clean_reboot": False, "reason": "ok"},
            }

        class FakeProc:
            returncode = 0

        def fake_run(cmd: list[str], _env: dict) -> FakeProc:
            assert cmd[-1] == "reboot" and "lan-rescue.py" in cmd[-2], cmd
            calls["reboot"] += 1
            return FakeProc()

        res = orch.ensure_clean_reboot_before_cooldown(
            root,
            probe_fn=fake_probe,
            run_cmd_fn=fake_run,
            sleep_fn=lambda _s: None,
            wait_timeout_s=30,
            poll_s=1,
        )
        assert res["ok"] is True and res["action"] == "clean_reboot_completed", res
        assert calls["reboot"] == 1 and calls["probe"] == 2, calls


def test_stop_rule_on_no_fastboot() -> None:
    abort, reason = orch.should_abort_sequence(
        1, {"usb_attach_rc": 1, "usb_attach_out": "NO_FASTBOOT needs_physical_replug=true"}
    )
    assert abort is True and "NO_FASTBOOT" in reason, (abort, reason)

    abort2, reason2 = orch.should_abort_sequence(
        0, {"usb_attach_rc": 2, "usb_attach_out": "seen_fastboot_objects=false"}
    )
    assert abort2 is True, (abort2, reason2)

    abort_t2, reason_t2 = orch.should_abort_sequence(0, {"tier2_verdict": {"ok": False}})
    assert abort_t2 is True and "tier2_verdict_failed" in reason_t2, (abort_t2, reason_t2)

    abort3, reason3 = orch.should_abort_sequence(0, {"usb_attach_rc": 0, "usb_attach_out": "PASS"})
    assert abort3 is False and reason3 == "ok", (abort3, reason3)


def test_v61_du176_default_preset() -> None:
    """Phase 80: v61-du176-default dual-wave preset plan, SHA-256 gate, handoff check & --confirm-replugged guard."""
    with tempfile.TemporaryDirectory(prefix="post-replug-v61-") as td:
        root = Path(td)
        plan = orch.build_wave_plan(root, preset="v61-du176-default")
        assert plan["preset"] == "v61-du176-default", plan
        assert plan["requires_os_quintet"] is False, plan
        assert plan["check_handoff_consistency"] is True, plan
        assert plan["inter_wave_cooldown_s"] == 2700, plan
        assert len(plan["waves"]) == 2, plan
        w1, w2 = plan["waves"]
        assert w1["id"] == "wave1-v61-du176-tier2", w1
        assert w1["expected_sha256_prefix"] == "d967ccfe", w1
        assert w1["image"].endswith("out/phase78-v61-tier2-silent/pong-xnu-initial.img"), w1
        assert w1["script"].endswith("tools/zizhan/mac/run-wave-tier2-apps15.py"), w1
        assert w1["post_wave_clean_reboot"] is True, w1
        assert w2["id"] == "wave2-v61-default-daily-combo", w2
        assert w2["expected_sha256_prefix"] == "ef9c7840", w2
        assert w2["image"].endswith("out/phase79-v61-default-silent/pong-xnu-initial.img"), w2
        assert w2["script"].endswith("run-wave-phase54-daily-combo.py"), w2
        assert w2["requires_cooldown_s"] == 2700, w2

        # Offline preflight detects mismatched image SHA-256 and missing handoff without requiring OS quintet
        (root / "out/phase78-v61-tier2-silent").mkdir(parents=True, exist_ok=True)
        (root / "out/phase79-v61-default-silent").mkdir(parents=True, exist_ok=True)
        (root / "out/phase78-v61-tier2-silent/pong-xnu-initial.img").write_bytes(b"wrong-t2")
        (root / "out/phase79-v61-default-silent/pong-xnu-initial.img").write_bytes(b"wrong-def")
        pf = orch.run_offline_preflight(plan, check_scripts=False)
        assert pf["ok"] is False, pf
        assert any("image_sha256_mismatch:wave1-v61-du176-tier2" in e for e in pf["errors"]), pf["errors"]
        assert any("image_sha256_mismatch:wave2-v61-default-daily-combo" in e for e in pf["errors"]), pf["errors"]
        assert any("handoff_consistency_failed" in e for e in pf["errors"]), pf["errors"]
        assert "ui_dylib" not in pf["checks"], pf["checks"]

        # Running --preset v61-du176-default --run without --confirm-replugged MUST refuse with exit code 2
        cp = subprocess.run(
            [sys.executable, str(ORCH_PATH), "--src-root", str(root), "--preset", "v61-du176-default", "--run"],
            capture_output=True, text=True, check=False,
        )
        assert cp.returncode == 2, f"expected rc=2, got {cp.returncode}: {cp.stdout}\n{cp.stderr}"
        out = json.loads(cp.stdout)
        assert "REFUSED" in out.get("error", ""), out
        assert out["plan"]["preset"] == "v61-du176-default", out


def test_plan_structure_and_run_refusal_without_confirm() -> None:
    with tempfile.TemporaryDirectory(prefix="post-replug-test-") as td:
        root = Path(td)
        plan = orch.build_wave_plan(root, clean_reboot_after_abl=True)
        assert len(plan["waves"]) == 3, plan
        assert [w["id"] for w in plan["waves"]] == ["wave1-o2", "wave2-os-and-cam", "wave3-daily-combo"]
        assert "phase69-v58-o2-silent" in plan["waves"][0]["image"], plan["waves"][0]
        assert "wave-phase69-v58-o2" in plan["waves"][0]["summary_path"], plan["waves"][0]
        assert "phase69-v58-cam-silent" in plan["waves"][1]["image"], plan["waves"][1]
        pre_os_cmd = plan["waves"][1]["pre_os_refresh_cmd"]
        assert "fix-phase69-audit-v90-64g" in pre_os_cmd, plan["waves"][1]
        assert "--ui-prebuilt" in pre_os_cmd and str(root / "work/raw10-xl-prebuild/libpong-ui18.dylib") in pre_os_cmd, pre_os_cmd
        assert "--audio-hal" in pre_os_cmd and str(root / "work/raw10-xl-prebuild/ZizhanAudio.driver") in pre_os_cmd, pre_os_cmd
        assert "--bt-dylib" in pre_os_cmd and str(root / "work/raw10-xl-prebuild/bt.dylib") in pre_os_cmd, pre_os_cmd
        assert "--init-prebuilt" in pre_os_cmd and str(root / "work/raw10-xl-prebuild/init") in pre_os_cmd, pre_os_cmd
        assert "--wifi-service" in pre_os_cmd and str(root / "work/raw10-xl-prebuild/wifi-service18") in pre_os_cmd, pre_os_cmd
        assert plan["waves"][1]["pre_os_refresh_dry_run_cmd"][-1] == "--dry-run", plan["waves"][1]
        assert plan["audio_hal"].endswith("work/raw10-xl-prebuild/ZizhanAudio.driver"), plan
        assert plan["bt_dylib"].endswith("work/raw10-xl-prebuild/bt.dylib"), plan
        assert plan["init_bin"].endswith("work/raw10-xl-prebuild/init"), plan
        assert plan["wifi_service"].endswith("work/raw10-xl-prebuild/wifi-service18"), plan
        assert "phase69-v58-default-silent" in plan["waves"][2]["image"], plan["waves"][2]
        assert plan["clean_reboot_policy"]["enabled"] is True, plan["clean_reboot_policy"]
        assert plan["clean_reboot_policy"]["lan_rescue_reboot_cmd"][-1] == "reboot"

        # Running --dry-run with --clean-reboot-after-abl must stay offline and report missing quintet cleanly
        dry = subprocess.run(
            [sys.executable, str(ORCH_PATH), "--src-root", str(root), "--dry-run", "--clean-reboot-after-abl"],
            capture_output=True, text=True, check=False,
        )
        assert dry.returncode == 1, dry.stdout
        dry_obj = json.loads(dry.stdout)
        assert dry_obj["plan"]["clean_reboot_policy"]["enabled"] is True, dry_obj
        assert "phase69-v58-o2-silent" in dry_obj["plan"]["waves"][0]["image"], dry_obj
        assert "phase69-v58-cam-silent" in dry_obj["plan"]["waves"][1]["image"], dry_obj
        assert "phase69-v58-default-silent" in dry_obj["plan"]["waves"][2]["image"], dry_obj
        errs = dry_obj["offline_preflight"]["errors"]
        assert any("ui_dylib_invalid" in e for e in errs), errs
        assert any("audio_hal_invalid" in e for e in errs), errs
        assert any("bt_dylib_invalid" in e for e in errs), errs
        assert any("init_bin_invalid" in e for e in errs), errs
        assert any("wifi_service_invalid" in e for e in errs), errs
        assert "wave2_os_refresh_dry_run" in dry_obj["offline_preflight"]["checks"], dry_obj["offline_preflight"]["checks"]

        # Running --run without --confirm-replugged MUST refuse with exit code 2
        cp = subprocess.run(
            [sys.executable, str(ORCH_PATH), "--src-root", str(root), "--run"],
            capture_output=True, text=True, check=False,
        )
        assert cp.returncode == 2, f"expected rc=2, got {cp.returncode}: {cp.stdout}\n{cp.stderr}"
        out = json.loads(cp.stdout)
        assert "REFUSED" in out.get("error", ""), out


def test_return_to_android_from_ios() -> None:
    """Offline regression tests for Wave 3 return_to_android_from_ios false-timeout fixes."""
    class FakeProc:
        def __init__(self, rc: int = 0, stdout: str = "", stderr: str = ""):
            self.returncode = rc
            self.stdout = stdout
            self.stderr = stderr

    with tempfile.TemporaryDirectory(prefix="post-replug-return-") as td:
        root = Path(td)
        (root / "logs").mkdir(parents=True, exist_ok=True)
        (root / "logs/phone-port.txt").write_text("8-3 2\n", encoding="utf-8")
        stock = root / "boot_b.stock.img"
        stock.write_bytes(b"ANDROID!")

        # Case 1: 1st `zctl reboot fastboot` fails transiently -> 2nd succeeds -> slow fastboot at 95s
        # after 1 bounded usbkick -> fastboot boot -> Android PASS.
        t_now = [0.0]
        kicks = [0]
        reboot_calls = [0]
        fb_boot_cmds: list[list[str]] = []

        def fake_clock() -> float:
            return t_now[0]

        def fake_sleep(dt: float) -> None:
            t_now[0] += float(dt)

        def fake_run(cmd: list[str], timeout: float = 30.0) -> FakeProc:
            if "reboot" in cmd and "fastboot" in cmd:
                reboot_calls[0] += 1
                if reboot_calls[0] == 1:
                    return FakeProc(1, "", "Connection timed out")
                return FakeProc(0, "rebooting -> fastboot\n", "")
            if cmd[0] == "fastboot" and "boot" in cmd:
                fb_boot_cmds.append(cmd)
                return FakeProc(0, "Sending 'boot.img' OKAY\nBooting OKAY\n", "")
            return FakeProc(0, "ok\n", "")

        def fake_fb_slow() -> list[str]:
            # Only enumerates after bounded usbkick AND > 90s (would fail old 85s timeout)
            return ["zizhan01"] if (kicks[0] >= 1 and t_now[0] >= 95.0) else []

        def fake_kick() -> tuple[bool, str]:
            kicks[0] += 1
            return True, "kicked"

        def fake_lan_after_boot() -> dict | None:
            return {"os": "android", "uptime_s": 22} if fb_boot_cmds else None

        res1 = orch.return_to_android_from_ios(
            src_root=root,
            stock_boot=stock,
            host="198.51.100.2",
            timeout_fastboot_s=140.0,
            timeout_android_s=30.0,
            kick_after_s=65.0,
            max_kicks=1,
            settle_s=1.0,
            poll_s=5.0,
            run_fn=fake_run,
            fastboot_devices_fn=fake_fb_slow,
            lan_status_fn=fake_lan_after_boot,
            usbkick_fn=fake_kick,
            clock_fn=fake_clock,
            sleep_fn=fake_sleep,
        )
        assert res1["return_android_ok"] is True, res1
        assert res1["return_via"] == "fastboot_stock_boot", res1
        assert res1["return_reboot_attempts"] == 2 and res1["return_reboot_rc"] == 0, res1
        assert res1["return_wait"]["kicks"] == 1 and kicks[0] == 1, res1
        assert fb_boot_cmds and "-s" in fb_boot_cmds[0] and "zizhan01" in fb_boot_cmds[0], fb_boot_cmds

        # Case 2: Phone landed directly in Android (LAN :8090 uptime_s=28) -> no false timeout
        t2 = [0.0]
        res2 = orch.return_to_android_from_ios(
            src_root=root,
            stock_boot=stock,
            host="198.51.100.2",
            timeout_fastboot_s=140.0,
            poll_s=5.0,
            settle_s=0.0,
            run_fn=lambda cmd, timeout=30.0: FakeProc(0, "rebooting -> fastboot\n", ""),
            fastboot_devices_fn=lambda: [],
            lan_status_fn=lambda: {"os": "android", "uptime_s": 28} if t2[0] >= 25.0 else None,
            usbkick_fn=lambda: (True, "should_not_kick"),
            clock_fn=lambda: t2[0],
            sleep_fn=lambda dt: t2.__setitem__(0, t2[0] + float(dt)),
        )
        assert res2["return_android_ok"] is True and res2["return_via"] == "direct_android", res2
        assert res2["return_wait"]["kicks"] == 0, res2

        # Case 3: Genuine timeout -> bounded 1x kick and honest fastboot_not_seen_on_return
        t3 = [0.0]
        k3 = [0]
        res3 = orch.return_to_android_from_ios(
            src_root=root,
            stock_boot=stock,
            host="198.51.100.2",
            timeout_fastboot_s=120.0,
            kick_after_s=60.0,
            max_kicks=1,
            poll_s=10.0,
            settle_s=0.0,
            run_fn=lambda cmd, timeout=30.0: FakeProc(0, "rebooting -> fastboot\n", ""),
            fastboot_devices_fn=lambda: [],
            lan_status_fn=lambda: None,
            usbkick_fn=lambda: (k3.__setitem__(0, k3[0] + 1) or (True, "kicked")),
            clock_fn=lambda: t3[0],
            sleep_fn=lambda dt: t3.__setitem__(0, t3[0] + float(dt)),
        )
        assert res3["return_android_ok"] is False and res3["return_error"] == "fastboot_not_seen_on_return", res3
        assert k3[0] == 1 and res3["return_wait"]["kicks"] == 1, res3


def main() -> int:
    test_cooldown_gate_policy()
    test_clean_reboot_after_abl_gate()
    test_stop_rule_on_no_fastboot()
    test_v61_du176_default_preset()
    test_plan_structure_and_run_refusal_without_confirm()
    test_return_to_android_from_ios()
    print(
        "PASS: post-replug-orchestrator (6/6 tests: 41m cooldown gate, ABL clean-reboot gate, "
        "NO_FASTBOOT/tier2 stop-rule, v61-du176-default dual-wave preset & SHA-256/handoff gate, "
        "v58 Wave 2 quintet plan & --confirm-replugged guard, "
        "return_to_android_from_ios false-timeout recovery)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
