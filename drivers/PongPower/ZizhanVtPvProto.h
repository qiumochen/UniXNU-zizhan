/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-2): Pure-C 'vtpv' FigAtom wire codec, bounded bplist00 encoder/decoder,
 * QuickTime ImageDescription ('=fds' avcC/hvcC) & CMSampleBuffer ('=sbf' -> 'sbuf'/'sdat'/'stia')
 * parsers, AppleVideoToolboxParavirtualizationDriver selectors 0..4 validator, MiniIOSurface
 * 128x32=4096 zero-copy eligibility & bounce-copy bounds validators, and ,ver=4 (4..6) protocol
 * builders for iPadOS 18.7.10 (22H374) VideoToolboxParavirtualizationSupport.
 *
 * Verified against 22H374 dyld_shared_cache_arm64:
 *   - VideoToolboxParavirtualizationSupport (0x232833750..0x232833d40): selectors 0..4, mem types 0..1;
 *   - VideoToolbox Guest Protocol (0x1929ce38c..0x1929d0ae4, 0x192ad470c, 0x192adf200..0x192ae0300):
 *     guestProtocolVersion ,ver=4, 'decs'/'+dec'/'dsup'/'dcop'/'dset'/'dmul'/'dsav'/'dcan'/'dsta'/
 *     'dfrm'/'dfin'/'dinv'/'-dec', and host->guest 'Dpba'/'Dbuf'/'Demt'/'Dfub' (key ',ui+', type '=ui+').
 *
 * Security invariants:
 *   - Every cursor, atom size, plist offset, and NAL length check uses overflow-free subtraction;
 *   - Bounded recursion depth (<= 8) on FigAtom and bplist00 traversal (0 stack overflow / 0 cycle hang);
 *   - Shift widths validated before (1u << s) to prevent C shift UB on malformed bplist00 bytes;
 *   - Zero OS/IOKit dependencies; shared by XNU kernel driver, vt-bench18, and host ASan/UBSan tests. */
#ifndef ZIZHAN_VTPV_PROTO_H
#define ZIZHAN_VTPV_PROTO_H

#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include "ZizhanVpuServiceProto.h"

#ifdef __cplusplus
extern "C" {
#endif

/* =========================================================================
 * 1. Driver / UserClient Identity, Selectors 0..4 & Wire Constants
 * ========================================================================= */

#define ZIZHAN_VTPV_DRIVER_CLASS            "AppleVideoToolboxParavirtualizationDriver"
#define ZIZHAN_VTPV_USERCLIENT_CLASS        "AppleVideoToolboxParavirtualizationUserClient"

/* Include vt-bench18 alongside system daemons, demo apps & 3P media players (16-char p_comm match) */
#define ZIZHAN_VTPV_SANDBOX_GRANT_LIST \
    "vt-bench18,vpu-bench18,ZizhanCompatSuit,ZizhanDemoApp,mediaserverd,VTDecoderXPCServ,com.apple.WebKit,mediaplaybackd,avconferenced,bili-universal,SenPlayer,MobileSafari,Yattee,WeChat,discover"

#define ZIZHAN_VTPV_PROTO_VER_DEFAULT       4u
#define ZIZHAN_VTPV_PROTO_VER_MIN           4u
#define ZIZHAN_VTPV_PROTO_VER_MAX           6u

#define ZIZHAN_VTPV_HEADER_BYTES            48u
#define ZIZHAN_VTPV_UUID_BYTES              16u
#define ZIZHAN_VTPV_MAX_SEND_BYTES          (16u * 1024u * 1024u) /* 16 MiB guest -> host cap */
#define ZIZHAN_VTPV_INIT_SEND_BYTES         16384u                /* 0x4000 initial send buffer */
#define ZIZHAN_VTPV_MAX_HOST_MSG_BYTES      16384u                /* 22H374 guest queue entry cap */
#define ZIZHAN_VTPV_DATA_QUEUE_BYTES        (256u * 1024u)        /* 256 KiB IOSharedDataQueue */
#define ZIZHAN_VTPV_MAX_SURFACES_PER_MSG    5u                    /* scalarInput[1..5] in 22H374 */
#define ZIZHAN_VTPV_MAX_ATOM_PARAMS         32u
#define ZIZHAN_VTPV_MAX_RECURSION_DEPTH     8u
#define ZIZHAN_VTPV_MAX_PLIST_BYTES         65536u
#define ZIZHAN_VTPV_MAX_PLIST_OBJECTS       256u

enum ZizhanVtPvSelector {
    ZizhanVtPvSelUpdateBuffers  = 0u, /* 1 scalar in {minSendBytes} -> 3 scalars out {sendCap, sendVA, queueVA} */
    ZizhanVtPvSelRegisterUUID   = 1u, /* 16B struct in {uuid} -> 0 */
    ZizhanVtPvSelDeregisterUUID = 2u, /* 16B struct in {uuid} -> 0 */
    ZizhanVtPvSelSendMessage    = 3u, /* 6 scalars in {msgBytes, surfID[0..4]} -> 1 scalar out {hostErr} */
    ZizhanVtPvSelQueueDrained   = 4u, /* 0 -> 0 (guest drained IOSharedDataQueue) */
    ZizhanVtPvSelCount          = 5u
};

enum ZizhanVtPvMemoryType {
    kZizhanVtPvMemRecvQueue  = 0u, /* Host -> Guest IOSharedDataQueue */
    kZizhanVtPvMemSendBuffer = 1u  /* Guest -> Host IOBufferMemoryDescriptor */
};

/* 'vtpv' 48B header flags (bytes 12..15 in 22H374 ReadVtpvHeader 0x192b1b29c) */
#define ZIZHAN_VTPV_FLAG_NONE               0u
#define ZIZHAN_VTPV_FLAG_REQUEST            1u
#define ZIZHAN_VTPV_FLAG_HOST_REQUEST       2u
#define ZIZHAN_VTPV_FLAG_HOST_REPLY         4u
#define ZIZHAN_VTPV_FLAG_REPLY              ZIZHAN_VTPV_FLAG_HOST_REPLY
#define ZIZHAN_VTPV_FLAG_GUEST_REPLY        8u
#define ZIZHAN_VTPV_FLAG_CONTINUATION       0x10u

/* Apple VideoToolbox OSStatus error codes */
#define ZIZHAN_VTPV_ERR_OK                  0
#define ZIZHAN_VTPV_ERR_PROP_NOT_SUPPORTED  (-12900) /* kVTPropertyNotSupportedErr */
#define ZIZHAN_VTPV_ERR_PROP_READ_ONLY      (-12901) /* kVTPropertyReadOnlyErr */
#define ZIZHAN_VTPV_ERR_PARAMETER           (-12902) /* kVTParameterErr */
#define ZIZHAN_VTPV_ERR_INVALID_SESSION     (-12903) /* kVTInvalidSessionErr */
#define ZIZHAN_VTPV_ERR_ALLOCATION_FAILED   (-12904) /* kVTAllocationFailedErr */
#define ZIZHAN_VTPV_ERR_BAD_DATA            (-12909) /* kVTVideoDecoderBadDataErr */
#define ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT  (-12910) /* kVTVideoDecoderUnsupportedDataFormatErr */
#define ZIZHAN_VTPV_ERR_MALFUNCTION         (-12911) /* kVTVideoDecoderMalfunctionErr */

#define ZIZHAN_VTPV_INFO_ASYNCHRONOUS       (1u << 0) /* kVTDecodeInfo_Asynchronous */
#define ZIZHAN_VTPV_INFO_FRAME_DROPPED      (1u << 1) /* kVTDecodeInfo_FrameDropped */

#define ZIZHAN_VTPV_DEC_FLAG_ASYNC          (1u << 0) /* kVTDecodeFrame_EnableAsynchronousDecompression */
#define ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT      (1u << 1) /* kVTDecodeFrame_DoNotOutputFrame */

#define ZIZHAN_VTPV_FOURCC(a, b, c, d) \
    (((uint32_t)(uint8_t)(a) << 24) | \
     ((uint32_t)(uint8_t)(b) << 16) | \
     ((uint32_t)(uint8_t)(c) << 8)  | \
     ((uint32_t)(uint8_t)(d)))

/* Container & value FourCCs */
#define ZIZHAN_VTPV_CC_VTPV     ZIZHAN_VTPV_FOURCC('v', 't', 'p', 'v')
#define ZIZHAN_VTPV_CC_PARA     ZIZHAN_VTPV_FOURCC('p', 'a', 'r', 'a')
#define ZIZHAN_VTPV_CC_NAME     ZIZHAN_VTPV_FOURCC('n', 'a', 'm', 'e')
#define ZIZHAN_VTPV_CC_T_S32    ZIZHAN_VTPV_FOURCC('=', 's', '3', '2')
#define ZIZHAN_VTPV_CC_T_U32    ZIZHAN_VTPV_FOURCC('=', 'u', '3', '2')
#define ZIZHAN_VTPV_CC_T_S64    ZIZHAN_VTPV_FOURCC('=', 's', '6', '4')
#define ZIZHAN_VTPV_CC_T_U64    ZIZHAN_VTPV_FOURCC('=', 'u', '6', '4')
#define ZIZHAN_VTPV_CC_T_UUI    ZIZHAN_VTPV_FOURCC('=', 'u', 'u', 'i')
#define ZIZHAN_VTPV_CC_T_UI_ARR ZIZHAN_VTPV_FOURCC('=', 'u', 'i', '+') /* Verified in 22H374 0x192b1bd30 */
#define ZIZHAN_VTPV_CC_T_UU_OLD ZIZHAN_VTPV_FOURCC('=', 'u', 'u', '+') /* Legacy alias accepted on read */
#define ZIZHAN_VTPV_CC_T_PLS    ZIZHAN_VTPV_FOURCC('=', 'p', 'l', 's')
#define ZIZHAN_VTPV_CC_T_FDS    ZIZHAN_VTPV_FOURCC('=', 'f', 'd', 's')
#define ZIZHAN_VTPV_CC_T_SBF    ZIZHAN_VTPV_FOURCC('=', 's', 'b', 'f')
#define ZIZHAN_VTPV_CC_T_DAT    ZIZHAN_VTPV_FOURCC('=', 'd', 'a', 't')

/* Guest -> Host message kinds */
#define ZIZHAN_VTPV_MSG_DECS    ZIZHAN_VTPV_FOURCC('d', 'e', 'c', 's')
#define ZIZHAN_VTPV_MSG_ADD_DEC ZIZHAN_VTPV_FOURCC('+', 'd', 'e', 'c')
#define ZIZHAN_VTPV_MSG_DEL_DEC ZIZHAN_VTPV_FOURCC('-', 'd', 'e', 'c')
#define ZIZHAN_VTPV_MSG_DSUP    ZIZHAN_VTPV_FOURCC('d', 's', 'u', 'p')
#define ZIZHAN_VTPV_MSG_DCOP    ZIZHAN_VTPV_FOURCC('d', 'c', 'o', 'p')
#define ZIZHAN_VTPV_MSG_DSET    ZIZHAN_VTPV_FOURCC('d', 's', 'e', 't')
#define ZIZHAN_VTPV_MSG_DMUL    ZIZHAN_VTPV_FOURCC('d', 'm', 'u', 'l')
#define ZIZHAN_VTPV_MSG_DSAV    ZIZHAN_VTPV_FOURCC('d', 's', 'a', 'v')
#define ZIZHAN_VTPV_MSG_DCAN    ZIZHAN_VTPV_FOURCC('d', 'c', 'a', 'n')
#define ZIZHAN_VTPV_MSG_DSTA    ZIZHAN_VTPV_FOURCC('d', 's', 't', 'a')
#define ZIZHAN_VTPV_MSG_DFRM    ZIZHAN_VTPV_FOURCC('d', 'f', 'r', 'm')
#define ZIZHAN_VTPV_MSG_DFIN    ZIZHAN_VTPV_FOURCC('d', 'f', 'i', 'n')
#define ZIZHAN_VTPV_MSG_DINV    ZIZHAN_VTPV_FOURCC('d', 'i', 'n', 'v')

/* Host -> Guest message kinds */
#define ZIZHAN_VTPV_MSG_DPBA    ZIZHAN_VTPV_FOURCC('D', 'p', 'b', 'a')
#define ZIZHAN_VTPV_MSG_DBUF    ZIZHAN_VTPV_FOURCC('D', 'b', 'u', 'f')
#define ZIZHAN_VTPV_MSG_DEMT    ZIZHAN_VTPV_FOURCC('D', 'e', 'm', 't')
#define ZIZHAN_VTPV_MSG_DFUB    ZIZHAN_VTPV_FOURCC('D', 'f', 'u', 'b')

/* Parameter key FourCCs */
#define ZIZHAN_VTPV_KEY_VER     ZIZHAN_VTPV_FOURCC(',', 'v', 'e', 'r')
#define ZIZHAN_VTPV_KEY_ERR     ZIZHAN_VTPV_FOURCC(',', 'e', 'r', 'r')
#define ZIZHAN_VTPV_KEY_DEC     ZIZHAN_VTPV_FOURCC(',', 'd', 'e', 'c')
#define ZIZHAN_VTPV_KEY_COD     ZIZHAN_VTPV_FOURCC(',', 'c', 'o', 'd')
#define ZIZHAN_VTPV_KEY_CID     ZIZHAN_VTPV_FOURCC(',', 'c', 'i', 'd')
#define ZIZHAN_VTPV_KEY_GIN     ZIZHAN_VTPV_FOURCC(',', 'g', 'i', 'n')
#define ZIZHAN_VTPV_KEY_HIN     ZIZHAN_VTPV_FOURCC(',', 'h', 'i', 'n')
#define ZIZHAN_VTPV_KEY_SUP     ZIZHAN_VTPV_FOURCC(',', 's', 'u', 'p')
#define ZIZHAN_VTPV_KEY_KEY     ZIZHAN_VTPV_FOURCC(',', 'k', 'e', 'y')
#define ZIZHAN_VTPV_KEY_VAL     ZIZHAN_VTPV_FOURCC(',', 'v', 'a', 'l')
#define ZIZHAN_VTPV_KEY_PRO     ZIZHAN_VTPV_FOURCC(',', 'p', 'r', 'o')
#define ZIZHAN_VTPV_KEY_CAN     ZIZHAN_VTPV_FOURCC(',', 'c', 'a', 'n')
#define ZIZHAN_VTPV_KEY_FDS     ZIZHAN_VTPV_FOURCC(',', 'f', 'd', 's')
#define ZIZHAN_VTPV_KEY_FRM     ZIZHAN_VTPV_FOURCC(',', 'f', 'r', 'm')
#define ZIZHAN_VTPV_KEY_DFL     ZIZHAN_VTPV_FOURCC(',', 'd', 'f', 'l')
#define ZIZHAN_VTPV_KEY_SBF     ZIZHAN_VTPV_FOURCC(',', 's', 'b', 'f')
#define ZIZHAN_VTPV_KEY_PBA     ZIZHAN_VTPV_FOURCC(',', 'p', 'b', 'a')
#define ZIZHAN_VTPV_KEY_POP     ZIZHAN_VTPV_FOURCC(',', 'p', 'o', 'p')
#define ZIZHAN_VTPV_KEY_UUI     ZIZHAN_VTPV_FOURCC(',', 'u', 'u', 'i')
#define ZIZHAN_VTPV_KEY_UI_ARR  ZIZHAN_VTPV_FOURCC(',', 'u', 'i', '+') /* Verified in 22H374 0x1929cf0e0 */
#define ZIZHAN_VTPV_KEY_UU_OLD  ZIZHAN_VTPV_FOURCC(',', 'u', 'u', '+') /* Legacy alias accepted on read */
#define ZIZHAN_VTPV_KEY_INF     ZIZHAN_VTPV_FOURCC(',', 'i', 'n', 'f')

/* Codec & SampleBuffer FourCCs */
#define ZIZHAN_VTPV_CODEC_AVC1  ZIZHAN_VTPV_FOURCC('a', 'v', 'c', '1')
#define ZIZHAN_VTPV_CODEC_HVC1  ZIZHAN_VTPV_FOURCC('h', 'v', 'c', '1')
#define ZIZHAN_VTPV_CODEC_HEV1  ZIZHAN_VTPV_FOURCC('h', 'e', 'v', '1')
#define ZIZHAN_VTPV_ATOM_AVCC   ZIZHAN_VTPV_FOURCC('a', 'v', 'c', 'C')
#define ZIZHAN_VTPV_ATOM_HVCC   ZIZHAN_VTPV_FOURCC('h', 'v', 'c', 'C')
#define ZIZHAN_VTPV_ATOM_COLR   ZIZHAN_VTPV_FOURCC('c', 'o', 'l', 'r')
#define ZIZHAN_VTPV_ATOM_FIEL   ZIZHAN_VTPV_FOURCC('f', 'i', 'e', 'l')
#define ZIZHAN_VTPV_ATOM_NCLX   ZIZHAN_VTPV_FOURCC('n', 'c', 'l', 'x')
#define ZIZHAN_VTPV_ATOM_SBUF   ZIZHAN_VTPV_FOURCC('s', 'b', 'u', 'f')
#define ZIZHAN_VTPV_ATOM_SDAT   ZIZHAN_VTPV_FOURCC('s', 'd', 'a', 't')
#define ZIZHAN_VTPV_ATOM_STIA   ZIZHAN_VTPV_FOURCC('s', 't', 'i', 'a')
#define ZIZHAN_VTPV_ATOM_OPTS   ZIZHAN_VTPV_FOURCC('o', 'p', 't', 's')
#define ZIZHAN_VTPV_ATOM_FDSC   ZIZHAN_VTPV_FOURCC('f', 'd', 's', 'c')
#define ZIZHAN_VTPV_ATOM_MDIA   ZIZHAN_VTPV_FOURCC('m', 'd', 'i', 'a')
#define ZIZHAN_VTPV_ATOM_VIDE   ZIZHAN_VTPV_FOURCC('v', 'i', 'd', 'e')
#define ZIZHAN_VTPV_ATOM_VDIM   ZIZHAN_VTPV_FOURCC('v', 'd', 'i', 'm')
#define ZIZHAN_VTPV_ATOM_CODC   ZIZHAN_VTPV_FOURCC('c', 'o', 'd', 'c')
#define ZIZHAN_VTPV_ATOM_EXTN   ZIZHAN_VTPV_FOURCC('e', 'x', 't', 'n')
#define ZIZHAN_VTPV_ATOM_DICT   ZIZHAN_VTPV_FOURCC('d', 'i', 'c', 't')
#define ZIZHAN_VTPV_ATOM_KEYV   ZIZHAN_VTPV_FOURCC('k', 'e', 'y', 'v')
#define ZIZHAN_VTPV_ATOM_IDXK   ZIZHAN_VTPV_FOURCC('i', 'd', 'x', 'k')
#define ZIZHAN_VTPV_ATOM_STRK   ZIZHAN_VTPV_FOURCC('s', 't', 'r', 'k')
#define ZIZHAN_VTPV_ATOM_DATV   ZIZHAN_VTPV_FOURCC('d', 'a', 't', 'v')
#define ZIZHAN_VTPV_ATOM_BULV   ZIZHAN_VTPV_FOURCC('b', 'u', 'l', 'v')
#define ZIZHAN_VTPV_ATOM_NMBV   ZIZHAN_VTPV_FOURCC('n', 'm', 'b', 'v')

/* =========================================================================
 * 2. Big-Endian / Little-Endian Safe Byte Helpers
 * ========================================================================= */

ZIZHAN_VPU_INLINE uint32_t zizhan_vtpv_be32_get(const uint8_t *p) {
    return ((uint32_t)p[0] << 24) |
           ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8)  |
           ((uint32_t)p[3]);
}

