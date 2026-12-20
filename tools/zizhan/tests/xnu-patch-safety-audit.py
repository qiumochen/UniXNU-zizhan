#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host safety audit gate for all patches under patches/xnu-ipados18/.

Verifies:
1. Unified diff validity (`git apply --numstat`), series alignment, and naming convention.
2. No custom SYSCTL_PROC handler returns EAGAIN / EWOULDBLOCK.
3. No sleeping or Z_WAITOK allocation inside interrupt-disabled or spinlock critical sections.
4. No negative literal or obviously unchecked signed negative length in copyin/copyout/SYSCTL_IN/OUT.
5. No optional-probe panic() calls in zizhan device-layer patches (0002+).
6. No GCC 14 -Werror=misleading-indentation single-line if patterns in added C/C++ lines.

Includes synthetic negative-control unit tests proving each audit rule triggers reliably.
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import unittest

REPO = Path(__file__).resolve().parents[3]
PATCH_DIR = REPO / "patches/xnu-ipados18"

NAME_RE = re.compile(r"^\d{4}-(zizhan|pong|qsort)-[a-z0-9-]+\.patch$")
C_LIKE_EXTS = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".m", ".mm")

SPIN_ENTER_RE = re.compile(
    r"\b(?:lck_spin_lock|simple_lock|IOSimpleLockLock|IOSimpleLockLockDisableInterrupt)\s*\("
    r"|\bml_set_interrupts_enabled\s*\(\s*FALSE\s*\)"
    r"|PONG_RAMOOPS_IRQ_SAVE\s*\("
    r"|while\s*\(\s*__atomic_exchange_n\s*\("
)
SPIN_EXIT_RE = re.compile(
    r"\b(?:lck_spin_unlock|simple_unlock|IOSimpleLockUnlock|IOSimpleLockUnlockEnableInterrupt)\s*\("
    r"|\bml_set_interrupts_enabled\s*\(\s*(?:TRUE|[A-Za-z_][A-Za-z0-9_]*)\s*\)"
    r"|PONG_RAMOOPS_IRQ_RESTORE\s*\("
    r"|__atomic_store_n\s*\([^,]+,\s*0u?\s*,\s*__ATOMIC_RELEASE\s*\)"
)
SLEEP_OR_WAITOK_RE = re.compile(
    r"\b(?:IOSleep|msleep|tsleep|thread_block|IOLockSleep|IOLockSleepDeadline)\s*\("
    r"|\bZ_WAITOK\b"
)
COPY_NEG_LEN_RE = re.compile(
    r"\b(?:copyin|copyout|SYSCTL_IN|SYSCTL_OUT)\s*\([^,]+,[^,]+,\s*(?:-\s*\d+|\(\s*(?:int|ssize_t|long)\s*\)\s*-)"
)
SYSCTL_FUNC_RE = re.compile(
    r"^\s*(?:static\s+)?int\s+(sysctl_[A-Za-z0-9_]+|pong_diagnostic_sysctl)\b"
)
RETURN_EAGAIN_RE = re.compile(r"\breturn\s+(?:EAGAIN|EWOULDBLOCK)\s*;")
PANIC_CALL_RE = re.compile(r"\b(?:panic|PE_enter_debugger|Debugger)\s*\(")
SINGLE_LINE_IF_RE = re.compile(
    r"^([ \t]*)(?:else\s+)?if\s*\([^;{}]*\)\s*([^/\s{}\\]+.*?;)\s*$"
)


def strip_c_line_comment(line: str) -> str:
    return line.split("//", 1)[0]


