/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 5 (VPU-ENC-A): Pure-C SM8475 Iris2 HFI Gen2 H.264 & HEVC (H.265) hardware video encode
 * plan, VPU2 buffer size calculator, guard-spaced IOVA layout builder, 128x128 NV12 synthetic
 * test-frame generator, Annex-B encoder output validator, and 8-step HFI encoder state machine
 * for opt-in zizhan_vpu_probe=5 (and shared foundation for Phase B ZizhanVpuService/VideoToolbox).
 *
 * Authoritative protocol & buffer size references (docs/research/2026-12-02-vpu-enc-design.md):
 *   - SM8475 vpu20_4v.mbn Xtensa firmware (venus_venc_c2_driver.c, venc_c2SetProperty/Start/QBuf/Drain/Stop)
 *   - Linux mainline drivers/media/platform/qcom/iris/{iris_hfi_gen2.c,iris_hfi_gen2_command.c,
 *     iris_hfi_gen2_defines.h,iris_vpu_buffer.c,iris_ctrls.c}
 *
 * Zero IOKit dependencies; shared by XNU kernel glue and host ASan/UBSan unit tests. */
#ifndef ZIZHAN_VPU_ENCODE_PLAN_H
#define ZIZHAN_VPU_ENCODE_PLAN_H

#include "ZizhanVpuDecodePlan.h"

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * 1. HFI Gen2 Encoder Codec IDs, Properties, Constants & Error Codes
 * ========================================================================= */

#define ZIZHAN_HFI_CODEC_ENCODE_AVC                 2u
#define ZIZHAN_HFI_CODEC_ENCODE_HEVC                4u
#ifndef ZIZHAN_HFI_BUFFER_ARP
#define ZIZHAN_HFI_BUFFER_ARP                       0x00000009u
#endif

#define ZIZHAN_HFI_PROP_RATE_CONTROL                0x0300012au
#define ZIZHAN_HFI_PROP_TOTAL_BITRATE               0x0300013bu
#define ZIZHAN_HFI_PROP_REQUEST_SYNC_FRAME          0x03000145u
#define ZIZHAN_HFI_PROP_MAX_GOP_FRAMES              0x03000146u
#define ZIZHAN_HFI_PROP_MAX_B_FRAMES                0x03000147u
#define ZIZHAN_HFI_PROP_SEQ_HEADER_MODE             0x03000149u
#define ZIZHAN_HFI_PROP_RAW_RESOLUTION              0x03000178u
#define ZIZHAN_HFI_PROP_TOTAL_PEAK_BITRATE          0x0300017cu

#define ZIZHAN_HFI_RC_VBR_CFR                       0u
#define ZIZHAN_HFI_RC_CBR_CFR                       1u

#define ZIZHAN_HFI_SEQ_HEADER_PREFIX_WITH_SYNC      4u
#define ZIZHAN_HFI_SYNC_FRAME_WITH_PREFIX_SEQ_HDR   2u

#define ZIZHAN_HFI_H264_PROFILE_BASELINE            0u
#define ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE    1u
#define ZIZHAN_HFI_H264_PROFILE_MAIN                2u
#define ZIZHAN_HFI_H264_LEVEL_2_0                   4u
#define ZIZHAN_HFI_H264_LEVEL_4_0                   11u
#define ZIZHAN_HFI_H264_LEVEL_4_2                   13u
#define ZIZHAN_HFI_H265_LEVEL_3_1                   3u
#define ZIZHAN_HFI_H265_LEVEL_4_1                   5u

#define ZIZHAN_VPU_ENC_SESSION_ID                   2u
#define ZIZHAN_VPU_ENC_IOVA_BASE                    0x28000000u
#define ZIZHAN_VPU_ENC_GUARD_BYTES                  4096u
#define ZIZHAN_VPU_ENC_ARP_SIZE                     204800u /* 200 KiB */
#define ZIZHAN_VPU_ENC_DPB_SLOTS                    4u
#define ZIZHAN_VPU_ENC_MAX_SLOTS                    16u
#define ZIZHAN_VPU_ENC_BS_SLOTS                     2u
#define ZIZHAN_VPU_ENC_MAX_BS_OUT                   65536u
#define ZIZHAN_VPU_ENC_PIPES                        4u

/* Extra Venus encoder / non-pixel APPS_SMMU StreamIDs from pong.dts apps_smmu qcom,actlr (L18635)
 * and qcom,vidc@aa00000 context banks (L20042-20076):
 *   - 0x2184 (mask 0x0400): secure_non_pixel_cb — HFI_BUFFER_ARP & VenusVencCCECopy (attr 0x40)
 *   - 0x2182 (mask 0x0400): VenusVencCCECopy non-pixel window (attr 0x00010020 @ 0x911e6)
 *   - 0x2181 (mask 0x0404): secure_bitstream_cb (covers 0x2181/0x2185, encoder window 0x11/0x51)
 *   - 0x2183 (mask 0x0400): secure_pixel_cb
 * Non-secure decode (VPU-05) only touches 0x2180 and 0x2187; leaving 0x2184/0x2182 unmapped under
 * APPS_SMMU sCR0=0x200406 (USFCFG=1, GFIE=1) triggers an immediate TZ global fault warm reset on
 * Frame 0 encoder DMA (E5). Mapped ONLY under zizhan_vpu_probe=5. */
#define ZIZHAN_VPU_SID_VENUS_SEC_BS                 0x2181u
#define ZIZHAN_VPU_SID_VENUS_ENC_CCE                0x2182u
#define ZIZHAN_VPU_SID_VENUS_SEC_PIX                0x2183u
#define ZIZHAN_VPU_SID_VENUS_SEC_NP                 0x2184u
#define ZIZHAN_VPU_SID_VENUS_SEC_BS_MASK            0x0404u
#define ZIZHAN_VPU_ENC_EXTRA_SID_COUNT              4u
#define ZIZHAN_VPU_ENC_SMMU_MAX_GROUPS              120u

#define ZIZHAN_VPU_ENC_OK                           0
#define ZIZHAN_VPU_ENC_ERR_ARG                     -1
#define ZIZHAN_VPU_ENC_ERR_LAYOUT                  -2
#define ZIZHAN_VPU_ENC_ERR_CMD_WRITE               -3
#define ZIZHAN_VPU_ENC_ERR_TIMEOUT                 -4
#define ZIZHAN_VPU_ENC_ERR_FW_ERROR                -5
#define ZIZHAN_VPU_ENC_ERR_BITSTREAM               -6
#define ZIZHAN_VPU_ENC_ERR_CLOSE                   -7

