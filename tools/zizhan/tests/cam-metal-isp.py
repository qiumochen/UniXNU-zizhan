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
            "    assert(sizeof(ZizhanCamMetalIspParams) == 100u);\n"
            "    assert(offsetof(ZizhanCamMetalIspParams, ccm) == 56u);\n"
            "    assert(offsetof(ZizhanCamMetalIspParams, chroma_blend) == 92u);\n"
            "    assert(offsetof(ZizhanCamMetalIspParams, luma_coring) == 96u);\n"
            "    float cb_lo = 0.0f, sh_lo = 0.0f, cor_lo = 0.0f;\n"
            "    float cb_hi = 0.0f, sh_hi = 0.0f, cor_hi = 0.0f;\n"
            "    zizhan_cam_metal_isp_fill_iso_params(256u, &cb_lo, &sh_lo, &cor_lo);\n"
            "    zizhan_cam_metal_isp_fill_iso_params(3072u, &cb_hi, &sh_hi, &cor_hi);\n"
            "    assert(cb_lo >= 0.49f && cb_lo <= 0.51f && sh_lo > 0.30f && cor_lo == 0.0f);\n"
            "    assert(cb_hi >= 0.90f && cb_hi <= 0.94f && sh_hi == 0.0f && cor_hi > 0.005f);\n"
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
        assert "kernel void zizhan_postprocess_ycbcr_metal" in msl_text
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
                "        id<MTLFunction> fnPost = [lib newFunctionWithName:@\"zizhan_postprocess_ycbcr_metal\"];\n"
                "        assert(fn != nil && fnPost != nil);\n"
                "        id<MTLComputePipelineState> pso = [dev newComputePipelineStateWithFunction:fn error:&err];\n"
                "        id<MTLComputePipelineState> psoPost = [dev newComputePipelineStateWithFunction:fnPost error:&err];\n"
                "        if (!pso || !psoPost) {\n"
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
                "        zizhan_cam_metal_isp_fill_iso_params(256u, &p.chroma_blend, &p.sharp_k, &p.luma_coring);\n"
                "        id<MTLBuffer> paramBuf = [dev newBufferWithBytes:&p length:sizeof(p) options:MTLResourceStorageModeShared];\n"
                "        MTLTextureDescriptor *tdesc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:dw height:dh mipmapped:NO];\n"
                "        tdesc.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;\n"
                "        tdesc.storageMode = MTLStorageModeShared;\n"
                "        id<MTLTexture> stageTex = [dev newTextureWithDescriptor:tdesc];\n"
                "        id<MTLTexture> outTex = [dev newTextureWithDescriptor:tdesc];\n"
                "        id<MTLCommandQueue> q = [dev newCommandQueue];\n"
                "        id<MTLCommandBuffer> cb = [q commandBuffer];\n"
                "        id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];\n"
                "        [enc setComputePipelineState:pso];\n"
                "        [enc setBuffer:rawBuf offset:0 atIndex:0];\n"
                "        [enc setBuffer:paramBuf offset:0 atIndex:1];\n"
                "        [enc setTexture:stageTex atIndex:0];\n"
                "        [enc dispatchThreads:MTLSizeMake(dw, dh, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "        [enc endEncoding];\n"
                "        id<MTLComputeCommandEncoder> enc2 = [cb computeCommandEncoder];\n"
                "        [enc2 setComputePipelineState:psoPost];\n"
                "        [enc2 setTexture:stageTex atIndex:0];\n"
                "        [enc2 setTexture:outTex atIndex:1];\n"
                "        [enc2 setBuffer:paramBuf offset:0 atIndex:0];\n"
                "        [enc2 dispatchThreads:MTLSizeMake(dw, dh, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "        [enc2 endEncoding];\n"
                "        [cb commit];\n"
                "        [cb waitUntilCompleted];\n"
                "        uint8_t pix[64u * 64u * 4u];\n"
                "        [outTex getBytes:pix bytesPerRow:dw * 4u fromRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0];\n"
                "        uint8_t *ctr = &pix[(32u * dw + 32u) * 4u];\n"
                "        uint8_t *cor = &pix[(2u * dw + 2u) * 4u];\n"
                "        uint8_t ctr0[3] = {ctr[0], ctr[1], ctr[2]};\n"
                "        uint8_t cor0[3] = {cor[0], cor[1], cor[2]};\n"
                "        /* Neutral gray must remain neutral (R==G==B within 1 LSB) and sRGB-brightened */\n"
                "        assert(abs((int)ctr0[0] - (int)ctr0[1]) <= 1 && abs((int)ctr0[1] - (int)ctr0[2]) <= 1);\n"
                "        assert(ctr0[0] >= 165 && ctr0[0] <= 185 && ctr[3] == 255);\n"
                "        /* Radial LSC must lift corner brighter than center */\n"
                "        assert(cor0[0] > ctr0[0] + 10);\n"
                "        /* Pass 2 High-ISO chroma speckle suppression + Low-ISO edge sharpening */\n"
                "        uint8_t noisy[64u * 64u * 4u];\n"
                "        for (uint32_t y = 0; y < dh; ++y) {\n"
                "            for (uint32_t x = 0; x < dw; ++x) {\n"
                "                int alt = ((x + y) & 1u) ? 48 : -48;\n"
                "                uint8_t *qpx = &noisy[(y * dw + x) * 4u];\n"
                "                qpx[0] = (uint8_t)(128 + alt); qpx[1] = 128; qpx[2] = (uint8_t)(128 - alt); qpx[3] = 255;\n"
                "            }\n"
                "        }\n"
                "        [stageTex replaceRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0 withBytes:noisy bytesPerRow:dw * 4u];\n"
                "        ZizhanCamMetalIspParams pHi = p;\n"
                "        zizhan_cam_metal_isp_fill_iso_params(3072u, &pHi.chroma_blend, &pHi.sharp_k, &pHi.luma_coring);\n"
                "        memcpy(paramBuf.contents, &pHi, sizeof(pHi));\n"
                "        id<MTLCommandBuffer> cb2 = [q commandBuffer];\n"
                "        id<MTLComputeCommandEncoder> e3 = [cb2 computeCommandEncoder];\n"
                "        [e3 setComputePipelineState:psoPost];\n"
                "        [e3 setTexture:stageTex atIndex:0];\n"
                "        [e3 setTexture:outTex atIndex:1];\n"
                "        [e3 setBuffer:paramBuf offset:0 atIndex:0];\n"
                "        [e3 dispatchThreads:MTLSizeMake(dw, dh, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "        [e3 endEncoding];\n"
                "        [cb2 commit];\n"
                "        [cb2 waitUntilCompleted];\n"
                "        [outTex getBytes:pix bytesPerRow:dw * 4u fromRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0];\n"
                "        uint8_t *dn = &pix[(32u * dw + 32u) * 4u];\n"
                "        int chroma_after = abs((int)dn[0] - (int)dn[2]); /* started at 96 -> must drop >75% (<= 24) */\n"
                "        assert(chroma_after <= 24);\n"
                "        assert(abs((int)dn[1] - 128) <= 2);\n"
                "        /* Pass 2 Low-ISO luminance unsharp mask on a 64->192 vertical step edge */\n"
                "        for (uint32_t y = 0; y < dh; ++y) {\n"
                "            for (uint32_t x = 0; x < dw; ++x) {\n"
                "                uint8_t v = (x < 32u) ? 64u : 192u;\n"
                "                uint8_t *qpx = &noisy[(y * dw + x) * 4u];\n"
                "                qpx[0] = v; qpx[1] = v; qpx[2] = v; qpx[3] = 255u;\n"
                "            }\n"
                "        }\n"
                "        [stageTex replaceRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0 withBytes:noisy bytesPerRow:dw * 4u];\n"
                "        memcpy(paramBuf.contents, &p, sizeof(p));\n"
                "        id<MTLCommandBuffer> cb3 = [q commandBuffer];\n"
                "        id<MTLComputeCommandEncoder> e4 = [cb3 computeCommandEncoder];\n"
                "        [e4 setComputePipelineState:psoPost];\n"
                "        [e4 setTexture:stageTex atIndex:0];\n"
                "        [e4 setTexture:outTex atIndex:1];\n"
                "        [e4 setBuffer:paramBuf offset:0 atIndex:0];\n"
                "        [e4 dispatchThreads:MTLSizeMake(dw, dh, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "        [e4 endEncoding];\n"
                "        [cb3 commit];\n"
                "        [cb3 waitUntilCompleted];\n"
                "        [outTex getBytes:pix bytesPerRow:dw * 4u fromRegion:MTLRegionMake2D(0, 0, dw, dh) mipmapLevel:0];\n"
                "        uint8_t *edgeL = &pix[(32u * dw + 31u) * 4u];\n"
                "        uint8_t *edgeR = &pix[(32u * dw + 32u) * 4u];\n"
                "        assert(edgeL[0] < 64u && edgeR[0] > 192u);\n"
                "        assert(edgeL[0] == edgeL[1] && edgeL[1] == edgeL[2]);\n"
                "        printf(\"METAL_GPU_OK dev=%s ctr=(%u,%u,%u) cor=(%u,%u,%u) chroma_dn=%d/96 edge=(%u->%u)\\n\",\n"
                "               dev.name.UTF8String, ctr0[0], ctr0[1], ctr0[2], cor0[0], cor0[1], cor0[2],\n"
                "               chroma_after, edgeL[0], edgeR[0]);\n"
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
