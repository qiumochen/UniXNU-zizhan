#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host Task #38: static contract for the default-off PongMetalAllocAccount.h hook-up in
drivers/PongMetal/NativeBridgeMetalFrontend.mm, plus the header's own ASan/UBSan/TSan unit test.

The behavioural side (default-off silence, exact alloc/dealloc pairing, 32 MiB step log) runs against the
real frontend in tools/zizhan/tests/p0-upstream-gpu.py (macOS live frontend). Pure host test, no hardware.
"""
from __future__ import annotations

from pathlib import Path
import os
import platform
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
FRONTEND = REPO / "drivers/PongMetal/NativeBridgeMetalFrontend.mm"
HEADER = REPO / "drivers/PongMetal/PongMetalAllocAccount.h"
CPP_TEST = REPO / "tools/zizhan/tests/pong-metal-alloc-account.cpp"

BLOCK_BEGIN = "// Allocation accounting (Host Task #38;"
BLOCK_END = "@interface NBObject : NSObject"


def _unbraced_ifs(text: str) -> list[str]:
    """Every `if(...)` whose condition is not followed by `{` (a bare single-line if)."""
    bad: list[str] = []
    for m in re.finditer(r"\bif\s*\(", text):
        i = m.end()
        depth = 1
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        rest = text[i:].lstrip()
        if not rest.startswith("{"):
            bad.append(text[m.start():m.start() + 80].splitlines()[0])
    return bad


class FrontendAllocAccountContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = FRONTEND.read_text(encoding="utf-8")
        a = cls.src.index(BLOCK_BEGIN)
        b = cls.src.index(BLOCK_END)
        cls.block = cls.src[a:b]

    def test_header_included_once_and_step_is_32_mib(self) -> None:
        self.assertEqual(self.src.count('#include "PongMetalAllocAccount.h"'), 1)
        self.assertIn("kProbeStepBytes = UINT64_C(32) << 20", HEADER.read_text(encoding="utf-8"))

    def test_default_off_switch_names_and_single_configure_site(self) -> None:
        self.assertIn("static std::atomic<bool> gAllocAccountOn{false};", self.block)
        self.assertIn('getenv("ZIZHAN_METAL_ALLOC_ACCOUNT")', self.block)
        self.assertIn('!strcmp(env,"1")', self.block)  # only the literal "1" switches it on
        self.assertIn('const char *name="zizhan_metal_alloc_probe";', self.block)
        self.assertIn("gAllocAccountOn.store(true", self.block)
        # The switch is only ever stored from allocAccountConfigure(), which only native_bridge_metal_open calls.
        self.assertEqual(self.src.count("gAllocAccountOn.store("), 1)
        self.assertEqual(self.src.count("allocAccountConfigure();"), 1)
        opener = self.src[self.src.index('extern "C" id native_bridge_metal_open('):]
        self.assertLess(opener.index("allocAccountConfigure();"), opener.index("nmb_device_open("))

    def test_boot_arg_sources_zizhan_first_then_kernel(self) -> None:
        # /chosen zizhan-boot-args (kern.zizhan_bootargs) carries every extension switch; kern.bootargs is the fallback.
        cfg = self.block[self.block.index("static void allocAccountConfigure() {"):]
        cfg = cfg[:cfg.index("\n}\n")]
        z = cfg.index('bootArgsSourceFlag("kern.zizhan_bootargs",name)')
        k = cfg.index('bootArgsSourceFlag("kern.bootargs",name)')
        self.assertLess(z, k, "kern.zizhan_bootargs must be probed before kern.bootargs")
        self.assertIn('source="zizhan-boot-arg";', cfg)
        self.assertIn('source="boot-arg";', cfg)
        self.assertEqual(self.src.count('sysctlbyname('), 1, "one sysctl call site, shared by both sources")
        self.assertEqual(self.src.count("bootArgsSourceFlag("), 3)  # definition + the two probes
        read = self.block[self.block.index("static int bootArgsSourceFlag("):]
        read = read[:read.index("\n}\n")]
        self.assertIn("char args[2048]={};size_t size=sizeof args-1;", read)
        self.assertIn("args[sizeof args-1]=0;", read)
        self.assertLess(read.index("sysctlbyname(sysctlName,args,&size,nullptr,0)"), read.index("args[sizeof args-1]=0;"))
        self.assertIn("return -1;", read)  # an unreadable sysctl falls through to the next source
        # A source that names the switch decides: =0 must not be overridden by a later source.
        self.assertIn("} else if(flag<0) {", cfg)

    def test_boot_arg_parser_behaviour(self) -> None:
        cc = shutil.which("clang++") or shutil.which("g++")
        if cc is None:
            self.skipTest("no C++ compiler")
        fn = self.block[self.block.index("static int bootArgsFlag("):]
        fn = fn[:fn.index("\n}\n") + 3]
        harness = (
            "#include <cstdio>\n#include <cstdlib>\n#include <cstring>\n" + fn + "\n"
            "static int g_checks = 0;\n"
            "#define EXPECT(args, want) do { ++g_checks; if (bootArgsFlag(args, \"zizhan_metal_alloc_probe\") != (want)) {"
            " std::fprintf(stderr, \"FAIL %s want %d got %d\\n\", args, (want), bootArgsFlag(args, \"zizhan_metal_alloc_probe\")); std::exit(1); } } while (0)\n"
            "int main() {\n"
            "  EXPECT(\"\", -1);\n"
            "  EXPECT(\"debug=0x14e serial=3\", -1);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe=1\", 1);\n"
            "  EXPECT(\"a=1 zizhan_metal_alloc_probe=1 b=2\", 1);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe=1 b=2\", 1);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe=0\", 0);\n"
            "  EXPECT(\"x=1 zizhan_metal_alloc_probe=0 y=1\", 0);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe=10\", 0);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe=\", 0);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe\", -1);\n"
            "  EXPECT(\"xzizhan_metal_alloc_probe=1\", -1);\n"
            "  EXPECT(\"zizhan_metal_alloc_probe_x=1\", -1);\n"
            "  EXPECT(\"xzizhan_metal_alloc_probe=1 zizhan_metal_alloc_probe=1\", 1);\n"
            "  std::printf(\"bootArgsFlag: PASS (%d checks)\\n\", g_checks);\n"
            "  return 0;\n}\n"
        )
        with tempfile.TemporaryDirectory(prefix="zizhan-bootargs-") as td:
            src = Path(td) / "t.cpp"
            exe = Path(td) / "t"
            src.write_text(harness, encoding="utf-8")
            subprocess.run([cc, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", str(src), "-o", str(exe)],
                           check=True, timeout=60)
            res = subprocess.run([str(exe)], check=True, timeout=30, capture_output=True, text=True)
            self.assertIn("PASS", res.stdout)

    def test_disabled_fast_path_is_one_atomic_load(self) -> None:
        self.assertIn("gAllocAccountOn.load(std::memory_order_relaxed)", self.block)
        for fn in ("accountAlloc", "accountRefused"):
            body = self.block[self.block.index(f"static {'NBAccountTag' if fn == 'accountAlloc' else 'void'} {fn}("):]
            body = body[:body.index("\n}\n")]
            self.assertIn("allocAccountEnabled()", body.splitlines()[1], f"{fn}: enabled check must come first")
        # accountFree is guarded by the per-object tag, so a switch-off object never subtracts.
        self.assertIn("if(tag.on) {gAllocAccount.onFree(tag.bytes);}", self.block)

    def test_alloc_sites_and_pairing(self) -> None:
        kinds = re.findall(r'accountTag=accountAlloc\("(\w+)"', self.src)
        self.assertEqual(sorted(kinds), ["buffer", "buffer", "heap", "texture"])
        self.assertEqual(self.src.count("accountTag="), 4, "only owned buffers, standalone textures and heaps are charged")
        # Each charged class gives back exactly its tag before releasing the runtime handle.
        for cls, release in (("NBBuffer", "nmb_buffer_release"), ("NBTexture", "nmb_texture_release"), ("NBHeap", "nmb_heap_release")):
            impl = self.src[self.src.index(f"@implementation {cls}\n"):]
            dealloc = impl[impl.index("- (void)dealloc"):]
            dealloc = dealloc[:dealloc.index(release) + len(release)]
            self.assertIn("accountFree(_accountTag)", dealloc, f"{cls} dealloc must give the charge back")
        self.assertEqual(self.src.count("accountFree(_accountTag)"), 3)
        # Views, textures over a buffer/IOSurface and no-copy imports are never charged (no double count).
        for marker in ("- (id<MTLTexture>)view:(NmbTexture *)handle {", "static NBTexture *textureOnBuffer(", "static NBTexture *textureOnSurface(",
                       "static NBBuffer *surfaceBuffer(", "- (id<MTLBuffer>)newBufferWithBytesNoCopy:"):
            start = self.src.index(marker)
            end = self.src.index("\n}\n", start) if "\n}\n" in self.src[start:start + 6000] else start + 3000
            self.assertNotIn("accountAlloc(", self.src[start:end], marker)
            self.assertNotIn("accountTag=", self.src[start:end], marker)

    def test_refusals_are_counted_where_they_are_logged(self) -> None:
        refused = re.findall(r'accountRefused\(\);NBLOG\(@"native-metal: (\w+) refused', self.src)
        self.assertEqual(sorted(refused), ["buffer", "buffer", "heap", "texture"])
        self.assertEqual(self.src.count("accountRefused();"), 4)

    def test_log_has_no_paths_and_uses_probe_gate(self) -> None:
        self.assertIn("gAllocProbeGate.shouldLog(peak)", self.block)
        log = self.block[self.block.index("NSLog(@\"ZizhanMetal alloc-account: step="):]
        log = log[:log.index(";\n}")]
        self.assertNotRegex(log, r"/Use" r"rs|/var/|/private|\.log|\.txt")

    def test_no_bare_single_line_if_in_new_code(self) -> None:
        self.assertEqual(_unbraced_ifs(self.block), [])
        hook_lines = [ln for ln in self.src.splitlines() if "accountAlloc(" in ln or "accountRefused()" in ln or "accountFree(" in ln]
        self.assertGreaterEqual(len(hook_lines), 8)
        self.assertEqual(_unbraced_ifs("\n".join(ln for ln in hook_lines if "static " not in ln)), [])
        # The telemetry row of the live accounting, added by this task, is braced as well.
        row = self.src[self.src.index("if(allocAccountEnabled()) {\n  const pongmetal::alloc::AllocSnapshot a="):]
        self.assertEqual(_unbraced_ifs(row[:row.index('und=%llu"')]), [])


class HeaderSanitizerRun(unittest.TestCase):
    def _run(self, sanitize: str, extra: list[str]) -> None:
        cc = shutil.which("clang++") or shutil.which("g++")
        if cc is None:
            self.skipTest("no C++ compiler")
        with tempfile.TemporaryDirectory(prefix="zizhan-alloc-san-") as td:
            exe = Path(td) / "t"
            subprocess.run([cc, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-fsanitize={sanitize}", *extra,
                            f"-I{HEADER.parent}", str(CPP_TEST), "-o", str(exe)], check=True, timeout=120)
            run_cmd = [str(exe)]
            if sanitize == "thread" and os.uname().sysname == "Linux":
                sa = shutil.which("setarch")
                if sa:
                    run_cmd = [sa, platform.machine(), "-R", str(exe)]
            subprocess.run(run_cmd, check=True, timeout=120)

    def test_asan_ubsan(self) -> None:
        self._run("address,undefined", [])

    def test_tsan(self) -> None:
        self._run("thread", ["-pthread"])


if __name__ == "__main__":
    unittest.main()