/* =========================================================================
 * 2. SM8475 VPU2 (Iris2) Exact Encoder Internal Buffer Calculators
 *    Matches Linux mainline iris_vpu_buffer.c (VPU2 / SM8450 / SM8475) and
 *    vpu20_4v.mbn VenusVencCodecSetBuffer (0xb8c46..0xb93da).
 * ========================================================================= */

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_lcu_size(uint32_t codec) {
    return (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) ? 32u : 16u;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_align_dim(uint32_t v, uint32_t codec) {
    return zizhan_vpu_align_u32(v, zizhan_vpu_enc_lcu_size(codec));
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_arp_size(void) {
    return ZIZHAN_VPU_ENC_ARP_SIZE;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_bitstream_size(uint32_t width, uint32_t height,
                                                         uint32_t rc_type) {
    const uint32_t aw = zizhan_vpu_align_u32(width, 16u);
    const uint32_t ah = zizhan_vpu_align_u32(height, 16u);
    uint32_t sz = (aw * ah * 3u) / 2u;
    if (rc_type == ZIZHAN_HFI_RC_CBR_CFR) {
        sz = (sz * 3u) / 4u;
    } else {
        sz = (sz * 2u) / 3u;
    }
    if (sz < 122880u) {
        sz = 122880u; /* >= 120 KiB minimum for 128x128 */
    }
    return zizhan_vpu_align_u32(sz, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_bin_size(uint32_t width, uint32_t height,
                                                   uint32_t stage, uint32_t pipes,
                                                   uint32_t rc_type) {
    const uint32_t bs = zizhan_vpu_enc_bitstream_size(width, height, rc_type);
    const uint32_t num_vpp = (pipes > 0u) ? pipes : ZIZHAN_VPU_ENC_PIPES;
    /* iris_vpu_buffer.c hfi_buffer_bin_enc: align(bs * 3 + 256K * pipes, 4096) */
    uint32_t sz = (stage == ZIZHAN_HFI_STAGE_2) ? (bs * 3u) : (bs * 2u);
    sz += 262144u * num_vpp;
    if (sz < 1278464u) {
        sz = 1278464u; /* VPU2 128x128 minimum */
    }
    return zizhan_vpu_align_u32(sz, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_comv_size(uint32_t width, uint32_t height,
                                                    uint32_t codec) {
    const uint32_t lcu = zizhan_vpu_enc_lcu_size(codec);
    const uint32_t w_lcu = zizhan_vpu_div_round_up_u32(width, lcu);
    const uint32_t h_lcu = zizhan_vpu_div_round_up_u32(height, lcu);
    const uint32_t num_lcu = w_lcu * h_lcu;
    /* HFI_MAX_COL_FRAME = 6; num_recon = 2 -> 8 slices, 16 B/LCU (AVC) or 32 B/LCU (HEVC) + hdr */
    const uint32_t per_lcu = (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) ? 32u : 16u;
    uint32_t sz = zizhan_vpu_align_u32(num_lcu * per_lcu * 8u + 4096u, 4096u);
    if (codec == ZIZHAN_HFI_CODEC_ENCODE_AVC && sz < 12288u) {
        sz = 12288u;
    } else if (sz < 8192u) {
        sz = 8192u;
    }
    return sz;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_non_comv_size(uint32_t width, uint32_t height,
                                                        uint32_t pipes, uint32_t codec) {
    const uint32_t lcu = zizhan_vpu_enc_lcu_size(codec);
    const uint32_t w_lcu = zizhan_vpu_div_round_up_u32(width, lcu);
    const uint32_t h_lcu = zizhan_vpu_div_round_up_u32(height, lcu);
    const uint32_t num_vpp = (pipes > 0u) ? pipes : ZIZHAN_VPU_ENC_PIPES;
    /* Covers BSE/VPP/MV non-collocated scratch; matches VPU2 >= 266 KiB @ 128x128, >= 543 KiB @ 1080p */
    uint32_t sz = (w_lcu * h_lcu * 32u) + (num_vpp * 65536u) + 8192u;
    if (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC) {
        sz += 256u;
    }
    return zizhan_vpu_align_u32(sz, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_line_size(uint32_t width, uint32_t height,
                                                    uint32_t pipes, uint32_t codec) {
    const uint32_t lcu = zizhan_vpu_enc_lcu_size(codec);
    const uint32_t w_lcu = zizhan_vpu_div_round_up_u32(width, lcu);
    const uint32_t num_vpp = (pipes > 0u) ? pipes : ZIZHAN_VPU_ENC_PIPES;
    const uint32_t vpss_lb = zizhan_vpu_vpss_lb_size(width, height);
    uint32_t sz = vpss_lb + (w_lcu * 1024u * num_vpp) + 262144u;
    return zizhan_vpu_align_u32(sz, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_dpb_frame_size(uint32_t width, uint32_t height) {
    /* Per-slot QC08C recon frame size matching msm_vidc_encoder_dpb_size_iris2 (0x30b4) */
    const uint32_t qc08c = zizhan_vpu_h264d_dpb_qc08c_size(width, height);
    return zizhan_vpu_align_u32(qc08c, 4096u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_dpb_scratch2_size(uint32_t width, uint32_t height) {
    return zizhan_vpu_enc_dpb_frame_size(width, height) * ZIZHAN_VPU_ENC_DPB_SLOTS;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_enc_raw_nv12_size(uint32_t width, uint32_t height) {
    return zizhan_vpu_h264d_raw_nv12_size(width, height);
}

/* =========================================================================
 * 2b. Pure-C APPS_SMMU Extra Encoder StreamID Slot Planner (Probe 5 Only)
 * ========================================================================= */

typedef struct {
    uint32_t slot[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT];
    uint32_t want_smr[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT];
    uint16_t sid[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT];
    uint16_t mask[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT];
    uint32_t already_active_mask;
    uint32_t planned_mask;
    uint32_t bind_count;
} ZizhanVpuEncSmrPlan;

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_plan_extra_smrs(uint32_t groups,
                                                      int exids,
                                                      uint32_t sid_mask_hw,
                                                      const uint32_t *smr_regs,
                                                      const uint32_t *s2cr_regs,
                                                      uint32_t reserved_slot_ns,
                                                      uint32_t reserved_slot_pix,
                                                      ZizhanVpuEncSmrPlan *out_plan) {
    static const uint16_t kExtraSids[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT] = {
        ZIZHAN_VPU_SID_VENUS_SEC_NP,
        ZIZHAN_VPU_SID_VENUS_ENC_CCE,
        ZIZHAN_VPU_SID_VENUS_SEC_BS,
        ZIZHAN_VPU_SID_VENUS_SEC_PIX,
    };
    static const uint16_t kExtraMasks[ZIZHAN_VPU_ENC_EXTRA_SID_COUNT] = {
        ZIZHAN_VPU_SID_MASK,
        ZIZHAN_VPU_SID_MASK,
        ZIZHAN_VPU_SID_VENUS_SEC_BS_MASK,
        ZIZHAN_VPU_SID_MASK,
    };
    if (!out_plan) {
        return;
    }
    zizhan_vpu_mem_zero_local(out_plan, sizeof(*out_plan));
    for (uint32_t k = 0u; k < ZIZHAN_VPU_ENC_EXTRA_SID_COUNT; ++k) {
        out_plan->slot[k] = 0xffffffffu;
        out_plan->sid[k] = kExtraSids[k];
        out_plan->mask[k] = kExtraMasks[k];
    }
    if (!smr_regs || !s2cr_regs || groups == 0u) {
        return;
    }
    if (groups > ZIZHAN_VPU_ENC_SMMU_MAX_GROUPS) {
        groups = ZIZHAN_VPU_ENC_SMMU_MAX_GROUPS;
    }
    const uint32_t valid_smr = (exids != 0) ? 0u : (1u << 31);
    const uint32_t valid_s2cr = (exids != 0) ? (1u << 10) : 0u;
    const uint32_t entry_mask_cap = (exids != 0) ? 0xffffu : 0x7fffu;

    for (uint32_t k = 0u; k < ZIZHAN_VPU_ENC_EXTRA_SID_COUNT; ++k) {
        const uint32_t target_sid = (uint32_t)kExtraSids[k];
        const uint32_t target_mask = (uint32_t)kExtraMasks[k];
        int covered = 0;
        for (uint32_t i = 0u; i < groups; ++i) {
            if (i == reserved_slot_ns || i == reserved_slot_pix) {
                continue;
            }
            const int active = (exids != 0)
                                   ? ((s2cr_regs[i] & valid_s2cr) != 0u)
                                   : ((smr_regs[i] & valid_smr) != 0u);
            if (!active) {
                continue;
            }
            const uint32_t entry_mask = (smr_regs[i] >> 16) & entry_mask_cap;
            const uint32_t combined_mask = entry_mask | target_mask;
            if (((smr_regs[i] ^ target_sid) & sid_mask_hw & ~combined_mask) == 0u) {
                covered = 1;
                break;
            }
        }
        if (covered) {
            out_plan->already_active_mask |= (1u << k);
            continue;
        }
        for (uint32_t rev = groups; rev > 0u; --rev) {
            const uint32_t i = rev - 1u;
            if (i == reserved_slot_ns || i == reserved_slot_pix) {
                continue;
            }
            int taken = 0;
            for (uint32_t prev = 0u; prev < k; ++prev) {
                if (out_plan->slot[prev] == i) {
                    taken = 1;
                    break;
                }
            }
            if (taken) {
                continue;
            }
            const int active = (exids != 0)
                                   ? ((s2cr_regs[i] & valid_s2cr) != 0u)
                                   : ((smr_regs[i] & valid_smr) != 0u);
            if (!active) {
                out_plan->slot[k] = i;
                out_plan->want_smr[k] = valid_smr | (target_mask << 16) | target_sid;
                out_plan->planned_mask |= (1u << k);
                ++out_plan->bind_count;
                break;
            }
        }
    }
}

/* =========================================================================
 * 3. Guard-Spaced Encode IOVA Layout (Disjoint From Decode & UC_REGION)
 * ========================================================================= */

typedef struct {
    uint32_t codec;
    uint32_t width;
    uint32_t height;
    uint32_t iova_base;
    uint32_t iova_end;
    uint32_t total_backing_bytes;
    uint32_t slot_count;
    ZizhanVpuDecodeSlice arp;
    ZizhanVpuDecodeSlice bin;
    ZizhanVpuDecodeSlice comv;
    ZizhanVpuDecodeSlice non_comv;
    ZizhanVpuDecodeSlice line;
    ZizhanVpuDecodeSlice dpb;
    ZizhanVpuDecodeSlice dpb_slots[ZIZHAN_VPU_ENC_DPB_SLOTS];
    ZizhanVpuDecodeSlice bitstream[ZIZHAN_VPU_ENC_BS_SLOTS];
    ZizhanVpuDecodeSlice raw;
    ZizhanVpuDecodeSlice slots[ZIZHAN_VPU_ENC_MAX_SLOTS];
} ZizhanVpuEncodeLayout;

ZIZHAN_VPU_INLINE ZizhanVpuDecodeSlice zizhan_vpu_enc_push_slice(ZizhanVpuEncodeLayout *ly,
                                                                 uint32_t *cur_iova,
                                                                 uint32_t *cur_back,
                                                                 uint32_t size) {
    ZizhanVpuDecodeSlice s;
    zizhan_vpu_mem_zero_local(&s, sizeof(s));
    const uint32_t aligned = zizhan_vpu_align_u32(size, 4096u);
    s.iova = *cur_iova;
    s.backing_offset = *cur_back;
    s.alloc_bytes = aligned;
    if (ly->slot_count < ZIZHAN_VPU_ENC_MAX_SLOTS) {
        ly->slots[ly->slot_count++] = s;
    }
    *cur_iova += aligned + ZIZHAN_VPU_ENC_GUARD_BYTES;
    *cur_back += aligned;
    return s;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_layout_init(ZizhanVpuEncodeLayout *ly,
                                                 uint32_t base_iova,
                                                 uint32_t codec,
                                                 uint32_t width,
                                                 uint32_t height) {
    if (!ly || (base_iova & 4095u) != 0u || base_iova == 0u ||
        (codec != ZIZHAN_HFI_CODEC_ENCODE_AVC && codec != ZIZHAN_HFI_CODEC_ENCODE_HEVC) ||
        width < 128u || height < 128u || width > 1920u || height > 1088u ||
        (width & 1u) != 0u || (height & 1u) != 0u) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(ly, sizeof(*ly));
    ly->codec = codec;
    ly->width = width;
    ly->height = height;
    ly->iova_base = base_iova;

    uint32_t cur_iova = base_iova;
    uint32_t cur_back = 0u;
    const uint32_t rc_type = ZIZHAN_HFI_RC_VBR_CFR;

    ly->arp = zizhan_vpu_enc_push_slice(ly, &cur_iova, &cur_back, zizhan_vpu_enc_arp_size());
    ly->bin = zizhan_vpu_enc_push_slice(
        ly, &cur_iova, &cur_back, zizhan_vpu_enc_bin_size(width, height, ZIZHAN_HFI_STAGE_2, ZIZHAN_VPU_ENC_PIPES, rc_type));
    ly->comv = zizhan_vpu_enc_push_slice(ly, &cur_iova, &cur_back, zizhan_vpu_enc_comv_size(width, height, codec));
    ly->non_comv = zizhan_vpu_enc_push_slice(
        ly, &cur_iova, &cur_back, zizhan_vpu_enc_non_comv_size(width, height, ZIZHAN_VPU_ENC_PIPES, codec));
    ly->line = zizhan_vpu_enc_push_slice(
        ly, &cur_iova, &cur_back, zizhan_vpu_enc_line_size(width, height, ZIZHAN_VPU_ENC_PIPES, codec));
    {
        const uint32_t dpb_one = zizhan_vpu_enc_dpb_frame_size(width, height);
        for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_DPB_SLOTS; ++i) {
            ly->dpb_slots[i] = zizhan_vpu_enc_push_slice(ly, &cur_iova, &cur_back, dpb_one);
        }
        ly->dpb = ly->dpb_slots[0];
    }
    const uint32_t bs_sz = zizhan_vpu_enc_bitstream_size(width, height, rc_type);
    for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_BS_SLOTS; ++i) {
        ly->bitstream[i] = zizhan_vpu_enc_push_slice(ly, &cur_iova, &cur_back, bs_sz);
    }
    ly->raw = zizhan_vpu_enc_push_slice(ly, &cur_iova, &cur_back, zizhan_vpu_enc_raw_nv12_size(width, height));

    ly->iova_end = cur_iova;
    ly->total_backing_bytes = cur_back;
    return ZIZHAN_VPU_ENC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_layout_valid(const ZizhanVpuEncodeLayout *ly,
                                                  uint32_t uc_iova, uint32_t uc_bytes,
                                                  uint32_t dec_iova_base, uint32_t dec_iova_end) {
    if (!ly || ly->slot_count == 0u || ly->slot_count > ZIZHAN_VPU_ENC_MAX_SLOTS ||
        ly->iova_end <= ly->iova_base || ly->iova_end >= 0xe0000000u) {
        return 0;
    }
    if (uc_bytes > 0u && ly->iova_base < uc_iova + uc_bytes && ly->iova_end > uc_iova) {
        return 0;
    }
    if (dec_iova_end > dec_iova_base &&
        ly->iova_base < dec_iova_end && ly->iova_end > dec_iova_base) {
        return 0;
    }
    uint32_t sum_back = 0u;
    for (uint32_t i = 0u; i < ly->slot_count; ++i) {
        const ZizhanVpuDecodeSlice *s = &ly->slots[i];
        if ((s->iova & 4095u) != 0u || (s->alloc_bytes & 4095u) != 0u || s->alloc_bytes == 0u) {
            return 0;
        }
        if (s->backing_offset != sum_back) {
            return 0;
        }
        sum_back += s->alloc_bytes;
        if (i > 0u) {
            const ZizhanVpuDecodeSlice *prev = &ly->slots[i - 1u];
            if (s->iova < prev->iova + prev->alloc_bytes + ZIZHAN_VPU_ENC_GUARD_BYTES) {
                return 0;
            }
        }
    }
    return (sum_back == ly->total_backing_bytes) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_build_iova_spans(const ZizhanVpuEncodeLayout *ly,
                                                      const ZizhanVpuPhysRange *backing_pages,
                                                      uint32_t backing_page_count,
                                                      ZizhanVpuIovaPhysSpan *out_spans,
                                                      uint32_t max_out_spans,
                                                      uint32_t *out_count) {
    if (!ly || !backing_pages || !out_spans || !out_count) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    *out_count = 0u;
    uint32_t pg_idx = 0u;
    uint32_t pg_off = 0u;
    uint32_t n = 0u;
    for (uint32_t s = 0u; s < ly->slot_count; ++s) {
        uint32_t rem = ly->slots[s].alloc_bytes;
        uint32_t dst_iova = ly->slots[s].iova;
        while (rem > 0u) {
            if (pg_idx >= backing_page_count || n >= max_out_spans ||
                backing_pages[pg_idx].bytes <= (uint64_t)pg_off) {
                return ZIZHAN_VPU_ENC_ERR_LAYOUT;
            }
            const uint64_t avail64 = backing_pages[pg_idx].bytes - (uint64_t)pg_off;
            const uint32_t take = (avail64 < (uint64_t)rem) ? (uint32_t)avail64 : rem;
            out_spans[n].iova = dst_iova;
            out_spans[n].pa = backing_pages[pg_idx].pa + (uint64_t)pg_off;
            out_spans[n].bytes = take;
            ++n;
            dst_iova += take;
            rem -= take;
            pg_off += take;
            if (pg_off >= backing_pages[pg_idx].bytes) {
                ++pg_idx;
                pg_off = 0u;
            }
        }
    }
    *out_count = n;
    return ZIZHAN_VPU_ENC_OK;
}

/* =========================================================================
 * 4. Synthetic Solid NV12 Generator & Annex-B Encoder Output Validator
 * ========================================================================= */

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_fill_nv12_solid(volatile uint8_t *raw_va,
                                                      uint32_t width, uint32_t height,
                                                      uint8_t y_val, uint8_t u_val, uint8_t v_val) {
    if (!raw_va || width == 0u || height == 0u) {
        return;
    }
    const uint32_t y_stride = zizhan_vpu_align_u32(width, 128u);
    const uint32_t y_scan = zizhan_vpu_align_u32(height, 32u);
    const uint32_t y_bytes = y_stride * y_scan;
    const uint32_t uv_scan = zizhan_vpu_align_u32((height + 1u) / 2u, 16u);
    for (uint32_t i = 0u; i < y_bytes; ++i) {
        raw_va[i] = y_val;
    }
    for (uint32_t r = 0u; r < uv_scan; ++r) {
        volatile uint8_t *row = raw_va + y_bytes + (size_t)r * y_stride;
        for (uint32_t x = 0u; x + 1u < y_stride; x += 2u) {
            row[x] = u_val;
            row[x + 1u] = v_val;
        }
    }
}

/* Pure-C Annex-B H.264 encoder output validator: verifies non-empty SPS(7), PPS(8) and IDR(5)
 * with canonical 3-byte or 4-byte start codes and clean forbidden_zero_bit. */
ZIZHAN_VPU_INLINE int zizhan_vpu_h264_enc_bitstream_valid(const uint8_t *bs, size_t len) {
    if (!bs || len < 24u || len > ZIZHAN_VPU_ENC_MAX_BS_OUT) {
        return 0;
    }
    uint32_t seen_mask = 0u;
    size_t i = 0u;
    while (i + 3u < len) {
        size_t sc_len = 0u;
        if (i + 4u < len && bs[i] == 0x00u && bs[i + 1u] == 0x00u &&
            bs[i + 2u] == 0x00u && bs[i + 3u] == 0x01u) {
            sc_len = 4u;
        } else if (bs[i] == 0x00u && bs[i + 1u] == 0x00u && bs[i + 2u] == 0x01u) {
            sc_len = 3u;
        } else {
            ++i;
            continue;
        }
        const size_t hdr_pos = i + sc_len;
        if (hdr_pos >= len) {
            return 0;
        }
        const uint8_t nal_hdr = bs[hdr_pos];
        if ((nal_hdr & 0x80u) != 0u) {
            return 0;
        }
        const uint8_t nal_type = (uint8_t)(nal_hdr & 0x1fu);
        size_t next = hdr_pos + 1u;
        while (next + 2u < len) {
            if (bs[next] == 0x00u && bs[next + 1u] == 0x00u &&
                (bs[next + 2u] == 0x01u ||
                 (next + 3u < len && bs[next + 2u] == 0x00u && bs[next + 3u] == 0x01u))) {
                break;
            }
            ++next;
        }
        const size_t nal_end = (next + 2u < len) ? next : len;
        const size_t rbsp_bytes = nal_end - (hdr_pos + 1u);
        if (rbsp_bytes == 0u) {
            return 0;
        }
        if (nal_type == 7u && rbsp_bytes >= 4u) {
            seen_mask |= 1u;
        } else if (nal_type == 8u && rbsp_bytes >= 2u) {
            seen_mask |= 2u;
        } else if (nal_type == 5u && rbsp_bytes >= 4u) {
            seen_mask |= 4u;
        }
        i = nal_end;
    }
    return (seen_mask == 7u) ? 1 : 0;
}

/* =========================================================================
 * 5. Bounded 8-Step HFI Gen2 Encoder Session State Machine (Probe 5)
 * ========================================================================= */

typedef void (*ZizhanVpuCacheOpFn)(void *ctx, volatile void *va, size_t bytes);
typedef void (*ZizhanVpuEncStepCb)(void *ctx, const char *step, uint32_t detail);

typedef struct {
    const ZizhanVpuEncodeLayout *layout;
    volatile uint8_t *enc_backing_va;
    uint32_t enc_backing_bytes;
    uint32_t codec;
    uint32_t width;
    uint32_t height;
    uint32_t bitrate_bps;
    uint32_t fps;
    uint8_t solid_y;
    uint8_t solid_u;
    uint8_t solid_v;
    uint32_t frame_poll_limit;
    uint32_t close_poll_limit;
    ZizhanVpuMmioOps vidc_io;
    void (*poll_pause_us)(void *context, uint32_t us);
    void *pause_context;
    ZizhanVpuCacheOpFn cache_clean_cb;
    ZizhanVpuCacheOpFn cache_inv_cb;
    void *cache_context;
    ZizhanVpuEncStepCb step_cb;
    void *step_context;
    uint8_t *out_bitstream;
    uint32_t out_bitstream_cap;
} ZizhanVpuEncodeRequest;

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_emit_step(const ZizhanVpuEncodeRequest *req,
                                                const char *step, uint32_t detail) {
    if (req && req->step_cb && step) {
        req->step_cb(req->step_context, step, detail);
    }
}

typedef struct {
    int result_code;
    uint32_t fail_stage;
    uint32_t first_error_code;
    uint32_t first_error_pkt_type;
    uint32_t rx_pkt_count;
    uint32_t bs_bytes;
    uint32_t pic_type;
    int ebd_received;
    int fbd_received;
    int drain_done;
    int session_closed;
} ZizhanVpuEncodeState;

ZIZHAN_VPU_INLINE void zizhan_vpu_enc_ring_doorbell(const ZizhanVpuEncodeRequest *req) {
    if (req && req->vidc_io.write32) {
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_enc_poll_once(const ZizhanVpuEncodeRequest *req,
                                               volatile uint8_t *uc_va,
                                               ZizhanVpuDecodeState *wire,
                                               ZizhanVpuEncodeState *est,
                                               int *out_open_ack,
                                               int *out_start_bs_ack,
                                               int *out_start_raw_ack,
                                               int *out_stop_raw_ack,
                                               int *out_stop_bs_ack,
                                               int *out_close_ack,
                                               uint32_t *out_fbd_off,
                                               uint32_t *out_fbd_len) {
    if (req && req->vidc_io.write32) {
        req->vidc_io.write32(req->vidc_io.context, ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR, 1u);
    }
    const int qrc = zizhan_vpu_queue_read(uc_va, ZIZHAN_IRIS_MSG_Q, wire->msg_buf, sizeof(wire->msg_buf));
    if (qrc == 0) {
        return 0; /* no message */
    }
    if (qrc < 0 || qrc < 32) {
        if (est->first_error_code == 0u) {
            est->first_error_code = 0xdead0001u;
        }
        return -1;
    }
    const uint32_t msg_len = (uint32_t)qrc;
    if (!zizhan_vpu_hfi_session_msg_valid(wire->msg_buf, msg_len)) {
        if (est->first_error_code == 0u) {
            est->first_error_code = 0xdead0002u;
        }
        return -1;
    }
    const uint32_t msg_size = zizhan_vpu_le32_get(wire->msg_buf + 0u);
    const uint32_t msg_sid = zizhan_vpu_le32_get(wire->msg_buf + 4u);
    if (msg_size < 32u || msg_size > msg_len || msg_sid != ZIZHAN_VPU_ENC_SESSION_ID) {
        return 1; /* ignore non-matching session message */
    }
    uint32_t off = 32u;
    uint32_t latched_pic_type = 0u;
    while (off + 32u <= msg_size) {
        const uint32_t p_size = zizhan_vpu_le32_get(wire->msg_buf + off + 0u);
        const uint32_t p_type = zizhan_vpu_le32_get(wire->msg_buf + off + 4u);
        const uint32_t p_flags = zizhan_vpu_le32_get(wire->msg_buf + off + 8u);
        const uint32_t p_pinfo = zizhan_vpu_le32_get(wire->msg_buf + off + 12u);
        const uint32_t p_port = zizhan_vpu_le32_get(wire->msg_buf + off + 16u);
        if (p_size < 32u || off + p_size > msg_size) {
            break;
        }
        ++est->rx_pkt_count;
        const uint8_t *pl = wire->msg_buf + off + 32u;
        const uint32_t pl_len = p_size - 32u;

        if ((p_type >= ZIZHAN_HFI_SESSION_ERROR_BEGIN && p_type <= ZIZHAN_HFI_SESSION_ERROR_END) ||
            p_type == ZIZHAN_HFI_SYS_ERROR_FATAL ||
            (p_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u) {
            if (est->first_error_code == 0u) {
                est->first_error_code = p_type;
                est->first_error_pkt_type = p_type;
            }
            return -1;
        }
        if (p_type == ZIZHAN_HFI_CMD_OPEN && out_open_ack) {
            *out_open_ack = 1;
        } else if (p_type == ZIZHAN_HFI_CMD_START) {
            if (p_port == ZIZHAN_HFI_PORT_BITSTREAM && out_start_bs_ack) {
                *out_start_bs_ack = 1;
            } else if (p_port == ZIZHAN_HFI_PORT_RAW && out_start_raw_ack) {
                *out_start_raw_ack = 1;
            }
        } else if (p_type == ZIZHAN_HFI_CMD_STOP) {
            if (p_port == ZIZHAN_HFI_PORT_RAW && out_stop_raw_ack) {
                *out_stop_raw_ack = 1;
            } else if (p_port == ZIZHAN_HFI_PORT_BITSTREAM && out_stop_bs_ack) {
                *out_stop_bs_ack = 1;
            }
        } else if (p_type == ZIZHAN_HFI_CMD_CLOSE && out_close_ack) {
            *out_close_ack = 1;
            est->session_closed = 1;
        } else if (p_type == ZIZHAN_HFI_CMD_DRAIN || p_type == ZIZHAN_HFI_INFO_FLAG_DRAIN_LAST) {
            est->drain_done = 1;
        } else if (p_type == ZIZHAN_HFI_PROP_PICTURE_TYPE && pl_len >= 4u) {
            latched_pic_type = zizhan_vpu_le32_get(pl);
            if (latched_pic_type != 0u) {
                est->pic_type = latched_pic_type;
            }
        } else if (p_type == ZIZHAN_HFI_CMD_BUFFER &&
                   p_pinfo == ZIZHAN_HFI_PAYLOAD_STRUCTURE && pl_len >= 64u) {
            struct zizhan_hfi_buffer b;
            zizhan_vpu_hfi_decode_buffer(pl, &b);
            if (b.type == ZIZHAN_HFI_BUFFER_RAW) {
                est->ebd_received = 1;
            } else if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM) {
                if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) != 0u) {
                    est->drain_done = 1;
                }
                if (b.data_size > 0u && !est->fbd_received) {
                    est->fbd_received = 1;
                    est->bs_bytes = b.data_size;
                    if (out_fbd_off) {
                        *out_fbd_off = b.data_offset;
                    }
                    if (out_fbd_len) {
                        *out_fbd_len = b.data_size;
                    }
                }
            }
        }
        off += p_size;
    }
    return 1;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_encode_probe5_run(const ZizhanVpuEncodeRequest *req,
                                                   volatile uint8_t *uc_va,
                                                   uint32_t *io_hdr_id,
                                                   uint32_t *io_pkt_id,
                                                   ZizhanVpuDecodeState *wire_scratch,
                                                   ZizhanVpuEncodeState *est) {
    if (!req || !req->layout || !req->enc_backing_va || !uc_va || !io_hdr_id || !io_pkt_id ||
        !wire_scratch || !est) {
        return ZIZHAN_VPU_ENC_ERR_ARG;
    }
    zizhan_vpu_mem_zero_local(est, sizeof(*est));
    zizhan_vpu_mem_zero_local(wire_scratch, sizeof(*wire_scratch));
    wire_scratch->session_id = ZIZHAN_VPU_ENC_SESSION_ID;

    const ZizhanVpuEncodeLayout *ly = req->layout;
    const uint32_t w = req->width ? req->width : ly->width;
    const uint32_t h = req->height ? req->height : ly->height;
    const uint32_t codec = req->codec ? req->codec : ly->codec;
    const uint32_t aw = zizhan_vpu_enc_align_dim(w, codec);
    const uint32_t ah = zizhan_vpu_enc_align_dim(h, codec);
    const uint32_t fps = req->fps ? req->fps : 30u;
    const uint32_t bitrate = req->bitrate_bps ? req->bitrate_bps : 500000u;
    const uint32_t y_stride = zizhan_vpu_align_u32(w, 128u);
    const uint32_t y_scan = zizhan_vpu_align_u32(h, 32u);
    const uint32_t poll_lim = req->frame_poll_limit ? req->frame_poll_limit : 200u;
    const uint32_t close_lim = req->close_poll_limit ? req->close_poll_limit : 100u;

    int open_ack = 0, start_bs_ack = 0, start_raw_ack = 0;
    int stop_raw_ack = 0, stop_bs_ack = 0, close_ack = 0;
    uint32_t fbd_off = 0u, fbd_len = 0u;
    int opened = 0, bs_started = 0, raw_started = 0, arp_queued = 0;
    int rc = ZIZHAN_VPU_ENC_OK;

    /* Zero all encoder internal/bitstream/raw WC buffers safely (never non-volatile memset on WC),
     * then fill synthetic solid NV12 input frame. */
    zizhan_vpu_enc_emit_step(req, "E0_zero_enter", ly->total_backing_bytes);
    zizhan_vpu_wc_zero(req->enc_backing_va, ly->total_backing_bytes);
    volatile uint8_t *raw_va = req->enc_backing_va + ly->raw.backing_offset;
    zizhan_vpu_enc_fill_nv12_solid(raw_va, w, h, req->solid_y, req->solid_u, req->solid_v);
    if (req->cache_clean_cb) {
        req->cache_clean_cb(req->cache_context, raw_va, ly->raw.alloc_bytes);
    }
    zizhan_vpu_enc_emit_step(req, "E0_zero_done", ly->raw.iova);

    /* Step E1: HFI_CMD_OPEN + PORT_NONE properties */
    est->fail_stage = 1u;
    zizhan_vpu_enc_emit_step(req, "E1_open_send", ZIZHAN_VPU_ENC_SESSION_ID);
    if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, 0u, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_CMD_OPEN,
                                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
                                ZIZHAN_VPU_ENC_SESSION_ID) != ZIZHAN_VPU_DEC_OK) {
        rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
        goto cleanup;
    }
    zizhan_vpu_enc_ring_doorbell(req);
    for (uint32_t p = 0u; p < poll_lim && !open_ack; ++p) {
        const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                &open_ack, &start_bs_ack, &start_raw_ack,
                                                &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                &fbd_off, &fbd_len);
        if (pr < 0) {
            rc = ZIZHAN_VPU_ENC_ERR_FW_ERROR;
            goto cleanup;
        }
        if (pr == 0 && req->poll_pause_us) {
            req->poll_pause_us(req->pause_context, 2000u);
        }
    }
    if (!open_ack) {
        rc = ZIZHAN_VPU_ENC_ERR_TIMEOUT;
        goto cleanup;
    }
    opened = 1;
    zizhan_vpu_enc_emit_step(req, "E1_open_ack", est->rx_pkt_count);

    /* PORT_NONE: CODEC, STAGE, PIPE */
    if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_CODEC, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_NONE, codec) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_STAGE_2) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_ENC_PIPES) != ZIZHAN_VPU_DEC_OK) {
        rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
        goto cleanup;
    }

    /* Step E2: PORT_RAW properties + ARP internal buffer */
    est->fail_stage = 2u;
    if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_COLOR_FORMAT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW,
                                ZIZHAN_HFI_COLOR_FMT_NV12) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_RAW_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW,
                                (w << 16) | h) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32x2(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                  ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                                  ZIZHAN_HFI_PORT_RAW, 0u, ((aw - w) << 16) | (ah - h)) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32x2(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                  ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                                  ZIZHAN_HFI_PORT_RAW,
                                  (y_stride << 16) | y_scan,
                                  (y_stride << 16) | (y_scan / 2u)) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW,
                                ZIZHAN_HFI_DEFAULT_COLOR_INFO) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW,
                                ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT) != ZIZHAN_VPU_DEC_OK ||
        zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                   ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP, 0u,
                                   ly->arp.iova, ly->arp.alloc_bytes, 0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK) {
        rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
        goto cleanup;
    }
    arp_queued = 1;
    zizhan_vpu_enc_emit_step(req, "E2_raw_arp_queued", ly->arp.iova);

    /* Step E3: PORT_BITSTREAM properties + internal buffers (BIN, COMV, NON_COMV, LINE, DPB) */
    est->fail_stage = 3u;
    {
        const uint32_t prof = (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
                                  ? ZIZHAN_HFI_H265_PROFILE_MAIN
                                  : ZIZHAN_HFI_H264_PROFILE_CONSTRAINED_BASE;
        const uint32_t lvl = (codec == ZIZHAN_HFI_CODEC_ENCODE_HEVC)
                                 ? ZIZHAN_HFI_H265_LEVEL_3_1
                                 : ZIZHAN_HFI_H264_LEVEL_2_0;
        if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_BITSTREAM,
                                    (aw << 16) | ah) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32x2(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                      ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                                      ZIZHAN_HFI_PORT_BITSTREAM, 0u, ((aw - w) << 16) | (ah - h)) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_FRAME_RATE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_Q16, ZIZHAN_HFI_PORT_BITSTREAM,
                                    fps << 16) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, prof) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, lvl) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_SEQ_HEADER_MODE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM,
                                    ZIZHAN_HFI_SEQ_HEADER_PREFIX_WITH_SYNC) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_RATE_CONTROL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM,
                                    ZIZHAN_HFI_RC_VBR_CFR) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_TOTAL_BITRATE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, bitrate) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_MAX_GOP_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, fps) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_MAX_B_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, 0u) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                    ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM,
                                    ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT) != ZIZHAN_VPU_DEC_OK) {
            rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            goto cleanup;
        }
        if (codec == ZIZHAN_HFI_CODEC_ENCODE_AVC) {
            if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                        ZIZHAN_HFI_PROP_CABAC_SESSION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, 0u) != ZIZHAN_VPU_DEC_OK) {
                rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
                goto cleanup;
            }
        } else {
            if (zizhan_vpu_dec_send_u32(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                        ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
                                        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM,
                                        ZIZHAN_HFI_H265_TIER_MAIN) != ZIZHAN_VPU_DEC_OK) {
                rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
                goto cleanup;
            }
        }
        if (zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                       ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BIN, 0u,
                                       ly->bin.iova, ly->bin.alloc_bytes, 0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                       ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_COMV, 0u,
                                       ly->comv.iova, ly->comv.alloc_bytes, 0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                       ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_NON_COMV, 0u,
                                       ly->non_comv.iova, ly->non_comv.alloc_bytes, 0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                       ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_LINE, 0u,
                                       ly->line.iova, ly->line.alloc_bytes, 0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK) {
            rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            goto cleanup;
        }
        for (uint32_t d = 0u; d < ZIZHAN_VPU_ENC_DPB_SLOTS; ++d) {
            if (zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                           ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_DPB, d,
                                           ly->dpb_slots[d].iova, ly->dpb_slots[d].alloc_bytes,
                                           0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK) {
                rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
                goto cleanup;
            }
        }
        zizhan_vpu_enc_emit_step(req, "E3_bs_bufs_queued", ly->dpb_slots[0].iova);
    }

    /* Step E4: Subscribe PICTURE_TYPE + START(BITSTREAM) + START(RAW) */
    est->fail_stage = 4u;
    {
        const uint32_t sub_props[1] = { ZIZHAN_HFI_PROP_PICTURE_TYPE };
        if (zizhan_vpu_dec_subscribe_u32_list(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                              ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PROPERTY,
                                              sub_props, 1u) != ZIZHAN_VPU_DEC_OK ||
            zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_CMD_START,
                                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM,
                                    NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
            rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            goto cleanup;
        }
        zizhan_vpu_enc_emit_step(req, "E4_start_bs_ring", 0u);
        zizhan_vpu_enc_ring_doorbell(req);
        for (uint32_t p = 0u; p < poll_lim && !start_bs_ack; ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr < 0) {
                rc = ZIZHAN_VPU_ENC_ERR_FW_ERROR;
                goto cleanup;
            }
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
        if (!start_bs_ack) {
            rc = ZIZHAN_VPU_ENC_ERR_TIMEOUT;
            goto cleanup;
        }
        bs_started = 1;
        zizhan_vpu_enc_emit_step(req, "E4_start_bs_ack", est->rx_pkt_count);

        if (zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                    ZIZHAN_HFI_CMD_START,
                                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW,
                                    NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
            rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            goto cleanup;
        }
        zizhan_vpu_enc_ring_doorbell(req);
        for (uint32_t p = 0u; p < poll_lim && !start_raw_ack; ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr < 0) {
                rc = ZIZHAN_VPU_ENC_ERR_FW_ERROR;
                goto cleanup;
            }
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
        if (!start_raw_ack) {
            rc = ZIZHAN_VPU_ENC_ERR_TIMEOUT;
            goto cleanup;
        }
        raw_started = 1;
        zizhan_vpu_enc_emit_step(req, "E4_start_raw_ack", est->rx_pkt_count);
    }

    /* Step E5 + E6: Queue output BITSTREAM slots, then queue 1 NV12 RAW input frame */
    est->fail_stage = 5u;
    for (uint32_t i = 0u; i < ZIZHAN_VPU_ENC_BS_SLOTS; ++i) {
        if (zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                       ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BITSTREAM, i,
                                       ly->bitstream[i].iova, ly->bitstream[i].alloc_bytes,
                                       0u, 0u, 0ull, 0) != ZIZHAN_VPU_DEC_OK) {
            rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
            goto cleanup;
        }
    }
    if (zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                   ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_RAW, 0u,
                                   ly->raw.iova, ly->raw.alloc_bytes,
                                   0u, ly->raw.alloc_bytes, 33333ull, 0) != ZIZHAN_VPU_DEC_OK) {
        rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
        goto cleanup;
    }
    zizhan_vpu_enc_emit_step(req, "E5_queue_raw_ring", ly->raw.iova);
    zizhan_vpu_enc_ring_doorbell(req);

    /* Phase 1 poll: let Frame 0 IDR encode complete (EBD + FBD) without slamming HFI_CMD_DRAIN
     * into CMD_Q concurrently with venc_c2QBuf / Frame 0 DMA startup. */
    {
        const uint32_t pre_drain_lim = (poll_lim > 4u) ? (poll_lim / 2u) : poll_lim;
        for (uint32_t p = 0u; p < pre_drain_lim && (!est->fbd_received || !est->ebd_received); ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr < 0) {
                rc = ZIZHAN_VPU_ENC_ERR_FW_ERROR;
                goto cleanup;
            }
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
    }

    /* Step E6/E7: Issue DRAIN on PORT_RAW (required by venc_c2Drain) after Frame 0 or pre-drain
     * window and wait for EBD + FBD + drain completion. */
    est->fail_stage = 6u;
    if (zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                ZIZHAN_HFI_CMD_DRAIN,
                                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW,
                                NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
        rc = ZIZHAN_VPU_ENC_ERR_CMD_WRITE;
        goto cleanup;
    }
    zizhan_vpu_enc_emit_step(req, "E6_drain_ring", (uint32_t)est->fbd_received);
    zizhan_vpu_enc_ring_doorbell(req);

    for (uint32_t p = 0u;
         p < poll_lim && (!est->fbd_received || !est->ebd_received || !est->drain_done);
         ++p) {
        const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                &open_ack, &start_bs_ack, &start_raw_ack,
                                                &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                &fbd_off, &fbd_len);
        if (pr < 0) {
            rc = ZIZHAN_VPU_ENC_ERR_FW_ERROR;
            goto cleanup;
        }
        if (pr == 0 && req->poll_pause_us) {
            req->poll_pause_us(req->pause_context, 2000u);
        }
    }
    if (!est->fbd_received || fbd_len < 24u ||
        fbd_off + fbd_len > ly->bitstream[0].alloc_bytes ||
        fbd_len > ZIZHAN_VPU_ENC_MAX_BS_OUT) {
        rc = est->fbd_received ? ZIZHAN_VPU_ENC_ERR_BITSTREAM : ZIZHAN_VPU_ENC_ERR_TIMEOUT;
        goto cleanup;
    }

    /* Invalidate output bitstream cache lines before CPU reads hardware-encoded Annex-B bytes */
    {
        volatile uint8_t *bs_va = req->enc_backing_va + ly->bitstream[0].backing_offset + fbd_off;
        if (req->cache_inv_cb) {
            req->cache_inv_cb(req->cache_context, bs_va, zizhan_vpu_align_u32(fbd_len, 64u));
        }
        if (req->out_bitstream && req->out_bitstream_cap >= fbd_len) {
            for (uint32_t i = 0u; i < fbd_len; ++i) {
                req->out_bitstream[i] = bs_va[i];
            }
            if (codec == ZIZHAN_HFI_CODEC_ENCODE_AVC &&
                !zizhan_vpu_h264_enc_bitstream_valid(req->out_bitstream, fbd_len)) {
                est->fail_stage = 7u;
                rc = ZIZHAN_VPU_ENC_ERR_BITSTREAM;
                goto cleanup;
            }
        }
    }

