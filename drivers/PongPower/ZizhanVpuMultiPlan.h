/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Pure-C multi-frame HFI Gen2 session pipeline, 4-slot input ring,
 * frame_id <-> PTS sideband ring, HFI_PROP_DECODE_ORDER_OUTPUT (0x0300015b) & display-order
 * dual output modes, PORT_RAW slot recycling, DynamicIpsc reconfiguration, and copyright-free
 * 8-frame H.264 (IDR + P) / 4-frame HEVC test vectors.
 *
 * Zero IOKit dependencies; shared by XNU ZizhanVpuService, vpu-bench18, and host ASan/UBSan tests. */
#ifndef ZIZHAN_VPU_MULTI_PLAN_H
#define ZIZHAN_VPU_MULTI_PLAN_H

#include "ZizhanVpuPlan.h"
#include "ZizhanVpuDecodePlan.h"
#include "ZizhanVpuAbi.h"
#include "ZizhanVpuNalConvert.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Verified in local SM8475 vpu20_4v.mbn (within vDec_SetProperty_c2 jump table 0x03000100..0x03000177) */
#ifndef ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT
#define ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT 0x0300015bu
#endif

#define ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS      20u
#define ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS      12u
/* Up to 32 pinned zero-copy MiniIOSurface slots (<= ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT = 64) */
#define ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS       32u
#define ZIZHAN_VPU_MULTI_PTS_RING_SIZE      256u
/* 4 input slots + 1 persist + 8 bank0/1 + 20 dpb + 12 raw = 45 max guard-spaced slices */
#define ZIZHAN_VPU_MULTI_MAX_SLICES \
    (ZIZHAN_VPU_INPUT_SLOT_COUNT + 1u + 8u + ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS + ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS)

/* =========================================================================
 * 1. Guard-Spaced Per-Session Multi-Frame DMA Layout (<= 256 MiB Arena)
 * ========================================================================= */

typedef struct {
    uint32_t iova;
    uint32_t backing_offset;
    uint32_t alloc_bytes;
    uint32_t backing_pool; /* 0 = inputRingBuf (4 MiB), 1 = decodeBuf */
} ZizhanVpuMultiSlice;

typedef struct {
    uint32_t abi_codec;
    uint32_t iova_base;
    uint32_t iova_end;
    uint32_t max_coded_width;
    uint32_t max_coded_height;
    uint32_t dpb_slot_cap;
    uint32_t raw_slot_cap;
    uint32_t input_backing_bytes;
    uint32_t decode_backing_bytes;
    uint32_t slice_count;

    ZizhanVpuMultiSlice input_slots[ZIZHAN_VPU_INPUT_SLOT_COUNT];
    ZizhanVpuMultiSlice persist;
    ZizhanVpuMultiSlice bin[2];
    ZizhanVpuMultiSlice comv[2];
    ZizhanVpuMultiSlice non_comv[2];
    ZizhanVpuMultiSlice line[2];
    ZizhanVpuMultiSlice dpb[ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS];
    ZizhanVpuMultiSlice raw[ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS];
    ZizhanVpuMultiSlice all_slices[ZIZHAN_VPU_MULTI_MAX_SLICES];
} ZizhanVpuMultiLayout;

