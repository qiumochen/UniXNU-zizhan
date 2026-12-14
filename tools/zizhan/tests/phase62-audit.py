#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Phase 62 host ASan/UBSan, macOS ObjC++ Metal frontend/presenter, and source-invariant regressions."""
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]
SRC = Path(__file__).resolve().with_suffix(".cpp")


def run_cpp_asan() -> None:
    is_arm64 = platform.machine().lower() in ("arm64", "aarch64")
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "phase62-audit"
        c_files = ["drivers/PongAdreno/PongAdrenoClocks.c"]
        if is_arm64:
            c_files.extend([
                "drivers/PongAdreno/AdrenoFirmware.c",
                "drivers/PongAdreno/PongAdrenoPower.c",
                "drivers/PongAdreno/PongAdrenoGmu.c",
                "drivers/PongAdreno/PongAdrenoHfi.c",
            ])
        objs = []
        for c_rel in c_files:
            obj = Path(td) / (Path(c_rel).stem + ".o")
            extra = ["-include", str(ROOT / "drivers/PongAdreno/PongAdrenoCpProfile.h")] if c_rel.endswith("PongAdrenoGmu.c") else []
            subprocess.run(
                [
                    "cc", "-std=c11", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                    "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                    "-I", str(ROOT / "drivers/PongAdreno"),
                    *extra,
                    "-c", str(ROOT / c_rel), "-o", str(obj),
                ],
                check=True,
            )
            objs.append(str(obj))
        subprocess.run(
            [
                "c++", "-std=c++17", "-O2", "-g", "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "drivers/PongAdreno"),
                str(SRC), *objs, "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def run_macos_presenter_and_metal_test() -> None:
    if sys.platform != "darwin":
        return
    mm_src = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "GpuScanoutPresenter.h"

static int gBufferAllocs = 0;
static int gBufferDeallocs = 0;
static NSUInteger gMockLinearAlign = 0;

@interface MockBuf : NSObject
@property(nonatomic) NSUInteger length;
@property(nonatomic) void *ptr;
@end
@implementation MockBuf
- (instancetype)initWithPtr:(void *)p length:(NSUInteger)len {
    self = [super init];
    if (self) { _ptr = p; _length = len; gBufferAllocs++; }
    return self;
}
- (void)dealloc { gBufferDeallocs++; }
@end

@interface MockBlit : NSObject
@property(nonatomic) int bufferCopies;
@end
@implementation MockBlit
- (void)copyFromBuffer:(id)s sourceOffset:(NSUInteger)so toBuffer:(id)d destinationOffset:(NSUInteger)doff size:(NSUInteger)sz {
    (void)s; (void)so; (void)d; (void)doff; (void)sz;
    _bufferCopies++;
}
- (void)endEncoding {}
@end

@interface MockCmdBuf : NSObject
@property(nonatomic) MTLCommandBufferStatus status;
@end
@implementation MockCmdBuf
- (id)blitCommandEncoder { return [MockBlit new]; }
- (void)commit { _status = MTLCommandBufferStatusCompleted; }
- (void)waitUntilCompleted {}
@end

@interface MockQueue : NSObject
@end
@implementation MockQueue
- (id)commandBuffer { return [MockCmdBuf new]; }
@end

@interface MockDev : NSObject
@end
@implementation MockDev
- (id)newCommandQueue { return [MockQueue new]; }
- (id)newBufferWithBytesNoCopy:(void *)ptr length:(NSUInteger)len options:(MTLResourceOptions)opt deallocator:(id)dealloc {
    (void)opt; (void)dealloc;
    return [[MockBuf alloc] initWithPtr:ptr length:len];
}
- (NSUInteger)minimumLinearTextureAlignmentForPixelFormat:(MTLPixelFormat)fmt {
    (void)fmt;
    return gMockLinearAlign;
}
@end

int main(void) {
    @autoreleasepool {
        const size_t page = (size_t)getpagesize();
        const size_t bufBytes = page * 4;
        void *scanBase = nullptr;
        void *srcA = nullptr;
        void *srcB = nullptr;
        assert(posix_memalign(&scanBase, page, bufBytes) == 0);
        assert(posix_memalign(&srcA, page, bufBytes) == 0);
        assert(posix_memalign(&srcB, page, bufBytes) == 0);

        MockDev *dev = [MockDev new];
        gpupresent::Scanout sc{scanBase, bufBytes, 128, 16, 4};
        gpupresent::Presenter pres((id<MTLDevice>)dev, sc);
        assert(pres.ready());

        /* 1. Present valid frame under token=7 with different stride & align==0 (must NOT divide by zero!) */
        gMockLinearAlign = 0;
        gpupresent::Frame f1{srcA, bufBytes, 192, 16, 4, 7, 0, 0};
        assert(pres.present(f1) == gpupresent::kOk);
        assert(pres.timing.reused == 0);

        /* 2. Same token + same base + same bytes reuses kept buffer */
        assert(pres.present(f1) == gpupresent::kOk);
        assert(pres.timing.reused == 1);

        /* 3. Same token + DIFFERENT base must NOT falsely reuse old buffer */
        gpupresent::Frame f2{srcB, bufBytes, 192, 16, 4, 7, 0, 0};
        const int allocBefore = gBufferAllocs;
        assert(pres.present(f2) == gpupresent::kOk);
        assert(pres.timing.reused == 1);
        assert(gBufferAllocs == allocBefore + 1);

        /* 4. Rejected kBadFrame with evict=7 MUST still evict & release token 7's kept buffer */
        const int deallocBefore = gBufferDeallocs;
        @autoreleasepool {
            gpupresent::Frame bad{nullptr, bufBytes, 192, 16, 4, 0, 7, 0};
            assert(pres.present(bad) == gpupresent::kBadFrame);
        }
        assert(gBufferDeallocs > deallocBefore);

        free(scanBase);
        free(srcA);
        free(srcB);
    }
    puts("PASS phase62 GpuScanoutPresenter ObjC++ runtime check");
    return 0;
}
"""
    with tempfile.TemporaryDirectory() as td:
        mm_path = Path(td) / "presenter_test.mm"
        exe = Path(td) / "presenter_test"
        mm_path.write_text(mm_src, encoding="utf-8")
        subprocess.run(
            [
                "clang++", "-std=c++17", "-fobjc-arc", "-O2", "-g",
                "-Wall", "-Wextra", "-Werror",
                "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
                "-I", str(ROOT / "drivers/PongMetal"),
                "-framework", "Foundation",
                "-framework", "Metal",
                str(mm_path), "-o", str(exe),
            ],
            check=True,
        )
        subprocess.run([str(exe)], check=True)


def check_source_invariants() -> None:
    # 1. ArmCpu: gAwakeEnabledSpis unmask guard & bounded armcpu_spi_attach retry
    armcpu = (ROOT / "drivers/ArmCpu/ArmCpu.cpp").read_text(encoding="utf-8")
    assert "gAwakeEnabledSpis" in armcpu
    assert "(__atomic_load_n(&gAwakeEnabledSpis[intid / 32], __ATOMIC_ACQUIRE) & bit) != 0" in armcpu
    assert "for (unsigned tries = 0; tries < 2000; ++tries)" in armcpu

    # 2. PongCpuPolicy: CAS ensurePolicyLock + atomic live publish/acquire + locked prepare
    cpu_pol = (ROOT / "drivers/ArmCpu/PongCpuPolicy.h").read_text(encoding="utf-8")
    assert "ensurePolicyLock()" in cpu_pol
    assert "__atomic_store_n(&d.live,true,__ATOMIC_RELEASE)" in cpu_pol
    assert "__atomic_load_n(&d.live,__ATOMIC_ACQUIRE)" in cpu_pol
    assert "__atomic_load_n(&l3.live,__ATOMIC_ACQUIRE)" in cpu_pol

    # 3. PongAdrenoCp: health_lock serialized client_healthy, interrupt fatal-before-wakeup, irq_fatal fence wait check
    cp = (ROOT / "drivers/PongAdreno/PongAdrenoCp.cpp").read_text(encoding="utf-8")
    assert "IOLock *health_lock" in cp
    assert "faulted_locked()" in cp
    intr = cp.split("static void interrupt(void *)", 1)[1].split("static bool peek_fence_line", 1)[0]
    assert intr.index("GEN7_RBBM_INT_0_MASK,0") < intr.index("thread_wakeup(event_t(&gpu->irq_count))")
    assert "__atomic_load_n(&gpu->irq_fatal,__ATOMIC_ACQUIRE)!=0u" in cp

    # 4. PongAdrenoNativeGlue: coherenceProbe DMA/unmap quarantine
    glue = (ROOT / "drivers/PongAdreno/PongAdrenoNativeGlue.cpp").read_text(encoding="utf-8")
    assert "gpu_dma_incomplete" in glue
    assert "coherenceProbe quarantining 16 KiB probe buffer" in glue

    # 5. PongAdrenoPlatform: default cur=2 matching PongAdrenoPower.c
    plat = (ROOT / "drivers/PongAdreno/PongAdrenoPlatform.cpp").read_text(encoding="utf-8")
    assert "(pong_adreno_start_level<1 || pong_adreno_start_level>13)?2u:pong_adreno_start_level" in plat

    # 6. PongAdrenoScanout: pending.done guard, setDbShownFlipped under slotLock, cached dsiDomain maps,
    #    single-slot prepareDsiCommandMemory stride, vrrSyncAfterWake, atomic shotReady, logDiagnosticLine clamp
    scan = (ROOT / "drivers/PongAdreno/PongAdrenoScanout.cpp").read_text(encoding="utf-8")
    assert "!pending.offered || pending.delivered || pending.done" in scan
    assert "setDbShownFlipped(" in scan
    assert "static vm_offset_t dsiDomainGlobalsMap;" in scan
    assert "slotBytes?uint64_t(slotBytes):(frameBytes>SlotStride?frameBytes:SlotStride)" in scan
    assert "vrrSyncAfterWake(" in scan
    assert "__atomic_load_n(&shotReady,__ATOMIC_ACQUIRE)" in scan
    assert "logDiagnosticLine(" in scan

    # 7. PongMetal frontend & Rust bridge invariants
    mm = (ROOT / "drivers/PongMetal/NativeBridgeMetalFrontend.mm").read_text(encoding="utf-8")
    assert "computeRegionTransferLength(" in mm
    assert "@property(nonatomic) NSUInteger surfacePlane;" in mm
    assert "- (NSUInteger)iosurfacePlane {return _surfacePlane;}" in mm
    assert "NBSharedEventNotifyJob" in mm
    assert "MTLTextureTypeCubeArray)?6:1" in mm
    assert "nmb_library_function_name(_handle,i,nullptr,0)" in mm
    assert "dispatch_group_wait(self->_schedulingHandlers,DISPATCH_TIME_FOREVER);" in mm
    assert "if(!data) {if(error) {*error=nbError(@\"null library data\");} return nil;}" in mm

    rs = (ROOT / "drivers/PongMetal/bridge/NativeMetalObjects.rs").read_text(encoding="utf-8")
    assert "checked_next_multiple_of" in rs
    assert "exceeds isize::MAX" in rs
    assert "vertex layout stride overflow" in rs

    # 8. Phase 61 daemon Wave 2 loop closure in os-trial-edit.py + post-replug-orchestrator.py
    ote = (ROOT / "tools/zizhan/mac/os-trial-edit.py").read_text(encoding="utf-8")
    assert "--init-prebuilt" in ote
    assert "--wifi-service" in ote
    assert "--sleepserver" in ote
    assert "APP01_EXPECTED_HELPER_SHA256=" in ote.split("def activate(", 1)[1].split("SEALED_ANCHOR_RELS", 1)[0]

    orch = (ROOT / "tools/zizhan/mac/post-replug-orchestrator.py").read_text(encoding="utf-8")
    assert "--init-prebuilt" in orch and "--wifi-service" in orch


def main() -> None:
    run_cpp_asan()
    run_macos_presenter_and_metal_test()
    check_source_invariants()
    print("PASS phase62-audit (ASan/UBSan + ObjC++ Metal presenter + source invariants)")


if __name__ == "__main__":
    main()
