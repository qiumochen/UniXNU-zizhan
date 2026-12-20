#!/usr/bin/env python3
"""Regress completion races without a phone or real sleeping."""
import importlib.util
from pathlib import Path
import subprocess
from types import SimpleNamespace
import unittest

spec = importlib.util.spec_from_file_location(
    "wait_android", Path(__file__).resolve().parents[1] / "mac/wait-android.py")
wait = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wait)


class Clock:
    value = 0

    def now(self):
        return self.value

    def sleep(self, seconds):
        assert seconds > 0
        self.value += seconds


class WaitAndroidTests(unittest.TestCase):
    def execute(self, handler, timeout=12):
        clock = Clock()
        calls = []

        def run(args, **kwargs):
            self.assertGreater(kwargs["timeout"], 0)
            self.assertLessEqual(kwargs["timeout"], min(6, timeout - clock.now()))
            calls.append(args[1:])
            return handler(args[1:], clock)

        result = wait.wait_android(timeout=timeout, interval=3, run=run,
                                   clock=clock.now, sleep=clock.sleep)
        return result, calls

    def test_adb_ready_precedes_framework_complete(self):
        replies = iter(["", "0", "1"])

        def handler(args, _):
            value = (next(replies) if args[-1] == "sys.boot_completed" else
                     "zizhan" if args[-1] == "ro.product.device" else "device")
            return SimpleNamespace(returncode=0, stdout=value)

        result, calls = self.execute(handler)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["elapsed_seconds"], 6)
        self.assertEqual(len(calls), 9)

    def test_foreign_product_is_terminal_and_not_completed(self):
        result, calls = self.execute(lambda args, _: SimpleNamespace(
            returncode=0, stdout="device" if args == ["get-state"] else "pong"))
        self.assertEqual(result["reason"], "unexpected-product")
        self.assertFalse(any(call[-1] == "sys.boot_completed" for call in calls))

    def test_missing_transport_is_bounded_and_read_only(self):
        result, calls = self.execute(lambda *_: SimpleNamespace(returncode=1, stdout=""))
        self.assertEqual(result["reason"], "android-completion-timeout")
        self.assertEqual(result["elapsed_seconds"], 12)
        self.assertTrue(all(call == ["get-state"] for call in calls))

    def test_command_timeout_is_not_success(self):
        def handler(args, clock):
            clock.value += min(6, 12 - clock.now())
            raise subprocess.TimeoutExpired(args, 6)

        result, _ = self.execute(handler)
        self.assertEqual(result["status"], "FAIL")
        self.assertLessEqual(result["elapsed_seconds"], 12)

    def test_completion_after_global_deadline_is_not_success(self):
        def handler(args, clock):
            if args[-1] == "sys.boot_completed":
                clock.value = 12
            return SimpleNamespace(returncode=0, stdout=(
                "device" if args == ["get-state"] else
                "zizhan" if args[-1] == "ro.product.device" else "1"))

        result, _ = self.execute(handler)
        self.assertEqual(result["status"], "FAIL")
        self.assertEqual(result["elapsed_seconds"], 12)

    def test_invalid_time_limits_rejected_before_queries(self):
        for timeout in (0, -1, 301, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                wait.wait_android(timeout=timeout, run=lambda *_: self.fail("queried"))
        for bad_up in (0, -5, float("inf"), float("nan")):
            with self.subTest(max_uptime=bad_up), self.assertRaises(ValueError):
                wait.wait_android(timeout=12, max_uptime=bad_up, run=lambda *_: self.fail("queried"))

    def test_du526_max_uptime_rejects_stale_pre_reboot_session(self):
        """After an async LAN reboot, wait_android(--max-uptime 60) must reject the old uptime=91s
        session and pass only once the fresh post-reboot Android session reports uptime < 60s."""
        clock = Clock()
        phases = iter([
            # Attempt 1: still pre-reboot Android (uptime 91.4s >= 60s)
            ("device", "zizhan", "1", "91.42 400.10"),
            # Attempt 2: offline during reboot
            (None, None, None, None),
            # Attempt 3: fresh post-reboot Android (uptime 18.2s < 60s)
            ("device", "zizhan", "1", "18.20 70.00"),
        ])
        cur = {"tuple": None}

        def run(args, **kwargs):
            cmd = args[1:]
            if cmd == ["get-state"]:
                cur["tuple"] = next(phases)
                st = cur["tuple"][0]
                return SimpleNamespace(returncode=0 if st else 1, stdout=st or "")
            if cmd[-1] == "ro.product.device":
                return SimpleNamespace(returncode=0, stdout=cur["tuple"][1] or "")
            if cmd[-1] == "sys.boot_completed":
                return SimpleNamespace(returncode=0, stdout=cur["tuple"][2] or "")
            if cmd[-1] == "/proc/uptime":
                return SimpleNamespace(returncode=0, stdout=cur["tuple"][3] or "")
            return SimpleNamespace(returncode=1, stdout="")

        result = wait.wait_android(timeout=20, interval=3, max_uptime=60,
                                   run=run, clock=clock.now, sleep=clock.sleep)
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(result["observations"][0]["uptime_s"], 91.42)
        self.assertEqual(result["observations"][2]["uptime_s"], 18.20)

    def test_uat14_menu_grace_extends_deadline_and_validates_bounds(self):
        """UAT-14: 10 s boot_b dual-boot countdown menu needs +15 s grace so reboot-to-Android does not time out."""
        for bad_grace in (-1, 61, float("inf"), float("nan")):
            with self.subTest(menu_grace=bad_grace), self.assertRaises(ValueError):
                wait.wait_android(timeout=12, menu_grace=bad_grace, run=lambda *_: self.fail("queried"))

        # Android completes at t=21 (10 s boot_b menu + 11 s boot): fails at timeout=12 without grace,
        # passes with menu_grace=15 (effective deadline 27 s).
        def make_handler(clock):
            def run(args, **kwargs):
                cmd = args[1:]
                if clock.now() < 21:
                    return SimpleNamespace(returncode=1, stdout="")
                if cmd == ["get-state"]:
                    return SimpleNamespace(returncode=0, stdout="device")
                if cmd[-1] == "ro.product.device":
                    return SimpleNamespace(returncode=0, stdout="zizhan")
                if cmd[-1] == "sys.boot_completed":
                    return SimpleNamespace(returncode=0, stdout="1")
                return SimpleNamespace(returncode=1, stdout="")
            return run

        c_no_grace = Clock()
        r_fail = wait.wait_android(timeout=12, interval=3, menu_grace=0,
                                   run=make_handler(c_no_grace), clock=c_no_grace.now, sleep=c_no_grace.sleep)
        self.assertEqual(r_fail["status"], "FAIL")
        self.assertEqual(r_fail["elapsed_seconds"], 12)
        self.assertEqual(r_fail["menu_grace_seconds"], 0)
        self.assertEqual(r_fail["effective_timeout_seconds"], 12)

        c_grace = Clock()
        r_ok = wait.wait_android(timeout=12, interval=3, menu_grace=15,
                                 run=make_handler(c_grace), clock=c_grace.now, sleep=c_grace.sleep)
        self.assertEqual(r_ok["status"], "PASS")
        self.assertEqual(r_ok["elapsed_seconds"], 21)
        self.assertEqual(r_ok["menu_grace_seconds"], 15)
        self.assertEqual(r_ok["effective_timeout_seconds"], 27)

        # Verify default CLI grace resolver respects env override and bounds
        self.assertEqual(wait.resolve_default_menu_grace_s({}), 15.0)
        self.assertEqual(wait.resolve_default_menu_grace_s({"ZIZHAN_BOOT_MENU_GRACE_S": "20"}), 20.0)
        self.assertEqual(wait.resolve_default_menu_grace_s({"ZIZHAN_BOOT_MENU_GRACE_S": "0"}), 0.0)
        for bad_env in ("-1", "90", "nan", "abc"):
            with self.subTest(bad_env=bad_env), self.assertRaises(ValueError):
                wait.resolve_default_menu_grace_s({"ZIZHAN_BOOT_MENU_GRACE_S": bad_env})


if __name__ == "__main__":
    unittest.main()