ZIZHAN_VPU_INLINE ZizhanVpuMultiSlice zizhan_vpu_multi_push_slice(ZizhanVpuMultiLayout *ly,
                                                                  uint32_t raw_bytes,
                                                                  uint32_t pool,
                                                                  uint32_t *cur_iova,
                                                                  uint32_t arena_limit,
                                                                  uint32_t *cur_off,
                                                                  int *overflow) {
    ZizhanVpuMultiSlice s;
    s.iova = 0u;
    s.backing_offset = 0u;
    s.alloc_bytes = 0u;
    s.backing_pool = pool;
    if (!ly || !cur_iova || !cur_off || !overflow || *overflow != 0 || raw_bytes == 0u) {
        if (overflow) {
            *overflow = 1;
        }
        return s;
    }
    const uint32_t aligned = zizhan_vpu_align_u32(raw_bytes, 4096u);
    if (aligned < raw_bytes ||
        *cur_iova > arena_limit - aligned ||
        *cur_iova + aligned > arena_limit - ZIZHAN_VPU_DEC_GUARD_BYTES ||
        *cur_off > 0x20000000u - aligned ||
        ly->slice_count >= ZIZHAN_VPU_MULTI_MAX_SLICES) {
        *overflow = 1;
        return s;
    }
    s.iova = *cur_iova;
    s.backing_offset = *cur_off;
    s.alloc_bytes = aligned;
    *cur_iova += aligned + ZIZHAN_VPU_DEC_GUARD_BYTES;
    *cur_off += aligned;
    ly->all_slices[ly->slice_count++] = s;
    return s;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_layout_init_codec(ZizhanVpuMultiLayout *ly,
                                                         uint32_t session_slot,
                                                         uint32_t abi_codec,
                                                         uint32_t req_width,
                                                         uint32_t req_height,
                                                         uint32_t raw_slot_cap) {
    if (!ly || session_slot > ZIZHAN_VPU_MAX_HW_SESSIONS ||
        (abi_codec != ZIZHAN_VPU_CODEC_H264 && abi_codec != ZIZHAN_VPU_CODEC_HEVC) ||
        req_width < ZIZHAN_VPU_MIN_DIM || req_width > ZIZHAN_VPU_MAX_WIDTH ||
        req_height < ZIZHAN_VPU_MIN_DIM || req_height > ZIZHAN_VPU_MAX_HEIGHT) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(ly, sizeof(*ly));

    const int is_hevc = (abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 1 : 0;
    const uint32_t src_align = is_hevc ? 32u : 16u;
    const uint32_t coded_w = zizhan_vpu_align_u32(req_width, src_align);
    const uint32_t coded_h = zizhan_vpu_align_u32(req_height, src_align);
    const uint32_t base_iova =
        ZIZHAN_VPU_SESSION_ARENA_BASE + session_slot * ZIZHAN_VPU_SESSION_ARENA_STRIDE;
    const uint32_t arena_limit = base_iova + ZIZHAN_VPU_SESSION_ARENA_STRIDE;
    const uint32_t max_w = (coded_w < 256u) ? 256u : zizhan_vpu_align_u32(coded_w, 128u);
    const uint32_t max_h = (coded_h < 256u) ? 256u : zizhan_vpu_align_u32(coded_h, 32u);
    const uint32_t eff_raw_cap = (raw_slot_cap >= 4u && raw_slot_cap <= ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS)
                                     ? raw_slot_cap
                                     : 8u;

    ly->abi_codec = abi_codec;
    ly->iova_base = base_iova;
    ly->max_coded_width = max_w;
    ly->max_coded_height = max_h;
    ly->dpb_slot_cap = ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS;
    ly->raw_slot_cap = eff_raw_cap;

    /* Leave one leading 4 KiB unmapped guard page at base_iova before slot 0 */
    uint32_t cur_iova = base_iova + ZIZHAN_VPU_DEC_GUARD_BYTES;
    uint32_t in_off = 0u;
    uint32_t dec_off = 0u;
    int ovf = 0;

    for (uint32_t i = 0u; i < ZIZHAN_VPU_INPUT_SLOT_COUNT; ++i) {
        ly->input_slots[i] = zizhan_vpu_multi_push_slice(
            ly, ZIZHAN_VPU_INPUT_SLOT_BYTES, 0u, &cur_iova, arena_limit, &in_off, &ovf);
    }

    const uint32_t persist_sz =
        is_hevc ? zizhan_vpu_h265d_persist_size() : zizhan_vpu_h264d_persist_size();
    const uint32_t bin_sz =
        is_hevc ? zizhan_vpu_h265d_bin_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES)
                : zizhan_vpu_h264d_bin_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES);
    const uint32_t comv_sz =
        is_hevc ? zizhan_vpu_h265d_comv_size(max_w, max_h, ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS)
                : zizhan_vpu_h264d_comv_size(max_w, max_h, ZIZHAN_VPU_MULTI_MAX_DPB_SLOTS);
    const uint32_t non_comv_sz =
        is_hevc ? zizhan_vpu_h265d_non_comv_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES)
                : zizhan_vpu_h264d_non_comv_size(max_w, max_h, ZIZHAN_VPU_VPP_PIPES);
    const uint32_t line_sz =
        is_hevc ? zizhan_vpu_h265d_line_size(max_w, max_h, 1, ZIZHAN_VPU_VPP_PIPES)
                : zizhan_vpu_h264d_line_size(max_w, max_h, 1, ZIZHAN_VPU_VPP_PIPES);

    ly->persist = zizhan_vpu_multi_push_slice(
        ly, persist_sz, 1u, &cur_iova, arena_limit, &dec_off, &ovf);

    for (uint32_t bank = 0u; bank < 2u; ++bank) {
        ly->bin[bank] = zizhan_vpu_multi_push_slice(
            ly, bin_sz, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
        ly->comv[bank] = zizhan_vpu_multi_push_slice(
            ly, comv_sz, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
        ly->non_comv[bank] = zizhan_vpu_multi_push_slice(
            ly, non_comv_sz, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
        ly->line[bank] = zizhan_vpu_multi_push_slice(
            ly, line_sz, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
    }

    const uint32_t dpb_each = zizhan_vpu_h264d_dpb_qc08c_size(max_w, max_h);
    for (uint32_t i = 0u; i < ly->dpb_slot_cap; ++i) {
        ly->dpb[i] = zizhan_vpu_multi_push_slice(
            ly, dpb_each, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
    }

    const uint32_t raw_each = zizhan_vpu_h264d_raw_nv12_size(max_w, max_h);
    for (uint32_t i = 0u; i < ly->raw_slot_cap; ++i) {
        ly->raw[i] = zizhan_vpu_multi_push_slice(
            ly, raw_each, 1u, &cur_iova, arena_limit, &dec_off, &ovf);
    }

    if (ovf != 0 || in_off != ZIZHAN_VPU_INPUT_RING_BYTES || dec_off == 0u) {
        return -1;
    }
    ly->iova_end = cur_iova;
    ly->input_backing_bytes = in_off;
    ly->decode_backing_bytes = dec_off;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_layout_init(ZizhanVpuMultiLayout *ly,
                                                   uint32_t session_slot,
                                                   uint32_t req_width,
                                                   uint32_t req_height,
                                                   uint32_t raw_slot_cap) {
    return zizhan_vpu_multi_layout_init_codec(
        ly, session_slot, ZIZHAN_VPU_CODEC_H264, req_width, req_height, raw_slot_cap);
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_layout_valid(const ZizhanVpuMultiLayout *ly) {
    if (!ly || ly->slice_count == 0u || ly->slice_count > ZIZHAN_VPU_MULTI_MAX_SLICES ||
        ly->input_backing_bytes != ZIZHAN_VPU_INPUT_RING_BYTES ||
        ly->decode_backing_bytes == 0u || (ly->decode_backing_bytes & 4095u) != 0u) {
        return 0;
    }
    for (uint32_t i = 0u; i < ly->slice_count; ++i) {
        const ZizhanVpuMultiSlice *a = &ly->all_slices[i];
        if (!zizhan_vpu_iova_range_valid(a->iova, a->alloc_bytes)) {
            return 0;
        }
        if ((uint64_t)a->iova + (uint64_t)a->alloc_bytes > ZIZHAN_VPU_SMMU_APERTURE_END) {
            return 0;
        }
        const uint32_t pool_cap =
            (a->backing_pool == 0u) ? ly->input_backing_bytes : ly->decode_backing_bytes;
        if (a->backing_pool > 1u || (a->backing_offset & 4095u) != 0u ||
            a->backing_offset > pool_cap || a->alloc_bytes > pool_cap - a->backing_offset) {
            return 0;
        }
        if (i > 0u) {
            const ZizhanVpuMultiSlice *prev = &ly->all_slices[i - 1u];
            if ((uint64_t)a->iova <
                (uint64_t)prev->iova + (uint64_t)prev->alloc_bytes + ZIZHAN_VPU_DEC_GUARD_BYTES) {
                return 0; /* missing >= 4 KiB unmapped guard page or unsorted IOVA */
            }
        }
    }
    return 1;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_append_pool_spans(const ZizhanVpuMultiSlice *sl,
                                                         const ZizhanVpuPhysRange *pages,
                                                         uint32_t page_count,
                                                         uint32_t *io_seg_idx,
                                                         uint64_t *io_seg_base_off,
                                                         ZizhanVpuIovaPhysSpan *out_spans,
                                                         uint32_t max_spans,
                                                         uint32_t *io_emitted) {
    uint64_t cur_off = (uint64_t)sl->backing_offset;
    uint64_t rem = (uint64_t)sl->alloc_bytes;
    uint64_t cur_iova = (uint64_t)sl->iova;
    uint32_t seg_idx = *io_seg_idx;
    uint64_t seg_base_off = *io_seg_base_off;
    uint32_t emitted = *io_emitted;

    while (seg_idx < page_count && seg_base_off + pages[seg_idx].bytes <= cur_off) {
        seg_base_off += pages[seg_idx].bytes;
        ++seg_idx;
    }
    while (rem > 0ULL) {
        if (seg_idx >= page_count || cur_off < seg_base_off) {
            return -1;
        }
        const uint64_t in_seg_off = cur_off - seg_base_off;
        const uint64_t seg_avail = pages[seg_idx].bytes - in_seg_off;
        const uint64_t chunk = (rem < seg_avail) ? rem : seg_avail;
        const uint64_t chunk_pa = pages[seg_idx].pa + in_seg_off;
        if (chunk == 0ULL || (chunk & 4095ULL) != 0ULL ||
            !zizhan_vpu_iova_range_valid(cur_iova, chunk) ||
            !zizhan_vpu_pa_range_valid(chunk_pa, chunk)) {
            return -1;
        }
        if (emitted > 0u &&
            out_spans[emitted - 1u].iova + out_spans[emitted - 1u].bytes == cur_iova &&
            out_spans[emitted - 1u].pa + out_spans[emitted - 1u].bytes == chunk_pa) {
            out_spans[emitted - 1u].bytes += chunk;
        } else {
            if (emitted >= max_spans) {
                return -1;
            }
            out_spans[emitted].iova = cur_iova;
            out_spans[emitted].pa = chunk_pa;
            out_spans[emitted].bytes = chunk;
            ++emitted;
        }
        cur_off += chunk;
        cur_iova += chunk;
        rem -= chunk;
        if (in_seg_off + chunk == pages[seg_idx].bytes) {
            seg_base_off += pages[seg_idx].bytes;
            ++seg_idx;
        }
    }
    *io_seg_idx = seg_idx;
    *io_seg_base_off = seg_base_off;
    *io_emitted = emitted;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_build_iova_spans(const ZizhanVpuMultiLayout *ly,
                                                        const ZizhanVpuPhysRange *in_pages,
                                                        uint32_t in_page_count,
                                                        const ZizhanVpuPhysRange *dec_pages,
                                                        uint32_t dec_page_count,
                                                        ZizhanVpuIovaPhysSpan *out_spans,
                                                        uint32_t max_spans,
                                                        uint32_t *out_span_count) {
    if (!ly || !in_pages || !dec_pages || !out_spans || !out_span_count || max_spans == 0u) {
        return -1;
    }
    *out_span_count = 0u;
    if (!zizhan_vpu_multi_layout_valid(ly) ||
        !zizhan_vpu_dma_pages_valid(in_pages, in_page_count, ly->input_backing_bytes) ||
        !zizhan_vpu_dma_pages_valid(dec_pages, dec_page_count, ly->decode_backing_bytes)) {
        return -1;
    }

    uint32_t in_idx = 0u;
    uint64_t in_base = 0ULL;
    uint32_t dec_idx = 0u;
    uint64_t dec_base = 0ULL;
    uint32_t emitted = 0u;

    for (uint32_t i = 0u; i < ly->slice_count; ++i) {
        const ZizhanVpuMultiSlice *sl = &ly->all_slices[i];
        int rc = -1;
        if (sl->backing_pool == 0u) {
            rc = zizhan_vpu_multi_append_pool_spans(
                sl, in_pages, in_page_count, &in_idx, &in_base, out_spans, max_spans, &emitted);
        } else {
            rc = zizhan_vpu_multi_append_pool_spans(
                sl, dec_pages, dec_page_count, &dec_idx, &dec_base, out_spans, max_spans, &emitted);
        }
        if (rc != 0) {
            return -1;
        }
    }
    *out_span_count = emitted;
    return (emitted > 0u) ? 0 : -1;
}

/* =========================================================================
 * 2. Multi-Frame HFI Gen2 Session Pipeline & DynamicIpsc State Machine
 * ========================================================================= */

typedef struct {
    int      valid;
    uint64_t hw_tag;
    uint64_t frame_id;
    int64_t  pts_us;
} ZizhanVpuPtsEntry;

typedef struct {
    uint32_t slot;
    uint32_t data_offset;
    uint32_t data_size;
    uint32_t hfi_flags;
    uint32_t pic_type;
    uint64_t hw_tag;
    uint32_t src_width;
    uint32_t src_height;
    uint32_t dst_width;
    uint32_t dst_height;
    uint32_t crop_left;
    uint32_t crop_top;
    uint32_t crop_width;
    uint32_t crop_height;
    uint32_t bound_sid;
    uint32_t is_zero_copy;
} ZizhanVpuReadyFrame;

/* Heap-only per-session state (~12 KiB; NEVER allocate on a 16 KiB XNU kernel stack!) */
typedef struct {
    ZizhanVpuDecodeState hfi; /* Reuses exact VPU-02 wire helpers, subcr & Bank0/1 size ledger */
    ZizhanVpuNalState    nal;

    uint32_t abi_codec;
    uint32_t output_order;    /* 0 = DISPLAY_ORDER, 1 = DECODE_ORDER (0x0300015b) */
    uint32_t pixel_format;
    uint32_t active_bank;     /* Currently queued internal buffer bank (0 or 1) */
    int      configured;
    int      first_frame_sent;
    int      dynamic_ipsc_pending;
    int      drain_completed;    /* [P1-2] 1 once HFI_CMD_DRAIN completed; cleared on new input */
    int      drain_inflight;     /* 1 while HFI_CMD_DRAIN is awaiting completion */
    int      last_parse_err;     /* [P1-2] Latched per-session parse error from shared MSG_Q demux */
    int      zero_copy_mode;     /* 1 when PORT_RAW slots bind directly to MiniIOSurface IOVAs */
    uint32_t ipsc_count;
    uint32_t aborted_zc_sids[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t aborted_zc_count;

    /* 4-slot input ring ownership */
    uint8_t  in_slot_busy[ZIZHAN_VPU_INPUT_SLOT_COUNT];
    uint32_t next_in_slot;

    /* PORT_RAW buffer slot ownership, DYN_DPB[index] pinned zero-copy IOVAs & ready FIFO */
    uint8_t  raw_slot_in_fw[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint8_t  raw_slot_requeue_pending[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t raw_slot_registered_iova[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t raw_slot_override_iova[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t raw_slot_override_bytes[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t raw_slot_override_sid[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    ZizhanVpuReadyFrame ready_fifo[ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS];
    uint32_t ready_head;
    uint32_t ready_tail;
    uint32_t ready_count;

    /* 256-entry frame_id <-> PTS sideband ring */
    ZizhanVpuPtsEntry pts_ring[ZIZHAN_VPU_MULTI_PTS_RING_SIZE];
    uint64_t next_hw_tag;
    uint64_t last_dropped_hw_tag;

    uint64_t frames_in;
    uint64_t frames_out;
    uint64_t frames_dropped;
} ZizhanVpuMultiSession;

typedef struct {
    volatile uint8_t *uc_va;
    uint32_t *io_header_id;
    uint32_t *io_packet_id;
    ZizhanVpuMmioOps vidc_io;
    void (*poll_pause_us)(void *ctx, uint32_t us);
    void *pause_ctx;
    /* [P0-1] Flush Write-Back inputRing slice to PoC BEFORE HFI_CMD_BUFFER(PORT_BITSTREAM) */
    void (*clean_poc)(void *ctx, const volatile void *va, size_t len);
    void *clean_ctx;
    /* [P0-2] & [P2-1] ISR-latched A2HWD watchdog check & ZizhanSleep WillSleep fast-abort */
    int (*watchdog_fired)(void *ctx);
    int (*sleep_in_progress)(void *ctx);
    void *status_ctx;
    /* [VPU-05] Optional owner-session SIGKILL / clientClose fast-abort hook (never set during close) */
    int (*owner_aborted)(void *ctx);
    void *owner_abort_ctx;
    /* [P1-2] Optional shared ZIZHAN_IRIS_MSG_Q multi-session demux callback under gVpuLock */
    int (*poll_dispatch)(void *ctx);
    void *dispatch_ctx;
    uint32_t cmd_poll_limit;
    uint32_t ipsc_poll_limit;
    uint32_t frame_poll_limit;
} ZizhanVpuMultiIo;

/* [P0-3] Pure-C SMMU map/close/teardown quarantine predicates shared with host unit tests */
ZIZHAN_VPU_INLINE int zizhan_vpu_smmu_map_failure_requires_quarantine(int poisoned,
                                                                      unsigned must_retain_resources,
                                                                      size_t descriptor_writes) {
    if (poisoned != 0 || must_retain_resources != 0u || descriptor_writes > 0u) {
        return 1;
    }
    return 0;
}

/* Action returned by zizhan_vpu_close_fault_action when close fails or firmware reports sys_error */
enum ZizhanVpuCloseFaultAction {
    ZIZHAN_VPU_CLOSE_FAULT_NONE               = 0,
    ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW      = 1, /* Lone session: PAS_SHUTDOWN(9) + CB disable first */
    ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION = 2  /* Peer session still active: quarantine this slot's DMA */
};

ZIZHAN_VPU_INLINE int zizhan_vpu_close_fault_action(int close_rc,
                                                    int sys_error,
                                                    int watchdog_fired,
                                                    int other_session_active) {
    if (close_rc == ZIZHAN_VPU_STATUS_OK && sys_error == 0 && watchdog_fired == 0) {
        return ZIZHAN_VPU_CLOSE_FAULT_NONE;
    }
    if (other_session_active != 0) {
        return ZIZHAN_VPU_CLOSE_FAULT_QUARANTINE_SESSION;
    }
    return ZIZHAN_VPU_CLOSE_FAULT_POWER_OFF_NOW;
}

/* [P0-1] Close-path IO policy: never mount sleepInProgressUserCb on zizhan_vpu_multi_close (which
 * would abort STOP/CLOSE in 0 ms when a session closes concurrently with WillSleep); only mount
 * sleepPreemptExpiredCb when gSleepPreemptDeadlineMs != 0, otherwise bound cmd_poll_limit. */
ZIZHAN_VPU_INLINE void zizhan_vpu_close_select_io_policy(uint64_t sleep_preempt_deadline_ms,
                                                         int sleep_in_progress,
                                                         uint32_t normal_cmd_polls,
                                                         uint32_t sleep_cmd_polls,
                                                         int *out_use_preempt_deadline_cb,
                                                         uint32_t *out_cmd_polls) {
    if (out_use_preempt_deadline_cb) {
        *out_use_preempt_deadline_cb = (sleep_preempt_deadline_ms != 0ULL) ? 1 : 0;
    }
    if (out_cmd_polls) {
        *out_cmd_polls = (sleep_preempt_deadline_ms != 0ULL || sleep_in_progress != 0)
                             ? sleep_cmd_polls
                             : normal_cmd_polls;
    }
}

/* [P0-1] True ONLY when firmware cleanly ACKed STOP/CLOSE and SMMU is healthy; under
 * QUARANTINE_SESSION (firmware unconfirmed while peer session is active before PAS_SHUTDOWN),
 * slot SMMU PTEs MUST remain mapped until PAS_SHUTDOWN + ArmSmmu4KDisableOwnedContext! */
ZIZHAN_VPU_INLINE int zizhan_vpu_close_may_unmap_slot_smmu(int fault_action,
                                                           int smmu_quarantined) {
    if (fault_action != ZIZHAN_VPU_CLOSE_FAULT_NONE || smmu_quarantined != 0) {
        return 0;
    }
    return 1;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_hw_smmu_needs_teardown(int smmu_cb_enabled,
                                                        int smr_ns_dirty,
                                                        int smr_pixel_dirty,
                                                        unsigned live_poisoned,
                                                        unsigned safety_cb_active,
                                                        unsigned safety_retain_tables) {
    if (smmu_cb_enabled != 0 || smr_ns_dirty != 0 || smr_pixel_dirty != 0 ||
        live_poisoned != 0u || safety_cb_active != 0u || safety_retain_tables != 0u) {
        return 1;
    }
    return 0;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_pts_record(ZizhanVpuMultiSession *ms,
                                             uint64_t hw_tag,
                                             uint64_t frame_id,
                                             int64_t pts_us) {
    const uint32_t idx = (uint32_t)(hw_tag % ZIZHAN_VPU_MULTI_PTS_RING_SIZE);
    ms->pts_ring[idx].valid = 1;
    ms->pts_ring[idx].hw_tag = hw_tag;
    ms->pts_ring[idx].frame_id = frame_id;
    ms->pts_ring[idx].pts_us = pts_us;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_pts_lookup(ZizhanVpuMultiSession *ms,
                                             uint64_t hw_tag,
                                             uint64_t *out_frame_id,
                                             int64_t *out_pts_us) {
    const uint32_t idx = (uint32_t)(hw_tag % ZIZHAN_VPU_MULTI_PTS_RING_SIZE);
    if (ms->pts_ring[idx].valid && ms->pts_ring[idx].hw_tag == hw_tag) {
        *out_frame_id = ms->pts_ring[idx].frame_id;
        *out_pts_us = ms->pts_ring[idx].pts_us;
        ms->pts_ring[idx].valid = 0;
        return;
    }
    /* Fallback linear scan if ring wrapped differently */
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_PTS_RING_SIZE; ++i) {
        if (ms->pts_ring[i].valid && ms->pts_ring[i].hw_tag == hw_tag) {
            *out_frame_id = ms->pts_ring[i].frame_id;
            *out_pts_us = ms->pts_ring[i].pts_us;
            ms->pts_ring[i].valid = 0;
            return;
        }
    }
    *out_frame_id = hw_tag;
    *out_pts_us = (int64_t)hw_tag;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_pts_has_tag(const ZizhanVpuMultiSession *ms, uint64_t hw_tag) {
    if (!ms || hw_tag == 0ULL) {
        return 0;
    }
    const uint32_t idx = (uint32_t)(hw_tag % ZIZHAN_VPU_MULTI_PTS_RING_SIZE);
    if (ms->pts_ring[idx].valid && ms->pts_ring[idx].hw_tag == hw_tag) {
        return 1;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_PTS_RING_SIZE; ++i) {
        if (ms->pts_ring[i].valid && ms->pts_ring[i].hw_tag == hw_tag) {
            return 1;
        }
    }
    return 0;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_pts_discard(ZizhanVpuMultiSession *ms, uint64_t hw_tag) {
    if (!ms || hw_tag == 0ULL) {
        return;
    }
    const uint32_t idx = (uint32_t)(hw_tag % ZIZHAN_VPU_MULTI_PTS_RING_SIZE);
    if (ms->pts_ring[idx].valid && ms->pts_ring[idx].hw_tag == hw_tag) {
        ms->pts_ring[idx].valid = 0;
        return;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_PTS_RING_SIZE; ++i) {
        if (ms->pts_ring[i].valid && ms->pts_ring[i].hw_tag == hw_tag) {
            ms->pts_ring[i].valid = 0;
            return;
        }
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_multi_note_frame_dropped(ZizhanVpuMultiSession *ms,
                                                           uint64_t hw_tag) {
    if (!ms) {
        return;
    }
    zizhan_vpu_pts_discard(ms, hw_tag);
    if (hw_tag == 0ULL || hw_tag != ms->last_dropped_hw_tag) {
        ms->frames_dropped++;
        if (hw_tag != 0ULL) {
            ms->last_dropped_hw_tag = hw_tag;
        }
    }
}

ZIZHAN_VPU_INLINE void zizhan_vpu_multi_init_subcr_defaults(ZizhanVpuMultiSession *ms) {
    ZizhanVpuDecodeState *st = &ms->hfi;
    zizhan_vpu_dec_init_src_subcr_defaults(st);
    if (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC) {
        st->src_subcr.profile = ZIZHAN_HFI_H265_PROFILE_MAIN;
        st->src_subcr.level = ZIZHAN_HFI_H265_LEVEL_5;
        st->src_subcr.tier = ZIZHAN_HFI_H265_TIER_HIGH;
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_queue_internals(volatile uint8_t *uc_va,
                                                       ZizhanVpuMultiSession *ms,
                                                       const ZizhanVpuMultiLayout *ly,
                                                       uint32_t bank,
                                                       int release,
                                                       uint32_t *io_hdr_id,
                                                       uint32_t *io_pkt_id) {
    ZizhanVpuDecodeState *st = &ms->hfi;
    if (bank >= 2u) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    uint32_t bin_sz = 0u;
    uint32_t comv_sz = 0u;
    uint32_t non_comv_sz = 0u;
    uint32_t line_sz = 0u;

    if (release) {
        if (!st->bank_queued[bank]) {
            return ZIZHAN_VPU_DEC_OK;
        }
        bin_sz = st->bank_bin_sz[bank];
        comv_sz = st->bank_comv_sz[bank];
        non_comv_sz = st->bank_non_comv_sz[bank];
        line_sz = st->bank_line_sz[bank];
    } else {
        if (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC) {
            bin_sz = zizhan_vpu_h265d_bin_size(st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            comv_sz = zizhan_vpu_h265d_comv_size(st->src_width, st->src_height, st->output_min_count);
            non_comv_sz = zizhan_vpu_h265d_non_comv_size(st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            line_sz = zizhan_vpu_h265d_line_size(st->src_width, st->src_height, 1, ZIZHAN_VPU_VPP_PIPES);
        } else {
            bin_sz = zizhan_vpu_h264d_bin_size(st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            comv_sz = zizhan_vpu_h264d_comv_size(st->src_width, st->src_height, st->output_min_count);
            non_comv_sz = zizhan_vpu_h264d_non_comv_size(st->src_width, st->src_height, ZIZHAN_VPU_VPP_PIPES);
            line_sz = zizhan_vpu_h264d_line_size(st->src_width, st->src_height, 1, ZIZHAN_VPU_VPP_PIPES);
        }
        if (bin_sz == 0u || bin_sz > ly->bin[bank].alloc_bytes ||
            comv_sz == 0u || comv_sz > ly->comv[bank].alloc_bytes ||
            non_comv_sz == 0u || non_comv_sz > ly->non_comv[bank].alloc_bytes ||
            line_sz == 0u || line_sz > ly->line[bank].alloc_bytes) {
            return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
        }
        st->bank_bin_sz[bank] = bin_sz;
        st->bank_comv_sz[bank] = comv_sz;
        st->bank_non_comv_sz[bank] = non_comv_sz;
        st->bank_line_sz[bank] = line_sz;
        st->bank_queued[bank] = 1;
    }

    int r = zizhan_vpu_dec_send_buffer(
        uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
        ZIZHAN_HFI_BUFFER_BIN, 0u, ly->bin[bank].iova, bin_sz, 0u, 0u, 0ULL, release);
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_COMV, 0u, ly->comv[bank].iova, comv_sz, 0u, 0u, 0ULL, release);
    }
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_NON_COMV, 0u, ly->non_comv[bank].iova, non_comv_sz, 0u, 0u, 0ULL, release);
    }
    if (r == ZIZHAN_VPU_DEC_OK) {
        r = zizhan_vpu_dec_send_buffer(
            uc_va, st, io_hdr_id, io_pkt_id, ZIZHAN_HFI_PORT_BITSTREAM,
            ZIZHAN_HFI_BUFFER_LINE, 0u, ly->line[bank].iova, line_sz, 0u, 0u, 0ULL, release);
    }
    if (release && r == ZIZHAN_VPU_DEC_OK) {
        st->bank_queued[bank] = 0;
    }
    return r;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_parse_msg(const uint8_t *msg,
                                                 uint32_t msg_len,
                                                 const ZizhanVpuMultiLayout *ly,
                                                 ZizhanVpuMultiSession *ms) {
    ZizhanVpuDecodeState *st = &ms->hfi;
    if (!ly || !ms || !zizhan_vpu_hfi_session_msg_valid(msg, msg_len)) {
        return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
    }
    const uint32_t msg_sz = zizhan_vpu_le32_get(msg + 0x00u);
    const uint32_t hdr_sid = zizhan_vpu_le32_get(msg + 0x04u);
    const uint32_t num_pkts = zizhan_vpu_le32_get(msg + 0x1cu);

    /* Pass 0: system errors */
    uint32_t off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        st->rx_pkt_count++;
        st->last_rx_pkt_type = pkt_type;
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u ||
            (pkt_type > ZIZHAN_HFI_SYSTEM_ERROR_BEGIN && pkt_type < ZIZHAN_HFI_SYSTEM_ERROR_END)) {
            st->sys_error = 1;
            st->hfi_error_code = pkt_type;
            return ZIZHAN_VPU_DEC_ERR_SYS_ERR;
        }
        off += pkt_sz;
    }

    if (hdr_sid != st->session_id && hdr_sid != 0u) {
        /* Ignore unrelated session traffic if multi-session is active, or return 0 */
        return ZIZHAN_VPU_DEC_OK;
    }

    /* [VPU-04] Multi-pass HFI Gen2 response scan matching SM8475 vpu20_4v.mbn (h264DecSendIPSC @
     * 0x49d58 / h265DecSendIPSC @ 0x55450 emit pkt[0]=HFI_CMD_SETTINGS_CHANGE BEFORE pkt[1..N]=
     * HFI_PROP_*) and mainline iris_hfi_gen2_response.c:
     *   Pass 1: SESSION_ERROR (explicit 0x040000xx first, then FW_FLAGS_SESSION_ERROR)
     *   Pass 2: INFORMATION + PROPERTY (0x02xxxxxx + 0x03xxxxxx)
     *   Pass 3: COMMAND responses & notifications (0x01xxxxxx) */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        if (pkt_type > ZIZHAN_HFI_SESSION_ERROR_BEGIN && pkt_type < ZIZHAN_HFI_SESSION_ERROR_END) {
            st->session_error = 1;
            st->hfi_error_code = pkt_type;
            return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
        }
        off += pkt_sz;
    }

    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SESSION_ERROR) != 0u) {
            st->session_error = 1;
            st->hfi_error_code = pkt_type;
            return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
        }
        off += pkt_sz;
    }

    /* Seed subcr defaults if SETTINGS_CHANGE on BITSTREAM is in this message */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        if (zizhan_vpu_le32_get(p + 0x04u) == ZIZHAN_HFI_CMD_SETTINGS_CHANGE &&
            zizhan_vpu_le32_get(p + 0x10u) == ZIZHAN_HFI_PORT_BITSTREAM) {
            zizhan_vpu_multi_init_subcr_defaults(ms);
            break;
        }
        off += pkt_sz;
    }

    int in_corrupt = 0;
    int raw_corrupt = 0;
    int in_overflow = 0;
    int raw_overflow = 0;
    int in_noshow = 0;
    int raw_noshow = 0;
    int msg_has_res = 0;
    int msg_has_crop = 0;
    uint32_t msg_pic_type = st->picture_type;

    /* Pass 2: INFORMATION (0x02xxxxxx) + PROPERTY (0x03xxxxxx).
     * Note: do NOT filter out ZIZHAN_HFI_FW_FLAGS_INFORMATION on HFI_PROP_* packets because
     * IPSC and per-frame property notifications carry FW_FLAGS_INFORMATION in vpu20_4v.mbn.
     * [P1-1] Isolate PORT_BITSTREAM HFI_PROP_NO_OUTPUT/corrupt/overflow from PORT_RAW so a
     * bundled message never misattributes a dropped input AU onto a valid PORT_RAW output frame. */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);

        if (pkt_type > ZIZHAN_HFI_INFORMATION_BEGIN && pkt_type < ZIZHAN_HFI_INFORMATION_END) {
            if (pkt_type == ZIZHAN_HFI_INFO_DATA_CORRUPT) {
                if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    in_corrupt = 1;
                } else {
                    raw_corrupt = 1;
                }
                st->data_corrupt = 1;
            } else if (pkt_type == ZIZHAN_HFI_INFO_BUFFER_OVERFLOW) {
                if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    in_overflow = 1;
                } else {
                    raw_overflow = 1;
                }
                st->buffer_overflow = 1;
            } else if (pkt_type == ZIZHAN_HFI_INFO_FLAG_DRAIN_LAST) {
                st->drain_last_seen = 1;
                ms->drain_completed = 1;
                ms->drain_inflight = 0;
            } else if (pkt_type == ZIZHAN_HFI_INFO_UNSUPPORTED) {
                st->hfi_error_code = pkt_type;
                return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
            }
        } else if (pkt_type > ZIZHAN_HFI_PROP_BEGIN && pkt_type < ZIZHAN_HFI_PROP_END) {
            if (pkt_type == ZIZHAN_HFI_PROP_NO_OUTPUT) {
                if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                    in_noshow = 1;
                } else {
                    raw_noshow = 1;
                }
            } else if (pkt_sz >= 36u) {
                const uint32_t v0 = zizhan_vpu_le32_get(p + 32u);
                if (pkt_type == ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION) {
                    st->src_subcr.bitstream_resolution = v0;
                    msg_has_res = 1;
                } else if (pkt_type == ZIZHAN_HFI_PROP_CROP_OFFSETS && pkt_sz >= 40u) {
                    st->src_subcr.crop_offsets[0] = v0;
                    st->src_subcr.crop_offsets[1] = zizhan_vpu_le32_get(p + 36u);
                    msg_has_crop = 1;
                } else if (pkt_type == ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH) {
                    st->src_subcr.bit_depth = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_CODED_FRAMES) {
                    st->src_subcr.coded_frames = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT) {
                    st->src_subcr.fw_min_count = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE) {
                    st->src_subcr.pic_order_cnt = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO) {
                    st->src_subcr.color_info = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_PROFILE) {
                    st->src_subcr.profile = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_LEVEL) {
                    st->src_subcr.level = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_TIER) {
                    st->src_subcr.tier = v0;
                } else if (pkt_type == ZIZHAN_HFI_PROP_PICTURE_TYPE &&
                           pkt_port != ZIZHAN_HFI_PORT_BITSTREAM) {
                    msg_pic_type = v0;
                    st->picture_type = v0;
                }
            }
        }
        off += pkt_sz;
    }

    /* Pass 3: COMMAND responses & notifications (0x01xxxxxx) */
    off = 32u;
    for (uint32_t i = 0u; i < num_pkts && off < msg_sz; ++i) {
        const uint8_t *p = msg + off;
        const uint32_t pkt_sz = zizhan_vpu_le32_get(p + 0x00u);
        const uint32_t pkt_type = zizhan_vpu_le32_get(p + 0x04u);
        const uint32_t pkt_flags = zizhan_vpu_le32_get(p + 0x08u);
        const uint32_t payload_info = zizhan_vpu_le32_get(p + 0x0cu);
        const uint32_t pkt_port = zizhan_vpu_le32_get(p + 0x10u);

        if (pkt_type == ZIZHAN_HFI_CMD_OPEN) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->open_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_START) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->start_bitstream_acked = 1;
            } else if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->start_raw_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_SUBSCRIBE_MODE) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->subscribe_raw_ack_count++;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_RESUME) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->resume_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_DRAIN) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->drain_acked = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_STOP) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            if (pkt_port == ZIZHAN_HFI_PORT_RAW) {
                st->stop_raw_acked = 1;
            } else if (pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                st->stop_bitstream_acked = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_CLOSE) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_CLOSE;
            }
            st->session_closed = 1;
        } else if (pkt_type == ZIZHAN_HFI_CMD_SETTINGS_CHANGE &&
                   pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
            /* [VPU-04] When firmware reports a new BITSTREAM_RESOLUTION (e.g. HEVC 1920x1080 coded
             * height with conformance_window_flag=0) without a CROP_OFFSETS packet, clear any
             * pre-configured CTB-32 alignment crop (e.g. 1088-1080=8) so crop_height stays 1080! */
            if (msg_has_res && !msg_has_crop) {
                st->src_subcr.crop_offsets[0] = 0u;
                st->src_subcr.crop_offsets[1] = 0u;
            }
            const uint32_t w =
                (st->src_subcr.bitstream_resolution & ZIZHAN_HFI_BITMASK_BITSTREAM_WIDTH) >> 16;
            const uint32_t h =
                st->src_subcr.bitstream_resolution & ZIZHAN_HFI_BITMASK_BITSTREAM_HEIGHT;
            const uint32_t c_top = st->src_subcr.crop_offsets[0] & 0xffffu;
            const uint32_t c_left = (st->src_subcr.crop_offsets[0] >> 16) & 0xffffu;
            const uint32_t c_bot = st->src_subcr.crop_offsets[1] & 0xffffu;
            const uint32_t c_right = (st->src_subcr.crop_offsets[1] >> 16) & 0xffffu;
            const uint32_t align_mask = (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 7u : 15u;
            if (w < 64u || h < 64u || w > ly->max_coded_width || h > ly->max_coded_height ||
                (w & align_mask) != 0u || (h & align_mask) != 0u ||
                c_left + c_right >= w || c_top + c_bot >= h ||
                st->src_subcr.bit_depth != ZIZHAN_HFI_BIT_DEPTH_8 ||
                (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC &&
                 st->src_subcr.tier > ZIZHAN_HFI_H265_TIER_HIGH) ||
                st->src_subcr.fw_min_count > ly->dpb_slot_cap) {
                st->hfi_error_code = ZIZHAN_HFI_ERROR_STREAM_UNSUPPORTED;
                return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
            }
            st->src_width = w;
            st->src_height = h;
            st->dst_width = zizhan_vpu_align_u32(w, 128u);
            st->dst_height = zizhan_vpu_align_u32(h, 32u);
            st->crop_left = c_left;
            st->crop_top = c_top;
            st->crop_width = w - c_left - c_right;
            st->crop_height = h - c_top - c_bot;
            st->output_min_count = (st->src_subcr.fw_min_count != 0u)
                                       ? st->src_subcr.fw_min_count
                                       : ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT;
            st->src_subcr.fw_min_count = st->output_min_count;
            st->ipsc_received = 1;
            st->input_paused = 1;
            ms->ipsc_count++;
            if (st->output_started) {
                ms->dynamic_ipsc_pending = 1;
            }
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_NONE && pkt_sz == 32u) {
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SUCCESS) == 0u) {
                return ZIZHAN_VPU_DEC_ERR_SESSION_ERR;
            }
            st->release_cmd_ack_count++;
        } else if (pkt_type == ZIZHAN_HFI_CMD_BUFFER &&
                   payload_info == ZIZHAN_HFI_PAYLOAD_STRUCTURE && pkt_sz >= 96u) {
            struct zizhan_hfi_buffer b;
            zizhan_vpu_hfi_decode_buffer(p + 32u, &b);
            if (b.type == ZIZHAN_HFI_BUFFER_BITSTREAM && pkt_port == ZIZHAN_HFI_PORT_BITSTREAM) {
                if (b.index >= ZIZHAN_VPU_INPUT_SLOT_COUNT ||
                    b.base_address != (uint64_t)ly->input_slots[b.index].iova) {
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                ms->in_slot_busy[b.index] = 0u;
                st->input_done_count++;
                if (in_noshow || in_corrupt || in_overflow) {
                    zizhan_vpu_multi_note_frame_dropped(ms, b.timestamp);
                }
            } else if (b.type == ZIZHAN_HFI_BUFFER_RAW && pkt_port == ZIZHAN_HFI_PORT_RAW) {
                if (b.index >= ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS) {
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                const int slot_zc = (ms->raw_slot_override_iova[b.index] != 0u) ? 1 : 0;
                if (!slot_zc && b.index >= ly->raw_slot_cap) {
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                const uint32_t exp_iova =
                    slot_zc ? ms->raw_slot_override_iova[b.index] : ly->raw[b.index].iova;
                const uint32_t cap =
                    slot_zc ? ms->raw_slot_override_bytes[b.index] : ly->raw[b.index].alloc_bytes;
                if (b.base_address != (uint64_t)exp_iova ||
                    b.data_offset > cap || b.data_size > cap - b.data_offset) {
                    return ZIZHAN_VPU_DEC_ERR_BUF_BOUNDS;
                }
                ms->raw_slot_in_fw[b.index] = 0u;
                if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) != 0u) {
                    st->drain_last_seen = 1;
                    ms->drain_completed = 1;
                    ms->drain_inflight = 0;
                }
                if (b.data_size > 0u) {
                    if (raw_corrupt || raw_overflow || raw_noshow ||
                        (msg_pic_type & ZIZHAN_HFI_PICTURE_NOSHOW) != 0u ||
                        ms->ready_count >= ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS) {
                        zizhan_vpu_multi_note_frame_dropped(ms, b.timestamp);
                        ms->raw_slot_requeue_pending[b.index] = 1u;
                    } else {
                        ZizhanVpuReadyFrame *rf = &ms->ready_fifo[ms->ready_tail];
                        rf->slot = b.index;
                        rf->data_offset = b.data_offset;
                        rf->data_size = b.data_size;
                        rf->hfi_flags = b.flags;
                        rf->pic_type = msg_pic_type;
                        rf->hw_tag = b.timestamp;
                        rf->src_width = st->src_width;
                        rf->src_height = st->src_height;
                        rf->dst_width = st->dst_width;
                        rf->dst_height = st->dst_height;
                        rf->crop_left = st->crop_left;
                        rf->crop_top = st->crop_top;
                        rf->crop_width = st->crop_width;
                        rf->crop_height = st->crop_height;
                        rf->bound_sid = slot_zc ? ms->raw_slot_override_sid[b.index] : 0u;
                        rf->is_zero_copy = slot_zc ? 1u : 0u;
                        if (slot_zc) {
                            ms->raw_slot_override_iova[b.index] = 0u;
                            ms->raw_slot_override_bytes[b.index] = 0u;
                            ms->raw_slot_override_sid[b.index] = 0u;
                        }
                        ms->ready_tail = (ms->ready_tail + 1u) % ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS;
                        ms->ready_count++;
                        st->output_done = 1;
                    }
                } else {
                    if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_LAST) == 0u &&
                        (raw_corrupt || raw_overflow || raw_noshow ||
                         (msg_pic_type & ZIZHAN_HFI_PICTURE_NOSHOW) != 0u)) {
                        zizhan_vpu_multi_note_frame_dropped(ms, b.timestamp);
                    }
                    ms->raw_slot_requeue_pending[b.index] = 1u;
                }
            } else if ((b.flags & ZIZHAN_HFI_BUF_FW_FLAG_RELEASE_DONE) != 0u) {
                st->release_done_count++;
            }
        }
        off += pkt_sz;
    }
    return ZIZHAN_VPU_DEC_OK;
}

/* [P1-2] Drains global ZIZHAN_IRIS_MSG_Q and routes each HFI message by hdr_sid to the owning
 * session (broadcasting hdr_sid == 0 and SYSTEM_ERROR messages to all active sessions). */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_dispatch_msg_queue(
    volatile uint8_t *uc_va,
    uint8_t *scratch_msg,
    uint32_t scratch_cap,
    ZizhanVpuMultiSession *const *sessions,
    const ZizhanVpuMultiLayout *const *layouts,
    uint32_t slot_count) {
    if (!uc_va || !scratch_msg || scratch_cap < 64u || !sessions || !layouts) {
        return ZIZHAN_VPU_DEC_ERR_ARG;
    }
    int first_sys_err = ZIZHAN_VPU_DEC_OK;
    for (uint32_t drain = 0u; drain < 64u; ++drain) {
        const int msg_len = zizhan_vpu_queue_read(
            uc_va, ZIZHAN_IRIS_MSG_Q, scratch_msg, scratch_cap);
        if (msg_len == 0) {
            break;
        }
        if (msg_len < 0 || !zizhan_vpu_hfi_session_msg_valid(scratch_msg, (uint32_t)msg_len)) {
            for (uint32_t j = 0u; j < slot_count; ++j) {
                if (sessions[j]) {
                    sessions[j]->last_parse_err = ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
                }
            }
            return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
        }
        const uint32_t msg_sz = zizhan_vpu_le32_get(scratch_msg + 0x00u);
        const uint32_t hdr_sid = zizhan_vpu_le32_get(scratch_msg + 0x04u);
        const uint32_t num_pkts = zizhan_vpu_le32_get(scratch_msg + 0x1cu);
        int is_broadcast = (hdr_sid == 0u) ? 1 : 0;
        uint32_t off = 32u;
        for (uint32_t p = 0u; p < num_pkts && off < msg_sz; ++p) {
            const uint8_t *pk = scratch_msg + off;
            const uint32_t pkt_sz = zizhan_vpu_le32_get(pk + 0x00u);
            const uint32_t pkt_type = zizhan_vpu_le32_get(pk + 0x04u);
            const uint32_t pkt_flags = zizhan_vpu_le32_get(pk + 0x08u);
            if ((pkt_flags & ZIZHAN_HFI_FW_FLAGS_SYSTEM_ERROR) != 0u ||
                (pkt_type > ZIZHAN_HFI_SYSTEM_ERROR_BEGIN &&
                 pkt_type < ZIZHAN_HFI_SYSTEM_ERROR_END)) {
                is_broadcast = 1;
                break;
            }
            off += pkt_sz;
        }
        if (is_broadcast) {
            for (uint32_t j = 0u; j < slot_count; ++j) {
                if (sessions[j] && layouts[j]) {
                    const int pr = zizhan_vpu_multi_parse_msg(
                        scratch_msg, (uint32_t)msg_len, layouts[j], sessions[j]);
                    if (pr != ZIZHAN_VPU_DEC_OK) {
                        if (sessions[j]->last_parse_err == ZIZHAN_VPU_DEC_OK) {
                            sessions[j]->last_parse_err = pr;
                        }
                        if (first_sys_err == ZIZHAN_VPU_DEC_OK) {
                            first_sys_err = pr;
                        }
                    }
                }
            }
        } else {
            for (uint32_t j = 0u; j < slot_count; ++j) {
                if (sessions[j] && layouts[j] && sessions[j]->hfi.session_id == hdr_sid) {
                    const int pr = zizhan_vpu_multi_parse_msg(
                        scratch_msg, (uint32_t)msg_len, layouts[j], sessions[j]);
                    if (pr != ZIZHAN_VPU_DEC_OK &&
                        sessions[j]->last_parse_err == ZIZHAN_VPU_DEC_OK) {
                        sessions[j]->last_parse_err = pr;
                    }
                    break;
                }
            }
        }
    }
    return first_sys_err;
}

/* Shared Iris2 WRAPPER_INTR_STATUS handler for GIC INTID 206 ISR, Step 8 SYS_INIT & session polls:
 *   - Writes 1u to CPU_CS_A2HSOFTINTCLR iff BIT(2) (A2H) is asserted;
 *   - Treats ONLY BIT(3) (A2HWD) as a hardware watchdog fault (0x05000001), masking BIT(3) and
 *     ~0xCu at WRAPPER_INTR_MASK to suppress level-triggered IRQ storms;
 *   - Never misclassifies benign VCODEC/sub-block status bits (~0xCu) as SYS_ERROR, while
 *     re-enforcing ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK (~0xCu) if WRAPPER_INTR_MASK ever drifted;
 *   - Returns 1 iff BIT(3) (A2HWD) fired, else 0. */
ZIZHAN_VPU_INLINE int zizhan_vpu_handle_wrapper_intr(const ZizhanVpuMmioOps *vidc_io) {
    const uint32_t intr = vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_STATUS);
    if ((intr & ZIZHAN_VPU_WRAPPER_INTR_A2H) != 0u) {
        vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_CPU_CS_A2HSOFTINTCLR, 1u);
    }
    if ((intr & ZIZHAN_VPU_WRAPPER_INTR_A2HWD) != 0u) {
        const uint32_t cur_mask = vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
        vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK,
                         cur_mask | ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK | ZIZHAN_VPU_WRAPPER_INTR_A2HWD);
        (void)vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
        return 1;
    }
    if ((intr & ~ZIZHAN_VPU_WRAPPER_INTR_HOST_UNMASK) != 0u) {
        const uint32_t cur_mask = vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
        if ((cur_mask & ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK) != ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK) {
            vidc_io->write32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK,
                             cur_mask | ZIZHAN_VPU_WRAPPER_INTR_HOST_MASK);
            (void)vidc_io->read32(vidc_io->context, ZIZHAN_VPU_REG_WRAPPER_INTR_MASK);
        }
    }
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_poll(const ZizhanVpuMultiIo *io,
                                            const ZizhanVpuMultiLayout *ly,
                                            ZizhanVpuMultiSession *ms) {
    if (io->watchdog_fired && io->watchdog_fired(io->status_ctx) != 0) {
        ms->hfi.sys_error = 1;
        ms->hfi.hfi_error_code = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
        return ZIZHAN_VPU_DEC_ERR_SYS_ERR;
    }
    if (zizhan_vpu_handle_wrapper_intr(&io->vidc_io) != 0) {
        ms->hfi.sys_error = 1;
        ms->hfi.hfi_error_code = ZIZHAN_HFI_SYS_ERROR_WD_TIMEOUT;
        return ZIZHAN_VPU_DEC_ERR_SYS_ERR;
    }
    if (io->poll_dispatch) {
        const int drc = io->poll_dispatch(io->dispatch_ctx);
        if (ms->last_parse_err != ZIZHAN_VPU_DEC_OK) {
            const int err = ms->last_parse_err;
            ms->last_parse_err = ZIZHAN_VPU_DEC_OK;
            return err;
        }
        if (drc != ZIZHAN_VPU_DEC_OK && ms->hfi.sys_error) {
            return drc;
        }
        return ZIZHAN_VPU_DEC_OK;
    }
    for (uint32_t drain = 0u; drain < 32u; ++drain) {
        const int msg_len = zizhan_vpu_queue_read(
            io->uc_va, ZIZHAN_IRIS_MSG_Q, ms->hfi.msg_buf, sizeof(ms->hfi.msg_buf));
        if (msg_len == 0) {
            break;
        }
        if (msg_len < 0) {
            return ZIZHAN_VPU_DEC_ERR_HFI_PROTO;
        }
        const int pr = zizhan_vpu_multi_parse_msg(ms->hfi.msg_buf, (uint32_t)msg_len, ly, ms);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return pr;
        }
    }
    return ZIZHAN_VPU_DEC_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_sleep_aborted(const ZizhanVpuMultiIo *io) {
    if (io && io->sleep_in_progress && io->sleep_in_progress(io->status_ctx) != 0) {
        return 1;
    }
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_owner_aborted(const ZizhanVpuMultiIo *io) {
    if (io && io->owner_aborted && io->owner_aborted(io->owner_abort_ctx) != 0) {
        return 1;
    }
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_wait_flag(const ZizhanVpuMultiIo *io,
                                                 const ZizhanVpuMultiLayout *ly,
                                                 ZizhanVpuMultiSession *ms,
                                                 const int *flag,
                                                 uint32_t polls) {
    for (uint32_t i = 0u; i < polls; ++i) {
        const int pr = zizhan_vpu_multi_poll(io, ly, ms);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return pr;
        }
        if (*flag != 0) {
            return ZIZHAN_VPU_DEC_OK;
        }
        if (zizhan_vpu_multi_sleep_aborted(io) || zizhan_vpu_multi_owner_aborted(io)) {
            return ZIZHAN_VPU_DEC_ERR_TIMEOUT;
        }
        io->poll_pause_us(io->pause_ctx, 2000u);
    }
    return ZIZHAN_VPU_DEC_ERR_TIMEOUT;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_wait_fail_status(const ZizhanVpuMultiIo *io, int wrc) {
    if (wrc == ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    if (wrc != ZIZHAN_VPU_DEC_ERR_TIMEOUT) {
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    if (zizhan_vpu_multi_owner_aborted(io)) {
        return ZIZHAN_VPU_STATUS_ERR_ABORTED;
    }
    if (zizhan_vpu_multi_sleep_aborted(io)) {
        return ZIZHAN_VPU_STATUS_ERR_SLEEPING;
    }
    return ZIZHAN_VPU_STATUS_ERR_TIMEOUT;
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_slot_in_ready_fifo(const ZizhanVpuMultiSession *ms,
                                                          uint32_t slot) {
    for (uint32_t i = 0u; i < ms->ready_count; ++i) {
        const uint32_t idx = (ms->ready_head + i) % ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS;
        if (ms->ready_fifo[idx].is_zero_copy == 0u && ms->ready_fifo[idx].slot == slot) {
            return 1;
        }
    }
    return 0;
}

/* Re-queues a free PORT_RAW NV12 slot (either zero-copy MiniIOSurface override or internal raw) */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_requeue_raw_slot(const ZizhanVpuMultiIo *io,
                                                        const ZizhanVpuMultiLayout *ly,
                                                        volatile uint8_t *decode_va,
                                                        ZizhanVpuMultiSession *ms,
                                                        uint32_t slot) {
    if (slot >= ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS || ms->raw_slot_in_fw[slot] != 0u) {
        return ZIZHAN_VPU_DEC_OK;
    }
    if (ms->raw_slot_override_iova[slot] == 0u && zizhan_vpu_multi_slot_in_ready_fifo(ms, slot)) {
        /* Preserve unpopped internal NV12 pixels until zizhan_vpu_multi_pop_ready consumes them */
        return ZIZHAN_VPU_DEC_OK;
    }
    const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(ms->hfi.dst_width, ms->hfi.dst_height);
    if (raw_sz == 0u) {
        return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
    }
    if (ms->raw_slot_override_iova[slot] != 0u) {
        if (raw_sz > ms->raw_slot_override_bytes[slot]) {
            return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
        }
        const int rc = zizhan_vpu_dec_send_buffer(
            io->uc_va, &ms->hfi, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_RAW,
            slot, ms->raw_slot_override_iova[slot], raw_sz, 0u, 0u, 0ULL, 0);
        if (rc == ZIZHAN_VPU_DEC_OK) {
            ms->raw_slot_in_fw[slot] = 1u;
            ms->raw_slot_requeue_pending[slot] = 0u;
            ms->raw_slot_registered_iova[slot] = ms->raw_slot_override_iova[slot];
        }
        return rc;
    }
    if (ms->zero_copy_mode != 0 || slot >= ly->raw_slot_cap) {
        /* Wait until caller binds a fresh MiniIOSurface IOVA (or ignore ZC-only slot >= raw_slot_cap) */
        return ZIZHAN_VPU_DEC_OK;
    }
    if (raw_sz > ly->raw[slot].alloc_bytes) {
        return ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM;
    }
    zizhan_vpu_nv12_fill_sentinel(
        decode_va + ly->raw[slot].backing_offset, raw_sz, ZIZHAN_VPU_DEC_SENTINEL_BYTE);
    const int rc = zizhan_vpu_dec_send_buffer(
        io->uc_va, &ms->hfi, io->io_header_id, io->io_packet_id,
        ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_RAW,
        slot, ly->raw[slot].iova, raw_sz, 0u, 0u, 0ULL, 0);
    if (rc == ZIZHAN_VPU_DEC_OK) {
        ms->raw_slot_in_fw[slot] = 1u;
        ms->raw_slot_requeue_pending[slot] = 0u;
        ms->raw_slot_registered_iova[slot] = ly->raw[slot].iova;
    }
    return rc;
}

/* Binds a mapped MiniIOSurface IOVA to a free PORT_RAW slot (and submits immediately if started).
 * [VPU-05 R2] Pins each surf_iova to a stable HFI_BUFFER_RAW b.index across the entire PORT_RAW
 * epoch: SM8475 vpu20_4v.mbn (dx_h264Dec_SetBuffers@0x044a04 + VBUF_AttachBuf@0x0d6d44) tracks
 * attached output buffers in DYN_DPB[b.index] and VBUF_TRACK by base_address; submitting a recycled
 * surf_iova under a different b.index while its old b.index still holds surf_iova triggers
 * 'VBUF_TRACK: attach buffer duplicated' -> HFI_ERR_SESSION (-12911)! */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_bind_zc_slot(ZizhanVpuMultiSession *ms,
                                                    const ZizhanVpuMultiIo *io,
                                                    const ZizhanVpuMultiLayout *ly,
                                                    volatile uint8_t *decode_va,
                                                    uint32_t surf_iova,
                                                    uint32_t surf_bytes,
                                                    uint32_t surf_sid,
                                                    uint32_t *out_slot) {
    if (!ms || !io || !ly || surf_sid == 0u ||
        !zizhan_vpu_iova_range_valid(surf_iova, surf_bytes)) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    uint32_t chosen = 0xffffffffu;
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
        if (ms->raw_slot_registered_iova[i] == surf_iova) {
            if (ms->raw_slot_in_fw[i] != 0u || ms->raw_slot_override_iova[i] != 0u) {
                return ZIZHAN_VPU_STATUS_ERR_BUSY;
            }
            chosen = i;
            break;
        }
    }
    if (chosen == 0xffffffffu) {
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
            if (ms->raw_slot_registered_iova[i] == 0u &&
                ms->raw_slot_in_fw[i] == 0u &&
                ms->raw_slot_override_iova[i] == 0u) {
                chosen = i;
                break;
            }
        }
    }
    if (chosen == 0xffffffffu) {
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
            if (ms->raw_slot_in_fw[i] == 0u && ms->raw_slot_override_iova[i] == 0u) {
                chosen = i;
                break;
            }
        }
    }
    if (chosen == 0xffffffffu) {
        return ZIZHAN_VPU_STATUS_ERR_BUSY;
    }
    const uint32_t prev_reg = ms->raw_slot_registered_iova[chosen];
    ms->zero_copy_mode = 1;
    ms->raw_slot_registered_iova[chosen] = surf_iova;
    ms->raw_slot_override_iova[chosen] = surf_iova;
    ms->raw_slot_override_bytes[chosen] = surf_bytes;
    ms->raw_slot_override_sid[chosen] = surf_sid;
    if (out_slot) {
        *out_slot = chosen;
    }
    if (ms->hfi.output_started && !ms->dynamic_ipsc_pending) {
        if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, chosen) != ZIZHAN_VPU_DEC_OK) {
            ms->raw_slot_registered_iova[chosen] = prev_reg;
            ms->raw_slot_override_iova[chosen] = 0u;
            ms->raw_slot_override_bytes[chosen] = 0u;
            ms->raw_slot_override_sid[chosen] = 0u;
            return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }
    return ZIZHAN_VPU_STATUS_OK;
}

/* [P0-4] Transitions an active zero-copy session back to internal PORT_RAW DMA buffers without
 * starving PORT_RAW: leaves any in-flight zero-copy slots untouched until firmware returns them,
 * clears zero_copy_mode, and immediately queues internal ly->raw[slot] buffers into all free slots! */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_disable_zero_copy(ZizhanVpuMultiSession *ms,
                                                         const ZizhanVpuMultiIo *io,
                                                         const ZizhanVpuMultiLayout *ly,
                                                         volatile uint8_t *decode_va) {
    if (!ms || !io || !ly || !decode_va) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    ms->zero_copy_mode = 0;
    if (!ms->hfi.output_started || ms->dynamic_ipsc_pending) {
        return ZIZHAN_VPU_STATUS_OK;
    }
    int rang = 0;
    for (uint32_t s = 0u; s < ly->raw_slot_cap; ++s) {
        if (ms->raw_slot_in_fw[s] == 0u && ms->raw_slot_override_iova[s] == 0u) {
            ms->raw_slot_requeue_pending[s] = 0u;
            if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, s) == ZIZHAN_VPU_DEC_OK) {
                rang = 1;
            }
        }
    }
    if (rang) {
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }
    return ZIZHAN_VPU_STATUS_OK;
}

