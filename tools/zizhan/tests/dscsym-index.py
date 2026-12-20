#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #44: dscsym.py index cache must survive a damaged/truncated cache and be written atomically.

Before the hardening a truncated `.dscsym-index.json` (kill while indexing a whole dyld cache) crashed every later
run with a JSONDecodeError, and the index was written in place. Offline; the "cache" is two tiny fake Mach-O files.
"""
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
MOD_PATH = REPO / "tools/zizhan/mac/dscsym.py"


def _load():
    spec = importlib.util.spec_from_file_location("dscsym_under_test", MOD_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_macho(path: Path, vmaddr: int, vmsize: int) -> None:
    seg = struct.pack("<II16sQQ", 0x19, 72, b"__TEXT", vmaddr, vmsize) + b"\0" * (72 - 8 - 16 - 16)
    header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, 0, 6, 1, len(seg), 0, 0)
    path.write_bytes(header + seg)


class DscsymIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.mod = _load()
        self._td = tempfile.TemporaryDirectory(prefix="zizhan-dscsym-")
        self.dsc = Path(self._td.name)
        (self.dsc / "usr/lib").mkdir(parents=True)
        _fake_macho(self.dsc / "usr/lib/libA.dylib", 0x180000000, 0x4000)
        _fake_macho(self.dsc / "usr/lib/libB.dylib", 0x180010000, 0x8000)
        (self.dsc / "notes.txt").write_text("not a mach-o", encoding="utf-8")
        self.cache = self.dsc / ".dscsym-index.json"

    def tearDown(self) -> None:
        self._td.cleanup()

    def _expected(self):
        return [[0x180000000, 0x180004000, "usr/lib/libA.dylib"], [0x180010000, 0x180018000, "usr/lib/libB.dylib"]]

    def test_fresh_index_is_built_and_reused(self) -> None:
        rows = self.mod.index(str(self.dsc))
        self.assertEqual(rows, self._expected())
        self.assertEqual(json.loads(self.cache.read_text()), self._expected())
        self.assertEqual([p.name for p in self.dsc.iterdir() if p.name.endswith(".tmp")], [])
        # a valid cache is trusted as is (no rebuild)
        self.cache.write_text(json.dumps([[1, 2, "x/y.dylib"]]))
        self.assertEqual(self.mod.index(str(self.dsc)), [[1, 2, "x/y.dylib"]])

    def test_damaged_cache_is_rebuilt_not_a_traceback(self) -> None:
        for label, payload in (
            ("truncated", b'[[6442450944, 6442467328, "usr/lib/libA.dyl'),
            ("empty", b""),
            ("binary", b"\xff\xfe\x00"),
            ("object", b'{"a": 1}'),
            ("wrong_row_shape", b'[[1, 2]]'),
            ("bad_types", b'[["a", "b", "c"]]'),
            ("inverted_range", b'[[9, 3, "usr/lib/x"]]'),
            ("empty_name", b'[[1, 3, ""]]'),
        ):
            self.cache.write_bytes(payload)
            rows = self.mod.index(str(self.dsc))
            self.assertEqual(rows, self._expected(), label)
            self.assertEqual(json.loads(self.cache.read_text()), self._expected(), label)

    def test_index_write_is_atomic(self) -> None:
        self.cache.write_text(json.dumps([[1, 2, "keep/me.dylib"]]))
        real_replace = os.replace

        def boom(src, dst):
            raise OSError("simulated kill before rename")

        os.replace = boom
        try:
            with self.assertRaises(OSError):
                self.mod._write_index_atomic(str(self.cache), self._expected())
        finally:
            os.replace = real_replace
        self.assertEqual(json.loads(self.cache.read_text()), [[1, 2, "keep/me.dylib"]])
        self.assertEqual([p.name for p in self.dsc.iterdir() if p.name.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
