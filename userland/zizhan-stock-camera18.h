/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Stock Camera.app (com.apple.camera) lightweight UIKit viewfinder takeover for MIX Fold 2 (zizhan).
 *
 * Stock 22H374 CameraUI crashes at ~267 ms because CAMCaptureEngine bypasses public
 * AVCaptureSession configuration and dereferences FigCapture / AVCaptureDeviceInternal NULLs
 * (docs/research/2026-11-29-cam-ife0-and-camera-app.md). When running inside Camera.app
 * (opt-out: zizhan_stock_camera=1), neutralize CAMCaptureEngine preheating and mount a clean
 * native UIKit viewfinder directly on top of the verified zizhan AVCaptureSession pipeline
 * (1x Main IMX766, 0.6x Ultra-Wide OV13B10, Front IMX596, AF, JPEG save to Photos, live QR). */
#ifndef ZIZHAN_STOCK_CAMERA18_H
#define ZIZHAN_STOCK_CAMERA18_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "zizhan-sw-avmux18.h"
#include "zizhan-cam-proto.h"

enum {
    ZSCAM_MODE_PHOTO = 0,
    ZSCAM_MODE_VIDEO = 1,
};

enum {
    ZSCAM_STOP_NONE = 0,
    ZSCAM_STOP_LOW_DISK = 1,
    ZSCAM_STOP_MAX_FRAMES = 2,
    ZSCAM_STOP_MAX_DURATION = 3,
};

#define ZSCAM_REC_MIN_INTERVAL_US 62000ull        /* ~15 fps pacing cap for zero-VPU sw-mjpeg-passthrough */
#define ZSCAM_REC_MAX_FRAMES      900u            /* 60 s safety cap (~15 fps) */
#define ZSCAM_REC_MAX_DURATION_US 60000000ull     /* 60 s hard segment cap (DU-183) */
#define ZSCAM_REC_MIN_FREE_BYTES  (512ull << 20)  /* 512 MiB disk headroom floor (DU-183) */

static inline int zscam_mode_toggle_allowed(int rec_active) {
    return rec_active ? 0 : 1;
}

/* Phase 73: Do not autostart AVCaptureSession / Metal SoftISP when SpringBoard
 * pre-warms Camera.app in UIApplicationStateBackground (2). Active (0) and
 * launching-to-foreground Inactive (1) autostart normally. */
static inline int zscam_should_autostart_for_app_state(long app_state) {
    return (app_state == 0l || app_state == 1l) ? 1 : 0;
}

static inline int zscam_rec_should_accept_frame(int rec_active, uint32_t frame_count,
                                                uint64_t now_us, uint64_t last_frame_us) {
    if (!rec_active || frame_count >= ZSCAM_REC_MAX_FRAMES) {
        return 0;
    }
    if (frame_count == 0u) {
        return 1;
    }
    if (now_us < last_frame_us) {
        return 0;
    }
    return (now_us - last_frame_us) >= ZSCAM_REC_MIN_INTERVAL_US ? 1 : 0;
}

static inline uint64_t zscam_rec_pts_us(uint64_t now_us, uint64_t start_us,
                                        uint64_t last_pts_us, uint32_t frame_index) {
    if (frame_index == 0u) {
        return 0ull;
    }
    uint64_t pts = (now_us > start_us) ? (now_us - start_us) : 0ull;
    if (pts <= last_pts_us) {
        pts = last_pts_us + 1000ull;
    }
    return pts;
}

static inline void zscam_status_format(char *buf, size_t cap, int active_tag, int mode,
                                       int rec_active, unsigned saved_photos,
                                       unsigned saved_videos, unsigned rec_frames,
                                       uint64_t rec_elapsed_ms) {
    if (!buf || cap == 0u) {
        return;
    }
    const char *lname = (active_tag == 4) ? "0.6x 超广角" :
                        (active_tag == 2) ? "前置自拍" : "1x 主摄";
    if (mode == ZSCAM_MODE_VIDEO) {
        if (rec_active) {
            unsigned ds = (unsigned)(rec_elapsed_ms / 100ull);
            snprintf(buf, cap, "REC %u.%us · %s · %u帧", ds / 10u, ds % 10u, lname, rec_frames);
        } else {
            snprintf(buf, cap, "MIX Fold 2 · %s · 录像 %u 段", lname, saved_videos);
        }
    } else {
        snprintf(buf, cap, "MIX Fold 2 · %s · 已拍 %u 张", lname, saved_photos);
    }
}

static inline int zscam_build_rec_path(const char *tmp_dir, unsigned seq,
                                       char *out, size_t out_sz) {
    if (!out || out_sz < 32u) {
        return 0;
    }
    const char *base = (tmp_dir && tmp_dir[0] == '/') ? tmp_dir : "/tmp";
    if (strstr(base, "..") != NULL) {
        base = "/tmp";
    }
    size_t blen = strlen(base);
    while (blen > 1u && base[blen - 1u] == '/') {
        blen--;
    }
    int n = snprintf(out, out_sz, "%.*s/zizhan_cam_rec_%u.mov",
                     (int)blen, base, seq);
    if (n <= 0 || (size_t)n >= out_sz) {
        out[0] = '\0';
        return 0;
    }
    return 1;
}

/* DU-183: Disk headroom (<512 MiB), max-frame (900) and max-duration (60 s) stop gate. */
static inline int zscam_rec_stop_reason(uint64_t free_bytes, uint32_t frame_count,
                                        uint64_t elapsed_us) {
    if (free_bytes < ZSCAM_REC_MIN_FREE_BYTES) {
        return ZSCAM_STOP_LOW_DISK;
    }
    if (frame_count >= ZSCAM_REC_MAX_FRAMES) {
        return ZSCAM_STOP_MAX_FRAMES;
    }
    if (elapsed_us >= ZSCAM_REC_MAX_DURATION_US) {
        return ZSCAM_STOP_MAX_DURATION;
    }
    return ZSCAM_STOP_NONE;
}

/* DU-181: Compute how many 48 kHz mono LPCM samples are needed to stay aligned with
 * the video timeline (clamped to ZAVMUX_AUDIO_SAMPLE_RATE / 4 per video tick so
 * dry=1 silent PCM tracks emit valid zero-PCM chunks with <= 20 ms drift). */
static inline uint32_t zscam_rec_audio_samples_due(uint64_t video_pts_us,
                                                   uint64_t emitted_samples) {
    uint64_t target_samples = ((video_pts_us + 66667ull) * ZAVMUX_AUDIO_SAMPLE_RATE) / 1000000ull;
    if (target_samples <= emitted_samples) {
        return 0u;
    }
    uint64_t delta = target_samples - emitted_samples;
    if (delta > (ZAVMUX_AUDIO_SAMPLE_RATE / 4u)) {
        delta = (ZAVMUX_AUDIO_SAMPLE_RATE / 4u);
    }
    return (uint32_t)delta;
}

/* Phase 55 (DU-173): Pure-C burst shutter, cross-lens retry generation guard, and
 * serialized Photos/assetsd save gate. Prevents rapid burst taps from piling up concurrent
 * 4 MiB RAW10/JPEG allocations or bombarding UIImageWriteToSavedPhotosAlbum concurrently,
 * and drops late 450 ms retry frames that arrive after the user switched lenses. */
#define ZSCAM_SHUTTER_COOLDOWN_US 250000ull   /* 250 ms inter-shot debounce */
#define ZSCAM_SHUTTER_TIMEOUT_US  2500000ull  /* 2.5 s self-healing capture timeout */
#define ZSCAM_SAVE_TIMEOUT_US     8000000ull  /* 8.0 s self-healing assetsd save timeout */
#define ZSCAM_MAX_PENDING_SAVES   4u

enum {
    ZSCAM_SAVE_DROPPED_FULL = 0,
    ZSCAM_SAVE_QUEUED       = 1,
    ZSCAM_SAVE_DISPATCH_NOW = 2,
};

typedef struct {
    uint32_t lens_gen;
    uint32_t capture_gen;
    uint8_t  capture_in_flight;
    uint64_t capture_start_us;
    uint64_t last_capture_us;
    uint8_t  save_in_flight;
    uint64_t save_start_us;
    uint32_t save_pending;
    uint32_t dropped_stale_lens;
    uint32_t dropped_save_overflow;
    uint32_t save_ok_count;
    uint32_t save_err_count;
} ZscamPhotoGate;

static inline void zscam_photo_gate_init(ZscamPhotoGate *g) {
    if (!g) {
        return;
    }
    memset(g, 0, sizeof(*g));
    g->lens_gen = 1u;
}

static inline void zscam_photo_gate_on_lens_switch(ZscamPhotoGate *g) {
    if (!g) {
        return;
    }
    g->lens_gen++;
    if (g->lens_gen == 0u) {
        g->lens_gen = 1u;
    }
    /* Release capture gate on lens switch so the new lens is immediately usable while
     * any delayed retry callback from the previous lens fails the lens_gen check. */
    g->capture_in_flight = 0u;
    g->last_capture_us = 0ull;
}

static inline int zscam_photo_gate_try_begin_gen(ZscamPhotoGate *g, uint64_t now_us, uint32_t *out_lens_gen) {
    if (!g) {
        return 0;
    }
    if (g->lens_gen == 0u) {
        g->lens_gen = 1u;
    }
    if (g->capture_in_flight) {
        if (now_us >= g->capture_start_us &&
            (now_us - g->capture_start_us) < ZSCAM_SHUTTER_TIMEOUT_US) {
            return 0;
        }
        g->capture_in_flight = 0u;
    }
    if (g->last_capture_us != 0ull && now_us >= g->last_capture_us &&
        (now_us - g->last_capture_us) < ZSCAM_SHUTTER_COOLDOWN_US) {
        return 0;
    }
    if (g->save_in_flight && g->save_pending >= ZSCAM_MAX_PENDING_SAVES &&
        now_us >= g->save_start_us && (now_us - g->save_start_us) < ZSCAM_SAVE_TIMEOUT_US) {
        return 0;
    }
    g->capture_in_flight = 1u;
    g->capture_gen = g->lens_gen;
    g->capture_start_us = now_us;
    g->last_capture_us = now_us;
    if (out_lens_gen) {
        *out_lens_gen = g->lens_gen;
    }
    return 1;
}

static inline int zscam_photo_gate_try_begin(ZscamPhotoGate *g, uint64_t now_us) {
    return zscam_photo_gate_try_begin_gen(g, now_us, NULL);
}

static inline int zscam_photo_gate_finish_capture_gen(ZscamPhotoGate *g, uint32_t req_lens_gen, int has_valid_photo) {
    if (!g) {
        return 0;
    }
    if (req_lens_gen != g->lens_gen) {
        if (has_valid_photo) {
            g->dropped_stale_lens++;
        }
        return 0;
    }
    g->capture_in_flight = 0u;
    if (!has_valid_photo) {
        return 0;
    }
    return 1;
}

static inline int zscam_photo_gate_finish_capture(ZscamPhotoGate *g, int has_valid_photo) {
    if (!g) {
        return 0;
    }
    return zscam_photo_gate_finish_capture_gen(g, g->capture_gen, has_valid_photo);
}

static inline int zscam_photo_gate_enqueue_save(ZscamPhotoGate *g, uint64_t now_us) {
    if (!g) {
        return ZSCAM_SAVE_DROPPED_FULL;
    }
    if (g->save_in_flight && now_us >= g->save_start_us &&
        (now_us - g->save_start_us) >= ZSCAM_SAVE_TIMEOUT_US) {
        g->save_in_flight = 0u;
    }
    if (!g->save_in_flight) {
        g->save_in_flight = 1u;
        g->save_start_us = now_us;
        return ZSCAM_SAVE_DISPATCH_NOW;
    }
    if (g->save_pending < ZSCAM_MAX_PENDING_SAVES) {
        g->save_pending++;
        return ZSCAM_SAVE_QUEUED;
    }
    g->dropped_save_overflow++;
    return ZSCAM_SAVE_DROPPED_FULL;
}

static inline int zscam_photo_gate_finish_save(ZscamPhotoGate *g, int ok, uint64_t now_us) {
    if (!g) {
        return 0;
    }
    if (ok) {
        g->save_ok_count++;
    } else {
        g->save_err_count++;
    }
    if (g->save_pending > 0u) {
        g->save_pending--;
        g->save_in_flight = 1u;
        g->save_start_us = now_us;
        return 1;
    }
    g->save_in_flight = 0u;
    return 0;
}

/* Phase 64: Compute a byte prefix <= max_bytes that never splits a multi-byte UTF-8 sequence. */
static inline size_t zscam_utf8_truncate_len(const char *utf8, size_t max_bytes) {
    if (!utf8 || max_bytes == 0u) {
        return 0u;
    }
    size_t n = 0u;
    while (n < max_bytes && utf8[n] != '\0') {
        n++;
    }
    if (utf8[n] == '\0') {
        return n;
    }
    /* Back up past any trailing continuation bytes (10xxxxxx) and the incomplete leading byte. */
    size_t cut = n;
    while (cut > 0u && (((unsigned char)utf8[cut] & 0xC0u) == 0x80u)) {
        cut--;
    }
    /* If utf8[cut] is a multi-byte lead byte whose sequence extends past n, drop it too. */
    if (cut < n) {
        return cut;
    }
    if (cut > 0u) {
        unsigned char prev = (unsigned char)utf8[cut - 1u];
        if ((prev & 0xC0u) == 0xC0u) {
            return cut - 1u;
        }
    }
    return n;
}