ZIZHAN_VPU_INLINE uint64_t zizhan_vtpv_be64_get(const uint8_t *p) {
    return ((uint64_t)zizhan_vtpv_be32_get(p) << 32) |
           (uint64_t)zizhan_vtpv_be32_get(p + 4u);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_be16_put(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)(v & 0xffu);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_be32_put(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)((v >> 16) & 0xffu);
    p[2] = (uint8_t)((v >> 8) & 0xffu);
    p[3] = (uint8_t)(v & 0xffu);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_be64_put(uint8_t *p, uint64_t v) {
    zizhan_vtpv_be32_put(p, (uint32_t)(v >> 32));
    zizhan_vtpv_be32_put(p + 4u, (uint32_t)(v & 0xffffffffu));
}

ZIZHAN_VPU_INLINE uint64_t zizhan_vtpv_be_uint_n(const uint8_t *p, size_t n) {
    uint64_t v = 0ULL;
    for (size_t i = 0u; i < n; ++i) {
        v = (v << 8) | (uint64_t)p[i];
    }
    return v;
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_str_len(const char *s, size_t max_len) {
    if (!s) {
        return 0u;
    }
    size_t i = 0u;
    while (i < max_len && s[i] != '\0') {
        ++i;
    }
    return i;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_str_eq(const char *a, size_t a_len, const char *lit) {
    if (!a || !lit) {
        return 0;
    }
    const size_t lit_len = zizhan_vtpv_str_len(lit, 256u);
    if (a_len != lit_len) {
        return 0;
    }
    for (size_t i = 0u; i < a_len; ++i) {
        if (a[i] != lit[i]) {
            return 0;
        }
    }
    return 1;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_uuid_is_zero(const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    uint8_t acc = 0u;
    for (size_t i = 0u; i < ZIZHAN_VTPV_UUID_BYTES; ++i) {
        acc |= uuid[i];
    }
    return (acc == 0u) ? 1 : 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_uuid_eq(const uint8_t a[ZIZHAN_VTPV_UUID_BYTES],
                                          const uint8_t b[ZIZHAN_VTPV_UUID_BYTES]) {
    uint8_t diff = 0u;
    for (size_t i = 0u; i < ZIZHAN_VTPV_UUID_BYTES; ++i) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return (diff == 0u) ? 1 : 0;
}

/* =========================================================================
 * 3. Selector 0..4 IOExternalMethodArguments Validator (22H374 Verified)
 * ========================================================================= */

ZIZHAN_VPU_INLINE int zizhan_vtpv_validate_selector_io(uint32_t selector,
                                                       uint32_t scalar_in_count,
                                                       size_t struct_in_size,
                                                       uint32_t scalar_out_count,
                                                       size_t struct_out_size) {
    if (struct_out_size != 0u) {
        return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
    }
    switch (selector) {
    case ZizhanVtPvSelUpdateBuffers:
        if (scalar_in_count != 1u || struct_in_size != 0u || scalar_out_count != 3u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVtPvSelRegisterUUID:
    case ZizhanVtPvSelDeregisterUUID:
        if (scalar_in_count != 0u ||
            struct_in_size != ZIZHAN_VTPV_UUID_BYTES ||
            scalar_out_count != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVtPvSelSendMessage:
        if (scalar_in_count != (1u + ZIZHAN_VTPV_MAX_SURFACES_PER_MSG) ||
            struct_in_size != 0u ||
            scalar_out_count != 1u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    case ZizhanVtPvSelQueueDrained:
        if (scalar_in_count != 0u || struct_in_size != 0u || scalar_out_count != 0u) {
            return ZIZHAN_VPU_STATUS_ERR_BAD_ARG;
        }
        return ZIZHAN_VPU_STATUS_OK;
    default:
        return ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED;
    }
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vtpv_negotiate_version(uint32_t guest_ver) {
    if (guest_ver >= ZIZHAN_VTPV_PROTO_VER_MIN && guest_ver <= ZIZHAN_VTPV_PROTO_VER_MAX) {
        return guest_ver;
    }
    return ZIZHAN_VTPV_PROTO_VER_DEFAULT;
}

/* Computes page-aligned send buffer size in [0x4000, 16 MiB] (22H374 0x232833a0c / 0x232833ca4) */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_round_send_capacity(uint64_t want_bytes, size_t current_cap) {
    if (want_bytes > (uint64_t)ZIZHAN_VTPV_MAX_SEND_BYTES) {
        return 0u;
    }
    size_t cap = (want_bytes <= (uint64_t)ZIZHAN_VTPV_INIT_SEND_BYTES)
                     ? (size_t)ZIZHAN_VTPV_INIT_SEND_BYTES
                     : (((size_t)want_bytes + 4095u) & ~(size_t)4095u);
    if (cap < current_cap) {
        cap = current_cap;
    }
    return cap;
}

/* =========================================================================
 * 4. Overflow-Safe Bounded bplist00 Reader & Writer
 * ========================================================================= */

typedef struct {
    const uint8_t *data;
    size_t         len;
    uint8_t        offset_size;
    uint8_t        ref_size;
    uint32_t       num_objects;
    uint32_t       top_object;
    size_t         offset_table;
    int            valid;
} ZizhanVtPlistReader;

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_init(ZizhanVtPlistReader *pr,
                                              const uint8_t *data,
                                              size_t len) {
    if (!pr) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(pr, sizeof(*pr));
    if (!data || len < 40u || len > ZIZHAN_VTPV_MAX_PLIST_BYTES) {
        return -1;
    }
    const char magic[8] = {'b', 'p', 'l', 'i', 's', 't', '0', '0'};
    for (size_t i = 0u; i < 8u; ++i) {
        if (data[i] != (uint8_t)magic[i]) {
            return -1;
        }
    }
    const uint8_t *tr = data + (len - 32u);
    const uint8_t off_sz = tr[6];
    const uint8_t ref_sz = tr[7];
    const uint64_t num_obj = zizhan_vtpv_be64_get(tr + 8u);
    const uint64_t top_obj = zizhan_vtpv_be64_get(tr + 16u);
    const uint64_t off_tbl = zizhan_vtpv_be64_get(tr + 24u);

    if (off_sz < 1u || off_sz > 8u || ref_sz < 1u || ref_sz > 2u) {
        return -1;
    }
    if (num_obj == 0ULL || num_obj > ZIZHAN_VTPV_MAX_PLIST_OBJECTS || top_obj >= num_obj) {
        return -1;
    }
    const size_t body_end = len - 32u;
    if (off_tbl < 8ULL || off_tbl > (uint64_t)body_end) {
        return -1;
    }
    const uint64_t tbl_bytes = num_obj * (uint64_t)off_sz;
    if (tbl_bytes > (uint64_t)(body_end - (size_t)off_tbl)) {
        return -1;
    }
    /* Validate every object offset points strictly into [8, off_tbl) */
    for (uint32_t i = 0u; i < (uint32_t)num_obj; ++i) {
        const uint64_t o = zizhan_vtpv_be_uint_n(
            data + (size_t)off_tbl + (size_t)i * (size_t)off_sz, off_sz);
        if (o < 8ULL || o >= off_tbl) {
            return -1;
        }
    }

    pr->data = data;
    pr->len = len;
    pr->offset_size = off_sz;
    pr->ref_size = ref_sz;
    pr->num_objects = (uint32_t)num_obj;
    pr->top_object = (uint32_t)top_obj;
    pr->offset_table = (size_t)off_tbl;
    pr->valid = 1;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_obj_off(const ZizhanVtPlistReader *pr,
                                                 uint32_t ref,
                                                 size_t *out_off) {
    if (!pr || !pr->valid || !out_off || ref >= pr->num_objects) {
        return -1;
    }
    const uint64_t o = zizhan_vtpv_be_uint_n(
        pr->data + pr->offset_table + (size_t)ref * (size_t)pr->offset_size,
        pr->offset_size);
    if (o < 8ULL || o >= (uint64_t)pr->offset_table) {
        return -1;
    }
    *out_off = (size_t)o;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_read_count(const ZizhanVtPlistReader *pr,
                                                    size_t pos,
                                                    uint8_t low_nibble,
                                                    size_t *out_count,
                                                    size_t *out_hdr_bytes) {
    if (!pr || !pr->valid || !out_count || !out_hdr_bytes || pos >= pr->offset_table) {
        return -1;
    }
    if (low_nibble != 0x0fu) {
        *out_count = (size_t)low_nibble;
        *out_hdr_bytes = 1u;
        return 0;
    }
    if (pr->offset_table - pos < 2u) {
        return -1;
    }
    const uint8_t int_marker = pr->data[pos + 1u];
    if ((int_marker & 0xf0u) != 0x10u) {
        return -1;
    }
    const uint8_t shift = (uint8_t)(int_marker & 0x0fu);
    if (shift > 3u) {
        return -1; /* Reject > 8-byte integer before shifting */
    }
    const size_t int_bytes = (size_t)1u << shift;
    if (pr->offset_table - (pos + 2u) < int_bytes) {
        return -1;
    }
    const uint64_t cnt = zizhan_vtpv_be_uint_n(pr->data + pos + 2u, int_bytes);
    if (cnt > (uint64_t)pr->offset_table) {
        return -1;
    }
    *out_count = (size_t)cnt;
    *out_hdr_bytes = 2u + int_bytes;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_get_ascii(const ZizhanVtPlistReader *pr,
                                                   uint32_t ref,
                                                   const char **out_str,
                                                   size_t *out_len) {
    size_t off = 0u;
    if (!out_str || !out_len || zizhan_vtpv_bplist_obj_off(pr, ref, &off) != 0) {
        return -1;
    }
    const uint8_t marker = pr->data[off];
    if ((marker & 0xf0u) != 0x50u) {
        return -1;
    }
    size_t cnt = 0u;
    size_t hdr = 0u;
    if (zizhan_vtpv_bplist_read_count(pr, off, (uint8_t)(marker & 0x0fu), &cnt, &hdr) != 0) {
        return -1;
    }
    if (cnt > pr->offset_table - (off + hdr)) {
        return -1;
    }
    *out_str = (const char *)(pr->data + off + hdr);
    *out_len = cnt;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_get_data(const ZizhanVtPlistReader *pr,
                                                  uint32_t ref,
                                                  const uint8_t **out_data,
                                                  size_t *out_len) {
    size_t off = 0u;
    if (!out_data || !out_len || zizhan_vtpv_bplist_obj_off(pr, ref, &off) != 0) {
        return -1;
    }
    const uint8_t marker = pr->data[off];
    if ((marker & 0xf0u) != 0x40u) {
        return -1;
    }
    size_t cnt = 0u;
    size_t hdr = 0u;
    if (zizhan_vtpv_bplist_read_count(pr, off, (uint8_t)(marker & 0x0fu), &cnt, &hdr) != 0) {
        return -1;
    }
    if (cnt > pr->offset_table - (off + hdr)) {
        return -1;
    }
    *out_data = pr->data + off + hdr;
    *out_len = cnt;
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_get_int(const ZizhanVtPlistReader *pr,
                                                 uint32_t ref,
                                                 int64_t *out_val) {
    size_t off = 0u;
    if (!out_val || zizhan_vtpv_bplist_obj_off(pr, ref, &off) != 0) {
        return -1;
    }
    const uint8_t marker = pr->data[off];
    if ((marker & 0xf0u) != 0x10u) {
        return -1;
    }
    const uint8_t shift = (uint8_t)(marker & 0x0fu);
    if (shift > 3u) {
        return -1;
    }
    const size_t nbytes = (size_t)1u << shift;
    if (nbytes > pr->offset_table - (off + 1u)) {
        return -1;
    }
    const uint64_t raw = zizhan_vtpv_be_uint_n(pr->data + off + 1u, nbytes);
    if (nbytes == 8u) {
        *out_val = (int64_t)raw;
    } else {
        *out_val = (int64_t)raw;
    }
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_get_bool(const ZizhanVtPlistReader *pr,
                                                  uint32_t ref,
                                                  int *out_bool) {
    size_t off = 0u;
    if (!out_bool || zizhan_vtpv_bplist_obj_off(pr, ref, &off) != 0) {
        return -1;
    }
    if (pr->data[off] == 0x08u) {
        *out_bool = 0;
        return 0;
    }
    if (pr->data[off] == 0x09u) {
        *out_bool = 1;
        return 0;
    }
    return -1;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_dict_lookup(const ZizhanVtPlistReader *pr,
                                                     uint32_t dict_ref,
                                                     const char *key,
                                                     uint32_t *out_val_ref) {
    size_t off = 0u;
    if (!key || !out_val_ref || zizhan_vtpv_bplist_obj_off(pr, dict_ref, &off) != 0) {
        return -1;
    }
    const uint8_t marker = pr->data[off];
    if ((marker & 0xf0u) != 0xd0u) {
        return -1;
    }
    size_t pairs = 0u;
    size_t hdr = 0u;
    if (zizhan_vtpv_bplist_read_count(pr, off, (uint8_t)(marker & 0x0fu), &pairs, &hdr) != 0) {
        return -1;
    }
    if (pairs > ZIZHAN_VTPV_MAX_PLIST_OBJECTS) {
        return -1;
    }
    const size_t refs_bytes = pairs * 2u * (size_t)pr->ref_size;
    if (refs_bytes > pr->offset_table - (off + hdr)) {
        return -1;
    }
    const uint8_t *kbase = pr->data + off + hdr;
    const uint8_t *vbase = kbase + pairs * (size_t)pr->ref_size;
    for (size_t i = 0u; i < pairs; ++i) {
        const uint32_t kref = (uint32_t)zizhan_vtpv_be_uint_n(
            kbase + i * (size_t)pr->ref_size, pr->ref_size);
        const uint32_t vref = (uint32_t)zizhan_vtpv_be_uint_n(
            vbase + i * (size_t)pr->ref_size, pr->ref_size);
        if (kref >= pr->num_objects || vref >= pr->num_objects) {
            return -1;
        }
        const char *ks = NULL;
        size_t klen = 0u;
        if (zizhan_vtpv_bplist_get_ascii(pr, kref, &ks, &klen) == 0 &&
            zizhan_vtpv_str_eq(ks, klen, key)) {
            *out_val_ref = vref;
            return 0;
        }
    }
    return -1;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_dict_count(const ZizhanVtPlistReader *pr,
                                                    uint32_t dict_ref,
                                                    size_t *out_pairs) {
    size_t off = 0u;
    if (!out_pairs || zizhan_vtpv_bplist_obj_off(pr, dict_ref, &off) != 0) {
        return -1;
    }
    const uint8_t marker = pr->data[off];
    if ((marker & 0xf0u) != 0xd0u) {
        return -1;
    }
    size_t pairs = 0u;
    size_t hdr = 0u;
    if (zizhan_vtpv_bplist_read_count(pr, off, (uint8_t)(marker & 0x0fu), &pairs, &hdr) != 0) {
        return -1;
    }
    if (pairs > ZIZHAN_VTPV_MAX_PLIST_OBJECTS ||
        pairs * 2u * (size_t)pr->ref_size > pr->offset_table - (off + hdr)) {
        return -1;
    }
    *out_pairs = pairs;
    return 0;
}

/* Recursively validates an entire bplist00 object graph up to ZIZHAN_VTPV_MAX_RECURSION_DEPTH
 * so cyclic or truncated collections are deterministically rejected with 0 crash/hang. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_validate_node(const ZizhanVtPlistReader *pr,
                                                       uint32_t ref,
                                                       uint32_t depth) {
    if (depth > ZIZHAN_VTPV_MAX_RECURSION_DEPTH) {
        return -1;
    }
    size_t off = 0u;
    if (zizhan_vtpv_bplist_obj_off(pr, ref, &off) != 0) {
        return -1;
    }
    const uint8_t m = pr->data[off];
    const uint8_t hi = (uint8_t)(m & 0xf0u);
    const uint8_t lo = (uint8_t)(m & 0x0fu);

    if (hi == 0x00u) {
        return (m == 0x00u || m == 0x08u || m == 0x09u) ? 0 : -1;
    }
    if (hi == 0x10u || hi == 0x20u) {
        if (lo > 3u) {
            return -1;
        }
        const size_t nb = (size_t)1u << lo;
        return (nb <= pr->offset_table - (off + 1u)) ? 0 : -1;
    }
    if (hi == 0x30u) {
        return (lo == 3u && 8u <= pr->offset_table - (off + 1u)) ? 0 : -1;
    }
    if (hi == 0x40u || hi == 0x50u || hi == 0x60u) {
        size_t cnt = 0u;
        size_t hdr = 0u;
        if (zizhan_vtpv_bplist_read_count(pr, off, lo, &cnt, &hdr) != 0) {
            return -1;
        }
        const size_t elem = (hi == 0x60u) ? 2u : 1u;
        if (cnt > (pr->offset_table - (off + hdr)) / elem) {
            return -1;
        }
        return 0;
    }
    if (hi == 0xa0u) {
        size_t cnt = 0u;
        size_t hdr = 0u;
        if (zizhan_vtpv_bplist_read_count(pr, off, lo, &cnt, &hdr) != 0 ||
            cnt > ZIZHAN_VTPV_MAX_PLIST_OBJECTS ||
            cnt * (size_t)pr->ref_size > pr->offset_table - (off + hdr)) {
            return -1;
        }
        const uint8_t *rptr = pr->data + off + hdr;
        for (size_t i = 0u; i < cnt; ++i) {
            const uint32_t child = (uint32_t)zizhan_vtpv_be_uint_n(
                rptr + i * (size_t)pr->ref_size, pr->ref_size);
            if (zizhan_vtpv_bplist_validate_node(pr, child, depth + 1u) != 0) {
                return -1;
            }
        }
        return 0;
    }
    if (hi == 0xd0u) {
        size_t pairs = 0u;
        size_t hdr = 0u;
        if (zizhan_vtpv_bplist_read_count(pr, off, lo, &pairs, &hdr) != 0 ||
            pairs > ZIZHAN_VTPV_MAX_PLIST_OBJECTS ||
            pairs * 2u * (size_t)pr->ref_size > pr->offset_table - (off + hdr)) {
            return -1;
        }
        const uint8_t *rptr = pr->data + off + hdr;
        for (size_t i = 0u; i < pairs * 2u; ++i) {
            const uint32_t child = (uint32_t)zizhan_vtpv_be_uint_n(
                rptr + i * (size_t)pr->ref_size, pr->ref_size);
            if (zizhan_vtpv_bplist_validate_node(pr, child, depth + 1u) != 0) {
                return -1;
            }
        }
        return 0;
    }
    return -1;
}

typedef struct {
    uint8_t *buf;
    size_t   cap;
    size_t   pos;
    uint16_t offsets[128];
    uint32_t count;
    int      overflow;
} ZizhanVtPlistWriter;

ZIZHAN_VPU_INLINE void zizhan_vtpv_bplist_writer_init(ZizhanVtPlistWriter *pw,
                                                      uint8_t *buf,
                                                      size_t cap) {
    zizhan_vpu_mem_zero_local(pw, sizeof(*pw));
    pw->buf = buf;
    pw->cap = cap;
    if (!buf || cap < 64u) {
        pw->overflow = 1;
        return;
    }
    const char magic[8] = {'b', 'p', 'l', 'i', 's', 't', '0', '0'};
    for (size_t i = 0u; i < 8u; ++i) {
        buf[i] = (uint8_t)magic[i];
    }
    pw->pos = 8u;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_bplist_put_raw(ZizhanVtPlistWriter *pw,
                                                  const void *src,
                                                  size_t len) {
    if (pw->overflow || len > pw->cap - pw->pos || pw->pos + len > 0xffffu) {
        pw->overflow = 1;
        return;
    }
    if (len > 0u) {
        zizhan_vpu_mem_copy_local(pw->buf + pw->pos, src, len);
        pw->pos += len;
    }
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_bplist_put_u8(ZizhanVtPlistWriter *pw, uint8_t b) {
    zizhan_vtpv_bplist_put_raw(pw, &b, 1u);
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_begin_obj(ZizhanVtPlistWriter *pw) {
    if (pw->overflow || pw->count >= 128u || pw->pos > 0xffffu) {
        pw->overflow = 1;
        return 0u;
    }
    const uint8_t id = (uint8_t)pw->count;
    pw->offsets[pw->count++] = (uint16_t)pw->pos;
    return id;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_bplist_put_typed_len(ZizhanVtPlistWriter *pw,
                                                        uint8_t tag_hi,
                                                        size_t len) {
    if (len < 15u) {
        zizhan_vtpv_bplist_put_u8(pw, (uint8_t)(tag_hi | (uint8_t)len));
    } else if (len <= 0xffu) {
        uint8_t hdr[3] = {(uint8_t)(tag_hi | 0x0fu), 0x10u, (uint8_t)len};
        zizhan_vtpv_bplist_put_raw(pw, hdr, 3u);
    } else if (len <= 0xffffu) {
        uint8_t hdr[4] = {(uint8_t)(tag_hi | 0x0fu), 0x11u, (uint8_t)(len >> 8), (uint8_t)len};
        zizhan_vtpv_bplist_put_raw(pw, hdr, 4u);
    } else {
        pw->overflow = 1;
    }
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_add_bool(ZizhanVtPlistWriter *pw, int val) {
    const uint8_t id = zizhan_vtpv_bplist_begin_obj(pw);
    zizhan_vtpv_bplist_put_u8(pw, val ? 0x09u : 0x08u);
    return id;
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_add_int(ZizhanVtPlistWriter *pw, int64_t val) {
    const uint8_t id = zizhan_vtpv_bplist_begin_obj(pw);
    if (val >= 0 && val <= 0xff) {
        uint8_t raw[2] = {0x10u, (uint8_t)val};
        zizhan_vtpv_bplist_put_raw(pw, raw, 2u);
    } else if (val >= 0 && val <= 0xffff) {
        uint8_t raw[3] = {0x11u, (uint8_t)((uint64_t)val >> 8), (uint8_t)val};
        zizhan_vtpv_bplist_put_raw(pw, raw, 3u);
    } else if (val >= 0 && val <= 0xffffffffLL) {
        uint8_t raw[5];
        raw[0] = 0x12u;
        zizhan_vtpv_be32_put(raw + 1u, (uint32_t)val);
        zizhan_vtpv_bplist_put_raw(pw, raw, 5u);
    } else {
        uint8_t raw[9];
        raw[0] = 0x13u;
        zizhan_vtpv_be64_put(raw + 1u, (uint64_t)val);
        zizhan_vtpv_bplist_put_raw(pw, raw, 9u);
    }
    return id;
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_add_ascii(ZizhanVtPlistWriter *pw, const char *s) {
    const uint8_t id = zizhan_vtpv_bplist_begin_obj(pw);
    const size_t n = zizhan_vtpv_str_len(s, 512u);
    zizhan_vtpv_bplist_put_typed_len(pw, 0x50u, n);
    zizhan_vtpv_bplist_put_raw(pw, s, n);
    return id;
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_add_array(ZizhanVtPlistWriter *pw,
                                                       const uint8_t *items,
                                                       size_t count) {
    const uint8_t id = zizhan_vtpv_bplist_begin_obj(pw);
    zizhan_vtpv_bplist_put_typed_len(pw, 0xa0u, count);
    zizhan_vtpv_bplist_put_raw(pw, items, count);
    return id;
}

ZIZHAN_VPU_INLINE uint8_t zizhan_vtpv_bplist_add_dict(ZizhanVtPlistWriter *pw,
                                                      const uint8_t *keys,
                                                      const uint8_t *vals,
                                                      size_t pairs) {
    const uint8_t id = zizhan_vtpv_bplist_begin_obj(pw);
    zizhan_vtpv_bplist_put_typed_len(pw, 0xd0u, pairs);
    zizhan_vtpv_bplist_put_raw(pw, keys, pairs);
    zizhan_vtpv_bplist_put_raw(pw, vals, pairs);
    return id;
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_bplist_finish(ZizhanVtPlistWriter *pw, uint8_t root_id) {
    if (pw->overflow || pw->count == 0u || root_id >= pw->count) {
        return 0u;
    }
    const size_t off_tbl = pw->pos;
    for (uint32_t i = 0u; i < pw->count; ++i) {
        uint8_t o2[2];
        zizhan_vtpv_be16_put(o2, pw->offsets[i]);
        zizhan_vtpv_bplist_put_raw(pw, o2, 2u);
    }
    uint8_t trailer[32];
    zizhan_vpu_mem_zero_local(trailer, sizeof(trailer));
    trailer[6] = 2u; /* 2-byte offsets */
    trailer[7] = 1u; /* 1-byte object refs */
    zizhan_vtpv_be64_put(trailer + 8u, (uint64_t)pw->count);
    zizhan_vtpv_be64_put(trailer + 16u, (uint64_t)root_id);
    zizhan_vtpv_be64_put(trailer + 24u, (uint64_t)off_tbl);
    zizhan_vtpv_bplist_put_raw(pw, trailer, sizeof(trailer));
    if (pw->overflow) {
        return 0u;
    }
    return pw->pos;
}

/* =========================================================================
 * 5. 'vtpv' FigAtom Message Parser & Writer
 * ========================================================================= */

typedef struct {
    uint32_t       key;
    uint32_t       type;
    const uint8_t *val;
    size_t         len;
} ZizhanVtPvParam;

typedef struct {
    uint32_t        size;
    uint32_t        flags;
    uint32_t        kind;
    uint8_t         uuid[ZIZHAN_VTPV_UUID_BYTES];
    uint64_t        request_id;
    uint32_t        param_count;
    ZizhanVtPvParam params[ZIZHAN_VTPV_MAX_ATOM_PARAMS];
} ZizhanVtPvMessage;

ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_message(const uint8_t *buf,
                                                size_t buf_len,
                                                ZizhanVtPvMessage *out) {
    if (!buf || !out || buf_len < ZIZHAN_VTPV_HEADER_BYTES || buf_len > ZIZHAN_VTPV_MAX_SEND_BYTES) {
        return -1;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    const uint32_t hdr_sz = zizhan_vtpv_be32_get(buf + 0u);
    const uint32_t magic = zizhan_vtpv_be32_get(buf + 4u);
    /* 22H374 ReadVtpvHeader (0x192b1b234): 'vtpv' atom size [0..3] is ALWAYS 48 (0x00000030),
     * followed by flat sibling 'para' atoms up to buf_len. */
    if (magic != ZIZHAN_VTPV_CC_VTPV || hdr_sz != ZIZHAN_VTPV_HEADER_BYTES) {
        return -1;
    }
    out->size = (uint32_t)buf_len;
    out->kind = zizhan_vtpv_be32_get(buf + 8u);
    out->flags = zizhan_vtpv_be32_get(buf + 12u);
    zizhan_vpu_mem_copy_local(out->uuid, buf + 16u, ZIZHAN_VTPV_UUID_BYTES);
    out->request_id = zizhan_vtpv_be64_get(buf + 32u);

    size_t pos = ZIZHAN_VTPV_HEADER_BYTES;
    const size_t msg_end = buf_len;
    while (pos < msg_end) {
        if (msg_end - pos < 8u) {
            return -1;
        }
        const uint32_t atom_sz = zizhan_vtpv_be32_get(buf + pos);
        const uint32_t atom_cc = zizhan_vtpv_be32_get(buf + pos + 4u);
        if (atom_sz < 8u || (size_t)atom_sz > msg_end - pos) {
            return -1;
        }
        if (atom_cc == ZIZHAN_VTPV_CC_PARA) {
            /* 22H374 FindParamAtom (0x192a96d48): flat 16B 'para' header [sz]['para'][key][type][val] */
            if (atom_sz < 16u || out->param_count >= ZIZHAN_VTPV_MAX_ATOM_PARAMS) {
                return -1;
            }
            ZizhanVtPvParam *pm = &out->params[out->param_count++];
            pm->key = zizhan_vtpv_be32_get(buf + pos + 8u);
            pm->type = zizhan_vtpv_be32_get(buf + pos + 12u);
            pm->val = buf + pos + 16u;
            pm->len = (size_t)atom_sz - 16u;
        }
        pos += (size_t)atom_sz;
    }
    return 0;
}

ZIZHAN_VPU_INLINE const ZizhanVtPvParam *zizhan_vtpv_find_param(const ZizhanVtPvMessage *msg,
                                                                uint32_t key) {
    if (!msg) {
        return NULL;
    }
    for (uint32_t i = 0u; i < msg->param_count; ++i) {
        if (msg->params[i].key == key) {
            return &msg->params[i];
        }
    }
    return NULL;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_get_s32(const ZizhanVtPvMessage *msg,
                                          uint32_t key,
                                          int32_t *out_val) {
    const ZizhanVtPvParam *p = zizhan_vtpv_find_param(msg, key);
    if (!p || !out_val || p->len != 4u ||
        (p->type != ZIZHAN_VTPV_CC_T_S32 && p->type != ZIZHAN_VTPV_CC_T_U32)) {
        return -1;
    }
    *out_val = (int32_t)zizhan_vtpv_be32_get(p->val);
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_get_u32(const ZizhanVtPvMessage *msg,
                                          uint32_t key,
                                          uint32_t *out_val) {
    const ZizhanVtPvParam *p = zizhan_vtpv_find_param(msg, key);
    if (!p || !out_val || p->len != 4u ||
        (p->type != ZIZHAN_VTPV_CC_T_U32 && p->type != ZIZHAN_VTPV_CC_T_S32)) {
        return -1;
    }
    *out_val = zizhan_vtpv_be32_get(p->val);
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_get_s64(const ZizhanVtPvMessage *msg,
                                          uint32_t key,
                                          int64_t *out_val) {
    const ZizhanVtPvParam *p = zizhan_vtpv_find_param(msg, key);
    if (!p || !out_val || p->len != 8u ||
        (p->type != ZIZHAN_VTPV_CC_T_S64 && p->type != ZIZHAN_VTPV_CC_T_U64)) {
        return -1;
    }
    *out_val = (int64_t)zizhan_vtpv_be64_get(p->val);
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_get_uuid(const ZizhanVtPvMessage *msg,
                                           uint32_t key,
                                           uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    const ZizhanVtPvParam *p = zizhan_vtpv_find_param(msg, key);
    if (!p || !out_uuid || p->type != ZIZHAN_VTPV_CC_T_UUI || p->len != ZIZHAN_VTPV_UUID_BYTES) {
        return -1;
    }
    zizhan_vpu_mem_copy_local(out_uuid, p->val, ZIZHAN_VTPV_UUID_BYTES);
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_get_bytes(const ZizhanVtPvMessage *msg,
                                            uint32_t key,
                                            uint32_t want_type,
                                            const uint8_t **out_ptr,
                                            size_t *out_len) {
    const ZizhanVtPvParam *p = zizhan_vtpv_find_param(msg, key);
    if (!p || !out_ptr || !out_len || (want_type != 0u && p->type != want_type)) {
        return -1;
    }
    *out_ptr = p->val;
    *out_len = p->len;
    return 0;
}

typedef struct {
    uint8_t *buf;
    size_t   cap;
    size_t   pos;
    int      overflow;
} ZizhanVtPvWriter;

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_begin(ZizhanVtPvWriter *w,
                                                uint8_t *buf,
                                                size_t cap,
                                                uint32_t kind,
                                                uint32_t flags,
                                                const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                uint64_t request_id) {
    zizhan_vpu_mem_zero_local(w, sizeof(*w));
    w->buf = buf;
    w->cap = cap;
    if (!buf || cap < ZIZHAN_VTPV_HEADER_BYTES) {
        w->overflow = 1;
        return;
    }
    zizhan_vpu_mem_zero_local(buf, ZIZHAN_VTPV_HEADER_BYTES);
    /* 22H374 CreateMessageAndByteStream (0x192a969e8): +0 is ALWAYS be32(48), NEVER total size! */
    zizhan_vtpv_be32_put(buf + 0u, ZIZHAN_VTPV_HEADER_BYTES);
    zizhan_vtpv_be32_put(buf + 4u, ZIZHAN_VTPV_CC_VTPV);
    zizhan_vtpv_be32_put(buf + 8u, kind);
    zizhan_vtpv_be32_put(buf + 12u, flags);
    if (uuid) {
        zizhan_vpu_mem_copy_local(buf + 16u, uuid, ZIZHAN_VTPV_UUID_BYTES);
    }
    zizhan_vtpv_be64_put(buf + 32u, request_id);
    /* buf[40..47] remain zero[8] */
    w->pos = ZIZHAN_VTPV_HEADER_BYTES;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_put_param(ZizhanVtPvWriter *w,
                                                    uint32_t key,
                                                    uint32_t type,
                                                    const void *val,
                                                    size_t val_len) {
    if (w->overflow || (val_len > 0u && !val) || val_len > ZIZHAN_VTPV_MAX_SEND_BYTES) {
        w->overflow = 1;
        return;
    }
    /* Flat 16B 'para' atom: [be32(16 + val_len)]['para'][be32(key)][be32(type)][val_bytes...] */
    const size_t para_sz = 16u + val_len;
    if (para_sz > w->cap - w->pos) {
        w->overflow = 1;
        return;
    }
    uint8_t *p = w->buf + w->pos;
    zizhan_vtpv_be32_put(p + 0u, (uint32_t)para_sz);
    zizhan_vtpv_be32_put(p + 4u, ZIZHAN_VTPV_CC_PARA);
    zizhan_vtpv_be32_put(p + 8u, key);
    zizhan_vtpv_be32_put(p + 12u, type);
    if (val_len > 0u) {
        zizhan_vpu_mem_copy_local(p + 16u, val, val_len);
    }
    w->pos += para_sz;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_s32(ZizhanVtPvWriter *w, uint32_t key, int32_t v) {
    uint8_t raw[4];
    zizhan_vtpv_be32_put(raw, (uint32_t)v);
    zizhan_vtpv_writer_put_param(w, key, ZIZHAN_VTPV_CC_T_S32, raw, 4u);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_u32(ZizhanVtPvWriter *w, uint32_t key, uint32_t v) {
    uint8_t raw[4];
    zizhan_vtpv_be32_put(raw, v);
    zizhan_vtpv_writer_put_param(w, key, ZIZHAN_VTPV_CC_T_U32, raw, 4u);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_s64(ZizhanVtPvWriter *w, uint32_t key, int64_t v) {
    uint8_t raw[8];
    zizhan_vtpv_be64_put(raw, (uint64_t)v);
    zizhan_vtpv_writer_put_param(w, key, ZIZHAN_VTPV_CC_T_S64, raw, 8u);
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_writer_uuid(ZizhanVtPvWriter *w,
                                               uint32_t key,
                                               const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    zizhan_vtpv_writer_put_param(w, key, ZIZHAN_VTPV_CC_T_UUI, uuid, ZIZHAN_VTPV_UUID_BYTES);
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_writer_finish(ZizhanVtPvWriter *w) {
    if (!w || w->overflow || w->pos < ZIZHAN_VTPV_HEADER_BYTES || w->pos > 0xffffffffULL) {
        return 0u;
    }
    if (zizhan_vtpv_be32_get(w->buf) != ZIZHAN_VTPV_HEADER_BYTES) {
        return 0u;
    }
    return w->pos;
}

/* =========================================================================
 * 6. QuickTime ImageDescription ('=fds') & CMSampleBuffer ('=sbf') Parsers
 * ========================================================================= */

typedef struct {
    uint32_t codec_fourcc;   /* 'avc1', 'hvc1', or 'hev1' */
    uint32_t abi_codec;      /* ZIZHAN_VPU_CODEC_H264 or ZIZHAN_VPU_CODEC_HEVC */
    uint32_t nal_format;     /* ZIZHAN_VPU_NAL_FMT_AVCC or ZIZHAN_VPU_NAL_FMT_HVCC */
    uint32_t width;
    uint32_t height;
    uint32_t pixel_format;   /* '420v' or '420f' */
    uint32_t extradata_bytes;
    const uint8_t *extradata_ptr;
} ZizhanVtPvFormatDesc;

/* Shared validator for codec FourCC, <= 1920x1088 even dimensions, 8-bit 4:2:0 profile/chroma,
 * and avcC/hvcC parameter sets (used by both 'dsta'/'dcan' =fds and mid-stream 'sbuf'->'fdsc'). */
ZIZHAN_VPU_INLINE int zizhan_vtpv_validate_codec_config(uint32_t codec,
                                                        uint32_t width,
                                                        uint32_t height,
                                                        uint32_t pix_fmt,
                                                        const uint8_t *cfg_ptr,
                                                        size_t cfg_len,
                                                        ZizhanVtPvFormatDesc *out,
                                                        ZizhanVpuNalState *nal_scratch) {
    uint32_t abi_codec = 0u;
    uint32_t nal_fmt = 0u;
    if (codec == ZIZHAN_VTPV_CODEC_AVC1) {
        abi_codec = ZIZHAN_VPU_CODEC_H264;
        nal_fmt = ZIZHAN_VPU_NAL_FMT_AVCC;
    } else if (codec == ZIZHAN_VTPV_CODEC_HVC1 || codec == ZIZHAN_VTPV_CODEC_HEV1) {
        abi_codec = ZIZHAN_VPU_CODEC_HEVC;
        nal_fmt = ZIZHAN_VPU_NAL_FMT_HVCC;
    } else {
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    }

    if (width < ZIZHAN_VPU_MIN_DIM || width > ZIZHAN_VPU_MAX_WIDTH ||
        height < ZIZHAN_VPU_MIN_DIM || height > ZIZHAN_VPU_MAX_HEIGHT ||
        (width & 1u) != 0u || (height & 1u) != 0u) {
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    }

    if (!cfg_ptr || cfg_len == 0u || cfg_len > ZIZHAN_VPU_EXTRADATA_MAX_BYTES) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }

    /* Check 8-bit 4:2:0 profile/chroma/depth before powering on hardware */
    if (abi_codec == ZIZHAN_VPU_CODEC_H264) {
        if (cfg_len < 7u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint8_t prof = cfg_ptr[1];
        if (prof != 66u && prof != 77u && prof != 100u) {
            return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
        }
        size_t p = 6u;
        const uint32_t nsps = (uint32_t)(cfg_ptr[5] & 0x1fu);
        for (uint32_t i = 0u; i < nsps && p + 2u <= cfg_len; ++i) {
            const uint16_t sl = zizhan_vpu_be16_get(cfg_ptr + p);
            p += 2u;
            if (sl > cfg_len - p) {
                return ZIZHAN_VTPV_ERR_BAD_DATA;
            }
            p += sl;
        }
        if (p < cfg_len) {
            const uint32_t npps = cfg_ptr[p++];
            for (uint32_t i = 0u; i < npps && p + 2u <= cfg_len; ++i) {
                const uint16_t pl = zizhan_vpu_be16_get(cfg_ptr + p);
                p += 2u;
                if (pl > cfg_len - p) {
                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                }
                p += pl;
            }
            if (prof == 100u && cfg_len - p >= 3u) {
                const uint8_t chroma = (uint8_t)(cfg_ptr[p] & 0x03u);
                const uint8_t luma_m8 = (uint8_t)(cfg_ptr[p + 1u] & 0x07u);
                const uint8_t chrm_m8 = (uint8_t)(cfg_ptr[p + 2u] & 0x07u);
                if (chroma != 1u || luma_m8 != 0u || chrm_m8 != 0u) {
                    return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
                }
            }
        }
    } else {
        if (cfg_len < 23u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint8_t gen_prof = (uint8_t)(cfg_ptr[1] & 0x1fu);
        const uint32_t prof_compat = zizhan_vtpv_be32_get(cfg_ptr + 2u);
        const int main_ok = (gen_prof == 1u || gen_prof == 3u ||
                             (prof_compat & ((1u << 30) | (1u << 28))) != 0u) ? 1 : 0;
        const uint8_t chroma = (uint8_t)(cfg_ptr[16] & 0x03u);
        const uint8_t luma_m8 = (uint8_t)(cfg_ptr[17] & 0x07u);
        const uint8_t chrm_m8 = (uint8_t)(cfg_ptr[18] & 0x07u);
        if (!main_ok || chroma != 1u || luma_m8 != 0u || chrm_m8 != 0u) {
            return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
        }
    }

    if (nal_scratch) {
        if (zizhan_vpu_nal_configure(nal_scratch, abi_codec, nal_fmt, cfg_ptr, cfg_len) !=
            ZIZHAN_VPU_STATUS_OK) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
    }

    out->codec_fourcc = codec;
    out->abi_codec = abi_codec;
    out->nal_format = nal_fmt;
    out->width = width;
    out->height = height;
    out->pixel_format = pix_fmt;
    out->extradata_bytes = (uint32_t)cfg_len;
    out->extradata_ptr = cfg_ptr;
    return ZIZHAN_VTPV_ERR_OK;
}

/* Validates QuickTime ImageDescription ('=fds'), 8-bit 4:2:0 profile/depth, avcC/hvcC parameter
 * sets, and SM8475 <= 1920x1088 hardware budget.
 * Returns 0 on success, ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT (-12910) for clean SW fallback on 4K/10-bit,
 * or ZIZHAN_VTPV_ERR_BAD_DATA (-12909) on corrupt container framing. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_fds(const uint8_t *fds,
                                            size_t fds_len,
                                            ZizhanVtPvFormatDesc *out,
                                            ZizhanVpuNalState *nal_scratch) {
    if (!fds || !out || !nal_scratch || fds_len < 86u || fds_len > 65536u) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    const uint32_t desc_sz = zizhan_vtpv_be32_get(fds + 0u);
    if (desc_sz < 86u || (size_t)desc_sz > fds_len) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    const uint32_t codec = zizhan_vtpv_be32_get(fds + 4u);
    const uint32_t width = (uint32_t)zizhan_vpu_be16_get(fds + 32u);
    const uint32_t height = (uint32_t)zizhan_vpu_be16_get(fds + 34u);

    if (codec != ZIZHAN_VTPV_CODEC_AVC1 &&
        codec != ZIZHAN_VTPV_CODEC_HVC1 &&
        codec != ZIZHAN_VTPV_CODEC_HEV1) {
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    }

    uint32_t pix_fmt = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    const uint8_t *cfg_ptr = NULL;
    size_t cfg_len = 0u;

    size_t pos = 86u;
    const size_t end = (size_t)desc_sz;
    while (pos < end) {
        if (end - pos < 4u) {
            break;
        }
        const uint32_t asz = zizhan_vtpv_be32_get(fds + pos);
        if (asz == 0u) {
            break; /* Optional QuickTime 4-byte zero terminator */
        }
        if (asz < 8u || (size_t)asz > end - pos) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint32_t atype = zizhan_vtpv_be32_get(fds + pos + 4u);
        const uint8_t *apay = fds + pos + 8u;
        const size_t apay_len = (size_t)asz - 8u;

        if (atype == ZIZHAN_VTPV_ATOM_COLR) {
            if (apay_len >= 11u &&
                zizhan_vtpv_be32_get(apay) == ZIZHAN_VTPV_ATOM_NCLX &&
                (apay[10] & 0x80u) != 0u) {
                pix_fmt = ZIZHAN_VPU_PIXFMT_NV12_FULL;
            }
        } else if (atype == ZIZHAN_VTPV_ATOM_FIEL) {
            if (apay_len >= 1u && apay[0] > 1u) {
                return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT; /* Reject interlaced video -> SW */
            }
        } else if (codec == ZIZHAN_VTPV_CODEC_AVC1 && atype == ZIZHAN_VTPV_ATOM_AVCC) {
            cfg_ptr = apay;
            cfg_len = apay_len;
        } else if ((codec == ZIZHAN_VTPV_CODEC_HVC1 || codec == ZIZHAN_VTPV_CODEC_HEV1) &&
                   atype == ZIZHAN_VTPV_ATOM_HVCC) {
            cfg_ptr = apay;
            cfg_len = apay_len;
        }
        pos += (size_t)asz;
    }

    return zizhan_vtpv_validate_codec_config(
        codec, width, height, pix_fmt, cfg_ptr, cfg_len, out, nal_scratch);
}

typedef struct {
    const uint8_t       *sample_ptr;
    size_t               sample_bytes;
    int64_t              pts_us;
    int64_t              dts_us;
    int                  has_pts;
    int                  has_dts;
    int                  has_fdsc;
    ZizhanVtPvFormatDesc fdsc;
} ZizhanVtPvSampleBuf;

ZIZHAN_VPU_INLINE int64_t zizhan_vtpv_cmtime_to_us(int64_t value, int32_t timescale) {
    if (timescale <= 0) {
        return 0LL;
    }
    const int64_t ts = (int64_t)timescale;
    const int64_t q = value / ts;
    const int64_t r = value % ts;
    const int64_t max_q = INT64_MAX / 1000000LL;
    if (q >= max_q) {
        return INT64_MAX;
    }
    if (q <= -max_q) {
        return -INT64_MAX;
    }
    return q * 1000000LL + (r * 1000000LL) / ts;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_cmtime_le(const uint8_t *raw24, int64_t *out_us) {
    if (!raw24 || !out_us) {
        return 0;
    }
    const int64_t val = (int64_t)zizhan_vpu_le64_get(raw24 + 0u);
    const int32_t scale = (int32_t)zizhan_vpu_le32_get(raw24 + 8u);
    const uint32_t fl = zizhan_vpu_le32_get(raw24 + 12u);
    if ((fl & 0x1du) == 1u && scale > 0) {
        *out_us = zizhan_vtpv_cmtime_to_us(val, scale);
        return 1;
    }
    return 0;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_ascii(const uint8_t *pls,
                                                   size_t pls_len,
                                                   const char **out_str,
                                                   size_t *out_len) {
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    return zizhan_vtpv_bplist_get_ascii(&pr, pr.top_object, out_str, out_len);
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_data(const uint8_t *pls,
                                                  size_t pls_len,
                                                  const uint8_t **out_data,
                                                  size_t *out_len) {
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    return zizhan_vtpv_bplist_get_data(&pr, pr.top_object, out_data, out_len);
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_bool(const uint8_t *pls,
                                                  size_t pls_len,
                                                  int *out_bool) {
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    return zizhan_vtpv_bplist_get_bool(&pr, pr.top_object, out_bool);
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_int(const uint8_t *pls,
                                                 size_t pls_len,
                                                 int64_t *out_val) {
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    return zizhan_vtpv_bplist_get_int(&pr, pr.top_object, out_val);
}

/* Validates a bplist00 CFString key payload ('strk'): extracts ASCII pointer/len when marker is
 * 0x50, safely leaves out_str=NULL on structurally valid UTF-16BE (0x60) non-ASCII keys, and
 * returns -1 on malformed bplist00 or non-string top objects. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_cfstring_ascii_opt(const uint8_t *pls,
                                                                size_t pls_len,
                                                                const char **out_str,
                                                                size_t *out_len) {
    if (!out_str || !out_len) {
        return -1;
    }
    *out_str = NULL;
    *out_len = 0u;
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    size_t off = 0u;
    if (zizhan_vtpv_bplist_obj_off(&pr, pr.top_object, &off) != 0) {
        return -1;
    }
    const uint8_t hi = (uint8_t)(pr.data[off] & 0xf0u);
    if (hi == 0x50u) {
        return zizhan_vtpv_bplist_get_ascii(&pr, pr.top_object, out_str, out_len);
    }
    if (hi == 0x60u) {
        return zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u);
    }
    return -1;
}

/* Validates a bplist00 CFNumber ('nmbv'): extracts int64 on integer markers (0x10) with
 * *out_is_int=1, accepts valid IEEE-754 real markers (0x20, e.g. GammaLevel) with *out_is_int=0,
 * and returns -1 on malformed payloads. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_bplist_top_number_opt_int(const uint8_t *pls,
                                                            size_t pls_len,
                                                            int *out_is_int,
                                                            int64_t *out_val) {
    if (!out_is_int || !out_val) {
        return -1;
    }
    *out_is_int = 0;
    *out_val = 0LL;
    ZizhanVtPlistReader pr;
    if (zizhan_vtpv_bplist_init(&pr, pls, pls_len) != 0) {
        return -1;
    }
    size_t off = 0u;
    if (zizhan_vtpv_bplist_obj_off(&pr, pr.top_object, &off) != 0) {
        return -1;
    }
    const uint8_t hi = (uint8_t)(pr.data[off] & 0xf0u);
    if (hi == 0x10u) {
        if (zizhan_vtpv_bplist_get_int(&pr, pr.top_object, out_val) != 0) {
            return -1;
        }
        *out_is_int = 1;
        return 0;
    }
    if (hi == 0x20u) {
        return zizhan_vtpv_bplist_validate_node(&pr, pr.top_object, 0u);
    }
    return -1;
}

/* Scans an inner SampleDescriptionExtensionAtoms 'dict' payload for 'avcC' (idxk=105 / 'strk'),
 * 'hvcC' (idxk=112 / 'strk'), 'colr', and 'fiel'. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_scan_sdea_dict(const uint8_t *dict_pay,
                                                 size_t dict_len,
                                                 uint32_t codec,
                                                 uint32_t *io_pix_fmt,
                                                 const uint8_t **io_cfg_ptr,
                                                 size_t *io_cfg_len) {
    size_t pos = 0u;
    while (pos < dict_len) {
        if (dict_len - pos < 8u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint32_t ksz = zizhan_vtpv_be32_get(dict_pay + pos);
        const uint32_t kcc = zizhan_vtpv_be32_get(dict_pay + pos + 4u);
        if (ksz < 8u || (size_t)ksz > dict_len - pos) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        if (kcc == ZIZHAN_VTPV_ATOM_KEYV) {
            const uint8_t *kv = dict_pay + pos + 8u;
            const size_t kv_len = (size_t)ksz - 8u;
            int has_key = 0;
            int has_idxk = 0;
            uint16_t idxk_val = 0u;
            const char *kstr = NULL;
            size_t kstr_len = 0u;
            const uint8_t *dptr = NULL;
            size_t dlen = 0u;
            size_t sub = 0u;
            while (sub < kv_len) {
                if (kv_len - sub < 8u) {
                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                }
                const uint32_t csz = zizhan_vtpv_be32_get(kv + sub);
                const uint32_t ccc = zizhan_vtpv_be32_get(kv + sub + 4u);
                if (csz < 8u || (size_t)csz > kv_len - sub) {
                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                }
                const uint8_t *cpay = kv + sub + 8u;
                const size_t clen = (size_t)csz - 8u;
                if (ccc == ZIZHAN_VTPV_ATOM_IDXK) {
                    if (clen != 2u) {
                        return ZIZHAN_VTPV_ERR_BAD_DATA;
                    }
                    if (!has_key) {
                        idxk_val = (uint16_t)((uint16_t)cpay[0] | ((uint16_t)cpay[1] << 8));
                        has_idxk = 1;
                        has_key = 1;
                    }
                } else if (ccc == ZIZHAN_VTPV_ATOM_STRK) {
                    if (!has_key) {
                        if (zizhan_vtpv_bplist_top_cfstring_ascii_opt(
                                cpay, clen, &kstr, &kstr_len) != 0) {
                            return ZIZHAN_VTPV_ERR_BAD_DATA;
                        }
                        has_key = 1;
                    }
                    /* When has_key != 0, 'strk' is a CFString value (22H374 reuses 'strk' FourCC):
                     * ignore without overwriting kstr/idxk_val or failing on UTF-16 values. */
                } else if (ccc == ZIZHAN_VTPV_ATOM_DATV) {
                    if (zizhan_vtpv_bplist_top_data(cpay, clen, &dptr, &dlen) != 0) {
                        return ZIZHAN_VTPV_ERR_BAD_DATA;
                    }
                }
                sub += (size_t)csz;
            }
            if (dptr) {
                if (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "colr")) {
                    if (dlen >= 11u &&
                        zizhan_vtpv_be32_get(dptr) == ZIZHAN_VTPV_ATOM_NCLX &&
                        (dptr[10] & 0x80u) != 0u) {
                        *io_pix_fmt = ZIZHAN_VPU_PIXFMT_NV12_FULL;
                    }
                } else if (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "fiel")) {
                    if (dlen >= 1u && dptr[0] > 1u) {
                        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
                    }
                } else if (codec == ZIZHAN_VTPV_CODEC_AVC1 &&
                           ((has_idxk && idxk_val == 105u) ||
                            (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "avcC")))) {
                    *io_cfg_ptr = dptr;
                    *io_cfg_len = dlen;
                } else if ((codec == ZIZHAN_VTPV_CODEC_HVC1 || codec == ZIZHAN_VTPV_CODEC_HEV1) &&
                           ((has_idxk && idxk_val == 112u) ||
                            (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "hvcC")))) {
                    *io_cfg_ptr = dptr;
                    *io_cfg_len = dlen;
                }
            }
        }
        pos += (size_t)ksz;
    }
    return ZIZHAN_VTPV_ERR_OK;
}

/* Non-recursive parser for 22H374 'fdsc' (_vtParavirtualizationAtomWriterAppendCMFormatDescription
 * @ 0x192ad9268) embedded inside 'sbuf' on mid-session CMFormatDescription transitions. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_fdsc_atom(const uint8_t *fdsc_pay,
                                                  size_t fdsc_len,
                                                  ZizhanVtPvFormatDesc *out,
                                                  ZizhanVpuNalState *nal_scratch) {
    if (!fdsc_pay || !out || fdsc_len < 24u || fdsc_len > 65536u) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));

    int has_mdia = 0;
    int has_vdim = 0;
    int has_codc = 0;
    uint32_t mdia = 0u;
    uint32_t width = 0u;
    uint32_t height = 0u;
    uint32_t codec = 0u;
    const uint8_t *extn_pay = NULL;
    size_t extn_len = 0u;

    size_t pos = 0u;
    while (pos < fdsc_len) {
        if (fdsc_len - pos < 8u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint32_t asz = zizhan_vtpv_be32_get(fdsc_pay + pos);
        const uint32_t acc = zizhan_vtpv_be32_get(fdsc_pay + pos + 4u);
        if (asz < 8u || (size_t)asz > fdsc_len - pos) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint8_t *apay = fdsc_pay + pos + 8u;
        const size_t alen = (size_t)asz - 8u;
        if (acc == ZIZHAN_VTPV_ATOM_MDIA) {
            if (alen != 4u) {
                return ZIZHAN_VTPV_ERR_BAD_DATA;
            }
            mdia = zizhan_vpu_le32_get(apay);
            has_mdia = 1;
        } else if (acc == ZIZHAN_VTPV_ATOM_VDIM) {
            if (alen != 8u) {
                return ZIZHAN_VTPV_ERR_BAD_DATA;
            }
            width = zizhan_vpu_le32_get(apay + 0u);
            height = zizhan_vpu_le32_get(apay + 4u);
            has_vdim = 1;
        } else if (acc == ZIZHAN_VTPV_ATOM_CODC) {
            if (alen != 4u) {
                return ZIZHAN_VTPV_ERR_BAD_DATA;
            }
            codec = zizhan_vpu_le32_get(apay);
            has_codc = 1;
        } else if (acc == ZIZHAN_VTPV_ATOM_EXTN) {
            extn_pay = apay;
            extn_len = alen;
        }
        pos += (size_t)asz;
    }

    if (!has_mdia || !has_vdim || !has_codc || !extn_pay || extn_len < 8u) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    if (mdia != ZIZHAN_VTPV_ATOM_VIDE) {
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    }
    if (codec != ZIZHAN_VTPV_CODEC_AVC1 &&
        codec != ZIZHAN_VTPV_CODEC_HVC1 &&
        codec != ZIZHAN_VTPV_CODEC_HEV1) {
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    }

    uint32_t pix_fmt = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
    const uint8_t *cfg_ptr = NULL;
    size_t cfg_len = 0u;

    /* Traverse 'extn' -> outer 'dict' -> 'keyv' children */
    size_t epos = 0u;
    while (epos < extn_len) {
        if (extn_len - epos < 8u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint32_t dsz = zizhan_vtpv_be32_get(extn_pay + epos);
        const uint32_t dcc = zizhan_vtpv_be32_get(extn_pay + epos + 4u);
        if (dsz < 8u || (size_t)dsz > extn_len - epos) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        if (dcc == ZIZHAN_VTPV_ATOM_DICT) {
            const uint8_t *dpay = extn_pay + epos + 8u;
            const size_t dlen = (size_t)dsz - 8u;
            size_t kpos = 0u;
            while (kpos < dlen) {
                if (dlen - kpos < 8u) {
                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                }
                const uint32_t ksz = zizhan_vtpv_be32_get(dpay + kpos);
                const uint32_t kcc = zizhan_vtpv_be32_get(dpay + kpos + 4u);
                if (ksz < 8u || (size_t)ksz > dlen - kpos) {
                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                }
                if (kcc == ZIZHAN_VTPV_ATOM_KEYV) {
                    const uint8_t *kv = dpay + kpos + 8u;
                    const size_t kv_len = (size_t)ksz - 8u;
                    int has_key = 0;
                    int has_idxk = 0;
                    uint16_t idxk_val = 0u;
                    const char *kstr = NULL;
                    size_t kstr_len = 0u;
                    const uint8_t *sub_dict = NULL;
                    size_t sub_dict_len = 0u;
                    int has_bool = 0;
                    int bool_val = 0;
                    int has_int = 0;
                    int64_t int_val = 0LL;

                    size_t sub = 0u;
                    while (sub < kv_len) {
                        if (kv_len - sub < 8u) {
                            return ZIZHAN_VTPV_ERR_BAD_DATA;
                        }
                        const uint32_t csz = zizhan_vtpv_be32_get(kv + sub);
                        const uint32_t ccc = zizhan_vtpv_be32_get(kv + sub + 4u);
                        if (csz < 8u || (size_t)csz > kv_len - sub) {
                            return ZIZHAN_VTPV_ERR_BAD_DATA;
                        }
                        const uint8_t *cpay = kv + sub + 8u;
                        const size_t clen = (size_t)csz - 8u;
                        if (ccc == ZIZHAN_VTPV_ATOM_IDXK) {
                            if (clen != 2u) {
                                return ZIZHAN_VTPV_ERR_BAD_DATA;
                            }
                            if (!has_key) {
                                idxk_val = (uint16_t)((uint16_t)cpay[0] | ((uint16_t)cpay[1] << 8));
                                has_idxk = 1;
                                has_key = 1;
                            }
                        } else if (ccc == ZIZHAN_VTPV_ATOM_STRK) {
                            if (!has_key) {
                                if (zizhan_vtpv_bplist_top_cfstring_ascii_opt(
                                        cpay, clen, &kstr, &kstr_len) != 0) {
                                    return ZIZHAN_VTPV_ERR_BAD_DATA;
                                }
                                has_key = 1;
                            }
                            /* When has_key != 0, 'strk' is a CFString value (e.g. FormatName /
                             * YCbCrMatrix or non-ASCII UTF-16 bplist00): ignore safely. */
                        } else if (ccc == ZIZHAN_VTPV_ATOM_DICT) {
                            sub_dict = cpay;
                            sub_dict_len = clen;
                        } else if (ccc == ZIZHAN_VTPV_ATOM_BULV) {
                            if (zizhan_vtpv_bplist_top_bool(cpay, clen, &bool_val) != 0) {
                                return ZIZHAN_VTPV_ERR_BAD_DATA;
                            }
                            has_bool = 1;
                        } else if (ccc == ZIZHAN_VTPV_ATOM_NMBV) {
                            if (zizhan_vtpv_bplist_top_number_opt_int(
                                    cpay, clen, &has_int, &int_val) != 0) {
                                return ZIZHAN_VTPV_ERR_BAD_DATA;
                            }
                        }
                        sub += (size_t)csz;
                    }

                    if (sub_dict &&
                        ((has_idxk && idxk_val == 49u) ||
                         (kstr &&
                          zizhan_vtpv_str_eq(
                              kstr, kstr_len, "SampleDescriptionExtensionAtoms")))) {
                        const int src_rc = zizhan_vtpv_scan_sdea_dict(
                            sub_dict, sub_dict_len, codec, &pix_fmt, &cfg_ptr, &cfg_len);
                        if (src_rc != ZIZHAN_VTPV_ERR_OK) {
                            return src_rc;
                        }
                    }
                    if (has_bool &&
                        ((has_idxk && idxk_val == 84u) ||
                         (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "FullRangeVideo"))) &&
                        bool_val != 0) {
                        pix_fmt = ZIZHAN_VPU_PIXFMT_NV12_FULL;
                    }
                    if (has_int &&
                        ((has_idxk && idxk_val == 62u) ||
                         (kstr && zizhan_vtpv_str_eq(kstr, kstr_len, "FieldCount"))) &&
                        int_val > 1LL) {
                        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
                    }
                }
                kpos += (size_t)ksz;
            }
        }
        epos += (size_t)dsz;
    }

    return zizhan_vtpv_validate_codec_config(
        codec, width, height, pix_fmt, cfg_ptr, cfg_len, out, nal_scratch);
}

/* Parses serialized FigSampleBuffer ('sbuf' inside '=sbf') to extract 'sdat' bitstream slice,
 * 'stia' / 'opts' PTS & DTS timing, and optional mid-stream 'fdsc' CMFormatDescription. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_sbuf_ex(const uint8_t *sbf,
                                                size_t sbf_len,
                                                ZizhanVtPvSampleBuf *out,
                                                ZizhanVpuNalState *nal_scratch) {
    if (!sbf || !out || sbf_len < 16u || sbf_len > ZIZHAN_VTPV_MAX_SEND_BYTES) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    zizhan_vpu_mem_zero_local(out, sizeof(*out));
    const uint32_t outer_sz = zizhan_vtpv_be32_get(sbf + 0u);
    const uint32_t outer_cc = zizhan_vtpv_be32_get(sbf + 4u);
    if (outer_cc != ZIZHAN_VTPV_ATOM_SBUF || outer_sz < 16u || (size_t)outer_sz > sbf_len) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }

    int has_opts_pts = 0;
    int64_t opts_pts_us = 0LL;

    size_t pos = 8u;
    const size_t end = (size_t)outer_sz;
    while (pos < end) {
        if (end - pos < 8u) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint32_t csz = zizhan_vtpv_be32_get(sbf + pos);
        const uint32_t ccc = zizhan_vtpv_be32_get(sbf + pos + 4u);
        if (csz < 8u || (size_t)csz > end - pos) {
            return ZIZHAN_VTPV_ERR_BAD_DATA;
        }
        const uint8_t *cpay = sbf + pos + 8u;
        const size_t clen = (size_t)csz - 8u;
        if (ccc == ZIZHAN_VTPV_ATOM_SDAT) {
            if (clen == 0u || clen > ZIZHAN_VPU_INPUT_SLOT_BYTES) {
                return ZIZHAN_VTPV_ERR_BAD_DATA;
            }
            out->sample_ptr = cpay;
            out->sample_bytes = clen;
        } else if (ccc == ZIZHAN_VTPV_ATOM_STIA && clen >= 48u) {
            /* CMSampleTimingInfo: duration[0..23], PTS[24..47], DTS[48..71] (arm64 LE) */
            int64_t pts_v = 0LL;
            if (zizhan_vtpv_parse_cmtime_le(cpay + 24u, &pts_v)) {
                out->pts_us = pts_v;
                out->has_pts = 1;
            }
            if (clen >= 72u) {
                int64_t dts_v = 0LL;
                if (zizhan_vtpv_parse_cmtime_le(cpay + 48u, &dts_v)) {
                    out->dts_us = dts_v;
                    out->has_dts = 1;
                }
            }
        } else if (ccc == ZIZHAN_VTPV_ATOM_OPTS && clen >= 24u) {
            /* 22H374 0x192ad8bd0: OutputPresentationTimeStamp 24B LE CMTime */
            if (zizhan_vtpv_parse_cmtime_le(cpay, &opts_pts_us)) {
                has_opts_pts = 1;
            }
        } else if (ccc == ZIZHAN_VTPV_ATOM_FDSC) {
            const int frc = zizhan_vtpv_parse_fdsc_atom(cpay, clen, &out->fdsc, nal_scratch);
            if (frc != ZIZHAN_VTPV_ERR_OK) {
                return frc;
            }
            out->has_fdsc = 1;
        }
        pos += (size_t)csz;
    }

    if (!out->has_pts && has_opts_pts) {
        out->pts_us = opts_pts_us;
        out->has_pts = 1;
    }

    if (!out->sample_ptr || out->sample_bytes == 0u) {
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    }
    return ZIZHAN_VTPV_ERR_OK;
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_parse_sbuf(const uint8_t *sbf,
                                             size_t sbf_len,
                                             ZizhanVtPvSampleBuf *out) {
    return zizhan_vtpv_parse_sbuf_ex(sbf, sbf_len, out, NULL);
}

/* =========================================================================
 * 7. MiniIOSurface 128x32=4096 Zero-Copy & Bounce-Copy Validators
 * ========================================================================= */

typedef struct {
    int      has_memory;
    int      has_wrapped_client;
    uint64_t slot_phys;
    size_t   kpixels_off_from_kbase;
    uint32_t info_offset;
    uint32_t pixel_format;
    uint32_t plane_count;
    uint32_t alloc_size;
    size_t   backing_pixel_bytes;
    uint32_t y_width;
    uint32_t y_height;
    uint32_t y_offset;
    uint32_t y_bpr;
    uint32_t uv_width;
    uint32_t uv_height;
    uint32_t uv_offset;
    uint32_t uv_bpr;
} ZizhanVtPvSurfaceDesc;

/* Validates that a MiniIOSurface satisfies all hardware DMA zero-copy alignment & safety rules:
 *   1. Native kernel-owned surfaceMemory (has_memory=1, has_wrapped_client=0, slot_phys=0,
 *      kpixels == kbase + 4096, info.offset == 0);
 *   2. Bi-planar Linear NV12 ('420v' or '420f', plane_count == 2);
 *   3. Exact Iris2 VPU2 128-byte stride, 32-line vertical scanline alignment, and 4 KiB
 *      page-aligned y_offset (supporting CoreVideo's 4096-byte CVPlanarPixelBufferInfo header):
 *      (y_offset & 4095) == 0, y_bpr == ALIGN(dst_w, 128), uv_bpr == ALIGN(dst_w, 128),
 *      uv_offset >= y_offset, (uv_offset - y_offset) == y_bpr * ALIGN(dst_h, 32), and
 *      (alloc_size - y_offset) >= raw_nv12_size, (backing_pixel_bytes - y_offset) >= raw_nv12_size! */
ZIZHAN_VPU_INLINE int zizhan_vtpv_surface_zero_copy_ok(const ZizhanVtPvSurfaceDesc *sd,
                                                       uint32_t coded_w,
                                                       uint32_t coded_h) {
    if (!sd || !sd->has_memory || sd->has_wrapped_client || sd->slot_phys != 0ULL) {
        return 0;
    }
    if (sd->kpixels_off_from_kbase != 4096u || sd->info_offset != 0u) {
        return 0;
    }
    if ((sd->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_VIDEO &&
         sd->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_FULL) ||
        sd->plane_count != 2u) {
        return 0;
    }
    if ((sd->y_offset & 4095u) != 0u) {
        return 0;
    }
    const uint32_t raw_sz = zizhan_vpu_h264d_raw_nv12_size(coded_w, coded_h);
    if (raw_sz == 0u ||
        sd->y_offset > sd->alloc_size ||
        (sd->alloc_size - sd->y_offset) < raw_sz ||
        (size_t)sd->y_offset > sd->backing_pixel_bytes ||
        (sd->backing_pixel_bytes - (size_t)sd->y_offset) < (size_t)raw_sz) {
        return 0;
    }
    const uint32_t want_bpr = zizhan_vpu_align_u32(coded_w, 128u);
    const uint32_t want_y_scan = zizhan_vpu_align_u32(coded_h, 32u);
    const uint32_t want_uv_off = want_bpr * want_y_scan;
    if (sd->y_bpr != want_bpr ||
        sd->uv_bpr != want_bpr ||
        sd->uv_offset < sd->y_offset ||
        (sd->uv_offset - sd->y_offset) != want_uv_off) {
        return 0;
    }
    return 1;
}

/* Validates that a non-128x32 MiniIOSurface can safely receive a bounded row-by-row NV12 copy
 * without ever writing past backing_pixel_bytes or overlapping planes. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_surface_bounce_copy_ok(const ZizhanVtPvSurfaceDesc *sd,
                                                         uint32_t crop_w,
                                                         uint32_t crop_h) {
    if (!sd || !sd->has_memory || sd->has_wrapped_client != 0 ||
        crop_w == 0u || crop_h == 0u || (crop_w & 1u) != 0u || (crop_h & 1u) != 0u) {
        return 0;
    }
    if ((sd->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_VIDEO &&
         sd->pixel_format != ZIZHAN_VPU_PIXFMT_NV12_FULL) ||
        sd->plane_count != 2u) {
        return 0;
    }
    const uint32_t uv_h = crop_h / 2u;
    if (sd->y_bpr < crop_w || sd->uv_bpr < crop_w) {
        return 0;
    }
    if ((uint64_t)sd->info_offset > (uint64_t)sd->backing_pixel_bytes) {
        return 0;
    }
    const uint64_t avail = (uint64_t)sd->backing_pixel_bytes - (uint64_t)sd->info_offset;
    const uint64_t y_need = (uint64_t)(crop_h - 1u) * (uint64_t)sd->y_bpr + (uint64_t)crop_w;
    const uint64_t uv_need = (uint64_t)(uv_h - 1u) * (uint64_t)sd->uv_bpr + (uint64_t)crop_w;
    if ((uint64_t)sd->y_offset > avail || y_need > avail - (uint64_t)sd->y_offset) {
        return 0;
    }
    if ((uint64_t)sd->uv_offset > avail || uv_need > avail - (uint64_t)sd->uv_offset) {
        return 0;
    }
    const uint64_t y_end = (uint64_t)sd->y_offset + y_need;
    const uint64_t uv_end = (uint64_t)sd->uv_offset + uv_need;
    if ((uint64_t)sd->y_offset < uv_end && y_end > (uint64_t)sd->uv_offset) {
        return 0; /* Overlapping Y and UV planes */
    }
    return 1;
}

/* Bounded row-by-row NV12 copy from Iris2 128x32 raw output buffer into a validated destination */
ZIZHAN_VPU_INLINE int zizhan_vtpv_nv12_bounce_copy(const uint8_t *src_raw,
                                                   size_t src_cap,
                                                   uint32_t src_coded_w,
                                                   uint32_t src_coded_h,
                                                   uint32_t crop_left,
                                                   uint32_t crop_top,
                                                   uint32_t crop_w,
                                                   uint32_t crop_h,
                                                   uint8_t *dst_pixels_base,
                                                   const ZizhanVtPvSurfaceDesc *dst_sd) {
    if (!src_raw || !dst_pixels_base || !zizhan_vtpv_surface_bounce_copy_ok(dst_sd, crop_w, crop_h)) {
        return -1;
    }
    if ((crop_left & 1u) != 0u || (crop_top & 1u) != 0u ||
        crop_w > src_coded_w || crop_left > src_coded_w - crop_w ||
        crop_h > src_coded_h || crop_top > src_coded_h - crop_h) {
        return -1;
    }
    const uint32_t src_bpr = zizhan_vpu_align_u32(src_coded_w, 128u);
    const uint32_t src_y_scan = zizhan_vpu_align_u32(src_coded_h, 32u);
    const uint32_t src_uv_off = src_bpr * src_y_scan;
    const uint32_t uv_h = crop_h / 2u;
    const uint64_t src_uv_end =
        (uint64_t)src_uv_off + (uint64_t)((crop_top / 2u) + uv_h - 1u) * (uint64_t)src_bpr +
        (uint64_t)(crop_left + crop_w);
    if (src_uv_end > (uint64_t)src_cap) {
        return -1;
    }

    uint8_t *dst_y = dst_pixels_base + dst_sd->y_offset;
    for (uint32_t row = 0u; row < crop_h; ++row) {
        const uint8_t *srow = src_raw + (size_t)(crop_top + row) * (size_t)src_bpr + crop_left;
        zizhan_vpu_mem_copy_local(dst_y + (size_t)row * (size_t)dst_sd->y_bpr, srow, crop_w);
    }

    uint8_t *dst_uv = dst_pixels_base + dst_sd->uv_offset;
    for (uint32_t row = 0u; row < uv_h; ++row) {
        const uint8_t *srow = src_raw + src_uv_off +
                              (size_t)((crop_top / 2u) + row) * (size_t)src_bpr + crop_left;
        zizhan_vpu_mem_copy_local(dst_uv + (size_t)row * (size_t)dst_sd->uv_bpr, srow, crop_w);
    }
    return 0;
}

/* =========================================================================
 * 8. Protocol Reply & Host->Guest Request Builders (22H374 Verified)
 * ========================================================================= */

/* Builds 'decs' FlagReply advertising H.264 ('avc1') and HEVC ('hvc1', 'hev1') hardware decoders */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_decs_reply(uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      uint8_t *plist_scratch,
                                                      size_t plist_cap,
                                                      const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                      uint64_t req_id,
                                                      uint32_t negotiated_ver) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);

    const uint8_t k_types = zizhan_vtpv_bplist_add_ascii(&pw, "VTCodecType");
    const uint8_t k_name  = zizhan_vtpv_bplist_add_ascii(&pw, "CMClassImplementationName");
    const uint8_t k_pref  = zizhan_vtpv_bplist_add_ascii(&pw, "IsPreferredInternalPlugin");
    const uint8_t k_rate  = zizhan_vtpv_bplist_add_ascii(&pw, "VTRating");
    const uint8_t k_id    = zizhan_vtpv_bplist_add_ascii(&pw, "CMClassImplementationID");
    const uint8_t v_false = zizhan_vtpv_bplist_add_bool(&pw, 0);
    const uint8_t v_rate  = zizhan_vtpv_bplist_add_int(&pw, 400);

    const struct {
        const char *fourcc;
        const char *impl_name;
        const char *impl_id;
    } codecs[3] = {
        {"avc1", "SM8475 Iris2 H.264 Hardware Video Decoder", "org.unixnu.zizhan.iris2.h264"},
        {"hvc1", "SM8475 Iris2 HEVC Hardware Video Decoder",  "org.unixnu.zizhan.iris2.hevc"},
        {"hev1", "SM8475 Iris2 HEVC Hardware Video Decoder",  "org.unixnu.zizhan.iris2.hev1"}
    };

    uint8_t entries[3];
    for (size_t i = 0u; i < 3u; ++i) {
        const uint8_t c_str = zizhan_vtpv_bplist_add_ascii(&pw, codecs[i].fourcc);
        const uint8_t c_arr = zizhan_vtpv_bplist_add_array(&pw, &c_str, 1u);
        const uint8_t c_nam = zizhan_vtpv_bplist_add_ascii(&pw, codecs[i].impl_name);
        const uint8_t c_id  = zizhan_vtpv_bplist_add_ascii(&pw, codecs[i].impl_id);
        const uint8_t dk[5] = {k_types, k_name, k_pref, k_rate, k_id};
        const uint8_t dv[5] = {c_arr, c_nam, v_false, v_rate, c_id};
        entries[i] = zizhan_vtpv_bplist_add_dict(&pw, dk, dv, 5u);
    }

    const uint8_t root = zizhan_vtpv_bplist_add_array(&pw, entries, 3u);
    const size_t pls_len = zizhan_vtpv_bplist_finish(&pw, root);
    if (pls_len == 0u) {
        return 0u;
    }

    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DECS, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_put_param(&w, ZIZHAN_VTPV_KEY_DEC, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, pls_len);
    zizhan_vtpv_writer_u32(&w, ZIZHAN_VTPV_KEY_VER, negotiated_ver);
    return zizhan_vtpv_writer_finish(&w);
}

/* Builds '+dec' FlagReply with negotiated ,ver and VTHostBuildVersion="22H374" */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_add_dec_reply(uint8_t *msg_buf,
                                                         size_t msg_cap,
                                                         uint8_t *plist_scratch,
                                                         size_t plist_cap,
                                                         const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                         uint64_t req_id,
                                                         int32_t err,
                                                         uint32_t negotiated_ver) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_ADD_DEC, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, err);
    if (err == 0) {
        ZizhanVtPlistWriter pw;
        zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);
        const uint8_t k0 = zizhan_vtpv_bplist_add_ascii(&pw, "VTHostBuildVersion");
        const uint8_t k1 = zizhan_vtpv_bplist_add_ascii(&pw, "BuildVersion");
        const uint8_t v0 = zizhan_vtpv_bplist_add_ascii(&pw, "22H374");
        const uint8_t dk[2] = {k0, k1};
        const uint8_t dv[2] = {v0, v0};
        const uint8_t root = zizhan_vtpv_bplist_add_dict(&pw, dk, dv, 2u);
        const size_t plen = zizhan_vtpv_bplist_finish(&pw, root);
        if (plen == 0u) {
            return 0u;
        }
        zizhan_vtpv_writer_u32(&w, ZIZHAN_VTPV_KEY_VER, negotiated_ver);
        zizhan_vtpv_writer_put_param(
            &w, ZIZHAN_VTPV_KEY_HIN, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, plen);
    }
    return zizhan_vtpv_writer_finish(&w);
}

/* Builds 'dsup' FlagReply advertising UsingHardwareAcceleratedVideoDecoder=Boolean/ReadOnly */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dsup_reply(uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      uint8_t *plist_scratch,
                                                      size_t plist_cap,
                                                      const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                      uint64_t req_id) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);
    const uint8_t k_prop = zizhan_vtpv_bplist_add_ascii(&pw, "UsingHardwareAcceleratedVideoDecoder");
    const uint8_t k_type = zizhan_vtpv_bplist_add_ascii(&pw, "PropertyType");
    const uint8_t v_bool = zizhan_vtpv_bplist_add_ascii(&pw, "Boolean");
    const uint8_t k_rw   = zizhan_vtpv_bplist_add_ascii(&pw, "ReadWriteStatus");
    const uint8_t v_ro   = zizhan_vtpv_bplist_add_ascii(&pw, "ReadOnly");
    const uint8_t ik[2]  = {k_type, k_rw};
    const uint8_t iv[2]  = {v_bool, v_ro};
    const uint8_t info   = zizhan_vtpv_bplist_add_dict(&pw, ik, iv, 2u);
    const uint8_t root   = zizhan_vtpv_bplist_add_dict(&pw, &k_prop, &info, 1u);
    const size_t plen    = zizhan_vtpv_bplist_finish(&pw, root);
    if (plen == 0u) {
        return 0u;
    }

    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DSUP, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, 0);
    zizhan_vtpv_writer_put_param(&w, ZIZHAN_VTPV_KEY_SUP, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, plen);
    return zizhan_vtpv_writer_finish(&w);
}

/* Handles 'dcop' property read (returns UsingHardwareAcceleratedVideoDecoder = kCFBooleanTrue) */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dcop_reply(const ZizhanVtPvMessage *req,
                                                      uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      uint8_t *plist_scratch,
                                                      size_t plist_cap) {
    int is_hw_prop = 0;
    const uint8_t *kpls = NULL;
    size_t kpls_len = 0u;
    if (zizhan_vtpv_get_bytes(req, ZIZHAN_VTPV_KEY_KEY, ZIZHAN_VTPV_CC_T_PLS, &kpls, &kpls_len) == 0) {
        ZizhanVtPlistReader pr;
        const char *ks = NULL;
        size_t klen = 0u;
        if (zizhan_vtpv_bplist_init(&pr, kpls, kpls_len) == 0 &&
            zizhan_vtpv_bplist_get_ascii(&pr, pr.top_object, &ks, &klen) == 0 &&
            zizhan_vtpv_str_eq(ks, klen, "UsingHardwareAcceleratedVideoDecoder")) {
            is_hw_prop = 1;
        }
    }

    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DCOP, ZIZHAN_VTPV_FLAG_REPLY,
        req->uuid, req->request_id);
    if (is_hw_prop) {
        ZizhanVtPlistWriter pw;
        zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);
        const uint8_t tr = zizhan_vtpv_bplist_add_bool(&pw, 1);
        const size_t plen = zizhan_vtpv_bplist_finish(&pw, tr);
        if (plen == 0u) {
            return 0u;
        }
        zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, 0);
        zizhan_vtpv_writer_put_param(
            &w, ZIZHAN_VTPV_KEY_VAL, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, plen);
    } else {
        zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, ZIZHAN_VTPV_ERR_PROP_NOT_SUPPORTED);
    }
    return zizhan_vtpv_writer_finish(&w);
}

/* Builds 'dsav' FlagReply with empty property dictionary */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dsav_reply(uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      uint8_t *plist_scratch,
                                                      size_t plist_cap,
                                                      const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                      uint64_t req_id) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);
    const uint8_t empty = zizhan_vtpv_bplist_add_dict(&pw, NULL, NULL, 0u);
    const size_t plen = zizhan_vtpv_bplist_finish(&pw, empty);
    if (plen == 0u) {
        return 0u;
    }
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DSAV, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, 0);
    zizhan_vtpv_writer_put_param(&w, ZIZHAN_VTPV_KEY_PRO, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, plen);
    return zizhan_vtpv_writer_finish(&w);
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_status_reply(uint8_t *msg_buf,
                                                        size_t msg_cap,
                                                        uint32_t kind,
                                                        const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                        uint64_t req_id,
                                                        int32_t err) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(&w, msg_buf, msg_cap, kind, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, err);
    return zizhan_vtpv_writer_finish(&w);
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dcan_reply(uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                      uint64_t req_id,
                                                      int32_t can_accept) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DCAN, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, 0);
    /* Verified in 22H374 0x192adf41c: guest calls GetS32(',can') */
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_CAN, can_accept ? 1 : 0);
    return zizhan_vtpv_writer_finish(&w);
}

ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dfrm_reply(uint8_t *msg_buf,
                                                      size_t msg_cap,
                                                      const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                      uint64_t req_id,
                                                      int32_t err,
                                                      uint32_t info_flags) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DFRM, ZIZHAN_VTPV_FLAG_REPLY, uuid, req_id);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, err);
    zizhan_vtpv_writer_u32(&w, ZIZHAN_VTPV_KEY_INF, info_flags);
    return zizhan_vtpv_writer_finish(&w);
}

