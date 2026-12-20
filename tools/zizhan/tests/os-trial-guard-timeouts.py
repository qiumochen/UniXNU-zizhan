#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #44: os-trial-edit.py pre-flight guard / reboot helpers must be bounded when adb or a child hangs.

Before the hardening `guard()` ran `adb shell dumpsys battery` and `adb-visible.sh` with no timeout, and the
post-install reboot helpers waited forever on lan-rescue.py / wait-android.py: one wedged adb daemon froze an
unattended OS-trial round. Everything runs offline against fake `adb` shell scripts.
"""
from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import time
import types
import unittest

REPO = Path(__file__).resolve().parents[3]
MOD_PATH = REPO / "tools/zizhan/mac/os-trial-edit.py"


def _load():
    spec = importlib.util.spec_from_file_location("os_trial_edit_guard_timeouts", MOD_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _script(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class OsTrialGuardTimeoutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load()
        self._td = tempfile.TemporaryDirectory(prefix="zizhan-ostrial-guard-")
        self.td = Path(self._td.name)
        self._old_adb = os.environ.get("ADB_BIN")
        self._real_run = subprocess.run
        # adb-visible.sh is the only call the tests replace: it needs a real phone otherwise.
        self.visible_rc = 0

        def run(cmd, **kw):
            if isinstance(cmd, list) and cmd and cmd[0] == "bash":
                return types.SimpleNamespace(returncode=self.visible_rc)
            return self._real_run(cmd, **kw)

        self.mod.subprocess.run = run

    def tearDown(self) -> None:
        self.mod.subprocess.run = self._real_run
        if self._old_adb is None:
            os.environ.pop("ADB_BIN", None)
        else:
            os.environ["ADB_BIN"] = self._old_adb
        self._td.cleanup()

    def test_guard_is_bounded_when_battery_query_hangs(self) -> None:
        os.environ["ADB_BIN"] = str(_script(self.td / "adb-hang", "sleep 30"))
        self.mod.GUARD_ADB_TIMEOUT_S = 0.6
        t0 = time.monotonic()
        with self.assertRaises(SystemExit) as cm:
            self.mod.guard()
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertIn("TimeoutExpired", str(cm.exception.code))

    def test_guard_missing_adb_is_a_message_not_a_traceback(self) -> None:
        os.environ["ADB_BIN"] = str(self.td / "no-such-adb")
        with self.assertRaises(SystemExit) as cm:
            self.mod.guard()
        self.assertIn("FileNotFoundError", str(cm.exception.code))

    def test_guard_adb_visible_timeout_and_rc(self) -> None:
        def hang(cmd, **kw):
            if cmd and cmd[0] == "bash":
                raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 0))
            return self._real_run(cmd, **kw)

        self.mod.subprocess.run = hang
        with self.assertRaises(SystemExit) as cm:
            self.mod.guard()
        self.assertIn("timed out", str(cm.exception.code))
        self.mod.subprocess.run = self._real_run
        # adb-visible.sh non-zero stays the old "device required" exit
        self.visible_rc = 1

        def run(cmd, **kw):
            if cmd and cmd[0] == "bash":
                return types.SimpleNamespace(returncode=1)
            return self._real_run(cmd, **kw)

        self.mod.subprocess.run = run
        with self.assertRaises(SystemExit) as cm2:
            self.mod.guard()
        self.assertEqual(cm2.exception.code, "Android adb device required")

    def test_guard_passes_with_healthy_adb_and_cool_battery(self) -> None:
        os.environ["ADB_BIN"] = str(_script(self.td / "adb-ok", 'echo "  temperature: 290"'))
        self.mod.GUARD_ADB_TIMEOUT_S = 5.0
        # no ACTIVE_DEVICE_WRITERS among this machine's processes is not guaranteed; stub the process listing
        real_co = self.mod.subprocess.check_output
        self.mod.subprocess.check_output = lambda cmd, **kw: "launchd\n"
        try:
            self.mod.guard()
        finally:
            self.mod.subprocess.check_output = real_co

    def test_reboot_helpers_are_bounded(self) -> None:
        # the helpers run `sys.executable <script>`, so the hanging stub is a python file that sleeps
        pyhang = self.td / "hang_py.py"
        pyhang.write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        self.mod.REBOOT_SCRIPT_TIMEOUT_S = 0.6
        t0 = time.monotonic()
        self.assertEqual(self.mod.reboot_android_for_clean_usb_cooldown(pyhang), 124)
        self.assertLess(time.monotonic() - t0, 10.0)
        ok = self.td / "ok.py"
        ok.write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.mod.WAIT_ANDROID_OUTER_TIMEOUT_S = 0.6
        t0 = time.monotonic()
        self.assertEqual(self.mod.reboot_android_for_clean_usb_cooldown(ok, wait_android_script=pyhang, wait_fresh=True), 124)
        self.assertLess(time.monotonic() - t0, 10.0)
        # a healthy wait still returns its own exit status
        self.assertEqual(self.mod.reboot_android_for_clean_usb_cooldown(ok, wait_android_script=ok, wait_fresh=True), 0)


if __name__ == "__main__":
    unittest.main()