cleanup:
    /* Step E8: Ordered STOP(RAW) -> STOP(BITSTREAM) -> RELEASE(ARP) -> CLOSE(session) */
    if (raw_started) {
        (void)zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                      ZIZHAN_HFI_CMD_STOP,
                                      ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                      ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        zizhan_vpu_enc_ring_doorbell(req);
        for (uint32_t p = 0u; p < close_lim && !stop_raw_ack; ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
    }
    if (bs_started) {
        (void)zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                      ZIZHAN_HFI_CMD_STOP,
                                      ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                      ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
        zizhan_vpu_enc_ring_doorbell(req);
        for (uint32_t p = 0u; p < close_lim && !stop_bs_ack; ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
    }
    if (arp_queued) {
        (void)zizhan_vpu_dec_send_buffer(uc_va, wire_scratch, io_hdr_id, io_pkt_id,
                                         ZIZHAN_HFI_PORT_NONE, ZIZHAN_HFI_BUFFER_ARP, 0u,
                                         ly->arp.iova, ly->arp.alloc_bytes, 0u, 0u, 0ull, 1);
        zizhan_vpu_enc_ring_doorbell(req);
    }
    if (opened) {
        (void)zizhan_vpu_dec_send_pkt(uc_va, wire_scratch, ZIZHAN_VPU_ENC_SESSION_ID, io_hdr_id, io_pkt_id,
                                      ZIZHAN_HFI_CMD_CLOSE,
                                      ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                                      ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u);
        zizhan_vpu_enc_ring_doorbell(req);
        for (uint32_t p = 0u; p < close_lim && !close_ack; ++p) {
            const int pr = zizhan_vpu_enc_poll_once(req, uc_va, wire_scratch, est,
                                                    &open_ack, &start_bs_ack, &start_raw_ack,
                                                    &stop_raw_ack, &stop_bs_ack, &close_ack,
                                                    &fbd_off, &fbd_len);
            if (pr == 0 && req->poll_pause_us) {
                req->poll_pause_us(req->pause_context, 2000u);
            }
        }
        if (rc == ZIZHAN_VPU_ENC_OK && !close_ack) {
            est->fail_stage = 8u;
            rc = ZIZHAN_VPU_ENC_ERR_CLOSE;
        }
    }
    if (rc == ZIZHAN_VPU_ENC_OK) {
        est->fail_stage = 0u;
    }
    est->result_code = rc;
    return rc;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_VPU_ENCODE_PLAN_H */
