#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host repository hygiene gate (DU-119):
  1. Compiles all tracked Python files (`py_compile`) to guarantee 0 syntax errors.
  2. Scans all tracked text files for accidental host-private paths or LAN IPs.
  3. Checks all tracked Markdown docs for broken internal relative links.
"""
from __future__ import annotations

import os
from pathlib import Path
import py_compile
import re
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]

# Host Task #44: every 192.168.x.y address is a private LAN address of the owner's network (the old rule only
# knew the single 192.168.31 subnet, so a leak from any other subnet passed), and a Windows profile path leaks
# the account name just like /Users/<name>.
PRIVATE_RE = re.compile(r"(/Users/[A-Za-z0-9._-]+|192\.168\.\d{1,3}\.\d{1,3}|[A-Za-z]:\\Users\\[A-Za-z0-9._-]+)")
LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _git_ls_files(*patterns: str) -> list[str]:
    cmd = ["git", "-C", str(REPO), "ls-files", *patterns]
    out = subprocess.check_output(cmd, text=True, timeout=20)
    return [ln for ln in out.splitlines() if ln.strip()]


class TestPrivateRuleSelf(unittest.TestCase):
    """The leak rule itself: it must catch the shapes that leak and stay quiet on harmless text."""

    def test_private_re_catches_leak_shapes(self) -> None:
        leaks = [
            "/Users/someone/projects/x",
            "see /Users/a.b-c_d/Library",
            "ssh root@192.168.31.7",
            "http://192.168.1.23:8089/status",
            "host=192.168.0.1",
            "192.168.255.254",
            "C:\\Users\\someone\\Desktop\\x",
        ]
        for text in leaks:
            self.assertIsNotNone(PRIVATE_RE.search(text), text)

    def test_private_re_ignores_harmless_text(self) -> None:
        harmless = [
            "/private/var/mobile/Library",
            "active/home/sb/cc_ori=4",
            "10.0.0.2",
            "203.0.113.9",
            "192.168",
            "version 192.168.x",
            "Users of the tool",
            "/Users",
        ]
        for text in harmless:
            self.assertIsNone(PRIVATE_RE.search(text), text)


class TestRepoHygiene(unittest.TestCase):
    def test_all_tracked_python_files_compile(self) -> None:
        py_files = _git_ls_files("*.py")
        self.assertGreater(len(py_files), 50)
        errors: list[str] = []
        with tempfile.TemporaryDirectory() as td:
            for rel in py_files:
                src = REPO / rel
                if not src.is_file():
                    continue
                cfile = Path(td) / (rel.replace("/", "_") + "c")
                try:
                    py_compile.compile(str(src), cfile=str(cfile), doraise=True)
                except py_compile.PyCompileError as exc:
                    errors.append(f"{rel}: {exc}")
        self.assertEqual(errors, [], f"Python syntax errors found: {errors[:5]}")

    def test_zero_private_paths_or_lan_ips_in_tracked_files(self) -> None:
        files = _git_ls_files()
        self.assertGreater(len(files), 100)
        hits: list[str] = []
        for rel in files:
            if rel == "tools/zizhan/tests/repo-hygiene.py":
                continue
            p = REPO / rel
            if not p.is_file() or p.stat().st_size > 2_000_000:
                continue
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, ln in enumerate(txt.splitlines(), 1):
                if PRIVATE_RE.search(ln):
                    hits.append(f"{rel}:{idx}: {ln.strip()[:100]}")
        self.assertEqual(hits, [], f"Private paths or LAN IPs leaked: {hits[:5]}")

    def test_zero_broken_internal_markdown_links(self) -> None:
        md_files = _git_ls_files("docs/*.md", "README*.md")
        self.assertGreater(len(md_files), 20)
        broken: list[str] = []
        for rel in md_files:
            p = REPO / rel
            if not p.is_file():
                continue
            txt = p.read_text(encoding="utf-8", errors="ignore")
            for m in LINK_RE.finditer(txt):
                target = m.group(1).strip()
                if not target or target.startswith(("http://", "https://", "mailto:", "file://", "#")):
                    continue
                resolved = (p.parent / target).resolve()
                if not resolved.exists():
                    broken.append(f"{rel} -> {target}")
        self.assertEqual(broken, [], f"Broken internal markdown links: {broken[:10]}")

    def test_all_tracked_shell_scripts_syntax(self) -> None:
        sh_files = _git_ls_files("tools/zizhan/mac/*.sh", "scripts/*.sh")
        self.assertGreater(len(sh_files), 5)
        errors: list[str] = []
        for rel in sh_files:
            p = REPO / rel
            if not p.is_file():
                continue
            r = subprocess.run(["bash", "-n", str(p)], capture_output=True, text=True, timeout=15)
            if r.returncode != 0:
                errors.append(f"{rel}: {r.stderr.strip()}")
        self.assertEqual(errors, [], f"Shell syntax errors found: {errors[:5]}")

    def test_du462_app_compat_matrix_row_numbering_consistency(self) -> None:
        """DU-462: Verify docs/APP-COMPAT-MATRIX.zh.md numbered rows are contiguous 1..N and match header total."""
        mp = REPO / "docs/APP-COMPAT-MATRIX.zh.md"
        if not mp.is_file():
            return
        txt = mp.read_text(encoding="utf-8")
        nums = [int(m.group(1)) for m in re.finditer(r"^\|\s*(\d+)\s*\|\s*\*\*", txt, re.M)]
        self.assertGreaterEqual(len(nums), 90)
        self.assertEqual(nums, list(range(1, len(nums) + 1)), "Non-contiguous or duplicate app row numbers")
        hm = re.search(r"## 二、(\d+) 款应用兼容总表", txt)
        self.assertIsNotNone(hm, "Missing section II total count header")
        self.assertEqual(int(hm.group(1)), len(nums))


if __name__ == "__main__":
    unittest.main()
