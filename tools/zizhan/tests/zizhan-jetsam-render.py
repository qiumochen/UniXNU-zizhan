#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""zizhan F-01/F-03a: render-client and launch-angel Jetsam overrides (userland/zizhan_jetsam18.py).

Replays the 12-02 attended watermarks without a phone: SBRendererService 16 MB (inactive hard),
WebKit GPU 300 MB, MediaRemoteUI / InputUI 6 MB (angels loaded as daemons)."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "userland"))
import service_policy18 as policy  # noqa: E402
import zizhan_jetsam18 as zj  # noqa: E402

_spec = importlib.util.spec_from_file_location("userland18_jetsam", ROOT / "userland/build-ipados18.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


def stock_like() -> dict:
    """The relevant 22H374 J171 entries (values as shipped)."""
    return {
        "Version4": {
            "Daemon": {"Default": {"Global": {}}, "Override": {
                "Global": {"ActiveSoftMemoryLimit": 6, "InactiveHardMemoryLimit": 6, "ThreadLimit": 32,
                           "JetsamPriority": 40, "LogicalWritesLimit": 1024, "EnergyEfficiencyMode": "Efficient"},
                "com.apple.audiomxd": {"InactiveHardMemoryLimit": 50, "ActiveSoftMemoryLimit": 200,
                                       "ThreadLimit": 75, "JetsamPriority": 140},
            }},
            "Angel": {"Default": {"Global": {}}, "Override": {
                "Global": {"ActiveSoftMemoryLimit": 6, "LogicalWritesLimit": 1024, "InactiveSoftMemoryLimit": 6,
                           "ThreadLimit": 512, "EnablePressuredExit": False},
                "com.apple.MediaRemoteUI": {"ActiveSoftMemoryLimit": 150, "InactiveSoftMemoryLimit": 150},
                "com.apple.InputUI": {"ActiveSoftMemoryLimit": 120, "InactiveSoftMemoryLimit": 120},
            }},
            "XPCService": {"Default": {"Global": {}}, "Override": {
                "Global": {"InactiveHardMemoryLimit": 6, "ActiveSoftMemoryLimit": 6, "ThreadLimit": 32},
                "com.apple.springboard.SBRendererService": {"ActiveSoftMemoryLimit": 300,
                                                            "InactiveHardMemoryLimit": 16},
                "com.apple.WebKit.GPU": {"ActiveSoftMemoryLimit": 300, "JetsamPriority": 90,
                                         "InactiveHardMemoryLimit": 300},
                "com.apple.WebKit.WebContent": {"InactiveHardMemoryLimit": -1, "ActiveSoftMemoryLimit": -1},
            }},
            "Extension": {"Default": {"Global": {}}, "Override": {
                "com.apple.web-browser-engine.gpu": {"InactiveHardMemoryLimit": 300, "ActiveSoftMemoryLimit": 300,
                                                     "ActiveHardMemoryLimit": -1, "JetsamPriority": 90},
            }},
        }
    }


class RenderJetsamTests(unittest.TestCase):
    def test_render_clients_raised_from_1202_watermarks(self):
        jp = stock_like()
        report = zj.apply(jp)
        v4 = jp["Version4"]
        sbr = v4["XPCService"]["Override"]["com.apple.springboard.SBRendererService"]
        # 16 MB inactive hard limit killed it after Control Center closed (EXC_RESOURCE then PERPROCESSLIMIT).
        self.assertGreaterEqual(sbr["InactiveHardMemoryLimit"], 384)
        self.assertGreater(sbr["InactiveHardMemoryLimit"], 16)
        self.assertGreaterEqual(sbr["ActiveSoftMemoryLimit"], 768)
        gpu = v4["XPCService"]["Override"]["com.apple.WebKit.GPU"]
        self.assertGreater(gpu["ActiveSoftMemoryLimit"], 300)
        self.assertGreater(gpu["InactiveHardMemoryLimit"], 300)
        self.assertEqual(gpu["JetsamPriority"], 90)
        ext = v4["Extension"]["Override"]["com.apple.web-browser-engine.gpu"]
        self.assertGreater(ext["ActiveSoftMemoryLimit"], 300)
        self.assertEqual(ext["ActiveHardMemoryLimit"], -1)
        # Unrelated entries untouched.
        self.assertEqual(v4["XPCService"]["Override"]["com.apple.WebKit.WebContent"]["InactiveHardMemoryLimit"], -1)
        self.assertEqual(v4["Daemon"]["Override"]["com.apple.audiomxd"]["InactiveHardMemoryLimit"], 50)
        self.assertEqual(v4["Daemon"]["Override"]["com.apple.pluginkit.pkreporter"]["ActiveSoftMemoryLimit"], 32)
        self.assertEqual(v4["Daemon"]["Override"]["com.apple.pluginkit.pkreporter"]["InactiveHardMemoryLimit"], 24)
        self.assertEqual(v4["Daemon"]["Override"]["Global"]["InactiveHardMemoryLimit"], 6)
        self.assertIn("XPCService/com.apple.springboard.SBRendererService", report["render"])

    def test_angels_mirrored_into_daemon_section(self):
        jp = stock_like()
        report = zj.apply(jp, angel_labels=["com.apple.PosterBoard"])
        daemon = jp["Version4"]["Daemon"]["Override"]
        mrui = daemon["com.apple.MediaRemoteUI"]
        # Killed twice at the Daemon Global 6 MB; now its (raised) Angel policy with an explicit hard limit.
        self.assertGreaterEqual(mrui["ActiveSoftMemoryLimit"], 300)
        self.assertGreaterEqual(mrui["InactiveHardMemoryLimit"], 300)
        self.assertEqual(mrui["ThreadLimit"], 512)
        self.assertIs(mrui["EnablePressuredExit"], False)
        inputui = daemon["com.apple.InputUI"]
        self.assertEqual(inputui["ActiveSoftMemoryLimit"], 120)
        self.assertEqual(inputui["InactiveHardMemoryLimit"], 120)
        # An angel without its own entry gets the Angel Global policy (same 6 MB, angel thread limit).
        poster = daemon["com.apple.PosterBoard"]
        self.assertEqual(poster["ThreadLimit"], 512)
        self.assertEqual(poster["InactiveHardMemoryLimit"], 6)
        self.assertNotIn("Global", report["angels"])
        self.assertEqual(sorted(report["angels"]), ["com.apple.InputUI", "com.apple.MediaRemoteUI",
                                                     "com.apple.PosterBoard"])
        # Angel section itself keeps (and raises) MediaRemoteUI for the case launchd does classify it as an angel.
        self.assertEqual(jp["Version4"]["Angel"]["Override"]["com.apple.MediaRemoteUI"]["ActiveSoftMemoryLimit"], 300)

    def test_never_shrinks_and_idempotent(self):
        jp = stock_like()
        ov = jp["Version4"]["XPCService"]["Override"]
        ov["com.apple.WebKit.GPU"]["ActiveSoftMemoryLimit"] = -1
        ov["com.apple.springboard.SBRendererService"]["InactiveHardMemoryLimit"] = 2048
        jp["Version4"]["Daemon"]["Override"]["com.apple.InputUI"] = {"ActiveSoftMemoryLimit": 999}
        zj.apply(jp)
        once = plistlib.dumps(jp)
        zj.apply(jp)
        self.assertEqual(once, plistlib.dumps(jp))
        self.assertEqual(ov["com.apple.WebKit.GPU"]["ActiveSoftMemoryLimit"], -1)
        self.assertEqual(ov["com.apple.springboard.SBRendererService"]["InactiveHardMemoryLimit"], 2048)
        # An explicit Daemon entry is never replaced by the mirror.
        self.assertEqual(jp["Version4"]["Daemon"]["Override"]["com.apple.InputUI"], {"ActiveSoftMemoryLimit": 999})

    def test_malformed_input(self):
        self.assertEqual(zj.apply(None), {"render": [], "angels": []})
        jp = {"Version4": {"Angel": "bad"}}
        zj.apply(jp)
        self.assertIn("com.apple.MediaRemoteUI", jp["Version4"]["Daemon"]["Override"])

    def test_build_jobs_and_refresh_apply_overrides(self):
        with tempfile.TemporaryDirectory(prefix="zizhan-jetsam-render-") as td:
            base = Path(td)
            source = base / "source"
            (source / "System/Library/xpc").mkdir(parents=True)
            (source / "System/Library/xpc/launchd.plist").write_bytes(
                plistlib.dumps({"VersionNumber": 7, "LaunchDaemons": {}}, fmt=plistlib.FMT_BINARY))
            for board in ("J171", "J172"):
                p = source / f"System/Library/LaunchDaemons/com.apple.jetsamproperties.{board}.plist"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(plistlib.dumps(stock_like(), fmt=plistlib.FMT_BINARY))
            angels = source / "System/Library/LaunchAngels"
            angels.mkdir(parents=True)
            (angels / "com.apple.MediaRemoteUI.plist").write_bytes(plistlib.dumps(
                {"Label": "com.apple.MediaRemoteUI", "Program": "/Applications/MediaRemoteUI.app/MediaRemoteUI"},
                fmt=plistlib.FMT_BINARY))
            (angels / "com.apple.ClockAngel.plist").write_bytes(plistlib.dumps(
                {"Label": "com.apple.ClockAngel", "Program": "/usr/libexec/ClockAngel"}, fmt=plistlib.FMT_BINARY))
            out = base / "out"
            out.mkdir()
            build.jobs(source, source, out / "overlay", out, service_policy=policy.resolve(None, build.EXCLUDED18))
            for board in ("J171", "J172"):
                jp = plistlib.loads(
                    (out / f"overlay/System/Library/LaunchDaemons/com.apple.jetsamproperties.{board}.plist").read_bytes())
                v4 = jp["Version4"]
                self.assertEqual(v4["XPCService"]["Override"]["com.apple.springboard.SBRendererService"]
                                 ["InactiveHardMemoryLimit"], 512)
                self.assertGreaterEqual(v4["Daemon"]["Override"]["com.apple.MediaRemoteUI"]
                                        ["InactiveHardMemoryLimit"], 300)
                self.assertEqual(v4["Daemon"]["Override"]["com.apple.ClockAngel"]["ThreadLimit"], 512)
                # Existing zizhan daemon overrides still present.
                self.assertEqual(v4["Daemon"]["Override"]["com.apple.sleepd"]["InactiveHardMemoryLimit"], 16)

            # jobs-refresh path: a mounted OS with the stock file is brought to the same policy.
            mounted = base / "mounted"
            target = mounted / "System/Library/LaunchDaemons"
            target.mkdir(parents=True)
            (target / "com.apple.jetsamproperties.J171.plist").write_bytes(
                plistlib.dumps(stock_like(), fmt=plistlib.FMT_BINARY))
            build.sync_refreshed_launchdaemons(
                target, mounted / "System/Library/xpc/launchd.plist",
                out / "overlay/System/Library/LaunchDaemons", out / "overlay/System/Library/xpc/launchd.plist",
                set_root_owner=False)
            jp = plistlib.loads((target / "com.apple.jetsamproperties.J171.plist").read_bytes())
            self.assertGreaterEqual(jp["Version4"]["XPCService"]["Override"]["com.apple.WebKit.GPU"]
                                    ["InactiveHardMemoryLimit"], 1536)
            self.assertEqual(jp["Version4"]["XPCService"]["Override"]["com.apple.WebKit.Networking"]
                             ["ActiveSoftMemoryLimit"], 384)
            self.assertEqual(jp["Version4"]["XPCService"]["Override"]["com.apple.photos.ImageConversionService"]
                             ["ActiveSoftMemoryLimit"], 512)
            self.assertIn("com.apple.InputUI", jp["Version4"]["Daemon"]["Override"])

            # P2 (Gate A): both paths derive the angel set from the same helper.
            self.assertEqual(zj.angel_labels(source), {"com.apple.MediaRemoteUI", "com.apple.ClockAngel"})
            fresh = plistlib.loads(
                (out / "overlay/System/Library/LaunchDaemons/com.apple.jetsamproperties.J171.plist").read_bytes())
            # An overlay whose jetsam file was not produced by jobs() (stock content) must still be brought
            # to exactly the jobs() policy, including angels absent from the stock Angel section (ClockAngel).
            stock_overlay = base / "stock-overlay"
            (stock_overlay / "LaunchDaemons").mkdir(parents=True)
            (stock_overlay / "LaunchDaemons/com.apple.jetsamproperties.J171.plist").write_bytes(
                plistlib.dumps(stock_like(), fmt=plistlib.FMT_BINARY))
            for labels, expect_clock in (((), False), (zj.angel_labels(source), True)):
                for old in target.glob("*.plist"):
                    old.unlink()
                build.sync_refreshed_launchdaemons(
                    target, mounted / "System/Library/xpc/launchd.plist",
                    stock_overlay / "LaunchDaemons", out / "overlay/System/Library/xpc/launchd.plist",
                    set_root_owner=False, angel_labels=labels)
                refreshed = plistlib.loads((target / "com.apple.jetsamproperties.J171.plist").read_bytes())
                daemon = refreshed["Version4"]["Daemon"]["Override"]
                self.assertEqual("com.apple.ClockAngel" in daemon, expect_clock)
                if expect_clock:
                    self.assertEqual(refreshed, fresh)

    def test_du221_10gb_quota_and_all_render_thresholds(self):
        """DU-221: Verify 10 GB RAM (U-04 Tier 1 9984 MiB / Tier 2 10208 MiB) Jetsam quota bounds."""
        jp = stock_like()
        zj.apply(jp, angel_labels=["com.apple.MediaRemoteUI", "com.apple.InputUI", "com.apple.ClockAngel"])
        v4 = jp["Version4"]
        tier1_mib = 9984
        total_hard_mib = 0
        for sec in ("Daemon", "XPCService", "Extension"):
            ov = v4[sec]["Override"]
            for label, cfg in ov.items():
                if label == "Global" or not isinstance(cfg, dict):
                    continue
                hard = cfg.get("InactiveHardMemoryLimit", 0)
                soft = cfg.get("ActiveSoftMemoryLimit", 0)
                if isinstance(hard, int) and hard > 0:
                    total_hard_mib += hard
                    # No single background daemon/XPC hard cap may exceed 18% of 10 GB RAM (WebKit.GPU=1536 MiB)
                    self.assertLessEqual(hard, int(tier1_mib * 0.18), f"{sec}/{label} hard={hard}")
                if isinstance(soft, int) and soft > 0 and isinstance(hard, int) and hard > 0:
                    # Active soft limit must always be >= inactive hard limit
                    self.assertGreaterEqual(soft, hard, f"{sec}/{label} soft={soft} < hard={hard}")
        # Aggregate raised render/angel hard limits stay safely below 55% of 10 GB RAM (leaves >=4.5 GiB for apps/kernel)
        self.assertLess(total_hard_mib, int(tier1_mib * 0.55))
        # High-priority audio daemon stays untouched
        self.assertEqual(v4["Daemon"]["Override"]["com.apple.audiomxd"]["JetsamPriority"], 140)

    def test_du276_tier1_tier2_monotonic_headroom_and_no_inversion(self):
        """DU-276: Verify Tier 1 (9984 MiB) / Tier 2 (10208 MiB) render/daemon monotonicity and zero inversion."""
        jp = stock_like()
        zj.apply(jp, angel_labels=["com.apple.MediaRemoteUI", "com.apple.InputUI", "com.apple.ClockAngel"])
        v4 = jp["Version4"]
        gpu = v4["XPCService"]["Override"]["com.apple.WebKit.GPU"]
        sbr = v4["XPCService"]["Override"]["com.apple.springboard.SBRendererService"]
        mrui = v4["Daemon"]["Override"]["com.apple.MediaRemoteUI"]
        inp = v4["Daemon"]["Override"]["com.apple.InputUI"]
        # Strict tiering: WebKit.GPU >= SBRendererService >= MediaRemoteUI >= InputUI
        self.assertGreaterEqual(gpu["ActiveSoftMemoryLimit"], sbr["ActiveSoftMemoryLimit"])
        self.assertGreaterEqual(sbr["InactiveHardMemoryLimit"], mrui["InactiveHardMemoryLimit"])
        self.assertGreaterEqual(mrui["InactiveHardMemoryLimit"], inp["InactiveHardMemoryLimit"])
        # Both Tier 1 and Tier 2 leave >40% headroom for foreground 3P apps + XNU kernel
        for tier_mib in (9984, 10208):
            combined = (
                gpu["InactiveHardMemoryLimit"]
                + sbr["InactiveHardMemoryLimit"]
                + mrui["InactiveHardMemoryLimit"]
                + inp["InactiveHardMemoryLimit"]
            )
            self.assertLess(combined, int(tier_mib * 0.40))


if __name__ == "__main__":
    unittest.main()
