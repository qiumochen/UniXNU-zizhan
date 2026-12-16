#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 61 host ASan/UBSan + source-invariant regressions for storage, power/sleep, and userland."""
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".cpp")


def run_cpp_asan() -> None:
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "phase61-audit"
        # Build C drivers with C compiler, C++ test with C++ compiler, ASan+UBSan + stack-frame cap.
        objs = []
        for c_rel in (
            "drivers/PongPower/QcomSmem.c",
            "drivers/PongPower/QcomMdt.c",
            "drivers/PongPower/QcomSmp2p.c",
        ):
            obj = Path(td) / (Path(c_rel).stem + ".o")
            subprocess.run(
                [
                    "cc", "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(ROOT / "drivers/PongPower"),
                    "-c", str(ROOT / c_rel), "-o", str(obj),
                ],
                check=True,
            )
            objs.append(str(obj))
        # Non-ASan compile check enforcing real stack frame < 1024 B (ASan inserts redzones on stack).
        subprocess.run(
            [
                "c++", "-std=c++17", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wframe-larger-than=1024",
                "-I", str(ROOT / "drivers/NativeRamBlock"),
                "-I", str(ROOT / "drivers/PongPower"),
                "-c", str(SRC), "-o", str(Path(td) / "stack-check.o"),
            ],
            check=True,
        )
        subprocess.run(
            [
                "c++", "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "drivers/NativeRamBlock"),
                "-I", str(ROOT / "drivers/PongPower"),
                str(SRC), *objs, "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def check_source_invariants() -> None:
    # 1. NativeRamBlock isBig + mode==1 safety & free() cleanup without isBig gate
    ram = (ROOT / "drivers/NativeRamBlock/NativeRamBlock.cpp").read_text(encoding="utf-8")
    assert "mode == 2 || isBig" in ram, "NativeRamBlock must handle isBig in read-only resume"
    assert "!self->sparse.pages" in ram, "NativeRamBlock Loader must guard sparse.pages != nullptr"
    assert "overlay.active=false" in ram, "NativeRamBlock direct write error must deactivate overlay"
    assert "if (isBig) {" not in ram.split("void NativeRamBlock::free()", 1)[1], (
        "NativeRamBlock::free() must free big.index/big.page even if start() failed before isBig=true"
    )

    # 2. PongBattery ADSP SSR ring drain + free() override
    batt = (ROOT / "drivers/PongPower/PongBattery.cpp").read_text(encoding="utf-8")
    assert "void free() override" in batt, "AppleSmartBattery must override free()"
    assert "if (!self->wasUp)" in batt, "PongBattery inboxAction must not process stale ring entries when !wasUp"

    # 3. PongAdsp fatal clears gSharedReady & acquires gClientCount
    adsp = (ROOT / "drivers/PongPower/PongAdsp.cpp").read_text(encoding="utf-8")
    assert "__atomic_store_n(&gSharedReady, 0, __ATOMIC_RELEASE)" in adsp
    assert "__atomic_load_n(&gClientCount, __ATOMIC_ACQUIRE)" in adsp

    # 4. ZizhanSleep WILL_SLEEP ordering: gSleepInProgress set BEFORE clearing gSleepRequestArmed
    sleep_h = (ROOT / "drivers/ArmDTPlatform/ZizhanSleep.h").read_text(encoding="utf-8")
    will_sleep = sleep_h.split("case kIOMessageSystemWillSleep:", 1)[1].split("case kIOMessageSystemWillNotSleep:", 1)[0]
    pos_prog = will_sleep.index("__atomic_store_n(&gSleepInProgress, 1u, __ATOMIC_RELEASE)")
    pos_armed = will_sleep.index("__atomic_exchange_n(&gSleepRequestArmed, 0u, __ATOMIC_ACQ_REL)")
    assert pos_prog < pos_armed, "gSleepInProgress must be published before clearing gSleepRequestArmed"

    # 5. Userland boot-args parity: init.c, wifi-service18.m, settings_compat18.c, wifi_ui_probe18.h
    init_c = (ROOT / "userland/init.c").read_text(encoding="utf-8")
    assert init_c.count('"kern.bootargs"') == 1, "init.c must route all boot-arg reads through read_bootargs()"
    assert '"kern.zizhan_bootargs"' in init_c
    assert "if (fd < 0 && errno == 17)" in init_c and "S_IFREG" in init_c, (
        "init.c prepare_var() must recover from stale regular .pong-write-check EEXIST"
    )

    wifi_m = (ROOT / "userland/wifi-service18.m").read_text(encoding="utf-8")
    assert '"kern.zizhan_bootargs"' in wifi_m, "wifi-service18.m must prefer kern.zizhan_bootargs"
    assert "probe_session" in wifi_m, "wifi-service18.m must check Setup: binding before creating repair_session"

    settings_c = (ROOT / "userland/settings_compat18.c").read_text(encoding="utf-8")
    assert "settings_hook_lock" in settings_c and "swizzle_publish_imp" in settings_c
    assert settings_c.count('"kern.bootargs"') == 1, "settings_compat18.c must read kern.zizhan_bootargs first"

    probe_h = (ROOT / "userland/wifi_ui_probe18.h").read_text(encoding="utf-8")
    assert "wifi_probe_table=nil;" in probe_h, "wifi_probe_table must be cleared every tick"
    assert '"kern.bootargs"' not in probe_h, "wifi_ui_probe_start must use settings_boot_option()"

    # 6. sleepserver.m ARC ownership fix + class_tree_conforms + nil reply guards
    sleep_m = (ROOT / "userland/sleepserver.m").read_text(encoding="utf-8")
    assert "create_mach_listener(" in sleep_m
    assert "__bridge_retained void *)[NSXPCListener alloc]" in sleep_m
    assert "__bridge_transfer NSXPCListener *" in sleep_m
    assert "class_tree_conforms(" in sleep_m

    # 7. zizhan-tz-wake18.h checks allow_power_change before IORegisterForSystemPower
    tz_h = (ROOT / "userland/zizhan-tz-wake18.h").read_text(encoding="utf-8")
    assert "!ctx.allow_power_change" in tz_h

    # 8. ui_compat18.c atomic release/acquire for CBSliderCommitTelemetry & CAMetalLayer XR hooks
    ui_c = (ROOT / "userland/ui_compat18.c").read_text(encoding="utf-8")
    assert "static _Atomic(IMP) cb_telemetry_add_original;" in ui_c
    assert "static _Atomic(IMP) cametal_xr_set_pf_original;" in ui_c


def main() -> None:
    run_cpp_asan()
    check_source_invariants()
    print("PASS phase61-audit (ASan/UBSan + stack-frame + source invariants)")


if __name__ == "__main__":
    main()
