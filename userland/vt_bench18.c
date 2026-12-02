/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3..4 (VPU-03b-2 / VPU-04 / VPU-05): Standard Apple VideoToolbox.framework hardware decode
 * self-test & real-stream stress benchmark CLI (vt-bench18) for iPadOS 18.7.10 (22H374) on
 * Xiaomi MIX Fold 2 (zizhan, SM8475 Iris2).
 *
 * Exercises the zero-patch AppleVideoToolboxParavirtualizationDriver (,ver=4) + MiniIOSurface
 * 128x32=4096 zero-copy bridge end-to-end via public Apple frameworks:
 *   1..5. 128x128 H.264/HEVC zero-copy, 192B stride bounce fallback, 1500 ms Step 10 autosuspend,
 *         and 4K (3840x2160) SW fallback / hardware admission gate;
 *   6.    1920x1080 H.264 16-frame (mixed sync+async) zero-copy hardware decode with multi-point
 *         (TL/Center/BR) zero-error NV12 pixel verification & p50/p90/fps telemetry;
 *   7.    1920x1080 (CTB-32 aligned 1920x1088) HEVC 16-frame zero-copy hardware decode with
 *         multi-point zero-error NV12 pixel verification & p50/p90/fps telemetry;
 *   8.    Dual-pthread concurrent 1920x1080 H.264 + 1920x1080 HEVC decode (2 x 12 = 24 frames),
 *         staggered session teardown (1 close + 1 active >1500 ms stays PM_ACTIVE), and full
 *         1500 ms Step 10 autosuspend to PM_OFF (pas_x0=0, non-fault fsr, quarantine=0);
 *   9.    1280x720 B-frame reordering (bf=2, PTS != DTS, High/Main Profile) H.264 & HEVC decode
 *         plus kVTDecodeFrame_DoNotOutputFrame preroll drop verification;
 *   10.   Same-session mid-stream dynamic resolution switching (1280x720 -> 1920x1080 -> 1280x720)
 *         for both H.264 and HEVC with 100% zero-copy surface eviction/rebuild;
 *   11.   Mid-decode child process SIGKILL termination recovery, 0 quarantine, 1500 ms PM_OFF,
 *         and subsequent 1080p hardware decode verification. */

#include <CoreFoundation/CoreFoundation.h>
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <IOSurface/IOSurfaceRef.h>
#include <IOKit/IOKitLib.h>
#include <VideoToolbox/VideoToolbox.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <mach-o/dyld.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <sys/wait.h>
#include <unistd.h>

#include "ZizhanVpuServiceProto.h"
#include "ZizhanVtPvProto.h"

#define ZIZHAN_VPU_SELFTEST_LOCK_PATH "/tmp/zizhan-vpu-selftest.lock"

extern char **environ;
extern int memorystatus_control(uint32_t command, int32_t pid, uint32_t flags, void *buffer, size_t buffersize);

static int gConsoleFd = -1;

static void vt_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void vt_log(const char *fmt, ...) {
    char line[512];
    va_list ap;
    va_start(ap, fmt);
    const int n = vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    if (n <= 0) {
        return;
    }
    const size_t len = ((size_t)n < sizeof(line)) ? (size_t)n : (sizeof(line) - 1u);
    (void)fwrite(line, 1u, len, stdout);
    (void)fflush(stdout);
    if (gConsoleFd >= 0) {
        (void)write(gConsoleFd, line, len);
    }
}

/* Raises per-process Jetsam high-water / task memory limit to 256 MB above 22H374's 6 MB
 * Version4.Daemon.Override.Global cap before dual-1080p CVPixelBufferPool/VideoToolbox allocations. */
static void raise_jetsam_limit_mb(uint32_t limit_mb, int log_diag) {
    errno = 0;
    const int mrc = memorystatus_control(
        6u /* MEMORYSTATUS_CMD_SET_JETSAM_HIGH_WATER_MARK */, (int32_t)getpid(), limit_mb, NULL, 0u);
    if (mrc != 0 && log_diag) {
        vt_log("ZIZHAN_VT_BENCH18: WARN memorystatus_control(%u MB) rc=%d errno=%d\n",
               limit_mb, mrc, errno);
    }
}

static uint64_t monotonic_us(void) {
    static mach_timebase_info_data_t tb = {0u, 0u};
    if (tb.denom == 0u) {
        (void)mach_timebase_info(&tb);
    }
    const uint64_t ticks = mach_absolute_time();
    return (ticks * (uint64_t)tb.numer) / ((uint64_t)tb.denom * 1000ULL);
}

static int cmp_u32(const void *a, const void *b) {
    const uint32_t va = *(const uint32_t *)a;
    const uint32_t vb = *(const uint32_t *)b;
    if (va < vb) {
        return -1;
    }
    if (va > vb) {
        return 1;
    }
    return 0;
}

static int query_vpu_stats(io_connect_t conn, ZizhanVpuStatsOut *out) {
    uint64_t sid = 0ULL;
    size_t out_sz = sizeof(*out);
    memset(out, 0, sizeof(*out));
    const kern_return_t kr = IOConnectCallMethod(
        conn, ZizhanVpuSelQueryStats, &sid, 1u, NULL, 0u, NULL, NULL, out, &out_sz);
    if (kr != KERN_SUCCESS || out_sz != sizeof(*out) || out->abi_version != ZIZHAN_VPU_ABI_VERSION) {
        return -1;
    }
    return 0;
}

static uint32_t hist_median(const uint32_t hist[256], uint32_t total) {
    if (total == 0u) {
        return 0u;
    }
    const uint32_t half = (total - 1u) / 2u;
    uint32_t acc = 0u;
    for (uint32_t v = 0u; v < 256u; ++v) {
        acc += hist[v];
        if (acc > half) {
            return v;
        }
    }
    return 255u;
}

typedef struct {
    uint32_t y_avg;
    uint32_t u_avg;
    uint32_t v_avg;
    uint32_t y_med;
    uint32_t u_med;
    uint32_t v_med;
} PixelStats;

static int inspect_cvpixelbuffer_nv12(CVPixelBufferRef pb,
                                      uint8_t exp_y,
                                      uint8_t exp_u,
                                      uint8_t exp_v,
                                      uint32_t tol,
                                      int check_expect,
                                      PixelStats *out_stats) {
    if (!pb) {
        return -1;
    }
    const IOSurfaceRef surf = CVPixelBufferGetIOSurface(pb);
    if (!surf) {
        vt_log("ZIZHAN_VT_BENCH18: CVPixelBuffer has NULL IOSurface!\n");
        return -2;
    }
    const OSType pf = CVPixelBufferGetPixelFormatType(pb);
    if (pf != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange &&
        pf != kCVPixelFormatType_420YpCbCr8BiPlanarFullRange) {
        vt_log("ZIZHAN_VT_BENCH18: unexpected pixelFormat=0x%x\n", (unsigned)pf);
        return -3;
    }
    if (CVPixelBufferGetPlaneCount(pb) < 2u) {
        return -4;
    }
    if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return -5;
    }

    int rc = -6;
    do {
        const size_t w = CVPixelBufferGetWidthOfPlane(pb, 0u);
        const size_t h = CVPixelBufferGetHeightOfPlane(pb, 0u);
        const size_t y_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 0u);
        const size_t uv_w = CVPixelBufferGetWidthOfPlane(pb, 1u);
        const size_t uv_h = CVPixelBufferGetHeightOfPlane(pb, 1u);
        const size_t uv_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 1u);
        const uint8_t *y_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0u);
        const uint8_t *uv_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1u);
        if (!y_base || !uv_base || w == 0u || h == 0u || uv_w == 0u || uv_h == 0u ||
            y_bpr < w || uv_bpr < uv_w * 2u) {
            break;
        }

        uint32_t (*hist)[256] = (uint32_t (*)[256])calloc(3u, sizeof(uint32_t[256]));
        if (!hist) {
            break;
        }
        uint64_t sum_y = 0ULL;
        uint64_t sum_u = 0ULL;
        uint64_t sum_v = 0ULL;
        const uint32_t cnt_y = (uint32_t)(w * h);
        const uint32_t cnt_uv = (uint32_t)(uv_w * uv_h);

        for (size_t r = 0u; r < h; ++r) {
            const uint8_t *row = y_base + r * y_bpr;
            for (size_t c = 0u; c < w; ++c) {
                const uint8_t v = row[c];
                sum_y += v;
                hist[0][v]++;
            }
        }
        for (size_t r = 0u; r < uv_h; ++r) {
            const uint8_t *row = uv_base + r * uv_bpr;
            for (size_t c = 0u; c < uv_w; ++c) {
                const uint8_t u = row[2u * c];
                const uint8_t v = row[2u * c + 1u];
                sum_u += u;
                sum_v += v;
                hist[1][u]++;
                hist[2][v]++;
            }
        }

        PixelStats st;
        st.y_avg = (uint32_t)(sum_y / cnt_y);
        st.u_avg = (uint32_t)(sum_u / cnt_uv);
        st.v_avg = (uint32_t)(sum_v / cnt_uv);
        st.y_med = hist_median(hist[0], cnt_y);
        st.u_med = hist_median(hist[1], cnt_uv);
        st.v_med = hist_median(hist[2], cnt_uv);
        free(hist);

        if (out_stats) {
            *out_stats = st;
        }
        if (check_expect) {
            const uint32_t dy = (st.y_avg > exp_y) ? (st.y_avg - exp_y) : (exp_y - st.y_avg);
            const uint32_t du = (st.u_avg > exp_u) ? (st.u_avg - exp_u) : (exp_u - st.u_avg);
            const uint32_t dv = (st.v_avg > exp_v) ? (st.v_avg - exp_v) : (exp_v - st.v_avg);
            if (dy > tol || du > tol || dv > tol) {
                vt_log("ZIZHAN_VT_BENCH18: pixel mismatch got=(%u,%u,%u) exp=(%u,%u,%u)\n",
                       st.y_avg, st.u_avg, st.v_avg, exp_y, exp_u, exp_v);
                rc = -7;
                break;
            }
        } else {
            /* HEVC sanity: non-zero, non-0xA5 sentinel real decoded YUV plane */
            if (st.y_avg == 0u || st.y_avg == ZIZHAN_VPU_DEC_SENTINEL_BYTE) {
                rc = -8;
                break;
            }
        }
        rc = 0;
    } while (false);

    (void)CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
    return rc;
}

typedef struct {
    int check_h264_expect;
    int check_hevc_expect;
    uint32_t callbacks;
    uint32_t failures;
    PixelStats first_stats;
} VtCallbackCtx;

static void vt_decode_callback(void *decompressionOutputRefCon,
                               void *sourceFrameRefCon,
                               OSStatus status,
                               VTDecodeInfoFlags infoFlags,
                               CVImageBufferRef imageBuffer,
                               CMTime presentationTimeStamp,
                               CMTime presentationDuration) {
    (void)infoFlags;
    (void)presentationTimeStamp;
    (void)presentationDuration;
    VtCallbackCtx *ctx = (VtCallbackCtx *)decompressionOutputRefCon;
    const uintptr_t frame_idx = (uintptr_t)sourceFrameRefCon;
    if (!ctx) {
        return;
    }
    if (status != noErr || !imageBuffer) {
        vt_log("ZIZHAN_VT_BENCH18: callback error status=%d idx=%lu\n",
               (int)status, (unsigned long)frame_idx);
        ctx->failures++;
        return;
    }
    PixelStats st;
    memset(&st, 0, sizeof(st));
    int vrc = 0;
    if (ctx->check_h264_expect) {
        const ZizhanVpuTestFrameVec *vec = &kZizhanVpuH264MultiVecs[frame_idx % 8u];
        vrc = inspect_cvpixelbuffer_nv12(
            (CVPixelBufferRef)imageBuffer, vec->exp_y, vec->exp_u, vec->exp_v, 6u, 1, &st);
    } else if (ctx->check_hevc_expect) {
        /* Exact deterministic HEVC NV12 fingerprints: Au0=(82,104,152), Au1=(144,176,72) */
        const uint8_t exp_y = ((frame_idx & 1u) == 0u) ? 0x52u : 0x90u;
        const uint8_t exp_u = ((frame_idx & 1u) == 0u) ? 0x68u : 0xb0u;
        const uint8_t exp_v = ((frame_idx & 1u) == 0u) ? 0x98u : 0x48u;
        vrc = inspect_cvpixelbuffer_nv12(
            (CVPixelBufferRef)imageBuffer, exp_y, exp_u, exp_v, 6u, 1, &st);
    } else {
        vrc = inspect_cvpixelbuffer_nv12(
            (CVPixelBufferRef)imageBuffer, 0u, 0u, 0u, 0u, 0, &st);
    }
    if (vrc != 0) {
        ctx->failures++;
        return;
    }
    if (ctx->callbacks == 0u) {
        ctx->first_stats = st;
    }
    ctx->callbacks++;
}