ZIZHAN_VPU_INLINE void zizhan_vpu_multi_reclaim_orphan_raw_slots(const ZizhanVpuMultiIo *io,
                                                                 const ZizhanVpuMultiLayout *ly,
                                                                 volatile uint8_t *decode_va,
                                                                 ZizhanVpuMultiSession *ms) {
    if (!ms->hfi.output_started || ms->dynamic_ipsc_pending) {
        return;
    }
    int rang = 0;
    for (uint32_t s = 0u; s < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++s) {
        if (ms->raw_slot_requeue_pending[s] != 0u) {
            ms->raw_slot_requeue_pending[s] = 0u;
            if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, s) == ZIZHAN_VPU_DEC_OK) {
                rang = 1;
            }
        }
    }
    if (rang) {
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_multi_all_frames_accounted(const ZizhanVpuMultiSession *ms) {
    if (!ms) {
        return 1;
    }
    if (ms->frames_in <= (ms->frames_out + ms->frames_dropped) &&
        ms->hfi.input_done_count >= 0 &&
        (uint64_t)ms->hfi.input_done_count >= ms->frames_in) {
        return 1;
    }
    return 0;
}

/* [P1-R2-1] True when no input/output frames are in flight in VPU firmware, so 'dfin' / Flush(DRAIN)
 * can complete immediately without issuing HFI_CMD_DRAIN (matching UniXNU-sheng VtHost.cpp:1309). */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_drain_already_idle(const ZizhanVpuMultiSession *ms) {
    if (!ms || !ms->configured || !ms->hfi.input_started || !ms->hfi.output_started) {
        if (ms && ms->configured && ms->hfi.input_started && ms->hfi.ipsc_received != 0 &&
            (ms->dynamic_ipsc_pending != 0 || ms->drain_inflight != 0 ||
             !zizhan_vpu_multi_all_frames_accounted(ms))) {
            return 0;
        }
        return 1;
    }
    if (ms->dynamic_ipsc_pending != 0) {
        return 0;
    }
    if (!ms->drain_inflight &&
        ms->ready_count == 0u &&
        zizhan_vpu_multi_all_frames_accounted(ms)) {
        return 1;
    }
    return 0;
}

/* Stage 1a: HFI_CMD_OPEN */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_open(ZizhanVpuMultiSession *ms,
                                            uint32_t session_id,
                                            uint32_t abi_codec,
                                            uint32_t init_w,
                                            uint32_t init_h,
                                            uint32_t flags,
                                            const ZizhanVpuMultiIo *io,
                                            const ZizhanVpuMultiLayout *ly) {
    if (!ms || !io || !ly || session_id == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (abi_codec != ZIZHAN_VPU_CODEC_H264 && abi_codec != ZIZHAN_VPU_CODEC_HEVC) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    const uint32_t src_align = (abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 32u : 16u;
    zizhan_vpu_mem_zero_local(ms, sizeof(*ms));
    ms->abi_codec = abi_codec;
    ms->output_order = ((flags & ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER) != 0u)
                           ? ZIZHAN_VPU_ORDER_DECODE
                           : ZIZHAN_VPU_ORDER_DISPLAY;
    ms->zero_copy_mode = ((flags & ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE) != 0u) ? 1 : 0;
    ms->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    ms->next_hw_tag = 1000ULL;

    ZizhanVpuDecodeState *st = &ms->hfi;
    st->session_id = session_id;
    st->src_width = zizhan_vpu_align_u32(init_w, src_align);
    st->src_height = zizhan_vpu_align_u32(init_h, src_align);
    st->dst_width = zizhan_vpu_align_u32(st->src_width, 128u);
    st->dst_height = zizhan_vpu_align_u32(st->src_height, 32u);
    st->crop_left = 0u;
    st->crop_top = 0u;
    st->crop_width = init_w;
    st->crop_height = init_h;
    st->output_min_count = ZIZHAN_VPU_DEC_MIN_OUTPUT_COUNT;
    zizhan_vpu_multi_init_subcr_defaults(ms);

    const int rc = zizhan_vpu_dec_send_u32(
        io->uc_va, st, 0u, io->io_header_id, io->io_packet_id,
        ZIZHAN_HFI_CMD_OPEN,
        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
        ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, st->session_id);
    if (rc != ZIZHAN_VPU_DEC_OK) {
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    {
        const int wrc = zizhan_vpu_multi_wait_flag(io, ly, ms, &st->open_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
    }
    st->session_opened = 1;
    return ZIZHAN_VPU_STATUS_OK;
}

/* Stage 1b: Configure NAL format/extradata + HFI Stage 1 properties + START(PORT_BITSTREAM) */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_configure(ZizhanVpuMultiSession *ms,
                                                 const ZizhanVpuConfigArgs *cfg,
                                                 const ZizhanVpuMultiIo *io,
                                                 const ZizhanVpuMultiLayout *ly,
                                                 volatile uint8_t *decode_va,
                                                 uint32_t *out_min_buffers) {
    if (!ms || !ms->hfi.session_opened || ms->configured || !cfg || !io || !ly || !decode_va) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_STATE;
    }
    if (cfg->abi_version != ZIZHAN_VPU_ABI_VERSION) {
        return ZIZHAN_VPU_STATUS_ERR_ABI;
    }
    if (cfg->pixel_format != 0u &&
        cfg->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_VIDEO &&
        cfg->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_FULL) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    if (cfg->output_order > ZIZHAN_VPU_ORDER_DECODE) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    const int is_hevc = (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 1 : 0;
    const uint32_t src_align = is_hevc ? 32u : 16u;
    if (cfg->width != 0u || cfg->height != 0u) {
        if (cfg->width < ZIZHAN_VPU_MIN_DIM || cfg->width > ly->max_coded_width ||
            cfg->height < ZIZHAN_VPU_MIN_DIM || cfg->height > ly->max_coded_height ||
            (cfg->width & 1u) != 0u || (cfg->height & 1u) != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
        }
        ms->hfi.src_width = zizhan_vpu_align_u32(cfg->width, src_align);
        ms->hfi.src_height = zizhan_vpu_align_u32(cfg->height, src_align);
        ms->hfi.dst_width = zizhan_vpu_align_u32(ms->hfi.src_width, 128u);
        ms->hfi.dst_height = zizhan_vpu_align_u32(ms->hfi.src_height, 32u);
        ms->hfi.crop_width = cfg->width;
        ms->hfi.crop_height = cfg->height;
        zizhan_vpu_multi_init_subcr_defaults(ms);
    }

    const int nrc = zizhan_vpu_nal_configure(
        &ms->nal, ms->abi_codec, cfg->nal_format, cfg->extradata, cfg->extradata_bytes);
    if (nrc != ZIZHAN_VPU_STATUS_OK) {
        return nrc;
    }
    ms->output_order = cfg->output_order;
    if (cfg->pixel_format != 0u) {
        ms->pixel_format = cfg->pixel_format;
    }

    /* Zero internal/DPB backing & fill RAW slots with 0xA5 sentinel */
    zizhan_vpu_wc_zero(decode_va, ly->raw[0].backing_offset);
    for (uint32_t i = 0u; i < ly->raw_slot_cap; ++i) {
        zizhan_vpu_nv12_fill_sentinel(
            decode_va + ly->raw[i].backing_offset,
            ly->raw[i].alloc_bytes,
            ZIZHAN_VPU_DEC_SENTINEL_BYTE);
    }

    const uint32_t hfi_codec =
        is_hevc ? ZIZHAN_HFI_CODEC_DECODE_HEVC : ZIZHAN_HFI_CODEC_DECODE_AVC;
    const uint32_t persist_sz =
        is_hevc ? zizhan_vpu_h265d_persist_size() : zizhan_vpu_h264d_persist_size();
    if (persist_sz > ly->persist.alloc_bytes) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }

    ZizhanVpuDecodeState *st = &ms->hfi;
    int rc = zizhan_vpu_dec_send_u32(
        io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
        ZIZHAN_HFI_PROP_CODEC, ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_NONE, hfi_codec);
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_DEC_DEFAULT_HEADER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, 0u);
    }
    if (rc == ZIZHAN_VPU_DEC_OK && ms->output_order == ZIZHAN_VPU_ORDER_DECODE) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, 1u);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.bitstream_resolution);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32x2(
            io->uc_va, st, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
            ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.crop_offsets[0], st->src_subcr.crop_offsets[1]);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.bit_depth);
    }
    if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_CODED_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.coded_frames);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.fw_min_count);
    }
    if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.pic_order_cnt);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.profile);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.level);
    }
    if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.tier);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_BITSTREAM, st->src_subcr.color_info);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.profile);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.level);
    }
    if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.tier);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
            zizhan_vpu_dec_stage_for_res(st->src_width, st->src_height));
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_VPP_PIPES);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_DEC_START_FROM_RAP_FRAME, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_BITSTREAM, 1u);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_buffer(
            io->uc_va, st, io->io_header_id, io->io_packet_id, ZIZHAN_HFI_PORT_NONE,
            ZIZHAN_HFI_BUFFER_PERSIST, 0u, ly->persist.iova,
            persist_sz, 0u, 0u, 0ULL, 0);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        ms->active_bank = 0u;
        rc = zizhan_vpu_multi_queue_internals(
            io->uc_va, ms, ly, 0u, 0, io->io_header_id, io->io_packet_id);
    }

    {
        const uint32_t in_psc_avc[9] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_CODED_FRAMES,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t in_psc_hevc[8] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_TIER,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t in_sub_props[1] = {ZIZHAN_HFI_PROP_NO_OUTPUT};
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE,
                is_hevc ? in_psc_hevc : in_psc_avc,
                is_hevc ? 8u : 9u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_MODE_PROPERTY, in_sub_props, 1u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_pkt(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_CMD_START,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u);
        }
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    {
        const int wrc = zizhan_vpu_multi_wait_flag(
            io, ly, ms, &st->start_bitstream_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
    }
    st->input_started = 1;
    ms->configured = 1;
    if (out_min_buffers) {
        *out_min_buffers = ly->raw_slot_cap;
    }
    return ZIZHAN_VPU_STATUS_OK;
}