#ifndef ZIZHAN_STOCK_CAMERA_HOST_TEST

#include <CoreFoundation/CoreFoundation.h>
#include <CoreGraphics/CoreGraphics.h>
#include <dlfcn.h>
#include <dispatch/dispatch.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/statvfs.h>
#include <time.h>

enum {
    ZSCAM_REC_IDLE = 0,
    ZSCAM_REC_STARTING = 1,
    ZSCAM_REC_RECORDING = 2,
};

typedef struct {
    double mSampleRate;
    uint32_t mFormatID;
    uint32_t mFormatFlags;
    uint32_t mBytesPerPacket;
    uint32_t mFramesPerPacket;
    uint32_t mBytesPerFrame;
    uint32_t mChannelsPerFrame;
    uint32_t mBitsPerChannel;
    uint32_t mReserved;
} zscam_asbd_t;

typedef struct {
    int64_t value;
    int32_t timescale;
    uint32_t flags;
    int64_t epoch;
} zscam_cmtime_t;

typedef struct {
    zscam_cmtime_t duration;
    zscam_cmtime_t presentationTimeStamp;
    zscam_cmtime_t decodeTimeStamp;
} zscam_cmtiming_t;

typedef struct {
    bool installed;
    bool eng_installed;
    bool running_desired;
    int active_tag; /* 1 = 1x back, 4 = 0.6x ultra-wide, 2 = front */
    int mode;       /* ZSCAM_MODE_PHOTO / ZSCAM_MODE_VIDEO */
    int rec_active; /* atomic 0=IDLE, 1=STARTING, 2=RECORDING */
    unsigned saved_count;
    unsigned saved_videos;
    unsigned qr_count;
    unsigned rec_seq;
    unsigned rec_frames;
    uint64_t rec_start_us;
    uint64_t rec_last_frame_us;
    uint64_t rec_last_pts_us;
    id window;
    id vc;
    id preview_host;
    id preview_layer;
    id flash_overlay;
    id status_label;
    id qr_label;
    id dock_view;
    id btn_06;
    id btn_1x;
    id btn_front;
    id btn_shutter_ring;
    id btn_shutter;
    id btn_mode;
    id btn_af;
    id thumb_view;
    id last_photo_img;
    id preview_modal;
    id preview_modal_iv;
    id session;
    id photo_out;
    id video_out;
    id meta_out;
    id active_dev;
    dispatch_queue_t rec_queue;
    id rec_writer;
    id rec_input;
    id rec_audio_input;
    void *rec_vfmt; /* CMVideoFormatDescriptionRef */
    void *rec_afmt; /* CMAudioFormatDescriptionRef */
    id rec_path;    /* NSString */
    id rec_last_thumb; /* UIImage (rec_queue-only) */
    zavmux_state_t rec_avmux;
    ZscamPhotoGate photo_gate;
    id save_ring[ZSCAM_MAX_PENDING_SAVES];
    uint32_t save_head;
    uint32_t save_tail;
    int rec_lens_tag;
    long rec_win_ori;
    int rec_lid_closed;
    long rec_thumb_ui_ori;
    char rec_dir_buf[256];
} ZizhanStockCamState;

static ZizhanStockCamState g_zscam;
static pthread_mutex_t g_zscam_install_lock = PTHREAD_MUTEX_INITIALIZER;

static inline uint64_t zscam_mono_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ull + (uint64_t)ts.tv_nsec / 1000ull;
}

static inline void *zscam_dlsym_fw(const char *sym, const char *fw_path) {
    void *p = dlsym(RTLD_DEFAULT, sym);
    if (!p && fw_path) {
        void *h = dlopen(fw_path, RTLD_LAZY | RTLD_GLOBAL);
        if (h) {
            p = dlsym(h, sym);
        }
    }
    return p;
}

static inline id zscam_nsstr(const char *s) {
    Class c = objc_lookUpClass("NSString");
    if (!c || !s) {
        return nil;
    }
    return ((id(*)(Class, SEL, const char *))objc_msgSend)(
        c, sel_registerName("stringWithUTF8String:"), s);
}

static inline id zscam_color(double r, double g, double b, double a) {
    Class c = objc_lookUpClass("UIColor");
    if (!c) {
        return nil;
    }
    return ((id(*)(Class, SEL, CGFloat, CGFloat, CGFloat, CGFloat))objc_msgSend)(
        c, sel_registerName("colorWithRed:green:blue:alpha:"),
        (CGFloat)r, (CGFloat)g, (CGFloat)b, (CGFloat)a);
}

static inline id zscam_font_bold(double sz) {
    Class c = objc_lookUpClass("UIFont");
    if (!c) {
        return nil;
    }
    return ((id(*)(Class, SEL, CGFloat))objc_msgSend)(
        c, sel_registerName("boldSystemFontOfSize:"), (CGFloat)sz);
}

static inline id zscam_str_const(const char *sym) {
    void *p = dlsym(RTLD_DEFAULT, sym);
    return p ? *(id *)p : nil;
}

static void zscam_update_ui(void) {
    if (!g_zscam.vc) {
        return;
    }
    int rec_on = (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE) != ZSCAM_REC_IDLE) ? 1 : 0;
    uint64_t rec_start_us = __atomic_load_n(&g_zscam.rec_start_us, __ATOMIC_RELAXED);
    unsigned rec_frames = __atomic_load_n(&g_zscam.rec_frames, __ATOMIC_RELAXED);
    uint64_t elapsed_ms = 0ull;
    if (rec_on && rec_start_us > 0ull) {
        uint64_t now = zscam_mono_us();
        if (now > rec_start_us) {
            elapsed_ms = (now - rec_start_us) / 1000ull;
        }
    }
    char buf[128];
    zscam_status_format(buf, sizeof(buf), g_zscam.active_tag, g_zscam.mode, rec_on,
                        g_zscam.saved_count, g_zscam.saved_videos, rec_frames, elapsed_ms);
    if (g_zscam.status_label) {
        ((void(*)(id, SEL, id))objc_msgSend)(
            g_zscam.status_label, sel_registerName("setText:"), zscam_nsstr(buf));
        id st_bg = (g_zscam.mode == ZSCAM_MODE_VIDEO && rec_on)
            ? zscam_color(0.76, 0.12, 0.14, 0.88)
            : zscam_color(0.06, 0.07, 0.10, 0.72);
        ((void(*)(id, SEL, id))objc_msgSend)(
            g_zscam.status_label, sel_registerName("setBackgroundColor:"), st_bg);
    }
    id active_bg = zscam_color(0.98, 0.80, 0.08, 1.0);
    id idle_bg   = zscam_color(0.14, 0.16, 0.20, 0.82);
    id dark_txt  = zscam_color(0.05, 0.05, 0.06, 1.0);
    id light_txt = zscam_color(0.96, 0.97, 0.99, 1.0);
    id btns[3] = {g_zscam.btn_06, g_zscam.btn_1x, g_zscam.btn_front};
    int tags[3] = {4, 1, 2};
    for (int i = 0; i < 3; ++i) {
        if (!btns[i]) {
            continue;
        }
        bool sel = (tags[i] == g_zscam.active_tag);
        ((void(*)(id, SEL, id))objc_msgSend)(
            btns[i], sel_registerName("setBackgroundColor:"), sel ? active_bg : idle_bg);
        ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
            btns[i], sel_registerName("setTitleColor:forState:"),
            sel ? dark_txt : light_txt, 0ul);
    }
    if (g_zscam.btn_mode) {
        const char *mtxt = (g_zscam.mode == ZSCAM_MODE_VIDEO) ? "录像" : "照片";
        ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
            g_zscam.btn_mode, sel_registerName("setTitle:forState:"), zscam_nsstr(mtxt), 0ul);
        ((void(*)(id, SEL, id))objc_msgSend)(
            g_zscam.btn_mode, sel_registerName("setBackgroundColor:"),
            (g_zscam.mode == ZSCAM_MODE_VIDEO) ? zscam_color(0.86, 0.20, 0.20, 0.92)
                                               : zscam_color(0.18, 0.22, 0.30, 0.88));
    }
    if (g_zscam.btn_shutter) {
        id sh_col = (g_zscam.mode == ZSCAM_MODE_VIDEO)
            ? zscam_color(0.94, 0.20, 0.20, 0.98)
            : zscam_color(1.0, 1.0, 1.0, 0.96);
        ((void(*)(id, SEL, id))objc_msgSend)(
            g_zscam.btn_shutter, sel_registerName("setBackgroundColor:"), sh_col);
        id slyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.btn_shutter, sel_registerName("layer"));
        if (slyr) {
            CGFloat rad = (g_zscam.mode == ZSCAM_MODE_VIDEO && rec_on) ? 10.0 : 30.0;
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(slyr, sel_registerName("setCornerRadius:"), rad);
        }
    }
}

static id zscam_find_device(int tag) {
    Class disc_cls = objc_lookUpClass("AVCaptureDeviceDiscoverySession");
    Class arr_cls  = objc_lookUpClass("NSArray");
    if (!disc_cls || !arr_cls) {
        return nil;
    }
    id wide  = zscam_str_const("AVCaptureDeviceTypeBuiltInWideAngleCamera");
    id ultra = zscam_str_const("AVCaptureDeviceTypeBuiltInUltraWideCamera");
    id media = zscam_str_const("AVMediaTypeVideo");
    if (!wide || !media) {
        return nil;
    }
    id types = ultra
        ? ((id(*)(Class, SEL, id *, unsigned long))objc_msgSend)(
              arr_cls, sel_registerName("arrayWithObjects:count:"), (id[]){wide, ultra}, 2ul)
        : ((id(*)(Class, SEL, id))objc_msgSend)(
              arr_cls, sel_registerName("arrayWithObject:"), wide);
    id disc = ((id(*)(Class, SEL, id, id, long))objc_msgSend)(
        disc_cls,
        sel_registerName("discoverySessionWithDeviceTypes:mediaType:position:"),
        types, media, 0l);
    if (!disc) {
        return nil;
    }
    id devs = ((id(*)(id, SEL))objc_msgSend)(disc, sel_registerName("devices"));
    unsigned long cnt = devs ? ((unsigned long(*)(id, SEL))objc_msgSend)(devs, sel_registerName("count")) : 0ul;
    id want_type = (tag == 4 && ultra) ? ultra : wide;
    long want_pos = (tag == 2) ? 2l : 1l; /* AVCaptureDevicePositionFront=2, Back=1 */
    id fallback = nil;
    for (unsigned long i = 0; i < cnt; ++i) {
        id d = ((id(*)(id, SEL, unsigned long))objc_msgSend)(devs, sel_registerName("objectAtIndex:"), i);
        if (!d) {
            continue;
        }
        if (!fallback) {
            fallback = d;
        }
        long pos = ((long(*)(id, SEL))objc_msgSend)(d, sel_registerName("position"));
        id dt = ((id(*)(id, SEL))objc_msgSend)(d, sel_registerName("deviceType"));
        bool type_ok = (dt == want_type) ||
                       (dt && want_type &&
                        ((BOOL(*)(id, SEL, id))objc_msgSend)(dt, sel_registerName("isEqualToString:"), want_type));
        if (pos == want_pos && type_ok) {
            return d;
        }
    }
    return fallback;
}

static void zscam_rec_stop(void);