/* Host -> Guest 'Dpba' pixelBufferAttributes dict enforcing IOSurface backing
 * ("IOSurfaceProperties": {}), 128B stride, 32-line vertical padding, and 4096B plane alignment
 * so guest CVPixelBufferPool always allocates MiniIOSurface-backed zero-copy NV12 surfaces! */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dpba(uint8_t *msg_buf,
                                                size_t msg_cap,
                                                uint8_t *plist_scratch,
                                                size_t plist_cap,
                                                const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                uint32_t width,
                                                uint32_t height,
                                                uint32_t pixel_format) {
    ZizhanVtPlistWriter pw;
    zizhan_vtpv_bplist_writer_init(&pw, plist_scratch, plist_cap);

    const uint32_t pad_bottom = zizhan_vpu_align_u32(height, 32u) - height;
    uint8_t dk[7];
    uint8_t dv[7];
    size_t n = 0u;

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "Width");
    dv[n++] = zizhan_vtpv_bplist_add_int(&pw, (int64_t)width);

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "Height");
    dv[n++] = zizhan_vtpv_bplist_add_int(&pw, (int64_t)height);

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "PixelFormatType");
    const uint8_t pf_int = zizhan_vtpv_bplist_add_int(&pw, (int64_t)pixel_format);
    dv[n++] = zizhan_vtpv_bplist_add_array(&pw, &pf_int, 1u);

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "BytesPerRowAlignment");
    dv[n++] = zizhan_vtpv_bplist_add_int(&pw, 128);

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "PlaneAlignment");
    dv[n++] = zizhan_vtpv_bplist_add_int(&pw, 4096);

    dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "IOSurfaceProperties");
    dv[n++] = zizhan_vtpv_bplist_add_dict(&pw, NULL, NULL, 0u);

    if (pad_bottom > 0u) {
        dk[n] = zizhan_vtpv_bplist_add_ascii(&pw, "ExtendedPixelsBottom");
        dv[n++] = zizhan_vtpv_bplist_add_int(&pw, (int64_t)pad_bottom);
    }

    const uint8_t root = zizhan_vtpv_bplist_add_dict(&pw, dk, dv, n);
    const size_t plen = zizhan_vtpv_bplist_finish(&pw, root);
    if (plen == 0u) {
        return 0u;
    }

    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DPBA, ZIZHAN_VTPV_FLAG_NONE, uuid, 0ULL);
    zizhan_vtpv_writer_put_param(&w, ZIZHAN_VTPV_KEY_PBA, ZIZHAN_VTPV_CC_T_PLS, plist_scratch, plen);
    return zizhan_vtpv_writer_finish(&w);
}

