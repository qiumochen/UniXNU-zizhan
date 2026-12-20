#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-43: Offline unit tests for `userland/service_policy18.py` opt-in telemetry throttle policy."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "userland"))
import service_policy18 as policy  # noqa: E402

_spec = importlib.util.spec_from_file_location("userland18_sp18", REPO / "userland/build-ipados18.py")
assert _spec and _spec.loader
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


class ServicePolicy18ThrottleTests(unittest.TestCase):
    def test_legacy_v1_policy_schema_and_identity_unchanged(self) -> None:
        os370 = policy.resolve(REPO / "configs/zizhan-22h374-os370-services.json", build.EXCLUDED18)
        self.assertEqual(set(os370.keys()), {"format", "name", "build", "excluded_jobs"})
        self.assertEqual(os370["excluded_jobs"], {})
        self.assertNotIn("throttled_jobs", os370)

        legacy = policy.resolve(None, build.EXCLUDED18)
        self.assertIn("com.apple.fairplayd.A2", legacy["excluded_jobs"])
        self.assertNotIn("throttled_jobs", legacy)

        # Unknown top-level keys remain strictly rejected
        with self.assertRaises(ValueError):
            policy.validate({**os370, "unexpected_key": 123})

    def test_throttled_jobs_validation_and_protected_core_guard(self) -> None:
        base = policy.resolve(REPO / "configs/zizhan-22h374-os370-services.json", build.EXCLUDED18)
        throttled = policy.with_telemetry_throttles(base, name="os370-telemetry-throttled")
        self.assertNotEqual(policy.identity(base), policy.identity(throttled))
        self.assertIn("com.apple.analyticsd", throttled["throttled_jobs"])
        self.assertEqual(throttled["throttled_jobs"]["com.apple.analyticsd"]["throttle_interval"], 300)
        self.assertIn("com.apple.audioanalyticsd", throttled["throttled_jobs"])
        self.assertIn("com.apple.osanalyticshelper", throttled["throttled_jobs"])

        # Protected core UI / app-launch / network / audio daemons can NEVER be throttled
        for core_label in (
            "com.apple.SpringBoard",
            "com.apple.backboardd",
            "com.apple.runningboardd",
            "com.apple.lsd",
            "com.apple.installd",
            "com.apple.wifid",
            "com.apple.audiomxd",
            "com.apple.containermanagerd",
            "com.apple.securityd",
        ):
            with self.subTest(core_label=core_label), self.assertRaisesRegex(ValueError, "protected core"):
                policy.validate({
                    **base,
                    "throttled_jobs": {core_label: {"throttle_interval": 300, "reason": "must fail"}},
                })

        # Invalid interval types/ranges, invalid labels, missing/empty reason, unknown subkeys
        bad_throttles = [
            {"../evil": {"throttle_interval": 300, "reason": "bad label"}},
            {"com.apple.analyticsd": {"throttle_interval": True, "reason": "bool not int"}},
            {"com.apple.analyticsd": {"throttle_interval": 5, "reason": "below min"}},
            {"com.apple.analyticsd": {"throttle_interval": 90000, "reason": "above max"}},
            {"com.apple.analyticsd": {"throttle_interval": 300, "reason": "   "}},
            {"com.apple.analyticsd": {"throttle_interval": 300, "reason": "ok", "extra": 1}},
            "not-a-dict",
        ]
        for bad in bad_throttles:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                policy.validate({**base, "throttled_jobs": bad})

    def test_apply_throttle_never_lowers_existing_and_stages_into_launchd_cache(self) -> None:
        base = policy.resolve(REPO / "configs/zizhan-22h374-os370-services.json", build.EXCLUDED18)
        throttled = policy.with_telemetry_throttles(base)

        # Does not lower an already larger ThrottleInterval
        high_job = {"Label": "com.apple.analyticsd", "ThrottleInterval": 600}
        self.assertIsNone(policy.apply_throttle_policy(high_job, throttled))
        self.assertEqual(high_job["ThrottleInterval"], 600)

        with tempfile.TemporaryDirectory(prefix="zizhan-sp18-") as td:
            root = Path(td) / "source"
            (root / "System/Library/xpc").mkdir(parents=True)
            (root / "System/Library/LaunchDaemons").mkdir(parents=True)
            (root / "System/Library/LaunchAngels").mkdir(parents=True)
            (root / "System/Library/xpc/launchd.plist").write_bytes(
                plistlib.dumps({"VersionNumber": 7, "LaunchDaemons": {}})
            )

            daemons = [
                (
                    "com.apple.analyticsd",
                    "/System/Library/PrivateFrameworks/CoreAnalytics.framework/Support/analyticsd",
                    {"MachServices": {"com.apple.analyticsd": True, "com.apple.analyticsd.messagetracer": True}},
                ),
                (
                    "com.apple.iomfb_fdr_loader",
                    "/usr/bin/IOMFB_FDR_Loader",
                    {"RunAtLoad": True},
                ),
                (
                    "com.apple.SpringBoard",
                    "/System/Library/CoreServices/SpringBoard.app/SpringBoard",
                    {"KeepAlive": True},
                ),
            ]
            for label, prog, extra in daemons:
                exe = root / prog.lstrip("/")
                exe.parent.mkdir(parents=True, exist_ok=True)
                exe.write_bytes(b"stub-macho")
                plist_obj = {"Label": label, "ProgramArguments": [prog], **extra}
                (root / f"System/Library/LaunchDaemons/{label}.plist").write_bytes(plistlib.dumps(plist_obj))

            out = Path(td) / "out"
            out.mkdir()
            build.jobs(root, root, out / "overlay", out, service_policy=throttled)

            cache = plistlib.loads((out / "overlay/System/Library/xpc/launchd.plist").read_bytes())
            ld = cache["LaunchDaemons"]
            an_path = "/System/Library/LaunchDaemons/com.apple.analyticsd.plist"
            fdr_path = "/System/Library/LaunchDaemons/com.apple.iomfb_fdr_loader.plist"
            sb_path = "/System/Library/LaunchDaemons/com.apple.SpringBoard.plist"

            # analyticsd stays present with MachServices intact, only ThrottleInterval raised to 300
            self.assertIn(an_path, ld)
            self.assertEqual(ld[an_path]["ThrottleInterval"], 300)
            self.assertTrue(ld[an_path]["MachServices"]["com.apple.analyticsd"])
            an_file = plistlib.loads((out / "overlay" / an_path.lstrip("/")).read_bytes())
            self.assertEqual(an_file, ld[an_path])

            # iomfb_fdr_loader and SpringBoard remain completely untouched
            self.assertIn(fdr_path, ld)
            self.assertNotIn("ThrottleInterval", ld[fdr_path])
            self.assertIn(sb_path, ld)
            self.assertNotIn("ThrottleInterval", ld[sb_path])

            report = json.loads((out / "jobs-report.json").read_text())
            self.assertEqual(report["service_policy_sha256"], policy.identity(throttled))
            an_rec = [r for r in report["jobs"] if r["label"] == "com.apple.analyticsd"][0]
            self.assertTrue(
                any(ch.get("key") == "ThrottleInterval" and ch.get("value") == 300 for ch in an_rec["ipados18_changes"])
            )

    def test_evaluate_daemon_exits_matches_empirical_gate_triage(self) -> None:
        events = [
            {"label": "com.apple.analyticsd", "reason": "SIGSEGV"},
            {"label": "com.apple.analyticsd", "reason": "SIGSEGV"},
            {"label": "com.apple.analyticsd", "reason": "throttle"},
            {"label": "com.apple.iomfb_fdr_loader", "reason": "exit(1)"},
            {"label": "com.apple.SpringBoard", "reason": "SIGABRT"},
            {"label": "com.apple.unknown_helper", "reason": "SIGKILL"},
        ]
        res = policy.evaluate_daemon_exits(events)
        self.assertEqual(res["com.apple.analyticsd"]["action"], "throttle_keep_service")
        self.assertEqual(res["com.apple.analyticsd"]["recommended_throttle_interval"], 300)
        self.assertEqual(res["com.apple.analyticsd"]["total"], 3)
        self.assertEqual(res["com.apple.iomfb_fdr_loader"]["action"], "ignore_harmless_oneshot")
        self.assertIsNone(res["com.apple.iomfb_fdr_loader"]["recommended_throttle_interval"])
        self.assertEqual(res["com.apple.SpringBoard"]["action"], "protected_core_do_not_throttle")
        self.assertEqual(res["com.apple.unknown_helper"]["action"], "investigate_before_policy_change")


if __name__ == "__main__":
    unittest.main()