/* [VPU-05] Stops PORT_RAW on a zero-copy DynamicIpsc transition so the caller can safely unmap
 * old-resolution MiniIOSurface SMMU entries, return held surfaces via Dfub, send a new Dpba, and
 * bind fresh new-resolution MiniIOSurface slots before zizhan_vpu_multi_setup_output(..., 1) runs! */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ZizhanVpuMultiSession *ms,
                                                                   const ZizhanVpuMultiIo *io,
                                                                   const ZizhanVpuMultiLayout *ly,
                                                                   ZizhanVpuDecodeOut *out) {
    if (!ms || !io || !ly || !out) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    ZizhanVpuDecodeState *st = &ms->hfi;
    if (st->output_started) {
        st->stop_raw_acked = 0;
        const int rc = zizhan_vpu_dec_send_pkt(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_CMD_STOP,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        const int wrc = zizhan_vpu_multi_wait_flag(
            io, ly, ms, &st->stop_raw_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
        st->output_started = 0;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
        ms->raw_slot_in_fw[i] = 0u;
        ms->raw_slot_requeue_pending[i] = 0u;
        ms->raw_slot_registered_iova[i] = 0u;
        if (ms->raw_slot_override_sid[i] != 0u &&
            ms->aborted_zc_count < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS) {
            ms->aborted_zc_sids[ms->aborted_zc_count++] = ms->raw_slot_override_sid[i];
        }
        ms->raw_slot_override_iova[i] = 0u;
        ms->raw_slot_override_bytes[i] = 0u;
        ms->raw_slot_override_sid[i] = 0u;
    }
    /* Keep zero_copy_mode = 1, st->ipsc_received = 1, and ms->dynamic_ipsc_pending = 0 (since
     * st->output_started == 0 will enter zizhan_vpu_multi_setup_output(..., had_ipsc=1) on resume!) */
    ms->dynamic_ipsc_pending = 0;
    out->status = ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE;
    out->coded_width = st->dst_width;
    out->coded_height = st->dst_height;
    out->crop_left = st->crop_left;
    out->crop_top = st->crop_top;
    out->crop_width = st->crop_width;
    out->crop_height = st->crop_height;
    return ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE;
}

/* Stage 3 / DynamicIpsc output port setup & Bank0 <-> Bank1 transition */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_setup_output(ZizhanVpuMultiSession *ms,
                                                    const ZizhanVpuMultiIo *io,
                                                    const ZizhanVpuMultiLayout *ly,
                                                    volatile uint8_t *decode_va,
                                                    int had_ipsc) {
    ZizhanVpuDecodeState *st = &ms->hfi;
    int rc = ZIZHAN_VPU_DEC_OK;

    if (st->output_started) {
        /* DynamicIpsc: stop PORT_RAW before reconfiguring */
        st->stop_raw_acked = 0;
        rc = zizhan_vpu_dec_send_pkt(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_CMD_STOP,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        const int wrc = zizhan_vpu_multi_wait_flag(
            io, ly, ms, &st->stop_raw_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
        st->output_started = 0;
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
            ms->raw_slot_in_fw[i] = 0u;
            ms->raw_slot_requeue_pending[i] = 0u;
            ms->raw_slot_registered_iova[i] = 0u;
        }
    }

    const uint32_t prev_bank = ms->active_bank;
    const uint32_t next_bank = (prev_bank ^ 1u);
    if (had_ipsc) {
        /* [VPU-05 R2] SM8475 vpu20_4v.mbn vDec_QBuf@0x036a01 ('Release buffer %x addr %x received,
         * actual releasing is delayed') defers internal BIN/COMV/NON_COMV/LINE release while
         * PORT_BITSTREAM is paused in FirstIpsc/DynamicIpsc until vDec_Resume_c2@0x035c07
         * ('Releasing delay internal buffer %x addr %x' on HFI_CMD_RESUME)! Never block waiting
         * for release_cmd_ack_count < 4 before HFI_CMD_RESUME (which caused the 250 ms idx=0
         * -12911 timeout); Bank0 <-> Bank1 ping-pong uses disjoint IOVAs, and RESUME detaches
         * prev_bank before attaching next_bank synchronously before resume_acked! */
        const int had_prev_bank = st->bank_queued[prev_bank];
        rc = zizhan_vpu_multi_queue_internals(
            io->uc_va, ms, ly, prev_bank, 1 /* release */, io->io_header_id, io->io_packet_id);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        if (had_prev_bank) {
            io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
                return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            }
        }
    }

    rc = zizhan_vpu_dec_send_u32(
        io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
        ZIZHAN_HFI_PROP_COLOR_FORMAT, ZIZHAN_HFI_HOST_FLAGS_NONE,
        ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_COLOR_FMT_NV12);
    if (rc == ZIZHAN_VPU_DEC_OK && ms->output_order == ZIZHAN_VPU_ORDER_DECODE) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_DECODE_ORDER_OUTPUT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, 1u);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        const uint32_t y_ss = (st->dst_width << 16) | st->dst_height;
        const uint32_t uv_ss = (st->dst_width << 16) | (st->dst_height / 2u);
        rc = zizhan_vpu_dec_send_u32x2(
            io->uc_va, st, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_LINEAR_STRIDE_SCANLINE, ZIZHAN_HFI_PAYLOAD_64_PACKED,
            ZIZHAN_HFI_PORT_RAW, y_ss, uv_ss);
    }
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_BUFFER_HOST_MAX_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_DEFAULT_HOST_MAX_BUF_COUNT);
    }

    st->subscribe_raw_ack_count = 0;
    {
        const int is_hevc = (ms->abi_codec == ZIZHAN_VPU_CODEC_HEVC) ? 1 : 0;
        const uint32_t out_psc_avc[9] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_CODED_FRAMES,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t out_psc_hevc[8] = {
            ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION,
            ZIZHAN_HFI_PROP_CROP_OFFSETS,
            ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH,
            ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT,
            ZIZHAN_HFI_PROP_PROFILE,
            ZIZHAN_HFI_PROP_LEVEL,
            ZIZHAN_HFI_PROP_TIER,
            ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO
        };
        const uint32_t out_sub_avc[2] = {
            ZIZHAN_HFI_PROP_PICTURE_TYPE,
            ZIZHAN_HFI_PROP_CABAC_SESSION
        };
        const uint32_t out_sub_hevc[1] = {
            ZIZHAN_HFI_PROP_PICTURE_TYPE
        };
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_MODE_PORT_SETTINGS_CHANGE,
                is_hevc ? out_psc_hevc : out_psc_avc,
                is_hevc ? 8u : 9u);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_BITSTREAM_RESOLUTION, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.bitstream_resolution);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32x2(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_CROP_OFFSETS, ZIZHAN_HFI_PAYLOAD_64_PACKED,
                ZIZHAN_HFI_PORT_RAW, st->src_subcr.crop_offsets[0], st->src_subcr.crop_offsets[1]);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_LUMA_CHROMA_BIT_DEPTH, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.bit_depth);
        }
        if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_CODED_FRAMES, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.coded_frames);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_BUFFER_FW_MIN_OUTPUT_COUNT, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.fw_min_count);
        }
        if (!is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_PIC_ORDER_CNT_TYPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_RAW, st->src_subcr.pic_order_cnt);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_PROFILE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.profile);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_LEVEL, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.level);
        }
        if (is_hevc && rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_TIER, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32_ENUM, ZIZHAN_HFI_PORT_RAW, st->src_subcr.tier);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_SIGNAL_COLOR_INFO, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_32_PACKED, ZIZHAN_HFI_PORT_RAW, st->src_subcr.color_info);
        }
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_subscribe_u32_list(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_MODE_PROPERTY,
                is_hevc ? out_sub_hevc : out_sub_avc,
                is_hevc ? 1u : 2u);
        }
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    for (uint32_t i = 0u; i < io->cmd_poll_limit && st->subscribe_raw_ack_count < 2; ++i) {
        const int pr = zizhan_vpu_multi_poll(io, ly, ms);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            return (pr == ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM)
                       ? ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED
                       : ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        if (st->subscribe_raw_ack_count >= 2) {
            break;
        }
        if (zizhan_vpu_multi_owner_aborted(io)) {
            return ZIZHAN_VPU_STATUS_ERR_ABORTED;
        }
        if (zizhan_vpu_multi_sleep_aborted(io)) {
            return ZIZHAN_VPU_STATUS_ERR_SLEEPING;
        }
        io->poll_pause_us(io->pause_ctx, 2000u);
    }
    if (st->subscribe_raw_ack_count < 2) {
        return zizhan_vpu_multi_wait_fail_status(io, ZIZHAN_VPU_DEC_ERR_TIMEOUT);
    }

    if (had_ipsc) {
        rc = zizhan_vpu_multi_queue_internals(
            io->uc_va, ms, ly, next_bank, 0 /* queue */, io->io_header_id, io->io_packet_id);
        if (rc != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
        }
        ms->active_bank = next_bank;
        rc = zizhan_vpu_dec_send_u32(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_PROP_STAGE, ZIZHAN_HFI_HOST_FLAGS_NONE,
            ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE,
            zizhan_vpu_dec_stage_for_res(st->src_width, st->src_height));
        if (rc == ZIZHAN_VPU_DEC_OK) {
            rc = zizhan_vpu_dec_send_u32(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PROP_PIPE, ZIZHAN_HFI_HOST_FLAGS_NONE,
                ZIZHAN_HFI_PAYLOAD_U32, ZIZHAN_HFI_PORT_NONE, ZIZHAN_VPU_VPP_PIPES);
        }
    }

    st->start_raw_acked = 0;
    if (rc == ZIZHAN_VPU_DEC_OK) {
        rc = zizhan_vpu_dec_send_pkt(
            io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
            ZIZHAN_HFI_CMD_START,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u);
    }
    if (rc != ZIZHAN_VPU_DEC_OK) {
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    {
        const int wrc = zizhan_vpu_multi_wait_flag(
            io, ly, ms, &st->start_raw_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
    }
    st->output_started = 1;

    const uint32_t dpb_sz = zizhan_vpu_h264d_dpb_qc08c_size(st->dst_width, st->dst_height);
    const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(st->dst_width, st->dst_height);
    const uint32_t dpb_slots = st->output_min_count;
    if (dpb_slots == 0u || dpb_slots > ly->dpb_slot_cap ||
        dpb_sz == 0u || dpb_sz > ly->dpb[0].alloc_bytes ||
        raw_sz == 0u || raw_sz > ly->raw[0].alloc_bytes) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    st->raw_buf_size = raw_sz;
    for (uint32_t i = 0u; i < dpb_slots; ++i) {
        if (zizhan_vpu_dec_send_buffer(
                io->uc_va, st, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_DPB,
                i, ly->dpb[i].iova, dpb_sz, 0u, 0u, 0ULL, 0) != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        st->queued_dpb_count = i + 1u;
    }
    st->queued_raw_count = 0u;
    for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
        if (ms->raw_slot_override_iova[i] != 0u && raw_sz > ms->raw_slot_override_bytes[i]) {
            /* [P0-4] DynamicIpsc grew resolution past pre-bound ZC surface: retire override to bounce */
            if (ms->raw_slot_override_sid[i] != 0u &&
                ms->aborted_zc_count < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS) {
                ms->aborted_zc_sids[ms->aborted_zc_count++] = ms->raw_slot_override_sid[i];
            }
            ms->raw_slot_registered_iova[i] = 0u;
            ms->raw_slot_override_iova[i] = 0u;
            ms->raw_slot_override_bytes[i] = 0u;
            ms->raw_slot_override_sid[i] = 0u;
            ms->zero_copy_mode = 0;
        }
        if (ms->raw_slot_override_iova[i] != 0u || i < ly->raw_slot_cap) {
            if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, i) != ZIZHAN_VPU_DEC_OK) {
                return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            }
            if (ms->raw_slot_in_fw[i] != 0u) {
                st->queued_raw_count++;
            }
        }
    }
    if (st->queued_raw_count == 0u && ms->zero_copy_mode != 0 && ly->raw_slot_cap > 0u) {
        /* [Gate B 6.0] Never start/resume PORT_RAW with 0 queued output buffers if guest pool
         * surface prefetch failed or timed out during FirstIpsc/DynamicIpsc: fall back cleanly
         * to internal PORT_RAW DMA buffers so firmware decode never stalls after HFI_CMD_RESUME! */
        ms->zero_copy_mode = 0;
        for (uint32_t i = 0u; i < ly->raw_slot_cap; ++i) {
            if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, i) != ZIZHAN_VPU_DEC_OK) {
                return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            }
            if (ms->raw_slot_in_fw[i] != 0u) {
                st->queued_raw_count++;
            }
        }
    }

    if (had_ipsc && st->input_paused) {
        st->resume_acked = 0;
        if (zizhan_vpu_dec_send_pkt(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_CMD_RESUME,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        const int wrc = zizhan_vpu_multi_wait_flag(
            io, ly, ms, &st->resume_acked, io->cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            return zizhan_vpu_multi_wait_fail_status(io, wrc);
        }
        st->input_paused = 0;
    } else {
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }
    ms->dynamic_ipsc_pending = 0;
    return ZIZHAN_VPU_STATUS_OK;
}

/* Pops one decoded frame from ready_fifo, copies into shared_raw_va (when provided),
 * fills ZizhanVpuDecodeOut, and immediately recycles the hardware PORT_RAW slot! */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_pop_ready(ZizhanVpuMultiSession *ms,
                                                 const ZizhanVpuMultiIo *io,
                                                 const ZizhanVpuMultiLayout *ly,
                                                 volatile uint8_t *decode_va,
                                                 uint8_t *shared_raw_va,
                                                 size_t shared_raw_cap,
                                                 ZizhanVpuDecodeOut *out) {
    if (ms->ready_count == 0u) {
        return 0;
    }
    const ZizhanVpuReadyFrame rf = ms->ready_fifo[ms->ready_head];
    ms->ready_head = (ms->ready_head + 1u) % ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS;
    ms->ready_count--;

    uint64_t fid = 0ULL;
    int64_t pts = 0LL;
    zizhan_vpu_pts_lookup(ms, rf.hw_tag, &fid, &pts);

    const uint32_t y_stride = zizhan_vpu_nv12_y_stride(rf.dst_width);
    const uint32_t uv_stride = zizhan_vpu_nv12_uv_stride(rf.dst_width);
    const uint32_t y_scan = zizhan_vpu_nv12_y_scanlines(rf.dst_height);
    const uint32_t uv_off = y_stride * y_scan;

    if (!rf.is_zero_copy && shared_raw_va && shared_raw_cap >= rf.data_size) {
        const volatile uint8_t *src =
            decode_va + ly->raw[rf.slot].backing_offset + rf.data_offset;
        zizhan_vpu_wc_read(shared_raw_va, src, rf.data_size);
    }

    if (out) {
        out->status = ZIZHAN_VPU_STATUS_OK;
        out->out_flags = ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT |
                         (rf.is_zero_copy ? ZIZHAN_VPU_OUT_FLAG_ZERO_COPY
                                          : ZIZHAN_VPU_OUT_FLAG_SHARED_RAW);
        if ((rf.pic_type & (ZIZHAN_HFI_PICTURE_IDR | ZIZHAN_HFI_PICTURE_I)) != 0u) {
            out->out_flags |= ZIZHAN_VPU_OUT_FLAG_KEYFRAME;
        }
        if (ms->dynamic_ipsc_pending != 0) {
            out->out_flags |= ZIZHAN_VPU_OUT_FLAG_DRC_PENDING;
        }
        out->out_frame_id = fid;
        out->out_pts_us = pts;
        out->coded_width = rf.dst_width;
        out->coded_height = rf.dst_height;
        out->crop_left = rf.crop_left;
        out->crop_top = rf.crop_top;
        out->crop_width = rf.crop_width;
        out->crop_height = rf.crop_height;
        out->y_stride = y_stride;
        out->uv_stride = uv_stride;
        out->uv_offset = uv_off;
        out->filled_bytes = rf.data_size;
        out->pic_type = rf.pic_type;
        out->reserved[0] = (uint64_t)rf.bound_sid;
        out->reserved[1] = (uint64_t)rf.slot;
    }

    ms->frames_out++;
    /* [P0-4] When zero_copy_mode == 0 (including mid-stream fallback after retiring an in-flight
     * ZC slot whose override was already cleared), recycle the slot into internal ly->raw[slot]! */
    if (ms->hfi.output_started && !ms->dynamic_ipsc_pending &&
        ms->zero_copy_mode == 0 && rf.slot < ly->raw_slot_cap) {
        if (zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, rf.slot) == ZIZHAN_VPU_DEC_OK) {
            io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        }
    }
    return 1;
}

