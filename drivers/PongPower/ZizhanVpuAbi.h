/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Pure-C userland/kernel shared ABI contract for ZizhanVpuService
 * and ZizhanVpuUserClient on Xiaomi MIX Fold 2 (zizhan, SM8475, iPadOS 18.7.10 / 22H374).
 *
 * Strictly aligned with docs/research/2026-11-30-vpu03-videotoolbox-bridge.md §2.1-2.3:
 *   - Service & UserClient names, NativeSandboxGrantProcess 16-byte p_comm whitelist;
 *   - Selectors 0..5 (OpenSession, Configure, DecodeFrame, Flush, CloseSession, QueryStats);
 *   - Client memory mappings (type 0 = 4 MiB input ring, type 1 = 4 MiB shared NV12 output);
 *   - 1920x1088@60 hardware decode admission gate & selector/bounds validators.
 *
 * Zero IOKit dependencies; shared by XNU kernel driver, vpu-bench18 CLI, and host ASan/UBSan tests. */
#ifndef ZIZHAN_VPU_ABI_H
#define ZIZHAN_VPU_ABI_H

#include <stddef.h>
#include <stdint.h>
#include "ZizhanVpuPlan.h"

#ifdef __cplusplus
extern "C" {
#endif

#define ZIZHAN_VPU_SERVICE_CLASS        "ZizhanVpuService"
#define ZIZHAN_VPU_USERCLIENT_CLASS     "ZizhanVpuUserClient"

/* Matches IOUserClient.cpp:4621 proc_selfname(name, 17) 16-char p_comm truncation */
#define ZIZHAN_VPU_SANDBOX_GRANT_LIST \
    "vt-bench18,vpu-bench18,ZizhanCompatSuit,ZizhanDemoApp,mediaserverd,VTDecoderXPCServ"

#define ZIZHAN_VPU_ABI_VERSION          0x5a565031u /* 'ZVP1' */
#define ZIZHAN_VPU_MAX_HW_SESSIONS      2u
#define ZIZHAN_VPU_IDLE_OFF_TIMEOUT_MS  1500u
#define ZIZHAN_VPU_SLEEP_PREEMPT_MS     300u
#define ZIZHAN_VPU_CMD_TIMEOUT_MS       500u
#define ZIZHAN_VPU_FRAME_TIMEOUT_MS     2000u

/* Per-session shared memory apertures & SMMU IOVA sub-arenas
 * VPU-04 1080p + dual-session sizing:
 *   - 2 MiB per input slot (8 MiB input ring) holds >= 1 MiB high-bitrate 1080p IDR frames plus
 *     prepended Annex-B VPS/SPS/PPS parameter sets without truncation or ERR_BUSY;
 *   - 384 MiB (0x18000000) per-session SMMU sub-arena fits 1080p HEVC internal+DPB+RAW (~205 MiB)
 *     plus up to 32 cached zero-copy 1080p MiniIOSurface slots (~96 MiB) with >80 MiB spare;
 *   - [0x25800000, 0x6e000000) = 1160 MiB aperture (1 L1 + 2 L2 + 580 L3 = 583 <= 600 table pages). */
#define ZIZHAN_VPU_INPUT_SLOT_COUNT     4u
#define ZIZHAN_VPU_INPUT_SLOT_BYTES     (2u * 1024u * 1024u) /* 2 MiB per slot */
#define ZIZHAN_VPU_INPUT_RING_BYTES     (ZIZHAN_VPU_INPUT_SLOT_COUNT * ZIZHAN_VPU_INPUT_SLOT_BYTES) /* 8 MiB */
#define ZIZHAN_VPU_SHARED_RAW_BYTES     (4u * 1024u * 1024u) /* 4 MiB (>= 1920x1088 NV12 3.0 MiB) */
#define ZIZHAN_VPU_EXTRADATA_MAX_BYTES  1024u

#define ZIZHAN_VPU_SESSION_ARENA_BASE   0x26000000u
#define ZIZHAN_VPU_SESSION_ARENA_STRIDE 0x18000000u /* 384 MiB per session slot */
#define ZIZHAN_VPU_SMMU_APERTURE_BASE   0x25800000ULL
#define ZIZHAN_VPU_SMMU_APERTURE_END    0x6e000000ULL
#define ZIZHAN_VPU_SMMU_APERTURE_BYTES  (ZIZHAN_VPU_SMMU_APERTURE_END - ZIZHAN_VPU_SMMU_APERTURE_BASE)
#define ZIZHAN_VPU_SMMU_TABLE_PAGES     600u

enum ZizhanVpuSelector {
    ZizhanVpuSelOpenSession  = 0u,
    ZizhanVpuSelConfigure    = 1u,
    ZizhanVpuSelDecodeFrame  = 2u,
    ZizhanVpuSelFlush        = 3u,
    ZizhanVpuSelCloseSession = 4u,
    ZizhanVpuSelQueryStats   = 5u,
    ZizhanVpuSelCount        = 6u
};

enum ZizhanVpuMemoryType {
    kZizhanVpuMemInputRing    = 0u,
    kZizhanVpuMemSharedRawOut = 1u
};

enum ZizhanVpuCodecId {
    ZIZHAN_VPU_CODEC_NONE = 0u,
    ZIZHAN_VPU_CODEC_H264 = 1u, /* AVC */
    ZIZHAN_VPU_CODEC_HEVC = 2u  /* H.265 */
};

enum ZizhanVpuNalFormat {
    ZIZHAN_VPU_NAL_FMT_ANNEXB = 0u,
    ZIZHAN_VPU_NAL_FMT_AVCC   = 1u,
    ZIZHAN_VPU_NAL_FMT_HVCC   = 2u
};

enum ZizhanVpuOutputOrder {
    ZIZHAN_VPU_ORDER_DISPLAY = 0u,
    ZIZHAN_VPU_ORDER_DECODE  = 1u
};

#define ZIZHAN_VPU_PIXFMT_NV12_VIDEO    0x34323076u /* '420v' */
#define ZIZHAN_VPU_PIXFMT_NV12_FULL     0x34323066u /* '420f' */

/* ZizhanVpuOpenArgs::flags */
#define ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER       (1u << 0)
#define ZIZHAN_VPU_OPEN_FLAG_ZERO_COPY_SURFACE  (1u << 1)
#define ZIZHAN_VPU_OPEN_FLAGS_VALID_MASK        0x3u

/* ZizhanVpuDecodeArgs::flags */
#define ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT           (1u << 0)
#define ZIZHAN_VPU_DEC_FLAG_KEYFRAME            (1u << 1)
#define ZIZHAN_VPU_DEC_FLAG_EOS                 (1u << 2)
#define ZIZHAN_VPU_DEC_FLAG_ASYNC               (1u << 3)
#define ZIZHAN_VPU_DEC_FLAGS_VALID_MASK         0xfu

/* ZizhanVpuDecodeOut::out_flags */
#define ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT          (1u << 0)
#define ZIZHAN_VPU_OUT_FLAG_ZERO_COPY           (1u << 1)
#define ZIZHAN_VPU_OUT_FLAG_BOUNCE_COPY         (1u << 2)
#define ZIZHAN_VPU_OUT_FLAG_DROPPED             (1u << 3)
#define ZIZHAN_VPU_OUT_FLAG_SHARED_RAW          (1u << 4)
#define ZIZHAN_VPU_OUT_FLAG_KEYFRAME            (1u << 5)
#define ZIZHAN_VPU_OUT_FLAG_DRC_PENDING         (1u << 6)

/* ZizhanVpuFlushArgs::mode */
enum ZizhanVpuFlushMode {
    ZIZHAN_VPU_FLUSH_DRAIN = 0u,
    ZIZHAN_VPU_FLUSH_RESET = 1u
};

/* ZizhanVpuDecodeOut::status & service error codes */
enum ZizhanVpuStatus {
    ZIZHAN_VPU_STATUS_OK                 = 0,
    ZIZHAN_VPU_STATUS_NEED_MORE          = 1,   /* Input queued; reorder window waiting for more frames or DRAIN */
    ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE = 2,   /* Zero-copy DynamicIpsc paused PORT_BITSTREAM awaiting new pool surfaces */
    ZIZHAN_VPU_STATUS_ERR_ABI            = -100,
    ZIZHAN_VPU_STATUS_ERR_BAD_ARG        = -101,
    ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED    = -102,
    ZIZHAN_VPU_STATUS_ERR_BUSY           = -103,
    ZIZHAN_VPU_STATUS_ERR_SLEEPING       = -104,
    ZIZHAN_VPU_STATUS_ERR_QUARANTINED    = -105,
    ZIZHAN_VPU_STATUS_ERR_NO_MEMORY      = -106,
    ZIZHAN_VPU_STATUS_ERR_FW_MISSING     = -107,
    ZIZHAN_VPU_STATUS_ERR_HW_BOOT        = -108,
    ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT    = -109,
    ZIZHAN_VPU_STATUS_ERR_HFI_SESSION    = -110,
    ZIZHAN_VPU_STATUS_ERR_TIMEOUT        = -111,
    ZIZHAN_VPU_STATUS_ERR_NOT_FOUND      = -112,
    ZIZHAN_VPU_STATUS_ERR_BAD_STATE      = -113,
    ZIZHAN_VPU_STATUS_ERR_ABORTED        = -114
};

/* Explicit runtime PM states matching §2.3 state machine */
enum ZizhanVpuHwPmPhase {
    ZIZHAN_VPU_PM_OFF             = 0u,
    ZIZHAN_VPU_PM_BOOTING         = 1u,
    ZIZHAN_VPU_PM_ACTIVE          = 2u,
    ZIZHAN_VPU_PM_IDLE_TIMER      = 3u,
    ZIZHAN_VPU_PM_POWERING_OFF    = 4u,
    ZIZHAN_VPU_PM_SLEEP_SUSPENDED = 5u
};

/* Selector 0: OpenSession (32 B in -> 32 B out) */
typedef struct {
    uint32_t abi_version;
    uint32_t codec;          /* ZIZHAN_VPU_CODEC_H264 (1) or ZIZHAN_VPU_CODEC_HEVC (2) */
    uint32_t width;
    uint32_t height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t flags;          /* ZIZHAN_VPU_OPEN_FLAG_* */
    uint32_t reserved;
} ZizhanVpuOpenArgs;

typedef struct {
    uint32_t session_id;
    uint32_t ring_bytes;
    uint32_t max_frame_bytes;
    uint32_t hw_pm_state;
    uint64_t session_iova_base;
    uint64_t reserved;
} ZizhanVpuOpenOut;

/* Selector 1: Configure (1088 B in -> 1 scalar out: min_output_buffers) */
typedef struct {
    uint32_t abi_version;
    uint32_t session_id;
    uint32_t nal_format;     /* 0 = ANNEXB, 1 = AVCC, 2 = HVCC */
    uint32_t pixel_format;   /* '420v' (0x34323076) or '420f' (0x34323066) */
    uint32_t output_order;   /* 0 = DISPLAY_ORDER, 1 = DECODE_ORDER (0x0300015b) */
    uint32_t width;          /* optional update within session budget (0 = keep OpenSession width) */
    uint32_t height;         /* optional update within session budget (0 = keep OpenSession height) */
    uint32_t extradata_bytes;/* <= 1024 */
    uint64_t reserved[4];
    uint8_t  extradata[ZIZHAN_VPU_EXTRADATA_MAX_BYTES];
} ZizhanVpuConfigArgs;

/* Selector 2: DecodeFrame (64 B in -> 96 B out) */
typedef struct {
    uint32_t session_id;
    uint32_t flags;          /* ZIZHAN_VPU_DEC_FLAG_* */
    uint64_t frame_id;
    int64_t  pts_us;
    uint32_t ring_offset;
    uint32_t bitstream_bytes;
    uint32_t dst_iosurface_id; /* 0 = write to kZizhanVpuMemSharedRawOut */
    uint32_t timeout_ms;
    uint64_t reserved[3];
} ZizhanVpuDecodeArgs;

typedef struct {
    int32_t  status;         /* 0 = OK, >0 = NEED_MORE, <0 = error */
    uint32_t out_flags;      /* ZIZHAN_VPU_OUT_FLAG_* */
    uint64_t out_frame_id;
    int64_t  out_pts_us;
    uint32_t coded_width;
    uint32_t coded_height;
    uint32_t crop_left;
    uint32_t crop_top;
    uint32_t crop_width;
    uint32_t crop_height;
    uint32_t y_stride;
    uint32_t uv_stride;
    uint32_t uv_offset;
    uint32_t filled_bytes;
    uint32_t pic_type;
    uint32_t decode_lat_us;
    uint64_t reserved[3];
} ZizhanVpuDecodeOut;

/* Selector 3: Flush (16 B in -> 32 B out) */
typedef struct {
    uint32_t session_id;
    uint32_t mode;           /* 0 = DRAIN, 1 = RESET/SEEK */
    uint32_t timeout_ms;
    uint32_t flags;          /* bit0: POP_ONE_READY_FRAME into shared raw out */
} ZizhanVpuFlushArgs;

typedef struct {
    int32_t  status;
    uint32_t drained_count;
    uint32_t ready_remaining;
    uint32_t last_filled_bytes;
    uint64_t last_frame_id;
    int64_t  last_pts_us;
} ZizhanVpuFlushOut;

/* Exact 256-byte QueryStats output structure (116 B telemetry + 140 B SFR assertion tail = 256 B) */
typedef struct {
    uint32_t abi_version;        /* 0x00 (0) */
    uint32_t pm_state;           /* 0x04 (4) */
    uint32_t active_sessions;    /* 0x08 (8) */
    uint32_t sleep_busy;         /* 0x0c (12) */
    uint32_t hw_power_ons;       /* 0x10 (16) */
    uint32_t hw_power_offs;      /* 0x14 (20) */
    uint32_t autosuspend_offs;   /* 0x18 (24) */
    uint32_t sleep_preempt_offs; /* 0x1c (28) */
    uint64_t frames_in;          /* 0x20 (32) */
    uint64_t frames_out;         /* 0x28 (40) */
    uint64_t frames_dropped;     /* 0x30 (48) */
    uint64_t zero_copy_frames;   /* 0x38 (56) */
    uint64_t bounce_copy_frames; /* 0x40 (64) */
    int64_t  pas_shutdown_x0;    /* 0x48 (72) */
    uint32_t smmu_bank;          /* 0x50 (80) */
    uint32_t smmu_slot_ns;       /* 0x54 (84) */
    uint32_t smmu_slot_pixel;    /* 0x58 (88) */
    uint32_t smmu_quarantined;   /* 0x5c (92) */
    uint32_t last_smmu_fsr;      /* 0x60 (96) */
    uint32_t last_hfi_err;       /* 0x64 (100) */
    uint32_t irq_count;          /* 0x68 (104) */
    uint32_t last_decode_lat_us; /* 0x6c (108) */
    uint32_t idle_timer_armed;   /* 0x70 (112) */
    char     sfr_tail[140];      /* 0x74..0xff (116..255, 140 B) */
} ZizhanVpuStatsOut;

ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuOpenArgs) == 32u, "ZizhanVpuOpenArgs must be 32 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuOpenOut) == 32u, "ZizhanVpuOpenOut must be 32 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuConfigArgs) == 1088u, "ZizhanVpuConfigArgs must be 1088 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuDecodeArgs) == 64u, "ZizhanVpuDecodeArgs must be 64 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuDecodeOut) == 96u, "ZizhanVpuDecodeOut must be 96 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuFlushArgs) == 16u, "ZizhanVpuFlushArgs must be 16 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuFlushOut) == 32u, "ZizhanVpuFlushOut must be 32 bytes");
ZIZHAN_VPU_STATIC_ASSERT(sizeof(ZizhanVpuStatsOut) == 256u, "ZizhanVpuStatsOut must be 256 bytes");

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_abi_to_hfi_codec(uint32_t abi_codec) {
    if (abi_codec == ZIZHAN_VPU_CODEC_H264) {
        return ZIZHAN_HFI_CODEC_DECODE_AVC;
    }
    if (abi_codec == ZIZHAN_VPU_CODEC_HEVC) {
        return ZIZHAN_HFI_CODEC_DECODE_HEVC;
    }
    return 0u;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_ceil_fps(uint32_t fps_num, uint32_t fps_den) {
    if (fps_num == 0u || fps_den == 0u) {
        return 0u;
    }
    const uint64_t num = (uint64_t)fps_num;
    const uint64_t den = (uint64_t)fps_den;
    const uint64_t ceil_val = (num + den - 1ULL) / den;
    if (ceil_val > 0xffffffffULL) {
        return 0xffffffffu;
    }
    return (uint32_t)ceil_val;
}

/* Validates OpenSession stream parameters against SM8475 VPU-01a <= 1920x1088@60 budget
 * and active session concurrency limits without touching hardware. */
ZIZHAN_VPU_INLINE int zizhan_vpu_decode_budget_allow(uint32_t abi_codec,
                                                     uint32_t width,
                                                     uint32_t height,
                                                     uint32_t fps_num,
                                                     uint32_t fps_den,
                                                     uint32_t active_sessions,
                                                     uint64_t active_vpu_bytes,
                                                     uint64_t *est_bytes_out) {
    if (est_bytes_out) {
        *est_bytes_out = 0ULL;
    }
    const uint32_t hfi_codec = zizhan_vpu_abi_to_hfi_codec(abi_codec);
    if (hfi_codec == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    /* Reject odd YUV420 dimensions as well as out-of-range dimensions */
    if ((width & 1u) != 0u || (height & 1u) != 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    uint32_t eff_fps = 30u;
    if (fps_num != 0u || fps_den != 0u) {
        eff_fps = zizhan_vpu_ceil_fps(fps_num, fps_den);
        if (eff_fps == 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
    }
    if (active_sessions >= ZIZHAN_VPU_MAX_HW_SESSIONS) {
        return ZIZHAN_VPU_STATUS_ERR_BUSY;
    }
    const int verdict = zizhan_vpu_check_decode_budget(
        hfi_codec, width, height, eff_fps, 8u, 16u, active_vpu_bytes, est_bytes_out);
    if (verdict != ZIZHAN_VPU_DECODE_ALLOW_HW) {
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
    return ZIZHAN_VPU_STATUS_OK;
}

/* Strict IOExternalMethodArguments shape validator for selectors 0..5 */
ZIZHAN_VPU_INLINE int zizhan_vpu_validate_selector_io(uint32_t selector,
                                                      uint32_t scalar_in_count,
                                                      size_t struct_in_size,
                                                      uint32_t scalar_out_count,
                                                      size_t struct_out_size) {
    switch (selector) {
    case ZizhanVpuSelOpenSession:
        if (scalar_in_count != 0u || struct_in_size != sizeof(ZizhanVpuOpenArgs) ||
            scalar_out_count != 0u || struct_out_size != sizeof(ZizhanVpuOpenOut)) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVpuSelConfigure:
        if (scalar_in_count != 0u || struct_in_size != sizeof(ZizhanVpuConfigArgs) ||
            scalar_out_count != 1u || struct_out_size != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVpuSelDecodeFrame:
        if (scalar_in_count != 0u || struct_in_size != sizeof(ZizhanVpuDecodeArgs) ||
            scalar_out_count != 0u || struct_out_size != sizeof(ZizhanVpuDecodeOut)) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVpuSelFlush:
        if (scalar_in_count != 0u || struct_in_size != sizeof(ZizhanVpuFlushArgs) ||
            scalar_out_count != 0u || struct_out_size != sizeof(ZizhanVpuFlushOut)) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVpuSelCloseSession:
        if (scalar_in_count != 1u || struct_in_size != 0u ||
            scalar_out_count != 0u || struct_out_size != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVpuSelQueryStats:
        if (scalar_in_count != 1u || struct_in_size != 0u ||
            scalar_out_count != 0u || struct_out_size != sizeof(ZizhanVpuStatsOut)) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    default:
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
}

ZIZHAN_VPU_INLINE int zizhan_vpu_validate_ring_slice(uint32_t ring_offset,
                                                     uint32_t bitstream_bytes,
                                                     uint32_t ring_capacity,
                                                     uint32_t flags) {
    if ((flags & ~ZIZHAN_VPU_DEC_FLAGS_VALID_MASK) != 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (ring_offset > ring_capacity || bitstream_bytes > ring_capacity - ring_offset) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (bitstream_bytes == 0u && (flags & ZIZHAN_VPU_DEC_FLAG_EOS) == 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    if (bitstream_bytes > ZIZHAN_VPU_INPUT_SLOT_BYTES) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    return ZIZHAN_VPU_STATUS_OK;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_abi_align_u32(uint32_t v, uint32_t a) {
    const uint64_t r = ((uint64_t)v + (uint64_t)a - 1ULL) & ~((uint64_t)a - 1ULL);
    return (r > 0xffffffffULL) ? 0xffffffffu : (uint32_t)r;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_nv12_y_stride(uint32_t width) {
    return zizhan_vpu_abi_align_u32(width, 128u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_nv12_uv_stride(uint32_t width) {
    return zizhan_vpu_abi_align_u32(width, 128u);
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vpu_nv12_y_scanlines(uint32_t height) {
    return zizhan_vpu_abi_align_u32(height, 32u);
}

/* Boot-time enable gate for ZizhanVpuService (default ON = 1 since VPU-05 promotion):
 *   - Explicit zizhan_vpu_service=0 cleanly disables the service (0 RAM, 0 IOKit registration, 0 mW);
 *   - Explicit zizhan_vpu_service=1 forces enablement; any other explicit value disables;
 *   - When zizhan_vpu_service is omitted, defaults ON (= 1) UNLESS a low-level Iris2 hardware probe
 *     (zizhan_vpu_probe != 0, e.g. probe=1..5) is active, automatically yielding hardware so probe
 *     trials never contend with ZizhanVpuService or VideoToolbox. */
ZIZHAN_VPU_INLINE int zizhan_vpu_service_gate(int has_service_arg,
                                              uint32_t service_val,
                                              int has_probe_arg,
                                              uint32_t probe_val) {
    if (has_service_arg != 0) {
        return (service_val == 1u) ? 1 : 0;
    }
    if (has_probe_arg != 0 && probe_val != 0u) {
        return 0;
    }
    return 1;
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VPU_ABI_H */
