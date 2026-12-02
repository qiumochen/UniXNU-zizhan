/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 4 (VPU-ENC-A): Exhaustive ASan/UBSan host unit test suite for SM8475 Iris2 HFI Gen2
 * H.264 / HEVC hardware video encode plan & zizhan_vpu_probe=5 encode->decode loopback self-check
 * (ZizhanVpuEncodePlan.h + ZizhanVpuDecodePlan.h + ZizhanVpuPlan.h):
 *   1. Exact 6x8=48 Iris2 encoder internal, DPB (SCRATCH_2) & bitstream buffer byte formulas
 *      (128x128, 1280x720, 1920x1080 across AVC/HEVC, Stage 1/2, CBR/VBR/CQ/OFF, 8-bit/10-bit)
 *      plus integer-overflow and invalid-parameter rejection;
 *   2. 11-slice 4 KiB guard-spaced DMA IOVA layout [0x27600000, 0xe0000000) + the secure non-pixel
 *      ARP descriptor (SID 0x2184, IOVA 0x01000000, Phase 5A), non-overlap with
 *      UC_REGION [0x25800000, 0x25c00000) and 50-slice ZizhanVpuDecodeLayout [0x26000000, ...),
 *      and scattered 4 KiB physical page splitting (>4 GiB <64 GiB PA);
 *   3. Solid 128x128 NV12 generator (Y=82, U=104, V=152; 24,576 B) and Annex-B H.264 encoder
 *      bitstream validator (canonical 4B start codes, ordered SPS(7)+PPS(8)+IDR(5), OOB-safe);
 *   4. Host & firmware port-state / DRAIN(PORT_RAW=2) protocol guards;
 *   5. Full 10-step zizhan_vpu_probe=5 same-boot H.264 hardware encode + hardware decode loopback
 *      state machine (3-pass out-of-order [FBD, PICTURE_TYPE] response parsing, asymmetric
 *      dc cvac / dc civac callbacks, 0xA5 sentinel overwrite, +-8 pixel verification, Step 10
 *      two-phase power-off, and adversarial fault-injection / SMMU quarantine controls);
 *   6. Phase 5A ZizhanVpuSecureArp.h: byte-exact MP_VIDEO_VAR / MP_ASSIGN SMC images and an
 *      exhaustive secure-ARP ownership fault matrix against a TZ model (only HLOS-owned pages freed). */

#include <assert.h>
#include <inttypes.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/PongPower/QcomScm.h"
#include "../../../drivers/PongPower/ZizhanVpuEncodePlan.h"

/* =========================================================================
 * 1. Exact Iris2 Encoder Buffer Size Calculators & Guard-Page Layout Tests
 * ========================================================================= */

static void test_encoder_buffer_calculators_and_layout(void) {
    struct ExpectedEncRow {
        uint32_t codec;
        uint32_t w;
        uint32_t h;
        uint32_t lcu;
        uint32_t arp;
        uint32_t bin;
        uint32_t comv;
        uint32_t non_comv;
        uint32_t line;
        uint32_t scr2;
        uint32_t bs;
        uint32_t raw;
    };

    /* Exact 6x8=48 LCU-aligned byte sizes cross-verified against Linux mainline iris_vpu_buffer.{h,c}
     * and Xiaomi SM8475 vendor kernel msm_venc.c / vpu20_4v.mbn (docs/research/2026-12-02-vpu-enc-design.md §2.3) */
    const struct ExpectedEncRow rows[] = {
        {ZIZHAN_HFI_CODEC_ENCODE_AVC, 128u, 128u, 16u,
         204800u, 1278464u, 10752u, 266240u, 309504u, 135168u, 122880u, 24576u},
        {ZIZHAN_HFI_CODEC_ENCODE_HEVC, 128u, 128u, 32u,
         204800u, 1278464u, 4608u, 265472u, 307200u, 135168u, 122880u, 24576u},
        {ZIZHAN_HFI_CODEC_ENCODE_AVC, 1280u, 720u, 16u,
         204800u, 9563648u, 436224u, 392448u, 509952u, 5804032u, 864256u, 1413120u},
        {ZIZHAN_HFI_CODEC_ENCODE_HEVC, 1280u, 720u, 32u,
         204800u, 9787904u, 207872u, 299264u, 500736u, 5804032u, 884736u, 1413120u},
        {ZIZHAN_HFI_CODEC_ENCODE_AVC, 1920u, 1080u, 16u,
         204800u, 21661184u, 983040u, 542720u, 628224u, 12636160u, 1961984u, 3133440u},
        {ZIZHAN_HFI_CODEC_ENCODE_HEVC, 1920u, 1080u, 32u,
         204800u, 21661184u, 458752u, 345600u, 617472u, 12636160u, 1961984u, 3133440u},
    };

    assert(ZIZHAN_HFI_H264_LEVEL_2_0 == 5u);

    ZizhanVpuEncodeLayout *row_ly = (ZizhanVpuEncodeLayout *)calloc(1u, sizeof(*row_ly));
    assert(row_ly != NULL);
    for (size_t i = 0u; i < sizeof(rows) / sizeof(rows[0]); ++i) {
        const struct ExpectedEncRow *r = &rows[i];
        const uint32_t aw = zizhan_vpu_align_u32(r->w, r->lcu);
        const uint32_t ah = zizhan_vpu_align_u32(r->h, r->lcu);
        assert(zizhan_vpu_enc_lcu_for_codec(r->codec) == r->lcu);
        assert(zizhan_vpu_arp_enc_size() == r->arp);
        assert(hfi_buffer_bin_enc(
                   aw, ah, ZIZHAN_HFI_STAGE_2, r->lcu, ZIZHAN_VPU_VPP_PIPES,
                   ZIZHAN_HFI_RC_VBR_CFR) == r->bin);
        assert(hfi_buffer_comv_enc(aw, ah, r->lcu, 2u, r->codec) == r->comv);
        assert(hfi_buffer_non_comv_enc(
                   aw, ah, ZIZHAN_VPU_VPP_PIPES, r->lcu, r->codec) == r->non_comv);
        assert(hfi_buffer_line_enc(
                   aw, ah, 0, ZIZHAN_VPU_VPP_PIPES, r->lcu, r->codec) == r->line);
        assert(hfi_buffer_scratch2_enc(aw, ah, 1u, 0) == r->scr2);
        assert(size_bin_bitstream_enc(aw, ah, ZIZHAN_HFI_RC_VBR_CFR) == r->bs);
        assert(zizhan_vpu_enc_raw_nv12_size(r->w, r->h) == r->raw);

        assert(zizhan_vpu_encode_layout_init(
                   row_ly, 0x30000000u, r->w, r->h, r->codec,
                   ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) == 0);
        assert(row_ly->arp.raw_bytes == r->arp);
        assert(row_ly->bin.raw_bytes == r->bin);
        assert(row_ly->comv.raw_bytes == r->comv);
        assert(row_ly->non_comv.raw_bytes == r->non_comv);
        assert(row_ly->line.raw_bytes == r->line);
        assert(row_ly->dpb.raw_bytes == r->scr2);
        assert(row_ly->bitstream[0].raw_bytes == r->bs);
        assert(row_ly->raw[0].raw_bytes == r->raw);
    }
    free(row_ly);

    /* Stage 1 (CBR) vs Stage 2 (VBR) & RC_OFF / RC_CQ & 10-bit / VPSS branches */
    const uint32_t bin_s1 = hfi_buffer_bin_enc(
        128u, 128u, ZIZHAN_HFI_STAGE_1, 16u, ZIZHAN_VPU_VPP_PIPES, ZIZHAN_HFI_RC_CBR_CFR);
    assert(bin_s1 > 0u && bin_s1 < 1278464u);
    assert(size_bin_bitstream_enc(128u, 128u, ZIZHAN_HFI_RC_OFF) == 245760u);
    assert(size_bin_bitstream_enc(128u, 128u, ZIZHAN_HFI_RC_CQ) == 245760u);
    assert(size_bin_bitstream_enc(4096u, 2304u, ZIZHAN_HFI_RC_VBR_CFR) > 0u);
    assert(size_bin_bitstream_enc(4096u, 2336u, ZIZHAN_HFI_RC_VBR_CFR) > 0u);
    assert(hfi_buffer_scratch2_enc(128u, 128u, 1u, 1) > hfi_buffer_scratch2_enc(128u, 128u, 1u, 0));
    assert(hfi_buffer_vpss_enc(128u, 128u, 128u, 128u, 0, 0) == 0u);
    assert(hfi_buffer_vpss_enc(256u, 256u, 128u, 128u, 0, 0) ==
           hfi_buffer_dpb_enc_size(128u, 128u, 0));
    assert(hfi_buffer_vpss_enc(128u, 128u, 128u, 128u, 1, 1) ==
           hfi_buffer_dpb_enc_size(128u, 128u, 1));

    /* Invalid / overflow input rejection */
    assert(zizhan_vpu_enc_lcu_for_codec(99u) == 0u);
    assert(size_bin_bitstream_enc(0u, 128u, 0u) == 0u);
    assert(size_bin_bitstream_enc(128u, 0u, 0u) == 0u);
    assert(size_bin_bitstream_enc(9000u, 128u, 0u) == 0u);
    assert(hfi_buffer_bin_enc(0u, 128u, 2u, 16u, 4u, 0u) == 0u);
    assert(hfi_buffer_bin_enc(128u, 128u, 0u, 16u, 4u, 0u) == 0u);
    assert(hfi_buffer_bin_enc(128u, 128u, 2u, 8u, 4u, 0u) == 0u);
    assert(hfi_buffer_bin_enc(128u, 128u, 2u, 16u, 0u, 0u) == 0u);
    assert(hfi_buffer_bin_enc(128u, 128u, 2u, 16u, 9u, 0u) == 0u);
    assert(hfi_buffer_comv_enc(128u, 128u, 16u, 0u, ZIZHAN_HFI_CODEC_ENCODE_AVC) == 0u);
    assert(hfi_buffer_comv_enc(128u, 128u, 16u, 33u, ZIZHAN_HFI_CODEC_ENCODE_AVC) == 0u);
    assert(hfi_buffer_comv_enc(128u, 128u, 16u, 2u, ZIZHAN_HFI_CODEC_DECODE_AVC) == 0u);
    assert(hfi_buffer_non_comv_enc(128u, 128u, 0u, 16u, ZIZHAN_HFI_CODEC_ENCODE_AVC) == 0u);
    assert(hfi_buffer_non_comv_enc(9000u, 128u, 4u, 16u, ZIZHAN_HFI_CODEC_ENCODE_AVC) == 0u);
    assert(hfi_buffer_line_enc(128u, 9000u, 0, 4u, 16u, ZIZHAN_HFI_CODEC_ENCODE_AVC) == 0u);
    assert(hfi_buffer_scratch2_enc(128u, 128u, 17u, 0) == 0u);
    assert(hfi_buffer_vpss_enc(0u, 128u, 128u, 128u, 0, 0) == 0u);

    /* Phase 5A: 11-slice 4 KiB guard-spaced venus_ns/pixel layout for probe=5 (128x128 AVC ->
     * exact 2,547,712 B); the 204,800 B ARP is a fixed secure non-pixel descriptor outside it. */
    ZizhanVpuEncodeLayout *enc_ly = (ZizhanVpuEncodeLayout *)calloc(1u, sizeof(*enc_ly));
    ZizhanVpuDecodeLayout *dec_ly = (ZizhanVpuDecodeLayout *)calloc(1u, sizeof(*dec_ly));
    assert(enc_ly != NULL && dec_ly != NULL);

    assert(zizhan_vpu_encode_layout_init(
               enc_ly, ZIZHAN_VPU_ENC_IOVA_BASE, 128u, 128u,
               ZIZHAN_HFI_CODEC_ENCODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) == 0);
    assert(enc_ly->slice_count == ZIZHAN_VPU_ENC_BASE_SLICE_COUNT);
    assert(ZIZHAN_VPU_ENC_BASE_SLICE_COUNT == 11u);
    assert(enc_ly->bank0_backing_bytes == 2363392u);
    assert(enc_ly->bank1_backing_bytes == 184320u);
    assert(enc_ly->total_backing_bytes == 2547712u);
    assert(enc_ly->iova_base == ZIZHAN_VPU_ENC_IOVA_BASE);
    assert(enc_ly->iova_end ==
           ZIZHAN_VPU_ENC_IOVA_BASE + 2547712u + 11u * ZIZHAN_VPU_ENC_GUARD_BYTES);
    /* Secure ARP descriptor: SID 0x2184, IOVA 0x01000000 inside [0x01000000, 0x25800000), no ns slice */
    assert(enc_ly->arp.iova == 0x01000000u && enc_ly->arp.raw_bytes == 204800u);
    assert(enc_ly->arp.smmu_sid == 0x2184u && enc_ly->arp.buf_type == ZIZHAN_HFI_BUFFER_ARP);
    for (uint32_t i = 0u; i < enc_ly->slice_count; ++i) {
        assert(enc_ly->all_slices[i].buf_type != ZIZHAN_HFI_BUFFER_ARP);
        assert(enc_ly->all_slices[i].iova >= ZIZHAN_VPU_IOVA_BASE + ZIZHAN_IRIS_UC_REGION_SIZE);
        assert((uint64_t)enc_ly->arp.iova + enc_ly->arp.alloc_bytes <= enc_ly->all_slices[i].iova);
    }
    assert(zizhan_vpu_encode_layout_valid(
               enc_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 1);

    assert(zizhan_vpu_decode_layout_init(dec_ly, ZIZHAN_VPU_DEC_IOVA_BASE) == 0);
    assert(zizhan_vpu_encode_layout_disjoint_from_decode(enc_ly, dec_ly) == 1);

    /* AVC & HEVC 1920x1080 LCU-aligned venus_ns/pixel layouts (ARP excluded: 50,573,312 B & 49,840,128 B) */
    ZizhanVpuEncodeLayout *hevc_1080 = (ZizhanVpuEncodeLayout *)calloc(1u, sizeof(*hevc_1080));
    assert(hevc_1080 != NULL);
    assert(zizhan_vpu_encode_layout_init(
               hevc_1080, 0x30000000u, 1920u, 1080u,
               ZIZHAN_HFI_CODEC_ENCODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) == 0);
    assert(hevc_1080->total_backing_bytes == 50573312u);
    assert(zizhan_vpu_encode_layout_valid(
               hevc_1080, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 1);
    assert(zizhan_vpu_encode_layout_init(
               hevc_1080, 0x30000000u, 1920u, 1080u,
               ZIZHAN_HFI_CODEC_ENCODE_HEVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) == 0);
    assert(hevc_1080->total_backing_bytes == 49840128u);
    assert(zizhan_vpu_encode_layout_valid(
               hevc_1080, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 1);
    free(hevc_1080);

    /* Negative layout & guard-page overlap rejections */
    ZizhanVpuEncodeLayout bad_ly;
    assert(zizhan_vpu_encode_layout_init(
               &bad_ly, 0x25be0000u, 128u, 128u,
               ZIZHAN_HFI_CODEC_ENCODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) != 0);
    assert(zizhan_vpu_encode_layout_init(
               &bad_ly, ZIZHAN_VPU_ENC_IOVA_BASE, 127u, 128u,
               ZIZHAN_HFI_CODEC_ENCODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) != 0);
    assert(zizhan_vpu_encode_layout_init(
               &bad_ly, ZIZHAN_VPU_ENC_IOVA_BASE, 128u, 128u,
               ZIZHAN_HFI_CODEC_DECODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) != 0);

    /* Missing 4 KiB guard page between slice 0 and slice 1 */
    bad_ly = *enc_ly;
    bad_ly.all_slices[1].iova = bad_ly.all_slices[0].iova + bad_ly.all_slices[0].alloc_bytes;
    assert(zizhan_vpu_encode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Overlapping backing offsets */
    bad_ly = *enc_ly;
    bad_ly.all_slices[2].backing_offset = bad_ly.all_slices[1].backing_offset;
    assert(zizhan_vpu_encode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Secure ARP descriptor moved into venus_ns space / wrong SID MUST be rejected */
    bad_ly = *enc_ly;
    bad_ly.arp.iova = ZIZHAN_VPU_ENC_IOVA_BASE;
    assert(zizhan_vpu_encode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);
    bad_ly = *enc_ly;
    bad_ly.arp.smmu_sid = (uint16_t)ZIZHAN_VPU_SID_VENUS_NS;
    assert(zizhan_vpu_encode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);
    bad_ly = *enc_ly;
    bad_ly.arp.iova = 0x25800000u - 0x1000u; /* would cross into the venus_ns pool */
    assert(zizhan_vpu_encode_layout_valid(
               &bad_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE) == 0);

    /* Overlapping decode layout IOVA */
    bad_ly = *enc_ly;
    bad_ly.all_slices[0].iova = dec_ly->all_slices[0].iova;
    assert(zizhan_vpu_encode_layout_disjoint_from_decode(&bad_ly, dec_ly) == 0);

    /* Scattered 4 KiB physical page splitting across all 622 venus_ns/pixel backing pages */
    const uint32_t total_pages = enc_ly->total_backing_bytes / 4096u;
    assert(total_pages == 622u && total_pages <= 1024u);
    ZizhanVpuPhysRange *pages =
        (ZizhanVpuPhysRange *)calloc(total_pages, sizeof(ZizhanVpuPhysRange));
    ZizhanVpuIovaPhysSpan *spans =
        (ZizhanVpuIovaPhysSpan *)calloc(total_pages + 64u, sizeof(ZizhanVpuIovaPhysSpan));
    assert(pages != NULL && spans != NULL);

    for (uint32_t i = 0u; i < total_pages; ++i) {
        pages[i].pa = 0x140000000ULL + (uint64_t)i * 8192ULL;
        pages[i].bytes = 4096ULL;
    }
    uint32_t span_count = 0u;
    assert(zizhan_vpu_encode_build_iova_spans(
               enc_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) == 0);
    assert(span_count == total_pages);

    uint64_t mapped_sum = 0ULL;
    for (uint32_t i = 0u; i < span_count; ++i) {
        assert(zizhan_vpu_iova_range_valid(spans[i].iova, spans[i].bytes) == 1);
        assert(zizhan_vpu_pa_range_valid(spans[i].pa, spans[i].bytes) == 1);
        if (i > 0u) {
            assert(spans[i].iova >= spans[i - 1u].iova + spans[i - 1u].bytes);
        }
        mapped_sum += spans[i].bytes;
    }
    assert(mapped_sum == enc_ly->total_backing_bytes);

    /* Reject PA >= 64 GiB and Stage-2 XPU video_region@0x85700000 */
    pages[total_pages / 2u].pa = ZIZHAN_VPU_PA_LIMIT;
    assert(zizhan_vpu_encode_build_iova_spans(
               enc_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) != 0);
    pages[total_pages / 2u].pa = ZIZHAN_VPU_REGION_BASE + 0x2000ULL;
    assert(zizhan_vpu_encode_build_iova_spans(
               enc_ly, ZIZHAN_VPU_IOVA_BASE, ZIZHAN_IRIS_UC_REGION_SIZE,
               pages, total_pages, spans, total_pages + 64u, &span_count) != 0);

    free(spans);
    free(pages);
    free(dec_ly);
    free(enc_ly);
}

/* =========================================================================
 * 2. Synthetic Solid NV12 Generator & Annex-B SPS+PPS+IDR Validator Tests
 * ========================================================================= */

static void test_solid_nv12_and_annexb_validator(void) {
    const uint32_t nv12_sz = zizhan_vpu_enc_raw_nv12_size(128u, 128u);
    assert(nv12_sz == 24576u);

    uint8_t *nv12 = (uint8_t *)calloc(1u, nv12_sz);
    uint32_t (*hist)[256] = (uint32_t (*)[256])calloc(3u, sizeof(uint32_t[256]));
    assert(nv12 != NULL && hist != NULL);

    assert(zizhan_vpu_enc_fill_solid_nv12(
               nv12, nv12_sz, 128u, 128u,
               ZIZHAN_VPU_DEC_EXPECTED_Y,
               ZIZHAN_VPU_DEC_EXPECTED_U,
               ZIZHAN_VPU_DEC_EXPECTED_V) == 0);

    ZizhanVpuNv12VerifyReport rep;
    assert(zizhan_vpu_nv12_verify_solid(
               nv12, nv12_sz, 0u, nv12_sz, 128u, 128u, 0u, 0u, 128u, 128u,
               ZIZHAN_VPU_DEC_SENTINEL_BYTE,
               ZIZHAN_VPU_DEC_EXPECTED_Y,
               ZIZHAN_VPU_DEC_EXPECTED_U,
               ZIZHAN_VPU_DEC_EXPECTED_V,
               0u, hist, &rep) == 0);
    assert(rep.y_avg == 82u && rep.u_avg == 104u && rep.v_avg == 152u);

    assert(zizhan_vpu_enc_fill_solid_nv12(NULL, nv12_sz, 128u, 128u, 82u, 104u, 152u) != 0);
    assert(zizhan_vpu_enc_fill_solid_nv12(nv12, nv12_sz - 1u, 128u, 128u, 82u, 104u, 152u) != 0);
    assert(zizhan_vpu_enc_fill_solid_nv12(nv12, nv12_sz, 126u, 127u, 82u, 104u, 152u) != 0);
    assert(zizhan_vpu_enc_fill_solid_nv12(nv12, nv12_sz, 32u, 128u, 82u, 104u, 152u) != 0);

    free(hist);
    free(nv12);

    /* Positive Annex-B SPS+PPS+IDR checks (Baseline 66, Main 77, High 100, and SEI prefix) */
    assert(zizhan_vpu_h264_enc_bitstream_valid(
               kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128)) == 1);

    uint8_t prof_bs[sizeof(kZizhanVpuH264Idr128x128)];
    memcpy(prof_bs, kZizhanVpuH264Idr128x128, sizeof(prof_bs));
    prof_bs[5] = 77u; /* Main Profile */
    assert(zizhan_vpu_h264_enc_bitstream_valid(prof_bs, sizeof(prof_bs)) == 1);
    prof_bs[5] = 100u; /* High Profile */
    assert(zizhan_vpu_h264_enc_bitstream_valid(prof_bs, sizeof(prof_bs)) == 1);

    uint8_t sei_prefixed[8u + sizeof(kZizhanVpuH264Idr128x128)];
    sei_prefixed[0] = 0x00u;
    sei_prefixed[1] = 0x00u;
    sei_prefixed[2] = 0x00u;
    sei_prefixed[3] = 0x01u;
    sei_prefixed[4] = 0x06u; /* SEI NAL */
    sei_prefixed[5] = 0x05u;
    sei_prefixed[6] = 0x01u;
    sei_prefixed[7] = 0x80u;
    memcpy(sei_prefixed + 8u, kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128));
    assert(zizhan_vpu_h264_enc_bitstream_valid(sei_prefixed, sizeof(sei_prefixed)) == 1);

    /* Negative Annex-B validator controls (strict OOB-safe heap buffers under ASan) */
    assert(zizhan_vpu_h264_enc_bitstream_valid(NULL, 64u) == 0);
    assert(zizhan_vpu_h264_enc_bitstream_valid(kZizhanVpuH264Idr128x128, 19u) == 0);
    assert(zizhan_vpu_h264_enc_bitstream_valid(
               kZizhanVpuH264Idr128x128, ZIZHAN_VPU_ENC_MAX_BS_BYTES + 1u) == 0);

    /* Truncated before IDR (only SPS+PPS) */
    assert(zizhan_vpu_h264_enc_bitstream_valid(kZizhanVpuH264Idr128x128, 34u) == 0);

    /* Missing SPS (starts directly at PPS offset 25) */
    assert(zizhan_vpu_h264_enc_bitstream_valid(
               kZizhanVpuH264Idr128x128 + 25u, sizeof(kZizhanVpuH264Idr128x128) - 25u) == 0);

    /* Missing PPS (SPS concatenated directly with IDR) */
    uint8_t no_pps[25u + (sizeof(kZizhanVpuH264Idr128x128) - 34u)];
    memcpy(no_pps, kZizhanVpuH264Idr128x128, 25u);
    memcpy(no_pps + 25u, kZizhanVpuH264Idr128x128 + 34u, sizeof(kZizhanVpuH264Idr128x128) - 34u);
    assert(zizhan_vpu_h264_enc_bitstream_valid(no_pps, sizeof(no_pps)) == 0);

    /* Non-IDR P-slice (nal_type == 1 instead of 5) */
    uint8_t p_slice[sizeof(kZizhanVpuH264Idr128x128)];
    memcpy(p_slice, kZizhanVpuH264Idr128x128, sizeof(p_slice));
    p_slice[38] = 0x41u; /* nal_ref_idc=2, nal_unit_type=1 */
    assert(zizhan_vpu_h264_enc_bitstream_valid(p_slice, sizeof(p_slice)) == 0);

    /* Malformed initial start code */
    uint8_t bad_sc[sizeof(kZizhanVpuH264Idr128x128)];
    memcpy(bad_sc, kZizhanVpuH264Idr128x128, sizeof(bad_sc));
    bad_sc[2] = 0x01u;
    assert(zizhan_vpu_h264_enc_bitstream_valid(bad_sc, sizeof(bad_sc)) == 0);

    /* forbidden_zero_bit == 1 */
    memcpy(bad_sc, kZizhanVpuH264Idr128x128, sizeof(bad_sc));
    bad_sc[4] |= 0x80u;
    assert(zizhan_vpu_h264_enc_bitstream_valid(bad_sc, sizeof(bad_sc)) == 0);

    /* Non-canonical 3-byte start code 00 00 01 inside stream */
    memcpy(bad_sc, kZizhanVpuH264Idr128x128, sizeof(bad_sc));
    bad_sc[25] = 0x00u;
    bad_sc[26] = 0x00u;
    bad_sc[27] = 0x01u;
    bad_sc[28] = 0x68u;
    assert(zizhan_vpu_h264_enc_bitstream_valid(bad_sc, sizeof(bad_sc)) == 0);

    /* Exact-sized heap allocation ending with a trailing 4-byte 00 00 00 01 empty start code
     * so ASan verifies zero out-of-bounds reads at buffer tail */
    const size_t tail_len = sizeof(kZizhanVpuH264Idr128x128) + 4u;
    uint8_t *tail_sc = (uint8_t *)malloc(tail_len);
    assert(tail_sc != NULL);
    memcpy(tail_sc, kZizhanVpuH264Idr128x128, sizeof(kZizhanVpuH264Idr128x128));
    tail_sc[sizeof(kZizhanVpuH264Idr128x128) + 0u] = 0x00u;
    tail_sc[sizeof(kZizhanVpuH264Idr128x128) + 1u] = 0x00u;
    tail_sc[sizeof(kZizhanVpuH264Idr128x128) + 2u] = 0x00u;
    tail_sc[sizeof(kZizhanVpuH264Idr128x128) + 3u] = 0x01u;
    assert(zizhan_vpu_h264_enc_bitstream_valid(tail_sc, tail_len) == 0);
    free(tail_sc);
}

/* =========================================================================
 * 3. Direct Host Port-State & DRAIN(PORT_RAW=2) Ordering Guard Tests
 * ========================================================================= */

static void test_host_port_ordering_and_drain_guards(void) {
    uint8_t *uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    ZizhanVpuEncodeState *st = (ZizhanVpuEncodeState *)calloc(1u, sizeof(*st));
    assert(uc_mem != NULL && st != NULL);
    zizhan_vpu_queues_init(
        uc_mem, ZIZHAN_VPU_IOVA_BASE,
        (volatile uint32_t *)(void *)(uc_mem + ZIZHAN_IRIS_SFR_OFFSET));

    st->session_id = ZIZHAN_VPU_ENC_SESSION_ID;
    st->session_opened = 1;
    uint32_t hdr_id = 0u;
    uint32_t pkt_id = 0u;

    /* PORT_BITSTREAM and PORT_RAW data buffers MUST be rejected before HFI_CMD_START! */
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BITSTREAM,
               0u, 0x27800000u, 122880u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_RAW,
               0u, 0x27880000u, 24576u, 0u, 24576u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);

    /* HFI_CMD_DRAIN before PORT_RAW is started MUST be rejected! */
    assert(zizhan_vpu_enc_send_drain(
               uc_mem, st, &hdr_id, &pkt_id, ZIZHAN_HFI_PORT_RAW) == ZIZHAN_VPU_ENC_ERR_ORDER);

    /* Internal buffers on wrong ports MUST be rejected! */
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 204800u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    /* Phase 5A: ARP outside the secure non-pixel window, wrong size or HFI release MUST be rejected */
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x27600000u, 204800u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 200704u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 204800u, 0u, 0u, 0ULL, 1) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_BIN,
               0u, 0x27640000u, 1278464u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);

    /* Internal buffers BEFORE START succeed; the secure ARP carries no host flags at all */
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 204800u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_OK);
    st->arp_queued = 1;
    /* A second ARP queue in the same session MUST be rejected (once per session) */
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 204800u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BIN,
               0u, 0x27640000u, 1278464u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_OK);

    /* Once started, internal buffers MUST NOT be newly queued, and DRAIN to PORT_BITSTREAM (1)
     * MUST be strictly rejected! */
    st->bitstream_started = 1;
    st->raw_started = 1;
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BIN,
               0u, 0x27640000u, 1278464u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_buffer(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP,
               0u, 0x01000000u, 204800u, 0u, 0u, 0ULL, 0) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_drain(
               uc_mem, st, &hdr_id, &pkt_id,
               ZIZHAN_HFI_PORT_BITSTREAM) == ZIZHAN_VPU_ENC_ERR_ORDER);
    assert(zizhan_vpu_enc_send_drain(
               uc_mem, st, &hdr_id, &pkt_id, ZIZHAN_HFI_PORT_RAW) == ZIZHAN_VPU_ENC_OK);

    free(st);
    free(uc_mem);
}

