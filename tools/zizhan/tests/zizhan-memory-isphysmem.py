#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host regression suite for 0050-zizhan-pong-multibank-isphysmem.patch (K-1 / K-2 / K-3).

Verifies:
  1. Patch registration in patches/xnu-ipados18/series, exact 4-file scope,
     zero git-apply whitespace warnings, and clean forward/reverse roundtrip.
  2. Guard & ABI invariants:
     - K-1 (osfmk/mach/arm/vm_param.h + osfmk/arm64/arm_vm_init.c):
       !defined(ASSEMBLER) && !defined(__ASSEMBLER__), PONG || ARM64_BOARD_CONFIG_PONG,
       extern "C" C++ linkage, exact bool pmap_pong_pa_valid(uint64_t pa) signature
       matching 0001-pong-darwin24.patch, single forward-hoisted kva_active definition
       before #if defined(PONG), and !kva_active || (pong_ram_range_count == 0) early
       bootstrap fallback across [pong_ram_init, TTBR1_EL1 switch).
     - K-2 (osfmk/arm64/caches_asm.s):
       ARM64_STACK_PROLOG + PUSH_FRAME + unconditional mov w1, w1 BEFORE cbz w2 +
       16-byte aligned x1 spill around bl EXT(phystokv) + bl EXT(InvalidatePoU_IcacheRegion) +
       POP_FRAME + ARM64_STACK_EPILOG.
     - K-3 (osfmk/vm/vm_resident.c):
       RESET_STATE_OF_RUN(); goto did_consider; (preserving MAX_CONSIDERED_BEFORE_YIELD
       lock-latency relief without early break or un-yielded continue).
  3. Default configs/pong-memory-sm8475.json (9728 MiB) remains untouched.
  4. C model + native ARM64 ABI execution under -Wall -Wextra -Werror -fsanitize=address,undefined,
     plus exhaustive 39-region no-map and 3-hole rejection parsed directly from dts/zizhan.dts.
  5. When macOS iOS SDK is available, -target arm64-apple-ios18.0-macho -mkernel syntax/symbol
     verification in assembler (.s), C (.c), and C++17 (.cpp) modes.