static CFDictionaryRef create_hw_decoder_spec(void) {
    const void *keys[1] = {CFSTR("EnableHardwareAcceleratedVideoDecoder")};
    const void *vals[1] = {kCFBooleanTrue};
    return CFDictionaryCreate(
        kCFAllocatorDefault, keys, vals, 1,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
}

static CFDictionaryRef create_dest_attrs_bpr_align(int32_t bpr_align) {
    const int32_t pf = (int32_t)kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange;
    CFNumberRef n_pf = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &pf);
    CFNumberRef n_al = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &bpr_align);
    const void *keys[2] = {kCVPixelBufferPixelFormatTypeKey, kCVPixelBufferBytesPerRowAlignmentKey};
    const void *vals[2] = {n_pf, n_al};
    CFDictionaryRef d = CFDictionaryCreate(
        kCFAllocatorDefault, keys, vals, 2,
        &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
    if (n_pf) {
        CFRelease(n_pf);
    }
    if (n_al) {
        CFRelease(n_al);
    }
    return d;
}

static int verify_session_is_hw_accelerated(VTDecompressionSessionRef sess) {
    CFBooleanRef hw_val = NULL;
    const OSStatus st = VTSessionCopyProperty(
        sess,
        kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder,
        kCFAllocatorDefault,
        &hw_val);
    const int ok = (st == noErr && hw_val == kCFBooleanTrue) ? 1 : 0;
    if (hw_val) {
        CFRelease(hw_val);
    }
    return ok;
}

static int feed_sample_frame(VTDecompressionSessionRef sess,
                             CMVideoFormatDescriptionRef fmt,
                             const uint8_t *sample_bytes,
                             size_t sample_len,
                             uint32_t frame_idx,
                             VTDecodeFrameFlags decode_flags,
                             uint32_t *out_lat_us) {
    CMBlockBufferRef bb = NULL;
    CMSampleBufferRef sb = NULL;
    OSStatus st = CMBlockBufferCreateWithMemoryBlock(
        kCFAllocatorDefault,
        (void *)(uintptr_t)sample_bytes,
        sample_len,
        kCFAllocatorNull,
        NULL,
        0u,
        sample_len,
        0u,
        &bb);
    if (st != noErr || !bb) {
        return -1;
    }
    CMSampleTimingInfo timing;
    timing.duration = CMTimeMake(1, 30);
    timing.presentationTimeStamp = CMTimeMake((int64_t)frame_idx * 1000LL, 30000);
    timing.decodeTimeStamp = kCMTimeInvalid;

    st = CMSampleBufferCreateReady(
        kCFAllocatorDefault, bb, fmt, 1, 1, &timing, 1, &sample_len, &sb);
    CFRelease(bb);
    if (st != noErr || !sb) {
        return -1;
    }

    VTDecodeInfoFlags info_out = 0u;
    const uint64_t t0 = monotonic_us();
    st = VTDecompressionSessionDecodeFrame(
        sess, sb, decode_flags, (void *)(uintptr_t)frame_idx, &info_out);
    const uint64_t dt = monotonic_us() - t0;
    CFRelease(sb);
    if (out_lat_us) {
        *out_lat_us = (dt > 0xffffffffULL) ? 0xffffffffu : (uint32_t)dt;
    }
    if (st != noErr) {
        vt_log("ZIZHAN_VT_BENCH18: DecodeFrame error st=%d idx=%u\n", (int)st, frame_idx);
        return -1;
    }
    return 0;
}

static CMVideoFormatDescriptionRef create_h264_format_desc(void) {
    /* Extract SPS (offset 8, len 22) and PPS (offset 33, len 5) from kZizhanVpuSampleAvcC */
    const uint8_t *sps = kZizhanVpuSampleAvcC + 8u;
    const size_t sps_len = 22u;
    const uint8_t *pps = kZizhanVpuSampleAvcC + 33u;
    const size_t pps_len = 5u;
    const uint8_t *ptrs[2] = {sps, pps};
    const size_t sizes[2] = {sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(
        kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);
    if (st != noErr) {
        vt_log("ZIZHAN_VT_BENCH18: H.264 format desc failed st=%d\n", (int)st);
        return NULL;
    }
    return fmt;
}

static CMVideoFormatDescriptionRef create_hevc_format_desc(void) {
    /* Extract VPS (offset 28, len 24), SPS (offset 57, len 39), PPS (offset 101, len 7) */
    const uint8_t *vps = kZizhanVpuSampleHvcC + 28u;
    const size_t vps_len = 24u;
    const uint8_t *sps = kZizhanVpuSampleHvcC + 57u;
    const size_t sps_len = 39u;
    const uint8_t *pps = kZizhanVpuSampleHvcC + 101u;
    const size_t pps_len = 7u;
    const uint8_t *ptrs[3] = {vps, sps, pps};
    const size_t sizes[3] = {vps_len, sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(
        kCFAllocatorDefault, 3u, ptrs, sizes, 4, NULL, &fmt);
    if (st != noErr) {
        vt_log("ZIZHAN_VT_BENCH18: HEVC format desc failed st=%d\n", (int)st);
        return NULL;
    }
    return fmt;
}

static int run_h264_round(uint32_t total_frames,
                          int32_t force_bpr_align,
                          PixelStats *out_first,
                          uint32_t *out_p50_us,
                          uint32_t *out_p90_us) {
    const uint32_t aligned = (total_frames + 3u) & ~3u;
    uint32_t *lats = (uint32_t *)calloc(aligned, sizeof(uint32_t));
    if (!lats) {
        return -1;
    }
    CMVideoFormatDescriptionRef fmt = create_h264_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    CFDictionaryRef dest_attrs = (force_bpr_align > 0) ? create_dest_attrs_bpr_align(force_bpr_align) : NULL;

    VtCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.check_h264_expect = 1;

    VTDecompressionOutputCallbackRecord cb_rec;
    cb_rec.decompressionOutputCallback = vt_decode_callback;
    cb_rec.decompressionOutputRefCon = &cb_ctx;

    VTDecompressionSessionRef sess = NULL;
    int rc = -1;
    raise_jetsam_limit_mb(256u, 0);
    if (fmt && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt, spec, dest_attrs, &cb_rec, &sess);
        if (cst != noErr || sess == NULL) {
            vt_log("ZIZHAN_VT_BENCH18: H.264 VTDecompressionSessionCreate failed st=%d align=%d\n",
                   (int)cst, (int)force_bpr_align);
        } else {
            if (!verify_session_is_hw_accelerated(sess)) {
                vt_log("ZIZHAN_VT_BENCH18: H.264 session did NOT activate hardware decoder!\n");
            } else {
                int feed_err = 0;
                for (uint32_t f = 0u; f < aligned; ++f) {
                    const ZizhanVpuTestFrameVec *vec = &kZizhanVpuH264MultiVecs[f % 8u];
                    const VTDecodeFrameFlags fl =
                        (force_bpr_align == 0 && (f & 1u) == 1u)
                            ? kVTDecodeFrame_EnableAsynchronousDecompression
                            : 0u;
                    if (feed_sample_frame(sess, fmt, vec->avcc, vec->avcc_bytes, f, fl, &lats[f]) != 0) {
                        feed_err = 1;
                        break;
                    }
                }
                (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);
                if (!feed_err && cb_ctx.failures == 0u && cb_ctx.callbacks == aligned) {
                    qsort(lats, aligned, sizeof(uint32_t), cmp_u32);
                    if (out_first) {
                        *out_first = cb_ctx.first_stats;
                    }
                    if (out_p50_us) {
                        *out_p50_us = lats[aligned / 2u];
                    }
                    if (out_p90_us) {
                        *out_p90_us = lats[(aligned * 9u) / 10u];
                    }
                    rc = 0;
                } else {
                    vt_log("ZIZHAN_VT_BENCH18: H.264 round failed feed_err=%d cb=%u/%u fails=%u\n",
                           feed_err, cb_ctx.callbacks, aligned, cb_ctx.failures);
                }
            }
            VTDecompressionSessionInvalidate(sess);
            CFRelease(sess);
        }
    }

    if (dest_attrs) {
        CFRelease(dest_attrs);
    }
    if (spec) {
        CFRelease(spec);
    }
    if (fmt) {
        CFRelease(fmt);
    }
    free(lats);
    return rc;
}

static int run_hevc_round(uint32_t pairs_count, uint32_t *out_decoded) {
    CMVideoFormatDescriptionRef fmt = create_hevc_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    VtCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.check_hevc_expect = 1;

    VTDecompressionOutputCallbackRecord cb_rec;
    cb_rec.decompressionOutputCallback = vt_decode_callback;
    cb_rec.decompressionOutputRefCon = &cb_ctx;

    VTDecompressionSessionRef sess = NULL;
    int rc = -1;
    raise_jetsam_limit_mb(256u, 0);
    if (fmt && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
        if (cst != noErr || sess == NULL) {
            vt_log("ZIZHAN_VT_BENCH18: HEVC VTDecompressionSessionCreate failed st=%d\n", (int)cst);
        } else {
            if (!verify_session_is_hw_accelerated(sess)) {
                vt_log("ZIZHAN_VT_BENCH18: HEVC session did NOT activate hardware decoder!\n");
            } else {
                int feed_err = 0;
                const uint32_t total = pairs_count * 2u;
                for (uint32_t f = 0u; f < total; ++f) {
                    const uint8_t *au = ((f & 1u) == 0u) ? kZizhanVpuHevcAu0Hvcc : kZizhanVpuHevcAu1Hvcc;
                    const size_t au_len = ((f & 1u) == 0u)
                                              ? sizeof(kZizhanVpuHevcAu0Hvcc)
                                              : sizeof(kZizhanVpuHevcAu1Hvcc);
                    if (feed_sample_frame(sess, fmt, au, au_len, f, 0u, NULL) != 0) {
                        feed_err = 1;
                        break;
                    }
                }
                (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);
                if (!feed_err && cb_ctx.failures == 0u && cb_ctx.callbacks == total) {
                    if (out_decoded) {
                        *out_decoded = cb_ctx.callbacks;
                    }
                    rc = 0;
                } else {
                    vt_log("ZIZHAN_VT_BENCH18: HEVC round failed feed_err=%d cb=%u/%u fails=%u\n",
                           feed_err, cb_ctx.callbacks, total, cb_ctx.failures);
                }
            }
            VTDecompressionSessionInvalidate(sess);
            CFRelease(sess);
        }
    }
    if (spec) {
        CFRelease(spec);
    }
    if (fmt) {
        CFRelease(fmt);
    }
    return rc;
}

/* Verifies that a 4K (3840x2160) stream is declined by Iris2 hardware budget in dsta (-12910)
 * so 22H374 VideoToolbox either cleanly falls back to Apple's software decoder (st == noErr && !hw)
 * or returns an unsupported status code without waking VPU hardware or faulting SMMU. */
static int check_4k_sw_fallback_control(io_connect_t vpu_conn,
                                        const ZizhanVpuStatsOut *st_before) {
    /* libx264-generated & CoreMedia.framework-verified Baseline L5.1 3840x2160 SPS + PPS */
    static const uint8_t sps_4k[] = {
        0x67u, 0x42u, 0xc0u, 0x33u, 0xd9u, 0x00u, 0x3cu, 0x00u,
        0x43u, 0xecu, 0x04u, 0x40u, 0x00u, 0x00u, 0x03u, 0x00u,
        0x40u, 0x00u, 0x00u, 0x0cu, 0x83u, 0xc6u, 0x0cu, 0x92u
    };
    static const uint8_t pps_4k[] = {0x68u, 0xcbu, 0x83u, 0xcbu, 0x20u};
    const uint8_t *ptrs[2] = {sps_4k, pps_4k};
    const size_t sizes[2] = {sizeof(sps_4k), sizeof(pps_4k)};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus fmt_st = CMVideoFormatDescriptionCreateFromH264ParameterSets(
        kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);
    if (fmt_st != noErr || !fmt) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL 4K format description creation failed st=%d\n",
               (int)fmt_st);
        return -1;
    }
    CFDictionaryRef spec = create_hw_decoder_spec();
    VtCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    VTDecompressionOutputCallbackRecord cb_rec = {vt_decode_callback, &cb_ctx};
    VTDecompressionSessionRef sess = NULL;
    const OSStatus st = VTDecompressionSessionCreate(
        kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
    int sess_valid = 0;
    int hw = 0;
    if (sess != NULL) {
        sess_valid = 1;
        hw = verify_session_is_hw_accelerated(sess);
        VTDecompressionSessionInvalidate(sess);
        CFRelease(sess);
    }
    if (spec) {
        CFRelease(spec);
    }
    CFRelease(fmt);

    ZizhanVpuStatsOut st_after_4k;
    if (query_vpu_stats(vpu_conn, &st_after_4k) != 0) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL 4K post-stats query failed\n");
        return -1;
    }
    const int sw_fallback_ok = (st == noErr && sess_valid != 0 && hw == 0 &&
                                st_after_4k.hw_power_ons == st_before->hw_power_ons &&
                                st_after_4k.smmu_quarantined == 0u);
    const int reject_gate_ok = (st != noErr && hw == 0 &&
                                st_after_4k.hw_power_ons == st_before->hw_power_ons &&
                                st_after_4k.smmu_quarantined == 0u);
    if (!sw_fallback_ok && !reject_gate_ok) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL 4K gate st=%d sess=%d hw=%d ons=%u->%u quarantine=%u\n",
               (int)st, sess_valid, hw, st_before->hw_power_ons, st_after_4k.hw_power_ons,
               st_after_4k.smmu_quarantined);
        return -1;
    }
    vt_log("ZIZHAN_VT_BENCH18: 4K_GATE_DONE st=%d hw=%d ons=%u quarantine=%u\n",
           (int)st, hw, st_after_4k.hw_power_ons, st_after_4k.smmu_quarantined);
    return 0;
}

