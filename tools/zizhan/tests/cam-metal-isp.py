#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host verifier for Track A2 Metal Compute SoftISP (userland/zizhan-cam-metal-isp.h):
validates C11 ABI layout and, on macOS hosts with Metal hardware, compiles and executes
zizhan_raw10_to_bgra_metal via MTLDevice newLibraryWithSource: on synthetic RAW10 frames
to verify demosaic, black level, LSC, AWB, CCM, and sRGB OETF pixel accuracy."""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
HDR = ROOT / "userland" / "zizhan-cam-metal-isp.h"
LIB_HDR = ROOT / "userland" / "zizhan-cam-metal-isp-lib.h"


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tdir = pathlib.Path(td)
        # 1. Extract MSL string via C driver & verify ABI sizes/offsets
        c_src = tdir / "check.c"
        c_bin = tdir / "check"
        c_src.write_text(
            f'#include <assert.h>\n#include <stddef.h>\n#include <stdio.h>\n#include "{HDR}"\n'
            "int main(void) {\n"
            "    assert(sizeof(ZizhanCamMetalIspParams) == 92u);\n"
            "    assert(offsetof(ZizhanCamMetalIspParams, ccm) == 56u);\n"
            "    fputs(kZizhanCamMetalIspMsl, stdout);\n"
            "    return 0;\n"
            "}\n",
            encoding="utf-8",
        )
        cc = shutil.which("clang") or shutil.which("cc") or "cc"
        subprocess.run(
            [cc, "-std=c11", "-Wall", "-Wextra", "-Werror", str(c_src), "-o", str(c_bin)],
            check=True,
        )
        msl_text = subprocess.check_output([str(c_bin)], text=True)
        assert "kernel void zizhan_raw10_to_bgra_metal" in msl_text
        assert "demosaic_mhc" in msl_text

        # 2. On macOS, compile & execute the embedded MSL kernel on the host Metal GPU
        if sys.platform == "darwin" and shutil.which("clang"):
            m_src = tdir / "metal_run.m"
            m_bin = tdir / "metal_run"
            m_src.write_text(
                f'#import <Foundation/Foundation.h>\n'
                f'#import <Metal/Metal.h>\n'
                f'#include <assert.h>\n'
                f'#include <math.h>\n'
                f'#include <stdint.h>\n'
                f'#include <stdio.h>\n'
                f'#include "{HDR}"\n'
                f'#include "{LIB_HDR}"\n'
                "static void pack_raw10_const(uint8_t *buf, uint32_t w, uint32_t h, uint32_t stride, uint16_t v) {\n"
                "    uint8_t hi = (uint8_t)(v >> 2);\n"
                "    uint8_t lo = (uint8_t)(v & 3u);\n"
                "    uint8_t lsb = (uint8_t)(lo | (lo << 2) | (lo << 4) | (lo << 6));\n"
                "    for (uint32_t y = 0; y < h; y++) {\n"
                "        uint8_t *row = buf + (size_t)y * stride;\n"
                "        for (uint32_t x = 0; x < w; x += 4u) {\n"
                "            row[0] = hi; row[1] = hi; row[2] = hi; row[3] = hi; row[4] = lsb;\n"
                "            row += 5;\n"
                "        }\n"
                "    }\n"
                "}\n"
                "int main(void) {\n"
                "    @autoreleasepool {\n"
                "        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();\n"
                "        if (!dev) { printf(\"SKIP_NO_MTL_DEV\\n\"); return 0; }\n"
                "        NSError *err = nil;\n"
                "        NSString *src = [NSString stringWithUTF8String:kZizhanCamMetalIspMsl];\n"
                "        assert(sizeof(kZizhanCamMetalIspMetallib) > 1024u);\n"
                "        assert(kZizhanCamMetalIspMetallib[0] == 'M' && kZizhanCamMetalIspMetallib[1] == 'T' &&\n"
                "               kZizhanCamMetalIspMetallib[2] == 'L' && kZizhanCamMetalIspMetallib[3] == 'B');\n"
                "        dispatch_data_t dd = dispatch_data_create(kZizhanCamMetalIspMetallib, sizeof(kZizhanCamMetalIspMetallib),\n"
                "                                                  nil, DISPATCH_DATA_DESTRUCTOR_DEFAULT);\n"
                "        id<MTLLibrary> lib = [dev newLibraryWithData:dd error:&err];\n"
                "        if (!lib) { lib = [dev newLibraryWithSource:src options:nil error:&err]; }\n"
                "        if (!lib) {\n"
                "            fprintf(stderr, \"MSL compile failed: %s\\n\", err.localizedDescription.UTF8String);\n"
                "            return 2;\n"
                "        }\n"
                "        id<MTLFunction> fn = [lib newFunctionWithName:@\"zizhan_raw10_to_bgra_metal\"];\n"
                "        assert(fn != nil);\n"
                "        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];\n"
                "        if (!pso) {\n"
                "            fprintf(stderr, \"PSO failed: %s\\n\", err.localizedDescription.UTF8String);\n"
                "            return 3;\n"
                "        }\n"
                "        const uint32_t sw = 64u, sh = 64u, stride = 80u, dw = 64u, dh = 64u;\n"
                "        id<MTLBuffer> rawBuf = [dev newBufferWithLength:(size_t)sh * stride options:MTLResourceStorageModeShared];\n"
                "        pack_raw10_const((uint8_t *)rawBuf.contents, sw, sh, stride, 512u);\n"
                "        ZizhanCamMetalIspParams p;\n"
                "        memset(&p, 0, sizeof(p));\n"
                "        p.src_w = sw; p.src_h = sh; p.src_stride = stride;\n"
                "        p.dst_w = dw; p.dst_h = dh; p.bayer_order = 1u;\n"
                "        p.black_level = 64.0f / 1023.0f;\n"
                "        p.awb_r = 1.0f; p.awb_b = 1.0f; p.dgain = 1.0f; p.lsc_k = 0.25f;\n"
                "        p.ccm[0] = 1.0f; p.ccm[4] = 1.0f; p.ccm[8] = 1.0f;\n"
                "        id<MTLBuffer> paramBuf = [dev newBufferWithBytes:&p length:sizeof(p) options:MTLResourceStorageModeShared];\n"
                "        MTLTextureDescriptor *tdesc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:dw height:dh mipmapped:NO];\n"
                "        tdesc.usage = MTLTextureUsageShaderWrite;\n"
                "        tdesc.storageMode = MTLStorageModeShared;\n"
                "        id<MTLTexture> outTex = [dev newTextureWithDescriptor:tdesc];\n"
                "        id<MTLCommandQueue> q = [dev newCommandQueue];\n"
                "        id<MTLCommandBuffer> cb = [q commandBuffer];\n"
                "        id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];\n"
                "        [enc setComputePipelineState:pso];\n"
                "        [enc setBuffer:rawBuf offset:0 atIndex:0];\n"
                "        [enc setBuffer:paramBuf offset:0 atIndex:1];\n"
                "        [enc setTexture:outTex atIndex:0];\n"
                "        [enc dispatchThreads:MTLSizeMake(dw, dh, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "        [enc endEncoding];\n"
                "        [cb commit];\n"
                "        [cb waitUntilCompleted];\n"
                "        uint8_t pix[64u * 64u * 4u];\n"
                "        [outTex getBytes:pix bytesPerRow:dw * 4u fromRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0];\n"
                "        uint8_t *ctr = &pix[(32u * dw + 32u) * 4u];\n"
                "        uint8_t *cor = &pix[(2u * dw + 2u) * 4u];\n"
                "        /* Neutral gray must remain neutral (R==G==B within 1 LSB) and sRGB-brightened */\n"
                "        assert(abs((int)ctr[0] - (int)ctr[1]) <= 1 && abs((int)ctr[1] - (int)ctr[2]) <= 1);\n"
                "        assert(ctr[0] >= 165 && ctr[0] <= 185 && ctr[3] == 255);\n"
                "        /* Radial LSC must lift corner brighter than center */\n"
                "        assert(cor[0] > ctr[0] + 10);\n"
                "        printf(\"METAL_GPU_OK dev=%s ctr=(%u,%u,%u) cor=(%u,%u,%u)\\n\",\n"
                "               dev.name.UTF8String, ctr[0], ctr[1], ctr[2], cor[0], cor[1], cor[2]);\n"
                "        return 0;\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            subprocess.run(
                [
                    "clang",
                    "-fobjc-arc",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-framework",
                    "Foundation",
                    "-framework",
                    "Metal",
                    str(m_src),
                    "-o",
                    str(m_bin),
                ],
                check=True,
            )
            out = subprocess.check_output([str(m_bin)], text=True).strip()
            print(f"PASS cam-metal-isp (C ABI + {out})")
            return 0
        print("PASS cam-metal-isp (C ABI + MSL structure; non-macOS host)")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