"""
import json
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
PATCH_0001 = ROOT / "patches/xnu-ipados18/0001-pong-darwin24.patch"
PATCH_0050 = ROOT / "patches/xnu-ipados18/0050-zizhan-pong-multibank-isphysmem.patch"
SERIES = ROOT / "patches/xnu-ipados18/series"
DTS_PATH = ROOT / "dts/zizhan.dts"
ZIZHAN_MEM_CFG = ROOT / "configs/zizhan-memory-sm8475.json"
PONG_MEM_CFG = ROOT / "configs/pong-memory-sm8475.json"
C_TEST = ROOT / "tools/zizhan/tests/zizhan-memory-isphysmem.c"


def parse_dts_dram_and_nomap(dts_text: str) -> tuple[list[tuple[int, int]], list[tuple[int, int]]]:
    mem_match = re.search(
        r'memory@80000000\s*\{\s*device_type\s*=\s*"memory";\s*reg\s*=\s*([^;]+);',
        dts_text,
    )
    if not mem_match:
        raise ValueError("missing memory@80000000 in dts/zizhan.dts")
    cells = [int(x, 16) for x in re.findall(r"0x[0-9a-fA-F]+", mem_match.group(1))]
    dram = []
    for i in range(0, len(cells), 4):
        base = (cells[i] << 32) | cells[i + 1]
        size = (cells[i + 2] << 32) | cells[i + 3]
        dram.append((base, base + size))
    dram.sort()

    rm_pos = dts_text.index("reserved-memory {")
    depth = 0
    end_pos = rm_pos
    while end_pos < len(dts_text):
        if dts_text[end_pos] == "{":
            depth += 1
        elif dts_text[end_pos] == "}":
            depth -= 1
            if depth == 0:
                break
        end_pos += 1
    rm_body = dts_text[rm_pos : end_pos + 1]
    nomap = []
    for node_match in re.finditer(r"([A-Za-z0-9_@.-]+)\s*\{([^{}]*)\};", rm_body):
        body = node_match.group(2)
        if "no-map;" not in body:
            continue
        reg_match = re.search(r"reg\s*=\s*<([^>]+)>;", body)
        if not reg_match:
            raise ValueError("no-map node without reg")
        rcells = [int(x, 0) for x in reg_match.group(1).split()]
        rbase = (rcells[0] << 32) | rcells[1]
        rsize = (rcells[2] << 32) | rcells[3]
        nomap.append((rbase, rbase + rsize))
    nomap.sort()
    return dram, nomap


def reconstruct_patch_files(patch_text: str) -> dict[str, str]:
    files: dict[str, list[str]] = {}
    cur = None
    for line in patch_text.splitlines():
        if line.startswith("--- a/"):
            cur = line[6:]
            files[cur] = []
        elif line.startswith("+++ b/"):
            continue
        elif line.startswith("@@ ") and cur:
            start = int(re.match(r"@@ -(\d+)", line)[1])
            while len(files[cur]) < start - 1:
                files[cur].append(f"/* context {len(files[cur])} */")
        elif cur and line.startswith((" ", "-")):
            files[cur].append(line[1:])
    return {rel: "\n".join(src) + "\n" for rel, src in files.items()}


class XnuMultibankIsphysmemTests(unittest.TestCase):
    def test_patch_scope_series_and_roundtrip(self):
        self.assertTrue(PATCH_0050.is_file(), "missing 0050 patch")
        series_entries = [
            line.strip()
            for line in SERIES.read_text().splitlines()
            if line.strip() and not line.startswith("#")
        ]
        self.assertIn(PATCH_0050.name, series_entries)

        patch_text = PATCH_0050.read_text()
        originals = reconstruct_patch_files(patch_text)
        self.assertEqual(
            sorted(originals.keys()),
            [
                "osfmk/arm64/arm_vm_init.c",
                "osfmk/arm64/caches_asm.s",
                "osfmk/mach/arm/vm_param.h",
                "osfmk/vm/vm_resident.c",
            ],
        )

        with tempfile.TemporaryDirectory(prefix="zizhan-0050-roundtrip-") as td:
            subprocess.run(["git", "init", "-q"], cwd=td, check=True, timeout=10)
            for rel, content in originals.items():
                p = Path(td) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            for flags in (
                ["--check", "--whitespace=error"],
                ["--whitespace=error"],
                ["--reverse", "--check"],
                ["--reverse"],
            ):
                subprocess.run(
                    ["git", "apply", *flags, str(PATCH_0050)],
                    cwd=td,
                    check=True,
                    capture_output=True,
                    timeout=10,
                )
            for rel, content in originals.items():
                self.assertEqual((Path(td) / rel).read_text(), content)

    def test_patch_guards_abi_and_default_baseline_invariants(self):
        patch_text = PATCH_0050.read_text()
        patch_0001_text = PATCH_0001.read_text()

        # Prototype parity with 0001-pong-darwin24.patch osfmk/arm/pmap.h
        self.assertIn("+bool pmap_pong_pa_valid(uint64_t pa);", patch_0001_text)
        self.assertIn("extern bool                     pmap_pong_pa_valid(uint64_t pa);", patch_text)
        self.assertNotIn("boolean_t pmap_pong_pa_valid", patch_text)

        # K-1 header & early-boot fallback guards (!kva_active || pong_ram_range_count == 0)
        self.assertIn(
            "#if (defined(PONG) || defined(ARM64_BOARD_CONFIG_PONG)) && !defined(ASSEMBLER) && !defined(__ASSEMBLER__)",
            patch_text,
        )
        self.assertIn('#ifdef __cplusplus\n+extern "C" {', patch_text)
        self.assertIn("#define isphysmem(a)            (pmap_pong_pa_valid((uint64_t)(a)))", patch_text)
        self.assertIn("+SECURITY_READ_ONLY_LATE(static boolean_t)               kva_active = FALSE;", patch_text)
        self.assertIn("-SECURITY_READ_ONLY_LATE(static boolean_t)               kva_active = FALSE;", patch_text)
        self.assertIn("if (__improbable(!kva_active || (pong_ram_range_count == 0))) {", patch_text)
        self.assertNotIn("if (__improbable(pong_ram_range_count == 0))", patch_text)
        self.assertIn("return ((pa >= gPhysBase) && ((pa - gPhysBase) < gPhysSize));", patch_text)

        # Apply patch onto reconstructed files to verify exact ordering & single definition
        originals = reconstruct_patch_files(patch_text)
        with tempfile.TemporaryDirectory(prefix="zizhan-0050-order-") as td:
            td_path = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=td, check=True, timeout=10)
            for rel, content in originals.items():
                p = td_path / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            subprocess.run(["git", "apply", "--whitespace=error", str(PATCH_0050)], cwd=td, check=True, timeout=10)

            patched_arm_vm = (td_path / "osfmk/arm64/arm_vm_init.c").read_text()
            self.assertEqual(patched_arm_vm.count("kva_active = FALSE;"), 1)
            kva_pos = patched_arm_vm.index("SECURITY_READ_ONLY_LATE(static boolean_t)               kva_active = FALSE;")
            pong_guard_pos = patched_arm_vm.index("#if defined(PONG)")
            pa_valid_pos = patched_arm_vm.index("pmap_pong_pa_valid(uint64_t pa)")
            ptov_pos = patched_arm_vm.index("ptov_table[PTOV_TABLE_SIZE];")
            self.assertLess(kva_pos, pong_guard_pos)
            self.assertLess(pong_guard_pos, pa_valid_pos)
            self.assertLess(pa_valid_pos, ptov_pos)

            # K-2 ARM64 ABI stack frame & strict instruction order (mov w1, w1 BEFORE cbz w2)
            patched_caches_asm = (td_path / "osfmk/arm64/caches_asm.s").read_text()
            pong_asm_block = patched_caches_asm[
                patched_caches_asm.index("#if defined(PONG) || defined(ARM64_BOARD_CONFIG_PONG)") :
                patched_caches_asm.index("#else")
            ]
            ordered_asm = (
                "ARM64_STACK_PROLOG",
                "PUSH_FRAME",
                "mov\t\tw1, w1",
                "cbz\t\tw2, Lcall_invalidate_worker",
                "str\t\tx1, [sp, #-16]!",
                "bl\t\tEXT(phystokv)",
                "ldr\t\tx1, [sp], #16",
                "Lcall_invalidate_worker:",
                "bl\t\tEXT(InvalidatePoU_IcacheRegion)",
                "POP_FRAME",
                "ARM64_STACK_EPILOG",
            )
            cursor = -1
            for insn in ordered_asm:
                nxt = pong_asm_block.find(insn, cursor + 1)
                self.assertGreater(nxt, cursor, f"missing or out-of-order instruction: {insn}")
                cursor = nxt

        # Verify C test harness stays in lock-step with 0050 patch invariants
        c_text = C_TEST.read_text()
        self.assertIn("if (__improbable(!kva_active || (pong_ram_range_count == 0))) {", c_text)
        self.assertLess(c_text.index('"mov w1, w1\\n"'), c_text.index('"cbz w2, 1f\\n"'))
        self.assertIn("0xdeadbeef00000080ULL", c_text)

        # K-3 multi-bank contiguous search state machine
        self.assertIn("RESET_STATE_OF_RUN();", patch_text)
        self.assertIn("goto did_consider;", patch_text)

        # Default shipping 9728 MiB memory configs must stay untouched
        pong_cfg = json.loads(PONG_MEM_CFG.read_text())
        self.assertEqual(pong_cfg["format"], "pong-sm8475-dram-v1")
        self.assertEqual(sum(int(x["size"], 0) for x in pong_cfg["allocatable"]), 12072890368)
        zizhan_cfg = json.loads(ZIZHAN_MEM_CFG.read_text())
        baseline_bytes = sum(int(x["size"], 0) for x in zizhan_cfg["baseline_9728m"])
        self.assertEqual(baseline_bytes, (9728 * 1024 * 1024) - 0x10000)

    def test_c_model_asan_ubsan_and_dts_39_nomap_sweep(self):
        dram, nomap = parse_dts_dram_and_nomap(DTS_PATH.read_text())
        self.assertEqual(len(dram), 6)
        self.assertEqual(len(nomap), 39)

        zcfg = json.loads(ZIZHAN_MEM_CFG.read_text())
        # Place primary 4 GiB bootstrap window first as owned[0], followed by remaining high & low candidates
        owned: list[tuple[int, int]] = [(0x880200000, 0x100000000)]
        for item in zcfg["baseline_9728m"]:
            b = int(item["base"], 0)
            sz = int(item["size"], 0)
            e = b + sz
            if e <= 0x880200000 or b >= 0x980200000:
                owned.append((b, sz))
            else:
                if b < 0x880200000:
                    owned.append((b, 0x880200000 - b))
                if e > 0x980200000:
                    owned.append((0x980200000, e - 0x980200000))
        for item in zcfg["tier1_high_reclaim"]:
            owned.append((int(item["base"], 0), int(item["size"], 0)))
        # Add safe <4 GiB L1 / L5a candidates that do not overlap panel-pool or DXE heap
        owned.append((0x0A2E00000, 0x003200000))
        owned.append((0x0F4600000, 0x003A00000))

        # All 39 no-map regions + 3 physical holes + XBL RAMDUMP + 3 M3 magic guards
        holes = [
            (0x0EA000000, 0x0F4600000),
            (0x839900000, 0x839F00000),
            (0x83BD00000, 0x840000000),
            (0x080640000, 0x080800000),
            (0x085600000, 0x085601000),
            (0x880000000, 0x880010000),
            (0x0A75FF000, 0x0A7600000),
            (0x100000000, 0x800000000),
            (0xA80000000, 0xB00000000),
        ]
        rejected = nomap + holes

        lines = [f"{len(owned)} {len(rejected)}"]
        for b, sz in owned:
            lines.append(f"{b:x} {sz:x}")
        for b, e in rejected:
            lines.append(f"{b:x} {e:x}")
        stdin_payload = "\n".join(lines) + "\n"

        cc = os.environ.get("CC") or shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(cc, "no C compiler found")
        with tempfile.TemporaryDirectory(prefix="zizhan-isphysmem-c-") as td:
            binary = Path(td) / "zizhan-memory-isphysmem"
            subprocess.run(
                [
                    *shlex.split(cc),
                    "-std=c11",
                    "-O2",
                    "-g",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-fsanitize=address,undefined",
                    str(C_TEST),
                    "-o",
                    str(binary),
                ],
                check=True,
                timeout=30,
            )
            env = dict(os.environ, ASAN_OPTIONS="detect_leaks=0")
            subprocess.run(
                [str(binary), "--stdin-intervals"],
                input=stdin_payload,
                text=True,
                env=env,
                check=True,
                capture_output=True,
                timeout=15,
            )

    def test_ios18_mkernel_c_cpp_asm_header_when_available(self):
        if platform.system() != "Darwin" or not shutil.which("xcrun"):
            return
        sdk_probe = subprocess.run(
            ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if sdk_probe.returncode != 0:
            return
        ios_sdk = sdk_probe.stdout.strip()

        # Extract the exact patched #ifdef MACH_KERNEL_PRIVATE block from 0050 patch
        originals = reconstruct_patch_files(PATCH_0050.read_text())
        with tempfile.TemporaryDirectory(prefix="zizhan-0050-mkernel-") as td:
            td_path = Path(td)
            subprocess.run(["git", "init", "-q"], cwd=td, check=True, timeout=10)
            for rel, content in originals.items():
                p = td_path / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(content)
            subprocess.run(["git", "apply", str(PATCH_0050)], cwd=td, check=True, timeout=10)

            patched_vm_param = (td_path / "osfmk/mach/arm/vm_param.h").read_text()
            snippet_lines = []
            for line in patched_vm_param.splitlines():
                if line.startswith("/* context "):
                    continue
                if "extern unsigned long" in line or snippet_lines:
                    snippet_lines.append(line)
                    if line.startswith("#define physmap_enclosed"):
                        break
            header = td_path / "vm_param_snippet.h"
            header.write_text(
                "#ifndef TEST_VM_PARAM_SNIPPET_H\n"
                "#define TEST_VM_PARAM_SNIPPET_H\n"
                "#ifndef __ASSEMBLER__\n"
                "typedef unsigned long vm_address_t;\n"
                "#endif\n"
                "#ifndef __ASSEMBLER__\n"
                + "\n".join(snippet_lines)
                + "\n#endif\n"
                "#endif\n"
            )

            common = [
                "xcrun",
                "clang",
                "-isysroot",
                ios_sdk,
                "-target",
                "arm64-apple-ios18.0-macho",
                "-mkernel",
                "-DARM64_BOARD_CONFIG_PONG=1",
                f"-I{td}",
            ]

            asm_src = td_path / "check_asm.s"
            asm_src.write_text('#include "vm_param_snippet.h"\n.text\n.align 2\n_nop_fn:\nret\n')
            subprocess.run(
                [*common, "-c", str(asm_src), "-o", str(td_path / "check_asm.o")],
                check=True,
                timeout=15,
            )

            c_src = td_path / "check_c.c"
            c_src.write_text(
                '#include "vm_param_snippet.h"\n'
                "bool pmap_pong_pa_valid(uint64_t pa);\n"
                "int probe_c(uint64_t pa) { return isphysmem(pa) && physmap_enclosed(pa); }\n"
            )
            subprocess.run(
                [*common, "-Wall", "-Wextra", "-Werror", "-c", str(c_src), "-o", str(td_path / "check_c.o")],
                check=True,
                timeout=15,
            )

            cpp_src = td_path / "check_cpp.cpp"
            cpp_src.write_text(
                '#include "vm_param_snippet.h"\n'
                'extern "C" bool pmap_pong_pa_valid(uint64_t pa);\n'
                'extern "C" int probe_cpp(uint64_t pa) { return isphysmem(pa) && physmap_enclosed(pa); }\n'
            )
            subprocess.run(
                [
                    "xcrun",
                    "clang++",
                    "-isysroot",
                    ios_sdk,
                    "-target",
                    "arm64-apple-ios18.0-macho",
                    "-mkernel",
                    "-std=gnu++17",
                    "-DARM64_BOARD_CONFIG_PONG=1",
                    f"-I{td}",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-c",
                    str(cpp_src),
                    "-o",
                    str(td_path / "check_cpp.o"),
                ],
                check=True,
                timeout=15,
            )

            nm_out = subprocess.check_output(
                ["xcrun", "nm", str(td_path / "check_c.o"), str(td_path / "check_cpp.o")],
                text=True,
                timeout=10,
            )
            self.assertEqual(nm_out.count("U _pmap_pong_pa_valid"), 2)

            # Verify hoisted kva_active + pmap_pong_pa_valid in arm_vm_init.c under -mkernel (PONG=1 and PONG=0)
            # Extract the real post-0001 arm_vm_init.c hunk from 0001-pong-darwin24.patch and apply 0050 onto it
            p0001_lines = PATCH_0001.read_text().splitlines()
            hunk_idx = next(
                idx for idx, ln in enumerate(p0001_lines)
                if ln.startswith("@@ -366,7 +370,90 @@")
            )
            post_0001_block = []
            for ln in p0001_lines[hunk_idx + 1 :]:
                if ln.startswith(("@@ ", "diff --git ")):
                    break
                if ln.startswith((" ", "+")):
                    post_0001_block.append(ln[1:])
            base_arm_vm = [
                "/* pad */",
            ] * 369 + post_0001_block + ["", "#define ARM64_PAGE_UNGUARDED (0)", "#define ARM64_PAGE_GUARDED   (1)"]
            arm_vm_rel = td_path / "real_0001/osfmk/arm64/arm_vm_init.c"
            arm_vm_rel.parent.mkdir(parents=True, exist_ok=True)
            arm_vm_rel.write_text("\n".join(base_arm_vm) + "\n")
            subprocess.run(["git", "init", "-q"], cwd=str(td_path / "real_0001"), check=True, timeout=10)
            subprocess.run(
                ["git", "apply", "--include=osfmk/arm64/arm_vm_init.c", "--whitespace=error", str(PATCH_0050)],
                cwd=str(td_path / "real_0001"),
                check=True,
                timeout=10,
            )
            patched_real_lines = [
                ln for ln in arm_vm_rel.read_text().splitlines()
                if ln != "/* pad */"
            ]
            # Stop right before pong_ram_init() so we compile kva_active, pmap_pong_pa_valid, pa_index, index_pa, ptov_table
            trimmed_lines = []
            skip_ram_init = False
            for ln in patched_real_lines:
                if ln.strip() == "static void":
                    skip_ram_init = True
                    continue
                if skip_ram_init:
                    if ln.strip() == "#endif":
                        skip_ram_init = False
                        trimmed_lines.append(ln)
                    continue
                trimmed_lines.append(ln)

            arm_vm_unit = td_path / "check_arm_vm_init.c"
            arm_vm_unit.write_text(
                "#include <stdbool.h>\n"
                "#include <stdint.h>\n"
                "typedef uint64_t pmap_paddr_t;\n"
                "typedef uintptr_t vm_map_address_t;\n"
                "typedef uintptr_t vm_size_t;\n"
                "typedef int boolean_t;\n"
                "#define FALSE 0\n"
                "#define TRUE 1\n"
                "#define PAGE_SHIFT 14\n"
                "#define SECURITY_READ_ONLY_LATE(t) t\n"
                "#define __improbable(x) __builtin_expect(!!(x), 0)\n"
                "#define PONG_RAM_RANGE_MAX 64\n"
                "struct pong_ram_range { uint64_t start; uint64_t end; uint64_t first_page; };\n"
                "extern unsigned long gPhysBase, gPhysSize;\n"
                "extern void panic(const char *, ...) __attribute__((noreturn));\n"
                "typedef struct {\n"
                "    pmap_paddr_t pa;\n"
                "    vm_map_address_t va;\n"
                + "\n".join(trimmed_lines)
                + "\nboolean_t probe_kva_active_ref(void) { return kva_active + (boolean_t)(uintptr_t)&ptov_table[0]; }\n"
            )
            for extra_defs in (["-DPONG=1"], ["-UPONG", "-UARM64_BOARD_CONFIG_PONG"]):
                subprocess.run(
                    [
                        "xcrun",
                        "clang",
                        "-isysroot",
                        ios_sdk,
                        "-target",
                        "arm64-apple-ios18.0-macho",
                        "-mkernel",
                        *extra_defs,
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-c",
                        str(arm_vm_unit),
                        "-o",
                        str(td_path / "check_arm_vm_init.o"),
                    ],
                    check=True,
                    timeout=15,
                )


if __name__ == "__main__":
    unittest.main()