/* Host -> Guest 'Dbuf' CVPixelBufferPool allocation request */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dbuf(uint8_t *msg_buf,
                                                size_t msg_cap,
                                                const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                uint64_t host_req_id,
                                                int64_t frame_ref) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DBUF, ZIZHAN_VTPV_FLAG_HOST_REQUEST,
        uuid, host_req_id);
    zizhan_vtpv_writer_s64(&w, ZIZHAN_VTPV_KEY_FRM, frame_ref);
    return zizhan_vtpv_writer_finish(&w);
}

/* Host -> Guest 'Demt' decoded frame emission request */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_demt(uint8_t *msg_buf,
                                                size_t msg_cap,
                                                const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                uint64_t host_req_id,
                                                int64_t frame_ref,
                                                int32_t err,
                                                uint32_t info_flags,
                                                const uint8_t surf_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DEMT, ZIZHAN_VTPV_FLAG_HOST_REQUEST,
        session_uuid, host_req_id);
    zizhan_vtpv_writer_s64(&w, ZIZHAN_VTPV_KEY_FRM, frame_ref);
    zizhan_vtpv_writer_s32(&w, ZIZHAN_VTPV_KEY_ERR, err);
    zizhan_vtpv_writer_u32(&w, ZIZHAN_VTPV_KEY_INF, info_flags);
    if (surf_uuid && (info_flags & ZIZHAN_VTPV_INFO_FRAME_DROPPED) == 0u && err == 0) {
        zizhan_vtpv_writer_uuid(&w, ZIZHAN_VTPV_KEY_UUI, surf_uuid);
    }
    return zizhan_vtpv_writer_finish(&w);
}