typedef struct {
    uint8_t tl_y, tl_u, tl_v;
    uint8_t mid_y, mid_u, mid_v;
    uint8_t br_y, br_u, br_v;
} MultiPointSample;

typedef struct {
    int is_hevc;
    volatile uint32_t callbacks;
    volatile uint32_t failures;
    MultiPointSample first_pts;
} Vt1080pCallbackCtx;

static void sample_nv12_point(const uint8_t *y_base,
                              size_t y_bpr,
                              const uint8_t *uv_base,
                              size_t uv_bpr,
                              size_t x,
                              size_t y,
                              uint8_t *out_y,
                              uint8_t *out_u,
                              uint8_t *out_v) {
    *out_y = y_base[y * y_bpr + x];
    const size_t uv_off = (y / 2u) * uv_bpr + (x / 2u) * 2u;
    *out_u = uv_base[uv_off];
    *out_v = uv_base[uv_off + 1u];
}

static int inspect_cvpixelbuffer_1080p(CVPixelBufferRef pb,
                                       const ZizhanVpu1080pFrameVec *exp,
                                       MultiPointSample *out_sample) {
    if (!pb || !exp) {
        return -1;
    }
    if (!CVPixelBufferGetIOSurface(pb)) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p CVPixelBuffer has NULL IOSurface!\n");
        return -2;
    }
    const OSType pf = CVPixelBufferGetPixelFormatType(pb);
    if (pf != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange &&
        pf != kCVPixelFormatType_420YpCbCr8BiPlanarFullRange) {
        return -3;
    }
    if (CVPixelBufferGetPlaneCount(pb) < 2u) {
        return -4;
    }
    if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return -5;
    }

    int rc = -6;
    do {
        const size_t w = CVPixelBufferGetWidthOfPlane(pb, 0u);
        const size_t h = CVPixelBufferGetHeightOfPlane(pb, 0u);
        const size_t y_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 0u);
        const size_t uv_w = CVPixelBufferGetWidthOfPlane(pb, 1u);
        const size_t uv_h = CVPixelBufferGetHeightOfPlane(pb, 1u);
        const size_t uv_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 1u);
        const uint8_t *y_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0u);
        const uint8_t *uv_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1u);
        if (!y_base || !uv_base || w != 1920u || h != 1080u ||
            uv_w != 960u || uv_h != 540u || y_bpr < 1920u || uv_bpr < 1920u) {
            vt_log("ZIZHAN_VT_BENCH18: 1080p plane geometry mismatch %zux%zu bpr=%zu/%zu\n",
                   w, h, y_bpr, uv_bpr);
            break;
        }
        MultiPointSample s;
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 64u, 64u, &s.tl_y, &s.tl_u, &s.tl_v);
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 960u, 540u, &s.mid_y, &s.mid_u, &s.mid_v);
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 1856u, 1016u, &s.br_y, &s.br_u, &s.br_v);
        if (out_sample) {
            *out_sample = s;
        }
        if (s.tl_y != exp->tl_y || s.tl_u != exp->tl_u || s.tl_v != exp->tl_v ||
            s.mid_y != exp->mid_y || s.mid_u != exp->mid_u || s.mid_v != exp->mid_v ||
            s.br_y != exp->br_y || s.br_u != exp->br_u || s.br_v != exp->br_v) {
            vt_log("ZIZHAN_VT_BENCH18: 1080p pixel mismatch got TL=(%u,%u,%u) C=(%u,%u,%u) BR=(%u,%u,%u) "
                   "exp TL=(%u,%u,%u) C=(%u,%u,%u) BR=(%u,%u,%u)\n",
                   s.tl_y, s.tl_u, s.tl_v, s.mid_y, s.mid_u, s.mid_v, s.br_y, s.br_u, s.br_v,
                   exp->tl_y, exp->tl_u, exp->tl_v, exp->mid_y, exp->mid_u, exp->mid_v,
                   exp->br_y, exp->br_u, exp->br_v);
            rc = -7;
            break;
        }
        rc = 0;
    } while (false);

    (void)CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
    return rc;
}

static void vt_1080p_decode_callback(void *decompressionOutputRefCon,
                                     void *sourceFrameRefCon,
                                     OSStatus status,
                                     VTDecodeInfoFlags infoFlags,
                                     CVImageBufferRef imageBuffer,
                                     CMTime presentationTimeStamp,
                                     CMTime presentationDuration) {
    (void)infoFlags;
    (void)presentationTimeStamp;
    (void)presentationDuration;
    Vt1080pCallbackCtx *ctx = (Vt1080pCallbackCtx *)decompressionOutputRefCon;
    const uintptr_t frame_idx = (uintptr_t)sourceFrameRefCon;
    if (!ctx) {
        return;
    }
    if (status != noErr || !imageBuffer) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p callback error status=%d idx=%lu hevc=%d\n",
               (int)status, (unsigned long)frame_idx, ctx->is_hevc);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }
    const ZizhanVpu1080pFrameVec *vec = ctx->is_hevc
                                            ? &kZizhanVpuHevc_1080pVecs[frame_idx % 4u]
                                            : &kZizhanVpuH264_1080pVecs[frame_idx % 4u];
    MultiPointSample samp;
    memset(&samp, 0, sizeof(samp));
    if (inspect_cvpixelbuffer_1080p((CVPixelBufferRef)imageBuffer, vec, &samp) != 0) {
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }
    const uint32_t prev = __atomic_fetch_add(&ctx->callbacks, 1u, __ATOMIC_RELEASE);
    if (prev == 0u) {
        ctx->first_pts = samp;
    }
}

static CMVideoFormatDescriptionRef create_h264_1080p_format_desc(void) {
    /* Extract SPS (offset 8, len 24) and PPS (offset 35, len 5) from kZizhanVpu1080pAvcC */
    const uint8_t *sps = kZizhanVpu1080pAvcC + 8u;
    const size_t sps_len = 24u;
    const uint8_t *pps = kZizhanVpu1080pAvcC + 35u;
    const size_t pps_len = 5u;
    const uint8_t *ptrs[2] = {sps, pps};
    const size_t sizes[2] = {sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(
        kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);
    if (st != noErr || !fmt) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p H.264 format desc failed st=%d\n", (int)st);
        return NULL;
    }
    const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);
    if (dim.width != 1920 || dim.height != 1080) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p H.264 bad dims %dx%d\n", (int)dim.width, (int)dim.height);
        CFRelease(fmt);
        return NULL;
    }
    return fmt;
}

static CMVideoFormatDescriptionRef create_hevc_1080p_format_desc(void) {
    /* Extract VPS (offset 28, len 24), SPS (offset 57, len 41), PPS (offset 103, len 6) */
    const uint8_t *vps = kZizhanVpu1080pHvcC + 28u;
    const size_t vps_len = 24u;
    const uint8_t *sps = kZizhanVpu1080pHvcC + 57u;
    const size_t sps_len = 41u;
    const uint8_t *pps = kZizhanVpu1080pHvcC + 103u;
    const size_t pps_len = 6u;
    const uint8_t *ptrs[3] = {vps, sps, pps};
    const size_t sizes[3] = {vps_len, sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(
        kCFAllocatorDefault, 3u, ptrs, sizes, 4, NULL, &fmt);
    if (st != noErr || !fmt) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p HEVC format desc failed st=%d\n", (int)st);
        return NULL;
    }
    const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);
    if (dim.width != 1920 || dim.height != 1080) {
        vt_log("ZIZHAN_VT_BENCH18: 1080p HEVC bad dims %dx%d\n", (int)dim.width, (int)dim.height);
        CFRelease(fmt);
        return NULL;
    }
    return fmt;
}