static void zscam_switch_lens(int tag) {
    if (!g_zscam.session) {
        return;
    }
    /* DU-341: Cleanly finalize any active video recording before changing sensor/mirror geometry. */
    if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE)) {
        zscam_rec_stop();
    }
    id dev = zscam_find_device(tag);
    if (!dev) {
        return;
    }
    Class in_cls = objc_lookUpClass("AVCaptureDeviceInput");
    if (!in_cls) {
        return;
    }
    id err = nil;
    id input = ((id(*)(Class, SEL, id, id *))objc_msgSend)(
        in_cls, sel_registerName("deviceInputWithDevice:error:"), dev, &err);
    if (!input) {
        return;
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("beginConfiguration"));
    id old_inputs = ((id(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("inputs"));
    unsigned long ic = old_inputs ? ((unsigned long(*)(id, SEL))objc_msgSend)(old_inputs, sel_registerName("count")) : 0ul;
    for (unsigned long i = 0; i < ic; ++i) {
        id oi = ((id(*)(id, SEL, unsigned long))objc_msgSend)(old_inputs, sel_registerName("objectAtIndex:"), i);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("removeInput:"), oi);
    }
    bool added_input = false;
    if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddInput:"), input)) {
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addInput:"), input);
        added_input = true;
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("commitConfiguration"));
    if (added_input) {
        g_zscam.active_tag = tag;
        id old_dev = g_zscam.active_dev;
        g_zscam.active_dev = ((id(*)(id, SEL))objc_msgSend)(dev, sel_registerName("retain"));
        if (old_dev) {
            ((void(*)(id, SEL))objc_msgSend)(old_dev, sel_registerName("release"));
        }
        zscam_photo_gate_on_lens_switch(&g_zscam.photo_gate);
    }
    zscam_update_ui();
    if (g_zscam.running_desired &&
        !((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("startRunning"));
    }
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: READY lens=%d running=%d\n",
            tag, (int)((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning")));
    fflush(stderr);
}

static void zscam_setup_session(void) {
    if (g_zscam.session) {
        return;
    }
    Class sess_cls  = objc_lookUpClass("AVCaptureSession");
    Class photo_cls = objc_lookUpClass("AVCapturePhotoOutput");
    Class meta_cls  = objc_lookUpClass("AVCaptureMetadataOutput");
    Class prev_cls  = objc_lookUpClass("AVCaptureVideoPreviewLayer");
    if (!sess_cls || !photo_cls || !prev_cls) {
        return;
    }
    g_zscam.session = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(sess_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    zscam_photo_gate_init(&g_zscam.photo_gate);
    g_zscam.photo_out = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(photo_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddOutput:"), g_zscam.photo_out)) {
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addOutput:"), g_zscam.photo_out);
    }
    Class vdo_cls = objc_lookUpClass("AVCaptureVideoDataOutput");
    Class dict_cls = objc_lookUpClass("NSDictionary");
    Class num_cls = objc_lookUpClass("NSNumber");
    if (vdo_cls && dict_cls && num_cls) {
        g_zscam.rec_queue = dispatch_queue_create("com.zizhan.stockcam.rec", DISPATCH_QUEUE_SERIAL);
        g_zscam.video_out = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(vdo_cls, sel_registerName("alloc")),
            sel_registerName("init"));
        id fmt_key = zscam_str_const("kCVPixelBufferPixelFormatTypeKey");
        if (!fmt_key) {
            void *p = zscam_dlsym_fw("kCVPixelBufferPixelFormatTypeKey",
                                     "/System/Library/Frameworks/CoreVideo.framework/CoreVideo");
            fmt_key = p ? *(id *)p : nil;
        }
        if (fmt_key && g_zscam.video_out) {
            id bgra_num = ((id(*)(Class, SEL, unsigned int))objc_msgSend)(
                num_cls, sel_registerName("numberWithUnsignedInt:"), 0x42475241u /* kCVPixelFormatType_32BGRA */);
            id vsettings = ((id(*)(Class, SEL, id, id))objc_msgSend)(
                dict_cls, sel_registerName("dictionaryWithObject:forKey:"), bgra_num, fmt_key);
            ((void(*)(id, SEL, id))objc_msgSend)(
                g_zscam.video_out, sel_registerName("setVideoSettings:"), vsettings);
        }
        if (g_zscam.video_out && g_zscam.rec_queue) {
            ((void(*)(id, SEL, BOOL))objc_msgSend)(
                g_zscam.video_out, sel_registerName("setAlwaysDiscardsLateVideoFrames:"), YES);
            ((void(*)(id, SEL, id, dispatch_queue_t))objc_msgSend)(
                g_zscam.video_out, sel_registerName("setSampleBufferDelegate:queue:"),
                g_zscam.vc, g_zscam.rec_queue);
            if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddOutput:"), g_zscam.video_out)) {
                ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addOutput:"), g_zscam.video_out);
            }
        }
    }
    if (meta_cls) {
        g_zscam.meta_out = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(meta_cls, sel_registerName("alloc")),
            sel_registerName("init"));
        if (((BOOL(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("canAddOutput:"), g_zscam.meta_out)) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.session, sel_registerName("addOutput:"), g_zscam.meta_out);
            ((void(*)(id, SEL, id, dispatch_queue_t))objc_msgSend)(
                g_zscam.meta_out, sel_registerName("setMetadataObjectsDelegate:queue:"),
                g_zscam.vc, dispatch_get_main_queue());
            id qr_type = zscam_str_const("AVMetadataObjectTypeQRCode");
            Class arr_cls = objc_lookUpClass("NSArray");
            if (qr_type && arr_cls) {
                id arr = ((id(*)(Class, SEL, id))objc_msgSend)(
                    arr_cls, sel_registerName("arrayWithObject:"), qr_type);
                ((void(*)(id, SEL, id))objc_msgSend)(
                    g_zscam.meta_out, sel_registerName("setMetadataObjectTypes:"), arr);
            }
        }
    }
    g_zscam.preview_layer = ((id(*)(Class, SEL, id))objc_msgSend)(
        prev_cls, sel_registerName("layerWithSession:"), g_zscam.session);
    if (g_zscam.preview_layer) {
        ((id(*)(id, SEL))objc_msgSend)(g_zscam.preview_layer, sel_registerName("retain"));
        id grav = zscam_str_const("AVLayerVideoGravityResizeAspectFill");
        if (grav) {
            ((void(*)(id, SEL, id))objc_msgSend)(
                g_zscam.preview_layer, sel_registerName("setVideoGravity:"), grav);
        }
        id host_layer = ((id(*)(id, SEL))objc_msgSend)(g_zscam.preview_host, sel_registerName("layer"));
        ((void(*)(id, SEL, id))objc_msgSend)(
            host_layer, sel_registerName("addSublayer:"), g_zscam.preview_layer);
    }
    long app_state = 0l;
    Class app_cls = objc_lookUpClass("UIApplication");
    if (app_cls) {
        id shared_app = ((id(*)(Class, SEL))objc_msgSend)(app_cls, sel_registerName("sharedApplication"));
        if (shared_app) {
            app_state = ((long(*)(id, SEL))objc_msgSend)(shared_app, sel_registerName("applicationState"));
        }
    }
    g_zscam.running_desired = (zscam_should_autostart_for_app_state(app_state) != 0);
    zscam_switch_lens(1);
}

static id zscam_make_btn(const char *title, id target, SEL action, long tag, double font_sz) {
    Class bcls = objc_lookUpClass("UIButton");
    if (!bcls) {
        return nil;
    }
    id b = ((id(*)(Class, SEL, long))objc_msgSend)(
        bcls, sel_registerName("buttonWithType:"), 1l); /* UIButtonTypeSystem */
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
        b, sel_registerName("setTitle:forState:"), zscam_nsstr(title), 0ul);
    ((void(*)(id, SEL, id, unsigned long))objc_msgSend)(
        b, sel_registerName("setTitleColor:forState:"), zscam_color(1.0, 1.0, 1.0, 1.0), 0ul);
    id tl = ((id(*)(id, SEL))objc_msgSend)(b, sel_registerName("titleLabel"));
    if (tl) {
        ((void(*)(id, SEL, id))objc_msgSend)(tl, sel_registerName("setFont:"), zscam_font_bold(font_sz));
    }
    ((void(*)(id, SEL, long))objc_msgSend)(b, sel_registerName("setTag:"), tag);
    ((void(*)(id, SEL, id, SEL, unsigned long))objc_msgSend)(
        b, sel_registerName("addTarget:action:forControlEvents:"), target, action, 1ul << 6); /* TouchUpInside */
    ((id(*)(id, SEL))objc_msgSend)(b, sel_registerName("retain"));
    return b;
}

static void zscam_vc_viewDidLoad(id self, SEL _cmd) {
    (void)_cmd;
    struct objc_super sup = {self, objc_lookUpClass("UIViewController")};
    ((void(*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel_registerName("viewDidLoad"));

    id root = ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("view"));
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("setBackgroundColor:"), zscam_color(0.0, 0.0, 0.0, 1.0));

    Class vcls = objc_lookUpClass("UIView");
    Class lcls = objc_lookUpClass("UILabel");
    if (!vcls || !lcls) {
        return;
    }
    g_zscam.preview_host = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_host, sel_registerName("setBackgroundColor:"), zscam_color(0.02, 0.02, 0.03, 1.0));
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.preview_host, sel_registerName("setClipsToBounds:"), YES);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.preview_host);

    g_zscam.flash_overlay = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setBackgroundColor:"), zscam_color(1.0, 1.0, 1.0, 1.0));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.0);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.flash_overlay, sel_registerName("setUserInteractionEnabled:"), NO);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.flash_overlay);

    g_zscam.status_label = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(lcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setBackgroundColor:"), zscam_color(0.06, 0.07, 0.10, 0.72));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setTextColor:"), zscam_color(0.96, 0.97, 0.99, 1.0));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.status_label, sel_registerName("setFont:"), zscam_font_bold(14.0));
    ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.status_label, sel_registerName("setTextAlignment:"), 1l);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.status_label, sel_registerName("setClipsToBounds:"), YES);
    id sl = ((id(*)(id, SEL))objc_msgSend)(g_zscam.status_label, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(sl, sel_registerName("setCornerRadius:"), (CGFloat)14.0);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.status_label);

    g_zscam.qr_label = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(lcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setBackgroundColor:"), zscam_color(0.98, 0.80, 0.08, 0.92));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setTextColor:"), zscam_color(0.06, 0.06, 0.08, 1.0));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setFont:"), zscam_font_bold(13.0));
    ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.qr_label, sel_registerName("setTextAlignment:"), 1l);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setHidden:"), YES);
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setClipsToBounds:"), YES);
    id ql = ((id(*)(id, SEL))objc_msgSend)(g_zscam.qr_label, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(ql, sel_registerName("setCornerRadius:"), (CGFloat)12.0);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.qr_label);

    g_zscam.dock_view = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("setBackgroundColor:"), zscam_color(0.04, 0.05, 0.07, 0.78));
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.dock_view);

    g_zscam.btn_06    = zscam_make_btn("0.6x", self, sel_registerName("zscamOnLens:"), 4l, 15.0);
    g_zscam.btn_1x    = zscam_make_btn("1x",   self, sel_registerName("zscamOnLens:"), 1l, 15.0);
    g_zscam.btn_front = zscam_make_btn("前置", self, sel_registerName("zscamOnLens:"), 2l, 15.0);
    g_zscam.btn_mode  = zscam_make_btn("照片", self, sel_registerName("zscamOnMode"),  30l, 14.0);
    g_zscam.btn_af    = zscam_make_btn("AF",   self, sel_registerName("zscamOnAf"),   10l, 14.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_mode, sel_registerName("setBackgroundColor:"), zscam_color(0.18, 0.22, 0.30, 0.88));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_af, sel_registerName("setBackgroundColor:"), zscam_color(0.18, 0.22, 0.30, 0.88));

    id pill_btns[5] = {g_zscam.btn_06, g_zscam.btn_1x, g_zscam.btn_front, g_zscam.btn_mode, g_zscam.btn_af};
    for (int i = 0; i < 5; ++i) {
        if (!pill_btns[i]) {
            continue;
        }
        id lyr = ((id(*)(id, SEL))objc_msgSend)(pill_btns[i], sel_registerName("layer"));
        ((void(*)(id, SEL, CGFloat))objc_msgSend)(lyr, sel_registerName("setCornerRadius:"), (CGFloat)16.0);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), pill_btns[i]);
    }

    g_zscam.btn_shutter_ring = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")), sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_shutter_ring, sel_registerName("setBackgroundColor:"), zscam_color(0.0, 0.0, 0.0, 0.0));
    id rlyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.btn_shutter_ring, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(rlyr, sel_registerName("setCornerRadius:"), (CGFloat)38.0);
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(rlyr, sel_registerName("setBorderWidth:"), (CGFloat)4.0);
    CGColorRef wcg = ((CGColorRef(*)(id, SEL))objc_msgSend)(zscam_color(1.0, 1.0, 1.0, 0.95), sel_registerName("CGColor"));
    ((void(*)(id, SEL, CGColorRef))objc_msgSend)(rlyr, sel_registerName("setBorderColor:"), wcg);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.btn_shutter_ring);

    g_zscam.btn_shutter = zscam_make_btn("", self, sel_registerName("zscamOnShutter"), 20l, 15.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.btn_shutter, sel_registerName("setBackgroundColor:"), zscam_color(1.0, 1.0, 1.0, 0.96));
    id slyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.btn_shutter, sel_registerName("layer"));
    ((void(*)(id, SEL, CGFloat))objc_msgSend)(slyr, sel_registerName("setCornerRadius:"), (CGFloat)30.0);
    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.btn_shutter);

    Class ivcls = objc_lookUpClass("UIImageView");
    if (ivcls) {
        g_zscam.thumb_view = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(ivcls, sel_registerName("alloc")), sel_registerName("init"));
        if (g_zscam.thumb_view) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setBackgroundColor:"), zscam_color(0.14, 0.16, 0.20, 0.85));
            ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setContentMode:"), 2l); /* ScaleAspectFill */
            ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setClipsToBounds:"), YES);
            id tlyr = ((id(*)(id, SEL))objc_msgSend)(g_zscam.thumb_view, sel_registerName("layer"));
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(tlyr, sel_registerName("setCornerRadius:"), (CGFloat)10.0);
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(tlyr, sel_registerName("setBorderWidth:"), (CGFloat)1.5);
            ((void(*)(id, SEL, CGColorRef))objc_msgSend)(tlyr, sel_registerName("setBorderColor:"), wcg);
            ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setUserInteractionEnabled:"), YES);
            Class thumb_tap_cls = objc_lookUpClass("UITapGestureRecognizer");
            if (thumb_tap_cls) {
                id ttap = ((id(*)(id, SEL, id, SEL))objc_msgSend)(
                    ((id(*)(Class, SEL))objc_msgSend)(thumb_tap_cls, sel_registerName("alloc")),
                    sel_registerName("initWithTarget:action:"), self, sel_registerName("zscamOnOpenPhotos"));
                if (ttap) {
                    ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.thumb_view, sel_registerName("addGestureRecognizer:"), ttap);
                    ((void(*)(id, SEL))objc_msgSend)(ttap, sel_registerName("release"));
                }
            }
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.dock_view, sel_registerName("addSubview:"), g_zscam.thumb_view);
        }
    }

    Class tap_cls = objc_lookUpClass("UITapGestureRecognizer");
    if (tap_cls) {
        id tap = ((id(*)(id, SEL, id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(tap_cls, sel_registerName("alloc")),
            sel_registerName("initWithTarget:action:"), self, sel_registerName("zscamOnAf"));
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_host, sel_registerName("addGestureRecognizer:"), tap);
        ((void(*)(id, SEL))objc_msgSend)(tap, sel_registerName("release"));
    }

    zscam_setup_session();
    zscam_update_ui();
}

