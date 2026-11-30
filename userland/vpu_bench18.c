/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Phase 3 (VPU-03b-1): Standalone userland SM8475 Iris2 multi-frame hardware decode self-test
 * and benchmark CLI (vpu-bench18) for iPadOS 18.7.10 (22H374).
 *
 * Exercises ZizhanVpuService / ZizhanVpuUserClient end-to-end via public IOKit APIs:
 *   1. Pre-flight QueryStats (verifies cold/idle state and 0 SMMU quarantine) + 4K admission
 *      budget rejection negative control (verifies 0 unwanted power-on);
 *   2. Round 1 (Annex-B + DECODE_ORDER 0x0300015b): OpenSession -> Configure -> continuous
 *      multi-frame H.264 IDR+P decode (default 16 frames, configurable up to 1200+) -> per-frame
 *      Linear NV12 Y/U/V mean/median & non-0xA5 sentinel verification + PTS roundtrip -> Flush ->
 *      CloseSession -> QueryStats -> 2100 ms idle sleep -> verifies 1500 ms Step 10 two-phase
 *      autosuspend (pm_state == OFF, active_sessions == 0, sleep_busy == 0, quarantine == 0);
 *   3. Round 2 (avcC + 4-byte length-prefixed AVCC + DISPLAY_ORDER + DRAIN): exercises hot
 *      OFF -> ACTIVE -> OFF power-cycle re-entrancy, kernel AVCC -> Annex-B conversion, and
 *      reorder queue flush, followed by second 2100 ms autosuspend verification. */

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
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

#define ZIZHAN_VPU_SELFTEST_LOCK_PATH "/tmp/zizhan-vpu-selftest.lock"
#define ZIZHAN_VT_DRIVER_MATCH_CLASS  "AppleVideoToolboxParavirtualizationDriver"

extern int memorystatus_control(uint32_t command, int32_t pid, uint32_t flags, void *buffer, size_t buffersize);

static int gConsoleFd = -1;

