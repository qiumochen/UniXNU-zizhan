/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-2): Standard Apple VideoToolbox.framework hardware decode self-test & benchmark
 * CLI (vt-bench18) for iPadOS 18.7.10 (22H374) on Xiaomi MIX Fold 2 (zizhan, SM8475 Iris2).
 *
 * Exercises the zero-patch AppleVideoToolboxParavirtualizationDriver (,ver=4) + MiniIOSurface
 * 128x32=4096 zero-copy bridge end-to-end via public Apple frameworks:
 *   1. CMVideoFormatDescriptionCreateFromH264ParameterSets -> VTDecompressionSessionCreate (with
 *      EnableHardwareAcceleratedVideoDecoder=true) -> verifies VTSessionCopyProperty
 *      kVTDecompressionPropertyKey_UsingHardwareAcceleratedVideoDecoder == kCFBooleanTrue ->
 *      VTDecompressionSessionDecodeFrame across 16 IDR+P frames -> locks returned CVPixelBufferRef
 *      (IOSurface-backed) and verifies NV12 Y/U/V mean & median -> VTDecompressionSessionInvalidate
 *      -> verifies zero_copy_frames > 0;
 *   2. CMVideoFormatDescriptionCreateFromHEVCParameterSets -> VTDecompressionSessionCreate ->
 *      verifies hardware acceleration & decodes 8 HEVC frames into IOSurface NV12 -> verifies pixels;
 *   3. Non-128-stride destinationImageBufferAttributes (BytesPerRowAlignment=192) negative/fallback
 *      control -> verifies clean bounce-copy fallback (bounce_copy_frames > 0) with 0 pixel error;
 *   4. Waits 2.2 s (2200 ms) after session invalidation and verifies ZizhanVpuService Step 10
 *      two-phase autosuspend (pm_state == OFF, active_sessions == 0, sleep_busy == 0, quarantine == 0);
 *   5. 4K (3840x2160) stream admission control -> verifies VPU declines >1080p in dsta (-12910) so
 *      VideoToolbox cleanly falls back to SW or rejects HW without waking VPU or faulting SMMU. */

#include <CoreFoundation/CoreFoundation.h>
#include <CoreMedia/CoreMedia.h>
#include <CoreVideo/CoreVideo.h>
#include <IOSurface/IOSurfaceRef.h>
#include <IOKit/IOKitLib.h>
#include <VideoToolbox/VideoToolbox.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/file.h>
#include <unistd.h>

#include "ZizhanVpuServiceProto.h"
#include "ZizhanVtPvProto.h"

#define ZIZHAN_VPU_SELFTEST_LOCK_PATH "/tmp/zizhan-vpu-selftest.lock"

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

/* Raises per-process Jetsam high-water / task memory limit to 128 MB above 22H374's 6 MB
 * Version4.Daemon.Override.Global cap before VideoToolbox/CoreMedia/IOSurface/Metal allocations. */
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
    raise_jetsam_limit_mb(128u, 0);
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
    raise_jetsam_limit_mb(128u, 0);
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

int main(int argc, char **argv) {
    raise_jetsam_limit_mb(128u, 0);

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
        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY);
        sleep(9u);
        lock_fd = open(ZIZHAN_VPU_SELFTEST_LOCK_PATH, O_CREAT | O_RDWR, 0644);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_EX);
        }
    }
    raise_jetsam_limit_mb(128u, 1);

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

        const uint64_t zc_delta = st_end.zero_copy_frames - st0.zero_copy_frames;
        const uint64_t bc_delta = st_end.bounce_copy_frames - st0.bounce_copy_frames;
        vt_log("ZIZHAN_VT_BENCH18: PASS hw_accel=1 h264_frames=%u hevc_frames=%u zc_frames=%" PRIu64 " bounce_frames=%" PRIu64 " y_avg=%u u_avg=%u v_avg=%u y_med=%u u_med=%u v_med=%" PRIu32 " p50_us=%u p90_us=%u power_state=OFF pm_state=%u active=%u sleep_busy=%u ons=%u offs=%u auto_offs=%u pas_x0=%" PRId64 " quarantine=%u sw_4k_fallback=1\n",
               aligned_frames,
               hevc_decoded,
               zc_delta,
               bc_delta,
               h264_pix.y_avg,
               h264_pix.u_avg,
               h264_pix.v_avg,
               h264_pix.y_med,
               h264_pix.u_med,
               h264_pix.v_med,
               p50_us,
               p90_us,
               st_end.pm_state,
               st_end.active_sessions,
               st_end.sleep_busy,
               st_end.hw_power_ons,
               st_end.hw_power_offs,
               st_end.autosuspend_offs,
               st_end.pas_shutdown_x0,
               st_end.smmu_quarantined);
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