static void zscam_vc_layout(id self, SEL _cmd) {
    (void)_cmd;
    struct objc_super sup = {self, objc_lookUpClass("UIViewController")};
    ((void(*)(struct objc_super *, SEL))objc_msgSendSuper)(&sup, sel_registerName("viewDidLayoutSubviews"));

    id root = ((id(*)(id, SEL))objc_msgSend)(self, sel_registerName("view"));
    CGRect b = ((CGRect(*)(id, SEL))objc_msgSend)(root, sel_registerName("bounds"));
    CGFloat w = b.size.width;
    CGFloat h = b.size.height;
    CGFloat dock_h = 152.0;
    CGFloat prev_h = (h > dock_h + 60.0) ? (h - dock_h) : h;

    if (g_zscam.preview_host) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.preview_host, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    if (g_zscam.preview_layer) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.preview_layer, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    if (g_zscam.flash_overlay) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.flash_overlay, sel_registerName("setFrame:"), CGRectMake(0.0, 0.0, w, prev_h));
    }
    CGFloat st_w = (w > 300.0) ? 280.0 : (w - 24.0);
    if (g_zscam.status_label) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.status_label, sel_registerName("setFrame:"),
            CGRectMake((w - st_w) * 0.5, 42.0, st_w, 32.0));
    }
    if (g_zscam.qr_label) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.qr_label, sel_registerName("setFrame:"),
            CGRectMake(20.0, 84.0, w - 40.0, 30.0));
    }
    if (g_zscam.dock_view) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.dock_view, sel_registerName("setFrame:"), CGRectMake(0.0, h - dock_h, w, dock_h));
    }
    CGFloat cx = w * 0.5;
    CGFloat pill_y = 12.0;
    CGFloat pill_w = 68.0, pill_h = 36.0, gap = 12.0;
    if (g_zscam.btn_06) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_06, sel_registerName("setFrame:"),
            CGRectMake(cx - pill_w * 1.5 - gap, pill_y, pill_w, pill_h));
    }
    if (g_zscam.btn_1x) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_1x, sel_registerName("setFrame:"),
            CGRectMake(cx - pill_w * 0.5, pill_y, pill_w, pill_h));
    }
    if (g_zscam.btn_front) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_front, sel_registerName("setFrame:"),
            CGRectMake(cx + pill_w * 0.5 + gap, pill_y, pill_w, pill_h));
    }
    CGFloat sh_y = 60.0;
    if (g_zscam.btn_shutter_ring) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_shutter_ring, sel_registerName("setFrame:"),
            CGRectMake(cx - 38.0, sh_y, 76.0, 76.0));
    }
    if (g_zscam.btn_shutter) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_shutter, sel_registerName("setFrame:"),
            CGRectMake(cx - 30.0, sh_y + 8.0, 60.0, 60.0));
    }
    if (g_zscam.btn_mode) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_mode, sel_registerName("setFrame:"),
            CGRectMake(cx + 68.0, sh_y + 2.0, 62.0, 32.0));
    }
    if (g_zscam.btn_af) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.btn_af, sel_registerName("setFrame:"),
            CGRectMake(cx + 68.0, sh_y + 40.0, 62.0, 32.0));
    }
    if (g_zscam.thumb_view) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(
            g_zscam.thumb_view, sel_registerName("setFrame:"),
            CGRectMake(cx - 126.0, sh_y + 11.0, 54.0, 54.0));
    }
}

static void zscam_rec_release_writer_locked(void) {
    if (g_zscam.rec_input) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_input, sel_registerName("release"));
        g_zscam.rec_input = nil;
    }
    if (g_zscam.rec_audio_input) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_audio_input, sel_registerName("release"));
        g_zscam.rec_audio_input = nil;
    }
    if (g_zscam.rec_writer) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_writer, sel_registerName("release"));
        g_zscam.rec_writer = nil;
    }
    if (g_zscam.rec_vfmt) {
        CFRelease((CFTypeRef)g_zscam.rec_vfmt);
        g_zscam.rec_vfmt = NULL;
    }
    if (g_zscam.rec_afmt) {
        CFRelease((CFTypeRef)g_zscam.rec_afmt);
        g_zscam.rec_afmt = NULL;
    }
    if (g_zscam.rec_path) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_path, sel_registerName("release"));
        g_zscam.rec_path = nil;
    }
    if (g_zscam.rec_last_thumb) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_last_thumb, sel_registerName("release"));
        g_zscam.rec_last_thumb = nil;
    }
}

static uint64_t zscam_free_disk_bytes(const char *dir_path) {
    struct statvfs st;
    const char *p = (dir_path && dir_path[0] == '/') ? dir_path : "/tmp";
    if (statvfs(p, &st) != 0) {
        return UINT64_MAX;
    }
    return (uint64_t)st.f_bavail * (uint64_t)st.f_frsize;
}

static void zscam_rec_stop(void) {
    int was_active = __atomic_exchange_n(&g_zscam.rec_active, ZSCAM_REC_IDLE, __ATOMIC_ACQ_REL);
    if (was_active == ZSCAM_REC_IDLE) {
        return;
    }
    zscam_update_ui();
    if (!g_zscam.rec_queue) {
        return;
    }
    dispatch_async(g_zscam.rec_queue, ^{
        id writer = g_zscam.rec_writer;
        id input  = g_zscam.rec_input;
        id ainput = g_zscam.rec_audio_input;
        id path   = g_zscam.rec_path;
        id thumb  = g_zscam.rec_last_thumb;
        unsigned frames = __atomic_load_n(&g_zscam.rec_frames, __ATOMIC_RELAXED);
        uint64_t asamples = g_zscam.rec_avmux.audio_samples;
        int64_t drift_ms = zavmux_drift_ms(&g_zscam.rec_avmux);
        int lens = g_zscam.rec_lens_tag ? g_zscam.rec_lens_tag : 1;
        if (!writer || !input || !path || frames == 0u) {
            fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO abort frames=%u lens=%d\n", frames, lens);
            fflush(stderr);
            if (path) {
                Class fm_cls = objc_lookUpClass("NSFileManager");
                if (fm_cls) {
                    id fm = ((id(*)(Class, SEL))objc_msgSend)(fm_cls, sel_registerName("defaultManager"));
                    ((BOOL(*)(id, SEL, id, id *))objc_msgSend)(
                        fm, sel_registerName("removeItemAtPath:error:"), path, NULL);
                }
            }
            zscam_rec_release_writer_locked();
            dispatch_async(dispatch_get_main_queue(), ^{
                zscam_update_ui();
            });
            return;
        }
        ((id(*)(id, SEL))objc_msgSend)(writer, sel_registerName("retain"));
        ((id(*)(id, SEL))objc_msgSend)(path, sel_registerName("retain"));
        if (thumb) {
            ((id(*)(id, SEL))objc_msgSend)(thumb, sel_registerName("retain"));
        }
        ((void(*)(id, SEL))objc_msgSend)(input, sel_registerName("markAsFinished"));
        if (ainput) {
            ((void(*)(id, SEL))objc_msgSend)(ainput, sel_registerName("markAsFinished"));
        }
        g_zscam.rec_avmux.active = false;
        zscam_rec_release_writer_locked();

        void (^done_blk)(void) = ^{
            long st = ((long(*)(id, SEL))objc_msgSend)(writer, sel_registerName("status"));
            Class fm_cls = objc_lookUpClass("NSFileManager");
            unsigned long fsize = 0ul;
            if (fm_cls) {
                id fm = ((id(*)(Class, SEL))objc_msgSend)(fm_cls, sel_registerName("defaultManager"));
                id err = nil;
                id attrs = ((id(*)(id, SEL, id, id *))objc_msgSend)(
                    fm, sel_registerName("attributesOfItemAtPath:error:"), path, &err);
                if (attrs) {
                    id sz_obj = ((id(*)(id, SEL, id))objc_msgSend)(
                        attrs, sel_registerName("objectForKey:"), zscam_nsstr("NSFileSize"));
                    if (sz_obj) {
                        fsize = ((unsigned long(*)(id, SEL))objc_msgSend)(
                            sz_obj, sel_registerName("unsignedLongLongValue"));
                    }
                }
            }
            if (st == 2l /* AVAssetWriterStatusCompleted */ && fsize > 1024ul) {
                typedef void (*SaveVidFn)(id, id, SEL, void *);
                SaveVidFn save_vid = (SaveVidFn)zscam_dlsym_fw(
                    "UISaveVideoAtPathToSavedPhotosAlbum",
                    "/System/Library/Frameworks/UIKit.framework/UIKit");
                dispatch_async(dispatch_get_main_queue(), ^{
                    if (thumb) {
                        id old_img = g_zscam.last_photo_img;
                        g_zscam.last_photo_img = ((id(*)(id, SEL))objc_msgSend)(thumb, sel_registerName("retain"));
                        if (old_img) {
                            ((void(*)(id, SEL))objc_msgSend)(old_img, sel_registerName("release"));
                        }
                        if (g_zscam.thumb_view) {
                            ((void(*)(id, SEL, id))objc_msgSend)(
                                g_zscam.thumb_view, sel_registerName("setImage:"), thumb);
                        }
                    }
                    if (save_vid) {
                        save_vid(path, nil, NULL, NULL);
                    }
                    g_zscam.saved_videos++;
                    zscam_update_ui();
                    fprintf(stderr,
                            "ZIZHAN_STOCK_CAMERA: VIDEO saved=%luB frames=%u pcm_samples=%llu drift_ms=%lld lens=%d codec=sw-mjpeg-lpcm-passthrough count=%u\n",
                            fsize, frames, (unsigned long long)asamples, (long long)drift_ms, lens, g_zscam.saved_videos);
                    fflush(stderr);
                    if (thumb) {
                        ((void(*)(id, SEL))objc_msgSend)(thumb, sel_registerName("release"));
                    }
                    ((void(*)(id, SEL))objc_msgSend)(path, sel_registerName("release"));
                    ((void(*)(id, SEL))objc_msgSend)(writer, sel_registerName("release"));
                });
            } else {
                fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO fail status=%ld bytes=%lu frames=%u\n",
                        st, fsize, frames);
                fflush(stderr);
                if (fm_cls) {
                    id fm = ((id(*)(Class, SEL))objc_msgSend)(fm_cls, sel_registerName("defaultManager"));
                    ((BOOL(*)(id, SEL, id, id *))objc_msgSend)(
                        fm, sel_registerName("removeItemAtPath:error:"), path, NULL);
                }
                dispatch_async(dispatch_get_main_queue(), ^{
                    zscam_update_ui();
                    if (thumb) {
                        ((void(*)(id, SEL))objc_msgSend)(thumb, sel_registerName("release"));
                    }
                    ((void(*)(id, SEL))objc_msgSend)(path, sel_registerName("release"));
                    ((void(*)(id, SEL))objc_msgSend)(writer, sel_registerName("release"));
                });
            }
        };
        ((void(*)(id, SEL, void (^)(void)))objc_msgSend)(
            writer, sel_registerName("finishWritingWithCompletionHandler:"), done_blk);
    });
}