static void bench_log(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
static void bench_log(const char *fmt, ...) {
    char line[512];
    va_list ap;
    va_start(ap, fmt);
    int n = vsnprintf(line, sizeof(line), fmt, ap);
    va_end(ap);
    if (n <= 0) {
        return;
    }
    const size_t len = (size_t)n < sizeof(line) ? (size_t)n : (sizeof(line) - 1u);
    (void)fwrite(line, 1u, len, stdout);
    (void)fflush(stdout);
    if (gConsoleFd >= 0) {
        (void)write(gConsoleFd, line, len);
    }
}

/* Raises per-process Jetsam high-water / task memory limit above 22H374's 6 MB
 * Version4.Daemon.Override.Global cap before mapping two 4 MiB shared IOKit buffers. */
static void raise_jetsam_limit_mb(uint32_t limit_mb, int log_diag) {
    errno = 0;
    const int mrc = memorystatus_control(
        6u /* MEMORYSTATUS_CMD_SET_JETSAM_TASK_LIMIT */, (int32_t)getpid(), limit_mb, NULL, 0u);
    if (mrc != 0 && log_diag) {
        bench_log("ZIZHAN_VPU_BENCH18: WARN memorystatus_control(%u MB) rc=%d errno=%d\n",
                  limit_mb, mrc, errno);
    }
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

static int query_stats(io_connect_t conn, uint32_t session_id, ZizhanVpuStatsOut *out) {
    uint64_t sid = session_id;
    size_t out_sz = sizeof(*out);
    memset(out, 0, sizeof(*out));
    const kern_return_t kr = IOConnectCallMethod(
        conn, ZizhanVpuSelQueryStats, &sid, 1u, NULL, 0u, NULL, NULL, out, &out_sz);
    if (kr != KERN_SUCCESS || out_sz != sizeof(*out) || out->abi_version != ZIZHAN_VPU_ABI_VERSION) {
        return -1;
    }
    return 0;
}

typedef struct {
    uint32_t frames_decoded;
    uint32_t first_y_avg;
    uint32_t first_u_avg;
    uint32_t first_v_avg;
    uint32_t first_y_med;
    uint32_t first_u_med;
    uint32_t first_v_med;
    uint32_t p50_us;
    uint32_t p90_us;
    uint32_t active_pm_seen;
} BenchRoundSummary;

static int verify_decoded_frame(const uint8_t *raw_va,
                                size_t raw_cap,
                                const ZizhanVpuDecodeOut *dec,
                                const ZizhanVpuTestFrameVec *vec,
                                uint32_t hist_scratch[3][256],
                                ZizhanVpuNv12VerifyReport *rep) {
    if (!raw_va || !dec || !vec) {
        return -1;
    }
    const int vrc = zizhan_vpu_nv12_verify_solid(
        raw_va,
        (uint32_t)raw_cap,
        0u,
        dec->filled_bytes,
        dec->coded_width,
        dec->coded_height,
        dec->crop_left,
        dec->crop_top,
        dec->crop_width,
        dec->crop_height,
        ZIZHAN_VPU_DEC_SENTINEL_BYTE,
        vec->exp_y,
        vec->exp_u,
        vec->exp_v,
        6u /* tolerance */,
        hist_scratch,
        rep);
    return vrc;
}

static int run_decode_round(io_connect_t conn,
                            uint32_t total_frames,
                            int use_avcc,
                            uint32_t output_order,
                            BenchRoundSummary *sum) {
    memset(sum, 0, sizeof(*sum));
    if (total_frames < 4u || total_frames > 2000u) {
        return -1;
    }
    /* Ensure total_frames is a multiple of 4 so GOP boundaries stay clean when looping 8-frame set */
    const uint32_t aligned_frames = (total_frames + 3u) & ~3u;

    uint32_t *latencies = (uint32_t *)calloc(aligned_frames, sizeof(uint32_t));
    uint32_t (*hist_scratch)[256] = (uint32_t (*)[256])calloc(3u, sizeof(uint32_t[256]));
    if (!latencies || !hist_scratch) {
        free(latencies);
        free(hist_scratch);
        return -1;
    }

    ZizhanVpuOpenArgs open_in;
    ZizhanVpuOpenOut open_out;
    memset(&open_in, 0, sizeof(open_in));
    memset(&open_out, 0, sizeof(open_out));
    open_in.abi_version = ZIZHAN_VPU_ABI_VERSION;
    open_in.codec = ZIZHAN_VPU_CODEC_H264;
    open_in.width = 128u;
    open_in.height = 128u;
    open_in.fps_num = 30u;
    open_in.fps_den = 1u;
    open_in.flags = (output_order == ZIZHAN_VPU_ORDER_DECODE) ? ZIZHAN_VPU_OPEN_FLAG_DECODE_ORDER : 0u;

    size_t open_out_sz = sizeof(open_out);
    kern_return_t kr = IOConnectCallStructMethod(
        conn, ZizhanVpuSelOpenSession, &open_in, sizeof(open_in), &open_out, &open_out_sz);
    if (kr != KERN_SUCCESS || open_out.session_id == 0u) {
        bench_log("ZIZHAN_VPU_BENCH18: OpenSession failed kr=0x%x\n", (unsigned)kr);
        free(latencies);
        free(hist_scratch);
        return -1;
    }
    sum->active_pm_seen = open_out.hw_pm_state;

    mach_vm_address_t in_addr = 0ULL;
    mach_vm_size_t in_size = 0ULL;
    mach_vm_address_t out_addr = 0ULL;
    mach_vm_size_t out_size = 0ULL;
    const uint32_t sid_shift = open_out.session_id << 8;

    int rc = -1;
    do {
        raise_jetsam_limit_mb(64u, 0);
        if (IOConnectMapMemory64(conn, sid_shift | kZizhanVpuMemInputRing,
                                 mach_task_self(), &in_addr, &in_size, kIOMapAnywhere) != KERN_SUCCESS ||
            in_size < ZIZHAN_VPU_INPUT_RING_BYTES) {
            bench_log("ZIZHAN_VPU_BENCH18: map input ring failed\n");
            break;
        }
        if (IOConnectMapMemory64(conn, sid_shift | kZizhanVpuMemSharedRawOut,
                                 mach_task_self(), &out_addr, &out_size, kIOMapAnywhere) != KERN_SUCCESS ||
            out_size < ZIZHAN_VPU_SHARED_RAW_BYTES) {
            bench_log("ZIZHAN_VPU_BENCH18: map shared raw out failed\n");
            break;
        }

        ZizhanVpuConfigArgs *cfg = (ZizhanVpuConfigArgs *)calloc(1u, sizeof(*cfg));
        if (!cfg) {
            break;
        }
        cfg->abi_version = ZIZHAN_VPU_ABI_VERSION;
        cfg->session_id = open_out.session_id;
        cfg->nal_format = use_avcc ? ZIZHAN_VPU_NAL_FMT_AVCC : ZIZHAN_VPU_NAL_FMT_ANNEXB;
        cfg->pixel_format = ZIZHAN_VPU_PIXFMT_NV12_VIDEO;
        cfg->output_order = output_order;
        cfg->width = 128u;
        cfg->height = 128u;
        if (use_avcc) {
            cfg->extradata_bytes = (uint32_t)sizeof(kZizhanVpuSampleAvcC);
            memcpy(cfg->extradata, kZizhanVpuSampleAvcC, sizeof(kZizhanVpuSampleAvcC));
        }

        uint64_t min_bufs = 0ULL;
        uint32_t scalar_cnt = 1u;
        kr = IOConnectCallMethod(
            conn, ZizhanVpuSelConfigure, NULL, 0u, cfg, sizeof(*cfg), &min_bufs, &scalar_cnt, NULL, NULL);
        free(cfg);
        if (kr != KERN_SUCCESS || min_bufs == 0ULL) {
            bench_log("ZIZHAN_VPU_BENCH18: Configure failed kr=0x%x\n", (unsigned)kr);
            break;
        }

        uint8_t *ring_ptr = (uint8_t *)(uintptr_t)in_addr;
        uint8_t *raw_ptr = (uint8_t *)(uintptr_t)out_addr;
        uint32_t verified_count = 0u;
        int frame_err = 0;

        for (uint32_t f = 0u; f < aligned_frames; ++f) {
            const uint32_t vec_idx = f % 8u;
            const ZizhanVpuTestFrameVec *vec = &kZizhanVpuH264MultiVecs[vec_idx];
            const uint8_t *bs = use_avcc ? vec->avcc : vec->annexb;
            const uint32_t bs_len = use_avcc ? vec->avcc_bytes : vec->annexb_bytes;
            const uint32_t slot_off = (f % ZIZHAN_VPU_INPUT_SLOT_COUNT) * ZIZHAN_VPU_INPUT_SLOT_BYTES;

            memcpy(ring_ptr + slot_off, bs, bs_len);
            memset(raw_ptr, ZIZHAN_VPU_DEC_SENTINEL_BYTE, 65536u);

            ZizhanVpuDecodeArgs d_in;
            ZizhanVpuDecodeOut d_out;
            memset(&d_in, 0, sizeof(d_in));
            memset(&d_out, 0, sizeof(d_out));
            d_in.session_id = open_out.session_id;
            d_in.flags = ZIZHAN_VPU_DEC_FLAG_SYNC_WAIT |
                         (vec->is_idr ? ZIZHAN_VPU_DEC_FLAG_KEYFRAME : 0u);
            d_in.frame_id = (uint64_t)(100u + f);
            d_in.pts_us = (int64_t)f * 33333LL;
            d_in.ring_offset = slot_off;
            d_in.bitstream_bytes = bs_len;
            d_in.timeout_ms = (output_order == ZIZHAN_VPU_ORDER_DISPLAY)
                                  ? 40u
                                  : ZIZHAN_VPU_FRAME_TIMEOUT_MS;

            size_t d_out_sz = sizeof(d_out);
            kr = IOConnectCallStructMethod(
                conn, ZizhanVpuSelDecodeFrame, &d_in, sizeof(d_in), &d_out, &d_out_sz);
            if (kr != KERN_SUCCESS || d_out.status < 0) {
                bench_log("ZIZHAN_VPU_BENCH18: DecodeFrame[%u] failed kr=0x%x status=%d\n",
                          f, (unsigned)kr, d_out.status);
                frame_err = 1;
                break;
            }
            latencies[f] = d_out.decode_lat_us;

            if ((d_out.out_flags & ZIZHAN_VPU_OUT_FLAG_HAS_OUTPUT) != 0u) {
                const uint32_t out_idx = (uint32_t)(d_out.out_frame_id - 100ULL);
                if (out_idx >= aligned_frames ||
                    d_out.out_pts_us != (int64_t)out_idx * 33333LL) {
                    bench_log("ZIZHAN_VPU_BENCH18: PTS mismatch fid=%" PRIu64 " pts=%" PRId64 "\n",
                              d_out.out_frame_id, d_out.out_pts_us);
                    frame_err = 1;
                    break;
                }
                ZizhanVpuNv12VerifyReport rep;
                const int vrc = verify_decoded_frame(
                    raw_ptr, (size_t)out_size, &d_out,
                    &kZizhanVpuH264MultiVecs[out_idx % 8u], hist_scratch, &rep);
                if (vrc != 0) {
                    bench_log("ZIZHAN_VPU_BENCH18: pixel verify[%u] failed vrc=%d y=%u/%u u=%u/%u v=%u/%u\n",
                              out_idx, vrc,
                              rep.y_avg, kZizhanVpuH264MultiVecs[out_idx % 8u].exp_y,
                              rep.u_avg, kZizhanVpuH264MultiVecs[out_idx % 8u].exp_u,
                              rep.v_avg, kZizhanVpuH264MultiVecs[out_idx % 8u].exp_v);
                    frame_err = 1;
                    break;
                }
                if (verified_count == 0u) {
                    sum->first_y_avg = rep.y_avg;
                    sum->first_u_avg = rep.u_avg;
                    sum->first_v_avg = rep.v_avg;
                    sum->first_y_med = rep.y_med;
                    sum->first_u_med = rep.u_med;
                    sum->first_v_med = rep.v_med;
                }
                ++verified_count;
            }
        }
        if (frame_err) {
            break;
        }

        /* Drain any remaining buffered display-order tail frames one by one and verify each */
        for (uint32_t d = 0u; d < ZIZHAN_VPU_MULTI_MAX_RAW_SLOTS + 4u && verified_count < aligned_frames; ++d) {
            memset(raw_ptr, ZIZHAN_VPU_DEC_SENTINEL_BYTE, 65536u);
            ZizhanVpuFlushArgs f_in;
            ZizhanVpuFlushOut f_out;
            memset(&f_in, 0, sizeof(f_in));
            memset(&f_out, 0, sizeof(f_out));
            f_in.session_id = open_out.session_id;
            f_in.mode = ZIZHAN_VPU_FLUSH_DRAIN;
            f_in.timeout_ms = ZIZHAN_VPU_FRAME_TIMEOUT_MS;
            f_in.flags = 1u; /* pop one ready frame at a time into sharedRawOut */

            size_t f_out_sz = sizeof(f_out);
            kr = IOConnectCallStructMethod(
                conn, ZizhanVpuSelFlush, &f_in, sizeof(f_in), &f_out, &f_out_sz);
            if (kr != KERN_SUCCESS || f_out.status != 0) {
                frame_err = 1;
                break;
            }
            if (f_out.drained_count == 0u) {
                break;
            }
            const uint32_t out_idx = (uint32_t)(f_out.last_frame_id - 100ULL);
            if (out_idx >= aligned_frames || f_out.last_pts_us != (int64_t)out_idx * 33333LL) {
                frame_err = 1;
                break;
            }
            ZizhanVpuDecodeOut synth_out;
            memset(&synth_out, 0, sizeof(synth_out));
            synth_out.coded_width = 128u;
            synth_out.coded_height = 128u;
            synth_out.crop_width = 128u;
            synth_out.crop_height = 128u;
            synth_out.filled_bytes = f_out.last_filled_bytes;

            ZizhanVpuNv12VerifyReport rep;
            if (verify_decoded_frame(
                    raw_ptr, (size_t)out_size, &synth_out,
                    &kZizhanVpuH264MultiVecs[out_idx % 8u], hist_scratch, &rep) != 0) {
                frame_err = 1;
                break;
            }
            if (verified_count == 0u) {
                sum->first_y_avg = rep.y_avg;
                sum->first_u_avg = rep.u_avg;
                sum->first_v_avg = rep.v_avg;
                sum->first_y_med = rep.y_med;
                sum->first_u_med = rep.u_med;
                sum->first_v_med = rep.v_med;
            }
            ++verified_count;
        }

        if (frame_err || verified_count != aligned_frames) {
            bench_log("ZIZHAN_VPU_BENCH18: count mismatch verified=%u expected=%u\n",
                      verified_count, aligned_frames);
            break;
        }

        qsort(latencies, aligned_frames, sizeof(uint32_t), cmp_u32);
        sum->frames_decoded = verified_count;
        sum->p50_us = latencies[aligned_frames / 2u];
        sum->p90_us = latencies[(aligned_frames * 9u) / 10u];
        rc = 0;
    } while (false);

    if (out_addr != 0ULL) {
        (void)IOConnectUnmapMemory64(conn, sid_shift | kZizhanVpuMemSharedRawOut, mach_task_self(), out_addr);
    }
    if (in_addr != 0ULL) {
        (void)IOConnectUnmapMemory64(conn, sid_shift | kZizhanVpuMemInputRing, mach_task_self(), in_addr);
    }
    const uint64_t close_sid = open_out.session_id;
    (void)IOConnectCallScalarMethod(conn, ZizhanVpuSelCloseSession, &close_sid, 1u, NULL, NULL);

    free(latencies);
    free(hist_scratch);
    return rc;
}

int main(int argc, char **argv) {
    raise_jetsam_limit_mb(64u, 0);

    uint32_t frames = 16u;
    int boot_selftest = 0;
    int single_round = 0;

    for (int i = 1; i < argc; ++i) {
        if (strcmp(argv[i], "--boot-selftest") == 0) {
            boot_selftest = 1;
        } else if (strcmp(argv[i], "--single") == 0) {
            single_round = 1;
        } else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) {
            const long v = strtol(argv[++i], NULL, 10);
            if (v >= 4 && v <= 1200) {
                frames = (uint32_t)v;
            }
        }
    }

    int lock_fd = -1;
    if (boot_selftest) {
        gConsoleFd = open("/dev/console", O_WRONLY | O_NOCTTY);
        sleep(8u);
        lock_fd = open(ZIZHAN_VPU_SELFTEST_LOCK_PATH, O_CREAT | O_RDWR, 0644);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_EX);
        }
        /* When zizhan_vpu_vt=1 is active, yield boot-selftest cleanly so vt-bench18 owns the
         * 1500 ms Step 10 autosuspend window without cross-daemon wake interference. */
        io_service_t vt_drv = IOServiceGetMatchingService(
            kIOMainPortDefault, IOServiceMatching(ZIZHAN_VT_DRIVER_MATCH_CLASS));
        if (vt_drv != IO_OBJECT_NULL) {
            IOObjectRelease(vt_drv);
            bench_log("ZIZHAN_VPU_BENCH18: SKIP vt-driver-active class=%s (yielding boot-selftest to vt-bench18)\n",
                      ZIZHAN_VT_DRIVER_MATCH_CLASS);
            if (lock_fd >= 0) {
                (void)flock(lock_fd, LOCK_UN);
                close(lock_fd);
            }
            if (gConsoleFd >= 0) {
                close(gConsoleFd);
            }
            return 0;
        }
    }
    raise_jetsam_limit_mb(64u, 1);

    io_service_t service = IOServiceGetMatchingService(
        kIOMainPortDefault, IOServiceMatching(ZIZHAN_VPU_SERVICE_CLASS));
    if (service == IO_OBJECT_NULL) {
        bench_log("ZIZHAN_VPU_BENCH18: SKIP service-absent class=%s\n", ZIZHAN_VPU_SERVICE_CLASS);
        if (lock_fd >= 0) {
            (void)flock(lock_fd, LOCK_UN);
            close(lock_fd);
        }
        if (gConsoleFd >= 0) {
            close(gConsoleFd);
        }
        return 0;
    }

    io_connect_t conn = IO_OBJECT_NULL;
    kern_return_t kr = IOServiceOpen(service, mach_task_self(), 0u, &conn);
    IOObjectRelease(service);
    if (kr != KERN_SUCCESS || conn == IO_OBJECT_NULL) {
        bench_log("ZIZHAN_VPU_BENCH18: FAIL IOServiceOpen kr=0x%x\n", (unsigned)kr);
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
        if (query_stats(conn, 0u, &st0) != 0) {
            bench_log("ZIZHAN_VPU_BENCH18: FAIL pre-QueryStats\n");
            break;
        }
        if (st0.smmu_quarantined != 0u) {
            bench_log("ZIZHAN_VPU_BENCH18: FAIL pre-quarantined=1\n");
            break;
        }

        /* Negative admission test: 3840x2160@60 must be rejected without powering on VPU */
        {
            ZizhanVpuOpenArgs bad_open;
            ZizhanVpuOpenOut bad_out;
            size_t bad_sz = sizeof(bad_out);
            memset(&bad_open, 0, sizeof(bad_open));
            memset(&bad_out, 0, sizeof(bad_out));
            bad_open.abi_version = ZIZHAN_VPU_ABI_VERSION;
            bad_open.codec = ZIZHAN_VPU_CODEC_H264;
            bad_open.width = 3840u;
            bad_open.height = 2160u;
            bad_open.fps_num = 60u;
            bad_open.fps_den = 1u;
            const kern_return_t bkr = IOConnectCallStructMethod(
                conn, ZizhanVpuSelOpenSession, &bad_open, sizeof(bad_open), &bad_out, &bad_sz);
            ZizhanVpuStatsOut st_after_bad;
            if (bkr == KERN_SUCCESS || query_stats(conn, 0u, &st_after_bad) != 0 ||
                st_after_bad.hw_power_ons != st0.hw_power_ons) {
                bench_log("ZIZHAN_VPU_BENCH18: FAIL 4K-gate bkr=0x%x\n", (unsigned)bkr);
                break;
            }
        }

        /* Round 1: Multi-frame Annex-B + DECODE_ORDER (0x0300015b) */
        BenchRoundSummary r1;
        if (run_decode_round(conn, frames, 0 /* Annex-B */, ZIZHAN_VPU_ORDER_DECODE, &r1) != 0) {
            break;
        }

        ZizhanVpuStatsOut st_mid;
        if (query_stats(conn, 0u, &st_mid) != 0) {
            break;
        }
        bench_log("ZIZHAN_VPU_BENCH18: ROUND1_DONE frames=%u y=%u/%u u=%u/%u v=%u/%u p50_us=%u p90_us=%u pm=%u idle_armed=%u\n",
                  r1.frames_decoded, r1.first_y_avg, r1.first_y_med,
                  r1.first_u_avg, r1.first_u_med, r1.first_v_avg, r1.first_v_med,
                  r1.p50_us, r1.p90_us, st_mid.pm_state, st_mid.idle_timer_armed);

        /* Wait > 2000 ms and verify 1500 ms two-phase Step 10 autosuspend */
        usleep(2100u * 1000u);

        ZizhanVpuStatsOut st_off1;
        if (query_stats(conn, 0u, &st_off1) != 0) {
            break;
        }
        if (st_off1.pm_state != ZIZHAN_VPU_PM_OFF ||
            st_off1.active_sessions != 0u ||
            st_off1.sleep_busy != 0u ||
            st_off1.smmu_quarantined != 0u ||
            st_off1.autosuspend_offs <= st0.autosuspend_offs) {
            bench_log("ZIZHAN_VPU_BENCH18: FAIL autosuspend-1 pm=%u active=%u busy=%u q=%u auto=%u pas=%" PRId64 "\n",
                      st_off1.pm_state, st_off1.active_sessions, st_off1.sleep_busy,
                      st_off1.smmu_quarantined, st_off1.autosuspend_offs, st_off1.pas_shutdown_x0);
            break;
        }

        uint32_t total_decoded = r1.frames_decoded;
        uint32_t rounds_run = 1u;

        if (!single_round) {
            /* Round 2: Hot OFF->ACTIVE->OFF cycle with avcC + 4B length-prefixed AVCC + DISPLAY_ORDER */
            BenchRoundSummary r2;
            if (run_decode_round(conn, 8u, 1 /* AVCC */, ZIZHAN_VPU_ORDER_DISPLAY, &r2) != 0) {
                break;
            }
            total_decoded += r2.frames_decoded;
            rounds_run = 2u;

            usleep(2100u * 1000u);
            ZizhanVpuStatsOut st_off2;
            if (query_stats(conn, 0u, &st_off2) != 0 ||
                st_off2.pm_state != ZIZHAN_VPU_PM_OFF ||
                st_off2.active_sessions != 0u ||
                st_off2.sleep_busy != 0u ||
                st_off2.smmu_quarantined != 0u ||
                st_off2.hw_power_offs < st0.hw_power_offs + 2u) {
                bench_log("ZIZHAN_VPU_BENCH18: FAIL autosuspend-2\n");
                break;
            }
            st_off1 = st_off2;
        }

        /* Probe HEVC capability status (honestly reports SKIP while VPU-03a is pending) */
        const char *hevc_state = "SKIP";
        {
            ZizhanVpuOpenArgs hevc_in;
            ZizhanVpuOpenOut hevc_out;
            size_t hevc_sz = sizeof(hevc_out);
            memset(&hevc_in, 0, sizeof(hevc_in));
            memset(&hevc_out, 0, sizeof(hevc_out));
            hevc_in.abi_version = ZIZHAN_VPU_ABI_VERSION;
            hevc_in.codec = ZIZHAN_VPU_CODEC_HEVC;
            hevc_in.width = 128u;
            hevc_in.height = 128u;
            hevc_in.fps_num = 30u;
            hevc_in.fps_den = 1u;
            if (IOConnectCallStructMethod(
                    conn, ZizhanVpuSelOpenSession, &hevc_in, sizeof(hevc_in), &hevc_out, &hevc_sz) ==
                KERN_SUCCESS && hevc_out.session_id != 0u) {
                const uint64_t csid = hevc_out.session_id;
                (void)IOConnectCallScalarMethod(conn, ZizhanVpuSelCloseSession, &csid, 1u, NULL, NULL);
                usleep(2100u * 1000u);
                (void)query_stats(conn, 0u, &st_off1);
                hevc_state = "OPEN_OK";
            }
        }

        bench_log("ZIZHAN_VPU_BENCH18: PASS rounds=%u frames=%u y_avg=%u u_avg=%u v_avg=%u y_med=%u u_med=%u v_med=%u p50_us=%u p90_us=%u pm_state=%u active=%u sleep_busy=%u ons=%u offs=%u pas_x0=%" PRId64 " quarantine=%u hevc=%s\n",
                  rounds_run,
                  total_decoded,
                  r1.first_y_avg,
                  r1.first_u_avg,
                  r1.first_v_avg,
                  r1.first_y_med,
                  r1.first_u_med,
                  r1.first_v_med,
                  r1.p50_us,
                  r1.p90_us,
                  st_off1.pm_state,
                  st_off1.active_sessions,
                  st_off1.sleep_busy,
                  st_off1.hw_power_ons,
                  st_off1.hw_power_offs,
                  st_off1.pas_shutdown_x0,
                  st_off1.smmu_quarantined,
                  hevc_state);
        exit_code = 0;
    } while (false);

    (void)IOServiceClose(conn);
    if (lock_fd >= 0) {
        (void)flock(lock_fd, LOCK_UN);
        close(lock_fd);
    }
    if (gConsoleFd >= 0) {
        close(gConsoleFd);
    }
    return exit_code;
}
