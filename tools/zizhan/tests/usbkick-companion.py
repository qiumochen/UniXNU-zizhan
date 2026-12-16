#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Pure-host fixture tests for tools/zizhan/mac/usbkick.sh companion-hub guards (DU-253)."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
USBKICK = REPO / "tools/zizhan/mac/usbkick.sh"


class UsbkickCompanionTests(unittest.TestCase):
    def _write_mock_uhubctl(self, root: Path, status_text: str, log_file: Path) -> Path:
        mock = root / "uhubctl"
        mock.write_text(
            "#!/bin/sh\n"
            f'printf "%s\\n" "$*" >> "{log_file}"\n'
            f'cat <<\'EOF\'\n{status_text}\nEOF\n',
            encoding="utf-8",
        )
        mock.chmod(0o700)
        return mock

    def test_remember_and_kick_companion_pair_ok(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-usbkick-") as td:
            root = Path(td)
            (root / "logs").mkdir()
            log_file = root / "calls.log"
            status_adb = (
                "Current status for hub 8-3 [05ac:8009 Apple USB2 Hub 7423J07, USB 2.10, 4 ports, ppps]\n"
                "  Port 1: 0103 power enable connect [18d1:4ee7 Xiaomi MIX Fold 2]\n"
                "Current status for hub 8-1 [05ac:800a Apple USB3 Gen2 Hub 7423J07, USB 3.20, 4 ports, ppps]\n"
                "  Port 1: 02a0 power 5gbps Rx.Detect"
            )
            mock = self._write_mock_uhubctl(root, status_adb, log_file)
            env = dict(os.environ, ZIZHAN_SRC=str(root), UHUBCTL_BIN=str(mock))

            r_rem = subprocess.run(["bash", str(USBKICK), "remember"], env=env, capture_output=True, text=True, check=True)
            self.assertIn("hub 8-3 port 1", r_rem.stdout)
            self.assertEqual((root / "logs/phone-port.txt").read_text(encoding="utf-8").strip(), "8-3 1")

            r_off = subprocess.run(["bash", str(USBKICK), "off"], env=env, capture_output=True, text=True, check=True)
            self.assertIn("switched hub 8-3 port 1 off", r_off.stdout)
            calls = log_file.read_text(encoding="utf-8")
            self.assertIn("-l 8-3 -p 1 -a off", calls)

    def test_refuses_occupied_usb3_companion_port(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-usbkick-occ-") as td:
            root = Path(td)
            (root / "logs").mkdir()
            (root / "logs/phone-port.txt").write_text("8-3 1\n", encoding="utf-8")
            log_file = root / "calls.log"
            # Foreign USB3 SSD occupied on companion hub 8-1 port 1 -> MUST refuse cycling!
            status_occupied = (
                "Current status for hub 8-3 [05ac:8009 Apple USB2 Hub 7423J07, USB 2.10, 4 ports, ppps]\n"
                "  Port 1: 0100 power\n"
                "Current status for hub 8-1 [05ac:800a Apple USB3 Gen2 Hub 7423J07, USB 3.20, 4 ports, ppps]\n"
                "  Port 1: 0203 power enable connect [0781:5581 SanDisk External SSD]"
            )
            mock = self._write_mock_uhubctl(root, status_occupied, log_file)
            env = dict(os.environ, ZIZHAN_SRC=str(root), UHUBCTL_BIN=str(mock))

            r = subprocess.run(["bash", str(USBKICK), "off"], env=env, capture_output=True, text=True, check=False)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("refusing occupied hub 8-3 port 1", r.stdout)
            self.assertNotIn("-a off", log_file.read_text(encoding="utf-8"))

    def test_phase84_invalid_phone_vid_and_no_trailing_newline(self) -> None:
        with tempfile.TemporaryDirectory(prefix="zizhan-usbkick-p84-") as td:
            root = Path(td)
            (root / "logs").mkdir()
            (root / "logs/phone-port.txt").write_bytes(b"8-3 2")  # no trailing newline
            log_file = root / "calls.log"
            status_ok = (
                "Current status for hub 8-3 [05ac:8009 Apple USB2 Hub 7423J07, USB 2.10, 4 ports, ppps]\n"
                "  Port 2: 0100 power\n"
                "Current status for hub 8-1 [05ac:800a Apple USB3 Gen2 Hub 7423J07, USB 3.20, 4 ports, ppps]\n"
                "  Port 2: 02a0 power 5gbps Rx.Detect"
            )
            mock = self._write_mock_uhubctl(root, status_ok, log_file)
            r_bad_vid = subprocess.run(
                ["bash", str(USBKICK), "status"],
                env=dict(os.environ, ZIZHAN_SRC=str(root), UHUBCTL_BIN=str(mock), PHONE_VID="18d1;evil"),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r_bad_vid.returncode, 2)
            self.assertIn("invalid PHONE_VID", r_bad_vid.stderr)

            r_no_nl = subprocess.run(
                ["bash", str(USBKICK), "off"],
                env=dict(os.environ, ZIZHAN_SRC=str(root), UHUBCTL_BIN=str(mock)),
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn("switched hub 8-3 port 2 off", r_no_nl.stdout)


if __name__ == "__main__":
    unittest.main()