static void zscam_rec_start(void) {
    if (!g_zscam.rec_queue) {
        return;
    }
    int expected = ZSCAM_REC_IDLE;
    if (!__atomic_compare_exchange_n(&g_zscam.rec_active, &expected, ZSCAM_REC_STARTING,
                                     false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return;
    }
    g_zscam.rec_seq++;
    const unsigned seq = g_zscam.rec_seq;
    const uint64_t start_us = zscam_mono_us();
    const long win_ori = zcam_current_win_ori_safe();
    const int lid_closed = (int)(((uint32_t)zizhan_cam_ctl_query() >> 6) & 1u);
    const int unmirror_front = boot_option("zizhan_cam_front_unmirror=1") ? 1 : 0;
    const int exif_ori = zizhan_cam_photo_exif_orientation(
        lid_closed, win_ori, g_zscam.active_tag, unmirror_front);
    const long thumb_ui_ori = zizhan_cam_uiimage_orientation_for_exif(exif_ori);
    const int lens_tag = g_zscam.active_tag;
    zscam_update_ui();
    /* Phase 58/64: Serialize all mutable recording state on serial rec_queue and atomically
     * transition STARTING (1) -> RECORDING (2) so rapid double-tap or start->stop never races. */
    dispatch_async(g_zscam.rec_queue, ^{
        zscam_rec_release_writer_locked();
        __atomic_store_n(&g_zscam.rec_frames, 0u, __ATOMIC_RELAXED);
        __atomic_store_n(&g_zscam.rec_start_us, start_us, __ATOMIC_RELAXED);
        g_zscam.rec_last_frame_us = 0ull;
        g_zscam.rec_last_pts_us = 0ull;
        g_zscam.rec_lens_tag = lens_tag;
        g_zscam.rec_win_ori = win_ori;
        g_zscam.rec_lid_closed = lid_closed;
        g_zscam.rec_thumb_ui_ori = thumb_ui_ori;
        if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE) != ZSCAM_REC_STARTING) {
            dispatch_async(dispatch_get_main_queue(), ^{
                zscam_update_ui();
            });
            return;
        }
        const char *tdir = NULL;
        typedef id (*NsTmpDirFn)(void);
        NsTmpDirFn fn_tmp = (NsTmpDirFn)zscam_dlsym_fw(
            "NSTemporaryDirectory",
            "/System/Library/Frameworks/Foundation.framework/Foundation");
        if (fn_tmp) {
            id ns_tmp = fn_tmp();
            if (ns_tmp) {
                tdir = ((const char *(*)(id, SEL))objc_msgSend)(
                    ns_tmp, sel_registerName("UTF8String"));
            }
        }
        const char *safe_dir = (tdir && tdir[0] == '/' && strstr(tdir, "..") == NULL) ? tdir : "/tmp";
        snprintf(g_zscam.rec_dir_buf, sizeof(g_zscam.rec_dir_buf), "%s", safe_dir);
        uint64_t free_b = zscam_free_disk_bytes(g_zscam.rec_dir_buf);
        if (zscam_rec_stop_reason(free_b, 0u, 0ull) == ZSCAM_STOP_LOW_DISK) {
            fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO refused low_disk=%lluB (<512MiB)\n",
                    (unsigned long long)free_b);
            fflush(stderr);
            __atomic_store_n(&g_zscam.rec_active, ZSCAM_REC_IDLE, __ATOMIC_RELEASE);
            dispatch_async(dispatch_get_main_queue(), ^{
                zscam_update_ui();
            });
            return;
        }
        zavmux_init(&g_zscam.rec_avmux, start_us, true);
        char pbuf[512];
        if (!zscam_build_rec_path(safe_dir, seq, pbuf, sizeof(pbuf))) {
            snprintf(pbuf, sizeof(pbuf), "/tmp/zizhan_cam_rec_%u.mov", seq);
        }
        id path = zscam_nsstr(pbuf);
        if (path) {
            ((id(*)(id, SEL))objc_msgSend)(path, sel_registerName("retain"));
            g_zscam.rec_path = path;
            Class fm_cls = objc_lookUpClass("NSFileManager");
            if (fm_cls) {
                id fm = ((id(*)(Class, SEL))objc_msgSend)(fm_cls, sel_registerName("defaultManager"));
                ((BOOL(*)(id, SEL, id, id *))objc_msgSend)(
                    fm, sel_registerName("removeItemAtPath:error:"), path, NULL);
            }
        }
        int exp_start = ZSCAM_REC_STARTING;
        if (!__atomic_compare_exchange_n(&g_zscam.rec_active, &exp_start, ZSCAM_REC_RECORDING,
                                         false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
            zscam_rec_release_writer_locked();
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            zscam_update_ui();
        });
    });
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO start seq=%u lens=%d codec=sw-mjpeg-lpcm-passthrough\n",
            seq, lens_tag);
    fflush(stderr);
}