/* =========================================================================
 * 4. Mock SM8475 PAS 9 + Dual-Session (Encode sid=2 -> Decode sid=1) Simulator
 * ========================================================================= */

enum MockP5Behavior {
    MOCK_P5_NORMAL_LOOPBACK = 0,          /* Full AVC encode + same-boot AVC decode PASS */
    MOCK_P5_INJECT_RAW_BEFORE_START = 1,  /* Injects RAW buffer before START -> venc_c2QBuf rejects */
    MOCK_P5_INJECT_BS_BEFORE_START = 2,   /* Injects BS buffer before START -> venc_c2QBuf rejects */
    MOCK_P5_INJECT_DRAIN_ON_BS_PORT = 3,  /* Injects DRAIN on PORT_BITSTREAM -> venc_c2Drain rejects */
    MOCK_P5_3PASS_SESSION_ERR_WITH_FBD = 4, /* [pkt0=FBD, pkt1=0x04000003] -> Pass 1 catches error */
    MOCK_P5_ENC_WD_TIMEOUT = 5,           /* Watchdog A2HWD + SFR crash during encode */
    MOCK_P5_ENC_TIMEOUT_NO_FBD = 6,       /* Firmware never emits FBD -> timeout + STOP/CLOSE */
    MOCK_P5_ENC_BAD_ANNEXB_OUT = 7,       /* Firmware writes bitstream missing SPS -> rejected */
    MOCK_P5_ENC_NON_IDR_PIC_TYPE = 8,     /* Firmware reports PICTURE_TYPE = P (2) -> rejected */
    MOCK_P5_ENC_OOB_BS_SIZE = 9,          /* Firmware reports data_size > alloc_bytes -> rejected */
    MOCK_P5_ENC_DATA_CORRUPT = 10,        /* [pkt0=FBD, pkt1=INFO_DATA_CORRUPT] -> Pass 2 rejects */
    MOCK_P5_ENC_CLOSE_TIMEOUT = 11,       /* Encode succeeds, but HFI_CMD_CLOSE times out */
    MOCK_P5_LOOPBACK_DEC_WRONG_PIXEL = 12 /* Encode succeeds, loopback decode outputs Y=0x10 */
};

