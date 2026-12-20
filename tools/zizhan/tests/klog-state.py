#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #44: klog.py state-file, adb-hang and short-read robustness (offline, no device).

Before the hardening a truncated klog.json crashed every round with a JSONDecodeError traceback,
the state was written in place (a kill mid-write left it truncated), `adb exec-out` had no timeout
(a wedged adb hung the unattended round forever) and a short stream raised struct.error.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[3]
MAC = REPO / "tools/zizhan/mac"


def _load_klog(work: Path):
    os.environ["ZIZHAN_SRC"] = str(work)          # klog.WORK / STATE are fixed at import time
    sys.path.insert(0, str(MAC))
    spec = importlib.util.spec_from_file_location("klog_under_test", MAC / "klog.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_adb(path: Path, body: str) -> Path:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


class KlogStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_env = os.environ.get("ZIZHAN_SRC")
        self._td = tempfile.TemporaryDirectory(prefix="zizhan-klog-state-")
        self.work = Path(self._td.name)
        self.klog = _load_klog(self.work)

    def tearDown(self) -> None:
        if self._old_env is None:
            os.environ.pop("ZIZHAN_SRC", None)
        else:
            os.environ["ZIZHAN_SRC"] = self._old_env
        self._td.cleanup()

    def test_load_missing_none_valid_ok_corrupt_is_clean_exit(self) -> None:
        self.assertIsNone(self.klog.load())
        self.klog.STATE.write_text(json.dumps({"file": "/data/hackios/klog.pin", "base": 4096, "bytes": 2097152}) + "\n")
        self.assertEqual(self.klog.load()["base"], 4096)
        for label, payload in (
            ("truncated", b'{"file": "/data/hackios/klog.pin", "ba'),
            ("empty", b""),
            ("binary", b"\xff\xfe\x00\x00"),
            ("list", b"[1, 2]"),
            ("null", b"null"),
            ("no_base", b'{"bytes": 4}'),
            ("string_base", b'{"base": "x", "bytes": 4}'),
            ("negative", b'{"base": -1, "bytes": 4}'),
            ("zero_bytes", b'{"base": 4096, "bytes": 0}'),
        ):
            self.klog.STATE.write_bytes(payload)
            with self.assertRaises(SystemExit, msg=label) as cm:
                self.klog.load()
            self.assertIsInstance(cm.exception.code, str, label)     # a message, not an exception traceback
            self.assertIn("klog", cm.exception.code, label)

    def test_state_write_is_atomic(self) -> None:
        good = {"file": "/data/hackios/klog.pin", "base": 8192, "bytes": 2097152}
        self.klog._atomic_write_json(self.klog.STATE, good)
        self.assertEqual(json.loads(self.klog.STATE.read_text()), good)
        # a failure while writing must leave the previous state untouched and no temp litter behind
        real_replace = os.replace

        def _boom(src, dst):
            raise OSError("simulated kill before rename")

        os.replace = _boom
        try:
            with self.assertRaises(OSError):
                self.klog._atomic_write_json(self.klog.STATE, {"base": 1, "bytes": 1})
        finally:
            os.replace = real_replace
        self.assertEqual(json.loads(self.klog.STATE.read_text()), good)
        self.assertEqual([p.name for p in self.work.iterdir() if p.name != "klog.json"], [])
        # and setup() goes through the atomic writer (source contract: no in-place write_text of the state)
        src = (MAC / "klog.py").read_text(encoding="utf-8")
        self.assertIn("_atomic_write_json(STATE,", src)
        self.assertNotIn("STATE.write_text(", src)

    def test_raw_read_is_bounded_when_adb_hangs(self) -> None:
        fake = _fake_adb(self.work / "adb-hang", "sleep 30")
        self.klog.ADB = str(fake)
        self.klog.RAW_TIMEOUT_S = 0.6
        t0 = time.monotonic()
        with self.assertRaises(SystemExit) as cm:
            self.klog.raw(4096, 1)
        self.assertLess(time.monotonic() - t0, 10.0)
        self.assertIn("TimeoutExpired", cm.exception.code)

    def test_raw_read_failures_are_clean_exits(self) -> None:
        self.klog.ADB = str(self.work / "no-such-adb")
        with self.assertRaises(SystemExit) as cm:
            self.klog.raw(4096, 1)
        self.assertIn("FileNotFoundError", cm.exception.code)
        self.klog.ADB = str(_fake_adb(self.work / "adb-fail", "exit 3"))
        with self.assertRaises(SystemExit) as cm2:
            self.klog.raw(4096, 1)
        self.assertIn("CalledProcessError", cm2.exception.code)

    def test_short_stream_is_rejected_not_a_struct_error(self) -> None:
        self.klog.STATE.write_text(json.dumps({"file": self.klog.FILE, "base": 4096, "bytes": self.klog.FILE_BYTES}) + "\n")
        for size in (0, 7, 40, 4096, 4096 * 3):
            self.klog.raw = lambda base, blocks, n=size: b"\x00" * n
            with self.assertRaises(SystemExit) as cm:
                self.klog.read(str(self.work / "out.txt"))
            self.assertIn("short", cm.exception.code, size)
        self.assertFalse((self.work / "out.txt").exists())
        # a full-size stream whose header is wrong is still the old clean "header missing" exit
        self.klog.raw = lambda base, blocks: b"\x00" * (4096 * (1 + self.klog.DATA_BLOCKS))
        with self.assertRaises(SystemExit) as cm2:
            self.klog.read(str(self.work / "out.txt"))
        self.assertIn("header missing", cm2.exception.code)


if __name__ == "__main__":
    unittest.main()