static void zscam_video_sample(id self, SEL _cmd, id output, void *sbuf, id conn) {
    (void)self; (void)_cmd; (void)output; (void)conn;
    if (!sbuf || __atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE) != ZSCAM_REC_RECORDING) {
        return;
    }
    uint64_t now_us = zscam_mono_us();
    if (!zscam_rec_should_accept_frame(1, g_zscam.rec_frames, now_us, g_zscam.rec_last_frame_us)) {
        return;
    }

    typedef void *(*GetImgBufFn)(void *);
    typedef int (*LockPBfn)(void *, uint64_t);
    typedef size_t (*SizePBfn)(void *);
    typedef void *(*BasePBfn)(void *);
    typedef int32_t (*FmtCreateFn)(CFAllocatorRef, uint32_t, int32_t, int32_t, CFDictionaryRef, void **);
    typedef int32_t (*AudFmtCreateFn)(CFAllocatorRef, const zscam_asbd_t *, size_t, const void *, size_t, const void *, CFDictionaryRef, void **);
    typedef int32_t (*BlockCreateFn)(CFAllocatorRef, void *, size_t, CFAllocatorRef, const void *, size_t, size_t, uint32_t, void **);
    typedef int32_t (*BlockReplaceFn)(const void *, void *, size_t, size_t);
    typedef int32_t (*SampleCreateFn)(CFAllocatorRef, void *, void *, long, long, const zscam_cmtiming_t *, long, const size_t *, void **);
    typedef void *(*ImgDstCreateFn)(CFMutableDataRef, CFStringRef, size_t, CFDictionaryRef);
    typedef void (*ImgDstAddFn)(void *, CGImageRef, CFDictionaryRef);
    typedef bool (*ImgDstFinFn)(void *);

    const char *cm_fw = "/System/Library/Frameworks/CoreMedia.framework/CoreMedia";
    const char *cv_fw = "/System/Library/Frameworks/CoreVideo.framework/CoreVideo";
    const char *io_fw = "/System/Library/Frameworks/ImageIO.framework/ImageIO";

    GetImgBufFn fn_get_ib      = (GetImgBufFn)zscam_dlsym_fw("CMSampleBufferGetImageBuffer", cm_fw);
    LockPBfn    fn_lock_pb     = (LockPBfn)zscam_dlsym_fw("CVPixelBufferLockBaseAddress", cv_fw);
    LockPBfn    fn_unlock_pb   = (LockPBfn)zscam_dlsym_fw("CVPixelBufferUnlockBaseAddress", cv_fw);
    SizePBfn    fn_pb_w        = (SizePBfn)zscam_dlsym_fw("CVPixelBufferGetWidth", cv_fw);
    SizePBfn    fn_pb_h        = (SizePBfn)zscam_dlsym_fw("CVPixelBufferGetHeight", cv_fw);
    SizePBfn    fn_pb_bpr      = (SizePBfn)zscam_dlsym_fw("CVPixelBufferGetBytesPerRow", cv_fw);
    BasePBfn    fn_pb_base     = (BasePBfn)zscam_dlsym_fw("CVPixelBufferGetBaseAddress", cv_fw);
    FmtCreateFn fn_fmt_create  = (FmtCreateFn)zscam_dlsym_fw("CMVideoFormatDescriptionCreate", cm_fw);
    AudFmtCreateFn fn_afmt_new = (AudFmtCreateFn)zscam_dlsym_fw("CMAudioFormatDescriptionCreate", cm_fw);
    BlockCreateFn  fn_bb_new   = (BlockCreateFn)zscam_dlsym_fw("CMBlockBufferCreateWithMemoryBlock", cm_fw);
    BlockReplaceFn fn_bb_rep   = (BlockReplaceFn)zscam_dlsym_fw("CMBlockBufferReplaceDataBytes", cm_fw);
    SampleCreateFn fn_sb_new   = (SampleCreateFn)zscam_dlsym_fw("CMSampleBufferCreateReady", cm_fw);
    ImgDstCreateFn fn_dst_new  = (ImgDstCreateFn)zscam_dlsym_fw("CGImageDestinationCreateWithData", io_fw);
    ImgDstAddFn    fn_dst_add  = (ImgDstAddFn)zscam_dlsym_fw("CGImageDestinationAddImage", io_fw);
    ImgDstFinFn    fn_dst_fin  = (ImgDstFinFn)zscam_dlsym_fw("CGImageDestinationFinalize", io_fw);

    if (!fn_get_ib || !fn_lock_pb || !fn_unlock_pb || !fn_pb_w || !fn_pb_h || !fn_pb_bpr ||
        !fn_pb_base || !fn_fmt_create || !fn_bb_new || !fn_bb_rep || !fn_sb_new ||
        !fn_dst_new || !fn_dst_add || !fn_dst_fin) {
        return;
    }

    void *pb = fn_get_ib(sbuf);
    if (!pb || fn_lock_pb(pb, 1ull /* kCVPixelBufferLock_ReadOnly */) != 0) {
        return;
    }
    size_t w = fn_pb_w(pb);
    size_t h = fn_pb_h(pb);
    size_t bpr = fn_pb_bpr(pb);
    const void *base = fn_pb_base(pb);
    if (!base || w < 16u || h < 16u || w > 16384u || h > 16384u || bpr < w * 4u || bpr > 65536u) {
        fn_unlock_pb(pb, 1ull);
        return;
    }

    /* Lazy-init AVAssetWriter + JPEG + 48kHz LPCM passthrough inputs (outputSettings: nil -> 0 VTCompressionSession!) */
    if (!g_zscam.rec_writer) {
        Class w_cls   = objc_lookUpClass("AVAssetWriter");
        Class in_cls  = objc_lookUpClass("AVAssetWriterInput");
        Class url_cls = objc_lookUpClass("NSURL");
        id qt_type    = zscam_str_const("AVFileTypeQuickTimeMovie");
        id vid_media  = zscam_str_const("AVMediaTypeVideo");
        id aud_media  = zscam_str_const("AVMediaTypeAudio");
        if (!w_cls || !in_cls || !url_cls || !qt_type || !vid_media || !g_zscam.rec_path) {
            fn_unlock_pb(pb, 1ull);
            return;
        }
        id url = ((id(*)(Class, SEL, id))objc_msgSend)(url_cls, sel_registerName("fileURLWithPath:"), g_zscam.rec_path);
        id err = nil;
        id writer = ((id(*)(Class, SEL, id, id, id *))objc_msgSend)(
            w_cls, sel_registerName("assetWriterWithURL:fileType:error:"), url, qt_type, &err);
        void *vfmt = NULL;
        int32_t fst = fn_fmt_create(kCFAllocatorDefault, 0x6a706567u /* 'jpeg' */,
                                    (int32_t)w, (int32_t)h, NULL, &vfmt);
        if (!writer || fst != 0 || !vfmt) {
            if (vfmt) {
                CFRelease((CFTypeRef)vfmt);
            }
            fn_unlock_pb(pb, 1ull);
            return;
        }
        id vin = ((id(*)(Class, SEL, id, id, void *))objc_msgSend)(
            in_cls, sel_registerName("assetWriterInputWithMediaType:outputSettings:sourceFormatHint:"),
            vid_media, nil, vfmt);
        if (!vin || !((BOOL(*)(id, SEL, id))objc_msgSend)(writer, sel_registerName("canAddInput:"), vin)) {
            CFRelease((CFTypeRef)vfmt);
            fn_unlock_pb(pb, 1ull);
            return;
        }
        ((void(*)(id, SEL, BOOL))objc_msgSend)(vin, sel_registerName("setExpectsMediaDataInRealTime:"), YES);
        /* DU-213 + Phase 57: Write QuickTime tkhd orientation/mirror transform matching the live
         * preview and saved photos (uses actual portrait/landscape rotation and avoids double-mirroring
         * front camera pixels that the kernel/Metal SoftISP already mirrored). */
        {
            int rot_deg = 0;
            int tkhd_mirror = 0;
            const int unmirror_front = boot_option("zizhan_cam_front_unmirror=1") ? 1 : 0;
            zizhan_cam_video_tkhd_spec(
                g_zscam.rec_lid_closed, g_zscam.rec_win_ori, g_zscam.rec_lens_tag ? g_zscam.rec_lens_tag : 1,
                unmirror_front, &rot_deg, &tkhd_mirror);
            zavmux_tkhd_matrix_t tm;
            zavmux_build_tkhd_transform(rot_deg, tkhd_mirror != 0, (uint32_t)w, (uint32_t)h, &tm);
            const CGAffineTransform xform = CGAffineTransformMake(
                tm.a, tm.b, tm.c, tm.d, tm.tx, tm.ty);
            ((void(*)(id, SEL, CGAffineTransform))objc_msgSend)(vin, sel_registerName("setTransform:"), xform);
            fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO tkhd rot=%d mirror=%d lid=%d win_ori=%ld lens=%d\n",
                    rot_deg, tkhd_mirror, g_zscam.rec_lid_closed, g_zscam.rec_win_ori,
                    g_zscam.rec_lens_tag ? g_zscam.rec_lens_tag : 1);
            fflush(stderr);
        }
        ((void(*)(id, SEL, id))objc_msgSend)(writer, sel_registerName("addInput:"), vin);

        /* DU-181: Optional 48 kHz 16-bit mono LPCM passthrough audio track (zero silent PCM under dry=1). */
        id ain = nil;
        void *afmt = NULL;
        if (fn_afmt_new && aud_media) {
            zscam_asbd_t asbd;
            memset(&asbd, 0, sizeof(asbd));
            asbd.mSampleRate = (double)ZAVMUX_AUDIO_SAMPLE_RATE;
            asbd.mFormatID = 0x6c70636du; /* 'lpcm' */
            asbd.mFormatFlags = 0x0000000cu; /* kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked */
            asbd.mBytesPerPacket = ZAVMUX_AUDIO_CHANNELS * ZAVMUX_AUDIO_BYTES_PER_SAMPLE;
            asbd.mFramesPerPacket = 1u;
            asbd.mBytesPerFrame = ZAVMUX_AUDIO_CHANNELS * ZAVMUX_AUDIO_BYTES_PER_SAMPLE;
            asbd.mChannelsPerFrame = ZAVMUX_AUDIO_CHANNELS;
            asbd.mBitsPerChannel = ZAVMUX_AUDIO_BYTES_PER_SAMPLE * 8u;
            if (fn_afmt_new(kCFAllocatorDefault, &asbd, 0u, NULL, 0u, NULL, NULL, &afmt) == 0 && afmt) {
                id cand_ain = ((id(*)(Class, SEL, id, id, void *))objc_msgSend)(
                    in_cls, sel_registerName("assetWriterInputWithMediaType:outputSettings:sourceFormatHint:"),
                    aud_media, nil, afmt);
                if (cand_ain && ((BOOL(*)(id, SEL, id))objc_msgSend)(writer, sel_registerName("canAddInput:"), cand_ain)) {
                    ((void(*)(id, SEL, BOOL))objc_msgSend)(cand_ain, sel_registerName("setExpectsMediaDataInRealTime:"), YES);
                    ((void(*)(id, SEL, id))objc_msgSend)(writer, sel_registerName("addInput:"), cand_ain);
                    ain = cand_ain;
                } else {
                    CFRelease((CFTypeRef)afmt);
                    afmt = NULL;
                }
            }
        }

        if (!((BOOL(*)(id, SEL))objc_msgSend)(writer, sel_registerName("startWriting"))) {
            CFRelease((CFTypeRef)vfmt);
            if (afmt) {
                CFRelease((CFTypeRef)afmt);
            }
            fn_unlock_pb(pb, 1ull);
            return;
        }
        zscam_cmtime_t tzero = {0, 1000000, 1u /* kCMTimeFlags_Valid */, 0};
        ((void(*)(id, SEL, zscam_cmtime_t))objc_msgSend)(
            writer, sel_registerName("startSessionAtSourceTime:"), tzero);
        ((id(*)(id, SEL))objc_msgSend)(writer, sel_registerName("retain"));
        ((id(*)(id, SEL))objc_msgSend)(vin, sel_registerName("retain"));
        if (ain) {
            ((id(*)(id, SEL))objc_msgSend)(ain, sel_registerName("retain"));
        }
        g_zscam.rec_writer = writer;
        g_zscam.rec_input = vin;
        g_zscam.rec_audio_input = ain;
        g_zscam.rec_vfmt = vfmt;
        g_zscam.rec_afmt = afmt;
        __atomic_store_n(&g_zscam.rec_start_us, now_us, __ATOMIC_RELAXED);
        zavmux_init(&g_zscam.rec_avmux, now_us, ain != nil);
    }

    if (!((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.rec_input, sel_registerName("isReadyForMoreMediaData"))) {
        fn_unlock_pb(pb, 1ull);
        return;
    }

    /* Encode BGRA pixel buffer to JPEG via pure-SW ImageIO CGImageDestination */
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGDataProviderRef dp = CGDataProviderCreateWithData(NULL, base, bpr * h, NULL);
    CGImageRef cgimg = (cs && dp)
        ? CGImageCreate(w, h, 8u, 32u, bpr, cs,
                        (CGBitmapInfo)(kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little),
                        dp, NULL, false, kCGRenderingIntentDefault)
        : NULL;
    CFMutableDataRef jpg = CFDataCreateMutable(kCFAllocatorDefault, 0);
    bool jpg_ok = false;
    if (cgimg && jpg) {
        void *dst = fn_dst_new(jpg, CFSTR("public.jpeg"), 1u, NULL);
        if (dst) {
            fn_dst_add(dst, cgimg, NULL);
            jpg_ok = fn_dst_fin(dst);
            CFRelease((CFTypeRef)dst);
        }
    }
    if (cgimg) {
        CGImageRelease(cgimg);
    }
    if (dp) {
        CGDataProviderRelease(dp);
    }
    if (cs) {
        CGColorSpaceRelease(cs);
    }
    fn_unlock_pb(pb, 1ull);

    if (jpg_ok && jpg && CFDataGetLength(jpg) > 128) {
        const UInt8 *jbytes = CFDataGetBytePtr(jpg);
        size_t jlen = (size_t)CFDataGetLength(jpg);
        void *bb = NULL;
        if (fn_bb_new(kCFAllocatorDefault, NULL, jlen, kCFAllocatorDefault, NULL, 0u, jlen, 0u, &bb) == 0 && bb) {
            if (fn_bb_rep(jbytes, bb, 0u, jlen) == 0) {
                uint64_t pts_us = zscam_rec_pts_us(now_us, g_zscam.rec_start_us,
                                                   g_zscam.rec_last_pts_us, g_zscam.rec_frames);
                zscam_cmtiming_t ti;
                ti.duration.value = 66667;
                ti.duration.timescale = 1000000;
                ti.duration.flags = 1u;
                ti.duration.epoch = 0;
                ti.presentationTimeStamp.value = (int64_t)pts_us;
                ti.presentationTimeStamp.timescale = 1000000;
                ti.presentationTimeStamp.flags = 1u;
                ti.presentationTimeStamp.epoch = 0;
                ti.decodeTimeStamp.value = 0;
                ti.decodeTimeStamp.timescale = 0;
                ti.decodeTimeStamp.flags = 0u; /* kCMTimeInvalid */
                ti.decodeTimeStamp.epoch = 0;
                void *out_sb = NULL;
                if (fn_sb_new(kCFAllocatorDefault, bb, g_zscam.rec_vfmt, 1, 1, &ti, 1, &jlen, &out_sb) == 0 && out_sb) {
                    if (((BOOL(*)(id, SEL, void *))objc_msgSend)(
                            g_zscam.rec_input, sel_registerName("appendSampleBuffer:"), out_sb)) {
                        const unsigned next_frames = __atomic_load_n(&g_zscam.rec_frames, __ATOMIC_RELAXED) + 1u;
                        __atomic_store_n(&g_zscam.rec_frames, next_frames, __ATOMIC_RELAXED);
                        g_zscam.rec_last_frame_us = now_us;
                        g_zscam.rec_last_pts_us = pts_us;
                        g_zscam.rec_avmux.video_frames = next_frames;
                        g_zscam.rec_avmux.last_video_pts_us = pts_us;

                        /* DU-181/DU-432: Emit matched silent 48 kHz mono 16-bit LPCM chunk on dry=1 path,
                         * clamping to segment tail headroom and rolling back audio_samples on append failure. */
                        if (g_zscam.rec_audio_input && g_zscam.rec_afmt &&
                            ((BOOL(*)(id, SEL))objc_msgSend)(
                                g_zscam.rec_audio_input, sel_registerName("isReadyForMoreMediaData"))) {
                            uint32_t nsamp = zavmux_samples_due_clamped(&g_zscam.rec_avmux, pts_us);
                            uint64_t apts = 0ull;
                            if (nsamp > 0u && zavmux_accept_audio_chunk(&g_zscam.rec_avmux, nsamp, &apts)) {
                                bool audio_ok = false;
                                size_t abytes = (size_t)zavmux_audio_chunk_bytes(nsamp);
                                void *zbuf = calloc(1u, abytes);
                                void *abb = NULL;
                                if (zbuf && fn_bb_new(kCFAllocatorDefault, NULL, abytes, kCFAllocatorDefault,
                                                      NULL, 0u, abytes, 0u, &abb) == 0 && abb) {
                                    if (fn_bb_rep(zbuf, abb, 0u, abytes) == 0) {
                                        zscam_cmtiming_t ati;
                                        ati.duration.value = 1;
                                        ati.duration.timescale = (int32_t)ZAVMUX_AUDIO_SAMPLE_RATE;
                                        ati.duration.flags = 1u;
                                        ati.duration.epoch = 0;
                                        ati.presentationTimeStamp.value = (int64_t)apts;
                                        ati.presentationTimeStamp.timescale = (int32_t)ZAVMUX_AUDIO_SAMPLE_RATE;
                                        ati.presentationTimeStamp.flags = 1u;
                                        ati.presentationTimeStamp.epoch = 0;
                                        ati.decodeTimeStamp.value = 0;
                                        ati.decodeTimeStamp.timescale = 0;
                                        ati.decodeTimeStamp.flags = 0u;
                                        ati.decodeTimeStamp.epoch = 0;
                                        size_t ssz = (size_t)(ZAVMUX_AUDIO_CHANNELS * ZAVMUX_AUDIO_BYTES_PER_SAMPLE);
                                        void *asb = NULL;
                                        if (fn_sb_new(kCFAllocatorDefault, abb, g_zscam.rec_afmt,
                                                      (long)nsamp, 1, &ati, 1, &ssz, &asb) == 0 && asb) {
                                            audio_ok = ((BOOL(*)(id, SEL, void *))objc_msgSend)(
                                                g_zscam.rec_audio_input, sel_registerName("appendSampleBuffer:"), asb) != NO;
                                            CFRelease((CFTypeRef)asb);
                                        }
                                    }
                                    CFRelease((CFTypeRef)abb);
                                }
                                if (zbuf) {
                                    free(zbuf);
                                }
                                if (!audio_ok) {
                                    zavmux_rollback_audio_chunk(&g_zscam.rec_avmux, nsamp);
                                }
                            }
                        }

                        if (next_frames == 1u) {
                            Class im_cls = objc_lookUpClass("UIImage");
                            if (im_cls) {
                                id th = ((id(*)(Class, SEL, id))objc_msgSend)(
                                    im_cls, sel_registerName("imageWithData:"), (id)jpg);
                                if (th && g_zscam.rec_thumb_ui_ori != 0l) {
                                    CGImageRef tcg = ((CGImageRef(*)(id, SEL))objc_msgSend)(th, sel_registerName("CGImage"));
                                    if (tcg) {
                                        id rot_th = ((id(*)(Class, SEL, CGImageRef, CGFloat, long))objc_msgSend)(
                                            im_cls, sel_registerName("imageWithCGImage:scale:orientation:"),
                                            tcg, (CGFloat)1.0, g_zscam.rec_thumb_ui_ori);
                                        if (rot_th) {
                                            th = rot_th;
                                        }
                                    }
                                }
                                if (th) {
                                    ((id(*)(id, SEL))objc_msgSend)(th, sel_registerName("retain"));
                                    if (g_zscam.rec_last_thumb) {
                                        ((void(*)(id, SEL))objc_msgSend)(g_zscam.rec_last_thumb, sel_registerName("release"));
                                    }
                                    g_zscam.rec_last_thumb = th;
                                }
                            }
                        }
                        if ((next_frames % 5u) == 0u || next_frames == 1u) {
                            dispatch_async(dispatch_get_main_queue(), ^{
                                zscam_update_ui();
                            });
                        }
                        /* DU-183: Disk headroom (<512 MiB every 15 frames), max-frames & 60 s segment cap. */
                        uint64_t free_b = ((next_frames % 15u) == 0u)
                            ? zscam_free_disk_bytes(g_zscam.rec_dir_buf)
                            : UINT64_MAX;
                        const uint64_t start_us = __atomic_load_n(&g_zscam.rec_start_us, __ATOMIC_ACQUIRE);
                        uint64_t elapsed_us = (now_us >= start_us) ? (now_us - start_us) : 0ull;
                        int stop_why = zscam_rec_stop_reason(free_b, next_frames, elapsed_us);
                        if (stop_why != ZSCAM_STOP_NONE) {
                            fprintf(stderr, "ZIZHAN_STOCK_CAMERA: VIDEO auto-stop reason=%d frames=%u elapsed_ms=%llu free_mib=%llu\n",
                                    stop_why, next_frames,
                                    (unsigned long long)(elapsed_us / 1000ull),
                                    (unsigned long long)(free_b == UINT64_MAX ? 0ull : (free_b >> 20)));
                            fflush(stderr);
                            dispatch_async(dispatch_get_main_queue(), ^{
                                zscam_rec_stop();
                            });
                        }
                    }
                    CFRelease((CFTypeRef)out_sb);
                }
            }
            CFRelease((CFTypeRef)bb);
        }
    }
    if (jpg) {
        CFRelease(jpg);
    }
}

static void zscam_on_mode(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    if (!zscam_mode_toggle_allowed(__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE))) {
        return;
    }
    g_zscam.mode = (g_zscam.mode == ZSCAM_MODE_PHOTO) ? ZSCAM_MODE_VIDEO : ZSCAM_MODE_PHOTO;
    zscam_update_ui();
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: MODE=%s\n",
            (g_zscam.mode == ZSCAM_MODE_VIDEO) ? "video" : "photo");
    fflush(stderr);
}

static void zscam_on_lens(id self, SEL _cmd, id sender) {
    (void)self;
    (void)_cmd;
    if (!sender || !zscam_mode_toggle_allowed(__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE))) {
        return;
    }
    int tag = (int)((long(*)(id, SEL))objc_msgSend)(sender, sel_registerName("tag"));
    if (tag == 1 || tag == 2 || tag == 4) {
        zscam_switch_lens(tag);
    }
}

static void zscam_on_af(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    if (!g_zscam.active_dev) {
        return;
    }
    if (((BOOL(*)(id, SEL, long))objc_msgSend)(
            g_zscam.active_dev, sel_registerName("isFocusModeSupported:"), 1l)) {
        id err = nil;
        if (((BOOL(*)(id, SEL, id *))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("lockForConfiguration:"), &err)) {
            ((void(*)(id, SEL, long))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("setFocusMode:"), 1l);
            ((void(*)(id, SEL))objc_msgSend)(
                g_zscam.active_dev, sel_registerName("unlockForConfiguration"));
        }
    }
}