typedef struct {
    int behavior;
    int fail_smmu_unmap;

    uint32_t gcc_regs[0x40 / 4];
    uint32_t vcc_regs[ZIZHAN_VPU_VIDEO_CC_SIZE / 4];
    uint32_t vidc_regs[ZIZHAN_VPU_VIDC_SIZE / 4];

    uint8_t *uc_mem;
    uint8_t *carveout_mem;
    uint8_t *encode_mem;
    uint8_t *decode_mem;

    ZizhanVpuEncodeLayout enc_layout;
    ZizhanVpuEncodeState enc_state;
    ZizhanVpuDecodeLayout dec_layout;
    ZizhanVpuDecodeState dec_state;

    /* Hardware ownership counters */
    int rpmh_votes;
    int mvs0c_gdsc_on;
    int mvs0_gdsc_on;
    int smmu_lock_depth;
    int smmu_ns_mapped;
    int smmu_pixel_mapped;
    int smmu_quarantined_sim;
    int wc_mapped;
    int pas_initialized;
    int pas_running;
    int pas_shutdown_calls;
    int vidc_running;

    /* Cache maintenance hook tracking */
    uint32_t clean_cvac_calls;
    size_t last_cvac_bytes;
    uint32_t inv_civac_calls;
    size_t last_civac_bytes;

    /* Firmware global + encoder (sid=2) tracking */
    int fw_sys_inited;
    uint32_t fw_msg_hdr_id;
    int enc_open;
    uint32_t enc_codec;
    uint32_t enc_level;
    uint32_t enc_raw_res;
    uint32_t enc_bs_res;
    int enc_raw_crop_seen;
    uint32_t enc_raw_crop_lt;
    uint32_t enc_raw_crop_rb;
    int enc_bs_crop_seen;
    uint32_t enc_bs_crop_lt;
    uint32_t enc_bs_crop_rb;
    uint32_t enc_seq_hdr_mode;
    uint32_t enc_gop;
    uint32_t enc_b_frames;
    uint32_t enc_bitrate;
    uint32_t enc_cabac_payinfo;
    uint32_t enc_bs_res_payinfo;
    int enc_arp_set;
    uint32_t enc_int_mask; /* bit0=BIN,1=COMV,2=NON_COMV,3=LINE,4=DPB */
    int enc_pic_type_subscribed;
    int enc_bs_started;
    int enc_raw_started;
    uint32_t enc_bs_queued;
    uint32_t enc_bs_iova[ZIZHAN_VPU_ENC_BS_SLOTS];
    uint32_t enc_bs_sz[ZIZHAN_VPU_ENC_BS_SLOTS];
    int enc_raw_queued;
    uint32_t enc_raw_iova;
    uint32_t enc_raw_sz;
    uint64_t enc_raw_ts;
    int enc_drain_seen;
    int enc_fbd_emitted;
    int enc_stop_raw_seen;
    int enc_stop_bs_seen;
    int enc_arp_released;
    int enc_secure_prop_seen;
    int sec_arp_not_ready;
    int enc_close_seen;
    int enc_qbuf_rejected;
    int enc_drain_rejected;

    /* Firmware loopback decoder (sid=1) tracking */
    int dec_open;
    int dec_in_started;
    int dec_out_started;
    int dec_ipsc_sent;
    int dec_resumed;
    uint32_t dec_stage3_min_out;
    uint64_t dec_bank0_iova[4];
    uint32_t dec_bank0_sz[4];
    int dec_bank0_valid[4];
    struct zizhan_hfi_buffer dec_def_rel[4];
    uint32_t dec_def_rel_port[4];
    uint32_t dec_def_rel_cnt;
    uint32_t dec_dpb_queued;
    uint32_t dec_raw_queued;
    uint32_t dec_raw_iova[ZIZHAN_VPU_DEC_MAX_SLOTS];
    uint32_t dec_raw_sz[ZIZHAN_VPU_DEC_MAX_SLOTS];
    int dec_bs_queued;
    uint32_t dec_received_bs_bytes;
    int dec_drain_seen;
    int dec_frame_emitted;
    int dec_close_seen;
} SimP5Hw;

static void sim5_msgq_push(SimP5Hw *s, const uint8_t *pkt, uint32_t bytes) {
    assert((bytes & 3u) == 0u && bytes <= ZIZHAN_IRIS_CORE_PKT_SIZE);
    struct qcom_iris_queue_table *tbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
    struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_MSG_Q];
    uint8_t *ring = s->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_MSG_Q);
    const uint32_t wr_byte = h->write_idx * 4u;
    assert(wr_byte + bytes < ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE);
    memcpy(ring + wr_byte, pkt, bytes);
    h->write_idx = (wr_byte + bytes) / 4u;
    s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |= ZIZHAN_VPU_WRAPPER_INTR_A2H;
}

static uint32_t sim5_pkt_append(uint8_t *msg, uint32_t off, uint32_t type, uint32_t flags,
                                uint32_t payload_info, uint32_t port,
                                const void *payload, uint32_t payload_bytes) {
    const uint32_t psz = 32u + payload_bytes;
    memset(msg + off, 0, 32u);
    zizhan_vpu_le32_put(msg + off + 0x00u, psz);
    zizhan_vpu_le32_put(msg + off + 0x04u, type);
    zizhan_vpu_le32_put(msg + off + 0x08u, flags);
    zizhan_vpu_le32_put(msg + off + 0x0cu, payload_info);
    zizhan_vpu_le32_put(msg + off + 0x10u, port);
    if (payload_bytes > 0u && payload != NULL) {
        memcpy(msg + off + 32u, payload, payload_bytes);
    }
    return off + psz;
}

static void sim5_emit_ack(SimP5Hw *s, uint32_t sid, uint32_t type, uint32_t port) {
    uint8_t msg[64];
    zizhan_vpu_hfi_write_header(msg, 64u, sid, ++s->fw_msg_hdr_id, 1u);
    (void)sim5_pkt_append(msg, 32u, type, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                          ZIZHAN_HFI_PAYLOAD_NONE, port, NULL, 0u);
    sim5_msgq_push(s, msg, 64u);
}

static void sim5_emit_session_err(SimP5Hw *s, uint32_t sid, uint32_t offending_type,
                                  uint32_t err_code, uint32_t port, const char *sfr_reason) {
    if (sfr_reason != NULL) {
        const size_t slen = strlen(sfr_reason) + 1u;
        uint8_t *sfr = s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET;
        zizhan_vpu_le32_put(sfr, (uint32_t)(4u + slen));
        memcpy(sfr + 4u, sfr_reason, slen);
    }
    uint8_t emsg[128];
    uint32_t eoff = 32u;
    eoff = sim5_pkt_append(
        emsg, eoff, offending_type, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
        ZIZHAN_HFI_PAYLOAD_NONE, port, NULL, 0u);
    eoff = sim5_pkt_append(
        emsg, eoff, err_code, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
        ZIZHAN_HFI_PAYLOAD_NONE, port, NULL, 0u);
    zizhan_vpu_hfi_write_header(emsg, eoff, sid, ++s->fw_msg_hdr_id, 2u);
    sim5_msgq_push(s, emsg, eoff);
}