static int run_1080p_round(int is_hevc,
                           uint32_t total_frames,
                           MultiPointSample *out_first,
                           uint32_t *out_p50_us,
                           uint32_t *out_p90_us,
                           uint32_t *out_fps_x10) {
    if (total_frames == 0u || (total_frames & 3u) != 0u) {
        return -1;
    }
    uint32_t *lats = (uint32_t *)calloc(total_frames, sizeof(uint32_t));
    if (!lats) {
        return -1;
    }
    CMVideoFormatDescriptionRef fmt = is_hevc
                                          ? create_hevc_1080p_format_desc()
                                          : create_h264_1080p_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    Vt1080pCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.is_hevc = is_hevc;
    VTDecompressionOutputCallbackRecord cb_rec = {vt_1080p_decode_callback, &cb_ctx};

    VTDecompressionSessionRef sess = NULL;
    int rc = -1;
    raise_jetsam_limit_mb(256u, 0);
    if (fmt && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
        if (cst != noErr || sess == NULL) {
            vt_log("ZIZHAN_VT_BENCH18: 1080p %s SessionCreate failed st=%d\n",
                   is_hevc ? "HEVC" : "H.264", (int)cst);
        } else {
            if (!verify_session_is_hw_accelerated(sess)) {
                vt_log("ZIZHAN_VT_BENCH18: 1080p %s did NOT activate hardware decoder!\n",
                       is_hevc ? "HEVC" : "H.264");
            } else {
                int feed_err = 0;
                const uint64_t wall_t0 = monotonic_us();
                for (uint32_t f = 0u; f < total_frames; ++f) {
                    const ZizhanVpu1080pFrameVec *vec =
                        is_hevc ? &kZizhanVpuHevc_1080pVecs[f % 4u]
                                : &kZizhanVpuH264_1080pVecs[f % 4u];
                    const VTDecodeFrameFlags fl =
                        ((f & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
                    if (feed_sample_frame(sess, fmt, vec->sample, vec->sample_bytes, f, fl, &lats[f]) != 0) {
                        feed_err = 1;
                        break;
                    }
                }
                (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);
                const uint64_t wall_dt = monotonic_us() - wall_t0;
                const uint32_t got_cb = __atomic_load_n(&cb_ctx.callbacks, __ATOMIC_ACQUIRE);
                const uint32_t got_fail = __atomic_load_n(&cb_ctx.failures, __ATOMIC_ACQUIRE);
                if (!feed_err && got_fail == 0u && got_cb == total_frames) {
                    qsort(lats, total_frames, sizeof(uint32_t), cmp_u32);
                    if (out_first) {
                        *out_first = cb_ctx.first_pts;
                    }
                    if (out_p50_us) {
                        *out_p50_us = lats[total_frames / 2u];
                    }
                    if (out_p90_us) {
                        *out_p90_us = lats[(total_frames * 9u) / 10u];
                    }
                    if (out_fps_x10) {
                        const uint64_t safe_dt = (wall_dt > 0ULL) ? wall_dt : 1ULL;
                        *out_fps_x10 = (uint32_t)(((uint64_t)total_frames * 10000000ULL) / safe_dt);
                    }
                    rc = 0;
                } else {
                    vt_log("ZIZHAN_VT_BENCH18: 1080p %s failed feed=%d cb=%u/%u fails=%u\n",
                           is_hevc ? "HEVC" : "H.264", feed_err, got_cb, total_frames, got_fail);
                }
            }
            VTDecompressionSessionInvalidate(sess);
            CFRelease(sess);
        }
    }
    if (spec) {
        CFRelease(spec);
    }
    if (fmt) {
        CFRelease(fmt);
    }
    free(lats);
    return rc;
}

typedef struct {
    pthread_mutex_t mu;
    pthread_cond_t cv;
    uint32_t opened_count;
    uint32_t decoded_count;
    int go_decode;
    int abort_all;
    int allow_close_a;
    int a_closed;
    int allow_close_b;
} ConcurrentCoord;

typedef struct {
    ConcurrentCoord *coord;
    int is_hevc;
    uint32_t frames;
    int thread_rc;
    uint32_t callbacks;
    uint32_t failures;
} ConcurrentWorkerArg;

static void *concurrent_decode_worker(void *raw_arg) {
    ConcurrentWorkerArg *arg = (ConcurrentWorkerArg *)raw_arg;
    ConcurrentCoord *c = arg->coord;
    arg->thread_rc = -1;

    CMVideoFormatDescriptionRef fmt = arg->is_hevc
                                          ? create_hevc_1080p_format_desc()
                                          : create_h264_1080p_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    Vt1080pCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.is_hevc = arg->is_hevc;
    VTDecompressionOutputCallbackRecord cb_rec = {vt_1080p_decode_callback, &cb_ctx};
    VTDecompressionSessionRef sess = NULL;

    int open_ok = 0;
    if (fmt && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
        if (cst == noErr && sess != NULL && verify_session_is_hw_accelerated(sess)) {
            open_ok = 1;
        } else {
            vt_log("ZIZHAN_VT_BENCH18: concurrent %s open failed st=%d sess=%p\n",
                   arg->is_hevc ? "HEVC" : "H.264", (int)cst, (const void *)sess);
        }
    }

    pthread_mutex_lock(&c->mu);
    if (!open_ok) {
        c->abort_all = 1;
    } else {
        c->opened_count++;
    }
    pthread_cond_broadcast(&c->cv);
    while (!c->go_decode && !c->abort_all) {
        pthread_cond_wait(&c->cv, &c->mu);
    }
    const int abort_now = c->abort_all;
    pthread_mutex_unlock(&c->mu);

    if (!abort_now && open_ok) {
        int feed_err = 0;
        for (uint32_t f = 0u; f < arg->frames; ++f) {
            const ZizhanVpu1080pFrameVec *vec =
                arg->is_hevc ? &kZizhanVpuHevc_1080pVecs[f % 4u]
                             : &kZizhanVpuH264_1080pVecs[f % 4u];
            const VTDecodeFrameFlags fl =
                ((f & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
            if (feed_sample_frame(sess, fmt, vec->sample, vec->sample_bytes, f, fl, NULL) != 0) {
                feed_err = 1;
                break;
            }
        }
        (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);
        arg->callbacks = __atomic_load_n(&cb_ctx.callbacks, __ATOMIC_ACQUIRE);
        arg->failures = __atomic_load_n(&cb_ctx.failures, __ATOMIC_ACQUIRE);

        pthread_mutex_lock(&c->mu);
        if (feed_err || arg->failures != 0u || arg->callbacks != arg->frames) {
            c->abort_all = 1;
        } else {
            arg->thread_rc = 0;
        }
        c->decoded_count++;
        pthread_cond_broadcast(&c->cv);

        if (!arg->is_hevc) {
            while (!c->allow_close_a && !c->abort_all) {
                pthread_cond_wait(&c->cv, &c->mu);
            }
        } else {
            while (!c->allow_close_b && !c->abort_all) {
                pthread_cond_wait(&c->cv, &c->mu);
            }
        }
        pthread_mutex_unlock(&c->mu);
    }

    if (sess) {
        VTDecompressionSessionInvalidate(sess);
        CFRelease(sess);
        sess = NULL;
    }

    if (!arg->is_hevc) {
        pthread_mutex_lock(&c->mu);
        c->a_closed = 1;
        pthread_cond_broadcast(&c->cv);
        pthread_mutex_unlock(&c->mu);
    }

    if (spec) {
        CFRelease(spec);
    }
    if (fmt) {
        CFRelease(fmt);
    }
    return NULL;
}

static int run_concurrent_1080p_stage(io_connect_t vpu_conn,
                                      uint32_t frames_per_session,
                                      ZizhanVpuStatsOut *out_final_stats) {
    raise_jetsam_limit_mb(256u, 0);
    ZizhanVpuStatsOut st_pre;
    if (query_vpu_stats(vpu_conn, &st_pre) != 0) {
        return -1;
    }

    ConcurrentCoord coord;
    memset(&coord, 0, sizeof(coord));
    if (pthread_mutex_init(&coord.mu, NULL) != 0) {
        return -1;
    }
    if (pthread_cond_init(&coord.cv, NULL) != 0) {
        pthread_mutex_destroy(&coord.mu);
        return -1;
    }

    ConcurrentWorkerArg arg_a = {&coord, 0 /* H.264 */, frames_per_session, -1, 0u, 0u};
    ConcurrentWorkerArg arg_b = {&coord, 1 /* HEVC */, frames_per_session, -1, 0u, 0u};
    pthread_t th_a;
    pthread_t th_b;
    if (pthread_create(&th_a, NULL, concurrent_decode_worker, &arg_a) != 0) {
        pthread_cond_destroy(&coord.cv);
        pthread_mutex_destroy(&coord.mu);
        return -1;
    }
    if (pthread_create(&th_b, NULL, concurrent_decode_worker, &arg_b) != 0) {
        pthread_mutex_lock(&coord.mu);
        coord.abort_all = 1;
        pthread_cond_broadcast(&coord.cv);
        pthread_mutex_unlock(&coord.mu);
        (void)pthread_join(th_a, NULL);
        pthread_cond_destroy(&coord.cv);
        pthread_mutex_destroy(&coord.mu);
        return -1;
    }

    int rc = -1;
    do {
        /* 1. Wait until BOTH 1080p sessions (H.264 + HEVC) are open simultaneously */
        pthread_mutex_lock(&coord.mu);
        while (coord.opened_count < 2u && !coord.abort_all) {
            pthread_cond_wait(&coord.cv, &coord.mu);
        }
        const int open_aborted = coord.abort_all;
        pthread_mutex_unlock(&coord.mu);
        if (open_aborted) {
            break;
        }

        ZizhanVpuStatsOut st_both_open;
        if (query_vpu_stats(vpu_conn, &st_both_open) != 0 ||
            st_both_open.pm_state != ZIZHAN_VPU_PM_ACTIVE ||
            st_both_open.active_sessions != 2u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL concurrent open pm=%u active=%u (expected 2)\n",
                   st_both_open.pm_state, st_both_open.active_sessions);
            break;
        }

        /* 2. Release barrier so Thread A (H.264) and Thread B (HEVC) decode concurrently */
        pthread_mutex_lock(&coord.mu);
        coord.go_decode = 1;
        pthread_cond_broadcast(&coord.cv);
        while (coord.decoded_count < 2u && !coord.abort_all) {
            pthread_cond_wait(&coord.cv, &coord.mu);
        }
        const int dec_aborted = coord.abort_all;
        pthread_mutex_unlock(&coord.mu);
        if (dec_aborted) {
            break;
        }

        /* 3. Close Session A (H.264) FIRST while keeping Session B (HEVC) alive past 1500 ms */
        pthread_mutex_lock(&coord.mu);
        coord.allow_close_a = 1;
        pthread_cond_broadcast(&coord.cv);
        while (!coord.a_closed && !coord.abort_all) {
            pthread_cond_wait(&coord.cv, &coord.mu);
        }
        pthread_mutex_unlock(&coord.mu);

        usleep(1650u * 1000u); /* > 1500 ms idle window: VPU MUST remain PM_ACTIVE for Session B! */
        ZizhanVpuStatsOut st_mid;
        if (query_vpu_stats(vpu_conn, &st_mid) != 0 ||
            st_mid.pm_state != ZIZHAN_VPU_PM_ACTIVE ||
            st_mid.active_sessions != 1u ||
            st_mid.idle_timer_armed != 0u ||
            st_mid.hw_power_offs != st_both_open.hw_power_offs) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL premature power-off on 1st session close! "
                   "pm=%u active=%u timer=%u offs=%u->%u\n",
                   st_mid.pm_state, st_mid.active_sessions, st_mid.idle_timer_armed,
                   st_both_open.hw_power_offs, st_mid.hw_power_offs);
            break;
        }

        /* 4. Now close Session B (HEVC) and wait 2200 ms (> 1500 ms) for Step 10 PM_OFF */
        pthread_mutex_lock(&coord.mu);
        coord.allow_close_b = 1;
        pthread_cond_broadcast(&coord.cv);
        pthread_mutex_unlock(&coord.mu);

        (void)pthread_join(th_a, NULL);
        (void)pthread_join(th_b, NULL);
        th_a = (pthread_t)0;
        th_b = (pthread_t)0;

        if (arg_a.thread_rc != 0 || arg_b.thread_rc != 0) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL concurrent worker rc=(%d,%d) cb=(%u,%u) fail=(%u,%u)\n",
                   arg_a.thread_rc, arg_b.thread_rc, arg_a.callbacks, arg_b.callbacks,
                   arg_a.failures, arg_b.failures);
            break;
        }

        usleep(2200u * 1000u);
        ZizhanVpuStatsOut st_off;
        if (query_vpu_stats(vpu_conn, &st_off) != 0) {
            break;
        }
        const uint64_t expected_zc = (uint64_t)frames_per_session * 2ULL;
        const uint64_t zc_delta = st_off.zero_copy_frames - st_pre.zero_copy_frames;
        if (zc_delta != expected_zc ||
            st_off.pm_state != ZIZHAN_VPU_PM_OFF ||
            st_off.active_sessions != 0u ||
            st_off.sleep_busy != 0u ||
            st_off.pas_shutdown_x0 != 0 ||
            (st_off.last_smmu_fsr & 0xc00001feu) != 0u ||
            st_off.smmu_quarantined != 0u ||
            st_off.autosuspend_offs <= st_mid.autosuspend_offs) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL concurrent post-PM_OFF zc=%" PRIu64 "/%" PRIu64
                   " pm=%u active=%u busy=%u pas=%" PRId64 " fsr=0x%x q=%u auto=%u->%u\n",
                   zc_delta, expected_zc, st_off.pm_state, st_off.active_sessions,
                   st_off.sleep_busy, st_off.pas_shutdown_x0, st_off.last_smmu_fsr,
                   st_off.smmu_quarantined, st_mid.autosuspend_offs, st_off.autosuspend_offs);
            break;
        }

        vt_log("ZIZHAN_VT_BENCH18: CONCURRENT_DONE h264_1080p=%u hevc_1080p=%u zc_delta=%" PRIu64
               " mid_active=%u mid_pm=%u pm_state=%u pas_x0=%" PRId64 " fsr=0x%x q=%u\n",
               frames_per_session, frames_per_session, zc_delta,
               st_mid.active_sessions, st_mid.pm_state, st_off.pm_state,
               st_off.pas_shutdown_x0, st_off.last_smmu_fsr, st_off.smmu_quarantined);
        if (out_final_stats) {
            *out_final_stats = st_off;
        }
        rc = 0;
    } while (false);

    if (th_a != (pthread_t)0 || th_b != (pthread_t)0) {
        pthread_mutex_lock(&coord.mu);
        coord.abort_all = 1;
        coord.allow_close_a = 1;
        coord.allow_close_b = 1;
        pthread_cond_broadcast(&coord.cv);
        pthread_mutex_unlock(&coord.mu);
        if (th_a != (pthread_t)0) {
            (void)pthread_join(th_a, NULL);
        }
        if (th_b != (pthread_t)0) {
            (void)pthread_join(th_b, NULL);
        }
    }
    pthread_cond_destroy(&coord.cv);
    pthread_mutex_destroy(&coord.mu);
    return rc;
}

static CMVideoFormatDescriptionRef create_h264_720p_bframe_format_desc(void) {
    /* Extract SPS (offset 8, len 25) and PPS (offset 36, len 6) from kZizhanVpu720pBframeAvcC */
    const uint8_t *sps = kZizhanVpu720pBframeAvcC + 8u;
    const size_t sps_len = 25u;
    const uint8_t *pps = kZizhanVpu720pBframeAvcC + 36u;
    const size_t pps_len = 6u;
    const uint8_t *ptrs[2] = {sps, pps};
    const size_t sizes[2] = {sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromH264ParameterSets(
        kCFAllocatorDefault, 2u, ptrs, sizes, 4, &fmt);
    if (st != noErr || !fmt) {
        vt_log("ZIZHAN_VT_BENCH18: 720p H.264 B-frame format desc failed st=%d\n", (int)st);
        return NULL;
    }
    const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);
    if (dim.width != 1280 || dim.height != 720) {
        vt_log("ZIZHAN_VT_BENCH18: 720p H.264 bad dims %dx%d\n", (int)dim.width, (int)dim.height);
        CFRelease(fmt);
        return NULL;
    }
    return fmt;
}

static CMVideoFormatDescriptionRef create_hevc_720p_bframe_format_desc(void) {
    /* Extract VPS (offset 28, len 24), SPS (offset 57, len 42), PPS (offset 104, len 6) */
    const uint8_t *vps = kZizhanVpu720pBframeHvcC + 28u;
    const size_t vps_len = 24u;
    const uint8_t *sps = kZizhanVpu720pBframeHvcC + 57u;
    const size_t sps_len = 42u;
    const uint8_t *pps = kZizhanVpu720pBframeHvcC + 104u;
    const size_t pps_len = 6u;
    const uint8_t *ptrs[3] = {vps, sps, pps};
    const size_t sizes[3] = {vps_len, sps_len, pps_len};
    CMVideoFormatDescriptionRef fmt = NULL;
    const OSStatus st = CMVideoFormatDescriptionCreateFromHEVCParameterSets(
        kCFAllocatorDefault, 3u, ptrs, sizes, 4, NULL, &fmt);
    if (st != noErr || !fmt) {
        vt_log("ZIZHAN_VT_BENCH18: 720p HEVC B-frame format desc failed st=%d\n", (int)st);
        return NULL;
    }
    const CMVideoDimensions dim = CMVideoFormatDescriptionGetDimensions(fmt);
    if (dim.width != 1280 || dim.height != 720) {
        vt_log("ZIZHAN_VT_BENCH18: 720p HEVC bad dims %dx%d\n", (int)dim.width, (int)dim.height);
        CFRelease(fmt);
        return NULL;
    }
    return fmt;
}