static void zscam_dispatch_photo_save(id img) {
    if (!img) {
        return;
    }
    typedef void (*SaveFn)(id, id, SEL, void *);
    SaveFn save_fn = (SaveFn)dlsym(RTLD_DEFAULT, "UIImageWriteToSavedPhotosAlbum");
    if (!save_fn) {
        (void)zscam_photo_gate_finish_save(&g_zscam.photo_gate, 0, zscam_mono_us());
        return;
    }
    if (g_zscam.vc) {
        save_fn(img, g_zscam.vc, sel_registerName("zscamPhotoSaveDone:didFinishSavingWithError:contextInfo:"), NULL);
    } else {
        save_fn(img, nil, NULL, NULL);
        (void)zscam_photo_gate_finish_save(&g_zscam.photo_gate, 1, zscam_mono_us());
    }
}

static void zscam_photo_save_done(id self, SEL _cmd, id img, id err, void *ctx) {
    (void)self; (void)_cmd; (void)img; (void)ctx;
    int ok = (err == nil) ? 1 : 0;
    if (!ok) {
        fprintf(stderr, "ZIZHAN_STOCK_CAMERA: PHOTO album_save err (ok=%u err=%u)\n",
                g_zscam.photo_gate.save_ok_count, g_zscam.photo_gate.save_err_count + 1u);
        fflush(stderr);
    }
    if (zscam_photo_gate_finish_save(&g_zscam.photo_gate, ok, zscam_mono_us())) {
        uint32_t idx = g_zscam.save_head % ZSCAM_MAX_PENDING_SAVES;
        id next_img = g_zscam.save_ring[idx];
        g_zscam.save_ring[idx] = nil;
        g_zscam.save_head++;
        if (next_img) {
            zscam_dispatch_photo_save(next_img);
            ((void(*)(id, SEL))objc_msgSend)(next_img, sel_registerName("release"));
        } else {
            (void)zscam_photo_gate_finish_save(&g_zscam.photo_gate, 0, zscam_mono_us());
        }
    }
}

static void zscam_photo_done_with_gen(uint32_t req_gen, id output, id photo, id err);

static void zscam_photo_delegate_done(id self, SEL _cmd, id output, id photo, id err) {
    (void)_cmd;
    uint32_t req_gen = g_zscam.photo_gate.capture_gen;
    if (self) {
        Ivar iv = class_getInstanceVariable(object_getClass(self), "_lensGen");
        if (iv) {
            memcpy(&req_gen, (const char *)self + ivar_getOffset(iv), sizeof(req_gen));
        }
    }
    zscam_photo_done_with_gen(req_gen, output, photo, err);
}

static Class zscam_register_photo_delegate_class(void) {
    Class existing = objc_lookUpClass("ZizhanStockCamPhotoDelegate");
    if (existing) {
        return existing;
    }
    Class super_cls = objc_lookUpClass("NSObject");
    if (!super_cls) {
        return Nil;
    }
    Class cls = objc_allocateClassPair(super_cls, "ZizhanStockCamPhotoDelegate", 0);
    if (!cls) {
        return Nil;
    }
    (void)class_addIvar(cls, "_lensGen", sizeof(uint32_t), 2u, "I");
    (void)class_addMethod(cls, sel_registerName("captureOutput:didFinishProcessingPhoto:error:"),
                          (IMP)zscam_photo_delegate_done, "v@:@@@");
    objc_registerClassPair(cls);
    return cls;
}

static void zscam_on_shutter(id self, SEL _cmd) {
    (void)_cmd;
    if (g_zscam.mode == ZSCAM_MODE_VIDEO) {
        if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE) != ZSCAM_REC_IDLE) {
            zscam_rec_stop();
        } else {
            zscam_rec_start();
        }
        return;
    }
    if (!g_zscam.photo_out) {
        return;
    }
    uint32_t req_gen = 0u;
    if (!zscam_photo_gate_try_begin_gen(&g_zscam.photo_gate, zscam_mono_us(), &req_gen)) {
        return;
    }
    if (g_zscam.flash_overlay) {
        ((void(*)(id, SEL, CGFloat))objc_msgSend)(
            g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.75);
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 140 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            if (g_zscam.flash_overlay) {
                ((void(*)(id, SEL, CGFloat))objc_msgSend)(
                    g_zscam.flash_overlay, sel_registerName("setAlpha:"), (CGFloat)0.0);
            }
        });
    }
    Class set_cls = objc_lookUpClass("AVCapturePhotoSettings");
    if (!set_cls) {
        (void)zscam_photo_gate_finish_capture_gen(&g_zscam.photo_gate, req_gen, 0);
        return;
    }
    id settings = ((id(*)(Class, SEL))objc_msgSend)(set_cls, sel_registerName("photoSettings"));
    id delegate_obj = self;
    id proxy = nil;
    Class pcls = zscam_register_photo_delegate_class();
    if (pcls) {
        proxy = ((id(*)(id, SEL))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(pcls, sel_registerName("alloc")),
            sel_registerName("init"));
        if (proxy) {
            Ivar iv = class_getInstanceVariable(pcls, "_lensGen");
            if (iv) {
                memcpy((char *)proxy + ivar_getOffset(iv), &req_gen, sizeof(req_gen));
                delegate_obj = proxy;
            }
        }
    }
    ((void(*)(id, SEL, id, id))objc_msgSend)(
        g_zscam.photo_out, sel_registerName("capturePhotoWithSettings:delegate:"), settings, delegate_obj);
    if (proxy) {
        ((void(*)(id, SEL))objc_msgSend)(proxy, sel_registerName("release"));
    }
}

static void zscam_photo_done_with_gen(uint32_t req_gen, id output, id photo, id err) {
    (void)output;
    if (!photo || err) {
        (void)zscam_photo_gate_finish_capture_gen(&g_zscam.photo_gate, req_gen, 0);
        return;
    }
    id data = ((id(*)(id, SEL))objc_msgSend)(photo, sel_registerName("fileDataRepresentation"));
    unsigned long len = data ? ((unsigned long(*)(id, SEL))objc_msgSend)(data, sel_registerName("length")) : 0ul;
    if (!zscam_photo_gate_finish_capture_gen(&g_zscam.photo_gate, req_gen, (len > 1024ul) ? 1 : 0)) {
        return;
    }
    if (len > 1024ul) {
        Class im_cls = objc_lookUpClass("UIImage");
        id img = im_cls ? ((id(*)(Class, SEL, id))objc_msgSend)(im_cls, sel_registerName("imageWithData:"), data) : nil;
        if (img && g_zscam.thumb_view) {
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.thumb_view, sel_registerName("setImage:"), img);
        }
        if (img) {
            id old_img = g_zscam.last_photo_img;
            g_zscam.last_photo_img = ((id(*)(id, SEL))objc_msgSend)(img, sel_registerName("retain"));
            if (old_img) {
                ((void(*)(id, SEL))objc_msgSend)(old_img, sel_registerName("release"));
            }
            int sq = zscam_photo_gate_enqueue_save(&g_zscam.photo_gate, zscam_mono_us());
            if (sq == ZSCAM_SAVE_DISPATCH_NOW) {
                zscam_dispatch_photo_save(img);
            } else if (sq == ZSCAM_SAVE_QUEUED) {
                uint32_t idx = g_zscam.save_tail % ZSCAM_MAX_PENDING_SAVES;
                if (g_zscam.save_ring[idx]) {
                    ((void(*)(id, SEL))objc_msgSend)(g_zscam.save_ring[idx], sel_registerName("release"));
                }
                g_zscam.save_ring[idx] = ((id(*)(id, SEL))objc_msgSend)(img, sel_registerName("retain"));
                g_zscam.save_tail++;
            }
        }
        g_zscam.saved_count++;
        zscam_update_ui();
        fprintf(stderr, "ZIZHAN_STOCK_CAMERA: PHOTO saved=%luB lens=%d count=%u pending=%u\n",
                len, g_zscam.active_tag, g_zscam.saved_count, g_zscam.photo_gate.save_pending);
        fflush(stderr);
    }
}

static void zscam_photo_done(id self, SEL _cmd, id output, id photo, id err) {
    (void)self;
    (void)_cmd;
    zscam_photo_done_with_gen(g_zscam.photo_gate.capture_gen, output, photo, err);
}

static void zscam_meta_done(id self, SEL _cmd, id output, id objs, id conn) {
    (void)self; (void)_cmd; (void)output; (void)conn;
    if (!objs || !g_zscam.qr_label) {
        return;
    }
    unsigned long cnt = ((unsigned long(*)(id, SEL))objc_msgSend)(objs, sel_registerName("count"));
    if (cnt == 0ul) {
        return;
    }
    id first = ((id(*)(id, SEL, unsigned long))objc_msgSend)(objs, sel_registerName("objectAtIndex:"), 0ul);
    if (!first || !((BOOL(*)(id, SEL, SEL))objc_msgSend)(
            first, sel_registerName("respondsToSelector:"), sel_registerName("stringValue"))) {
        return;
    }
    id val = ((id(*)(id, SEL))objc_msgSend)(first, sel_registerName("stringValue"));
    if (!val) {
        return;
    }
    const char *utf8 = ((const char *(*)(id, SEL))objc_msgSend)(val, sel_registerName("UTF8String"));
    if (utf8 && utf8[0]) {
        const size_t qlen = zscam_utf8_truncate_len(utf8, 120u);
        char buf[160];
        snprintf(buf, sizeof(buf), "二维码: %.*s", (int)qlen, utf8);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.qr_label, sel_registerName("setText:"), zscam_nsstr(buf));
        ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.qr_label, sel_registerName("setHidden:"), NO);
        g_zscam.qr_count++;
    }
}

static void zscam_on_close_preview(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    if (g_zscam.preview_modal) {
        ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.preview_modal, sel_registerName("setHidden:"), YES);
    }
}

static void zscam_show_inline_preview(id vc_self) {
    /* Phase 64: Read main-thread-owned last_photo_img only (video recording transfers its
     * retained thumbnail into last_photo_img on main queue in zscam_rec_stop's done_blk);
     * never touch rec_queue-owned rec_last_thumb from the main thread. */
    id img = g_zscam.last_photo_img;
    if (!img || !vc_self) {
        return;
    }
    id root = ((id(*)(id, SEL))objc_msgSend)(vc_self, sel_registerName("view"));
    if (!root) {
        return;
    }
    CGRect b = ((CGRect(*)(id, SEL))objc_msgSend)(root, sel_registerName("bounds"));
    if (!g_zscam.preview_modal) {
        Class vcls = objc_lookUpClass("UIView");
        Class ivcls = objc_lookUpClass("UIImageView");
        if (!vcls || !ivcls) {
            return;
        }
        g_zscam.preview_modal = ((id(*)(id, SEL, CGRect))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(vcls, sel_registerName("alloc")),
            sel_registerName("initWithFrame:"), b);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_modal, sel_registerName("setBackgroundColor:"), zscam_color(0.0, 0.0, 0.0, 0.96));
        g_zscam.preview_modal_iv = ((id(*)(id, SEL, CGRect))objc_msgSend)(
            ((id(*)(Class, SEL))objc_msgSend)(ivcls, sel_registerName("alloc")),
            sel_registerName("initWithFrame:"), b);
        ((void(*)(id, SEL, long))objc_msgSend)(g_zscam.preview_modal_iv, sel_registerName("setContentMode:"), 1l); /* ScaleAspectFit */
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_modal, sel_registerName("addSubview:"), g_zscam.preview_modal_iv);
        id close_btn = zscam_make_btn("关闭", vc_self, sel_registerName("zscamOnClosePreview"), 99l, 16.0);
        if (close_btn) {
            ((void(*)(id, SEL, CGRect))objc_msgSend)(close_btn, sel_registerName("setFrame:"), CGRectMake(20.0, 44.0, 76.0, 36.0));
            id lyr = ((id(*)(id, SEL))objc_msgSend)(close_btn, sel_registerName("layer"));
            ((void(*)(id, SEL, CGFloat))objc_msgSend)(lyr, sel_registerName("setCornerRadius:"), (CGFloat)16.0);
            ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_modal, sel_registerName("addSubview:"), close_btn);
        }
        ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("addSubview:"), g_zscam.preview_modal);
    }
    ((void(*)(id, SEL, CGRect))objc_msgSend)(g_zscam.preview_modal, sel_registerName("setFrame:"), b);
    if (g_zscam.preview_modal_iv) {
        ((void(*)(id, SEL, CGRect))objc_msgSend)(g_zscam.preview_modal_iv, sel_registerName("setFrame:"), b);
        ((void(*)(id, SEL, id))objc_msgSend)(g_zscam.preview_modal_iv, sel_registerName("setImage:"), img);
    }
    ((void(*)(id, SEL, BOOL))objc_msgSend)(g_zscam.preview_modal, sel_registerName("setHidden:"), NO);
    ((void(*)(id, SEL, id))objc_msgSend)(root, sel_registerName("bringSubviewToFront:"), g_zscam.preview_modal);
}

/* OBS-12: Tap bottom-left thumbnail to open stock Photos.app (com.apple.mobileslideshow).
 * Uses async LSApplicationWorkspace first (matching ui_compat18 open_bundle), then falls back
 * to UIApplication openURL: photos-redirect://, and finally an inline preview modal so tapping
 * the thumbnail is never a dead no-op. */