static void sim5_enc_try_emit_frame(SimP5Hw *s) {
    if (s->enc_fbd_emitted || !s->enc_bs_started || !s->enc_raw_started ||
        s->enc_bs_queued == 0u || !s->enc_raw_queued || !s->enc_drain_seen) {
        return;
    }
    /* Verify clean_input_poc (dc cvac) ran BEFORE PORT_RAW DMA was submitted! */
    assert(s->clean_cvac_calls >= 1u);
    /* Verify input RAW NV12 in encode_mem actually holds solid (82, 104, 152)! */
    const uint8_t *raw_src = s->encode_mem + s->enc_layout.raw[0].backing_offset;
    const uint32_t y_stride = zizhan_vpu_align_u32(s->enc_layout.width, 128u);
    const uint32_t y_scan = zizhan_vpu_align_u32(s->enc_layout.height, 32u);
    assert(raw_src[0] == ZIZHAN_VPU_DEC_EXPECTED_Y);
    assert(raw_src[y_stride * (s->enc_layout.height - 1u) + (s->enc_layout.width - 1u)] ==
           ZIZHAN_VPU_DEC_EXPECTED_Y);
    assert(raw_src[y_stride * y_scan + 0u] == ZIZHAN_VPU_DEC_EXPECTED_U);
    assert(raw_src[y_stride * y_scan + 1u] == ZIZHAN_VPU_DEC_EXPECTED_V);

    s->enc_fbd_emitted = 1;
    if (s->behavior == MOCK_P5_ENC_WD_TIMEOUT) {
        const char crash[] = "SFR: venc hardware watchdog timeout test";
        uint8_t *sfr = s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET;
        zizhan_vpu_le32_put(sfr, (uint32_t)(4u + sizeof(crash)));
        memcpy(sfr + 4u, crash, sizeof(crash));
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] |= ZIZHAN_VPU_WRAPPER_INTR_A2HWD;
        return;
    }

    /* 1. Emit EBD on PORT_RAW (2) */
    {
        struct zizhan_hfi_buffer ebd;
        memset(&ebd, 0, sizeof(ebd));
        ebd.type = ZIZHAN_HFI_BUFFER_RAW;
        ebd.index = 0u;
        ebd.base_address = (uint64_t)s->enc_raw_iova;
        ebd.buffer_size = s->enc_raw_sz;
        ebd.data_size = 0u;
        ebd.timestamp = s->enc_raw_ts;
        uint8_t raw_ebd[64];
        zizhan_vpu_hfi_encode_buffer(raw_ebd, &ebd);

        uint8_t emsg[128];
        const uint32_t eoff = sim5_pkt_append(
            emsg, 32u, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, raw_ebd, 64u);
        zizhan_vpu_hfi_write_header(
            emsg, eoff, ZIZHAN_VPU_ENC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
        sim5_msgq_push(s, emsg, eoff);
    }

    if (s->behavior == MOCK_P5_ENC_TIMEOUT_NO_FBD) {
        return;
    }

    /* 2. Write encoded Annex-B IDR stream into bitstream[0] backing RAM */
    uint8_t *bs_dst = s->encode_mem + s->enc_layout.bitstream[0].backing_offset;
    uint32_t bs_bytes = 0u;
    if (s->enc_codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) {
        bs_bytes = (uint32_t)sizeof(kZizhanVpuHevcIdr128x128);
        memcpy(bs_dst, kZizhanVpuHevcIdr128x128, bs_bytes);
    } else if (s->behavior == MOCK_P5_ENC_BAD_ANNEXB_OUT) {
        /* Corrupt SPS start code so Annex-B validator rejects it */
        bs_bytes = (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
        memcpy(bs_dst, kZizhanVpuH264Idr128x128, bs_bytes);
        bs_dst[4] = 0x68u; /* overwrites SPS NAL with PPS -> missing SPS! */
    } else {
        bs_bytes = (uint32_t)sizeof(kZizhanVpuH264Idr128x128);
        memcpy(bs_dst, kZizhanVpuH264Idr128x128, bs_bytes);
    }

    /* 3. Emit exact vpu20_4v.mbn venc_c2FillBufferDone (0x840d8) packet order:
     *    pkt[0] = HFI_CMD_BUFFER(PORT_BITSTREAM) BEFORE pkt[1] = HFI_PROP_PICTURE_TYPE
     *    (with FW_FLAGS_INFORMATION set on PICTURE_TYPE!) so 3-pass parser is exercised! */
    {
        struct zizhan_hfi_buffer fbd;
        memset(&fbd, 0, sizeof(fbd));
        fbd.type = ZIZHAN_HFI_BUFFER_BITSTREAM;
        fbd.index = 0u;
        fbd.base_address = (uint64_t)s->enc_bs_iova[0];
        fbd.buffer_size = s->enc_bs_sz[0];
        fbd.data_offset = (s->behavior == MOCK_P5_ENC_OOB_BS_SIZE)
                              ? (s->enc_bs_sz[0] - 64u)
                              : 0u;
        fbd.data_size = (s->behavior == MOCK_P5_ENC_OOB_BS_SIZE) ? 256u : bs_bytes;
        fbd.timestamp = s->enc_raw_ts;
        fbd.flags = ZIZHAN_HFI_BUF_FW_FLAG_LAST;
        uint8_t raw_fbd[64];
        zizhan_vpu_hfi_encode_buffer(raw_fbd, &fbd);

        uint8_t pic_u4[4];
        const uint32_t pic_val = (s->behavior == MOCK_P5_ENC_NON_IDR_PIC_TYPE)
                                     ? ZIZHAN_HFI_PICTURE_P
                                     : ZIZHAN_HFI_PICTURE_IDR;
        zizhan_vpu_le32_put(pic_u4, pic_val);

        uint8_t fmsg[256];
        uint32_t foff = 32u;
        uint32_t npkts = 0u;

        /* pkt[0]: HFI_CMD_BUFFER (Pass 3) placed FIRST in message! */
        foff = sim5_pkt_append(
            fmsg, foff, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
            ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_BITSTREAM, raw_fbd, 64u);
        ++npkts;

        /* pkt[1]: HFI_PROP_PICTURE_TYPE (Pass 2, with FW_FLAGS_INFORMATION!) placed SECOND! */
        if (s->enc_pic_type_subscribed) {
            foff = sim5_pkt_append(
                fmsg, foff, ZIZHAN_HFI_PROP_PICTURE_TYPE, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, pic_u4, 4u);
            ++npkts;
        }

        if (s->behavior == MOCK_P5_ENC_DATA_CORRUPT) {
            foff = sim5_pkt_append(
                fmsg, foff, ZIZHAN_HFI_INFO_DATA_CORRUPT, ZIZHAN_HFI_FW_FLAGS_INFORMATION,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
            ++npkts;
        }
        if (s->behavior == MOCK_P5_3PASS_SESSION_ERR_WITH_FBD) {
            /* Trailing explicit SESSION_ERROR must be caught in Pass 1 BEFORE FBD in Pass 3! */
            foff = sim5_pkt_append(
                fmsg, foff, ZIZHAN_HFI_ERROR_FATAL, ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
            ++npkts;
        }

        zizhan_vpu_hfi_write_header(
            fmsg, foff, ZIZHAN_VPU_ENC_SESSION_ID, ++s->fw_msg_hdr_id, npkts);
        sim5_msgq_push(s, fmsg, foff);
    }

    /* 4. Emit HFI_CMD_DRAIN Done on PORT_RAW (2) with pkt_flags == 0 matching real SM8475
     *    vpu20_4v.mbn venc_c2EmptyBufferDone (0x0840b0..0x0840c1 'Send DRAIN Done') */
    {
        uint8_t dmsg[64];
        zizhan_vpu_hfi_write_header(
            dmsg, 64u, ZIZHAN_VPU_ENC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
        (void)sim5_pkt_append(dmsg, 32u, ZIZHAN_HFI_CMD_DRAIN, 0u,
                              ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        sim5_msgq_push(s, dmsg, 64u);
    }
}

static void sim5_dec_flush_releases(SimP5Hw *s) {
    for (uint32_t i = 0u; i < s->dec_def_rel_cnt; ++i) {
        uint8_t raw_r[64];
        zizhan_vpu_hfi_encode_buffer(raw_r, &s->dec_def_rel[i]);
        uint8_t rmsg[128];
        const uint32_t roff = sim5_pkt_append(
            rmsg, 32u, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
            ZIZHAN_HFI_PAYLOAD_STRUCTURE, s->dec_def_rel_port[i], raw_r, 64u);
        zizhan_vpu_hfi_write_header(
            rmsg, roff, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 1u);
        sim5_msgq_push(s, rmsg, roff);
    }
    s->dec_def_rel_cnt = 0u;
}

static void sim5_dec_emit_ipsc(SimP5Hw *s) {
    uint8_t msg[512];
    uint32_t off = 32u;
    uint32_t npkts = 0u;
    uint8_t u4[4];
    uint8_t u8[8];

    zizhan_vpu_le32_put(u4, (128u << 16) | 128u);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, 0u,
                          ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    zizhan_vpu_le32_put(u8 + 0u, 0u);
    zizhan_vpu_le32_put(u8 + 4u, 0u);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_CROP_OFFSETS, 0u,
                          ZIZHAN_HFI_PAYLOAD_64_PACKED, ZIZHAN_HFI_PORT_BITSTREAM, u8, 8u);
    ++npkts;

    zizhan_vpu_le32_put(u4, ZIZHAN_HFI_BIT_DEPTH_8);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, 0u,
                          ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    zizhan_vpu_le32_put(u4, ZIZHAN_HFI_BITMASK_FRAME_MBS_ONLY_FLAG);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_CODED_FRAMES, 0u,
                          ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    zizhan_vpu_le32_put(u4, 18u);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, 0u,
                          ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, u4, 4u);
    ++npkts;

    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_CMD_SETTINGS_CHANGE, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                          ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
    ++npkts;

    zizhan_vpu_hfi_write_header(msg, off, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, npkts);
    sim5_msgq_push(s, msg, off);
}

static void sim5_dec_try_emit_frame(SimP5Hw *s) {
    if (s->dec_frame_emitted || !s->dec_bs_queued || !s->dec_out_started ||
        s->dec_raw_queued == 0u || s->dec_dpb_queued == 0u || !s->dec_drain_seen) {
        return;
    }
    s->dec_frame_emitted = 1;

    uint8_t *dst = s->decode_mem + s->dec_layout.raw[0].backing_offset;
    /* Verify 0xA5 sentinel was pre-filled into decode RAW buffer before DMA! */
    assert(dst[0] == ZIZHAN_VPU_DEC_SENTINEL_BYTE);
    assert(dst[4095] == ZIZHAN_VPU_DEC_SENTINEL_BYTE);

    const uint8_t y_out = (s->behavior == MOCK_P5_LOOPBACK_DEC_WRONG_PIXEL)
                              ? 0x10u
                              : ZIZHAN_VPU_DEC_EXPECTED_Y;
    for (uint32_t r = 0u; r < 128u; ++r) {
        for (uint32_t c = 0u; c < 128u; ++c) {
            const int jitter = ((r + c) & 1u) ? 2 : -2;
            dst[r * 128u + c] = (uint8_t)((int)y_out + jitter);
        }
    }
    uint8_t *uv = dst + 128u * 128u;
    for (uint32_t r = 0u; r < 64u; ++r) {
        for (uint32_t c = 0u; c < 64u; ++c) {
            uv[r * 128u + 2u * c] = ZIZHAN_VPU_DEC_EXPECTED_U;
            uv[r * 128u + 2u * c + 1u] = ZIZHAN_VPU_DEC_EXPECTED_V;
        }
    }

    struct zizhan_hfi_buffer out_b;
    memset(&out_b, 0, sizeof(out_b));
    out_b.type = ZIZHAN_HFI_BUFFER_RAW;
    out_b.index = 0u;
    out_b.base_address = (uint64_t)s->dec_raw_iova[0];
    out_b.buffer_size = s->dec_raw_sz[0];
    out_b.data_offset = 0u;
    out_b.data_size = 24576u;
    out_b.timestamp = 1000ULL;
    out_b.flags = ZIZHAN_HFI_BUF_FW_FLAG_LAST;
    uint8_t raw_b[64];
    zizhan_vpu_hfi_encode_buffer(raw_b, &out_b);

    uint8_t pic_u4[4];
    zizhan_vpu_le32_put(pic_u4, ZIZHAN_HFI_PICTURE_IDR);

    uint8_t msg[256];
    uint32_t off = 32u;
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_PROP_PICTURE_TYPE, 0u,
                          ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, pic_u4, 4u);
    off = sim5_pkt_append(msg, off, ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                          ZIZHAN_HFI_PAYLOAD_STRUCTURE, ZIZHAN_HFI_PORT_RAW, raw_b, 64u);
    zizhan_vpu_hfi_write_header(msg, off, ZIZHAN_VPU_DEC_SESSION_ID, ++s->fw_msg_hdr_id, 2u);
    sim5_msgq_push(s, msg, off);
}

static int sim5_dec_int_slot(uint32_t buf_type) {
    if (buf_type == ZIZHAN_HFI_BUFFER_BIN) {
        return 0;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_COMV) {
        return 1;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_NON_COMV) {
        return 2;
    }
    if (buf_type == ZIZHAN_HFI_BUFFER_LINE) {
        return 3;
    }
    return -1;
}

static void sim5_handle_enc_pkt(SimP5Hw *s, const uint8_t *p, uint32_t psz,
                                uint32_t ptype, uint32_t pay_info, uint32_t pport) {
    if (ptype >= 0x03000100u && ptype < ZIZHAN_HFI_PROP_END) {
        assert(s->enc_open == 1);
        /* SM8475 VPU2 MUST NEVER send SM8550 VPU3's HFI_PROP_COMV_BUFFER_COUNT (0x03000193)! */
        assert(ptype != ZIZHAN_HFI_PROP_COMV_BUFFER_COUNT);
        assert(ptype != ZIZHAN_HFI_PROP_OPB_ENABLE);
        if (ptype == ZIZHAN_HFI_PROP_CODEC) {
            assert(pport == ZIZHAN_HFI_PORT_NONE && pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
            s->enc_codec = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_SECURE) {
            /* waipio msm_vidc_session_set_secure_mode(): non-secure session, after CODEC, before ARP */
            assert(pport == ZIZHAN_HFI_PORT_NONE && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
            assert(zizhan_vpu_le32_get(p + 32u) == 0u);
            assert(s->enc_codec != 0u && !s->enc_arp_set);
            s->enc_secure_prop_seen = 1;
        } else if (ptype == ZIZHAN_HFI_PROP_LEVEL) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
            s->enc_level = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_32_PACKED);
            s->enc_bs_res_payinfo = pay_info;
            s->enc_bs_res = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_RAW_RESOLUTION) {
            assert(pport == ZIZHAN_HFI_PORT_RAW && pay_info == ZIZHAN_HFI_PAYLOAD_32_PACKED);
            s->enc_raw_res = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_CROP_OFFSETS) {
            assert(pay_info == ZIZHAN_HFI_PAYLOAD_64_PACKED && psz == 40u);
            const uint32_t lt = zizhan_vpu_le32_get(p + 32u);
            const uint32_t rb = zizhan_vpu_le32_get(p + 36u);
            assert(lt == 0u);
            if (pport == ZIZHAN_HFI_PORT_RAW) {
                /* Gate A P1-1: PORT_RAW CROP_OFFSETS MUST always be (0u, 0u)! */
                assert(rb == 0u);
                s->enc_raw_crop_seen = 1;
                s->enc_raw_crop_lt = lt;
                s->enc_raw_crop_rb = rb;
            } else if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
                s->enc_bs_crop_seen = 1;
                s->enc_bs_crop_lt = lt;
                s->enc_bs_crop_rb = rb;
            } else {
                assert(!"Unexpected port on encoder HFI_PROP_CROP_OFFSETS");
            }
        } else if (ptype == ZIZHAN_HFI_PROP_CABAC_SESSION) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
            s->enc_cabac_payinfo = pay_info;
        } else if (ptype == ZIZHAN_HFI_PROP_SEQ_HEADER_MODE) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32_ENUM);
            s->enc_seq_hdr_mode = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_MAX_GOP_FRAMES) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
            s->enc_gop = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_MAX_B_FRAMES) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
            s->enc_b_frames = zizhan_vpu_le32_get(p + 32u);
        } else if (ptype == ZIZHAN_HFI_PROP_TOTAL_BITRATE) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
            s->enc_bitrate = zizhan_vpu_le32_get(p + 32u);
        }
    } else if (ptype == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
        assert(pport == ZIZHAN_HFI_PORT_BITSTREAM &&
               pay_info == ZIZHAN_HFI_PAYLOAD_U32_ARRAY && psz == 40u);
        assert(zizhan_vpu_le32_get(p + 0x08u) == ZIZHAN_HFI_HOST_FLAGS_NONE);
        assert(zizhan_vpu_le32_get(p + 32u) == ZIZHAN_HFI_MODE_PROPERTY);
        assert(zizhan_vpu_le32_get(p + 36u) == ZIZHAN_HFI_PROP_PICTURE_TYPE);
        s->enc_pic_type_subscribed = 1;
        /* Exact SM8475 vpu20_4v.mbn venc_c2SetSubscribeMode (0x08ca28..0x08ccc3) truth:
         * sets [ctx+0x538] and returns 0 at 0x08cc89 WITHOUT emitting an MSG_Q ACK packet! */
    } else if (ptype == ZIZHAN_HFI_CMD_START) {
        if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
            /* venc_c2Start @ 0x84888: ARP + all 5 internal buffers MUST be set BEFORE START! */
            if (!s->enc_arp_set || s->enc_int_mask != 0x1fu) {
                sim5_emit_session_err(
                    s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_START,
                    ZIZHAN_HFI_ERROR_BUFFER_NOT_SET, pport,
                    "SW does not set all required BITSTREAM port internal buffers");
                return;
            }
            s->enc_bs_started = 1;
            sim5_emit_ack(s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_START, pport);
        } else if (pport == ZIZHAN_HFI_PORT_RAW) {
            s->enc_raw_started = 1;
            sim5_emit_ack(s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_START, pport);
        }
    } else if (ptype == ZIZHAN_HFI_CMD_BUFFER) {
        assert(pay_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && psz == 96u);
        struct zizhan_hfi_buffer b;
        zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
        if (b.type == ZIZHAN_HFI_BUFFER_ARP) {
            /* Phase 5A: secure non-pixel ARP carries NO host buffer flags (waipio get_hfi_buffer()) */
            assert(b.flags == 0u);
        } else {
            assert((b.flags & ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE) != 0u);
        }

        if ((b.flags & ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE) != 0u) {
            /* ARP is never HFI-released; no encoder buffer release is expected at all. */
            s->enc_arp_released = 1;
            assert(!"unexpected HFI buffer release from the encoder host");
        } else if (b.type == ZIZHAN_HFI_BUFFER_ARP) {
            assert(pport == ZIZHAN_HFI_PORT_NONE && !s->enc_bs_started && !s->enc_raw_started);
            assert(b.buffer_size == ZIZHAN_HFI_BUFFER_ARP_ENC);
            assert(b.base_address == 0x01000000ULL && s->enc_secure_prop_seen == 1);
            assert(!s->enc_arp_set);
            s->enc_arp_set = 1;
        } else if (b.type == ZIZHAN_HFI_BUFFER_BIN) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && !s->enc_bs_started);
            s->enc_int_mask |= (1u << 0);
        } else if (b.type == ZIZHAN_HFI_BUFFER_COMV) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && !s->enc_bs_started);
            s->enc_int_mask |= (1u << 1);
        } else if (b.type == ZIZHAN_HFI_BUFFER_NON_COMV) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && !s->enc_bs_started);
            s->enc_int_mask |= (1u << 2);
        } else if (b.type == ZIZHAN_HFI_BUFFER_LINE) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && !s->enc_bs_started);
            s->enc_int_mask |= (1u << 3);
        } else if (b.type == ZIZHAN_HFI_BUFFER_DPB) {
            assert(pport == ZIZHAN_HFI_PORT_BITSTREAM && !s->enc_bs_started);
            s->enc_int_mask |= (1u << 4);
        } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
            /* venc_c2QBuf @ 0x83de4: PORT_BITSTREAM must be STARTED before queueing data! */
            if (!s->enc_bs_started || pport != ZIZHAN_HFI_PORT_BITSTREAM) {
                s->enc_qbuf_rejected = 1;
                sim5_emit_session_err(
                    s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER,
                    ZIZHAN_HFI_ERROR_INVALID_STATE, pport,
                    "venc_c2QBuf: BITSTREAM queued before HFI_CMD_START");
                return;
            }
            assert(b.index < ZIZHAN_VPU_ENC_BS_SLOTS);
            s->enc_bs_iova[b.index] = (uint32_t)b.base_address;
            s->enc_bs_sz[b.index] = b.buffer_size;
            s->enc_bs_queued++;
        } else if (b.type == ZIZHAN_HFI_BUFFER_RAW) {
            /* venc_c2QBuf @ 0x83e01: PORT_RAW must be STARTED before queueing NV12 frame! */
            if (!s->enc_raw_started || pport != ZIZHAN_HFI_PORT_RAW) {
                s->enc_qbuf_rejected = 1;
                sim5_emit_session_err(
                    s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER,
                    ZIZHAN_HFI_ERROR_INVALID_STATE, pport,
                    "venc_c2QBuf: RAW queued before HFI_CMD_START");
                return;
            }
            s->enc_raw_iova = (uint32_t)b.base_address;
            s->enc_raw_sz = b.buffer_size;
            s->enc_raw_ts = b.timestamp;
            s->enc_raw_queued = 1;
        }
    } else if (ptype == ZIZHAN_HFI_CMD_DRAIN) {
        /* venc_c2Drain @ 0x856a0: MUST target PORT_RAW (2), NEVER PORT_BITSTREAM (1)! */
        if (pport != ZIZHAN_HFI_PORT_RAW) {
            s->enc_drain_rejected = 1;
            sim5_emit_session_err(
                s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_DRAIN,
                ZIZHAN_HFI_ERROR_INVALID_STATE, pport,
                "HFI_CMD_DRAIN has to be input port cmd");
            return;
        }
        s->enc_drain_seen = 1;
        sim5_enc_try_emit_frame(s);
    } else if (ptype == ZIZHAN_HFI_CMD_STOP) {
        if (pport == ZIZHAN_HFI_PORT_RAW) {
            s->enc_stop_raw_seen = 1;
            s->enc_raw_started = 0;
        } else if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
            s->enc_stop_bs_seen = 1;
            s->enc_bs_started = 0;
        }
        sim5_emit_ack(s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_STOP, pport);
    } else if (ptype == ZIZHAN_HFI_CMD_CLOSE) {
        s->enc_close_seen = 1;
        s->enc_open = 0;
        if (s->behavior != MOCK_P5_ENC_CLOSE_TIMEOUT) {
            sim5_emit_ack(s, ZIZHAN_VPU_ENC_SESSION_ID, ZIZHAN_HFI_CMD_CLOSE, ZIZHAN_HFI_PORT_NONE);
        }
    }
}

static void sim5_handle_dec_pkt(SimP5Hw *s, const uint8_t *p, uint32_t psz,
                                uint32_t ptype, uint32_t pay_info, uint32_t pport) {
    if (ptype >= 0x03000100u && ptype < ZIZHAN_HFI_PROP_END) {
        assert(s->dec_open == 1);
        if (ptype == ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT && pport == ZIZHAN_HFI_PORT_RAW) {
            s->dec_stage3_min_out = zizhan_vpu_le32_get(p + 32u);
        }
    } else if (ptype == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_SUBSCRIBE_MODE, pport);
    } else if (ptype == ZIZHAN_HFI_CMD_START) {
        if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
            s->dec_in_started = 1;
        } else if (pport == ZIZHAN_HFI_PORT_RAW) {
            s->dec_out_started = 1;
        }
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_START, pport);
    } else if (ptype == ZIZHAN_HFI_CMD_RESUME) {
        s->dec_resumed = 1;
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_RESUME, pport);
        sim5_dec_flush_releases(s);
    } else if (ptype == ZIZHAN_HFI_CMD_BUFFER) {
        assert(pay_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && psz == 96u);
        struct zizhan_hfi_buffer b;
        zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
        if ((b.flags & ZIZHAN_HFI_BUF_HOST_FLAG_RELEASE) != 0u) {
            const int slot = sim5_dec_int_slot(b.type);
            assert(slot >= 0 && slot < 4 && s->dec_bank0_valid[slot]);
            s->dec_bank0_valid[slot] = 0;
            sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_BUFFER, pport);
            struct zizhan_hfi_buffer rel = b;
            rel.flags = ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE;
            s->dec_def_rel[s->dec_def_rel_cnt] = rel;
            s->dec_def_rel_port[s->dec_def_rel_cnt] = pport;
            s->dec_def_rel_cnt++;
            if (!s->dec_ipsc_sent || s->dec_resumed) {
                sim5_dec_flush_releases(s);
            }
        } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
            assert(s->dec_in_started == 1);
            /* Verify loopback decode received the EXACT Annex-B bitstream produced by encoder! */
            const uint8_t *bs_in = s->decode_mem + s->dec_layout.bitstream.backing_offset;
            assert(b.data_size == s->enc_state.out_data_size);
            assert(memcmp(bs_in, s->enc_state.encoded_bs, b.data_size) == 0);
            s->dec_received_bs_bytes = b.data_size;
            s->dec_bs_queued = 1;
            if (!s->dec_ipsc_sent) {
                s->dec_ipsc_sent = 1;
                sim5_dec_emit_ipsc(s);
            }
        } else if (b.type == ZIZHAN_HFI_BUFFER_DPB) {
            s->dec_dpb_queued++;
        } else if (b.type == ZIZHAN_HFI_BUFFER_RAW) {
            s->dec_raw_iova[b.index] = (uint32_t)b.base_address;
            s->dec_raw_sz[b.index] = b.buffer_size;
            s->dec_raw_queued++;
        } else if (!s->dec_ipsc_sent) {
            const int slot = sim5_dec_int_slot(b.type);
            if (slot >= 0 && slot < 4) {
                s->dec_bank0_iova[slot] = b.base_address;
                s->dec_bank0_sz[slot] = b.buffer_size;
                s->dec_bank0_valid[slot] = 1;
            }
        }
    } else if (ptype == ZIZHAN_HFI_CMD_DRAIN) {
        assert(pport == ZIZHAN_HFI_PORT_BITSTREAM);
        s->dec_drain_seen = 1;
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_DRAIN, pport);
        sim5_dec_try_emit_frame(s);
    } else if (ptype == ZIZHAN_HFI_CMD_STOP) {
        if (pport == ZIZHAN_HFI_PORT_BITSTREAM) {
            sim5_dec_flush_releases(s);
        }
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_STOP, pport);
    } else if (ptype == ZIZHAN_HFI_CMD_CLOSE) {
        s->dec_close_seen = 1;
        s->dec_open = 0;
        sim5_emit_ack(s, ZIZHAN_VPU_DEC_SESSION_ID, ZIZHAN_HFI_CMD_CLOSE, ZIZHAN_HFI_PORT_NONE);
    }
}