/* Host -> Guest 'Dfub' unused surface return (strictly emits 22H374 ',ui+' / '=ui+' FourCCs!) */
ZIZHAN_VPU_INLINE size_t zizhan_vtpv_build_dfub(uint8_t *msg_buf,
                                                size_t msg_cap,
                                                const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
                                                const uint8_t *uuids_packed,
                                                uint32_t uuid_count) {
    if (!uuids_packed || uuid_count == 0u || uuid_count > 64u) {
        return 0u;
    }
    ZizhanVtPvWriter w;
    zizhan_vtpv_writer_begin(
        &w, msg_buf, msg_cap, ZIZHAN_VTPV_MSG_DFUB, ZIZHAN_VTPV_FLAG_NONE, session_uuid, 0ULL);
    zizhan_vtpv_writer_put_param(
        &w, ZIZHAN_VTPV_KEY_UI_ARR, ZIZHAN_VTPV_CC_T_UI_ARR,
        uuids_packed, (size_t)uuid_count * ZIZHAN_VTPV_UUID_BYTES);
    return zizhan_vtpv_writer_finish(&w);
}

/* =========================================================================
 * 9. Held CVPixelBufferPool Surface Tracker (Separates HW DMA vs Prefetch)
 * ========================================================================= */

#define ZIZHAN_VTPV_MAX_HELD_SURFACES 8u