/* Selector 2 core: submits one frame (converting AVCC/HVCC -> Annex-B into an available 1 MiB
 * input slot), drives FirstIpsc/DynamicIpsc if needed, and waits/polls for decoded output. */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_decode_frame(ZizhanVpuMultiSession *ms,
                                                    const ZizhanVpuDecodeArgs *args,
                                                    const uint8_t *user_bitstream,
                                                    uint8_t *annexb_scratch,
                                                    size_t annexb_scratch_cap,
                                                    const ZizhanVpuMultiIo *io,
                                                    const ZizhanVpuMultiLayout *ly,
                                                    volatile uint8_t *input_ring_va,
                                                    volatile uint8_t *decode_va,
                                                    uint8_t *shared_raw_va,
                                                    size_t shared_raw_cap,
                                                    ZizhanVpuDecodeOut *out) {
    if (!ms || !ms->configured || !args || !io || !ly || !input_ring_va || !decode_va || !out) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_STATE;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    const uint64_t prev_dropped = ms->frames_dropped;
    uint64_t cur_hw_tag = 0ULL;

    if (args->bitstream_bytes > 0u) {
        if (!user_bitstream || !annexb_scratch) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        size_t annexb_len = 0u;
        int is_key = 0;
        const int nrc = zizhan_vpu_nal_to_annexb(
            &ms->nal, user_bitstream, args->bitstream_bytes,
            annexb_scratch, annexb_scratch_cap, &annexb_len, &is_key);
        if (nrc != ZIZHAN_VPU_STATUS_OK) {
            out->status = nrc;
            return nrc;
        }
        (void)is_key;

        /* Acquire a free 1 MiB input slot (poll briefly if all 4 slots are in flight) */
        uint32_t chosen_slot = 0xffffffffu;
        for (uint32_t wait = 0u; wait <= io->cmd_poll_limit; ++wait) {
            for (uint32_t s = 0u; s < ZIZHAN_VPU_INPUT_SLOT_COUNT; ++s) {
                const uint32_t cand = (ms->next_in_slot + s) % ZIZHAN_VPU_INPUT_SLOT_COUNT;
                if (ms->in_slot_busy[cand] == 0u) {
                    chosen_slot = cand;
                    break;
                }
            }
            if (chosen_slot != 0xffffffffu) {
                break;
            }
            if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
                out->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                return out->status;
            }
            if (zizhan_vpu_multi_owner_aborted(io)) {
                out->status = ZIZHAN_VPU_STATUS_ERR_ABORTED;
                return out->status;
            }
            if (zizhan_vpu_multi_sleep_aborted(io)) {
                out->status = ZIZHAN_VPU_STATUS_ERR_SLEEPING;
                return out->status;
            }
            io->poll_pause_us(io->pause_ctx, 1000u);
        }
        if (chosen_slot == 0xffffffffu) {
            out->status = ZIZHAN_VPU_STATUS_ERR_BUSY;
            return out->status;
        }
        if (annexb_len > ly->input_slots[chosen_slot].alloc_bytes) {
            out->status = ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
            return out->status;
        }

        volatile uint8_t *slot_va = input_ring_va + ly->input_slots[chosen_slot].backing_offset;
        zizhan_vpu_wc_copy(slot_va, annexb_scratch, annexb_len);
        /* [P0-1] Clean & invalidate Write-Back inputRing slot to PoC strictly BEFORE HFI_CMD_BUFFER! */
        if (io->clean_poc) {
            io->clean_poc(io->clean_ctx, slot_va, annexb_len);
        }

        const uint64_t tag = ms->next_hw_tag++;
        cur_hw_tag = tag;
        zizhan_vpu_pts_record(ms, tag, args->frame_id, args->pts_us);
        ms->in_slot_busy[chosen_slot] = 1u;
        ms->next_in_slot = (chosen_slot + 1u) % ZIZHAN_VPU_INPUT_SLOT_COUNT;
        ms->drain_completed = 0; /* [P1-2] New input queued -> session is no longer in drained state */
        ms->drain_inflight = 0;

        if (zizhan_vpu_dec_send_buffer(
                io->uc_va, &ms->hfi, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_PORT_BITSTREAM, ZIZHAN_HFI_BUFFER_BITSTREAM,
                chosen_slot, ly->input_slots[chosen_slot].iova,
                ly->input_slots[chosen_slot].alloc_bytes,
                0u, (uint32_t)annexb_len, tag, 0) != ZIZHAN_VPU_DEC_OK) {
            ms->in_slot_busy[chosen_slot] = 0u;
            out->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            return out->status;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        ms->frames_in++;
    }

    /* First frame: wait boundedly for FirstIpsc and bring up PORT_RAW.
     * [VPU-04] Do NOT reset ms->hfi.ipsc_received = 0 here: under dual-session shared MSG_Q demux
     * (or input-slot polling above), a peer session's poll may have already dispatched this
     * session's SETTINGS_CHANGE before we reach this block! */
    if (!ms->hfi.output_started) {
        if (!ms->hfi.ipsc_received) {
            for (uint32_t poll = 0u; poll < io->ipsc_poll_limit; ++poll) {
                const int pr = zizhan_vpu_multi_poll(io, ly, ms);
                if (pr != ZIZHAN_VPU_DEC_OK) {
                    out->status = (pr == ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM)
                                      ? ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED
                                      : ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                    return out->status;
                }
                if (ms->hfi.ipsc_received) {
                    break;
                }
                if (zizhan_vpu_multi_owner_aborted(io)) {
                    out->status = ZIZHAN_VPU_STATUS_ERR_ABORTED;
                    return out->status;
                }
                if (zizhan_vpu_multi_sleep_aborted(io)) {
                    out->status = ZIZHAN_VPU_STATUS_ERR_SLEEPING;
                    return out->status;
                }
                io->poll_pause_us(io->pause_ctx, 2000u);
            }
        }
        const int src_rc = zizhan_vpu_multi_setup_output(
            ms, io, ly, decode_va, ms->hfi.ipsc_received);
        if (src_rc != ZIZHAN_VPU_STATUS_OK) {
            out->status = src_rc;
            return src_rc;
        }
    }

    if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u) {
        ms->drain_completed = 0;
        ms->drain_inflight = 1;
        ms->hfi.drain_acked = 0;
        ms->hfi.drain_last_seen = 0;
        if (zizhan_vpu_dec_send_pkt(
                io->uc_va, &ms->hfi, ms->hfi.session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_CMD_DRAIN,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
            ms->drain_inflight = 0;
            out->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            return out->status;
        }
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }

    const int sync_wait = ((args->flags & ZIZHAN_VPU_DEC_FLAG_ASYNC) == 0u) ? 1 : 0;
    const uint32_t max_polls = sync_wait ? io->frame_poll_limit : 2u;

    for (uint32_t poll = 0u; poll < max_polls; ++poll) {
        const int pr = zizhan_vpu_multi_poll(io, ly, ms);
        if (pr != ZIZHAN_VPU_DEC_OK) {
            if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u) {
                ms->drain_inflight = 0;
            }
            out->status = (pr == ZIZHAN_VPU_DEC_ERR_UNSUPPORTED_STREAM)
                              ? ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED
                              : ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            return out->status;
        }
        if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u &&
            (ms->hfi.drain_last_seen ||
             (ms->hfi.drain_acked &&
              ms->frames_in <= (ms->frames_out + ms->frames_dropped + (uint64_t)ms->ready_count) &&
              ms->hfi.input_done_count >= 0 &&
              (uint64_t)ms->hfi.input_done_count >= ms->frames_in))) {
            ms->drain_completed = 1;
            ms->drain_inflight = 0;
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
        }
        if (ms->dynamic_ipsc_pending && ms->zero_copy_mode == 0) {
            const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
            if (drc != ZIZHAN_VPU_STATUS_OK) {
                out->status = drc;
                return drc;
            }
        }
        zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
        if (zizhan_vpu_multi_pop_ready(ms, io, ly, decode_va, shared_raw_va, shared_raw_cap, out)) {
            if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u &&
                !ms->drain_completed &&
                ms->hfi.drain_acked &&
                zizhan_vpu_multi_all_frames_accounted(ms)) {
                ms->drain_completed = 1;
                ms->drain_inflight = 0;
                if (decode_va) {
                    zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
                }
            }
            return ZIZHAN_VPU_STATUS_OK;
        }
        if (ms->dynamic_ipsc_pending && ms->zero_copy_mode != 0) {
            const int zrc = zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ms, io, ly, out);
            out->status = zrc;
            return zrc;
        }
        if (ms->output_order == ZIZHAN_VPU_ORDER_DECODE &&
            ((cur_hw_tag != 0ULL)
                 ? (!zizhan_vpu_pts_has_tag(ms, cur_hw_tag) ||
                    (ms->frames_dropped > prev_dropped && zizhan_vpu_multi_all_frames_accounted(ms)))
                 : (ms->frames_dropped > prev_dropped))) {
            out->out_flags |= ZIZHAN_VPU_OUT_FLAG_DROPPED;
            out->status = ZIZHAN_VPU_STATUS_NEED_MORE;
            return ZIZHAN_VPU_STATUS_NEED_MORE;
        }
        if (zizhan_vpu_multi_owner_aborted(io)) {
            if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u) {
                ms->drain_inflight = 0;
            }
            out->status = ZIZHAN_VPU_STATUS_ERR_ABORTED;
            return out->status;
        }
        if (zizhan_vpu_multi_sleep_aborted(io)) {
            if ((args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u) {
                ms->drain_inflight = 0;
            }
            out->status = ZIZHAN_VPU_STATUS_ERR_SLEEPING;
            return out->status;
        }
        if (sync_wait) {
            io->poll_pause_us(io->pause_ctx, 2000u);
        }
    }
    if (sync_wait && (args->flags & ZIZHAN_VPU_DEC_FLAG_EOS) != 0u && !ms->drain_completed) {
        ms->drain_inflight = 0;
    }

    out->status = ZIZHAN_VPU_STATUS_NEED_MORE;
    return ZIZHAN_VPU_STATUS_NEED_MORE;
}