static void sim5_process_cmdq(SimP5Hw *s) {
    struct qcom_iris_queue_table *tbl = (struct qcom_iris_queue_table *)(void *)s->uc_mem;
    struct qcom_iris_queue_header *h = &tbl->q_hdr[ZIZHAN_IRIS_CMD_Q];
    const uint8_t *ring = s->uc_mem + zizhan_vpu_queue_offset(ZIZHAN_IRIS_CMD_Q);

    while (h->read_idx != h->write_idx) {
        const uint32_t rd_byte = h->read_idx * 4u;
        const uint32_t msg_sz = zizhan_vpu_le32_get(ring + rd_byte);
        assert(msg_sz >= 64u && rd_byte + msg_sz <= ZIZHAN_IRIS_IFACEQ_QUEUE_SIZE);
        const uint8_t *msg = ring + rd_byte;
        assert(zizhan_vpu_hfi_session_msg_valid(msg, msg_sz) == 1);

        const uint32_t hdr_sid = zizhan_vpu_le32_get(msg + 0x04u);
        const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);
        uint32_t off = 32u;
        for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
            const uint8_t *p = msg + off;
            const uint32_t psz = zizhan_vpu_le32_get(p + 0x00u);
            const uint32_t ptype = zizhan_vpu_le32_get(p + 0x04u);
            const uint32_t pay_info = zizhan_vpu_le32_get(p + 0x0cu);
            const uint32_t pport = zizhan_vpu_le32_get(p + 0x10u);

            if (ptype == ZIZHAN_HFI_CMD_INIT) {
                assert(hdr_sid == 0u);
                s->fw_sys_inited = 1;
                sim5_emit_ack(s, 0u, ZIZHAN_HFI_CMD_INIT, ZIZHAN_HFI_PORT_NONE);
            } else if (ptype == ZIZHAN_HFI_PROP_IMAGE_VERSION) {
                const char ver[] =
                    "14:video-firmware.2.4-e54eca1aab44fc7d566690b7a743d0df968cbf93 PROD :pwlabld78";
                uint8_t padded[128];
                memset(padded, 0, sizeof(padded));
                memcpy(padded, ver, sizeof(ver) - 1u);
                uint8_t rmsg[256];
                const uint32_t roff = sim5_pkt_append(
                    rmsg, 32u, ZIZHAN_HFI_PROP_IMAGE_VERSION, ZIZHAN_HFI_FW_FLAGS_SUCCESS,
                    ZIZHAN_HFI_PAYLOAD_STRING, ZIZHAN_HFI_PORT_NONE, padded, 128u);
                zizhan_vpu_hfi_write_header(rmsg, roff, 0u, ++s->fw_msg_hdr_id, 1u);
                sim5_msgq_push(s, rmsg, roff);
            } else if (ptype == ZIZHAN_HFI_CMD_OPEN) {
                assert(hdr_sid == 0u && psz == 36u && pay_info == ZIZHAN_HFI_PAYLOAD_U32);
                const uint32_t req_sid = zizhan_vpu_le32_get(p + 32u);
                if (req_sid == ZIZHAN_VPU_ENC_SESSION_ID) {
                    assert(s->enc_open == 0 && s->dec_open == 0);
                    s->enc_open = 1;
                    sim5_emit_ack(s, req_sid, ZIZHAN_HFI_CMD_OPEN, ZIZHAN_HFI_PORT_NONE);
                } else if (req_sid == ZIZHAN_VPU_DEC_SESSION_ID) {
                    /* Encoder session MUST be closed before loopback decoder opens! */
                    assert(s->enc_open == 0 && s->enc_close_seen == 1);
                    s->dec_open = 1;
                    sim5_emit_ack(s, req_sid, ZIZHAN_HFI_CMD_OPEN, ZIZHAN_HFI_PORT_NONE);
                } else {
                    assert(!"Unexpected session_id in HFI_CMD_OPEN");
                }
            } else if (hdr_sid == ZIZHAN_VPU_ENC_SESSION_ID) {
                sim5_handle_enc_pkt(s, p, psz, ptype, pay_info, pport);
            } else if (hdr_sid == ZIZHAN_VPU_DEC_SESSION_ID) {
                sim5_handle_dec_pkt(s, p, psz, ptype, pay_info, pport);
            }
            off += psz;
        }
        h->read_idx = (rd_byte + msg_sz) / 4u;
    }
}

static uint32_t sim5_gcc_r32(void *ctx, uint32_t off) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    return s->gcc_regs[off / 4u];
}

static void sim5_gcc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    if ((val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) {
        val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
    } else {
        val |= ZIZHAN_VPU_CBCR_CLK_OFF;
    }
    s->gcc_regs[off / 4u] = val;
}

static uint32_t sim5_vcc_r32(void *ctx, uint32_t off) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    return s->vcc_regs[off / 4u];
}

static void sim5_vcc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    if (off == ZIZHAN_VPU_PLL0_OFF_OPMODE) {
        if (val == ZIZHAN_VPU_PLL_OPMODE_RUN) {
            s->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] |= ZIZHAN_VPU_PLL_LOCK_DET;
        } else {
            s->vcc_regs[ZIZHAN_VPU_PLL0_OFF_MODE / 4u] &= ~ZIZHAN_VPU_PLL_LOCK_DET;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR) {
        if ((val & ZIZHAN_VPU_RCGR_ROOT_EN) != 0u) {
            val &= ~ZIZHAN_VPU_RCGR_ROOT_OFF;
        } else if (s->mvs0_gdsc_on == 0 && s->mvs0c_gdsc_on == 0) {
            val |= ZIZHAN_VPU_RCGR_ROOT_OFF;
        }
        val &= ~ZIZHAN_VPU_RCGR_CMD_UPDATE;
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            val |= ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0c_gdsc_on = 1;
        } else {
            val &= ~ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0c_gdsc_on = 0;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR) {
        if ((val & ZIZHAN_VPU_GDSCR_SW_COLLAPSE) == 0u) {
            val |= ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0_gdsc_on = 1;
            s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] =
                ZIZHAN_VPU_CORE_POWER_MVS0_ON;
        } else {
            val &= ~ZIZHAN_VPU_GDSCR_PWR_ON;
            s->mvs0_gdsc_on = 0;
            s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CORE_POWER_STATUS / 4u] = 0u;
        }
    } else if (off == ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR || off == ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR ||
               off == ZIZHAN_VPU_VIDEO_CC_AHB_CBCR || off == ZIZHAN_VPU_VIDEO_CC_XO_CBCR ||
               off == ZIZHAN_VPU_VIDEO_CC_SLEEP_CBCR) {
        if ((val & ZIZHAN_VPU_CBCR_CLK_ENABLE) != 0u) {
            val &= ~ZIZHAN_VPU_CBCR_CLK_OFF;
        } else {
            val |= ZIZHAN_VPU_CBCR_CLK_OFF;
        }
    }
    s->vcc_regs[off / 4u] = val;
}

static uint32_t sim5_vidc_r32(void *ctx, uint32_t off) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    return s->vidc_regs[off / 4u];
}

static void sim5_vidc_w32(void *ctx, uint32_t off, uint32_t val) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    s->vidc_regs[off / 4u] = val;
    if (off == ZIZHAN_VPU_REG_CTRL_INIT && val == 1u) {
        s->vidc_regs[ZIZHAN_VPU_REG_CTRL_STATUS / 4u] = ZIZHAN_VPU_CTRL_PC_READY;
        s->vidc_running = 1;
    } else if (off == ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR && val == 1u) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS / 4u] &= ~ZIZHAN_VPU_WRAPPER_INTR_A2H;
    } else if (off == ZIZHAN_VPU_REG_CPU_IC_SOFTINT && val == 1u) {
        sim5_process_cmdq(s);
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_REQ) {
        s->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_RESET_ACK / 4u] = val;
    } else if (off == ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_AON_MVP_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_CPU_NOC_LPI_STATUS / 4u] = val & 1u;
    } else if (off == ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_CTRL) {
        s->vidc_regs[ZIZHAN_VPU_REG_WRAPPER_DBG_LPI_STATUS / 4u] = val & ZIZHAN_VPU_DBG_LPI_BITS;
    }
}

static void sim5_noop_delay(void *ctx, uint32_t us) {
    (void)ctx;
    (void)us;
}

static void sim5_clean_cvac(void *ctx, const volatile void *va, size_t bytes) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(va != NULL && bytes > 0u);
    s->clean_cvac_calls++;
    s->last_cvac_bytes = bytes;
}

static void sim5_inv_civac(void *ctx, const volatile void *va, size_t bytes) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(va != NULL && bytes > 0u);
    s->inv_civac_calls++;
    s->last_civac_bytes = bytes;
}

static int sim5_rpmh_vote(void *ctx, int enable) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    s->rpmh_votes = enable ? 3 : 0;
    return 0;
}

static int sim5_smmu_lock(void *ctx) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(s->smmu_lock_depth == 0);
    s->smmu_lock_depth = 1;
    return 0;
}

static void sim5_smmu_unlock(void *ctx) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    s->smmu_lock_depth = 0;
}

static int sim5_smmu_map(void *ctx, uint16_t sid_ns, uint16_t sid_pixel,
                         uint32_t queue_iova, uint32_t uc_bytes,
                         const ZizhanVpuPhysRange *pages, uint32_t page_count,
                         volatile uint8_t **uc_va_out, volatile uint32_t **sfr_va_out,
                         uint32_t *sfr_iova_out) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    assert(sid_ns == ZIZHAN_VPU_SID_VENUS_NS && sid_pixel == ZIZHAN_VPU_SID_VENUS_PIXEL);
    assert(zizhan_vpu_dma_pages_valid(pages, page_count, uc_bytes) == 1);
    s->smmu_ns_mapped = 1;
    s->smmu_pixel_mapped = 1;
    *uc_va_out = (volatile uint8_t *)s->uc_mem;
    *sfr_va_out = (volatile uint32_t *)(void *)(s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET);
    *sfr_iova_out = queue_iova + ZIZHAN_IRIS_SFR_OFFSET;
    return 0;
}

static int sim5_smmu_unmap(void *ctx) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(s->smmu_lock_depth == 1);
    if (s->fail_smmu_unmap) {
        s->smmu_quarantined_sim = 1;
        return -1;
    }
    s->smmu_ns_mapped = 0;
    s->smmu_pixel_mapped = 0;
    return 0;
}

static int sim5_pas_init(void *ctx, uint32_t pas_id, uint64_t meta_pa, uint64_t meta_bytes) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && meta_pa != 0ULL && meta_bytes > 0ULL);
    s->pas_initialized = 1;
    return 0;
}

static int sim5_pas_mem_setup(void *ctx, uint32_t pas_id, uint64_t region_pa, uint64_t span) {
    (void)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && region_pa == ZIZHAN_VPU_REGION_BASE && span > 0ULL);
    return 0;
}

static int sim5_map_wc(void *ctx, uint64_t pa, uint64_t bytes, volatile uint8_t **va_out) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(pa == ZIZHAN_VPU_REGION_BASE && bytes == ZIZHAN_VPU_REGION_SIZE);
    s->wc_mapped = 1;
    *va_out = (volatile uint8_t *)s->carveout_mem;
    return 0;
}

static int sim5_read_seg(void *ctx, uint32_t idx, uint64_t foff,
                         volatile uint8_t *dst, uint64_t fsize) {
    (void)ctx;
    (void)idx;
    (void)foff;
    for (uint64_t i = 0ULL; i < fsize; ++i) {
        dst[i] = 0x5au;
    }
    return 0;
}

static int sim5_unmap_wc(void *ctx, volatile uint8_t *va, uint64_t bytes) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(va == (volatile uint8_t *)s->carveout_mem && bytes == ZIZHAN_VPU_REGION_SIZE);
    s->wc_mapped = 0;
    return 0;
}

static int sim5_pas_auth(void *ctx, uint32_t pas_id) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID && s->wc_mapped == 0);
    s->pas_running = 1;
    return 0;
}

static int sim5_pas_shutdown(void *ctx, uint32_t pas_id, int64_t *x0_out) {
    SimP5Hw *s = (SimP5Hw *)ctx;
    assert(pas_id == ZIZHAN_VPU_PAS_ID);
    assert((s->enc_open == 0 && s->dec_open == 0) || s->behavior == MOCK_P5_ENC_WD_TIMEOUT);
    s->pas_running = 0;
    s->pas_initialized = 0;
    s->pas_shutdown_calls++;
    if (x0_out) {
        *x0_out = 0LL;
    }
    return 0;
}

static int sim5_mp_video_var(void *ctx, uint32_t s0, uint32_t z0, uint32_t s1, uint32_t z1) {
    (void)ctx;
    assert(s0 == ZIZHAN_VPU_CP_START && z0 == ZIZHAN_VPU_CP_SIZE);
    assert(s1 == ZIZHAN_VPU_CP_NONPIXEL_START && z1 == ZIZHAN_VPU_CP_NONPIXEL_SIZE);
    return 0;
}

static int sim5_record_pass(void *ctx, const ZizhanVpuProbeSummary *sum) {
    (void)ctx;
    return (sum && sum->fw_version[0] != '\0') ? 0 : -1;
}

