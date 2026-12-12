#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""zizhan F-01/F-03a: GPU client window layout and slot admission, ASan/UBSan, no phone."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def find_cxx() -> str:
    env = os.environ.get("CXX")
    if env:
        return env
    cc = os.environ.get("CC", "")
    if cc.endswith("gcc"):
        return cc[:-3] + "g++"
    if cc.endswith("clang"):
        return cc + "++"
    for cand in ("c++", "clang++", "g++"):
        if shutil.which(cand):
            return cand
    raise RuntimeError("no C++ compiler")


def check_source() -> None:
    pub = (ROOT / "drivers/PongAdreno/submit/NativeAdrenoPublish.cpp").read_text(encoding="utf-8")
    assert '#include "ZizhanGpuWindows.h"' in pub
    assert "zizhan_gpu_windows::pick(name_,g.slots)" in pub
    assert "(&kClientWindows)[NativeAdrenoMaxClients]=zizhan_gpu_windows::kWindows" in pub
    # The old first-come table and its WebKit-only order are gone (one source of truth).
    assert "0x0AAA9000ull" not in pub and "kWeb[]" not in pub
    # Window scope and the close log keep using the shared table.
    assert pub.count("kClientWindows[slot") >= 2 and "kClientWindows[slot_]" in pub
    header = (ROOT / "drivers/PongAdreno/submit/ZizhanGpuWindows.h").read_text(encoding="utf-8")
    cp = (ROOT / "drivers/PongAdreno/PongAdrenoCp.cpp").read_text(encoding="utf-8")
    assert '#include "submit/ZizhanGpuWindows.h"' in cp
    assert "mib=zizhan_gpu_pool_next(mib)" in cp and "mib>>=1)" not in cp
    assert "if(pool>1536) {pool=1536;}" in cp
    assert "gpu->vm.attach(&ops->smmu,gpu->context.configHandle(),gpu->context.streamsHandle(),&lower,nullptr,262144,262144);" in cp
    mem = (ROOT / "drivers/PongAdreno/submit/NativeAdrenoMemory.cpp").read_text(encoding="utf-8")
    assert "PoolExtent free[2048];" in mem and "if(pool.count>=2048)" in mem
    boot = (ROOT / "scripts/build-ipados18-prelinked-boot.py").read_text(encoding="utf-8")
    assert "'pong_gpu_pool_mib=1536'" in boot and "'pong_gpu_pool_mib=768'" not in boot
    # Single-statement ifs keep braces (GCC 14 -Werror=misleading-indentation policy).
    for line in header.splitlines():
        stripped = line.strip()
        if re.match(r"^(if|for|while)\s*\(.*\)\s*[^{;]*;$", stripped):
            raise AssertionError("brace-less control statement: " + stripped)


def slot_assert_unit() -> str:
    """NativeAdrenoPublish.cpp's slot-count static_assert with the real NativeAdrenoMaxClients enum, so the
    host (CI GCC included) compiles the exact comparison the kernel build sees (Gate A -Werror=enum-compare)."""
    pub = (ROOT / "drivers/PongAdreno/submit/NativeAdrenoPublish.cpp").read_text(encoding="utf-8")
    asserts = re.findall(r"static_assert\([^;]*zizhan_gpu_windows::kSlots[^;]*\);", pub, flags=re.S)
    assert len(asserts) == 1, asserts
    assert "static_cast<unsigned>(zizhan_gpu_windows::kSlots)==static_cast<unsigned>(NativeAdrenoMaxClients)" in asserts[0]
    uc = (ROOT / "drivers/PongAdreno/submit/NativeAdrenoUserClient.h").read_text(encoding="utf-8")
    enum = re.search(r"enum : unsigned \{NativeAdrenoMaxClients=\d+\};", uc)
    assert enum, "NativeAdrenoMaxClients declaration changed"
    return ('#include "ZizhanGpuWindows.h"\n' + enum.group(0) + "\n" + asserts[0] + "\n"
            "unsigned zizhan_slot_assert_unit() { return NativeAdrenoMaxClients; }\n")


def main() -> None:
    check_source()
    cxx = find_cxx()
    with tempfile.TemporaryDirectory(prefix="zizhan-gpu-windows-") as td:
        unit = Path(td) / "slot-assert.cpp"
        unit.write_text(slot_assert_unit(), encoding="utf-8")
        subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wenum-compare",
                        "-I" + str(ROOT / "drivers/PongAdreno/submit"), "-c", str(unit), "-o", str(Path(td) / "slot-assert.o")],
                       check=True, timeout=60)
        binary = Path(td) / "gpu-windows"
        subprocess.run([cxx, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-Wmisleading-indentation",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I" + str(ROOT / "drivers/PongAdreno/submit"),
                        str(ROOT / "tools/zizhan/tests/zizhan-gpu-windows.cpp"), "-o", str(binary)],
                       check=True, timeout=60)
        subprocess.run([str(binary)], check=True, timeout=30)


if __name__ == "__main__":
    main()