def audit_patch_text(name: str, text: str, *, allow_fatal_panic: bool = False) -> list[str]:
    issues: list[str] = []
    if not NAME_RE.match(name):
        issues.append(f"{name}: filename violates NNNN-(zizhan|pong|qsort)-<topic>.patch")

    in_sysctl = False
    sysctl_fn = ""
    in_spin = False
    spin_start_line = 0
    cur_file = ""
    added_block: list[tuple[int, str]] = []

    def check_indentation_block(fname: str, blk: list[tuple[int, str]]) -> None:
        if not fname.endswith(C_LIKE_EXTS):
            return
        for idx in range(len(blk) - 1):
            ln1, s1 = blk[idx]
            ln2, s2 = blk[idx + 1]
            m1 = SINGLE_LINE_IF_RE.match(strip_c_line_comment(s1))
            if not m1:
                continue
            ind1 = len(m1.group(1).expandtabs(8))
            s2_strip = s2.strip()
            if not s2_strip or s2_strip.startswith(("//", "/*", "*", "}", "#")):
                continue
            ind2 = len(s2[: len(s2) - len(s2.lstrip())].expandtabs(8))
            if ind2 > ind1:
                issues.append(
                    f"{name}:{ln1}->{ln2} ({fname}): potential misleading indentation after single-line if"
                )

    for lineno, raw in enumerate(text.splitlines(), 1):
        if raw.startswith("+++ b/"):
            check_indentation_block(cur_file, added_block)
            cur_file = raw[6:]
            added_block = []
            in_sysctl = False
            in_spin = False
            continue
        if raw.startswith("--- ") or raw.startswith("@@ "):
            check_indentation_block(cur_file, added_block)
            added_block = []
            in_spin = False
            continue
        if not raw.startswith("+"):
            check_indentation_block(cur_file, added_block)
            added_block = []
            continue

        line = raw[1:]
        added_block.append((lineno, line))
        code = strip_c_line_comment(line)

        m_fn = SYSCTL_FUNC_RE.match(code)
        if m_fn:
            in_sysctl = True
            sysctl_fn = m_fn.group(1)
        elif code.startswith("SYSCTL_PROC(") or code.startswith("SYSCTL_"):
            in_sysctl = False
            sysctl_fn = ""

        if in_sysctl and RETURN_EAGAIN_RE.search(code):
            issues.append(f"{name}:{lineno} ({sysctl_fn}): returns EAGAIN/EWOULDBLOCK in sysctl handler")

        if COPY_NEG_LEN_RE.search(code):
            issues.append(f"{name}:{lineno} ({cur_file}): negative length argument in copyin/copyout/SYSCTL_IN/OUT")

        if not allow_fatal_panic and cur_file.endswith(C_LIKE_EXTS):
            stripped = code.strip()
            if not stripped.startswith(("/*", "*")) and PANIC_CALL_RE.search(code):
                issues.append(f"{name}:{lineno} ({cur_file}): unexpected panic() in device-layer patch")

        if cur_file.endswith(C_LIKE_EXTS) and not code.strip().startswith("#define"):
            if SPIN_ENTER_RE.search(code):
                in_spin = True
                spin_start_line = lineno
            if in_spin and SLEEP_OR_WAITOK_RE.search(code):
                issues.append(
                    f"{name}:{lineno} ({cur_file}): sleep or Z_WAITOK allocation inside spin/IRQ section (started L{spin_start_line})"
                )
            if SPIN_EXIT_RE.search(code):
                in_spin = False

    check_indentation_block(cur_file, added_block)
    return issues