/* Injects raw rogue HFI packets directly into CMD_Q for firmware-side protocol rejection tests */
static int sim5_run_rogue_protocol_test(SimP5Hw *s, volatile uint8_t *uc_va,
                                        uint32_t *io_hdr_id, uint32_t *io_pkt_id) {
    memset(&s->enc_state, 0, sizeof(s->enc_state));
    s->enc_state.session_id = ZIZHAN_VPU_ENC_SESSION_ID;

    ZizhanVpuEncodeRequest req;
    memset(&req, 0, sizeof(req));
    req.layout = &s->enc_layout;
    req.vidc_io.context = s;
    req.vidc_io.read32 = sim5_vidc_r32;
    req.vidc_io.write32 = sim5_vidc_w32;
    req.vidc_io.delay_us = sim5_noop_delay;
    req.poll_pause_us = sim5_noop_delay;
    req.pause_context = s;

    /* Open session 2 cleanly */
    assert(zizhan_vpu_enc_send_u32(
               uc_va, &s->enc_state, 0u, io_hdr_id, io_pkt_id,
               ZIZHAN_HFI_CMD_OPEN,
               ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
               ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
               ZIZHAN_VPU_ENC_SESSION_ID) == ZIZHAN_VPU_ENC_OK);
    sim5_vidc_w32(s, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    assert(zizhan_vpu_enc_wait_ack(
               &req, uc_va, &s->enc_state, &s->enc_state.open_acked,
               ZIZHAN_HFI_CMD_OPEN, 8u) == ZIZHAN_VPU_ENC_OK);
    s->enc_state.session_opened = 1;

    if (s->behavior == MOCK_P5_INJECT_RAW_BEFORE_START ||
        s->behavior == MOCK_P5_INJECT_BS_BEFORE_START) {
        struct zizhan_hfi_buffer b;
        memset(&b, 0, sizeof(b));
        b.type = (s->behavior == MOCK_P5_INJECT_RAW_BEFORE_START)
                     ? ZIZHAN_HFI_BUFFER_RAW
                     : ZIZHAN_HFI_BUFFER_BITSTREAM;
        b.index = 0u;
        b.base_address = (s->behavior == MOCK_P5_INJECT_RAW_BEFORE_START)
                             ? (uint64_t)s->enc_layout.raw[0].iova
                             : (uint64_t)s->enc_layout.bitstream[0].iova;
        b.buffer_size = 24576u;
        b.flags = ZIZHAN_HFI_BUF_HOST_FLAGS_CB_NON_SECURE;
        uint8_t raw[64];
        zizhan_vpu_hfi_encode_buffer(raw, &b);
        const uint32_t port = (s->behavior == MOCK_P5_INJECT_RAW_BEFORE_START)
                                  ? ZIZHAN_HFI_PORT_RAW
                                  : ZIZHAN_HFI_PORT_BITSTREAM;
        assert(zizhan_vpu_enc_send_pkt(
                   uc_va, &s->enc_state, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                   ZIZHAN_HFI_CMD_BUFFER, ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                   ZIZHAN_HFI_PAYLOAD_STRUCTURE, port, raw, 64u) == ZIZHAN_VPU_ENC_OK);
    } else if (s->behavior == MOCK_P5_INJECT_DRAIN_ON_BS_PORT) {
        assert(zizhan_vpu_enc_send_pkt(
                   uc_va, &s->enc_state, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                   ZIZHAN_HFI_CMD_DRAIN,
                   ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                   ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM,
                   NULL, 0u) == ZIZHAN_VPU_ENC_OK);
    }

    sim5_vidc_w32(s, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    const int pr = zizhan_vpu_enc_poll_step(&req, uc_va, &s->enc_state);
    assert(pr == ZIZHAN_VPU_ENC_ERR_SESSION_ERR);
    s->enc_state.result_code = pr;

    /* Cleanly close session 2 before returning error so Step 10 teardown runs cleanly */
    assert(zizhan_vpu_enc_send_pkt(
               uc_va, &s->enc_state, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
               ZIZHAN_HFI_CMD_CLOSE,
               ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
               ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u) == ZIZHAN_VPU_ENC_OK);
    sim5_vidc_w32(s, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    (void)zizhan_vpu_enc_poll_step(&req, uc_va, &s->enc_state);
    assert(s->enc_state.session_closed == 1);
    return pr;
}

static int sim5_run_probe5_session(void *ctx, volatile uint8_t *uc_va,
                                   const volatile uint8_t *sfr_va,
                                   uint32_t *io_hdr_id, uint32_t *io_pkt_id) {
    (void)sfr_va;
    SimP5Hw *s = (SimP5Hw *)ctx;
    if (s->behavior == MOCK_P5_INJECT_RAW_BEFORE_START ||
        s->behavior == MOCK_P5_INJECT_BS_BEFORE_START ||
        s->behavior == MOCK_P5_INJECT_DRAIN_ON_BS_PORT) {
        return sim5_run_rogue_protocol_test(s, uc_va, io_hdr_id, io_pkt_id);
    }

    ZizhanVpuEncodeRequest ereq;
    memset(&ereq, 0, sizeof(ereq));
    ereq.codec = ZIZHAN_HFI_CODEC_ENCODE_AVC;
    ereq.session_id = ZIZHAN_VPU_ENC_SESSION_ID;
    ereq.arp_secure_ready = s->sec_arp_not_ready ? 0 : 1;
    ereq.layout = &s->enc_layout;
    ereq.encode_backing_va = (volatile uint8_t *)s->encode_mem;
    ereq.encode_backing_bytes = s->enc_layout.total_backing_bytes;
    ereq.uc_iova = ZIZHAN_VPU_IOVA_BASE;
    ereq.uc_bytes = ZIZHAN_IRIS_UC_REGION_SIZE;
    ereq.width = ZIZHAN_VPU_ENC_DEFAULT_WIDTH;
    ereq.height = ZIZHAN_VPU_ENC_DEFAULT_HEIGHT;
    ereq.fps = ZIZHAN_VPU_ENC_DEFAULT_FPS;
    ereq.gop_frames = ZIZHAN_VPU_ENC_DEFAULT_GOP;
    ereq.b_frames = ZIZHAN_VPU_ENC_DEFAULT_B_FRAMES;
    ereq.bitrate_bps = ZIZHAN_VPU_ENC_DEFAULT_BITRATE;
    ereq.rc_type = ZIZHAN_HFI_RC_VBR_CFR;
    ereq.work_mode = ZIZHAN_HFI_STAGE_2;
    ereq.profile = ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE;
    ereq.level = ZIZHAN_HFI_H264_LEVEL_2_0;
    ereq.color_info = ZIZHAN_HFI_DEFAULT_COLOR_INFO;
    ereq.src_y = ZIZHAN_VPU_DEC_EXPECTED_Y;
    ereq.src_u = ZIZHAN_VPU_DEC_EXPECTED_U;
    ereq.src_v = ZIZHAN_VPU_DEC_EXPECTED_V;
    ereq.cmd_poll_limit = 8u;
    ereq.frame_poll_limit = 16u;
    ereq.close_poll_limit = 8u;
    ereq.vidc_io.context = s;
    ereq.vidc_io.read32 = sim5_vidc_r32;
    ereq.vidc_io.write32 = sim5_vidc_w32;
    ereq.vidc_io.delay_us = sim5_noop_delay;
    ereq.poll_pause_us = sim5_noop_delay;
    ereq.pause_context = s;
    ereq.clean_input_poc = sim5_clean_cvac;
    ereq.invalidate_output_poc = sim5_inv_civac;
    ereq.cache_context = s;

    return zizhan_vpu_encode_decode_loopback_run(
        &ereq,
        &s->dec_layout,
        (volatile uint8_t *)s->decode_mem,
        s->dec_layout.total_backing_bytes,
        8u,
        uc_va,
        io_hdr_id,
        io_pkt_id,
        &s->enc_state,
        &s->dec_state);
}

static SimP5Hw *sim5_create(int behavior) {
    SimP5Hw *s = (SimP5Hw *)calloc(1u, sizeof(*s));
    assert(s != NULL);
    s->behavior = behavior;
    assert(zizhan_vpu_encode_layout_init(
               &s->enc_layout, ZIZHAN_VPU_ENC_IOVA_BASE, 128u, 128u,
               ZIZHAN_HFI_CODEC_ENCODE_AVC, ZIZHAN_HFI_STAGE_2, ZIZHAN_HFI_RC_VBR_CFR) == 0);
    assert(zizhan_vpu_decode_layout_init(&s->dec_layout, ZIZHAN_VPU_DEC_IOVA_BASE) == 0);
    assert(zizhan_vpu_encode_layout_disjoint_from_decode(&s->enc_layout, &s->dec_layout) == 1);

    s->uc_mem = (uint8_t *)calloc(1u, ZIZHAN_IRIS_UC_REGION_SIZE);
    s->carveout_mem = (uint8_t *)calloc(1u, (size_t)ZIZHAN_VPU_REGION_SIZE);
    s->encode_mem = (uint8_t *)calloc(1u, s->enc_layout.total_backing_bytes);
    s->decode_mem = (uint8_t *)calloc(1u, s->dec_layout.total_backing_bytes);
    assert(s->uc_mem && s->carveout_mem && s->encode_mem && s->decode_mem);

    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_AHB_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_AXI0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    s->gcc_regs[ZIZHAN_VPU_GCC_OFF_XO_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CMD_RCGR / 4u] = ZIZHAN_VPU_RCGR_ROOT_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CFG_RCGR / 4u] = ZIZHAN_VPU_RCGR_CFG_TCXO_DIV1;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_GDSCR / 4u] = ZIZHAN_VPU_GDSCR_SW_COLLAPSE;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0C_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF;
    s->vcc_regs[ZIZHAN_VPU_VIDEO_CC_MVS0_CBCR / 4u] = ZIZHAN_VPU_CBCR_CLK_OFF | ZIZHAN_VPU_CBCR_HWCG;
    for (uint32_t p = 0u; p < ZIZHAN_VPU_VPP_PIPES; ++p) {
        s->vidc_regs[(ZIZHAN_VPU_REG_VCODEC_SS_IDLE0 + 4u * p) / 4u] = ZIZHAN_VPU_VCODEC_SS_IDLE_BIT;
    }
    return s;
}

static void sim5_destroy(SimP5Hw *s) {
    if (!s) {
        return;
    }
    free(s->decode_mem);
    free(s->encode_mem);
    free(s->carveout_mem);
    free(s->uc_mem);
    free(s);
}

static int run_full_probe5_sim(SimP5Hw *s, ZizhanVpuProbeState *st_out) {
    ZizhanVpuFwSegment seg;
    memset(&seg, 0, sizeof(seg));
    seg.file_offset = 0x1000ULL;
    seg.file_size = 0x4000ULL;
    seg.mem_size = 0x8000ULL;
    seg.region_offset = 0ULL;
    seg.loadable = 1u;

    ZizhanVpuPhysRange qpage;
    qpage.pa = 0x90000000ULL;
    qpage.bytes = ZIZHAN_IRIS_UC_REGION_SIZE;

    ZizhanVpuProbeRequest req;
    memset(&req, 0, sizeof(req));
    req.fw_segments = &seg;
    req.fw_segment_count = 1u;
    req.fw_span_bytes = 0x100000ULL;
    req.meta_pa = 0x91000000ULL;
    req.meta_bytes = 4096ULL;
    req.relocatable = 1;
    req.queue_iova = ZIZHAN_VPU_IOVA_BASE;
    req.queue_pages = &qpage;
    req.queue_page_count = 1u;
    req.pll0_cfg = zizhan_vpu_sm8475_pll0_default();
    req.mmio_poll_limit = 64u;
    req.hfi_poll_limit = 16u;

    ZizhanVpuProbeOps ops;
    memset(&ops, 0, sizeof(ops));
    ops.context = s;
    ops.gcc_io.context = s;
    ops.gcc_io.read32 = sim5_gcc_r32;
    ops.gcc_io.write32 = sim5_gcc_w32;
    ops.gcc_io.delay_us = sim5_noop_delay;
    ops.videocc_io.context = s;
    ops.videocc_io.read32 = sim5_vcc_r32;
    ops.videocc_io.write32 = sim5_vcc_w32;
    ops.videocc_io.delay_us = sim5_noop_delay;
    ops.vidc_io.context = s;
    ops.vidc_io.read32 = sim5_vidc_r32;
    ops.vidc_io.write32 = sim5_vidc_w32;
    ops.vidc_io.delay_us = sim5_noop_delay;
    ops.rpmh_vote = sim5_rpmh_vote;
    ops.smmu_lease_lock = sim5_smmu_lock;
    ops.smmu_lease_unlock = sim5_smmu_unlock;
    ops.smmu_map_queues = sim5_smmu_map;
    ops.smmu_unmap_queues = sim5_smmu_unmap;
    ops.pas_init_image = sim5_pas_init;
    ops.pas_mem_setup = sim5_pas_mem_setup;
    ops.map_carveout_wc = sim5_map_wc;
    ops.read_fw_segment = sim5_read_seg;
    ops.unmap_carveout_wc = sim5_unmap_wc;
    ops.pas_auth_and_reset = sim5_pas_auth;
    ops.pas_shutdown = sim5_pas_shutdown;
    ops.mp_video_var = sim5_mp_video_var;
    ops.poll_pause_us = sim5_noop_delay;
    ops.record_pass = sim5_record_pass;
    ops.run_session = sim5_run_probe5_session;

    return zizhan_vpu_probe2_run(&req, &ops, st_out);
}

static void assert_step10_clean5(const SimP5Hw *s, const ZizhanVpuProbeState *st) {
    assert(s->pas_shutdown_calls == 1);
    assert(s->rpmh_votes == 0);
    assert(s->mvs0_gdsc_on == 0 && s->mvs0c_gdsc_on == 0);
    assert(s->smmu_lock_depth == 0);
    assert(s->wc_mapped == 0);
    assert(st->rpmh_votes_held == 0);
    assert(st->clocks_enabled == 0);
    assert(st->smmu_lock_held == 0);
    assert(st->carveout_wc_mapped == 0);
    assert(st->pas_running == 0 && st->pas_initialized == 0);
}

static void test_e2e_probe5_loopback_and_fault_matrix(void) {
    ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
    assert(st != NULL);

    /* 1. Full zizhan_vpu_probe=5 happy path:
     *    Step 1..8 cold boot -> 8-step H.264 128x128 hardware encode -> Annex-B validation ->
     *    same-boot H.264 128x128 hardware decode loopback -> +-8 NV12 verify -> Step 10 power-off */
    {
        SimP5Hw *s = sim5_create(MOCK_P5_NORMAL_LOOPBACK);
        const int rc = run_full_probe5_sim(s, st);
        assert(rc == ZIZHAN_VPU_OK && st->probe_passed == 1);
        assert(st->last_step_reached == ZIZHAN_VPU_STEP_10_TEARDOWN);

        /* Verify exact SM8475 vpu20_4v.mbn HFI Gen2 encode properties & ordering */
        assert(s->enc_codec == ZIZHAN_HFI_CODEC_ENCODE_AVC);
        assert(s->enc_level == 5u && s->enc_level == ZIZHAN_HFI_H264_LEVEL_2_0);
        assert(s->enc_raw_crop_seen == 1 && s->enc_raw_crop_lt == 0u && s->enc_raw_crop_rb == 0u);
        assert(s->enc_bs_crop_seen == 1 && s->enc_bs_crop_lt == 0u && s->enc_bs_crop_rb == 0u);
        assert(s->enc_bs_res_payinfo == ZIZHAN_HFI_PAYLOAD_32_PACKED);
        assert(s->enc_cabac_payinfo == ZIZHAN_HFI_PAYLOAD_U32);
        assert(s->enc_seq_hdr_mode == ZIZHAN_HFI_SEQ_HEADER_PREFIX_WITH_SYNC_FRAME);
        assert(s->enc_gop == 30u && s->enc_b_frames == 0u && s->enc_bitrate == 500000u);
        assert(s->enc_arp_set == 1 && s->enc_int_mask == 0x1fu);
        assert(s->enc_pic_type_subscribed == 1 && s->enc_state.subscribe_bs_acked == 0);
        assert(s->enc_bs_queued == ZIZHAN_VPU_ENC_BS_SLOTS);
        assert(s->enc_drain_seen == 1);
        assert(s->enc_stop_raw_seen == 1 && s->enc_stop_bs_seen == 1);
        /* Phase 5A: ARP never HFI-released; it stays queued through CLOSE (Step 10 reclaims it) */
        assert(s->enc_arp_released == 0 && s->enc_close_seen == 1);
        assert(s->enc_secure_prop_seen == 1);
        assert(s->enc_state.arp_queued == 1 && s->enc_state.arp_send_attempted == 1);

        /* Verify asymmetric cache maintenance callbacks */
        assert(s->clean_cvac_calls == 1u && s->last_cvac_bytes == 24576u);
        assert(s->inv_civac_calls == 2u && s->last_civac_bytes == 128u);
        assert(s->enc_state.clean_input_calls == 1u && s->enc_state.inv_output_calls == 1u);

        /* Verify 3-pass out-of-order [pkt0=FBD, pkt1=PICTURE_TYPE] latched picture_type == 1 */
        assert(s->enc_state.result_code == ZIZHAN_VPU_ENC_OK);
        assert(s->enc_state.stage == ZIZHAN_VPU_ENC_STAGE_DONE);
        assert(s->enc_state.picture_type == ZIZHAN_HFI_PICTURE_IDR);
        assert(s->enc_state.out_data_size == sizeof(kZizhanVpuH264Idr128x128));
        assert(s->enc_state.ebd_count == 1 && s->enc_state.fbd_received == 1);
        assert(s->enc_state.drain_acked == 1 && s->enc_state.session_closed == 1);

        /* Verify same-boot hardware decode loopback consumed encoder's bitstream & verified NV12 */
        assert(s->dec_received_bs_bytes == s->enc_state.out_data_size);
        assert(s->dec_close_seen == 1);
        assert(s->dec_state.result_code == ZIZHAN_VPU_DEC_OK);
        assert(s->dec_state.verify.sentinel_remaining == 0u);
        assert(zizhan_vpu_abs_diff_u32(s->dec_state.verify.y_avg, 82u) <= 8u);
        assert(zizhan_vpu_abs_diff_u32(s->dec_state.verify.u_avg, 104u) <= 8u);
        assert(zizhan_vpu_abs_diff_u32(s->dec_state.verify.v_avg, 152u) <= 8u);

        assert(st->smmu_mapped == 0 && s->smmu_ns_mapped == 0 && s->smmu_pixel_mapped == 0);
        assert_step10_clean5(s, st);
        sim5_destroy(s);
    }

    /* 2. Direct non-32-aligned 160x136 HEVC CBR Stage-1 + REQUEST_SYNC_FRAME verification:
     *    proves LCU-32 alignment (160x160 -> crop_rb=24 on PORT_BITSTREAM, while PORT_RAW
     *    CROP_OFFSETS stays strictly (0, 0) on unpadded 160x136 RAW_RESOLUTION). */
    {
        SimP5Hw *s = sim5_create(MOCK_P5_NORMAL_LOOPBACK);
        free(s->encode_mem);
        assert(zizhan_vpu_encode_layout_init(
                   &s->enc_layout, ZIZHAN_VPU_ENC_IOVA_BASE, 160u, 136u,
                   ZIZHAN_HFI_CODEC_ENCODE_HEVC, ZIZHAN_HFI_STAGE_1, ZIZHAN_HFI_RC_CBR_CFR) == 0);
        s->encode_mem = (uint8_t *)calloc(1u, s->enc_layout.total_backing_bytes);
        assert(s->encode_mem != NULL);
        zizhan_vpu_queues_init(
            s->uc_mem, ZIZHAN_VPU_IOVA_BASE,
            (volatile uint32_t *)(void *)(s->uc_mem + ZIZHAN_IRIS_SFR_OFFSET));
        uint32_t hdr_id = 0u;
        uint32_t pkt_id = 0u;
        ZizhanVpuEncodeRequest hreq;
        memset(&hreq, 0, sizeof(hreq));
        hreq.codec = ZIZHAN_HFI_CODEC_ENCODE_HEVC;
        hreq.session_id = ZIZHAN_VPU_ENC_SESSION_ID;
        hreq.arp_secure_ready = 1;
        hreq.layout = &s->enc_layout;
        hreq.encode_backing_va = (volatile uint8_t *)s->encode_mem;
        hreq.encode_backing_bytes = s->enc_layout.total_backing_bytes;
        hreq.uc_iova = ZIZHAN_VPU_IOVA_BASE;
        hreq.uc_bytes = ZIZHAN_IRIS_UC_REGION_SIZE;
        hreq.rc_type = ZIZHAN_HFI_RC_CBR_CFR;
        hreq.work_mode = ZIZHAN_HFI_STAGE_1;
        hreq.profile = ZIZHAN_HFI_H265_PROFILE_MAIN;
        hreq.level = ZIZHAN_HFI_H265_LEVEL_5;
        hreq.tier = ZIZHAN_HFI_H265_TIER_MAIN;
        hreq.request_sync_frame = 1;
        hreq.src_y = 82u;
        hreq.src_u = 104u;
        hreq.src_v = 152u;
        hreq.cmd_poll_limit = 8u;
        hreq.frame_poll_limit = 16u;
        hreq.close_poll_limit = 8u;
        hreq.vidc_io.context = s;
        hreq.vidc_io.read32 = sim5_vidc_r32;
        hreq.vidc_io.write32 = sim5_vidc_w32;
        hreq.vidc_io.delay_us = sim5_noop_delay;
        hreq.poll_pause_us = sim5_noop_delay;
        hreq.pause_context = s;
        hreq.clean_input_poc = sim5_clean_cvac;
        hreq.invalidate_output_poc = sim5_inv_civac;
        hreq.cache_context = s;
        assert(zizhan_vpu_encode_session_run(
                   &hreq, (volatile uint8_t *)s->uc_mem, &hdr_id, &pkt_id,
                   &s->enc_state) == ZIZHAN_VPU_ENC_OK);
        assert(s->enc_raw_res == ((160u << 16) | 136u));
        assert(s->enc_raw_crop_seen == 1 && s->enc_raw_crop_lt == 0u && s->enc_raw_crop_rb == 0u);
        assert(s->enc_bs_res == ((160u << 16) | 160u));
        assert(s->enc_bs_crop_seen == 1 && s->enc_bs_crop_lt == 0u && s->enc_bs_crop_rb == 24u);
        assert(s->enc_state.out_data_size == sizeof(kZizhanVpuHevcIdr128x128));
        assert(s->enc_state.session_closed == 1);
        sim5_destroy(s);
    }

    /* 3. Negative & adversarial fault-injection matrix (verifying safe Step E8 + Step 10 cleanup) */
    const struct {
        int behavior;
        int expect_enc_rc;
        int expect_dec_rc;
        const char *expect_reason;
        int expect_enc_close;
    } neg_cases[] = {
        {MOCK_P5_INJECT_RAW_BEFORE_START, ZIZHAN_VPU_ENC_ERR_SESSION_ERR, 0,
         "enc-fw-session-error", 1},
        {MOCK_P5_INJECT_BS_BEFORE_START, ZIZHAN_VPU_ENC_ERR_SESSION_ERR, 0,
         "enc-fw-session-error", 1},
        {MOCK_P5_INJECT_DRAIN_ON_BS_PORT, ZIZHAN_VPU_ENC_ERR_SESSION_ERR, 0,
         "enc-fw-session-error", 1},
        {MOCK_P5_3PASS_SESSION_ERR_WITH_FBD, ZIZHAN_VPU_ENC_ERR_SESSION_ERR, 0,
         "enc-fw-session-error", 1},
        {MOCK_P5_ENC_WD_TIMEOUT, ZIZHAN_VPU_ENC_ERR_SYS_ERR, 0,
         "enc-fw-sys-error", 0},
        {MOCK_P5_ENC_TIMEOUT_NO_FBD, ZIZHAN_VPU_ENC_ERR_TIMEOUT, 0,
         "enc-timeout", 1},
        {MOCK_P5_ENC_BAD_ANNEXB_OUT, ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT, 0,
         "enc-bitstream-invalid", 1},
        {MOCK_P5_ENC_NON_IDR_PIC_TYPE, ZIZHAN_VPU_ENC_ERR_BITSTREAM_OUT, 0,
         "enc-bitstream-invalid", 1},
        {MOCK_P5_ENC_OOB_BS_SIZE, ZIZHAN_VPU_ENC_ERR_BUF_BOUNDS, 0,
         "enc-buf-bounds", 1},
        {MOCK_P5_ENC_DATA_CORRUPT, ZIZHAN_VPU_ENC_ERR_FRAME_CORRUPT, 0,
         "enc-frame-corrupt", 1},
        {MOCK_P5_ENC_CLOSE_TIMEOUT, ZIZHAN_VPU_ENC_ERR_CLOSE, 0,
         "enc-close-failed", 1},
        {MOCK_P5_LOOPBACK_DEC_WRONG_PIXEL, ZIZHAN_VPU_ENC_OK, ZIZHAN_VPU_DEC_ERR_PIXEL_VERIFY,
         "loopback-pixel-mismatch", 1},
    };

    for (size_t i = 0u; i < sizeof(neg_cases) / sizeof(neg_cases[0]); ++i) {
        SimP5Hw *s = sim5_create(neg_cases[i].behavior);
        const int rc = run_full_probe5_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_8B_SESSION);
        assert(s->enc_state.result_code == neg_cases[i].expect_enc_rc);
        assert(s->dec_state.result_code == neg_cases[i].expect_dec_rc);
        assert(strcmp(zizhan_vpu_probe5_fail_reason(
                          s->enc_state.result_code, s->dec_state.result_code),
                      neg_cases[i].expect_reason) == 0);
        if (neg_cases[i].behavior == MOCK_P5_INJECT_RAW_BEFORE_START ||
            neg_cases[i].behavior == MOCK_P5_INJECT_BS_BEFORE_START) {
            assert(s->enc_qbuf_rejected == 1);
        }
        if (neg_cases[i].behavior == MOCK_P5_INJECT_DRAIN_ON_BS_PORT) {
            assert(s->enc_drain_rejected == 1);
            assert(strstr(st->sfr_message, "input port cmd") != NULL);
        }
        if (neg_cases[i].behavior == MOCK_P5_3PASS_SESSION_ERR_WITH_FBD) {
            /* Pass 1 MUST abort before Pass 3 marks fbd_received == 1! */
            assert(s->enc_state.fbd_received == 0);
            assert(s->enc_state.first_error_code == ZIZHAN_HFI_ERROR_FATAL);
        }
        if (neg_cases[i].expect_enc_close) {
            assert(s->enc_close_seen == 1);
        }
        assert(st->smmu_mapped == 0);
        assert_step10_clean5(s, st);
        sim5_destroy(s);
    }

    /* 4. Step 10d SMMU unmap failure after probe=5 quarantines DMA buffers safely */
    {
        SimP5Hw *s = sim5_create(MOCK_P5_NORMAL_LOOPBACK);
        s->fail_smmu_unmap = 1;
        const int rc = run_full_probe5_sim(s, st);
        assert(rc == ZIZHAN_VPU_ERR_TEARDOWN);
        assert(st->probe_passed == 0);
        assert(st->failed_step == ZIZHAN_VPU_STEP_10_TEARDOWN);
        assert(st->smmu_quarantined == 1 && s->smmu_quarantined_sim == 1);
        assert_step10_clean5(s, st);
        sim5_destroy(s);
    }

    free(st);
}