static int inspect_cvpixelbuffer_720p(CVPixelBufferRef pb,
                                      const ZizhanVpu1080pFrameVec *exp,
                                      MultiPointSample *out_sample) {
    if (!pb || !exp) {
        return -1;
    }
    if (!CVPixelBufferGetIOSurface(pb)) {
        vt_log("ZIZHAN_VT_BENCH18: 720p CVPixelBuffer has NULL IOSurface!\n");
        return -2;
    }
    const OSType pf = CVPixelBufferGetPixelFormatType(pb);
    if (pf != kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange &&
        pf != kCVPixelFormatType_420YpCbCr8BiPlanarFullRange) {
        return -3;
    }
    if (CVPixelBufferGetPlaneCount(pb) < 2u) {
        return -4;
    }
    if (CVPixelBufferLockBaseAddress(pb, kCVPixelBufferLock_ReadOnly) != kCVReturnSuccess) {
        return -5;
    }

    int rc = -6;
    do {
        const size_t w = CVPixelBufferGetWidthOfPlane(pb, 0u);
        const size_t h = CVPixelBufferGetHeightOfPlane(pb, 0u);
        const size_t y_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 0u);
        const size_t uv_w = CVPixelBufferGetWidthOfPlane(pb, 1u);
        const size_t uv_h = CVPixelBufferGetHeightOfPlane(pb, 1u);
        const size_t uv_bpr = CVPixelBufferGetBytesPerRowOfPlane(pb, 1u);
        const uint8_t *y_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 0u);
        const uint8_t *uv_base = (const uint8_t *)CVPixelBufferGetBaseAddressOfPlane(pb, 1u);
        if (!y_base || !uv_base || w != 1280u || h != 720u ||
            uv_w != 640u || uv_h != 360u || y_bpr < 1280u || uv_bpr < 1280u) {
            vt_log("ZIZHAN_VT_BENCH18: 720p plane geometry mismatch %zux%zu bpr=%zu/%zu\n",
                   w, h, y_bpr, uv_bpr);
            break;
        }
        MultiPointSample s;
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 64u, 64u, &s.tl_y, &s.tl_u, &s.tl_v);
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 640u, 360u, &s.mid_y, &s.mid_u, &s.mid_v);
        sample_nv12_point(y_base, y_bpr, uv_base, uv_bpr, 1216u, 656u, &s.br_y, &s.br_u, &s.br_v);
        if (out_sample) {
            *out_sample = s;
        }
        if (s.tl_y != exp->tl_y || s.tl_u != exp->tl_u || s.tl_v != exp->tl_v ||
            s.mid_y != exp->mid_y || s.mid_u != exp->mid_u || s.mid_v != exp->mid_v ||
            s.br_y != exp->br_y || s.br_u != exp->br_u || s.br_v != exp->br_v) {
            vt_log("ZIZHAN_VT_BENCH18: 720p pixel mismatch got TL=(%u,%u,%u) C=(%u,%u,%u) BR=(%u,%u,%u) "
                   "exp TL=(%u,%u,%u) C=(%u,%u,%u) BR=(%u,%u,%u)\n",
                   s.tl_y, s.tl_u, s.tl_v, s.mid_y, s.mid_u, s.mid_v, s.br_y, s.br_u, s.br_v,
                   exp->tl_y, exp->tl_u, exp->tl_v, exp->mid_y, exp->mid_u, exp->mid_v,
                   exp->br_y, exp->br_u, exp->br_v);
            rc = -7;
            break;
        }
        rc = 0;
    } while (false);

    (void)CVPixelBufferUnlockBaseAddress(pb, kCVPixelBufferLock_ReadOnly);
    return rc;
}

static int feed_timed_sample_frame(VTDecompressionSessionRef sess,
                                   CMVideoFormatDescriptionRef fmt,
                                   const uint8_t *sample_bytes,
                                   size_t sample_len,
                                   int64_t pts_ticks_30k,
                                   int64_t dts_ticks_30k,
                                   VTDecodeFrameFlags decode_flags,
                                   uintptr_t refcon) {
    CMBlockBufferRef bb = NULL;
    CMSampleBufferRef sb = NULL;
    OSStatus st = CMBlockBufferCreateWithMemoryBlock(
        kCFAllocatorDefault,
        (void *)(uintptr_t)sample_bytes,
        sample_len,
        kCFAllocatorNull,
        NULL,
        0u,
        sample_len,
        0u,
        &bb);
    if (st != noErr || !bb) {
        return -1;
    }
    CMSampleTimingInfo timing;
    timing.duration = CMTimeMake(1000, 30000);
    timing.presentationTimeStamp = CMTimeMake(pts_ticks_30k, 30000);
    timing.decodeTimeStamp = (dts_ticks_30k >= 0LL)
                                 ? CMTimeMake(dts_ticks_30k, 30000)
                                 : kCMTimeInvalid;

    st = CMSampleBufferCreateReady(
        kCFAllocatorDefault, bb, fmt, 1, 1, &timing, 1, &sample_len, &sb);
    CFRelease(bb);
    if (st != noErr || !sb) {
        return -1;
    }

    VTDecodeInfoFlags info_out = 0u;
    st = VTDecompressionSessionDecodeFrame(
        sess, sb, decode_flags, (void *)refcon, &info_out);
    CFRelease(sb);
    if (st != noErr) {
        vt_log("ZIZHAN_VT_BENCH18: Timed DecodeFrame error st=%d ref=0x%lx\n",
               (int)st, (unsigned long)refcon);
        return -1;
    }
    return 0;
}

#define ZIZHAN_BFRAME_REF_DO_NOT_OUTPUT 0x40000000u

typedef struct {
    uint32_t expected_total;
    volatile uint32_t callbacks;
    volatile uint32_t dropped_callbacks;
    volatile uint32_t reordered_callbacks;
    volatile uint32_t failures;
    volatile uint32_t seen_pts_mask;
    int32_t last_disp_idx;
} VtBframeCallbackCtx;

