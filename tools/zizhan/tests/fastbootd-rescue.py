#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-13: Offline unit tests for tools/zizhan/mac/fastbootd-rescue.py (readonly inspect & gated rescue)."""
from __future__ import annotations

from contextlib import redirect_stdout
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]


def _load_mod():
    spec = importlib.util.spec_from_file_location(
        "zizhan_fastbootd_rescue", ROOT / "tools/zizhan/mac/fastbootd-rescue.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FAKE_FASTBOOT_SCRIPT = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

state_path = Path(os.environ["FAKE_FB_STATE"])
log_path = Path(os.environ["FAKE_FB_LOG"])

args = sys.argv[1:]
serial = None
if len(args) >= 2 and args[0] == "-s":
    serial = args[1]
    args = args[2:]

with log_path.open("a", encoding="utf-8") as lf:
    lf.write(json.dumps({"serial": serial, "args": args}) + "\n")

state = json.loads(state_path.read_text(encoding="utf-8"))

if args == ["devices"]:
    for dev in state.get("devices", []):
        print(f"{dev}\tfastboot")
    sys.exit(0)

if len(args) == 2 and args[0] == "getvar":
    var = args[1]
    if var == "is-userspace" and state.get("userspace_countdown", 0) > 0:
        state["userspace_countdown"] -= 1
        if state["userspace_countdown"] == 0:
            state["vars"]["is-userspace"] = "yes"
        state_path.write_text(json.dumps(state), encoding="utf-8")
    val = state.get("vars", {}).get(var)
    if val is None:
        print(f"FAILED (remote: 'Variable {var} not found')", file=sys.stderr)
        sys.exit(1)
    # Real fastboot prints getvar output to stderr
    print(f"{var}: {val}", file=sys.stderr)
    print("Finished. Total time: 0.001s", file=sys.stderr)
    sys.exit(0)

if len(args) == 2 and args[0] == "set_active":
    slot = args[1]
    state["vars"]["current-slot"] = slot
    state["vars"][f"slot-unbootable:{slot}"] = "no"
    state["vars"][f"slot-retry-count:{slot}"] = "7"
    state_path.write_text(json.dumps(state), encoding="utf-8")
    print(f"Setting current slot to '{slot}'                        OKAY [  0.002s]", file=sys.stderr)
    sys.exit(0)

print(f"UNHANDLED_FAKE_FASTBOOT: {args}", file=sys.stderr)
sys.exit(1)
'''


FAKE_ADB_SCRIPT = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

state_path = Path(os.environ["FAKE_FB_STATE"])
log_path = Path(os.environ["FAKE_ADB_LOG"])

args = sys.argv[1:]
with log_path.open("a", encoding="utf-8") as lf:
    lf.write(json.dumps({"args": args}) + "\n")

state = json.loads(state_path.read_text(encoding="utf-8"))

if args == ["devices"]:
    print("List of devices attached")
    for serial, st in state.get("adb_devices", []):
        print(f"{serial}\t{st}")
    sys.exit(0)

if len(args) >= 2 and args[-2:] == ["reboot", "fastboot"]:
    state["userspace_countdown"] = 2
    state["vars"]["is-userspace"] = None
    state_path.write_text(json.dumps(state), encoding="utf-8")
    sys.exit(0)

print(f"UNHANDLED_FAKE_ADB: {args}", file=sys.stderr)
sys.exit(1)
'''


class FastbootdRescueTests(unittest.TestCase):
    def _setup_fakes(self, base: Path, initial_state: dict) -> tuple[Path, Path, Path, Path, Path]:
        state_file = base / "fb-state.json"
        state_file.write_text(json.dumps(initial_state), encoding="utf-8")
        fb_log = base / "fb-log.jsonl"
        adb_log = base / "adb-log.jsonl"
        fake_fb = base / "fake-fastboot.py"
        fake_adb = base / "fake-adb.py"
        fake_fb.write_text(FAKE_FASTBOOT_SCRIPT, encoding="utf-8")
        fake_adb.write_text(FAKE_ADB_SCRIPT, encoding="utf-8")
        fake_fb.chmod(fake_fb.stat().st_mode | stat.S_IXUSR)
        fake_adb.chmod(fake_adb.stat().st_mode | stat.S_IXUSR)
        return fake_fb, fake_adb, state_file, fb_log, adb_log

    def _with_env(self, state_file: Path, fb_log: Path, adb_log: Path):
        keys = ("FAKE_FB_STATE", "FAKE_FB_LOG", "FAKE_ADB_LOG")
        saved = {k: os.environ.get(k) for k in keys}
        os.environ["FAKE_FB_STATE"] = str(state_file)
        os.environ["FAKE_FB_LOG"] = str(fb_log)
        os.environ["FAKE_ADB_LOG"] = str(adb_log)

        def restore():
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

        return restore

    def test_readonly_inspect_detects_slot_unbootable_without_mutations(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-fb-inspect-") as td:
            base = Path(td)
            state = {
                "devices": ["mockdev01"],
                "vars": {
                    "is-userspace": "yes",
                    "current-slot": "b",
                    "slot-successful:a": "yes",
                    "slot-successful:b": "no",
                    "slot-unbootable:a": "no",
                    "slot-unbootable:b": "yes",
                    "slot-retry-count:a": "7",
                    "slot-retry-count:b": "0",
                    "product": "zizhan",
                },
            }
            fake_fb, _, state_file, fb_log, adb_log = self._setup_fakes(base, state)
            restore = self._with_env(state_file, fb_log, adb_log)
            try:
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = mod.main(["--fastboot-bin", str(fake_fb), "-s", "mockdev01"])
                self.assertEqual(rc, 0)
                report = json.loads(buf.getvalue())
                self.assertTrue(report["readonly"])
                self.assertEqual(report["mode"], "inspect")
                self.assertEqual(report["fastboot_mode"], "fastbootd_userspace")
                self.assertTrue(report["is_userspace"])
                self.assertFalse(report["healthy"])
                self.assertIn("slot_unbootable:b", report["anomalies"])
                self.assertIn("current_slot_unbootable:b", report["anomalies"])
                self.assertIn("slot_retry_exhausted:b", report["anomalies"])
                self.assertTrue(any("--repair-active-slot b" in r for r in report["recommendations"]))

                # Verify strictly read-only commands were executed
                logs = [json.loads(ln) for ln in fb_log.read_text(encoding="utf-8").splitlines()]
                verbs = [entry["args"][0] for entry in logs]
                self.assertTrue(all(v in ("devices", "getvar") for v in verbs))
                self.assertNotIn("set_active", verbs)
            finally:
                restore()

    def test_repair_slot_rejects_abl_bootloader_and_missing_gates_then_succeeds_when_gated(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-fb-repair-") as td:
            base = Path(td)
            # 1. ABL bootloader (is-userspace == no) MUST be rejected even with all user gates
            abl_state = {
                "devices": ["mockdev01"],
                "vars": {
                    "is-userspace": "no",
                    "current-slot": "a",
                    "slot-successful:a": "yes",
                    "slot-successful:b": "no",
                    "slot-unbootable:a": "no",
                    "slot-unbootable:b": "yes",
                    "slot-retry-count:a": "7",
                    "slot-retry-count:b": "0",
                    "product": "zizhan",
                },
            }
            fake_fb, _, state_file, fb_log, adb_log = self._setup_fakes(base, abl_state)
            restore = self._with_env(state_file, fb_log, adb_log)
            try:
                with self.assertRaisesRegex(ValueError, "REPAIR_SLOT_REQUIRES_USERSPACE_FASTBOOTD"):
                    mod.repair_active_slot(
                        "b",
                        authorize_slot_repair=True,
                        fastboot_bin=str(fake_fb),
                        env={"ZIZHAN_USER_PRESENT": "yes"},
                    )
                logs = [json.loads(ln) for ln in fb_log.read_text(encoding="utf-8").splitlines()]
                self.assertFalse(any(e["args"][0] == "set_active" for e in logs))

                # 2. Switch mock to Linux userspace fastbootd (is-userspace == yes)
                abl_state["vars"]["is-userspace"] = "yes"
                state_file.write_text(json.dumps(abl_state), encoding="utf-8")
                fb_log.write_text("", encoding="utf-8")

                # Missing ZIZHAN_USER_PRESENT=yes -> refused BEFORE calling fastboot
                with self.assertRaisesRegex(PermissionError, "REPAIR_SLOT_REQUIRES_USER_PRESENT"):
                    mod.repair_active_slot(
                        "b",
                        authorize_slot_repair=True,
                        fastboot_bin=str(fake_fb),
                        env={"ZIZHAN_USER_PRESENT": "no"},
                    )
                self.assertEqual(fb_log.read_text(encoding="utf-8"), "")

                # Missing --authorize-slot-repair -> refused BEFORE calling fastboot
                with self.assertRaisesRegex(PermissionError, "REPAIR_SLOT_REQUIRES_AUTHORIZATION"):
                    mod.repair_active_slot(
                        "b",
                        authorize_slot_repair=False,
                        fastboot_bin=str(fake_fb),
                        env={"ZIZHAN_USER_PRESENT": "yes"},
                    )
                self.assertEqual(fb_log.read_text(encoding="utf-8"), "")

                # All 3 gates satisfied -> executes set_active b and verifies post-state
                res = mod.repair_active_slot(
                    "b",
                    authorize_slot_repair=True,
                    fastboot_bin=str(fake_fb),
                    env={"ZIZHAN_USER_PRESENT": "yes"},
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["target_slot"], "b")
                self.assertEqual(res["before"]["current_slot"], "a")
                self.assertEqual(res["after"]["current_slot"], "b")
                self.assertEqual(res["after"]["slots"]["b"]["unbootable"], "no")
                logs = [json.loads(ln) for ln in fb_log.read_text(encoding="utf-8").splitlines()]
                self.assertTrue(any(e["args"] == ["set_active", "b"] for e in logs))
            finally:
                restore()

    def test_enter_from_adb_requires_confirmation_and_polls_userspace(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-fb-enter-") as td:
            base = Path(td)
            state = {
                "adb_devices": [("mockdev01", "recovery")],
                "devices": ["mockdev01"],
                "vars": {
                    "is-userspace": None,
                    "current-slot": "b",
                    "slot-successful:a": "yes",
                    "slot-successful:b": "yes",
                    "slot-unbootable:a": "no",
                    "slot-unbootable:b": "no",
                    "slot-retry-count:a": "7",
                    "slot-retry-count:b": "7",
                    "product": "zizhan",
                },
            }
            fake_fb, fake_adb, state_file, fb_log, adb_log = self._setup_fakes(base, state)
            restore = self._with_env(state_file, fb_log, adb_log)
            try:
                # Without --confirm-enter-fastbootd -> refused with zero adb/fastboot calls
                with self.assertRaisesRegex(PermissionError, "ENTER_FASTBOOTD_REQUIRES_CONFIRMATION"):
                    mod.enter_fastbootd_from_adb(
                        confirm_enter=False,
                        adb_bin=str(fake_adb),
                        fastboot_bin=str(fake_fb),
                    )
                self.assertFalse(adb_log.exists())
                self.assertFalse(fb_log.exists())

                # With explicit confirmation -> runs adb reboot fastboot and polls until is-userspace == yes
                res = mod.enter_fastbootd_from_adb(
                    confirm_enter=True,
                    adb_bin=str(fake_adb),
                    fastboot_bin=str(fake_fb),
                    wait_timeout_s=5.0,
                    poll_interval_s=0.01,
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["mode"], "enter_from_adb")
                self.assertEqual(res["poll_attempts"], 2)
                self.assertTrue(res["inspect"]["is_userspace"])
                self.assertTrue(res["inspect"]["healthy"])

                adb_cmds = [json.loads(ln)["args"] for ln in adb_log.read_text(encoding="utf-8").splitlines()]
                self.assertIn(["-s", "mockdev01", "reboot", "fastboot"], adb_cmds)
            finally:
                restore()

    def test_permanently_blocks_all_flash_erase_format_actions(self):
        mod = _load_mod()
        with tempfile.TemporaryDirectory(prefix="zizhan-fb-block-") as td:
            base = Path(td)
            state = {"devices": ["mockdev01"], "vars": {"is-userspace": "yes"}}
            fake_fb, _, state_file, fb_log, adb_log = self._setup_fakes(base, state)
            restore = self._with_env(state_file, fb_log, adb_log)
            try:
                forbidden_cmds = [
                    ["flash", "boot_b", "boot.img"],
                    ["flash", "recovery_b", "rec.img"],
                    ["flashall"],
                    ["update", "ota.zip"],
                    ["erase", "userdata"],
                    ["format", "userdata"],
                    ["oem", "unlock"],
                    ["flashing", "unlock"],
                    ["boot", "boot.img"],
                    ["-s", "mockdev01", "flash", "boot_a", "x.img"],
                ]
                for cmd in forbidden_cmds:
                    with self.assertRaisesRegex(PermissionError, "FORBIDDEN_FASTBOOT_WRITE_ACTION"):
                        mod.run_fastboot(cmd, fastboot_bin=str(fake_fb))
                # Zero invocations of fastboot binary must occur
                self.assertFalse(fb_log.exists())
            finally:
                restore()


if __name__ == "__main__":
    unittest.main()