typedef struct {
    uint8_t  in_use;
    uint8_t  bound_to_hw; /* [P0-4] 1 = in-flight in Iris2 PORT_RAW DMA; 0 = host-idle prefetch */
    uint32_t iosurface_id;
    uint8_t  uuid[ZIZHAN_VTPV_UUID_BYTES];
} ZizhanVtHeldEntry;

typedef struct {
    ZizhanVtHeldEntry slots[ZIZHAN_VTPV_MAX_HELD_SURFACES];
} ZizhanVtHeldPool;

ZIZHAN_VPU_INLINE int zizhan_vtpv_held_record(ZizhanVtHeldPool *pool,
                                              uint32_t sid,
                                              const uint8_t uuid[ZIZHAN_VTPV_UUID_BYTES],
                                              int bound_to_hw) {
    if (!pool || sid == 0u || !uuid) {
        return -1;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (!pool->slots[i].in_use) {
            pool->slots[i].in_use = 1u;
            pool->slots[i].bound_to_hw = bound_to_hw ? 1u : 0u;
            pool->slots[i].iosurface_id = sid;
            zizhan_vpu_mem_copy_local(pool->slots[i].uuid, uuid, ZIZHAN_VTPV_UUID_BYTES);
            return 0;
        }
    }
    return -1;
}