/* =========================================================================
 * 6. Phase 5A: secure non-pixel ARP (ZizhanVpuSecureArp.h)
 *    - MP_VIDEO_VAR / MP_ASSIGN SMCCC register images and argument lists, byte-exact against
 *      Linux qcom_scm.c (qcom_scm_mem_protect_video_var / __qcom_scm_assign_mem /
 *      qcom_scm_assign_mem) and qcom_scm-smc.c (args[3..] behind x5);
 *    - ownership state machine against a TZ model that enforces "src list == current owners",
 *      exhaustively over every failure point x {reject, apply-then-error} x firmware lifecycle.
 * ========================================================================= */

static uint64_t sec_le64(const uint8_t *p) {
    return (uint64_t)zizhan_vpu_le32_get(p) | ((uint64_t)zizhan_vpu_le32_get(p + 4) << 32);
}

static void test_secure_arp_scm_packers(void) {
    /* Function ids / arginfo (standard call, SMC64, SiP owner; svc MP 0x0c). */
    assert(zizhan_vpu_scm_fn_smc64_sip(0x0cu, 0x08u) == ZIZHAN_VPU_SCM_FN_MP_VIDEO_VAR);
    assert(zizhan_vpu_scm_fn_smc64_sip(0x0cu, 0x16u) == ZIZHAN_VPU_SCM_FN_MP_ASSIGN);
    assert(ZIZHAN_VPU_SCM_FN_MP_VIDEO_VAR == 0x42000c08u && ZIZHAN_VPU_SCM_FN_MP_ASSIGN == 0x42000c16u);
    assert(qcom_scm_fn(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_VIDEO_VAR) == 0x42000c08u);
    assert(qcom_scm_fn(ZIZHAN_VPU_SCM_SVC_MP, ZIZHAN_VPU_SCM_MP_ASSIGN) == 0x42000c16u);
    const uint32_t t_assign[7] = {QCOM_SCM_RO, QCOM_SCM_VAL, QCOM_SCM_RO, QCOM_SCM_VAL,
                                  QCOM_SCM_RO, QCOM_SCM_VAL, QCOM_SCM_VAL};
    const uint32_t t_var[4] = {QCOM_SCM_VAL, QCOM_SCM_VAL, QCOM_SCM_VAL, QCOM_SCM_VAL};
    assert(zizhan_vpu_scm_arginfo(7u, t_assign) == ZIZHAN_VPU_SCM_ARGINFO_MP_ASSIGN);
    assert(zizhan_vpu_scm_arginfo(4u, t_var) == ZIZHAN_VPU_SCM_ARGINFO_MP_VIDEO_VAR);
    assert(ZIZHAN_VPU_SCM_ARGINFO_MP_ASSIGN == 0x1117u);

    /* MP_VIDEO_VAR(0, 0x25800000, 0x01000000, 0x24800000): SM8475 tz_cp_config / live DT pools. */
    ZizhanVpuScmCall c;
    assert(zizhan_vpu_scm_mp_video_var_pack(ZIZHAN_VPU_CP_START, ZIZHAN_VPU_CP_SIZE,
                                            ZIZHAN_VPU_CP_NONPIXEL_START, ZIZHAN_VPU_CP_NONPIXEL_SIZE,
                                            &c) == 0);
    assert(c.fn == 0x42000c08u && c.arginfo == 4u);
    assert(c.x2 == 0u && c.x3 == 0x25800000u && c.x4 == 0x01000000u && c.x5 == 0x24800000u);
    assert(c.x4 + c.x5 == c.x2 + c.x3 && c.x2 + c.x3 == ZIZHAN_VPU_IOVA_BASE);
    assert(zizhan_vpu_scm_mp_video_var_pack(0u, 0x25800000u, 0x01000000u, 0x24900000u, &c) != 0);
    assert(zizhan_vpu_scm_mp_video_var_pack(0x00100000u, 0x25700000u, 0u, 0x01000000u, &c) != 0);
    assert(zizhan_vpu_scm_mp_video_var_pack(0u, 0x25800000u, 0x01000800u, 0x24000000u, &c) != 0);
    assert(zizhan_vpu_scm_mp_video_var_pack(0u, 0u, 0u, 0x00100000u, &c) != 0);
    assert(zizhan_vpu_scm_mp_video_var_pack(0xfff00000u, 0x00200000u, 0xfff00000u, 0x00100000u, &c) != 0);
    assert(zizhan_vpu_scm_mp_video_var_pack(0u, 0x25800000u, 0x01000000u, 0x24800000u, NULL) != 0);

    /* Secure ARP IOVA window: exactly 204,800 B inside [0x01000000, 0x25800000). */
    assert(zizhan_vpu_sec_arp_iova_valid(0x01000000u, 204800u) == 1);
    assert(zizhan_vpu_sec_arp_iova_valid(0x25800000u - 204800u, 204800u) == 1);
    assert(zizhan_vpu_sec_arp_iova_valid(0x25800000u - 200704u, 204800u) == 0);
    assert(zizhan_vpu_sec_arp_iova_valid(0x00fff000u, 204800u) == 0);
    assert(zizhan_vpu_sec_arp_iova_valid(0x01000800u, 204800u) == 0);
    assert(zizhan_vpu_sec_arp_iova_valid(0x01000000u, 208896u) == 0);
    assert(zizhan_vpu_sec_arp_iova_valid(ZIZHAN_VPU_ENC_IOVA_BASE, 204800u) == 0);
    assert(ZIZHAN_VPU_SEC_ARP_BACKING_BYTES % 16384u == 0u &&
           ZIZHAN_VPU_SEC_ARP_BACKING_BYTES - 204800u < 16384u);

    /* MP_ASSIGN list layout, four calls of the lifecycle. */
    uint8_t *buf = (uint8_t *)calloc(1u, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES);
    assert(buf != NULL);
    const uint64_t buf_pa = 0x8a0000000ULL;
    const uint64_t tbl_pa = 0x8a0010000ULL;
    const uint64_t arp_pa = 0x8a0100000ULL;
    size_t used = 0u;

    /* (1) tables HLOS -> {HLOS RW, 0xb R} (arm_smmu_assign_table) */
    {
        const uint32_t src[1] = {ZIZHAN_VPU_VMID_HLOS};
        const ZizhanVpuVmPerm dst[2] = {{3u, 6u}, {0xbu, 4u}};
        memset(buf, 0xee, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES);
        assert(zizhan_vpu_scm_assign_pack(buf, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES, buf_pa, tbl_pa, 16384u,
                                          src, 1u, dst, 2u, &c, &used) == 0);
        assert(used == 0x400u + 56u);
        assert(c.fn == 0x42000c16u && c.arginfo == 0x1117u);
        assert(c.x2 == buf_pa + 64u && c.x3 == 16u && c.x4 == buf_pa && c.x5 == buf_pa + 0x400u);
        assert(zizhan_vpu_le32_get(buf) == 3u && zizhan_vpu_le32_get(buf + 4) == 0u);
        assert(sec_le64(buf + 64) == tbl_pa && sec_le64(buf + 72) == 16384u);
        assert(zizhan_vpu_le32_get(buf + 128) == 3u && zizhan_vpu_le32_get(buf + 132) == 6u);
        assert(sec_le64(buf + 136) == 0u && zizhan_vpu_le32_get(buf + 144) == 0u &&
               zizhan_vpu_le32_get(buf + 148) == 0u);
        assert(zizhan_vpu_le32_get(buf + 152) == 0xbu && zizhan_vpu_le32_get(buf + 156) == 4u);
        assert(sec_le64(buf + 0x400) == 4u && sec_le64(buf + 0x408) == buf_pa + 128u &&
               sec_le64(buf + 0x410) == 48u && sec_le64(buf + 0x418) == 0u);
        for (uint32_t i = 4u; i < 7u; ++i) {
            assert(sec_le64(buf + 0x400 + 8u * i) == 0u);
        }
        assert(buf[0x400 + 56] == 0xee); /* nothing written past the declared window */
    }
    /* (2) ARP HLOS -> {0xb RW} (qcom,secure-non-pixel heap) */
    {
        const uint32_t src[1] = {3u};
        const ZizhanVpuVmPerm dst[1] = {{0xbu, 6u}};
        assert(zizhan_vpu_scm_assign_pack(buf, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES, buf_pa, arp_pa,
                                          ZIZHAN_VPU_SEC_ARP_BACKING_BYTES, src, 1u, dst, 1u,
                                          &c, &used) == 0);
        assert(sec_le64(buf + 64) == arp_pa && sec_le64(buf + 72) == 212992u);
        assert(zizhan_vpu_le32_get(buf + 128) == 0xbu && zizhan_vpu_le32_get(buf + 132) == 6u);
        assert(sec_le64(buf + 0x400) == 4u && sec_le64(buf + 0x410) == 24u);
    }
    /* (3) ARP {0xb} -> HLOS RWX */
    {
        const uint32_t src[1] = {0xbu};
        const ZizhanVpuVmPerm dst[1] = {{3u, 7u}};
        assert(zizhan_vpu_scm_assign_pack(buf, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES, buf_pa, arp_pa,
                                          ZIZHAN_VPU_SEC_ARP_BACKING_BYTES, src, 1u, dst, 1u,
                                          &c, &used) == 0);
        assert(zizhan_vpu_le32_get(buf) == 0xbu);
        assert(zizhan_vpu_le32_get(buf + 128) == 3u && zizhan_vpu_le32_get(buf + 132) == 7u);
    }
    /* (4) tables {HLOS, 0xb} -> HLOS RWX (arm_smmu_unassign_table), 8 B src list still 64-aligned */
    {
        const uint32_t src[2] = {3u, 0xbu};
        const ZizhanVpuVmPerm dst[1] = {{3u, 7u}};
        assert(zizhan_vpu_scm_assign_pack(buf, ZIZHAN_VPU_SEC_SCM_ARGS_BYTES, buf_pa, tbl_pa, 16384u,
                                          src, 2u, dst, 1u, &c, &used) == 0);
        assert(zizhan_vpu_le32_get(buf) == 3u && zizhan_vpu_le32_get(buf + 4) == 0xbu);
        assert(c.x2 == buf_pa + 64u && sec_le64(buf + 0x400) == 8u);
    }
    /* Rejections */
    {
        const uint32_t src1[1] = {3u};
        const uint32_t bad_src[1] = {9u};
        const uint32_t dup_src[2] = {3u, 3u};
        const uint32_t three[3] = {3u, 0xbu, 9u};
        const ZizhanVpuVmPerm ok_dst[1] = {{0xbu, 6u}};
        const ZizhanVpuVmPerm zero_perm[1] = {{0xbu, 0u}};
        const ZizhanVpuVmPerm big_perm[1] = {{0xbu, 8u}};
        const ZizhanVpuVmPerm dup_dst[2] = {{0xbu, 6u}, {0xbu, 4u}};
        const ZizhanVpuVmPerm bad_dst[1] = {{0x1fu, 6u}};
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, bad_src, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, dup_src, 2u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, three, 3u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, src1, 1u, zero_perm, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, src1, 1u, big_perm, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, src1, 1u, dup_dst, 2u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, src1, 1u, bad_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa + 0x800u, 212992u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 204801u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa + 8u, arp_pa, 212992u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 0x420u, buf_pa, arp_pa, 212992u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, buf_pa, 16384u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, ZIZHAN_VPU_PA_LIMIT, 4096u, src1, 1u, ok_dst, 1u, &c, &used) != 0);
        assert(zizhan_vpu_scm_assign_pack(buf, 16384u, buf_pa, arp_pa, 212992u, src1, 1u, ok_dst, 1u, NULL, &used) != 0);
        assert(c.fn == 0u && used == 0u); /* failed packs leave a zero register image */
    }
    free(buf);
}