static void vt_bframe_decode_callback(void *decompressionOutputRefCon,
                                      void *sourceFrameRefCon,
                                      OSStatus status,
                                      VTDecodeInfoFlags infoFlags,
                                      CVImageBufferRef imageBuffer,
                                      CMTime presentationTimeStamp,
                                      CMTime presentationDuration) {
    (void)presentationDuration;
    VtBframeCallbackCtx *ctx = (VtBframeCallbackCtx *)decompressionOutputRefCon;
    const uintptr_t ref = (uintptr_t)sourceFrameRefCon;
    if (!ctx) {
        return;
    }
    if ((ref & ZIZHAN_BFRAME_REF_DO_NOT_OUTPUT) != 0u) {
        if (status != noErr || imageBuffer != NULL ||
            (infoFlags & kVTDecodeInfo_FrameDropped) == 0u) {
            vt_log("ZIZHAN_VT_BENCH18: B-frame DoNotOutput mismatch st=%d img=%p flags=0x%x\n",
                   (int)status, (const void *)imageBuffer, (unsigned)infoFlags);
            (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
            return;
        }
        (void)__atomic_add_fetch(&ctx->dropped_callbacks, 1u, __ATOMIC_RELEASE);
        return;
    }

    if (status != noErr || !imageBuffer || !CMTIME_IS_NUMERIC(presentationTimeStamp) ||
        presentationTimeStamp.timescale <= 0) {
        vt_log("ZIZHAN_VT_BENCH18: B-frame callback error st=%d img=%p\n",
               (int)status, (const void *)imageBuffer);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }

    const int64_t ticks_30k =
        (presentationTimeStamp.value * 30000LL) / (int64_t)presentationTimeStamp.timescale;
    if (ticks_30k < 1000LL || (ticks_30k % 1000LL) != 0LL) {
        vt_log("ZIZHAN_VT_BENCH18: B-frame unexpected PTS ticks=%" PRId64 "\n", ticks_30k);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }
    const uint32_t disp_idx = (uint32_t)(ticks_30k / 1000LL) - 1u;
    if (disp_idx >= ctx->expected_total || disp_idx >= 31u) {
        vt_log("ZIZHAN_VT_BENCH18: B-frame disp_idx=%u out of range %u\n",
               disp_idx, ctx->expected_total);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }

    const uint32_t bit = (1u << disp_idx);
    const uint32_t prev_mask = __atomic_fetch_or(&ctx->seen_pts_mask, bit, __ATOMIC_ACQ_REL);
    if ((prev_mask & bit) != 0u) {
        vt_log("ZIZHAN_VT_BENCH18: duplicate B-frame PTS disp_idx=%u\n", disp_idx);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }

    /* Look up expected 3-band pixel fingerprint strictly by presentationTimeStamp display index! */
    const ZizhanVpu1080pFrameVec *exp = &kZizhanVpu720pBframeDisplayExp[disp_idx % 6u];
    if (inspect_cvpixelbuffer_720p((CVPixelBufferRef)imageBuffer, exp, NULL) != 0) {
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }

    if ((int32_t)disp_idx < ctx->last_disp_idx) {
        (void)__atomic_add_fetch(&ctx->reordered_callbacks, 1u, __ATOMIC_RELAXED);
    }
    ctx->last_disp_idx = (int32_t)disp_idx;
    (void)__atomic_add_fetch(&ctx->callbacks, 1u, __ATOMIC_RELEASE);
}

static int run_bframe_round(int is_hevc,
                            int test_preroll_drop,
                            uint32_t *out_reordered) {
    const uint32_t gops = test_preroll_drop ? 1u : 2u;
    const uint32_t total_frames = gops * 6u;
    CMVideoFormatDescriptionRef fmt = is_hevc
                                          ? create_hevc_720p_bframe_format_desc()
                                          : create_h264_720p_bframe_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    VtBframeCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.expected_total = total_frames;
    cb_ctx.last_disp_idx = -1;
    VTDecompressionOutputCallbackRecord cb_rec = {vt_bframe_decode_callback, &cb_ctx};

    VTDecompressionSessionRef sess = NULL;
    int rc = -1;
    raise_jetsam_limit_mb(256u, 0);
    if (fmt && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
        if (cst != noErr || sess == NULL) {
            vt_log("ZIZHAN_VT_BENCH18: 720p B-frame %s SessionCreate failed st=%d\n",
                   is_hevc ? "HEVC" : "H.264", (int)cst);
        } else if (!verify_session_is_hw_accelerated(sess)) {
            vt_log("ZIZHAN_VT_BENCH18: 720p B-frame %s did NOT activate hardware decoder!\n",
                   is_hevc ? "HEVC" : "H.264");
        } else {
            int feed_err = 0;
            for (uint32_t g = 0u; g < gops && !feed_err; ++g) {
                for (uint32_t i = 0u; i < 6u; ++i) {
                    const ZizhanVpuBframeVec *vec = is_hevc
                                                        ? &kZizhanVpuHevc_720pBframeVecs[i]
                                                        : &kZizhanVpuH264_720pBframeVecs[i];
                    const uint32_t pts_idx = g * 6u + vec->pts_idx;
                    const uint32_t dts_idx = g * 6u + vec->dts_idx;
                    const int64_t pts_ticks = ((int64_t)pts_idx + 1LL) * 1000LL;
                    const int64_t dts_ticks = (int64_t)dts_idx * 1000LL;
                    VTDecodeFrameFlags fl =
                        ((dts_idx & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
                    uintptr_t ref = (uintptr_t)pts_idx;
                    if (test_preroll_drop && i == 2u /* B1, disp_idx = 1 */) {
                        fl |= kVTDecodeFrame_DoNotOutputFrame;
                        ref |= ZIZHAN_BFRAME_REF_DO_NOT_OUTPUT;
                    }
                    if (feed_timed_sample_frame(
                            sess, fmt, vec->sample, vec->sample_bytes,
                            pts_ticks, dts_ticks, fl, ref) != 0) {
                        feed_err = 1;
                        break;
                    }
                }
            }
            (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);
            const uint32_t got_cb = __atomic_load_n(&cb_ctx.callbacks, __ATOMIC_ACQUIRE);
            const uint32_t got_drop = __atomic_load_n(&cb_ctx.dropped_callbacks, __ATOMIC_ACQUIRE);
            const uint32_t got_fail = __atomic_load_n(&cb_ctx.failures, __ATOMIC_ACQUIRE);
            const uint32_t got_mask = __atomic_load_n(&cb_ctx.seen_pts_mask, __ATOMIC_ACQUIRE);
            const uint32_t got_reord = __atomic_load_n(&cb_ctx.reordered_callbacks, __ATOMIC_ACQUIRE);
            const uint32_t exp_cb = test_preroll_drop ? 5u : 12u;
            const uint32_t exp_drop = test_preroll_drop ? 1u : 0u;
            const uint32_t exp_mask = test_preroll_drop ? 0x3du : 0xfffu;
            const uint32_t min_reord = test_preroll_drop ? 1u : 4u;
            if (!feed_err && got_fail == 0u && got_cb == exp_cb &&
                got_drop == exp_drop && got_mask == exp_mask && got_reord >= min_reord) {
                if (out_reordered) {
                    *out_reordered = got_reord;
                }
                rc = 0;
            } else {
                vt_log("ZIZHAN_VT_BENCH18: B-frame %s preroll=%d failed feed=%d cb=%u/%u drop=%u/%u "
                       "mask=0x%x/0x%x reord=%u/%u fails=%u\n",
                       is_hevc ? "HEVC" : "H.264", test_preroll_drop, feed_err,
                       got_cb, exp_cb, got_drop, exp_drop, got_mask, exp_mask,
                       got_reord, min_reord, got_fail);
            }
        }
        if (sess) {
            VTDecompressionSessionInvalidate(sess);
            CFRelease(sess);
        }
    }
    if (spec) {
        CFRelease(spec);
    }
    if (fmt) {
        CFRelease(fmt);
    }
    return rc;
}

typedef struct {
    int is_hevc;
    volatile uint32_t phase_counts[3];
    volatile uint32_t failures;
} VtDynResCallbackCtx;

static void vt_dynres_decode_callback(void *decompressionOutputRefCon,
                                      void *sourceFrameRefCon,
                                      OSStatus status,
                                      VTDecodeInfoFlags infoFlags,
                                      CVImageBufferRef imageBuffer,
                                      CMTime presentationTimeStamp,
                                      CMTime presentationDuration) {
    (void)infoFlags;
    (void)presentationTimeStamp;
    (void)presentationDuration;
    VtDynResCallbackCtx *ctx = (VtDynResCallbackCtx *)decompressionOutputRefCon;
    const uintptr_t packed = (uintptr_t)sourceFrameRefCon;
    const uint32_t phase = (uint32_t)((packed >> 16) & 0xffu);
    const uint32_t idx = (uint32_t)(packed & 0xffffu);
    if (!ctx) {
        return;
    }
    if (status != noErr || !imageBuffer || phase >= 3u) {
        vt_log("ZIZHAN_VT_BENCH18: dynres callback error st=%d phase=%u idx=%u\n",
               (int)status, phase, idx);
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }
    int vrc = 0;
    if (phase == 0u || phase == 2u) {
        const ZizhanVpu1080pFrameVec *exp = &kZizhanVpu720pBframeDisplayExp[idx % 6u];
        vrc = inspect_cvpixelbuffer_720p((CVPixelBufferRef)imageBuffer, exp, NULL);
    } else {
        const ZizhanVpu1080pFrameVec *exp = ctx->is_hevc
                                                ? &kZizhanVpuHevc_1080pVecs[idx % 4u]
                                                : &kZizhanVpuH264_1080pVecs[idx % 4u];
        vrc = inspect_cvpixelbuffer_1080p((CVPixelBufferRef)imageBuffer, exp, NULL);
    }
    if (vrc != 0) {
        (void)__atomic_add_fetch(&ctx->failures, 1u, __ATOMIC_RELAXED);
        return;
    }
    (void)__atomic_add_fetch(&ctx->phase_counts[phase], 1u, __ATOMIC_RELEASE);
}

static int run_dynres_same_session_round(int is_hevc) {
    CMVideoFormatDescriptionRef fmt_720 = is_hevc
                                              ? create_hevc_720p_bframe_format_desc()
                                              : create_h264_720p_bframe_format_desc();
    CMVideoFormatDescriptionRef fmt_1080 = is_hevc
                                               ? create_hevc_1080p_format_desc()
                                               : create_h264_1080p_format_desc();
    CMVideoFormatDescriptionRef fmt_cross = is_hevc
                                                ? create_h264_1080p_format_desc()
                                                : create_hevc_1080p_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();

    VtDynResCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.is_hevc = is_hevc;
    VTDecompressionOutputCallbackRecord cb_rec = {vt_dynres_decode_callback, &cb_ctx};

    VTDecompressionSessionRef sess = NULL;
    int rc = -1;
    raise_jetsam_limit_mb(256u, 0);
    if (fmt_720 && fmt_1080 && fmt_cross && spec) {
        const OSStatus cst = VTDecompressionSessionCreate(
            kCFAllocatorDefault, fmt_720, spec, NULL, &cb_rec, &sess);
        if (cst != noErr || sess == NULL) {
            vt_log("ZIZHAN_VT_BENCH18: dynres %s SessionCreate failed st=%d\n",
                   is_hevc ? "HEVC" : "H.264", (int)cst);
        } else if (!verify_session_is_hw_accelerated(sess)) {
            vt_log("ZIZHAN_VT_BENCH18: dynres %s did NOT activate hardware decoder!\n",
                   is_hevc ? "HEVC" : "H.264");
        } else if (VTDecompressionSessionCanAcceptFormatDescription(sess, fmt_cross)) {
            vt_log("ZIZHAN_VT_BENCH18: dynres %s cross-codec CanAccept unexpectedly true!\n",
                   is_hevc ? "HEVC" : "H.264");
        } else {
            /* Note: public _VTDecompressionSessionCanAcceptFormatDescription (22H374 0x1927e56e8)
             * short-circuits when new_dims != old_dims, whereas _vtDecompressionSessionDecodeFrameCommon
             * (0x1927e5374) invokes _ParavirtualizedVideoDecoder_CanAcceptFormatDescription ('dcan')
             * directly to switch 720p <-> 1080p in-place via 'dfin' + 'dfrm(fdsc)'! */
            int feed_err = 0;
            int64_t dts_cursor = 0LL;

            /* Phase 0: 1280x720 (6 B-frame GOP frames) */
            for (uint32_t i = 0u; i < 6u; ++i) {
                const ZizhanVpuBframeVec *vec = is_hevc
                                                    ? &kZizhanVpuHevc_720pBframeVecs[i]
                                                    : &kZizhanVpuH264_720pBframeVecs[i];
                const VTDecodeFrameFlags fl =
                    ((i & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
                const uintptr_t ref = (uintptr_t)((0u << 16) | vec->pts_idx);
                if (feed_timed_sample_frame(
                        sess, fmt_720, vec->sample, vec->sample_bytes,
                        ((int64_t)vec->pts_idx + 1LL) * 1000LL,
                        dts_cursor * 1000LL, fl, ref) != 0) {
                    feed_err = 1;
                    break;
                }
                dts_cursor++;
            }

            /* Phase 1: Switch IN-PLACE on the SAME session to 1920x1080 (8 frames) */
            for (uint32_t f = 0u; !feed_err && f < 8u; ++f) {
                const ZizhanVpu1080pFrameVec *vec = is_hevc
                                                        ? &kZizhanVpuHevc_1080pVecs[f % 4u]
                                                        : &kZizhanVpuH264_1080pVecs[f % 4u];
                const VTDecodeFrameFlags fl =
                    ((f & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
                const uintptr_t ref = (uintptr_t)((1u << 16) | (f % 4u));
                if (feed_timed_sample_frame(
                        sess, fmt_1080, vec->sample, vec->sample_bytes,
                        (10LL + (int64_t)f) * 1000LL,
                        dts_cursor * 1000LL, fl, ref) != 0) {
                    feed_err = 1;
                    break;
                }
                dts_cursor++;
            }

            /* Phase 2: Switch IN-PLACE back to 1280x720 (6 B-frame GOP frames) */
            for (uint32_t i = 0u; !feed_err && i < 6u; ++i) {
                const ZizhanVpuBframeVec *vec = is_hevc
                                                    ? &kZizhanVpuHevc_720pBframeVecs[i]
                                                    : &kZizhanVpuH264_720pBframeVecs[i];
                const VTDecodeFrameFlags fl =
                    ((i & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
                const uintptr_t ref = (uintptr_t)((2u << 16) | vec->pts_idx);
                if (feed_timed_sample_frame(
                        sess, fmt_720, vec->sample, vec->sample_bytes,
                        (20LL + (int64_t)vec->pts_idx) * 1000LL,
                        dts_cursor * 1000LL, fl, ref) != 0) {
                    feed_err = 1;
                    break;
                }
                dts_cursor++;
            }

            (void)VTDecompressionSessionWaitForAsynchronousFrames(sess);

            /* Negative control: feeding a cross-codec sample into the live session MUST be rejected
             * by 'dcan' (,can=0) with kVTFormatDescriptionChangeNotSupportedErr (-12916)! */
            if (!feed_err) {
                const ZizhanVpu1080pFrameVec *xvec = is_hevc
                                                         ? &kZizhanVpuH264_1080pVecs[0]
                                                         : &kZizhanVpuHevc_1080pVecs[0];
                CMBlockBufferRef xbb = NULL;
                CMSampleBufferRef xsb = NULL;
                size_t xsz = xvec->sample_bytes;
                if (CMBlockBufferCreateWithMemoryBlock(
                        kCFAllocatorDefault, (void *)(uintptr_t)xvec->sample, xsz,
                        kCFAllocatorNull, NULL, 0u, xsz, 0u, &xbb) == noErr && xbb) {
                    CMSampleTimingInfo xti = {
                        CMTimeMake(1000, 30000), CMTimeMake(40000, 30000), kCMTimeInvalid
                    };
                    if (CMSampleBufferCreateReady(
                            kCFAllocatorDefault, xbb, fmt_cross, 1, 1, &xti, 1, &xsz, &xsb) == noErr && xsb) {
                        const OSStatus xst = VTDecompressionSessionDecodeFrame(
                            sess, xsb, 0u, NULL, NULL);
                        if (xst != kVTFormatDescriptionChangeNotSupportedErr) {
                            vt_log("ZIZHAN_VT_BENCH18: dynres cross-codec DecodeFrame st=%d (expected -12916)\n",
                                   (int)xst);
                            feed_err = 1;
                        }
                        CFRelease(xsb);
                    }
                    CFRelease(xbb);
                }
            }
            const uint32_t c0 = __atomic_load_n(&cb_ctx.phase_counts[0], __ATOMIC_ACQUIRE);
            const uint32_t c1 = __atomic_load_n(&cb_ctx.phase_counts[1], __ATOMIC_ACQUIRE);
            const uint32_t c2 = __atomic_load_n(&cb_ctx.phase_counts[2], __ATOMIC_ACQUIRE);
            const uint32_t fails = __atomic_load_n(&cb_ctx.failures, __ATOMIC_ACQUIRE);
            if (!feed_err && fails == 0u && c0 == 6u && c1 == 8u && c2 == 6u) {
                rc = 0;
            } else {
                vt_log("ZIZHAN_VT_BENCH18: dynres %s failed feed=%d counts=(%u,%u,%u) fails=%u\n",
                       is_hevc ? "HEVC" : "H.264", feed_err, c0, c1, c2, fails);
            }
        }
        if (sess) {
            VTDecompressionSessionInvalidate(sess);
            CFRelease(sess);
        }
    }
    if (spec) {
        CFRelease(spec);
    }
    if (fmt_cross) {
        CFRelease(fmt_cross);
    }
    if (fmt_1080) {
        CFRelease(fmt_1080);
    }
    if (fmt_720) {
        CFRelease(fmt_720);
    }
    return rc;
}

static int run_sigkill_child_loop(int ready_wfd) {
    raise_jetsam_limit_mb(256u, 0);
    CMVideoFormatDescriptionRef fmt = create_h264_1080p_format_desc();
    CFDictionaryRef spec = create_hw_decoder_spec();
    Vt1080pCallbackCtx cb_ctx;
    memset(&cb_ctx, 0, sizeof(cb_ctx));
    cb_ctx.is_hevc = 0;
    VTDecompressionOutputCallbackRecord cb_rec = {vt_1080p_decode_callback, &cb_ctx};
    VTDecompressionSessionRef sess = NULL;
    if (!fmt || !spec) {
        return 2;
    }
    const OSStatus cst = VTDecompressionSessionCreate(
        kCFAllocatorDefault, fmt, spec, NULL, &cb_rec, &sess);
    if (cst != noErr || !sess || !verify_session_is_hw_accelerated(sess)) {
        return 3;
    }
    /* Decode 2 warmup 1080p frames synchronously so SMMU zero-copy surfaces are live */
    for (uint32_t f = 0u; f < 2u; ++f) {
        const ZizhanVpu1080pFrameVec *vec = &kZizhanVpuH264_1080pVecs[f % 4u];
        if (feed_sample_frame(sess, fmt, vec->sample, vec->sample_bytes, f, 0u, NULL) != 0) {
            return 4;
        }
    }
    if (__atomic_load_n(&cb_ctx.callbacks, __ATOMIC_ACQUIRE) < 2u ||
        __atomic_load_n(&cb_ctx.failures, __ATOMIC_ACQUIRE) != 0u) {
        return 5;
    }
    const char ready_byte = 'R';
    if (ready_wfd >= 0) {
        (void)write(ready_wfd, &ready_byte, 1u);
        close(ready_wfd);
    }
    /* Stream continuous mixed async/sync 1080p frames until parent delivers SIGKILL */
    for (uint32_t f = 2u; f < 50000u; ++f) {
        const ZizhanVpu1080pFrameVec *vec = &kZizhanVpuH264_1080pVecs[f % 4u];
        const VTDecodeFrameFlags fl =
            ((f & 1u) == 1u) ? kVTDecodeFrame_EnableAsynchronousDecompression : 0u;
        (void)feed_sample_frame(sess, fmt, vec->sample, vec->sample_bytes, f, fl, NULL);
    }
    return 6;
}

static int run_sigkill_recovery_stage(io_connect_t vpu_conn,
                                      const char *argv0,
                                      ZizhanVpuStatsOut *out_final_stats) {
    raise_jetsam_limit_mb(256u, 0);
    char self_path[1024];
    memset(self_path, 0, sizeof(self_path));
    uint32_t self_sz = (uint32_t)sizeof(self_path);
    if (_NSGetExecutablePath(self_path, &self_sz) != 0 || self_path[0] == '\0') {
        if (argv0 && argv0[0] == '/') {
            snprintf(self_path, sizeof(self_path), "%s", argv0);
        } else {
            snprintf(self_path, sizeof(self_path), "/pong/vt-bench18");
        }
    }

    ZizhanVpuStatsOut st_pre;
    if (query_vpu_stats(vpu_conn, &st_pre) != 0) {
        return -1;
    }

    int pfd[2] = {-1, -1};
    if (pipe(pfd) != 0) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL pipe() errno=%d\n", errno);
        return -1;
    }
    (void)fcntl(pfd[0], F_SETFD, FD_CLOEXEC);

    char wfd_str[32];
    snprintf(wfd_str, sizeof(wfd_str), "%d", pfd[1]);
    char *child_argv[4];
    child_argv[0] = self_path;
    child_argv[1] = (char *)(uintptr_t)"--sigkill-child";
    child_argv[2] = wfd_str;
    child_argv[3] = NULL;

    pid_t child_pid = fork();
    if (child_pid == 0) {
        (void)execve(self_path, child_argv, environ);
        _exit(127);
    }
    if (child_pid < 0) {
        /* Fallback if embedded policy restricts fork() in favour of posix_spawn() */
        pid_t spawned = -1;
        const int sp_rc = posix_spawn(&spawned, self_path, NULL, NULL, child_argv, environ);
        if (sp_rc != 0 || spawned <= 0) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL fork/posix_spawn errno=%d sp_rc=%d\n", errno, sp_rc);
            close(pfd[0]);
            close(pfd[1]);
            return -1;
        }
        child_pid = spawned;
    }
    close(pfd[1]);
    pfd[1] = -1;

    int rc = -1;
    do {
        struct pollfd p_in;
        p_in.fd = pfd[0];
        p_in.events = POLLIN;
        p_in.revents = 0;
        const int prc = poll(&p_in, 1u, 6000);
        char rch = '\0';
        ssize_t rn = 0;
        if (prc > 0) {
            rn = read(pfd[0], &rch, 1u);
        }
        close(pfd[0]);
        pfd[0] = -1;
        if (rn != 1 || rch != 'R') {
            vt_log("ZIZHAN_VT_BENCH18: FAIL sigkill-child did not become ready prc=%d rn=%zd\n",
                   prc, rn);
            (void)kill(child_pid, SIGKILL);
            int dummy = 0;
            (void)waitpid(child_pid, &dummy, 0);
            child_pid = -1;
            break;
        }

        ZizhanVpuStatsOut st_mid;
        if (query_vpu_stats(vpu_conn, &st_mid) != 0 ||
            st_mid.pm_state != ZIZHAN_VPU_PM_ACTIVE ||
            st_mid.active_sessions < 1u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL sigkill-child session not active pm=%u active=%u\n",
                   st_mid.pm_state, st_mid.active_sessions);
            (void)kill(child_pid, SIGKILL);
            int dummy = 0;
            (void)waitpid(child_pid, &dummy, 0);
            child_pid = -1;
            break;
        }

        /* Let child keep feeding in-flight 1080p frames for 15 ms, then deliver SIGKILL! */
        usleep(15u * 1000u);
        const uint64_t kill_t0 = monotonic_us();
        if (kill(child_pid, SIGKILL) != 0) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL kill(SIGKILL) errno=%d\n", errno);
            break;
        }

        int wstatus = 0;
        pid_t wrc = 0;
        for (uint32_t w = 0u; w < 150u; ++w) {
            wrc = waitpid(child_pid, &wstatus, WNOHANG);
            if (wrc == child_pid || wrc < 0) {
                break;
            }
            usleep(20u * 1000u);
        }
        if (wrc != child_pid) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL waitpid timed out wrc=%d\n", (int)wrc);
            break;
        }
        child_pid = -1;
        if (!WIFSIGNALED(wstatus) || WTERMSIG(wstatus) != SIGKILL) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL child exit status=0x%x (expected SIGKILL)\n", wstatus);
            break;
        }

        /* Wait boundedly (<= 500 ms) for async iokit_client_died -> clientClose() cleanup */
        ZizhanVpuStatsOut st_closed;
        memset(&st_closed, 0, sizeof(st_closed));
        int cleaned = 0;
        for (uint32_t k = 0u; k < 25u; ++k) {
            if (query_vpu_stats(vpu_conn, &st_closed) == 0 && st_closed.active_sessions == 0u) {
                cleaned = 1;
                break;
            }
            usleep(20u * 1000u);
        }
        const uint64_t cleanup_us = monotonic_us() - kill_t0;
        if (!cleaned || st_closed.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL SIGKILL cleanup active=%u q=%u us=%" PRIu64 "\n",
                   st_closed.active_sessions, st_closed.smmu_quarantined, cleanup_us);
            break;
        }

        /* Wait 2.2 s (> 1500 ms) and confirm clean Step 10 PM_OFF after SIGKILL */
        usleep(2200u * 1000u);
        ZizhanVpuStatsOut st_kill_off;
        if (query_vpu_stats(vpu_conn, &st_kill_off) != 0 ||
            st_kill_off.pm_state != ZIZHAN_VPU_PM_OFF ||
            st_kill_off.active_sessions != 0u ||
            st_kill_off.sleep_busy != 0u ||
            st_kill_off.pas_shutdown_x0 != 0 ||
            (st_kill_off.last_smmu_fsr & 0xc00001feu) != 0u ||
            st_kill_off.smmu_quarantined != 0u ||
            st_kill_off.autosuspend_offs <= st_mid.autosuspend_offs) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL post-SIGKILL PM_OFF pm=%u active=%u busy=%u "
                   "pas=%" PRId64 " fsr=0x%x q=%u auto=%u->%u\n",
                   st_kill_off.pm_state, st_kill_off.active_sessions, st_kill_off.sleep_busy,
                   st_kill_off.pas_shutdown_x0, st_kill_off.last_smmu_fsr,
                   st_kill_off.smmu_quarantined, st_mid.autosuspend_offs,
                   st_kill_off.autosuspend_offs);
            break;
        }

        /* Verify 100% hardware recovery in parent with a fresh 8-frame 1080p H.264 round */
        if (run_1080p_round(0 /* H.264 */, 8u, NULL, NULL, NULL, NULL) != 0) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL post-SIGKILL parent 1080p recovery round\n");
            break;
        }
        ZizhanVpuStatsOut st_post_rec;
        if (query_vpu_stats(vpu_conn, &st_post_rec) != 0 ||
            (st_post_rec.zero_copy_frames - st_kill_off.zero_copy_frames) != 8ULL ||
            st_post_rec.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL post-SIGKILL recovery zc_delta=%" PRIu64 " q=%u\n",
                   st_post_rec.zero_copy_frames - st_kill_off.zero_copy_frames,
                   st_post_rec.smmu_quarantined);
            break;
        }

        /* Return cleanly to PM_OFF before final summary */
        usleep(2200u * 1000u);
        ZizhanVpuStatsOut st_done;
        if (query_vpu_stats(vpu_conn, &st_done) != 0 ||
            st_done.pm_state != ZIZHAN_VPU_PM_OFF ||
            st_done.active_sessions != 0u ||
            st_done.sleep_busy != 0u ||
            st_done.pas_shutdown_x0 != 0 ||
            (st_done.last_smmu_fsr & 0xc00001feu) != 0u ||
            st_done.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL final post-recovery PM_OFF pm=%u active=%u q=%u\n",
                   st_done.pm_state, st_done.active_sessions, st_done.smmu_quarantined);
            break;
        }

        vt_log("ZIZHAN_VT_BENCH18: SIGKILL_RECOVERY_DONE cleanup_us=%" PRIu64
               " recovery_frames=8 pm_state=%u pas_x0=%" PRId64 " fsr=0x%x q=%u\n",
               cleanup_us, st_done.pm_state, st_done.pas_shutdown_x0,
               st_done.last_smmu_fsr, st_done.smmu_quarantined);
        if (out_final_stats) {
            *out_final_stats = st_done;
        }
        rc = 0;
    } while (false);

    if (pfd[0] >= 0) {
        close(pfd[0]);
    }
    if (child_pid > 0) {
        (void)kill(child_pid, SIGKILL);
        int dummy = 0;
        (void)waitpid(child_pid, &dummy, 0);
    }
    return rc;
}