static void zscam_on_open_photos(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE) != ZSCAM_REC_IDLE) {
        return;
    }
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: OPEN_PHOTOS requested saved=%u videos=%u\n",
            g_zscam.saved_count, g_zscam.saved_videos);
    fflush(stderr);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        BOOL ws_ok = NO;
        Class ws_cls = objc_lookUpClass("LSApplicationWorkspace");
        if (ws_cls) {
            id ws = ((id(*)(Class, SEL))objc_msgSend)(ws_cls, sel_registerName("defaultWorkspace"));
            SEL s_open = sel_registerName("openApplicationWithBundleID:");
            if (ws && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(ws, sel_registerName("respondsToSelector:"), s_open)) {
                ws_ok = ((BOOL(*)(id, SEL, id))objc_msgSend)(ws, s_open, zscam_nsstr("com.apple.mobileslideshow"));
            }
        }
        fprintf(stderr, "ZIZHAN_STOCK_CAMERA: OPEN_PHOTOS ls_ws=%d\n", ws_ok ? 1 : 0);
        fflush(stderr);
        if (ws_ok) {
            return;
        }
        dispatch_async(dispatch_get_main_queue(), ^{
            Class app_cls = objc_lookUpClass("UIApplication");
            Class url_cls = objc_lookUpClass("NSURL");
            Class dict_cls = objc_lookUpClass("NSDictionary");
            id app = app_cls ? ((id(*)(Class, SEL))objc_msgSend)(app_cls, sel_registerName("sharedApplication")) : nil;
            id url = url_cls ? ((id(*)(Class, SEL, id))objc_msgSend)(url_cls, sel_registerName("URLWithString:"), zscam_nsstr("photos-redirect://")) : nil;
            id opts = dict_cls ? ((id(*)(Class, SEL))objc_msgSend)(dict_cls, sel_registerName("dictionary")) : nil;
            SEL s_open_url = sel_registerName("openURL:options:completionHandler:");
            if (app && url && ((BOOL(*)(id, SEL, SEL))objc_msgSend)(app, sel_registerName("respondsToSelector:"), s_open_url)) {
                ((void(*)(id, SEL, id, id, void (^)(BOOL)))objc_msgSend)(app, s_open_url, url, opts, ^(BOOL ok) {
                    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: OPEN_PHOTOS open_url=%d\n", ok ? 1 : 0);
                    fflush(stderr);
                    if (!ok) {
                        dispatch_async(dispatch_get_main_queue(), ^{
                            zscam_show_inline_preview(g_zscam.vc);
                        });
                    }
                });
            } else {
                zscam_show_inline_preview(g_zscam.vc);
            }
        });
    });
}

static void zscam_app_active(id self, SEL _cmd, id app);
static void zscam_app_background(id self, SEL _cmd, id app);

static void zscam_vc_on_did_become_active(id self, SEL _cmd, id note) {
    (void)note;
    zscam_app_active(self, _cmd, nil);
}

static void zscam_vc_on_did_enter_background(id self, SEL _cmd, id note) {
    (void)note;
    zscam_app_background(self, _cmd, nil);
}

static Class zscam_register_vc_class(void) {
    Class existing = objc_lookUpClass("ZizhanStockCameraViewController");
    if (existing) {
        return existing;
    }
    Class super_cls = objc_lookUpClass("UIViewController");
    if (!super_cls) {
        return Nil;
    }
    Class cls = objc_allocateClassPair(super_cls, "ZizhanStockCameraViewController", 0);
    if (!cls) {
        return Nil;
    }
    class_addMethod(cls, sel_registerName("viewDidLoad"), (IMP)zscam_vc_viewDidLoad, "v@:");
    class_addMethod(cls, sel_registerName("viewDidLayoutSubviews"), (IMP)zscam_vc_layout, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnLens:"), (IMP)zscam_on_lens, "v@:@");
    class_addMethod(cls, sel_registerName("zscamOnMode"), (IMP)zscam_on_mode, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnAf"), (IMP)zscam_on_af, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnShutter"), (IMP)zscam_on_shutter, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnOpenPhotos"), (IMP)zscam_on_open_photos, "v@:");
    class_addMethod(cls, sel_registerName("zscamOnClosePreview"), (IMP)zscam_on_close_preview, "v@:");
    class_addMethod(cls, sel_registerName("captureOutput:didFinishProcessingPhoto:error:"),
                    (IMP)zscam_photo_done, "v@:@@@");
    class_addMethod(cls, sel_registerName("zscamPhotoSaveDone:didFinishSavingWithError:contextInfo:"),
                    (IMP)zscam_photo_save_done, "v@:@@^v");
    class_addMethod(cls, sel_registerName("captureOutput:didOutputSampleBuffer:fromConnection:"),
                    (IMP)zscam_video_sample, "v@:@^v@");
    class_addMethod(cls, sel_registerName("captureOutput:didOutputMetadataObjects:fromConnection:"),
                    (IMP)zscam_meta_done, "v@:@@@");
    class_addMethod(cls, sel_registerName("zscamOnDidBecomeActive:"),
                    (IMP)zscam_vc_on_did_become_active, "v@:@");
    class_addMethod(cls, sel_registerName("zscamOnDidEnterBackground:"),
                    (IMP)zscam_vc_on_did_enter_background, "v@:@");
    objc_registerClassPair(cls);
    return cls;
}

static void zscam_noop_preheat(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
}

static BOOL zscam_app_will_finish(id self, SEL _cmd, id app, id opts) {
    (void)self; (void)_cmd; (void)app; (void)opts;
    return YES;
}

static BOOL zscam_app_did_finish(id self, SEL _cmd, id app, id opts) {
    (void)_cmd; (void)app; (void)opts;
    Class win_cls = objc_lookUpClass("UIWindow");
    Class scr_cls = objc_lookUpClass("UIScreen");
    Class vc_cls  = zscam_register_vc_class();
    if (!win_cls || !scr_cls || !vc_cls) {
        return YES;
    }
    id scr = ((id(*)(Class, SEL))objc_msgSend)(scr_cls, sel_registerName("mainScreen"));
    CGRect bounds = ((CGRect(*)(id, SEL))objc_msgSend)(scr, sel_registerName("bounds"));
    g_zscam.window = ((id(*)(id, SEL, CGRect))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(win_cls, sel_registerName("alloc")),
        sel_registerName("initWithFrame:"), bounds);
    g_zscam.vc = ((id(*)(id, SEL))objc_msgSend)(
        ((id(*)(Class, SEL))objc_msgSend)(vc_cls, sel_registerName("alloc")),
        sel_registerName("init"));
    ((void(*)(id, SEL, id))objc_msgSend)(
        g_zscam.window, sel_registerName("setRootViewController:"), g_zscam.vc);
    Ivar win_ivar = class_getInstanceVariable(object_getClass(self), "_window");
    if (win_ivar) {
        object_setIvar(self, win_ivar, g_zscam.window);
    }
    ((void(*)(id, SEL))objc_msgSend)(g_zscam.window, sel_registerName("makeKeyAndVisible"));
    Class nc_cls = objc_lookUpClass("NSNotificationCenter");
    if (nc_cls && g_zscam.vc) {
        id nc = ((id(*)(Class, SEL))objc_msgSend)(nc_cls, sel_registerName("defaultCenter"));
        if (nc) {
            ((void(*)(id, SEL, id, SEL, id, id))objc_msgSend)(
                nc, sel_registerName("addObserver:selector:name:object:"),
                g_zscam.vc, sel_registerName("zscamOnDidEnterBackground:"),
                zscam_nsstr("UIApplicationDidEnterBackgroundNotification"), nil);
            ((void(*)(id, SEL, id, SEL, id, id))objc_msgSend)(
                nc, sel_registerName("addObserver:selector:name:object:"),
                g_zscam.vc, sel_registerName("zscamOnDidBecomeActive:"),
                zscam_nsstr("UIApplicationDidBecomeActiveNotification"), nil);
            ((void(*)(id, SEL, id, SEL, id, id))objc_msgSend)(
                nc, sel_registerName("addObserver:selector:name:object:"),
                g_zscam.vc, sel_registerName("zscamOnDidBecomeActive:"),
                zscam_nsstr("UIApplicationWillEnterForegroundNotification"), nil);
        }
    }
    fprintf(stderr, "ZIZHAN_STOCK_CAMERA: mounted UIKit viewfinder %.0fx%.0f\n",
            (double)bounds.size.width, (double)bounds.size.height);
    fflush(stderr);
    return YES;
}

static id zscam_app_window(id self, SEL _cmd) {
    (void)self;
    (void)_cmd;
    return g_zscam.window;
}

static void zscam_app_active(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
    g_zscam.running_desired = true;
    if (g_zscam.session && !((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("startRunning"));
    }
}

static void zscam_app_background(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
    if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE)) {
        zscam_rec_stop();
    }
    g_zscam.running_desired = false;
    if (g_zscam.session && ((BOOL(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("isRunning"))) {
        ((void(*)(id, SEL))objc_msgSend)(g_zscam.session, sel_registerName("stopRunning"));
    }
}

static void zscam_app_mem_warn(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
    if (__atomic_load_n(&g_zscam.rec_active, __ATOMIC_ACQUIRE)) {
        fprintf(stderr, "ZIZHAN_STOCK_CAMERA: memory warning while recording -> graceful stop\n");
        fflush(stderr);
        zscam_rec_stop();
    }
}

static void zscam_app_noop(id self, SEL _cmd, id app) {
    (void)self; (void)_cmd; (void)app;
}

static unsigned long zscam_app_orientations(id self, SEL _cmd, id app, id win) {
    (void)self; (void)_cmd; (void)app; (void)win;
    return 30ul; /* UIInterfaceOrientationMaskAll */
}

static void zizhan_stock_camera_install(const char *progname, bool disabled) {
    if (disabled || !progname || strcmp(progname, "Camera") != 0) {
        return;
    }
    if (__atomic_load_n(&g_zscam.installed, __ATOMIC_ACQUIRE) &&
        __atomic_load_n(&g_zscam.eng_installed, __ATOMIC_ACQUIRE)) {
        return;
    }
    pthread_mutex_lock(&g_zscam_install_lock);
    if (!g_zscam.eng_installed) {
        Class eng = objc_lookUpClass("CAMCaptureEngine");
        if (eng) {
            Class eng_meta = object_getClass((id)eng);
            if (eng_meta) {
                class_replaceMethod(eng_meta, sel_registerName("preheatCaptureResources"),
                                    (IMP)zscam_noop_preheat, "v@:");
                __atomic_store_n(&g_zscam.eng_installed, true, __ATOMIC_RELEASE);
            }
        }
    }
    if (!g_zscam.installed) {
        Class del = objc_lookUpClass("CAMApplicationDelegate");
        if (del) {
            class_replaceMethod(del, sel_registerName("application:willFinishLaunchingWithOptions:"),
                                (IMP)zscam_app_will_finish, "B@:@@");
            class_replaceMethod(del, sel_registerName("application:didFinishLaunchingWithOptions:"),
                                (IMP)zscam_app_did_finish, "B@:@@");
            class_replaceMethod(del, sel_registerName("applicationDidBecomeActive:"),
                                (IMP)zscam_app_active, "v@:@");
            class_replaceMethod(del, sel_registerName("applicationWillEnterForeground:"),
                                (IMP)zscam_app_active, "v@:@");
            class_replaceMethod(del, sel_registerName("applicationDidEnterBackground:"),
                                (IMP)zscam_app_background, "v@:@");
            class_replaceMethod(del, sel_registerName("applicationWillTerminate:"),
                                (IMP)zscam_app_background, "v@:@");
            class_replaceMethod(del, sel_registerName("applicationDidReceiveMemoryWarning:"),
                                (IMP)zscam_app_mem_warn, "v@:@");
            class_replaceMethod(del, sel_registerName("applicationWillResignActive:"),
                                (IMP)zscam_app_noop, "v@:@");
            class_replaceMethod(del, sel_registerName("window"),
                                (IMP)zscam_app_window, "@@:");
            class_replaceMethod(del, sel_registerName("application:supportedInterfaceOrientationsForWindow:"),
                                (IMP)zscam_app_orientations, "Q@:@@");
            __atomic_store_n(&g_zscam.installed, true, __ATOMIC_RELEASE);
            fprintf(stderr, "Pong UI18: 22H374 stock Camera.app UIKit viewfinder takeover installed\n");
            fflush(stderr);
        }
    }
    pthread_mutex_unlock(&g_zscam_install_lock);
}

static bool g_zscam_disabled;
static const char *g_zscam_progname;

static void zizhan_stock_camera_image(const struct mach_header *header, intptr_t slide) {
    (void)header;
    (void)slide;
    if ((!__atomic_load_n(&g_zscam.installed, __ATOMIC_ACQUIRE) ||
         !__atomic_load_n(&g_zscam.eng_installed, __ATOMIC_ACQUIRE)) &&
        !g_zscam_disabled && g_zscam_progname) {
        zizhan_stock_camera_install(g_zscam_progname, false);
    }
}

#endif /* !ZIZHAN_STOCK_CAMERA_HOST_TEST */

#endif /* ZIZHAN_STOCK_CAMERA18_H */