/* TZ model: per region, the set of VMIDs with access; MP_ASSIGN succeeds only when the source list equals
 * the current owner set exactly (the secure world's rule), then the owner set becomes the destination. */
enum { TZ_OP_ASSIGN_TBL_FWD = 1, TZ_OP_ASSIGN_ARP_FWD, TZ_OP_INSTALL, TZ_OP_REMOVE,
       TZ_OP_ARP_RECLAIM, TZ_OP_TBL_RECLAIM, TZ_OP_OTHER };
enum { TZ_FAIL_NONE = 0, TZ_FAIL_REJECT = 1, TZ_FAIL_APPLY_THEN_ERROR = 2 };

typedef struct {
    uint32_t owners[2];   /* bit v = VMID v has access */
    uint32_t perm_b[2];   /* VMID 0xb permissions */
    int smmu_live;        /* SID 0x2184 bank can walk tables / reach the ARP */
    int fail_op;          /* TZ_OP_* to fail (first occurrence) */
    int fail_mode;
    int failed_once;
    uint32_t ops[32];
    uint32_t nops;
} SecTzModel;

static uint32_t sec_bits(const uint32_t *v, uint32_t n) {
    uint32_t b = 0u;
    for (uint32_t i = 0u; i < n; ++i) {
        b |= 1u << v[i];
    }
    return b;
}

static int sec_model_assign(void *ctx, uint32_t region, const uint32_t *src, uint32_t nsrc,
                            const ZizhanVpuVmPerm *dst, uint32_t ndst, int64_t *x0) {
    SecTzModel *m = (SecTzModel *)ctx;
    assert(region <= ZIZHAN_VPU_SEC_REGION_DATA);
    const uint32_t sb = sec_bits(src, nsrc);
    uint32_t db = 0u;
    uint32_t pb = 0u;
    for (uint32_t i = 0u; i < ndst; ++i) {
        db |= 1u << dst[i].vmid;
        if (dst[i].vmid == ZIZHAN_VPU_VMID_CP_NON_PIXEL) {
            pb = dst[i].perm;
        }
    }
    uint32_t op = TZ_OP_OTHER;
    if (region == ZIZHAN_VPU_SEC_REGION_TABLES && sb == (1u << 3) && db == ((1u << 3) | (1u << 0xb))) {
        op = TZ_OP_ASSIGN_TBL_FWD;
        /* arm_smmu_assign_table: HLOS RW, secure VMID read-only */
        assert(dst[0].perm == 6u && pb == 4u);
    } else if (region == ZIZHAN_VPU_SEC_REGION_DATA && sb == (1u << 3) && db == (1u << 0xb)) {
        op = TZ_OP_ASSIGN_ARP_FWD;
        assert(pb == 6u);
        /* ARP may only leave HLOS once the tables that will map it are shared */
        assert(m->owners[0] == ((1u << 3) | (1u << 0xb)));
    } else if (region == ZIZHAN_VPU_SEC_REGION_DATA && sb == (1u << 0xb) && db == (1u << 3)) {
        op = TZ_OP_ARP_RECLAIM;
        assert(dst[0].perm == 7u);
        assert(!m->smmu_live); /* never while the secure bank can still reach it */
    } else if (region == ZIZHAN_VPU_SEC_REGION_TABLES && sb == ((1u << 3) | (1u << 0xb)) && db == (1u << 3)) {
        op = TZ_OP_TBL_RECLAIM;
        assert(dst[0].perm == 7u);
        assert(!m->smmu_live);
    }
    assert(op != TZ_OP_OTHER);
    assert(m->nops < 32u);
    m->ops[m->nops++] = op;
    const int inject = (!m->failed_once && m->fail_op == (int)op);
    if (inject) {
        m->failed_once = 1;
        if (m->fail_mode == TZ_FAIL_APPLY_THEN_ERROR && m->owners[region] == sb) {
            m->owners[region] = db;
            m->perm_b[region] = pb;
        }
        *x0 = -22;
        return -1;
    }
    if (m->owners[region] != sb) {
        *x0 = -1; /* TZ rejects: source list does not match the current owners */
        return -1;
    }
    m->owners[region] = db;
    m->perm_b[region] = pb;
    *x0 = 0;
    return 0;
}

static int sec_model_install(void *ctx) {
    SecTzModel *m = (SecTzModel *)ctx;
    assert(m->nops < 32u);
    m->ops[m->nops++] = TZ_OP_INSTALL;
    /* Only after tables {HLOS RW, 0xb R} and ARP {0xb RW} */
    assert(m->owners[0] == ((1u << 3) | (1u << 0xb)) && m->perm_b[0] == 4u);
    assert(m->owners[1] == (1u << 0xb) && m->perm_b[1] == 6u);
    m->smmu_live = 1; /* even a failing install may leave a partially written bank */
    if (!m->failed_once && m->fail_op == TZ_OP_INSTALL) {
        m->failed_once = 1;
        return -1;
    }
    return 0;
}

static int sec_model_remove(void *ctx) {
    SecTzModel *m = (SecTzModel *)ctx;
    assert(m->nops < 32u);
    m->ops[m->nops++] = TZ_OP_REMOVE;
    if (!m->failed_once && m->fail_op == TZ_OP_REMOVE) {
        m->failed_once = 1;
        return -1; /* bank stays live: tables must be retained */
    }
    m->smmu_live = 0;
    return 0;
}

static uint32_t sec_op_index(const SecTzModel *m, uint32_t op) {
    for (uint32_t i = 0u; i < m->nops; ++i) {
        if (m->ops[i] == op) {
            return i;
        }
    }
    return 0xffffffffu;
}

static void test_secure_arp_lifecycle_fault_matrix(void) {
    const int fail_ops[] = {0, TZ_OP_ASSIGN_TBL_FWD, TZ_OP_ASSIGN_ARP_FWD, TZ_OP_INSTALL,
                            TZ_OP_REMOVE, TZ_OP_ARP_RECLAIM, TZ_OP_TBL_RECLAIM};
    /* lifecycle: 0 never queued, 1 queued+CLOSE acked, 2 queued+no CLOSE+PAS shutdown ok,
     * 3 queued+no CLOSE+PAS shutdown failed (firmware may still own the ARP) */
    uint32_t scenarios = 0u;
    uint32_t full_returns = 0u;
    uint32_t quarantines = 0u;
    for (size_t fi = 0u; fi < sizeof(fail_ops) / sizeof(fail_ops[0]); ++fi) {
        for (int mode = TZ_FAIL_REJECT; mode <= TZ_FAIL_APPLY_THEN_ERROR; ++mode) {
            for (int life = 0; life < 4; ++life) {
                SecTzModel m;
                memset(&m, 0, sizeof(m));
                m.owners[0] = 1u << 3;
                m.owners[1] = 1u << 3;
                m.fail_op = fail_ops[fi];
                m.fail_mode = mode;
                ZizhanVpuSecArpOps ops;
                ops.ctx = &m;
                ops.assign = sec_model_assign;
                ops.smmu_install = sec_model_install;
                ops.smmu_remove = sec_model_remove;
                ops.trace = NULL;
                ZizhanVpuSecArp a;
                zizhan_vpu_sec_arp_init(&a);
                const int setup_rc = zizhan_vpu_sec_arp_setup(&a, &ops);
                if (setup_rc == ZIZHAN_VPU_SEC_OK) {
                    assert(zizhan_vpu_sec_arp_ready(&a) == 1);
                    assert(m.owners[0] == ((1u << 3) | (1u << 0xb)) && m.owners[1] == (1u << 0xb));
                    assert(m.smmu_live == 1);
                    assert(sec_op_index(&m, TZ_OP_INSTALL) > sec_op_index(&m, TZ_OP_ASSIGN_ARP_FWD));
                    assert(sec_op_index(&m, TZ_OP_ASSIGN_ARP_FWD) > sec_op_index(&m, TZ_OP_ASSIGN_TBL_FWD));
                    a.fw_booted = 1;
                    a.hfi_queued = (life != 0) ? 1 : 0;
                    a.close_acked = (life == 1) ? 1 : 0;
                    a.fw_shutdown_ok = (life == 2) ? 1 : 0;
                    (void)zizhan_vpu_sec_arp_teardown(&a, &ops);
                } else {
                    assert(zizhan_vpu_sec_arp_ready(&a) == 0);
                    assert(a.torn_down == 1);
                    if (life != 0) {
                        continue; /* lifecycle variants are irrelevant once setup failed */
                    }
                }
                ++scenarios;
                const uint32_t nops_after = m.nops;
                /* Idempotent: a second teardown issues no secure-world or SMMU operation */
                (void)zizhan_vpu_sec_arp_teardown(&a, &ops);
                assert(m.nops == nops_after);

                /* Core safety invariant: XNU only ever gets back pages TZ says HLOS alone owns */
                if (a.data_free_ok) {
                    assert(m.owners[1] == (1u << 3));
                }
                if (a.tables_free_ok) {
                    assert(m.owners[0] == (1u << 3) && !m.smmu_live);
                }
                assert(a.data_free_ok + a.data_quarantined == 1);
                assert(a.tables_free_ok + a.tables_quarantined == 1);
                /* Removal precedes every reclaim; data reclaim precedes tables reclaim */
                const uint32_t i_rm = sec_op_index(&m, TZ_OP_REMOVE);
                const uint32_t i_dr = sec_op_index(&m, TZ_OP_ARP_RECLAIM);
                const uint32_t i_tr = sec_op_index(&m, TZ_OP_TBL_RECLAIM);
                if (sec_op_index(&m, TZ_OP_INSTALL) != 0xffffffffu) {
                    assert(i_rm != 0xffffffffu);
                    assert(i_dr == 0xffffffffu || i_dr > i_rm);
                    assert(i_tr == 0xffffffffu || i_tr > i_rm);
                }
                if (i_dr != 0xffffffffu && i_tr != 0xffffffffu) {
                    assert(i_dr < i_tr);
                }
                if (setup_rc == ZIZHAN_VPU_SEC_OK && life == 3) {
                    /* Firmware may still DMA into the ARP: never reclaimed, pinned instead */
                    assert(i_dr == 0xffffffffu && a.data_quarantined == 1);
                }
                if (fail_ops[fi] == TZ_OP_REMOVE && setup_rc == ZIZHAN_VPU_SEC_OK) {
                    assert(a.smmu_stuck == 1 && a.tables_quarantined == 1 && a.data_quarantined == 1);
                    assert(i_dr == 0xffffffffu && i_tr == 0xffffffffu);
                }
                if (fail_ops[fi] == 0 && life != 3) {
                    /* Happy path: 100% back to HLOS 0x3 */
                    assert(a.data_free_ok == 1 && a.tables_free_ok == 1);
                    assert(m.owners[0] == (1u << 3) && m.owners[1] == (1u << 3));
                    assert(i_dr != 0xffffffffu && i_tr != 0xffffffffu);
                }
                if (a.data_free_ok && a.tables_free_ok) {
                    ++full_returns;
                } else {
                    ++quarantines;
                }
            }
        }
    }
    assert(scenarios >= 30u && full_returns > 0u && quarantines > 0u);

    /* Setup refuses a dirty/used state and missing ops */
    {
        SecTzModel m;
        memset(&m, 0, sizeof(m));
        m.owners[0] = m.owners[1] = 1u << 3;
        ZizhanVpuSecArpOps ops;
        ops.ctx = &m;
        ops.assign = sec_model_assign;
        ops.smmu_install = sec_model_install;
        ops.smmu_remove = sec_model_remove;
        ops.trace = NULL;
        ZizhanVpuSecArp a;
        zizhan_vpu_sec_arp_init(&a);
        a.hfi_queued = 1;
        assert(zizhan_vpu_sec_arp_setup(&a, &ops) == ZIZHAN_VPU_SEC_ERR_ARG && m.nops == 0u);
        zizhan_vpu_sec_arp_init(&a);
        ops.smmu_remove = NULL;
        assert(zizhan_vpu_sec_arp_setup(&a, &ops) == ZIZHAN_VPU_SEC_ERR_ARG && m.nops == 0u);
        assert(zizhan_vpu_sec_arp_teardown(&a, &ops) == ZIZHAN_VPU_SEC_ERR_ARG);
        assert(zizhan_vpu_sec_arp_ready(NULL) == 0);
    }
}

/* probe=5 end-to-end: without a live secure ARP the encoder never opens a session (zero HFI writes),
 * and Step 10 still powers everything off cleanly. */
static void test_e2e_probe5_refuses_without_secure_arp(void) {
    ZizhanVpuProbeState *st = (ZizhanVpuProbeState *)calloc(1u, sizeof(*st));
    assert(st != NULL);
    SimP5Hw *s = sim5_create(MOCK_P5_NORMAL_LOOPBACK);
    s->sec_arp_not_ready = 1;
    const int rc = run_full_probe5_sim(s, st);
    assert(rc == ZIZHAN_VPU_ERR_HFI_SESSION && st->probe_passed == 0);
    assert(s->enc_state.result_code == ZIZHAN_VPU_ENC_ERR_ARP_SECURE);
    assert(strcmp(zizhan_vpu_probe5_fail_reason(s->enc_state.result_code, 0),
                  "enc-arp-secure-not-ready") == 0);
    assert(s->enc_open == 0 && s->enc_close_seen == 0 && s->enc_arp_set == 0);
    assert(s->enc_state.arp_send_attempted == 0 && s->enc_state.arp_queued == 0);
    assert(s->enc_secure_prop_seen == 0);
    assert_step10_clean5(s, st);
    sim5_destroy(s);
    free(st);
}

int main(void) {
    test_encoder_buffer_calculators_and_layout();
    test_solid_nv12_and_annexb_validator();
    test_host_port_ordering_and_drain_guards();
    test_e2e_probe5_loopback_and_fault_matrix();
    test_secure_arp_scm_packers();
    test_secure_arp_lifecycle_fault_matrix();
    test_e2e_probe5_refuses_without_secure_arp();
    printf("PASS zizhan-vpu-encode (48 buffer formulas, 11-slice 4KiB guard layout + secure ARP, "
           "Annex-B validator, port/DRAIN guards, 3-pass encode+decode loopback & Step 10, "
           "MP_VIDEO_VAR/MP_ASSIGN packers, secure ARP ownership fault matrix)\n");
    return 0;
}