/* Pops a completed zero-copy hardware surface by IOSurfaceID (strictly bound_to_hw != 0) */
ZIZHAN_VPU_INLINE int zizhan_vtpv_held_pop_hw_sid(ZizhanVtHeldPool *pool,
                                                  uint32_t sid,
                                                  uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    if (!pool || sid == 0u || !out_uuid) {
        return 0;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (pool->slots[i].in_use &&
            pool->slots[i].bound_to_hw != 0u &&
            pool->slots[i].iosurface_id == sid) {
            zizhan_vpu_mem_copy_local(out_uuid, pool->slots[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
            zizhan_vpu_mem_zero_local(&pool->slots[i], sizeof(pool->slots[i]));
            return 1;
        }
    }
    return 0;
}

/* Pops an unbound prefetched surface for CPU bounce-copy; NEVER touches bound_to_hw DMA surfaces! */
ZIZHAN_VPU_INLINE int zizhan_vtpv_held_pop_unbound(ZizhanVtHeldPool *pool,
                                                   uint32_t *out_sid,
                                                   uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    if (!pool || !out_sid || !out_uuid) {
        return 0;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (pool->slots[i].in_use && pool->slots[i].bound_to_hw == 0u) {
            *out_sid = pool->slots[i].iosurface_id;
            zizhan_vpu_mem_copy_local(out_uuid, pool->slots[i].uuid, ZIZHAN_VTPV_UUID_BYTES);
            zizhan_vpu_mem_zero_local(&pool->slots[i], sizeof(pool->slots[i]));
            return 1;
        }
    }
    return 0;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vtpv_held_count(const ZizhanVtHeldPool *pool) {
    if (!pool) {
        return 0u;
    }
    uint32_t cnt = 0u;
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (pool->slots[i].in_use) {
            ++cnt;
        }
    }
    return cnt;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vtpv_held_count_hw(const ZizhanVtHeldPool *pool) {
    if (!pool) {
        return 0u;
    }
    uint32_t cnt = 0u;
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (pool->slots[i].in_use && pool->slots[i].bound_to_hw != 0u) {
            ++cnt;
        }
    }
    return cnt;
}

ZIZHAN_VPU_INLINE uint32_t zizhan_vtpv_held_drain_all(
    ZizhanVtHeldPool *pool,
    uint8_t out_packed_uuids[ZIZHAN_VTPV_MAX_HELD_SURFACES * ZIZHAN_VTPV_UUID_BYTES]) {
    if (!pool || !out_packed_uuids) {
        return 0u;
    }
    uint32_t cnt = 0u;
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_MAX_HELD_SURFACES; ++i) {
        if (pool->slots[i].in_use) {
            zizhan_vpu_mem_copy_local(
                out_packed_uuids + cnt * ZIZHAN_VTPV_UUID_BYTES,
                pool->slots[i].uuid,
                ZIZHAN_VTPV_UUID_BYTES);
            zizhan_vpu_mem_zero_local(&pool->slots[i], sizeof(pool->slots[i]));
            ++cnt;
        }
    }
    return cnt;
}

/* =========================================================================
 * 10. Frame Correlation & Fail-Safe Dbuf / Demt / Dfub / dfrm Reply Helpers
 * ========================================================================= */

#define ZIZHAN_VTPV_FRAME_META_SLOTS 64u

typedef struct {
    uint8_t  valid;
    uint8_t  need_sync_reply;
    uint16_t reserved;
    uint32_t guest_flags;
    uint64_t tag;
    int64_t  guest_frame_ref;
    uint64_t sync_req_id;
} ZizhanVtPvFrameMeta;

ZIZHAN_VPU_INLINE int32_t zizhan_vtpv_status_to_vt_err(int st) {
    switch (st) {
    case ZIZHAN_VPU_STATUS_OK:
    case ZIZHAN_VPU_STATUS_NEED_MORE:
    case ZIZHAN_VPU_STATUS_DYNAMIC_RES_CHANGE:
        return ZIZHAN_VTPV_ERR_OK;
    case ZIZHAN_VPU_STATUS_ERR_UNSUPPORTED:
    case ZIZHAN_VPU_STATUS_ERR_FW_MISSING:
    case ZIZHAN_VPU_STATUS_ERR_QUARANTINED:
    case ZIZHAN_VPU_STATUS_ERR_BUSY:
        return ZIZHAN_VTPV_ERR_UNSUPPORTED_FORMAT;
    case ZIZHAN_VPU_STATUS_ERR_ABORTED:
        return ZIZHAN_VTPV_ERR_INVALID_SESSION;
    case ZIZHAN_VPU_STATUS_ERR_NAL_CORRUPT:
        return ZIZHAN_VTPV_ERR_BAD_DATA;
    case ZIZHAN_VPU_STATUS_ERR_NO_MEMORY:
        return ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
    case ZIZHAN_VPU_STATUS_ERR_BAD_ARG:
    case ZIZHAN_VPU_STATUS_ERR_ABI:
        return ZIZHAN_VTPV_ERR_PARAMETER;
    default:
        return ZIZHAN_VTPV_ERR_MALFUNCTION;
    }
}

/* Records an in-flight frame token; if all 64 slots are occupied by distinct pending frames,
 * deterministically evicts the oldest valid entry (lowest tag) into *out_evicted and returns 1
 * so the caller can emit 'Demt(FRAME_DROPPED)' instead of silently hanging WaitForAsynchronousFrames. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_frame_meta_record_ex(
    ZizhanVtPvFrameMeta table[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint64_t tag,
    int64_t guest_frm,
    uint32_t dfl,
    uint64_t sync_req_id,
    int need_sync_reply,
    ZizhanVtPvFrameMeta *out_evicted) {
    if (!table) {
        return 0;
    }
    int evicted = 0;
    uint32_t idx = (uint32_t)(tag % ZIZHAN_VTPV_FRAME_META_SLOTS);
    if (table[idx].valid && table[idx].tag != tag) {
        int found_free = 0;
        uint32_t oldest_idx = idx;
        for (uint32_t i = 0u; i < ZIZHAN_VTPV_FRAME_META_SLOTS; ++i) {
            if (!table[i].valid || table[i].tag == tag) {
                idx = i;
                found_free = 1;
                break;
            }
            if (table[i].tag < table[oldest_idx].tag) {
                oldest_idx = i;
            }
        }
        if (!found_free) {
            idx = oldest_idx;
            if (out_evicted) {
                *out_evicted = table[idx];
            }
            evicted = 1;
        }
    }
    table[idx].valid = 1u;
    table[idx].need_sync_reply = need_sync_reply ? 1u : 0u;
    table[idx].reserved = 0u;
    table[idx].guest_flags = dfl;
    table[idx].tag = tag;
    table[idx].guest_frame_ref = guest_frm;
    table[idx].sync_req_id = sync_req_id;
    return evicted;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_frame_meta_record(
    ZizhanVtPvFrameMeta table[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint64_t tag,
    int64_t guest_frm,
    uint32_t dfl,
    uint64_t sync_req_id,
    int need_sync_reply) {
    (void)zizhan_vtpv_frame_meta_record_ex(
        table, tag, guest_frm, dfl, sync_req_id, need_sync_reply, NULL);
}

ZIZHAN_VPU_INLINE int zizhan_vtpv_frame_meta_pop(
    ZizhanVtPvFrameMeta table[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint64_t tag,
    ZizhanVtPvFrameMeta *out) {
    if (!table || !out) {
        return 0;
    }
    const uint32_t idx = (uint32_t)(tag % ZIZHAN_VTPV_FRAME_META_SLOTS);
    if (table[idx].valid && table[idx].tag == tag) {
        *out = table[idx];
        zizhan_vpu_mem_zero_local(&table[idx], sizeof(table[idx]));
        return 1;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_FRAME_META_SLOTS; ++i) {
        if (table[i].valid && table[i].tag == tag) {
            *out = table[i];
            zizhan_vpu_mem_zero_local(&table[i], sizeof(table[i]));
            return 1;
        }
    }
    return 0;
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_frame_meta_clear_sync(
    ZizhanVtPvFrameMeta table[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint64_t tag) {
    if (!table) {
        return;
    }
    const uint32_t idx = (uint32_t)(tag % ZIZHAN_VTPV_FRAME_META_SLOTS);
    if (table[idx].valid && table[idx].tag == tag) {
        table[idx].need_sync_reply = 0u;
        return;
    }
    for (uint32_t i = 0u; i < ZIZHAN_VTPV_FRAME_META_SLOTS; ++i) {
        if (table[i].valid && table[i].tag == tag) {
            table[i].need_sync_reply = 0u;
            return;
        }
    }
}

typedef struct {
    void *ctx;
    uint64_t (*alloc_host_req_id)(void *ctx, int *out_stopping);
    int (*is_stopping)(void *ctx);
    void (*enqueue_to_guest)(void *ctx, const uint8_t *pkt, size_t pkt_len);
    int (*send_host_req_and_wait)(void *ctx,
                                  uint64_t req_id,
                                  const uint8_t *pkt,
                                  size_t pkt_len,
                                  int32_t *out_err,
                                  uint32_t *out_sid,
                                  uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]);
    int (*bounce_to_surface)(void *ctx, uint32_t dst_sid, const ZizhanVpuDecodeOut *dec);
} ZizhanVtPvHostIo;

/* Requests a CVPixelBuffer from guest via 'Dbuf'. If guest returns gErr==0 with sid==0 (a
 * non-IOSurface-backed CVPixelBuffer), immediately returns its non-zero UUID via 'Dfub' so the
 * guest pool never leaks buffers. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_request_guest_surface(
    const ZizhanVtPvHostIo *io,
    uint8_t *msg_scratch,
    size_t msg_cap,
    const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
    int64_t frame_ref,
    uint32_t *out_surf_id,
    uint8_t out_uuid[ZIZHAN_VTPV_UUID_BYTES]) {
    if (!io || !io->alloc_host_req_id || !io->send_host_req_and_wait ||
        !io->enqueue_to_guest || !msg_scratch || !session_uuid ||
        !out_surf_id || !out_uuid) {
        return 0;
    }
    *out_surf_id = 0u;
    zizhan_vpu_mem_zero_local(out_uuid, ZIZHAN_VTPV_UUID_BYTES);

    int stopping = 0;
    const uint64_t req_id = io->alloc_host_req_id(io->ctx, &stopping);
    if (stopping != 0) {
        return 0;
    }
    const size_t len = zizhan_vtpv_build_dbuf(
        msg_scratch, msg_cap, session_uuid, req_id, frame_ref);
    if (len == 0u) {
        return 0;
    }
    int32_t g_err = -1;
    uint32_t sid = 0u;
    if (io->send_host_req_and_wait(
            io->ctx, req_id, msg_scratch, len, &g_err, &sid, out_uuid) != 0) {
        zizhan_vpu_mem_zero_local(out_uuid, ZIZHAN_VTPV_UUID_BYTES);
        return 0;
    }
    if (g_err == 0 && sid == 0u && !zizhan_vtpv_uuid_is_zero(out_uuid)) {
        const size_t fsz = zizhan_vtpv_build_dfub(
            msg_scratch, msg_cap, session_uuid, out_uuid, 1u);
        if (fsz > 0u) {
            io->enqueue_to_guest(io->ctx, msg_scratch, fsz);
        }
        zizhan_vpu_mem_zero_local(out_uuid, ZIZHAN_VTPV_UUID_BYTES);
        return 0;
    }
    if (g_err != 0 || sid == 0u) {
        zizhan_vpu_mem_zero_local(out_uuid, ZIZHAN_VTPV_UUID_BYTES);
        return 0;
    }
    *out_surf_id = sid;
    return 1;
}

/* Fail-safe frame drop / error emission: sends exactly 1 'Demt(FRAME_DROPPED, vt_err)' (so
 * VTDecoderSession retires guest_frm and WaitForAsynchronousFrames never hangs) and, when a
 * synchronous 'dfrm' reply is still pending, sends exactly 1 'dfrm' HOST_REPLY (eliminating
 * 2.1475 s SendAndWaitForReply -19092 timeouts). */
ZIZHAN_VPU_INLINE void zizhan_vtpv_emit_dropped_frame(
    const ZizhanVtPvHostIo *io,
    uint8_t *msg_scratch,
    size_t msg_cap,
    const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
    int64_t guest_frm,
    uint32_t guest_dfl,
    int32_t vt_err,
    uint64_t sync_req_id,
    int *io_sync_reply_pending) {
    if (!io || !io->alloc_host_req_id || !io->send_host_req_and_wait ||
        !io->enqueue_to_guest || !msg_scratch || !session_uuid) {
        return;
    }
    const uint32_t info_flags =
        (((guest_dfl & ZIZHAN_VTPV_DEC_FLAG_ASYNC) != 0u)
             ? ZIZHAN_VTPV_INFO_ASYNCHRONOUS
             : 0u) |
        ZIZHAN_VTPV_INFO_FRAME_DROPPED;

    int stopping = 0;
    const uint64_t demt_req_id = io->alloc_host_req_id(io->ctx, &stopping);
    if (stopping == 0) {
        const size_t dlen = zizhan_vtpv_build_demt(
            msg_scratch, msg_cap, session_uuid, demt_req_id,
            guest_frm, vt_err, info_flags, NULL);
        if (dlen > 0u) {
            (void)io->send_host_req_and_wait(
                io->ctx, demt_req_id, msg_scratch, dlen, NULL, NULL, NULL);
        }
    }
    if (io_sync_reply_pending && *io_sync_reply_pending != 0) {
        const int32_t reply_err = (stopping != 0) ? ZIZHAN_VTPV_ERR_INVALID_SESSION : vt_err;
        const size_t rlen = zizhan_vtpv_build_dfrm_reply(
            msg_scratch, msg_cap, session_uuid, sync_req_id, reply_err, info_flags);
        if (rlen > 0u) {
            io->enqueue_to_guest(io->ctx, msg_scratch, rlen);
        }
        *io_sync_reply_pending = 0;
    }
}

ZIZHAN_VPU_INLINE void zizhan_vtpv_frame_meta_record_with_io(
    const ZizhanVtPvHostIo *io,
    ZizhanVtPvFrameMeta table[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint8_t *msg_scratch,
    size_t msg_cap,
    const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
    uint64_t tag,
    int64_t guest_frm,
    uint32_t dfl,
    uint64_t sync_req_id,
    int need_sync_reply) {
    ZizhanVtPvFrameMeta evicted;
    zizhan_vpu_mem_zero_local(&evicted, sizeof(evicted));
    if (zizhan_vtpv_frame_meta_record_ex(
            table, tag, guest_frm, dfl, sync_req_id, need_sync_reply, &evicted) != 0) {
        int sync_pend = (evicted.need_sync_reply != 0u) ? 1 : 0;
        zizhan_vtpv_emit_dropped_frame(
            io, msg_scratch, msg_cap, session_uuid,
            evicted.guest_frame_ref, evicted.guest_flags,
            ZIZHAN_VTPV_ERR_OK, evicted.sync_req_id, &sync_pend);
    }
}

/* Emits a hardware-decoded frame (zero-copy or bounce-copy) to guest with fail-safe error
 * guarantees: EVERY error path (missing ZC surface MALFUNCTION, Dbuf ALLOCATION_FAILED, or
 * bounce_to_surface failure) still emits 'Demt(FRAME_DROPPED, err)' + pending sync 'dfrm'
 * HOST_REPLY strictly once, never dropping or duplicating either message. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_emit_decoded_output(
    const ZizhanVtPvHostIo *io,
    ZizhanVtHeldPool *held_pool,
    ZizhanVtPvFrameMeta frame_meta[ZIZHAN_VTPV_FRAME_META_SLOTS],
    uint8_t *msg_scratch,
    size_t msg_cap,
    const uint8_t session_uuid[ZIZHAN_VTPV_UUID_BYTES],
    const ZizhanVpuDecodeOut *dec) {
    if (!io || !io->alloc_host_req_id || !io->send_host_req_and_wait ||
        !io->enqueue_to_guest || !held_pool || !frame_meta ||
        !msg_scratch || !session_uuid || !dec) {
        return ZIZHAN_VTPV_ERR_PARAMETER;
    }

    ZizhanVtPvFrameMeta fm;
    if (!zizhan_vtpv_frame_meta_pop(frame_meta, dec->out_frame_id, &fm)) {
        /* [VPU-05 R2] Orphan decoded frame whose Guest token was already retired: return any
         * bound zero-copy CVPixelBufferPool surface cleanly via 'Dfub' without emitting a bogus
         * 'Demt(guest_frame_ref = out_frame_id)' that could collide with Guest frame tokens! */
        if ((dec->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
            uint8_t orphan_uuid[ZIZHAN_VTPV_UUID_BYTES];
            zizhan_vpu_mem_zero_local(orphan_uuid, sizeof(orphan_uuid));
            if (zizhan_vtpv_held_pop_hw_sid(held_pool, (uint32_t)dec->reserved[0], orphan_uuid)) {
                const size_t fsz = zizhan_vtpv_build_dfub(
                    msg_scratch, msg_cap, session_uuid, orphan_uuid, 1u);
                if (fsz > 0u) {
                    io->enqueue_to_guest(io->ctx, msg_scratch, fsz);
                }
            }
        }
        return ZIZHAN_VTPV_ERR_OK;
    }

    uint32_t info_flags = ((fm.guest_flags & ZIZHAN_VTPV_DEC_FLAG_ASYNC) != 0u)
                              ? ZIZHAN_VTPV_INFO_ASYNCHRONOUS
                              : 0u;
    if (io->is_stopping && io->is_stopping(io->ctx) != 0) {
        if (fm.need_sync_reply != 0u) {
            const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                msg_scratch, msg_cap, session_uuid, fm.sync_req_id,
                ZIZHAN_VTPV_ERR_INVALID_SESSION,
                info_flags | ZIZHAN_VTPV_INFO_FRAME_DROPPED);
            if (rlen > 0u) {
                io->enqueue_to_guest(io->ctx, msg_scratch, rlen);
            }
        }
        return -1;
    }

    uint8_t surf_uuid[ZIZHAN_VTPV_UUID_BYTES];
    zizhan_vpu_mem_zero_local(surf_uuid, sizeof(surf_uuid));
    const int dont_emit = ((fm.guest_flags & ZIZHAN_VTPV_DEC_FLAG_DONT_EMIT) != 0u) ? 1 : 0;
    int32_t emit_err = ZIZHAN_VTPV_ERR_OK;

    if ((dec->out_flags & ZIZHAN_VPU_OUT_FLAG_ZERO_COPY) != 0u) {
        const uint32_t bound_sid = (uint32_t)dec->reserved[0];
        if (!zizhan_vtpv_held_pop_hw_sid(held_pool, bound_sid, surf_uuid)) {
            emit_err = ZIZHAN_VTPV_ERR_MALFUNCTION;
            info_flags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
        } else if (dont_emit != 0) {
            const size_t fsz = zizhan_vtpv_build_dfub(
                msg_scratch, msg_cap, session_uuid, surf_uuid, 1u);
            if (fsz > 0u) {
                io->enqueue_to_guest(io->ctx, msg_scratch, fsz);
            }
            zizhan_vpu_mem_zero_local(surf_uuid, sizeof(surf_uuid));
            info_flags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
        }
    } else {
        if (dont_emit != 0) {
            info_flags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
        } else {
            uint32_t dst_sid = 0u;
            /* [P0-4] Reuse ONLY unbound host-prefetched surfaces; NEVER touch bound_to_hw DMA! */
            if (!zizhan_vtpv_held_pop_unbound(held_pool, &dst_sid, surf_uuid)) {
                if (!zizhan_vtpv_request_guest_surface(
                        io, msg_scratch, msg_cap, session_uuid,
                        fm.guest_frame_ref, &dst_sid, surf_uuid)) {
                    emit_err = ZIZHAN_VTPV_ERR_ALLOCATION_FAILED;
                    info_flags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
                }
            }
            if (emit_err == ZIZHAN_VTPV_ERR_OK) {
                const int brc = io->bounce_to_surface
                                    ? io->bounce_to_surface(io->ctx, dst_sid, dec)
                                    : ZIZHAN_VPU_STATUS_ERR_BAD_STATE;
                if (brc != ZIZHAN_VPU_STATUS_OK) {
                    const size_t fsz = zizhan_vtpv_build_dfub(
                        msg_scratch, msg_cap, session_uuid, surf_uuid, 1u);
                    if (fsz > 0u) {
                        io->enqueue_to_guest(io->ctx, msg_scratch, fsz);
                    }
                    zizhan_vpu_mem_zero_local(surf_uuid, sizeof(surf_uuid));
                    emit_err = zizhan_vtpv_status_to_vt_err(brc);
                    info_flags |= ZIZHAN_VTPV_INFO_FRAME_DROPPED;
                }
            }
        }
    }

    int stopping_now = 0;
    const uint64_t demt_req_id = io->alloc_host_req_id(io->ctx, &stopping_now);
    if (stopping_now != 0) {
        if (emit_err == ZIZHAN_VTPV_ERR_OK &&
            (info_flags & ZIZHAN_VTPV_INFO_FRAME_DROPPED) == 0u &&
            !zizhan_vtpv_uuid_is_zero(surf_uuid)) {
            const size_t fsz = zizhan_vtpv_build_dfub(
                msg_scratch, msg_cap, session_uuid, surf_uuid, 1u);
            if (fsz > 0u) {
                io->enqueue_to_guest(io->ctx, msg_scratch, fsz);
            }
        }
        if (fm.need_sync_reply != 0u) {
            const size_t rlen = zizhan_vtpv_build_dfrm_reply(
                msg_scratch, msg_cap, session_uuid, fm.sync_req_id,
                ZIZHAN_VTPV_ERR_INVALID_SESSION,
                info_flags | ZIZHAN_VTPV_INFO_FRAME_DROPPED);
            if (rlen > 0u) {
                io->enqueue_to_guest(io->ctx, msg_scratch, rlen);
            }
        }
        return -1;
    }

    const uint8_t *emit_uuid =
        (emit_err == ZIZHAN_VTPV_ERR_OK &&
         (info_flags & ZIZHAN_VTPV_INFO_FRAME_DROPPED) == 0u)
            ? surf_uuid
            : NULL;
    const size_t dlen = zizhan_vtpv_build_demt(
        msg_scratch, msg_cap, session_uuid, demt_req_id,
        fm.guest_frame_ref, emit_err, info_flags, emit_uuid);
    if (dlen > 0u) {
        (void)io->send_host_req_and_wait(
            io->ctx, demt_req_id, msg_scratch, dlen, NULL, NULL, NULL);
    }

    if (fm.need_sync_reply != 0u) {
        const size_t rlen = zizhan_vtpv_build_dfrm_reply(
            msg_scratch, msg_cap, session_uuid, fm.sync_req_id, emit_err, info_flags);
        if (rlen > 0u) {
            io->enqueue_to_guest(io->ctx, msg_scratch, rlen);
        }
    }
    return emit_err;
}

/* Boot-time enable gate for AppleVideoToolboxParavirtualizationDriver (default ON = 1):
 *   - Cleanly disabled (0 RAM, 0 IOKit registration, 0 FAIL logs) whenever explicit zizhan_vpu_vt=0
 *     (or any explicit value != 1) is passed, explicit zizhan_vpu_service=0 is passed, or
 *     zizhan_vpu_probe != 0 is active without explicit zizhan_vpu_service=1. */
ZIZHAN_VPU_INLINE int zizhan_vtpv_driver_gate(int has_vt_arg,
                                              uint32_t vt_val,
                                              int has_service_arg,
                                              uint32_t service_val,
                                              int has_probe_arg,
                                              uint32_t probe_val) {
    if (has_vt_arg != 0 && vt_val != 1u) {
        return 0;
    }
    return zizhan_vpu_service_gate(has_service_arg, service_val, has_probe_arg, probe_val);
}

#ifdef __cplusplus
} /* extern "C" */
#endif

#endif /* ZIZHAN_VTPV_PROTO_H */
