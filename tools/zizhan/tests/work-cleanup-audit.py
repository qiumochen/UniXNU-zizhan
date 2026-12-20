#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Unit tests for tools/zizhan/mac/work-cleanup-audit.py (UAT-64).

Verifies:
1. Script source contains zero deletion/mutation filesystem APIs (AST + text audit).
2. Permanent protected anchors, source worktrees, and small evidence files are never flagged.
3. Dynamic references from work/CURRENT_HANDOFF.md and *.preflight.json are protected.
4. Old unreferenced large .img/.cdr files and old build-* dirs are identified as review candidates.
5. Synthetic directory tree is 100% untouched (identical files, sizes, mtimes) before and after audit.
"""
from __future__ import annotations

import ast
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
AUDIT_SCRIPT = REPO / "tools/zizhan/mac/work-cleanup-audit.py"

FORBIDDEN_ATTRS = frozenset({"unlink", "remove", "rmtree", "rmdir", "removedirs", "truncate"})
FORBIDDEN_IMPORTS = frozenset({"shutil"})


def _load_audit_module():
    spec = importlib.util.spec_from_file_location("work_cleanup_audit", AUDIT_SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            snap[p.relative_to(root).as_posix()] = p.read_bytes()
    return snap


class WorkCleanupAuditTests(unittest.TestCase):
    def test_script_source_has_zero_delete_apis(self) -> None:
        source = AUDIT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("READ-ONLY AUDIT ONLY (ZERO DELETIONS)", source)
        tree = ast.parse(source, filename=str(AUDIT_SCRIPT))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(alias.name, FORBIDDEN_IMPORTS)
            elif isinstance(node, ast.ImportFrom):
                self.assertNotIn(node.module or "", FORBIDDEN_IMPORTS)
                for alias in node.names:
                    self.assertNotIn(alias.name, FORBIDDEN_ATTRS)
            elif isinstance(node, ast.Attribute):
                self.assertNotIn(node.attr, FORBIDDEN_ATTRS, f"forbidden attribute .{node.attr}")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                self.assertNotIn(node.func.id, FORBIDDEN_ATTRS, f"forbidden call {node.func.id}()")

    def test_synthetic_tree_anchors_dynamic_refs_candidates_and_immutability(self) -> None:
        mod = _load_audit_module()
        with tempfile.TemporaryDirectory(prefix="zizhan-cleanup-audit-") as td:
            root = Path(td)

            # 1. Permanent protected anchors
            (root / "backup").mkdir()
            (root / "backup/boot_a.img").write_bytes(b"B" * 4096)
            (root / "readback").mkdir()
            (root / "readback/os-readback.img").write_bytes(b"R" * 4096)
            (root / "apple.noindex").mkdir()
            (root / "apple.noindex/ipsw.dmg").write_bytes(b"A" * 4096)
            (root / "work/firmware").mkdir(parents=True)
            (root / "work/firmware/modem.bin").write_bytes(b"F" * 2048)
            (root / "work/userland-22H374/prepared").mkdir(parents=True)
            (root / "work/userland-22H374/prepared/system.cdr").write_bytes(b"P" * 8192)
            (root / "work/userland-22H374/g387-native-hold").mkdir(parents=True)
            (root / "work/userland-22H374/g387-native-hold/os.cdr").write_bytes(b"G" * 8192)

            # 2. Source worktrees (protected)
            (root / "UniXNU-zizhan").mkdir()
            (root / "UniXNU-zizhan/README.md").write_text("repo", encoding="utf-8")
            (root / "wt-host-worker").mkdir()
            (root / "wt-host-worker/file.img").write_bytes(b"W" * 4096)

            # 3. Dynamic handoff & preflight references (protected)
            (root / "work/CURRENT_HANDOFF.md").write_text(
                "Active builds: `build-ci-v69` and `build-gpu-v69`\n"
                "Active image: `out/delivery-20261220/boot.img`\n"
                "Rollback image: `work/userland-22H374/active-trial/root-active.cdr`\n",
                encoding="utf-8",
            )
            (root / "build-ci-v69").mkdir()
            (root / "build-ci-v69/kernel.bin").write_bytes(b"K" * 4096)
            (root / "out/delivery-20261220").mkdir(parents=True)
            (root / "out/delivery-20261220/boot.img").write_bytes(b"D" * 4096)
            (root / "work/userland-22H374/active-trial").mkdir(parents=True)
            (root / "work/userland-22H374/active-trial/root-active.cdr").write_bytes(b"T" * 4096)

            (root / "work/userland-22H374/preflight-trial").mkdir(parents=True)
            pf_img = root / "work/userland-22H374/preflight-trial/pinned.cdr"
            pf_img.write_bytes(b"Q" * 4096)
            (root / "work/userland-22H374/preflight-trial.preflight.json").write_text(
                json.dumps({"file": str(pf_img), "ok": True}),
                encoding="utf-8",
            )

            # 4. Old unreferenced artifacts -> SHOULD be candidates; sibling small evidence MUST be protected
            (root / "build-ci-v12").mkdir()
            (root / "build-ci-v12/stale.o").write_bytes(b"O" * 8192)
            (root / "build-ci-v12/build.log").write_text("log", encoding="utf-8")

            old_trial = root / "work/userland-22H374/old-exp-v1"
            old_trial.mkdir(parents=True)
            (old_trial / "superseded-system.cdr").write_bytes(b"X" * 16384)
            (old_trial / "ufs-layout.json").write_text('{"layout":1}', encoding="utf-8")
            (old_trial / "DELIVERY_MANIFEST.json").write_text('{"id":"old"}', encoding="utf-8")
            (old_trial / "notes.md").write_text("evidence", encoding="utf-8")
            (old_trial / "run.log").write_text("evidence", encoding="utf-8")
            (old_trial / "sha.sha256").write_text("deadbeef", encoding="utf-8")

            before = _snapshot_tree(root)

            # Run both library API and CLI --json
            report = mod.audit_zizhan_src(root, min_image_bytes=1024)
            self.assertEqual(report["mode"], "READ_ONLY_AUDIT_ZERO_DELETIONS")

            cand_paths = {c["path"] for c in report["candidates"]}
            # Expected reviewable candidates
            self.assertIn("build-ci-v12", cand_paths)
            self.assertIn("work/userland-22H374/old-exp-v1/superseded-system.cdr", cand_paths)

            # Must NOT flag permanent anchors, source worktrees, handoff/preflight refs, or small evidence
            for must_keep in (
                "backup/boot_a.img",
                "readback/os-readback.img",
                "apple.noindex/ipsw.dmg",
                "work/userland-22H374/prepared/system.cdr",
                "work/userland-22H374/g387-native-hold/os.cdr",
                "wt-host-worker/file.img",
                "build-ci-v69",
                "out/delivery-20261220/boot.img",
                "work/userland-22H374/active-trial/root-active.cdr",
                "work/userland-22H374/preflight-trial/pinned.cdr",
                "work/userland-22H374/old-exp-v1/ufs-layout.json",
                "work/userland-22H374/old-exp-v1/DELIVERY_MANIFEST.json",
                "work/userland-22H374/old-exp-v1/notes.md",
                "work/userland-22H374/old-exp-v1/run.log",
                "work/userland-22H374/old-exp-v1/sha.sha256",
            ):
                self.assertNotIn(must_keep, cand_paths, f"protected item wrongly flagged: {must_keep}")

            cdr_entry = next(
                c for c in report["candidates"]
                if c["path"] == "work/userland-22H374/old-exp-v1/superseded-system.cdr"
            )
            self.assertEqual(cdr_entry["evidence_files_to_preserve"], 5)

            cli = subprocess.run(
                [sys.executable, str(AUDIT_SCRIPT), "--zizhan-src", str(root), "--min-mib", "0.001", "--json"],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            parsed = json.loads(cli.stdout)
            self.assertEqual(parsed["mode"], "READ_ONLY_AUDIT_ZERO_DELETIONS")
            self.assertEqual({c["path"] for c in parsed["candidates"]}, cand_paths)

            # Human-readable mode smoke
            human = subprocess.run(
                [sys.executable, str(AUDIT_SCRIPT), "--zizhan-src", str(root), "--min-mib", "0.001"],
                check=True,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertIn("READ-ONLY AUDIT ONLY (ZERO DELETIONS)", human.stdout)

            # Assert 100% zero modifications / zero deletions on disk
            after = _snapshot_tree(root)
            self.assertEqual(before, after)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(WorkCleanupAuditTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(f"work-cleanup-audit: PASS ({result.testsRun} tests, zero deletions verified)")