int main(int argc, char **argv) {
    raise_jetsam_limit_mb(256u, 0);

    if (argc >= 3 && strcmp(argv[1], "--sigkill-child") == 0) {
        const int ready_wfd = (int)strtol(argv[2], NULL, 10);
        return run_sigkill_child_loop(ready_wfd);
    }

    uint32_t frames = 16u;
    int boot_selftest = 0;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--boot-selftest") == 0) {
            boot_selftest = 1;
        } else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            const long v = strtol(argv[++i], NULL, 10);
            if (v >= 4 && v <= 600) {
                frames = (uint32_t)v;
            }
        }
    }

    int lock_fd = -1;
    if (boot_selftest) {
        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY | O_CLOEXEC);
        sleep(9u);
        lock_fd = open(ZIZHAN_VPU_SELFTEST_LOCK_PATH, O_CREAT | O_RDWR | O_CLOEXEC, 0644);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_EX);
        }
    }
    raise_jetsam_limit_mb(256u, 1);

    io_service_t vt_drv = IOServiceGetMatchingService(
        kIOMainPortDefault, IOServiceMatching(ZIZHAN_VTPV_DRIVER_CLASS));
    if (vt_drv == IO_OBJECT_NULL) {
        vt_log("ZIZHAN_VT_BENCH18: SKIP driver-absent class=%s\n", ZIZHAN_VTPV_DRIVER_CLASS);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_UN);
            close(lock_fd);
        }
        if (gConsoleFd >= 0) {
            close(gConsoleFd);
        }
        return 0;
    }
    IOObjectRelease(vt_drv);

    io_service_t vpu_svc = IOServiceGetMatchingService(
        kIOMainPortDefault, IOServiceMatching(ZIZHAN_VPU_SERVICE_CLASS));
    if (vpu_svc == IO_OBJECT_NULL) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL vpu-service-absent class=%s\n", ZIZHAN_VPU_SERVICE_CLASS);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_UN);
            close(lock_fd);
        }
        if (gConsoleFd >= 0) {
            close(gConsoleFd);
        }
        return 1;
    }
    io_connect_t vpu_conn = IO_OBJECT_NULL;
    const kern_return_t okr = IOServiceOpen(vpu_svc, mach_task_self(), 0u, &vpu_conn);
    IOObjectRelease(vpu_svc);
    if (okr != KERN_SUCCESS || vpu_conn == IO_OBJECT_NULL) {
        vt_log("ZIZHAN_VT_BENCH18: FAIL IOServiceOpen(ZizhanVpuService) kr=0x%x\n", (unsigned)okr);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_UN);
            close(lock_fd);
        }
        if (gConsoleFd >= 0) {
            close(gConsoleFd);
        }
        return 1;
    }

    int exit_code = 1;
    do {
        ZizhanVpuStatsOut st0;
        if (query_vpu_stats(vpu_conn, &st0) != 0 || st0.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL pre-stats quarantine=%u\n", st0.smmu_quarantined);
            break;
        }

        /* 1. Zero-copy 128x128 H.264 hardware VideoToolbox decode */
        const uint32_t aligned_frames = (frames + 3u) & ~3u;
        PixelStats h264_pix;
        memset(&h264_pix, 0, sizeof(h264_pix));
        uint32_t p50_us = 0u;
        uint32_t p90_us = 0u;
        if (run_h264_round(frames, 0 /* default 128x32 zero-copy */, &h264_pix, &p50_us, &p90_us) != 0) {
            break;
        }

        ZizhanVpuStatsOut st_after_zc;
        if (query_vpu_stats(vpu_conn, &st_after_zc) != 0 ||
            st_after_zc.zero_copy_frames <= st0.zero_copy_frames) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL zero-copy counter did not advance (%" PRIu64 " -> %" PRIu64 ")\n",
                   st0.zero_copy_frames, st_after_zc.zero_copy_frames);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: H264_DONE frames=%u zc_delta=%" PRIu64 " y_avg=%u u_avg=%u v_avg=%u p50_us=%u p90_us=%u\n",
               aligned_frames,
               st_after_zc.zero_copy_frames - st0.zero_copy_frames,
               h264_pix.y_avg,
               h264_pix.u_avg,
               h264_pix.v_avg,
               p50_us,
               p90_us);

        /* 2. Zero-copy 128x128 HEVC hardware VideoToolbox decode */
        uint32_t hevc_decoded = 0u;
        if (run_hevc_round(4u /* 8 HEVC frames */, &hevc_decoded) != 0) {
            break;
        }
        ZizhanVpuStatsOut st_after_hevc;
        if (query_vpu_stats(vpu_conn, &st_after_hevc) != 0 ||
            st_after_hevc.zero_copy_frames <= st_after_zc.zero_copy_frames) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL HEVC zero-copy counter did not advance (%" PRIu64 " -> %" PRIu64 ")\n",
                   st_after_zc.zero_copy_frames, st_after_hevc.zero_copy_frames);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: HEVC_DONE frames=%u zc_delta=%" PRIu64 "\n",
               hevc_decoded,
               st_after_hevc.zero_copy_frames - st_after_zc.zero_copy_frames);

        /* 3. Non-128-stride bounce-copy fallback control (BytesPerRowAlignment = 192) */
        ZizhanVpuStatsOut st_before_bounce;
        if (query_vpu_stats(vpu_conn, &st_before_bounce) != 0) {
            break;
        }
        if (run_h264_round(4u, 192 /* force 192-byte stride != 128 */, NULL, NULL, NULL) != 0) {
            break;
        }
        ZizhanVpuStatsOut st_after_bounce;
        if (query_vpu_stats(vpu_conn, &st_after_bounce) != 0 ||
            st_after_bounce.bounce_copy_frames <= st_before_bounce.bounce_copy_frames) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL bounce-copy counter did not advance\n");
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: BOUNCE_DONE frames=%u bounce_delta=%" PRIu64 "\n",
               4u,
               st_after_bounce.bounce_copy_frames - st_before_bounce.bounce_copy_frames);

        /* 4. Wait 2.2 s (2200 ms > 1500 ms) and verify Step 10 two-phase autosuspend to PM_OFF */
        usleep(2200u * 1000u);

        ZizhanVpuStatsOut st_end;
        if (query_vpu_stats(vpu_conn, &st_end) != 0) {
            break;
        }
        if (st_end.pm_state != ZIZHAN_VPU_PM_OFF ||
            st_end.active_sessions != 0u ||
            st_end.sleep_busy != 0u ||
            st_end.smmu_quarantined != 0u ||
            st_end.autosuspend_offs <= st0.autosuspend_offs) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL autosuspend pm=%u active=%u busy=%u q=%u auto=%u pas=%" PRId64 "\n",
                   st_end.pm_state, st_end.active_sessions, st_end.sleep_busy,
                   st_end.smmu_quarantined, st_end.autosuspend_offs, st_end.pas_shutdown_x0);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: AUTOSUSPEND_DONE pm_state=%u active=%u sleep_busy=%u ons=%u offs=%u auto_offs=%u pas_x0=%" PRId64 " quarantine=%u\n",
               st_end.pm_state,
               st_end.active_sessions,
               st_end.sleep_busy,
               st_end.hw_power_ons,
               st_end.hw_power_offs,
               st_end.autosuspend_offs,
               st_end.pas_shutdown_x0,
               st_end.smmu_quarantined);

        /* 5. 4K (3840x2160) admission gate control (SW fallback or unsupported reject without VPU wake) */
        if (check_4k_sw_fallback_control(vpu_conn, &st_end) != 0) {
            break;
        }

        /* 6. 1920x1080 H.264 16-frame (mixed sync+async) zero-copy hardware decode */
        ZizhanVpuStatsOut st_pre_h1080;
        if (query_vpu_stats(vpu_conn, &st_pre_h1080) != 0) {
            break;
        }
        MultiPointSample h1080_pts;
        memset(&h1080_pts, 0, sizeof(h1080_pts));
        uint32_t h1080_p50_us = 0u;
        uint32_t h1080_p90_us = 0u;
        uint32_t h1080_fps10 = 0u;
        if (run_1080p_round(0 /* H.264 */, 16u, &h1080_pts, &h1080_p50_us, &h1080_p90_us, &h1080_fps10) != 0) {
            break;
        }
        ZizhanVpuStatsOut st_post_h1080;
        if (query_vpu_stats(vpu_conn, &st_post_h1080) != 0 ||
            (st_post_h1080.zero_copy_frames - st_pre_h1080.zero_copy_frames) != 16ULL ||
            st_post_h1080.bounce_copy_frames != st_pre_h1080.bounce_copy_frames ||
            st_post_h1080.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL H264_1080P zc_delta=%" PRIu64 " bc_delta=%" PRIu64 " q=%u\n",
                   st_post_h1080.zero_copy_frames - st_pre_h1080.zero_copy_frames,
                   st_post_h1080.bounce_copy_frames - st_pre_h1080.bounce_copy_frames,
                   st_post_h1080.smmu_quarantined);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: H264_1080P_DONE hw_accel=1 frames=16 zc_delta=16 "
               "tl=(%u,%u,%u) mid=(%u,%u,%u) br=(%u,%u,%u) p50_us=%u p90_us=%u fps=%u.%u\n",
               h1080_pts.tl_y, h1080_pts.tl_u, h1080_pts.tl_v,
               h1080_pts.mid_y, h1080_pts.mid_u, h1080_pts.mid_v,
               h1080_pts.br_y, h1080_pts.br_u, h1080_pts.br_v,
               h1080_p50_us, h1080_p90_us, h1080_fps10 / 10u, h1080_fps10 % 10u);

        /* 7. 1920x1080 (CTB-32 aligned 1920x1088) HEVC 16-frame zero-copy hardware decode */
        MultiPointSample e1080_pts;
        memset(&e1080_pts, 0, sizeof(e1080_pts));
        uint32_t e1080_p50_us = 0u;
        uint32_t e1080_p90_us = 0u;
        uint32_t e1080_fps10 = 0u;
        if (run_1080p_round(1 /* HEVC */, 16u, &e1080_pts, &e1080_p50_us, &e1080_p90_us, &e1080_fps10) != 0) {
            break;
        }
        ZizhanVpuStatsOut st_post_e1080;
        if (query_vpu_stats(vpu_conn, &st_post_e1080) != 0 ||
            (st_post_e1080.zero_copy_frames - st_post_h1080.zero_copy_frames) != 16ULL ||
            st_post_e1080.bounce_copy_frames != st_post_h1080.bounce_copy_frames ||
            st_post_e1080.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL HEVC_1080P zc_delta=%" PRIu64 " bc_delta=%" PRIu64 " q=%u\n",
                   st_post_e1080.zero_copy_frames - st_post_h1080.zero_copy_frames,
                   st_post_e1080.bounce_copy_frames - st_post_h1080.bounce_copy_frames,
                   st_post_e1080.smmu_quarantined);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: HEVC_1080P_DONE hw_accel=1 frames=16 zc_delta=16 "
               "tl=(%u,%u,%u) mid=(%u,%u,%u) br=(%u,%u,%u) p50_us=%u p90_us=%u fps=%u.%u\n",
               e1080_pts.tl_y, e1080_pts.tl_u, e1080_pts.tl_v,
               e1080_pts.mid_y, e1080_pts.mid_u, e1080_pts.mid_v,
               e1080_pts.br_y, e1080_pts.br_u, e1080_pts.br_v,
               e1080_p50_us, e1080_p90_us, e1080_fps10 / 10u, e1080_fps10 % 10u);

        /* 8. Dual-pthread concurrent 1080p H.264 + 1080p HEVC (2 x 12 = 24 frames) + staggered PM_OFF */
        ZizhanVpuStatsOut st_after_conc;
        memset(&st_after_conc, 0, sizeof(st_after_conc));
        if (run_concurrent_1080p_stage(vpu_conn, 12u, &st_after_conc) != 0) {
            break;
        }

        /* 9. 1280x720 B-frame reordering (bf=2, PTS != DTS) H.264 & HEVC + DoNotOutputFrame preroll */
        uint32_t h264_reordered = 0u;
        uint32_t hevc_reordered = 0u;
        if (run_bframe_round(0 /* H.264 */, 0, &h264_reordered) != 0 ||
            run_bframe_round(1 /* HEVC */, 0, &hevc_reordered) != 0 ||
            run_bframe_round(0 /* H.264 preroll */, 1, NULL) != 0 ||
            run_bframe_round(1 /* HEVC preroll */, 1, NULL) != 0 ||
            h264_reordered < 4u ||
            hevc_reordered < 4u) {
            break;
        }
        ZizhanVpuStatsOut st_after_bf;
        if (query_vpu_stats(vpu_conn, &st_after_bf) != 0 ||
            (st_after_bf.zero_copy_frames - st_after_conc.zero_copy_frames) != 36ULL ||
            st_after_bf.bounce_copy_frames != st_after_conc.bounce_copy_frames ||
            st_after_bf.smmu_quarantined != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL BFRAME stats zc_delta=%" PRIu64 " bc_delta=%" PRIu64 " q=%u\n",
                   st_after_bf.zero_copy_frames - st_after_conc.zero_copy_frames,
                   st_after_bf.bounce_copy_frames - st_after_conc.bounce_copy_frames,
                   st_after_bf.smmu_quarantined);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: BFRAME_DONE hw_accel=1 h264_frames=12 hevc_frames=12 "
               "preroll_dropped=2 reordered=%u/%u zc_delta=%" PRIu64 " q=%u\n",
               h264_reordered, hevc_reordered,
               st_after_bf.zero_copy_frames - st_after_conc.zero_copy_frames,
               st_after_bf.smmu_quarantined);

        /* 10. Same-session dynamic resolution switching (1280x720 -> 1920x1080 -> 1280x720) */
        if (run_dynres_same_session_round(0 /* H.264 */) != 0 ||
            run_dynres_same_session_round(1 /* HEVC */) != 0) {
            break;
        }
        ZizhanVpuStatsOut st_after_dynres;
        if (query_vpu_stats(vpu_conn, &st_after_dynres) != 0 ||
            (st_after_dynres.zero_copy_frames - st_after_bf.zero_copy_frames) != 40ULL ||
            st_after_dynres.bounce_copy_frames != st_after_bf.bounce_copy_frames ||
            st_after_dynres.smmu_quarantined != 0u ||
            (st_after_dynres.last_smmu_fsr & 0xc00001feu) != 0u) {
            vt_log("ZIZHAN_VT_BENCH18: FAIL DYNRES stats zc_delta=%" PRIu64 " bc_delta=%" PRIu64
                   " fsr=0x%x q=%u\n",
                   st_after_dynres.zero_copy_frames - st_after_bf.zero_copy_frames,
                   st_after_dynres.bounce_copy_frames - st_after_bf.bounce_copy_frames,
                   st_after_dynres.last_smmu_fsr, st_after_dynres.smmu_quarantined);
            break;
        }
        vt_log("ZIZHAN_VT_BENCH18: DYNRES_DONE hw_accel=1 h264_switches=2 hevc_switches=2 "
               "frames=40 zc_delta=%" PRIu64 " bc_delta=%" PRIu64 " q=%u\n",
               st_after_dynres.zero_copy_frames - st_after_bf.zero_copy_frames,
               st_after_dynres.bounce_copy_frames - st_after_bf.bounce_copy_frames,
               st_after_dynres.smmu_quarantined);

        /* 11. Mid-decode child SIGKILL recovery + 1500 ms PM_OFF + fresh parent 1080p round */
        ZizhanVpuStatsOut st_final;
        memset(&st_final, 0, sizeof(st_final));
        if (run_sigkill_recovery_stage(vpu_conn, (argc > 0) ? argv[0] : NULL, &st_final) != 0) {
            break;
        }

        const uint64_t zc_delta = st_final.zero_copy_frames - st0.zero_copy_frames;
        const uint64_t bc_delta = st_final.bounce_copy_frames - st0.bounce_copy_frames;
        vt_log("ZIZHAN_VT_BENCH18: PASS hw_accel=1 h264_frames=%u hevc_frames=%u "
               "h264_1080p=16 hevc_1080p=16 conc_frames=24 bframe=1 dynres=1 sigkill_rec=1 "
               "zc_frames=%" PRIu64 " bounce_frames=%" PRIu64 " "
               "h1080_p50_us=%u e1080_p50_us=%u p50_us=%u p90_us=%u "
               "power_state=OFF pm_state=%u active=%u sleep_busy=%u ons=%u offs=%u auto_offs=%u "
               "pas_x0=%" PRId64 " fsr=0x%x quarantine=%u sw_4k_fallback=1\n",
               aligned_frames,
               hevc_decoded,
               zc_delta,
               bc_delta,
               h1080_p50_us,
               e1080_p50_us,
               p50_us,
               p90_us,
               st_final.pm_state,
               st_final.active_sessions,
               st_final.sleep_busy,
               st_final.hw_power_ons,
               st_final.hw_power_offs,
               st_final.autosuspend_offs,
               st_final.pas_shutdown_x0,
               st_final.last_smmu_fsr,
               st_final.smmu_quarantined);
        exit_code = 0;
    } while (false);

    (void)IOServiceClose(vpu_conn);
    if (lock_fd >= 0) {
        (void)flock(lock_fd, LOCK_UN);
        close(lock_fd);
    }
    if (gConsoleFd >= 0) {
        close(gConsoleFd);
    }
    return exit_code;
}