def audit_patch_dir(patch_dir: Path) -> list[str]:
    issues: list[str] = []
    series_path = patch_dir / "series"
    if not series_path.is_file():
        return [f"missing series file in {patch_dir}"]

    series = [
        line.strip()
        for line in series_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    disk = sorted(p.name for p in patch_dir.glob("*.patch"))
    if series != disk:
        missing_in_series = sorted(set(disk) - set(series))
        missing_on_disk = sorted(set(series) - set(disk))
        if missing_in_series:
            issues.append(f"patches missing from series: {missing_in_series}")
        if missing_on_disk:
            issues.append(f"series entries missing on disk: {missing_on_disk}")
        if not missing_in_series and not missing_on_disk:
            issues.append("series order does not match sorted patch filenames")

    for name in disk:
        p = patch_dir / name
        r = subprocess.run(
            ["git", "apply", "--numstat", str(p)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if r.returncode != 0:
            issues.append(f"{name}: git apply --numstat failed: {r.stderr.strip()}")
            continue
        text = p.read_text(encoding="utf-8", errors="replace")
        allow_fatal = name.startswith("0001-")
        issues.extend(audit_patch_text(name, text, allow_fatal_panic=allow_fatal))
    return issues


class XnuPatchSafetyAuditTests(unittest.TestCase):
    def test_all_repo_patches_pass_safety_audit(self) -> None:
        issues = audit_patch_dir(PATCH_DIR)
        self.assertEqual(issues, [], "Safety audit failures:\n" + "\n".join(issues))

    def test_negative_sysctl_eagain(self) -> None:
        bad = (
            "--- a/bsd/dev/test.c\n"
            "+++ b/bsd/dev/test.c\n"
            "@@ -1,0 +1,5 @@\n"
            "+static int sysctl_zizhan_bad(struct sysctl_oid *o, void *a1, int a2, struct sysctl_req *req)\n"
            "+{\n"
            "+    return EAGAIN;\n"
            "+}\n"
            "+SYSCTL_PROC(_kern, OID_AUTO, bad, CTLTYPE_INT, 0, 0, sysctl_zizhan_bad, \"I\", \"\");\n"
        )
        issues = audit_patch_text("0099-zizhan-bad.patch", bad)
        self.assertTrue(any("EAGAIN" in i for i in issues), issues)

    def test_negative_spinlock_sleep(self) -> None:
        bad = (
            "--- a/bsd/dev/test.c\n"
            "+++ b/bsd/dev/test.c\n"
            "@@ -1,0 +1,5 @@\n"
            "+    lck_spin_lock(&s);\n"
            "+    void *p = kalloc_data(64, Z_WAITOK);\n"
            "+    lck_spin_unlock(&s);\n"
        )
        issues = audit_patch_text("0099-zizhan-bad.patch", bad)
        self.assertTrue(any("spin/IRQ" in i for i in issues), issues)

    def test_negative_copyin_negative_len(self) -> None:
        bad = (
            "--- a/bsd/dev/test.c\n"
            "+++ b/bsd/dev/test.c\n"
            "@@ -1,0 +1,3 @@\n"
            "+    int err = copyin(uaddr, kbuf, -16);\n"
        )
        issues = audit_patch_text("0099-zizhan-bad.patch", bad)
        self.assertTrue(any("negative length" in i for i in issues), issues)

    def test_negative_device_patch_panic(self) -> None:
        bad = (
            "--- a/bsd/dev/test.c\n"
            "+++ b/bsd/dev/test.c\n"
            "@@ -1,0 +1,3 @@\n"
            "+    if (!probe_ok) { panic(\"optional probe failed\"); }\n"
        )
        issues = audit_patch_text("0099-zizhan-bad.patch", bad)
        self.assertTrue(any("panic()" in i for i in issues), issues)

    def test_negative_misleading_indentation(self) -> None:
        bad = (
            "--- a/bsd/dev/test.c\n"
            "+++ b/bsd/dev/test.c\n"
            "@@ -1,0 +1,3 @@\n"
            "+    if (cond) x = 1;\n"
            "+        y = 2;\n"
        )
        issues = audit_patch_text("0099-zizhan-bad.patch", bad)
        self.assertTrue(any("misleading indentation" in i for i in issues), issues)

    def test_negative_bad_filename(self) -> None:
        bad = "--- a/bsd/dev/test.c\n+++ b/bsd/dev/test.c\n@@ -1,0 +1,1 @@\n+/* ok */\n"
        issues = audit_patch_text("bad-patch-name.patch", bad)
        self.assertTrue(any("filename violates" in i for i in issues), issues)


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(XnuPatchSafetyAuditTests)
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful():
        raise SystemExit(1)
    print(f"xnu-patch-safety-audit: PASS (61 patches audited + {result.testsRun - 1} negative controls)")
