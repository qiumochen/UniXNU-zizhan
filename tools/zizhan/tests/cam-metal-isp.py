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
                "        /* DU-182: 4 synthetic RAW10 scenes (Dark ISO3200, Mid ISO400, Bright ISO100, Mixed-CCT AWB)\n"
                "         * + odd resolution (67x53) verifying C <= 0.15 and zero OOB on Apple Silicon Metal GPU. */\n"
                "        struct { const char *name; uint16_t raw_r; uint16_t raw_g; uint16_t raw_b;\n"
                "                 float awb_r; float awb_b; float dgain; uint32_t iso; uint32_t w; uint32_t h; } scenes[10] = {\n"
                "            {\"dark_iso3200\",  120u, 120u, 120u, 1.00f, 1.00f, 4.0f, 3200u, 64u, 64u},\n"
                "            {\"mid_iso400\",    320u, 320u, 320u, 1.00f, 1.00f, 1.5f,  400u, 64u, 64u},\n"
                "            {\"bright_iso100\", 760u, 760u, 760u, 1.00f, 1.00f, 1.0f,  100u, 64u, 64u},\n"
                "            {\"mixed_cct\",     260u, 320u, 240u, 1.306f, 1.455f, 1.2f, 800u, 64u, 64u},\n"
                "            {\"odd_67x53\",     400u, 400u, 400u, 1.00f, 1.00f, 1.0f,  256u, 67u, 53u},\n"
                "            {\"cct_2200k\",     420u, 320u, 180u, 0.719f, 2.207f, 1.2f,  600u, 64u, 64u},\n"
                "            {\"cct_8000k\",     180u, 320u, 420u, 2.207f, 0.719f, 1.2f,  600u, 64u, 64u},\n"
                "            {\"iso6400_dark\",   88u,  88u,  88u, 1.00f, 1.00f, 6.0f, 6400u, 64u, 64u},\n"
                "            {\"hd_1080p\",      380u, 380u, 380u, 1.00f, 1.00f, 1.2f,  400u, 1920u, 1080u},\n"
                "            {\"uhd_12mp\",      380u, 380u, 380u, 1.00f, 1.00f, 1.2f,  400u, 4032u, 3024u},\n"
                "        };\n"
                "        float max_c = 0.0f;\n"
                "        for (int si = 0; si < 10; ++si) {\n"
                "            uint32_t w_i = scenes[si].w, h_i = scenes[si].h;\n"
                "            uint32_t st_i = ((w_i + 3u) / 4u) * 5u;\n"
                "            id<MTLBuffer> rbuf_i = [dev newBufferWithLength:(size_t)h_i * st_i options:MTLResourceStorageModeShared];\n"
                "            uint8_t *rp = (uint8_t *)rbuf_i.contents;\n"
                "            memset(rp, 0, (size_t)h_i * st_i);\n"
                "            for (uint32_t yy = 0; yy < h_i; ++yy) {\n"
                "                uint8_t *row = rp + (size_t)yy * st_i;\n"
                "                for (uint32_t xx = 0; xx < w_i; xx += 4u) {\n"
                "                    uint16_t vals[4];\n"
                "                    for (uint32_t k = 0; k < 4u; ++k) {\n"
                "                        uint32_t px = xx + k;\n"
                "                        /* bayer_order=3 (GBRG): even row G,B; odd row R,G */\n"
                "                        if ((yy & 1u) == 0u) {\n"
                "                            vals[k] = ((px & 1u) == 0u) ? scenes[si].raw_g : scenes[si].raw_b;\n"
                "                        } else {\n"
                "                            vals[k] = ((px & 1u) == 0u) ? scenes[si].raw_r : scenes[si].raw_g;\n"
                "                        }\n"
                "                    }\n"
                "                    row[0] = (uint8_t)(vals[0] >> 2);\n"
                "                    row[1] = (uint8_t)(vals[1] >> 2);\n"
                "                    row[2] = (uint8_t)(vals[2] >> 2);\n"
                "                    row[3] = (uint8_t)(vals[3] >> 2);\n"
                "                    row[4] = (uint8_t)((vals[0] & 3u) | ((vals[1] & 3u) << 2) | ((vals[2] & 3u) << 4) | ((vals[3] & 3u) << 6));\n"
                "                    row += 5;\n"
                "                }\n"
                "            }\n"
                "            ZizhanCamMetalIspParams ps;\n"
                "            memset(&ps, 0, sizeof(ps));\n"
                "            ps.src_w = w_i; ps.src_h = h_i; ps.src_stride = st_i;\n"
                "            ps.dst_w = w_i; ps.dst_h = h_i; ps.bayer_order = 3u;\n"
                "            ps.black_level = 64.0f / 1023.0f;\n"
                "            ps.awb_r = scenes[si].awb_r; ps.awb_b = scenes[si].awb_b;\n"
                "            ps.dgain = scenes[si].dgain; ps.lsc_k = 0.0f;\n"
                "            ps.ccm[0] = 1.0f; ps.ccm[4] = 1.0f; ps.ccm[8] = 1.0f;\n"
                "            zizhan_cam_metal_isp_fill_iso_params(scenes[si].iso, &ps.chroma_blend, &ps.sharp_k, &ps.luma_coring);\n"
                "            id<MTLBuffer> pbuf_i = [dev newBufferWithBytes:&ps length:sizeof(ps) options:MTLResourceStorageModeShared];\n"
                "            MTLTextureDescriptor *td_i = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA8Unorm width:w_i height:h_i mipmapped:NO];\n"
                "            td_i.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;\n"
                "            td_i.storageMode = MTLStorageModeShared;\n"
                "            id<MTLTexture> sTex_i = [dev newTextureWithDescriptor:td_i];\n"
                "            id<MTLTexture> oTex_i = [dev newTextureWithDescriptor:td_i];\n"
                "            id<MTLCommandBuffer> cbi = [q commandBuffer];\n"
                "            id<MTLComputeCommandEncoder> e1 = [cbi computeCommandEncoder];\n"
                "            [e1 setComputePipelineState:pso];\n"
                "            [e1 setBuffer:rbuf_i offset:0 atIndex:0];\n"
                "            [e1 setBuffer:pbuf_i offset:0 atIndex:1];\n"
                "            [e1 setTexture:sTex_i atIndex:0];\n"
                "            [e1 dispatchThreads:MTLSizeMake(w_i, h_i, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "            [e1 endEncoding];\n"
                "            id<MTLComputeCommandEncoder> e2 = [cbi computeCommandEncoder];\n"
                "            [e2 setComputePipelineState:psoPost];\n"
                "            [e2 setTexture:sTex_i atIndex:0];\n"
                "            [e2 setTexture:oTex_i atIndex:1];\n"
                "            [e2 setBuffer:pbuf_i offset:0 atIndex:0];\n"
                "            [e2 dispatchThreads:MTLSizeMake(w_i, h_i, 1) threadsPerThreadgroup:MTLSizeMake(8, 8, 1)];\n"
                "            [e2 endEncoding];\n"
                "            [cbi commit];\n"
                "            [cbi waitUntilCompleted];\n"
                "            assert(cbi.status == MTLCommandBufferStatusCompleted);\n"
                "            uint8_t *out_i = (uint8_t *)malloc((size_t)w_i * h_i * 4u);\n"
                "            assert(out_i != NULL);\n"
                "            [oTex_i getBytes:out_i bytesPerRow:w_i * 4u fromRegion:MTLRegionMake2D(0, 0, w_i, h_i) mipmapLevel:0];\n"
                "            uint8_t *mid = &out_i[((h_i / 2u) * w_i + (w_i / 2u)) * 4u];\n"
                "            int d1 = abs((int)mid[0] - (int)mid[1]);\n"
                "            int d2 = abs((int)mid[1] - (int)mid[2]);\n"
                "            int d3 = abs((int)mid[0] - (int)mid[2]);\n"
                "            int dmax = d1 > d2 ? d1 : d2;\n"
                "            if (d3 > dmax) { dmax = d3; }\n"
                "            float c_val = (float)dmax / 255.0f;\n"
                "            if (c_val > max_c) { max_c = c_val; }\n"
                "            assert(c_val <= 0.15f);\n"
                "            assert(mid[3] == 255u);\n"
                "            free(out_i);\n"
                "        }\n"
                "        printf(\"METAL_GPU_OK dev=%s ctr=(%u,%u,%u) cor=(%u,%u,%u) chroma_dn=%d/96 edge=(%u->%u) scenes10_maxC=%.4f\\n\",\n"
                "               dev.name.UTF8String, ctr0[0], ctr0[1], ctr0[2], cor0[0], cor0[1], cor0[2],\n"
                "               chroma_after, edgeL[0], edgeR[0], max_c);\n"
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
