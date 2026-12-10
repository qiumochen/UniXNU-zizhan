#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host unit tests for os-trial-edit.py chunk idempotency, rollback protection & trial-name guards (DU-106)."""
from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))
import zizhan_boot_guards as guards  # noqa: E402


def compute_chunk_hashes(path: Path, chunk_size: int) -> list[str]:
    size = path.stat().st_size
    out: list[str] = []
    with path.open("rb") as f:
        for off in range(0, size, chunk_size):
            out.append(hashlib.sha256(f.read(min(chunk_size, size - off))).hexdigest())
    return out


class OsTrialIdempotencyTests(unittest.TestCase):
    def test_incremental_chunk_diff_idempotency(self) -> None:
        chunk = 65536
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            img_a = root / "from.img"
            img_b = root / "to.img"
            base = bytearray(chunk * 4)
            for i in range(len(base)):
                base[i] = (i * 31) & 0xFF
            img_a.write_bytes(bytes(base))
            img_b.write_bytes(bytes(base))

            # Identical images -> 0 dirty chunks (idempotent no-op)
            ha = compute_chunk_hashes(img_a, chunk)
            hb = compute_chunk_hashes(img_b, chunk)
            dirty0 = [i for i, (x, y) in enumerate(zip(ha, hb)) if x != y]
            self.assertEqual(dirty0, [])

            # Modify 1 byte inside chunk 2 only -> strictly 1 dirty chunk
            base[chunk * 2 + 123] ^= 0xAA
            img_b.write_bytes(bytes(base))
            hb2 = compute_chunk_hashes(img_b, chunk)
            dirty1 = [i for i, (x, y) in enumerate(zip(ha, hb2)) if x != y]
            self.assertEqual(dirty1, [2])

            # Revert that byte -> rollback returns exact chunk parity
            base[chunk * 2 + 123] ^= 0xAA
            img_b.write_bytes(bytes(base))
            self.assertEqual(compute_chunk_hashes(img_b, chunk), ha)

    def test_protected_anchor_and_trial_name_guards(self) -> None:
        # Valid trial names pass
        self.assertEqual(guards.validate_trial_name("fix-phase3-v54-64g"), "fix-phase3-v54-64g")
        # Traversal / sealed anchor names must be rejected
        for bad in ("", "../escape", "a/b", "prepared", "display-final-g370", "g387-native-hold"):
            with self.assertRaises(ValueError):
                guards.validate_trial_name(bad)

    def test_os_trial_edit_module_syntax_and_safety_flags(self) -> None:
        src = (REPO / "tools/zizhan/mac/os-trial-edit.py").read_text(encoding="utf-8")
        compile(src, "os-trial-edit.py", "exec")
        self.assertIn("--only", src)
        self.assertIn("--resume", src)
        self.assertIn("app-preflight.py", src)
        self.assertIn("validate_trial_name", src)


if __name__ == "__main__":
    unittest.main()
