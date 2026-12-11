#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""DU-295: Pure-host contract verification for ZizhanCompatSuite.m automation routes & silence guards."""
from __future__ import annotations

from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[3]
SUITE_M = ROOT / "userland/installer/ZizhanCompatSuite.m"


class CompatSuiteRoutesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = SUITE_M.read_text(encoding="utf-8")

    def test_required_automation_url_routes_present(self) -> None:
        expected_hosts = (
            "audio",
            "notify",
            "share",
            "record",
            "af",
            "netstress",
            "media",
            "audiofocus",
            "lanfile",
            "fileops",
            "clipboard",
            "upgrade",
            "tcccheck",
            "dirtywrite",
            "docpicker",
            "multilang",
            "netws",
            "bidistress",
            "sensors40",
            "mempressure",
            "bleprobe",
            "cjkfont",
            "docuhash",
            "sysdiag",
            "fullsmoke",
            "gfxprobe",
            "camera",
        )
        for host in expected_hosts:
            with self.subTest(route=host):
                pat = rf'\[host\s+isEqualToString:@"{re.escape(host)}"\]'
                self.assertRegex(self.src, pat, f"Missing zizhancompat://{host} route handler")

    def test_structured_stderr_markers_present(self) -> None:
        markers = (
            "ZIZHAN_COMPATSUITE: SUMMARY",
            "ZIZHAN_COMPAT_FULLSMOKE:",
            "ZIZHAN_COMPAT_SYSDIAG:",
            "ZIZHAN_COMPAT_BLEPROBE:",
            "ZIZHAN_COMPAT_CJKFONT:",
            "ZIZHAN_COMPAT_DOCUHASH:",
            "ZIZHAN_COMPAT_TCC:",
            "ZIZHAN_COMPAT_DIRTYWRITE:",
            "ZIZHAN_COMPAT_DOCPICKER:",
            "ZIZHAN_COMPAT_MULTILANG:",
            "ZIZHAN_COMPAT_NETWS:",
            "ZIZHAN_COMPAT_BIDI:",
            "ZIZHAN_COMPAT_SENSORS40:",
            "ZIZHAN_COMPAT_MEMPRESS:",
            "ZIZHAN_COMPAT_AUTO:",
        )
        for marker in markers:
            with self.subTest(marker=marker):
                self.assertIn(marker, self.src)

    def test_unattended_silence_and_interactive_safety_guards(self) -> None:
        # Default launch must gate automated haptics/audio behind zizhan_compat_autotest=1
        self.assertIn('suite_boot_option("zizhan_compat_autotest=1")', self.src)
        # Interactive branch prepares generator without triggering AudioServicesPlaySystemSound
        m = re.search(
            r"if\s*\(autoMode\)\s*\{.*?AudioServicesPlaySystemSound\(1519\);.*?\}\s*else\s*\{.*?\[imp\s+prepare\];",
            self.src,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "Default interactive launch must not fire surprise haptics")
        # Fullsmoke must cover all 9 checks and emit JSON summary
        for key in (
            '@"keychain"',
            '@"appgroup"',
            '@"sqlite"',
            '@"webkit"',
            '@"pasteboard"',
            '@"notify"',
            '@"fileops"',
            '@"swvideo"',
            '@"tcc"',
        ):
            self.assertIn(key, self.src)

    def test_du629_camera_sweep_honors_stop_cancel(self) -> None:
        self.assertIn("__atomic_store_n(&g_sweep_cancel, 1, __ATOMIC_RELEASE)", self.src)
        self.assertIn("__atomic_load_n(&g_sweep_cancel, __ATOMIC_ACQUIRE)", self.src)

    def test_du658_notify_route_supports_custom_query_and_stays_silent(self) -> None:
        self.assertIn("NSURLComponents componentsWithURL:url", self.src)
        self.assertIn('isEqualToString:@"title"', self.src)
        self.assertIn('isEqualToString:@"body"', self.src)
        self.assertIn("content.sound = nil;", self.src)


if __name__ == "__main__":
    unittest.main()