/* Selector 3 core: DRAIN (flush reorder queue) or RESET (seek flush via STOP + START) */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_flush(ZizhanVpuMultiSession *ms,
                                             const ZizhanVpuFlushArgs *fargs,
                                             const ZizhanVpuMultiIo *io,
                                             const ZizhanVpuMultiLayout *ly,
                                             volatile uint8_t *decode_va,
                                             uint8_t *shared_raw_va,
                                             size_t shared_raw_cap,
                                             ZizhanVpuFlushOut *fout) {
    if (!ms || !fargs || !io || !ly || !decode_va || !fout) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    zizhan_vpu_mem_zero_local(fout, sizeof(*fout));
    if (!ms->configured) {
        fout->status = ZIZHAN_VPU_STATUS_OK;
        return ZIZHAN_VPU_STATUS_OK;
    }

    ZizhanVpuDecodeState *st = &ms->hfi;
    if (fargs->mode == ZIZHAN_VPU_FLUSH_DRAIN) {
        if (!st->output_started && st->input_started && st->ipsc_received != 0 &&
            (ms->dynamic_ipsc_pending != 0 || ms->drain_inflight != 0 ||
             !zizhan_vpu_multi_all_frames_accounted(ms))) {
            const int src_rc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
            if (src_rc != ZIZHAN_VPU_STATUS_OK) {
                ms->drain_inflight = 0;
                fout->status = src_rc;
                return src_rc;
            }
        }
        if (ms->ready_count == 0u && ms->dynamic_ipsc_pending != 0) {
            if (ms->zero_copy_mode == 0) {
                const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
                if (drc != ZIZHAN_VPU_STATUS_OK) {
                    ms->drain_inflight = 0;
                    fout->status = drc;
                    return drc;
                }
            } else {
                ZizhanVpuDecodeOut tmp_drc;
                zizhan_vpu_mem_zero_local(&tmp_drc, sizeof(tmp_drc));
                const int zrc = zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ms, io, ly, &tmp_drc);
                fout->status = zrc;
                return zrc;
            }
        }
        /* [P1-R2-1] Fast-complete without sending HFI_CMD_DRAIN when pipeline is already empty */
        if (!ms->drain_inflight &&
            !ms->dynamic_ipsc_pending &&
            ms->ready_count == 0u &&
            zizhan_vpu_multi_all_frames_accounted(ms)) {
            ms->drain_completed = 1;
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
            fout->status = ZIZHAN_VPU_STATUS_OK;
            return ZIZHAN_VPU_STATUS_OK;
        }
        /* [P1-2] Do NOT re-send HFI_CMD_DRAIN when popping remaining frames from ready_fifo (flags & 1)
         * or when HFI_CMD_DRAIN already completed without new input frames queued since! */
        const int skip_hw_drain =
            (((fargs->flags & 1u) != 0u && ms->ready_count > 0u) || ms->drain_completed != 0) ? 1 : 0;
        if (!skip_hw_drain && st->input_started && st->output_started) {
            uint32_t drain_polls = io->frame_poll_limit;
            if (fargs->timeout_ms > 0u) {
                const uint32_t capped_ms = (fargs->timeout_ms <= 5000u) ? fargs->timeout_ms : 5000u;
                drain_polls = capped_ms + 8u;
            }
            if (!ms->drain_inflight) {
                st->drain_acked = 0;
                st->drain_last_seen = 0;
                if (zizhan_vpu_dec_send_pkt(
                        io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                        ZIZHAN_HFI_CMD_DRAIN,
                        ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                            ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                            ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                        ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
                    fout->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                    return fout->status;
                }
                ms->drain_inflight = 1;
                io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            }
            for (uint32_t poll = 0u; poll < drain_polls; ++poll) {
                if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
                    ms->drain_inflight = 0;
                    fout->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                    return fout->status;
                }
                if (ms->ready_count == 0u && ms->dynamic_ipsc_pending != 0) {
                    if (ms->zero_copy_mode == 0) {
                        const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
                        if (drc != ZIZHAN_VPU_STATUS_OK) {
                            ms->drain_inflight = 0;
                            fout->status = drc;
                            return drc;
                        }
                    } else {
                        ZizhanVpuDecodeOut tmp_drc;
                        zizhan_vpu_mem_zero_local(&tmp_drc, sizeof(tmp_drc));
                        const int zrc = zizhan_vpu_multi_prepare_dynamic_zc_reconfig(
                            ms, io, ly, &tmp_drc);
                        fout->status = zrc;
                        return zrc;
                    }
                }
                if (st->drain_last_seen ||
                    (st->drain_acked &&
                     ms->frames_in <= (ms->frames_out + ms->frames_dropped + (uint64_t)ms->ready_count) &&
                     st->input_done_count >= 0 &&
                     (uint64_t)st->input_done_count >= ms->frames_in)) {
                    ms->drain_completed = 1;
                    ms->drain_inflight = 0;
                    break;
                }
                if (zizhan_vpu_multi_owner_aborted(io)) {
                    ms->drain_inflight = 0;
                    fout->status = ZIZHAN_VPU_STATUS_ERR_ABORTED;
                    return fout->status;
                }
                if (zizhan_vpu_multi_sleep_aborted(io)) {
                    ms->drain_inflight = 0;
                    fout->status = ZIZHAN_VPU_STATUS_ERR_SLEEPING;
                    return fout->status;
                }
                io->poll_pause_us(io->pause_ctx, 2000u);
            }
            if (!ms->drain_completed) {
                ms->drain_inflight = 0;
                if (ms->ready_count == 0u) {
                    fout->status = ZIZHAN_VPU_STATUS_ERR_TIMEOUT;
                    return fout->status;
                }
            }
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
        }
        uint32_t drained = 0u;
        ZizhanVpuDecodeOut last_out;
        zizhan_vpu_mem_zero_local(&last_out, sizeof(last_out));
        while (ms->ready_count > 0u) {
            (void)zizhan_vpu_multi_pop_ready(
                ms, io, ly, decode_va, shared_raw_va, shared_raw_cap, &last_out);
            ++drained;
            if ((fargs->flags & 1u) != 0u) {
                break; /* caller asked to pop one ready frame at a time */
            }
        }
        if (!ms->drain_completed &&
            st->drain_acked &&
            zizhan_vpu_multi_all_frames_accounted(ms)) {
            ms->drain_completed = 1;
            ms->drain_inflight = 0;
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
        }
        fout->status = ZIZHAN_VPU_STATUS_OK;
        fout->drained_count = drained;
        fout->ready_remaining = ms->ready_count;
        fout->last_filled_bytes = last_out.filled_bytes;
        fout->last_frame_id = last_out.out_frame_id;
        fout->last_pts_us = last_out.out_pts_us;
        return ZIZHAN_VPU_STATUS_OK;
    }

    if (fargs->mode == ZIZHAN_VPU_FLUSH_RESET) {
        ms->drain_completed = 0;
        ms->drain_inflight = 0;
        /* Seek reset: STOP(BITSTREAM) + STOP(RAW) -> clear rings -> START(BITSTREAM) + START(RAW) */
        if (st->input_started) {
            st->stop_bitstream_acked = 0;
            if (zizhan_vpu_dec_send_pkt(
                    io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
                io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                (void)zizhan_vpu_multi_wait_flag(io, ly, ms, &st->stop_bitstream_acked, io->cmd_poll_limit);
            }
        }
        if (st->output_started) {
            st->stop_raw_acked = 0;
            if (zizhan_vpu_dec_send_pkt(
                    io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                    ZIZHAN_HFI_CMD_STOP,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                        ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
                io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
                (void)zizhan_vpu_multi_wait_flag(io, ly, ms, &st->stop_raw_acked, io->cmd_poll_limit);
            }
        }
        for (uint32_t i = 0u; i < ZIZHAN_VPU_INPUT_SLOT_COUNT; ++i) {
            ms->in_slot_busy[i] = 0u;
        }
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
            ms->raw_slot_in_fw[i] = 0u;
            ms->raw_slot_requeue_pending[i] = 0u;
            ms->raw_slot_registered_iova[i] = 0u;
        }
        for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_PTS_RING_SIZE; ++i) {
            ms->pts_ring[i].valid = 0;
        }
        ms->last_dropped_hw_tag = 0ULL;
        ms->ready_head = 0u;
        ms->ready_tail = 0u;
        ms->ready_count = 0u;
        if (ms->frames_in > (ms->frames_out + ms->frames_dropped)) {
            ms->frames_dropped += (ms->frames_in - (ms->frames_out + ms->frames_dropped));
        }
        if (ms->frames_in <= 0x7fffffffULL && (uint64_t)st->input_done_count < ms->frames_in) {
            st->input_done_count = (int)ms->frames_in;
        }
        ms->nal.sent_params = 0;

        if (st->input_started) {
            st->start_bitstream_acked = 0;
            if (zizhan_vpu_dec_send_pkt(
                    io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                    ZIZHAN_HFI_CMD_START,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
                fout->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                return fout->status;
            }
            io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            const int wrc = zizhan_vpu_multi_wait_flag(
                io, ly, ms, &st->start_bitstream_acked, io->cmd_poll_limit);
            if (wrc != ZIZHAN_VPU_DEC_OK) {
                fout->status = zizhan_vpu_multi_wait_fail_status(io, wrc);
                return fout->status;
            }
            /* Re-queue current internal bank on PORT_BITSTREAM */
            if (zizhan_vpu_multi_queue_internals(
                    io->uc_va, ms, ly, ms->active_bank, 0,
                    io->io_header_id, io->io_packet_id) != ZIZHAN_VPU_DEC_OK) {
                fout->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                return fout->status;
            }
        }
        if (st->output_started) {
            st->start_raw_acked = 0;
            if (zizhan_vpu_dec_send_pkt(
                    io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                    ZIZHAN_HFI_CMD_START,
                    ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED | ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED,
                    ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
                fout->status = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
                return fout->status;
            }
            io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            const int wrc = zizhan_vpu_multi_wait_flag(
                io, ly, ms, &st->start_raw_acked, io->cmd_poll_limit);
            if (wrc != ZIZHAN_VPU_DEC_OK) {
                fout->status = zizhan_vpu_multi_wait_fail_status(io, wrc);
                return fout->status;
            }
            const uint32_t dpb_sz = zizhan_vpu_h264d_dpb_qc08c_size(st->dst_width, st->dst_height);
            for (uint32_t i = 0u; i < st->output_min_count; ++i) {
                (void)zizhan_vpu_dec_send_buffer(
                    io->uc_va, st, io->io_header_id, io->io_packet_id,
                    ZIZHAN_HFI_PORT_RAW, ZIZHAN_HFI_BUFFER_DPB,
                    i, ly->dpb[i].iova, dpb_sz, 0u, 0u, 0ULL, 0);
            }
            for (uint32_t i = 0u; i < ZIZHAN_VPU_MULTI_MAX_ZC_SLOTS; ++i) {
                if (ms->raw_slot_override_iova[i] != 0u || i < ly->raw_slot_cap) {
                    (void)zizhan_vpu_multi_requeue_raw_slot(io, ly, decode_va, ms, i);
                }
            }
            io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        }
        fout->status = ZIZHAN_VPU_STATUS_OK;
        return ZIZHAN_VPU_STATUS_OK;
    }

    return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
}

/* Incremental drain helper for VideoToolbox 'dfin': sends HFI_CMD_DRAIN once when frames are in
 * flight and pops one ready ZizhanVpuDecodeOut at a time until all frames have exited firmware.
 * [P0-R2-1] SM8475 vpu20_4v.mbn vDec_Drain never pauses ports and rejects HFI_CMD_RESUME(U32)
 * with 0x05000003 / unpaused RESUME with 0x04000004, so DRAIN never sends HFI_CMD_RESUME. */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_drain_step(ZizhanVpuMultiSession *ms,
                                                  const ZizhanVpuMultiIo *io,
                                                  const ZizhanVpuMultiLayout *ly,
                                                  volatile uint8_t *decode_va,
                                                  uint8_t *shared_raw_va,
                                                  size_t shared_raw_cap,
                                                  uint32_t timeout_ms,
                                                  ZizhanVpuDecodeOut *out_dec,
                                                  int *out_done) {
    if (!ms || !io || !ly || !decode_va || !out_dec || !out_done) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    zizhan_vpu_mem_zero_local(out_dec, sizeof(*out_dec));
    *out_done = 0;
    if (!ms->configured || !ms->hfi.input_started) {
        *out_done = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }
    ZizhanVpuDecodeState *st = &ms->hfi;
    if (!st->output_started) {
        if (st->ipsc_received != 0 &&
            (ms->dynamic_ipsc_pending != 0 || ms->drain_inflight != 0 ||
             !zizhan_vpu_multi_all_frames_accounted(ms))) {
            const int src_rc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
            if (src_rc != ZIZHAN_VPU_STATUS_OK) {
                ms->drain_inflight = 0;
                out_dec->status = src_rc;
                return src_rc;
            }
        } else {
            *out_done = 1;
            return ZIZHAN_VPU_STATUS_OK;
        }
    }
    /* [Gate B 6.0] Harvest any already-arrived MSG_Q packets (e.g. a trailing PORT_BITSTREAM
     * input_done that arrived microseconds after the matching DECODE_ORDER PORT_RAW output)
     * BEFORE deciding whether HFI_CMD_DRAIN is needed! */
    if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
        ms->drain_inflight = 0;
        return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    if (zizhan_vpu_multi_pop_ready(
            ms, io, ly, decode_va, shared_raw_va, shared_raw_cap, out_dec)) {
        if (!ms->drain_completed &&
            st->drain_acked &&
            zizhan_vpu_multi_all_frames_accounted(ms)) {
            ms->drain_completed = 1;
            ms->drain_inflight = 0;
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
        }
        *out_done = (ms->drain_completed && ms->ready_count == 0u) ? 1 : 0;
        return ZIZHAN_VPU_STATUS_OK;
    }
    if (ms->dynamic_ipsc_pending != 0) {
        if (ms->zero_copy_mode == 0) {
            const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
            if (drc != ZIZHAN_VPU_STATUS_OK) {
                ms->drain_inflight = 0;
                out_dec->status = drc;
                return drc;
            }
        } else {
            return zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ms, io, ly, out_dec);
        }
    }
    if (ms->drain_completed) {
        *out_done = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }
    /* [Gate B 6.0] In DECODE_ORDER, if every submitted frame has already emerged on PORT_RAW
     * (frames_in <= frames_out + frames_dropped) and only the final PORT_BITSTREAM input_done
     * packet is still in flight across NoC/MSG_Q, settle it boundedly without sending a spurious
     * HFI_CMD_DRAIN right before an in-place DynamicIpsc format switch! */
    if (!ms->drain_inflight &&
        !ms->dynamic_ipsc_pending &&
        ms->ready_count == 0u &&
        ms->output_order == ZIZHAN_VPU_ORDER_DECODE &&
        ms->frames_in <= (ms->frames_out + ms->frames_dropped) &&
        !zizhan_vpu_multi_all_frames_accounted(ms)) {
        for (uint32_t w = 0u; w < 32u && !zizhan_vpu_multi_all_frames_accounted(ms); ++w) {
            if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
                return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
            }
            if (zizhan_vpu_multi_all_frames_accounted(ms) ||
                ms->ready_count > 0u ||
                ms->dynamic_ipsc_pending != 0 ||
                zizhan_vpu_multi_owner_aborted(io) ||
                zizhan_vpu_multi_sleep_aborted(io)) {
                break;
            }
            if (io->poll_pause_us) {
                io->poll_pause_us(io->pause_ctx, 1000u);
            }
        }
        if (zizhan_vpu_multi_pop_ready(
                ms, io, ly, decode_va, shared_raw_va, shared_raw_cap, out_dec)) {
            *out_done = 0;
            return ZIZHAN_VPU_STATUS_OK;
        }
        if (ms->dynamic_ipsc_pending != 0) {
            if (ms->zero_copy_mode == 0) {
                const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
                if (drc != ZIZHAN_VPU_STATUS_OK) {
                    out_dec->status = drc;
                    return drc;
                }
            } else {
                return zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ms, io, ly, out_dec);
            }
        }
    }
    /* [P1-R2-1] When pipeline has no in-flight frames (e.g. zero-copy DECODE_ORDER 'dfin'),
     * complete immediately in 0 polls without issuing HFI_CMD_DRAIN! */
    if (!ms->drain_inflight &&
        !ms->dynamic_ipsc_pending &&
        ms->ready_count == 0u &&
        zizhan_vpu_multi_all_frames_accounted(ms)) {
        ms->drain_completed = 1;
        if (decode_va) {
            zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
        }
        *out_done = 1;
        return ZIZHAN_VPU_STATUS_OK;
    }

    if (!ms->drain_inflight) {
        st->drain_acked = 0;
        st->drain_last_seen = 0;
        if (zizhan_vpu_dec_send_pkt(
                io->uc_va, st, st->session_id, io->io_header_id, io->io_packet_id,
                ZIZHAN_HFI_CMD_DRAIN,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) != ZIZHAN_VPU_DEC_OK) {
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        ms->drain_inflight = 1;
        io->vidc_io.write32(io->vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
    }

    uint32_t drain_polls = io->frame_poll_limit;
    if (timeout_ms > 0u) {
        const uint32_t capped = (timeout_ms <= 5000u) ? timeout_ms : 5000u;
        drain_polls = capped + 8u;
    }
    for (uint32_t poll = 0u; poll < drain_polls; ++poll) {
        if (zizhan_vpu_multi_poll(io, ly, ms) != ZIZHAN_VPU_DEC_OK) {
            ms->drain_inflight = 0;
            return ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
        }
        if (st->drain_last_seen ||
            (st->drain_acked && zizhan_vpu_multi_all_frames_accounted(ms))) {
            ms->drain_completed = 1;
            ms->drain_inflight = 0;
            if (decode_va) {
                zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
            }
        }
        if (zizhan_vpu_multi_pop_ready(
                ms, io, ly, decode_va, shared_raw_va, shared_raw_cap, out_dec)) {
            if (!ms->drain_completed &&
                st->drain_acked &&
                zizhan_vpu_multi_all_frames_accounted(ms)) {
                ms->drain_completed = 1;
                ms->drain_inflight = 0;
                if (decode_va) {
                    zizhan_vpu_multi_reclaim_orphan_raw_slots(io, ly, decode_va, ms);
                }
            }
            *out_done = (ms->drain_completed && ms->ready_count == 0u) ? 1 : 0;
            return ZIZHAN_VPU_STATUS_OK;
        }
        if (ms->dynamic_ipsc_pending != 0) {
            if (ms->zero_copy_mode == 0) {
                const int drc = zizhan_vpu_multi_setup_output(ms, io, ly, decode_va, 1);
                if (drc != ZIZHAN_VPU_STATUS_OK) {
                    ms->drain_inflight = 0;
                    out_dec->status = drc;
                    return drc;
                }
            } else {
                return zizhan_vpu_multi_prepare_dynamic_zc_reconfig(ms, io, ly, out_dec);
            }
        }
        if (ms->drain_completed) {
            *out_done = 1;
            return ZIZHAN_VPU_STATUS_OK;
        }
        if (zizhan_vpu_multi_owner_aborted(io)) {
            ms->drain_inflight = 0;
            return ZIZHAN_VPU_STATUS_ERR_ABORTED;
        }
        if (zizhan_vpu_multi_sleep_aborted(io)) {
            ms->drain_inflight = 0;
            return ZIZHAN_VPU_STATUS_ERR_SLEEPING;
        }
        io->poll_pause_us(io->pause_ctx, 2000u);
    }
    ms->drain_inflight = 0;
    return ZIZHAN_VPU_STATUS_ERR_TIMEOUT;
}

/* Selector 4 core: Idempotent STOP(PORT_RAW) -> STOP(PORT_BITSTREAM) -> CLOSE BEFORE SMMU unmap */
ZIZHAN_VPU_INLINE int zizhan_vpu_multi_close(ZizhanVpuMultiSession *ms,
                                             const ZizhanVpuMultiIo *io,
                                             const ZizhanVpuMultiLayout *ly) {
    if (!ms) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    ZizhanVpuDecodeState *st = &ms->hfi;
    if (!st->session_opened || st->session_closed) {
        return ZIZHAN_VPU_STATUS_OK;
    }
    if (!io || !ly) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }

    ZizhanVpuMultiIo close_io = *io;
    close_io.owner_aborted = NULL;
    close_io.owner_abort_ctx = NULL;

    int close_rc = ZIZHAN_VPU_STATUS_OK;
    if (st->output_started && !st->sys_error) {
        st->stop_raw_acked = 0;
        if (zizhan_vpu_dec_send_pkt(
                close_io.uc_va, st, st->session_id, close_io.io_header_id, close_io.io_packet_id,
                ZIZHAN_HFI_CMD_STOP,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_RAW, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
            close_io.vidc_io.write32(close_io.vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            const int wrc = zizhan_vpu_multi_wait_flag(
                &close_io, ly, ms, &st->stop_raw_acked, close_io.cmd_poll_limit);
            if (wrc != ZIZHAN_VPU_DEC_OK) {
                close_rc = zizhan_vpu_multi_wait_fail_status(&close_io, wrc);
            }
        }
        st->output_started = 0;
    }

    if (st->input_started && !st->sys_error) {
        st->stop_bitstream_acked = 0;
        if (zizhan_vpu_dec_send_pkt(
                close_io.uc_va, st, st->session_id, close_io.io_header_id, close_io.io_packet_id,
                ZIZHAN_HFI_CMD_STOP,
                ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                    ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
                ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_BITSTREAM, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
            close_io.vidc_io.write32(close_io.vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
            const int wrc = zizhan_vpu_multi_wait_flag(
                &close_io, ly, ms, &st->stop_bitstream_acked, close_io.cmd_poll_limit);
            if (wrc != ZIZHAN_VPU_DEC_OK) {
                close_rc = zizhan_vpu_multi_wait_fail_status(&close_io, wrc);
            }
        }
        st->input_started = 0;
    }

    if (zizhan_vpu_dec_send_pkt(
            close_io.uc_va, st, st->session_id, close_io.io_header_id, close_io.io_packet_id,
            ZIZHAN_HFI_CMD_CLOSE,
            ZIZHAN_HFI_HOST_FLAGS_RESPONSE_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_INTR_REQUIRED |
                ZIZHAN_HFI_HOST_FLAGS_NON_DISCARDABLE,
            ZIZHAN_HFI_PAYLOAD_NONE, ZIZHAN_HFI_PORT_NONE, NULL, 0u) == ZIZHAN_VPU_DEC_OK) {
        close_io.vidc_io.write32(close_io.vidc_io.context, ZIZHAN_VPU_REG_CPU_IC_SOFTINT, 1u);
        const int wrc = zizhan_vpu_multi_wait_flag(
            &close_io, ly, ms, &st->session_closed, close_io.cmd_poll_limit);
        if (wrc != ZIZHAN_VPU_DEC_OK) {
            close_rc = zizhan_vpu_multi_wait_fail_status(&close_io, wrc);
        }
    } else {
        close_rc = ZIZHAN_VPU_STATUS_ERR_HFI_SESSION;
    }
    st->session_opened = 0;
    return close_rc;
}

/* =========================================================================
 * 3. Copyright-Free 8-Frame 128x128 H.264 (IDR+P) & 4-Frame HEVC Vectors
 *    Generated from synthetic solid NV12 frames & verified 0-warning with ffmpeg -xerror.
 * ========================================================================= */

typedef struct {
    uint8_t exp_y;
    uint8_t exp_u;
    uint8_t exp_v;
    uint8_t is_idr;
    const uint8_t *annexb;
    uint32_t annexb_bytes;
    const uint8_t *avcc;
    uint32_t avcc_bytes;
} ZizhanVpuTestFrameVec;

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuSampleAvcC[] = {
    0x01u, 0x42u, 0xc0u, 0x1fu, 0xffu, 0xe1u, 0x00u, 0x16u, 0x67u, 0x42u, 0xc0u, 0x1fu,
    0xdau, 0x08u, 0x11u, 0xa1u, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x3cu, 0x0fu, 0x18u, 0x32u, 0xa0u, 0x01u, 0x00u, 0x05u, 0x68u, 0xceu, 0x01u,
    0x0cu, 0xb2u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au0AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x67u, 0x42u, 0xc0u, 0x1fu, 0xdau, 0x08u, 0x11u, 0xa1u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x00u, 0x00u, 0x03u, 0x00u, 0x3cu, 0x0fu, 0x18u,
    0x32u, 0xa0u, 0x00u, 0x00u, 0x00u, 0x01u, 0x68u, 0xceu, 0x01u, 0x0cu, 0xb2u, 0x00u,
    0x00u, 0x00u, 0x01u, 0x65u, 0x88u, 0x84u, 0x0au, 0xf1u, 0x18u, 0xa0u, 0x00u, 0x32u,
    0x27u, 0x1cu, 0x00u, 0x04u, 0x8eu, 0x63u, 0x80u, 0x00u, 0x91u, 0xc4u, 0x9cu, 0x9cu,
    0x9cu, 0x9cu, 0x9cu, 0x9cu, 0x9du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u,
    0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u,
    0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u,
    0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5eu
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au1AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x20u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x4cu, 0x4au, 0x38u, 0x00u, 0x0au, 0x4fu, 0x47u, 0x00u, 0x01u, 0x56u, 0xdcu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au2AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x40u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x65u, 0xe2u, 0x38u, 0x00u, 0x0au, 0x83u, 0xc7u, 0x00u, 0x01u, 0x56u, 0xccu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au3AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x60u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x4fu, 0x7eu, 0x38u, 0x00u, 0x09u, 0xe9u, 0x47u, 0x00u, 0x01u, 0x69u, 0xecu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au4AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x67u, 0x42u, 0xc0u, 0x1fu, 0xdau, 0x08u, 0x11u, 0xa1u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x00u, 0x00u, 0x03u, 0x00u, 0x3cu, 0x0fu, 0x18u,
    0x32u, 0xa0u, 0x00u, 0x00u, 0x00u, 0x01u, 0x68u, 0xceu, 0x01u, 0x0cu, 0xb2u, 0x00u,
    0x00u, 0x00u, 0x01u, 0x65u, 0x88u, 0x82u, 0x02u, 0xbcu, 0x46u, 0x28u, 0x00u, 0x0eu,
    0xbcu, 0x47u, 0x00u, 0x01u, 0x63u, 0x98u, 0xe0u, 0x00u, 0x25u, 0x43u, 0x27u, 0x27u,
    0x27u, 0x27u, 0x27u, 0x27u, 0x27u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x80u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au5AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x20u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x59u, 0x16u, 0x38u, 0x00u, 0x0au, 0xb6u, 0x47u, 0x00u, 0x01u, 0x1du, 0x2cu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au6AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x40u, 0x2bu, 0xe6u, 0xffu, 0xffu, 0x87u,
    0xa2u, 0x80u, 0x00u, 0x9fu, 0xc7u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe2u, 0x7cu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu,
    0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu,
    0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u,
    0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu,
    0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu,
    0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au7AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x41u, 0x9au, 0x60u, 0x27u, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x59u, 0xaau, 0x38u, 0x00u, 0x0au, 0x1cu, 0xc7u, 0x00u, 0x01u, 0x36u, 0xccu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au0Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x44u, 0x65u, 0x88u, 0x84u, 0x0au, 0xf1u, 0x18u, 0xa0u, 0x00u,
    0x32u, 0x27u, 0x1cu, 0x00u, 0x04u, 0x8eu, 0x63u, 0x80u, 0x00u, 0x91u, 0xc4u, 0x9cu,
    0x9cu, 0x9cu, 0x9cu, 0x9cu, 0x9cu, 0x9du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du,
    0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5eu
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au1Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x5cu, 0x41u, 0x9au, 0x20u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x4cu, 0x4au, 0x38u, 0x00u, 0x0au, 0x4fu, 0x47u, 0x00u, 0x01u, 0x56u, 0xdcu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au2Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x5cu, 0x41u, 0x9au, 0x40u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x65u, 0xe2u, 0x38u, 0x00u, 0x0au, 0x83u, 0xc7u, 0x00u, 0x01u, 0x56u, 0xccu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au3Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x5cu, 0x41u, 0x9au, 0x60u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x4fu, 0x7eu, 0x38u, 0x00u, 0x09u, 0xe9u, 0x47u, 0x00u, 0x01u, 0x69u, 0xecu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au4Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x45u, 0x65u, 0x88u, 0x82u, 0x02u, 0xbcu, 0x46u, 0x28u, 0x00u,
    0x0eu, 0xbcu, 0x47u, 0x00u, 0x01u, 0x63u, 0x98u, 0xe0u, 0x00u, 0x25u, 0x43u, 0x27u,
    0x27u, 0x27u, 0x27u, 0x27u, 0x27u, 0x27u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u, 0x5du, 0x75u, 0xd7u,
    0x80u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au5Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x5cu, 0x41u, 0x9au, 0x20u, 0x2bu, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x59u, 0x16u, 0x38u, 0x00u, 0x0au, 0xb6u, 0x47u, 0x00u, 0x01u, 0x1du, 0x2cu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au6Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x56u, 0x41u, 0x9au, 0x40u, 0x2bu, 0xe6u, 0xffu, 0xffu, 0x87u,
    0xa2u, 0x80u, 0x00u, 0x9fu, 0xc7u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe2u, 0x7cu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu,
    0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu,
    0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u,
    0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu,
    0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu,
    0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264Au7Avcc[] = {
    0x00u, 0x00u, 0x00u, 0x5cu, 0x41u, 0x9au, 0x60u, 0x27u, 0xe3u, 0x71u, 0x40u, 0x00u,
    0x59u, 0xaau, 0x38u, 0x00u, 0x0au, 0x1cu, 0xc7u, 0x00u, 0x01u, 0x36u, 0xccu, 0x4fu,
    0x89u, 0xf1u, 0x3eu, 0x27u, 0xc4u, 0xf8u, 0x9fu, 0x13u, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u,
    0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu,
    0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu,
    0x9fu, 0xcfu, 0xe7u, 0xf3u, 0xf9u, 0xfcu, 0xfeu, 0x7fu, 0x3fu, 0x9fu, 0xcfu, 0xe0u
};

ZIZHAN_VPU_UNUSED static const ZizhanVpuTestFrameVec kZizhanVpuH264MultiVecs[8] = {
    {0x52u, 0x68u, 0x98u, 1u, kZizhanVpuH264Au0AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au0AnnexB), kZizhanVpuH264Au0Avcc, (uint32_t)sizeof(kZizhanVpuH264Au0Avcc)},
    {0x90u, 0xb0u, 0x48u, 0u, kZizhanVpuH264Au1AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au1AnnexB), kZizhanVpuH264Au1Avcc, (uint32_t)sizeof(kZizhanVpuH264Au1Avcc)},
    {0xb0u, 0x4cu, 0xb8u, 0u, kZizhanVpuH264Au2AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au2AnnexB), kZizhanVpuH264Au2Avcc, (uint32_t)sizeof(kZizhanVpuH264Au2Avcc)},
    {0x6cu, 0xa8u, 0xc4u, 0u, kZizhanVpuH264Au3AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au3AnnexB), kZizhanVpuH264Au3Avcc, (uint32_t)sizeof(kZizhanVpuH264Au3Avcc)},
    {0xc4u, 0x40u, 0x64u, 1u, kZizhanVpuH264Au4AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au4AnnexB), kZizhanVpuH264Au4Avcc, (uint32_t)sizeof(kZizhanVpuH264Au4Avcc)},
    {0x60u, 0xb8u, 0x94u, 0u, kZizhanVpuH264Au5AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au5AnnexB), kZizhanVpuH264Au5Avcc, (uint32_t)sizeof(kZizhanVpuH264Au5Avcc)},
    {0xd2u, 0x80u, 0x80u, 0u, kZizhanVpuH264Au6AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au6AnnexB), kZizhanVpuH264Au6Avcc, (uint32_t)sizeof(kZizhanVpuH264Au6Avcc)},
    {0xa4u, 0x54u, 0xa4u, 0u, kZizhanVpuH264Au7AnnexB, (uint32_t)sizeof(kZizhanVpuH264Au7AnnexB), kZizhanVpuH264Au7Avcc, (uint32_t)sizeof(kZizhanVpuH264Au7Avcc)}
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuSampleHvcC[] = {
    0x01u, 0x01u, 0x60u, 0x00u, 0x00u, 0x00u, 0x90u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x1eu, 0xf0u, 0x00u, 0xfcu, 0xfdu, 0xf8u, 0xf8u, 0x00u, 0x00u, 0x0fu, 0x03u, 0xa0u,
    0x00u, 0x01u, 0x00u, 0x18u, 0x40u, 0x01u, 0x0cu, 0x01u, 0xffu, 0xffu, 0x01u, 0x60u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x1eu, 0x92u, 0x80u, 0x90u, 0xa1u, 0x00u, 0x01u, 0x00u, 0x27u, 0x42u, 0x01u, 0x01u,
    0x01u, 0x60u, 0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x1eu, 0xa0u, 0x10u, 0x20u, 0x20u, 0x59u, 0x64u, 0xa9u, 0x24u, 0xcau,
    0xe6u, 0x80u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x80u, 0x00u, 0x00u, 0x0fu, 0x04u,
    0xa2u, 0x00u, 0x01u, 0x00u, 0x07u, 0x44u, 0x01u, 0xc1u, 0x72u, 0xb4u, 0x22u, 0x40u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevcAu0AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x40u, 0x01u, 0x0cu, 0x01u, 0xffu, 0xffu, 0x01u, 0x60u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x1eu, 0x92u, 0x80u, 0x90u, 0x00u, 0x00u, 0x00u, 0x01u, 0x42u, 0x01u, 0x01u, 0x01u,
    0x60u, 0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x1eu, 0xa0u, 0x10u, 0x20u, 0x20u, 0x59u, 0x64u, 0xa9u, 0x24u, 0xcau, 0xe6u,
    0x80u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x80u, 0x00u, 0x00u, 0x0fu, 0x04u, 0x00u,
    0x00u, 0x00u, 0x01u, 0x44u, 0x01u, 0xc1u, 0x72u, 0xb4u, 0x22u, 0x40u, 0x00u, 0x00u,
    0x00u, 0x01u, 0x28u, 0x01u, 0xafu, 0x08u, 0x60u, 0xf9u, 0xeeu, 0x97u, 0x7fu, 0xf6u,
    0x80u, 0x5fu, 0xbfu, 0x35u, 0x26u, 0x63u, 0xbfu, 0x9fu, 0xcau, 0xeau, 0x4du, 0x9bu,
    0x60u, 0x25u, 0x20u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevcAu1AnnexB[] = {
    0x00u, 0x00u, 0x00u, 0x01u, 0x02u, 0x01u, 0xd8u, 0x09u, 0x7eu, 0x10u, 0xc0u, 0xf9u,
    0xeeu, 0x97u, 0x6au, 0x9fu, 0x8bu, 0xeeu, 0x26u, 0x67u, 0xf0u, 0xacu, 0xbfu, 0x9fu,
    0xcau, 0xeau, 0x4du, 0x9bu, 0x60u, 0x25u, 0x20u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevcAu0Hvcc[] = {
    0x00u, 0x00u, 0x00u, 0x19u, 0x28u, 0x01u, 0xafu, 0x08u, 0x60u, 0xf9u, 0xeeu, 0x97u,
    0x7fu, 0xf6u, 0x80u, 0x5fu, 0xbfu, 0x35u, 0x26u, 0x63u, 0xbfu, 0x9fu, 0xcau, 0xeau,
    0x4du, 0x9bu, 0x60u, 0x25u, 0x20u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevcAu1Hvcc[] = {
    0x00u, 0x00u, 0x00u, 0x1bu, 0x02u, 0x01u, 0xd8u, 0x09u, 0x7eu, 0x10u, 0xc0u, 0xf9u,
    0xeeu, 0x97u, 0x6au, 0x9fu, 0x8bu, 0xeeu, 0x26u, 0x67u, 0xf0u, 0xacu, 0xbfu, 0x9fu,
    0xcau, 0xeau, 0x4du, 0x9bu, 0x60u, 0x25u, 0x20u
};

/* =========================================================================
 * 4. Copyright-Free 4-Frame 1920x1080 H.264 & HEVC Multi-Band Vectors (VPU-04)
 *    3 CTU-64-aligned horizontal color bands per frame:
 *      Band 0 y=[0,384) -> TL(64,64); Band 1 y=[384,704) -> C(960,540);
 *      Band 2 y=[704,1080) -> BR(1856,1016).
 *    Verified 0-error on ffmpeg -xerror, macOS CoreMedia, and VideoToolbox SW.
 * ========================================================================= */

typedef struct {
    uint8_t tl_y;
    uint8_t tl_u;
    uint8_t tl_v;
    uint8_t mid_y;
    uint8_t mid_u;
    uint8_t mid_v;
    uint8_t br_y;
    uint8_t br_u;
    uint8_t br_v;
    uint8_t is_idr;
    const uint8_t *sample;
    uint32_t sample_bytes;
} ZizhanVpu1080pFrameVec;

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpu1080pAvcC[] = {
    0x01u, 0x4du, 0x40u, 0x28u, 0xffu, 0xe1u, 0x00u, 0x18u, 0x67u, 0x4du, 0x40u, 0x28u,
    0xdau, 0x01u, 0xe0u, 0x08u, 0x9fu, 0x96u, 0x10u, 0x00u, 0x00u, 0x03u, 0x00u, 0x10u,
    0x00u, 0x00u, 0x03u, 0x03u, 0xc0u, 0xf1u, 0x83u, 0x2au, 0x01u, 0x00u, 0x05u, 0x68u,
    0xefu, 0x01u, 0x0cu, 0xb2u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264_1080pAu0Avcc[] = {
    0x00u, 0x00u, 0x01u, 0xeeu, 0x65u, 0x88u, 0x84u, 0x3au, 0xfeu, 0xe6u, 0xc0u, 0xf9u,
    0x96u, 0x54u, 0xebu, 0xc7u, 0x7fu, 0xfdu, 0x69u, 0x3du, 0x2bu, 0xf8u, 0xcdu, 0x22u,
    0xe5u, 0x25u, 0xe2u, 0x93u, 0x0cu, 0xadu, 0xe0u, 0xfau, 0x71u, 0x00u, 0xcbu, 0x90u,
    0xd0u, 0xf2u, 0xe7u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x5eu, 0x5bu, 0x61u, 0x55u, 0x2bu, 0x53u,
    0xa1u, 0xfbu, 0xbfu, 0xf1u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x8cu, 0x00u, 0x00u, 0x03u, 0x00u, 0x1au, 0x30u, 0x00u, 0x00u, 0x0au, 0x30u, 0x00u,
    0x00u, 0x05u, 0xbcu, 0x00u, 0x00u, 0x03u, 0x03u, 0xe8u, 0x00u, 0x00u, 0x03u, 0x03u,
    0x24u, 0x00u, 0x00u, 0x03u, 0x03u, 0x88u, 0x00u, 0x00u, 0x03u, 0x03u, 0xf8u, 0x00u,
    0x00u, 0x04u, 0xc8u, 0x00u, 0x00u, 0x08u, 0x68u, 0x00u, 0x00u, 0x10u, 0x10u, 0x00u,
    0x00u, 0x18u, 0xa0u, 0x00u, 0x00u, 0x3bu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x0fu, 0xddu, 0xf0u, 0xa4u, 0x58u, 0x21u, 0xc4u, 0xb4u, 0xfbu, 0xdbu, 0xaau,
    0x7au, 0xfeu, 0x4bu, 0x7bu, 0xefu, 0x3eu, 0x21u, 0x11u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x0bu, 0xf2u, 0x4fu, 0xb2u, 0x7du, 0xf2u, 0x29u, 0x4eu, 0xa3u,
    0x7eu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x01u, 0x5cu, 0xc7u, 0x18u, 0xd5u, 0xa7u, 0x84u, 0x2fu, 0xffu, 0x37u,
    0xcdu, 0xc4u, 0xadu, 0xf1u, 0x9du, 0x8bu, 0xb1u, 0x11u, 0x60u, 0xe1u, 0xdfu, 0xf0u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0xfeu, 0x85u, 0xf6u, 0x4fu,
    0xbeu, 0x45u, 0x29u, 0xd4u, 0x6fu, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0xdfu
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264_1080pAu1Avcc[] = {
    0x00u, 0x00u, 0x02u, 0x90u, 0x41u, 0x9au, 0x21u, 0xcfu, 0x03u, 0xf0u, 0x0au, 0x28u,
    0x1fu, 0x87u, 0x81u, 0xf8u, 0x26u, 0xd7u, 0xc8u, 0x37u, 0xe0u, 0x7bu, 0x7au, 0x57u,
    0xffu, 0xe1u, 0x29u, 0xdau, 0x63u, 0xb3u, 0x9eu, 0x07u, 0xccu, 0x2fu, 0x0au, 0xbfu,
    0xf4u, 0x0au, 0x5bu, 0x54u, 0x15u, 0x65u, 0x05u, 0xe5u, 0x64u, 0x3fu, 0xa4u, 0xdcu,
    0x81u, 0xcdu, 0xf1u, 0x16u, 0xb3u, 0x8du, 0xc9u, 0xfbu, 0x0eu, 0xc2u, 0x87u, 0xd3u,
    0xb5u, 0xb4u, 0x24u, 0xf5u, 0xdeu, 0x2au, 0x91u, 0x4fu, 0xd2u, 0x7au, 0xf2u, 0x27u,
    0x80u, 0x31u, 0x8du, 0x9eu, 0x3du, 0xe8u, 0x6cu, 0xb1u, 0x8cu, 0x63u, 0x18u, 0xc6u,
    0x31u, 0x8cu, 0x63u, 0x18u, 0xc6u, 0x31u, 0x8cu, 0x63u, 0x0du, 0x50u, 0xffu, 0x93u,
    0xe3u, 0x34u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0x0eu, 0x00u, 0x00u,
    0x03u, 0x00u, 0x02u, 0x34u, 0x00u, 0x00u, 0x03u, 0x00u, 0x05u, 0xd0u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x11u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x36u, 0x40u, 0x00u, 0x00u,
    0x03u, 0x00u, 0xcau, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0xa0u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x0au, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x29u, 0x80u, 0x00u, 0x00u, 0x03u,
    0x00u, 0xdbu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x08u, 0xb4u, 0x02u, 0x52u, 0x3cu, 0x2du,
    0x7fu, 0xd5u, 0x2cu, 0x23u, 0xe4u, 0x4du, 0x95u, 0xc3u, 0x7bu, 0x38u, 0x7eu, 0x1au,
    0x6fu, 0x01u, 0x00u, 0xf3u, 0x7cu, 0xfeu, 0x10u, 0xfau, 0x9fu, 0xe8u, 0x12u, 0x6du,
    0xb3u, 0xf8u, 0xcau, 0xb1u, 0xdau, 0x9eu, 0x16u, 0x5du, 0x77u, 0xa8u, 0x9bu, 0x36u,
    0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu, 0x9bu, 0x36u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu,
    0x9au, 0xe2u, 0xf9u, 0xe9u, 0x8cu, 0x49u, 0x3au, 0x70u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x03u, 0x69u, 0xd4u, 0x08u, 0x5fu, 0x33u,
    0x07u, 0x7cu, 0x31u, 0xfcu, 0x19u, 0x8eu, 0x86u, 0x5cu, 0xfdu, 0xffu, 0x6fu, 0x27u,
    0xa7u, 0xf8u, 0x0cu, 0xfdu, 0xa2u, 0xd4u, 0xbfu, 0xf5u, 0x51u, 0x37u, 0x0bu, 0xcfu,
    0xaeu, 0x3eu, 0x38u, 0xf6u, 0x2cu, 0xc5u, 0x45u, 0x8du, 0xeau, 0x87u, 0x82u, 0x57u,
    0x6cu, 0xf5u, 0x13u, 0x66u, 0xcdu, 0x9bu, 0x36u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu,
    0x9bu, 0x36u, 0x4bu, 0xfcu, 0xf4u, 0xc6u, 0x24u, 0x9du, 0x38u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0x7au
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264_1080pAu2Avcc[] = {
    0x00u, 0x00u, 0x02u, 0xa3u, 0x41u, 0x9au, 0x41u, 0x84u, 0x40u, 0x9cu, 0x02u, 0x76u,
    0x02u, 0x00u, 0x0bu, 0x00u, 0x7au, 0x01u, 0x64u, 0xd7u, 0xcau, 0xc0u, 0x07u, 0xccu,
    0xb2u, 0xa1u, 0xd0u, 0x1fu, 0x03u, 0xe0u, 0x9eu, 0x1eu, 0x00u, 0x8cu, 0x25u, 0x19u,
    0xb0u, 0x82u, 0xe3u, 0x4au, 0x74u, 0xd8u, 0x83u, 0x6au, 0x02u, 0xe6u, 0x76u, 0xafu,
    0x50u, 0x37u, 0xddu, 0xe6u, 0x7eu, 0x0eu, 0x74u, 0x4eu, 0x11u, 0x72u, 0x9au, 0x75u,
    0xd1u, 0xbdu, 0x03u, 0x40u, 0xbdu, 0x89u, 0x3bu, 0x79u, 0xd3u, 0xbfu, 0xd1u, 0x0cu,
    0xcfu, 0x3du, 0xcbu, 0x34u, 0x46u, 0xc6u, 0x31u, 0x8cu, 0x63u, 0x18u, 0xc6u, 0x31u,
    0x8cu, 0x63u, 0x18u, 0xc6u, 0x31u, 0x86u, 0xc6u, 0x28u, 0x78u, 0xfau, 0xa4u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2au, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x45u, 0x40u, 0x00u, 0x00u, 0x03u, 0x00u, 0x8du, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u,
    0x74u, 0x00u, 0x00u, 0x03u, 0x00u, 0x04u, 0x64u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0du,
    0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x32u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0xa8u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0xb0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0au, 0x60u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x36u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x50u, 0x4au, 0x6cu, 0x10u, 0xecu, 0xffu, 0xf0u, 0x89u, 0x9au, 0x55u,
    0xceu, 0x46u, 0x39u, 0x34u, 0x55u, 0xf5u, 0xf1u, 0x00u, 0xbdu, 0x20u, 0x54u, 0xacu,
    0x99u, 0x03u, 0x16u, 0x11u, 0xe0u, 0x3au, 0xd8u, 0x06u, 0x36u, 0x3cu, 0x39u, 0xe4u,
    0x75u, 0xc0u, 0xd6u, 0xf8u, 0xfdu, 0x29u, 0x5eu, 0x12u, 0x11u, 0xf6u, 0xd9u, 0xfcu,
    0x61u, 0xf5u, 0x43u, 0xd0u, 0x24u, 0xdbu, 0x67u, 0xf1u, 0x95u, 0x63u, 0xb5u, 0x3cu,
    0x2cu, 0xbau, 0xefu, 0x51u, 0x36u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu, 0x9bu, 0x36u,
    0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu, 0x9bu, 0x35u, 0xc4u, 0x33u, 0xd3u, 0x18u, 0x92u,
    0x74u, 0xe0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x05u, 0x6du, 0x33u, 0xf0u, 0x4fu, 0x29u, 0xc5u, 0x01u, 0x57u, 0x70u, 0x77u, 0x0au,
    0xbau, 0x90u, 0xf7u, 0x5eu, 0xffu, 0xb7u, 0x93u, 0xd3u, 0xfcu, 0x06u, 0x7eu, 0xd1u,
    0x6au, 0x5fu, 0xfau, 0xa8u, 0x9bu, 0x85u, 0xe7u, 0xd7u, 0x1fu, 0x1cu, 0x7bu, 0x16u,
    0x62u, 0xa2u, 0xc6u, 0xf5u, 0x43u, 0xc1u, 0x2bu, 0xb6u, 0x7au, 0x89u, 0xb3u, 0x66u,
    0xcdu, 0x9bu, 0x36u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu, 0x9bu, 0x25u, 0xeeu, 0x7au,
    0x63u, 0x12u, 0x4eu, 0x9cu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x37u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuH264_1080pAu3Avcc[] = {
    0x00u, 0x00u, 0x02u, 0xb8u, 0x41u, 0x9au, 0x61u, 0x0du, 0x09u, 0x03u, 0x08u, 0x2eu,
    0x03u, 0xe0u, 0x32u, 0x3bu, 0x5fu, 0xcau, 0xc0u, 0x07u, 0xccu, 0xb2u, 0x80u, 0x13u,
    0x5fu, 0x03u, 0xd8u, 0x2du, 0x60u, 0x0fu, 0xfcu, 0x1cu, 0x66u, 0xc2u, 0x0bu, 0x8du,
    0x29u, 0xd3u, 0x62u, 0x0du, 0xa8u, 0x0bu, 0x99u, 0xdau, 0xbdu, 0x40u, 0xdfu, 0x77u,
    0x99u, 0xf8u, 0x39u, 0xd1u, 0x38u, 0x45u, 0xcau, 0x69u, 0xd7u, 0x46u, 0xf4u, 0x0du,
    0x02u, 0xf6u, 0x24u, 0xedu, 0xe7u, 0x4eu, 0xffu, 0x44u, 0x33u, 0x3cu, 0xf7u, 0x2cu,
    0xd1u, 0x1bu, 0x18u, 0xc6u, 0x31u, 0x8cu, 0x63u, 0x18u, 0xc6u, 0x31u, 0x8cu, 0x63u,
    0x18u, 0xc6u, 0x1bu, 0x18u, 0xa1u, 0xe3u, 0xeau, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0xabu, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x15u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x02u, 0x34u, 0x00u, 0x00u, 0x03u, 0x00u, 0x05u, 0xd0u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x11u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x36u, 0x40u, 0x00u, 0x00u,
    0x03u, 0x00u, 0xcau, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0xa0u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x0au, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x29u, 0x80u, 0x00u, 0x00u, 0x03u,
    0x00u, 0xdbu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u,
    0x41u, 0x29u, 0xb0u, 0x43u, 0xb3u, 0xffu, 0xc2u, 0x3fu, 0x4cu, 0x55u, 0xe3u, 0x3bu,
    0x8fu, 0xd7u, 0x0eu, 0x28u, 0x6cu, 0xb4u, 0xdau, 0x53u, 0x13u, 0xb5u, 0xc5u, 0x87u,
    0x87u, 0x69u, 0x45u, 0x33u, 0x84u, 0x19u, 0x0bu, 0x9bu, 0xc8u, 0x39u, 0x46u, 0x9au,
    0xb2u, 0x61u, 0x37u, 0xa0u, 0x90u, 0xb9u, 0xaau, 0xfau, 0x52u, 0xbcu, 0x24u, 0x23u,
    0xedu, 0xb3u, 0xf8u, 0xc3u, 0xeau, 0x87u, 0xa0u, 0x49u, 0xb6u, 0xcfu, 0xe3u, 0x2au,
    0xc7u, 0x6au, 0x78u, 0x59u, 0x75u, 0xdeu, 0xa2u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu,
    0x9bu, 0x36u, 0x6cu, 0xd9u, 0xb3u, 0x66u, 0xcdu, 0x9bu, 0x36u, 0x6bu, 0x88u, 0x67u,
    0xa6u, 0x31u, 0x24u, 0xe9u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x0bu, 0x09u, 0xf0u, 0x3fu, 0xafu, 0x12u, 0xa7u, 0x59u, 0x05u,
    0x2cu, 0x56u, 0x17u, 0xd1u, 0xa7u, 0xf6u, 0x61u, 0xc5u, 0xe8u, 0x2au, 0xa7u, 0x39u,
    0x45u, 0xbcu, 0x82u, 0x59u, 0xa6u, 0x1eu, 0x19u, 0x21u, 0xecu, 0x87u, 0xccu, 0x72u,
    0xf8u, 0x0du, 0xc0u, 0x9eu, 0x9fu, 0xe0u, 0x33u, 0xf5u, 0x8bu, 0x52u, 0xffu, 0xd5u,
    0x44u, 0xdcu, 0x2fu, 0x3eu, 0xb8u, 0xf8u, 0xe3u, 0xd8u, 0xb3u, 0x15u, 0x16u, 0x37u,
    0xaau, 0x1eu, 0x09u, 0x5du, 0xb3u, 0xd4u, 0x4du, 0x9bu, 0x36u, 0x6cu, 0xd9u, 0xb3u,
    0x66u, 0xcdu, 0x9bu, 0x36u, 0x6cu, 0xd9u, 0x2fu, 0x73u, 0xd3u, 0x18u, 0x92u, 0x74u,
    0xe0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x09u, 0xb8u
};

ZIZHAN_VPU_UNUSED static const ZizhanVpu1080pFrameVec kZizhanVpuH264_1080pVecs[4] = {
    {82u,  90u,  240u, 145u, 54u,  34u,  41u,  240u, 110u, 1u, kZizhanVpuH264_1080pAu0Avcc, (uint32_t)sizeof(kZizhanVpuH264_1080pAu0Avcc)},
    {210u, 16u,  146u, 106u, 202u, 222u, 170u, 166u, 16u,  0u, kZizhanVpuH264_1080pAu1Avcc, (uint32_t)sizeof(kZizhanVpuH264_1080pAu1Avcc)},
    {64u,  160u, 96u,  192u, 96u,  160u, 128u, 64u,  192u, 0u, kZizhanVpuH264_1080pAu2Avcc, (uint32_t)sizeof(kZizhanVpuH264_1080pAu2Avcc)},
    {180u, 112u, 72u,  76u,  184u, 148u, 220u, 128u, 128u, 0u, kZizhanVpuH264_1080pAu3Avcc, (uint32_t)sizeof(kZizhanVpuH264_1080pAu3Avcc)}
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpu1080pHvcC[] = {
    0x01u, 0x01u, 0x60u, 0x00u, 0x00u, 0x00u, 0x90u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u,
    0x78u, 0xf0u, 0x00u, 0xfcu, 0xfdu, 0xf8u, 0xf8u, 0x00u, 0x00u, 0x0fu, 0x03u, 0xa0u,
    0x00u, 0x01u, 0x00u, 0x18u, 0x40u, 0x01u, 0x0cu, 0x01u, 0xffu, 0xffu, 0x01u, 0x60u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x78u, 0xbau, 0x02u, 0x40u, 0xa1u, 0x00u, 0x01u, 0x00u, 0x29u, 0x42u, 0x01u, 0x01u,
    0x01u, 0x60u, 0x00u, 0x00u, 0x03u, 0x00u, 0x90u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x78u, 0xa0u, 0x03u, 0xc0u, 0x80u, 0x10u, 0xe5u, 0x96u, 0xeau, 0x49u,
    0x32u, 0xb9u, 0xa0u, 0x20u, 0x00u, 0x00u, 0x03u, 0x00u, 0x20u, 0x00u, 0x00u, 0x03u,
    0x03u, 0xc1u, 0xa2u, 0x00u, 0x01u, 0x00u, 0x06u, 0x44u, 0x01u, 0xc1u, 0x71u, 0xa3u,
    0x12u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevc_1080pAu0Hvcc[] = {
    0x00u, 0x00u, 0x05u, 0xcfu, 0x28u, 0x01u, 0xafu, 0x04u, 0xf0u, 0x89u, 0xf2u, 0xd3u,
    0xa1u, 0x36u, 0x5cu, 0xa8u, 0x12u, 0xa4u, 0xc8u, 0x91u, 0x02u, 0x44u, 0x89u, 0x12u,
    0x20u, 0x41u, 0xaau, 0x2cu, 0xfeu, 0x0au, 0xd7u, 0xffu, 0xffu, 0x2au, 0x71u, 0xecu,
    0xbfu, 0x27u, 0x1au, 0xa8u, 0xd3u, 0x7cu, 0xe9u, 0x32u, 0x53u, 0x92u, 0xe2u, 0xd3u,
    0xb8u, 0x32u, 0x57u, 0x19u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0cu, 0xd8u, 0x00u, 0x7fu, 0x25u, 0x71u, 0x90u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x16u, 0x50u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x06u, 0xccu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0du, 0x18u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x30u, 0x60u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x08u, 0x68u, 0x11u, 0x7fu, 0xfeu, 0xdfu, 0x7du, 0xb3u, 0xb1u,
    0x7fu, 0xe9u, 0xd9u, 0xffu, 0xffu, 0x5au, 0x24u, 0xc6u, 0xdcu, 0x74u, 0x38u, 0xe2u,
    0x92u, 0x9cu, 0xaau, 0x82u, 0xb7u, 0x8du, 0x44u, 0x58u, 0x21u, 0x38u, 0xc9u, 0xa2u,
    0xecu, 0x87u, 0x62u, 0x03u, 0x07u, 0x18u, 0x5cu, 0xc7u, 0x56u, 0x75u, 0x36u, 0x2du,
    0xccu, 0x0fu, 0x63u, 0x85u, 0xacu, 0x8cu, 0x27u, 0xf1u, 0x5bu, 0xabu, 0xf0u, 0x68u,
    0x2bu, 0x91u, 0x5fu, 0x31u, 0x11u, 0x79u, 0x81u, 0x54u, 0x24u, 0x58u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x94u,
    0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x03u, 0x86u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x08u, 0x68u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x10u, 0x30u, 0x17u, 0xafu, 0xffu, 0x7du, 0xffu, 0x19u, 0x4fu,
    0xd1u, 0xbeu, 0xfcu, 0x33u, 0xf1u, 0xf9u, 0x5cu, 0x58u, 0x2fu, 0x05u, 0xf8u, 0x56u,
    0x11u, 0x6fu, 0xf2u, 0xbeu, 0x54u, 0x84u, 0xa1u, 0x75u, 0x3du, 0x2bu, 0xbdu, 0x72u,
    0xecu, 0x40u, 0x68u, 0x73u, 0x7du, 0x5du, 0xefu, 0x01u, 0x58u, 0xafu, 0x4cu, 0x9au,
    0x9cu, 0x56u, 0xe8u, 0xc8u, 0x76u, 0xe0u, 0x3cu, 0x4au, 0x0fu, 0xf2u, 0x21u, 0xa2u,
    0x95u, 0x9bu, 0x31u, 0x8du, 0xb8u, 0x0fu, 0x36u, 0x86u, 0x8bu, 0xd0u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x0du, 0x08u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x1du, 0xf0u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x29u,
    0x60u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x30u, 0xe0u, 0x00u, 0x06u, 0xecu, 0x67u, 0xb2u, 0x1bu, 0xcau, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x52u, 0x40u
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevc_1080pAu1Hvcc[] = {
    0x00u, 0x00u, 0x02u, 0x8au, 0x02u, 0x01u, 0xd0u, 0x09u, 0x7eu, 0x10u, 0xc6u, 0x08u,
    0x61u, 0x13u, 0x75u, 0x1cu, 0x4fu, 0xb8u, 0xe5u, 0xadu, 0x3au, 0xe3u, 0x55u, 0xb6u,
    0xd3u, 0xaeu, 0xc0u, 0x31u, 0x1fu, 0x53u, 0x58u, 0xfcu, 0x3du, 0x23u, 0xffu, 0xfau,
    0x2eu, 0x2fu, 0xffu, 0xb7u, 0xb7u, 0xfeu, 0x89u, 0x07u, 0xc3u, 0x60u, 0x11u, 0xa0u,
    0x94u, 0x01u, 0xeeu, 0xd0u, 0x59u, 0xf8u, 0x08u, 0x90u, 0x00u, 0x00u, 0x03u, 0x01u,
    0x15u, 0x00u, 0x14u, 0xd1u, 0x7au, 0xaeu, 0x70u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x24u, 0xe0u, 0xc7u, 0x30u, 0x99u, 0xf5u, 0xedu, 0x88u, 0xc1u, 0xddu, 0x98u, 0x2fu,
    0xc4u, 0xc0u, 0x12u, 0x02u, 0x40u, 0x00u, 0x07u, 0x0cu, 0x00u, 0x00u, 0x03u, 0x01u,
    0xf5u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x1au, 0xf0u, 0x9eu, 0x4bu, 0x2bu, 0x41u, 0x1au, 0x1fu, 0xddu, 0x03u, 0x60u, 0xb0u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x5bu, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x03u,
    0xeeu, 0x8du, 0x89u, 0x40u, 0x1eu, 0xbfu, 0x20u, 0x00u, 0x01u, 0xd6u, 0x6bu, 0x18u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0xdbu, 0x80u, 0x00u, 0x00u, 0x0eu,
    0xc4u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x16u, 0x30u, 0x00u, 0x03u, 0x2cu, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x13u, 0x50u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x42u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0xe7u, 0x6cu,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x17u, 0x10u, 0x2eu, 0x7fu, 0xffu, 0xffu, 0xfdu,
    0x88u, 0x1du, 0xe7u, 0xfau, 0x99u, 0x1au, 0x89u, 0xd1u, 0x90u, 0x40u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x69u, 0xc0u, 0x00u, 0x00u, 0x05u, 0x74u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0x18u, 0xc0u, 0xa2u, 0xf6u, 0x09u,
    0x49u, 0x9au, 0x00u, 0x00u, 0x03u, 0x00u, 0x07u, 0xf8u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x01u, 0x0bu, 0x00u, 0x00u, 0x0fu, 0x08u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x03u, 0x26u, 0xd6u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x17u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x08u, 0xa8u, 0x00u, 0x00u, 0x03u, 0x02u, 0x26u, 0x43u, 0x3fu,
    0xfeu, 0xefu, 0xfcu, 0xf9u, 0xf6u, 0x1eu, 0x4du, 0xbau, 0x7fu, 0x4bu, 0x57u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x2eu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x02u, 0x8au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x66u,
    0xbau, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x02u, 0x16u, 0xc0u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x08u, 0x76u, 0x9fu, 0x5cu,
    0xccu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x6bu, 0x00u, 0x82u,
    0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x3cu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x51u,
    0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2fu,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x13u, 0x42u, 0x2au, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0cu, 0x58u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x2au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x04u, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0eu, 0xc8u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x0cu, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2du, 0xa0u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0x1au
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevc_1080pAu2Hvcc[] = {
    0x00u, 0x00u, 0x02u, 0x88u, 0x02u, 0x01u, 0xd0u, 0x11u, 0xffu, 0x84u, 0x46u, 0x08u,
    0x41u, 0x13u, 0x73u, 0x1cu, 0x10u, 0x38u, 0xe5u, 0xafu, 0x36u, 0xdbu, 0x55u, 0x36u,
    0xd3u, 0xaeu, 0xc0u, 0x3au, 0xd7u, 0x78u, 0x7fu, 0xffu, 0xafu, 0x7fu, 0xf7u, 0xffu,
    0x3du, 0xffu, 0xffu, 0xf2u, 0xdbu, 0x45u, 0xc4u, 0xb9u, 0x01u, 0x6au, 0xd6u, 0xf6u,
    0xc5u, 0xa1u, 0x4bu, 0x84u, 0xbfu, 0x3eu, 0xecu, 0x27u, 0x40u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x07u, 0x08u, 0x00u, 0x00u, 0x0au, 0x60u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x03u, 0xb6u, 0x00u, 0x00u, 0x03u, 0x00u, 0x4fu,
    0x40u, 0xc6u, 0x6eu, 0x95u, 0x6du, 0x6cu, 0x0fu, 0xf0u, 0x58u, 0x00u, 0x80u, 0x95u,
    0x80u, 0x77u, 0x03u, 0x82u, 0x74u, 0x00u, 0x00u, 0x61u, 0x2eu, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x10u,
    0xf0u, 0x9du, 0x80u, 0xacu, 0x08u, 0xb3u, 0x5du, 0x00u, 0x1du, 0x9eu, 0x80u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0x06u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0x51u, 0x8du, 0x8au,
    0x8du, 0xc0u, 0x01u, 0x3au, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0bu, 0xa8u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x05u, 0x28u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0xb9u, 0xe1u, 0xdeu, 0xcbu, 0x7bu, 0x3cu, 0x00u, 0x01u, 0x8bu,
    0x00u, 0x00u, 0x26u, 0xc0u, 0x02u, 0xa0u, 0x04u, 0xccu, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x15u, 0x70u, 0x65u, 0xe9u, 0xffu, 0xfau, 0x7fu, 0xe5u, 0xc9u,
    0xefu, 0xffu, 0x8bu, 0xd7u, 0x1cu, 0xecu, 0x5au, 0xd2u, 0x1cu, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x18u, 0x30u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x11u, 0x70u, 0x00u, 0xcdu,
    0x03u, 0x66u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x31u, 0x20u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x1au, 0xf0u, 0x00u, 0x00u, 0x03u, 0x00u, 0xcfu, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x08u, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0xd6u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x03u, 0x5eu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x3bu, 0x60u, 0x00u, 0x01u, 0xfeu, 0x43u, 0x3fu, 0xffu,
    0x4fu, 0xfdu, 0x8eu, 0x7du, 0x87u, 0x60u, 0xe8u, 0x2cu, 0x5fu, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x2eu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u,
    0x8au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x66u, 0xbau, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x02u, 0x16u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x08u, 0x76u, 0x9fu, 0x5cu, 0xccu, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x6bu, 0x00u, 0x82u, 0x80u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x3cu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x51u, 0xc0u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2fu, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x13u, 0x42u, 0x2au, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0cu, 0x58u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x2au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x04u, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0eu, 0xc8u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x0cu,
    0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2du, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x02u, 0x1au
};

ZIZHAN_VPU_UNUSED static const uint8_t kZizhanVpuHevc_1080pAu3Hvcc[] = {
    0x00u, 0x00u, 0x02u, 0x89u, 0x02u, 0x01u, 0xd0u, 0x19u, 0xffu, 0x84u, 0x46u, 0x08u,
    0x41u, 0x13u, 0x73u, 0x1cu, 0x10u, 0x38u, 0xe5u, 0xafu, 0x36u, 0xdbu, 0x55u, 0xb6u,
    0xd3u, 0xaeu, 0xc0u, 0x3au, 0xd7u, 0x78u, 0x77u, 0xffu, 0x8fu, 0x7fu, 0xffu, 0xfbu,
    0x7fu, 0xffu, 0xfdu, 0xf6u, 0xd1u, 0x71u, 0x2eu, 0x40u, 0x5au, 0xb5u, 0xbdu, 0xb1u,
    0x68u, 0x52u, 0xe1u, 0x2fu, 0xcfu, 0xbbu, 0x09u, 0xd0u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0xc2u, 0x00u, 0x00u, 0x03u, 0x02u, 0x98u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0xedu, 0x80u, 0x00u, 0x00u, 0x13u,
    0xd0u, 0xc6u, 0x6eu, 0x95u, 0x6du, 0x6cu, 0x0fu, 0xf0u, 0x58u, 0x00u, 0x80u, 0x95u,
    0x80u, 0x77u, 0x03u, 0x82u, 0x74u, 0x00u, 0x00u, 0x61u, 0x2eu, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x10u,
    0xf0u, 0x9du, 0x80u, 0xacu, 0x08u, 0xb3u, 0x5du, 0x00u, 0x1du, 0x9eu, 0x80u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x02u, 0x06u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x01u, 0x51u, 0x8du, 0x8au,
    0x8du, 0xc0u, 0x01u, 0x3au, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0bu, 0xa8u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x05u, 0x28u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0xb9u, 0xe1u, 0xdeu, 0xcbu, 0x7bu, 0x3cu, 0x00u, 0x01u, 0x8bu,
    0x00u, 0x00u, 0x26u, 0xc0u, 0x02u, 0xa0u, 0x04u, 0xccu, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x15u, 0x70u, 0x65u, 0xe9u, 0xffu, 0xffu, 0xffu, 0xe4u, 0x69u,
    0xe5u, 0x7fu, 0x71u, 0x97u, 0x1cu, 0xdfu, 0x5bu, 0x48u, 0x70u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x60u, 0xc0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x11u, 0x70u, 0x00u, 0xcdu,
    0x03u, 0x66u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x31u, 0x20u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x1au, 0xf0u, 0x00u, 0x00u, 0x03u, 0x00u, 0xcfu, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x08u, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0xd6u, 0x80u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x03u, 0x5eu, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x3bu, 0x60u, 0x00u, 0x01u, 0xfeu, 0x43u, 0x3fu, 0xfeu,
    0xefu, 0xfeu, 0x4eu, 0x7du, 0x87u, 0xcbu, 0x9bu, 0xa7u, 0xd5u, 0xbfu, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x2eu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x02u, 0x8au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x66u, 0xbau,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x02u, 0x16u, 0xc0u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x08u, 0x76u, 0x9fu, 0x5cu, 0xccu,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x01u, 0x6bu, 0x00u, 0x82u, 0x80u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x3cu, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x51u, 0xc0u,
    0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2fu, 0x00u,
    0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x13u, 0x42u, 0x2au, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0cu, 0x58u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x2au, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x04u, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x0eu, 0xc8u, 0x00u, 0x00u,
    0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u, 0x03u, 0x00u, 0x00u,
    0x0cu, 0x18u, 0x00u, 0x00u, 0x03u, 0x00u, 0x2du, 0xa0u, 0x00u, 0x00u, 0x03u, 0x00u,
    0x00u, 0x03u, 0x00u, 0x02u, 0x1au
};

ZIZHAN_VPU_UNUSED static const ZizhanVpu1080pFrameVec kZizhanVpuHevc_1080pVecs[4] = {
    {96u,  80u,  200u, 164u, 68u,  52u,  56u,  212u, 120u, 1u, kZizhanVpuHevc_1080pAu0Hvcc, (uint32_t)sizeof(kZizhanVpuHevc_1080pAu0Hvcc)},
    {196u, 44u,  156u, 88u,  188u, 204u, 152u, 172u, 44u,  0u, kZizhanVpuHevc_1080pAu1Hvcc, (uint32_t)sizeof(kZizhanVpuHevc_1080pAu1Hvcc)},
    {72u,  176u, 84u,  204u, 84u,  176u, 116u, 72u,  184u, 0u, kZizhanVpuHevc_1080pAu2Hvcc, (uint32_t)sizeof(kZizhanVpuHevc_1080pAu2Hvcc)},
    {168u, 120u, 64u,  92u,  168u, 160u, 212u, 136u, 116u, 0u, kZizhanVpuHevc_1080pAu3Hvcc, (uint32_t)sizeof(kZizhanVpuHevc_1080pAu3Hvcc)}
};

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_MULTI_PLAN_H */
