/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* zizhan DBG-01: ASan/UBSan host unit + live loopback HTTP server test harness.
 *
 * Mode 1 (`--unit`): Exhaustively tests constant-time token comparison, sysctl safety
 *                    whitelist/silence guard, wrap-around monotonic ramoops ring reader,
 *                    BGRA8 1x/2x/4x box-filter downsampler, stored-DEFLATE PNG encoder,
 *                    BootResetCore normal/bootloader SDAM cell transitions, and the
 *                    SpringBoard hot-UI crash-rollback state machine.
 * Mode 2 (`--serve <token> <hot_dir>`): Starts the real C HTTP server (`zizhan-debugd18.h`)
 *                    on `127.0.0.1:0`, prints `PORT=<port>` to stdout, and serves requests
 *                    until `POST /api/reboot` or stdin EOF so `zizhan-debugd.py` can test
 *                    `zctl.py` end-to-end against the real C daemon under ASan/UBSan.
 */
#ifndef _DEFAULT_SOURCE
#define _DEFAULT_SOURCE 1
#endif
#ifndef _DARWIN_C_SOURCE
#define _DARWIN_C_SOURCE 1
#endif
#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#define ZIZHAN_DEBUGD_HOST_TEST 1

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/ArmDTPlatform/BootResetCore.h"
#include "../../../userland/zizhan-debugd18.h"

/* --- Mock Kernel State for Live HTTP Server Mode --- */
static uint8_t  g_mock_ring[1024];
static uint64_t g_mock_ring_total;
static uint8_t  g_mock_pmsg[256];
static uint32_t g_mock_pmsg_len;
static ZizhanHotUiTracker g_mock_hot;
static int32_t  g_mock_wdt_rem = 300;
static uint32_t g_mock_wdt_pings = 42;
static int32_t  g_mock_hall_ovr = -1;
static int32_t  g_mock_lid_closed = 0;
static uint32_t g_mock_sb_signals;
static int      g_mock_last_sb_sig;
static int      g_mock_last_reboot = -1;
static int32_t  g_mock_last_touch[5];
static char     g_mock_last_open[240];
static int32_t  g_mock_sysctl_cam = 0;
static pthread_mutex_t g_mock_mtx = PTHREAD_MUTEX_INITIALIZER;

static void mock_ring_append(const char *s) {
    const size_t n = strlen(s);
    for (size_t i = 0; i < n; ++i) {
        g_mock_ring[(g_mock_ring_total + i) % sizeof(g_mock_ring)] = (uint8_t)s[i];
    }
    g_mock_ring_total += n;
}

static int mock_read_klog(const ZizhanDbgKlogReq *req, ZizhanDbgKlogHdr *hdr,
                          uint8_t *buf, size_t buf_cap) {
    pthread_mutex_lock(&g_mock_mtx);
    if (req->zone == 0u) {
        uint32_t maxb = req->max_bytes < (uint32_t)buf_cap ? req->max_bytes : (uint32_t)buf_cap;
        zizhan_dbg_ring_read(g_mock_ring, sizeof(g_mock_ring), g_mock_ring_total, 64u,
                             req->since_seq, maxb, buf, hdr);
    } else {
        memset(hdr, 0, sizeof(*hdr));
        hdr->total_seq = g_mock_pmsg_len;
        if (req->since_seq < g_mock_pmsg_len) {
            hdr->start_seq = req->since_seq;
            uint32_t avail = g_mock_pmsg_len - (uint32_t)req->since_seq;
            if (avail > buf_cap) { avail = (uint32_t)buf_cap; }
            hdr->byte_len = avail;
            memcpy(buf, g_mock_pmsg + req->since_seq, avail);
        } else {
            hdr->start_seq = g_mock_pmsg_len;
        }
    }
    pthread_mutex_unlock(&g_mock_mtx);
    return 0;
}

static int mock_read_fb(const ZizhanDbgFbReq *req, ZizhanDbgFbHdr *hdr,
                        uint8_t **pixels_out, size_t *pixels_len_out) {
    pthread_mutex_lock(&g_mock_mtx);
    uint32_t panel = req->panel;
    if (panel == ZIZHAN_DBG_PANEL_AUTO) {
        panel = (g_mock_lid_closed == 1) ? ZIZHAN_DBG_PANEL_OUTER : ZIZHAN_DBG_PANEL_INNER;
    }
    const uint32_t src_w = (panel == ZIZHAN_DBG_PANEL_OUTER) ? 64u : 80u;
    const uint32_t src_h = (panel == ZIZHAN_DBG_PANEL_OUTER) ? 96u : 60u;
    const uint32_t scale = req->scale ? req->scale : 2u;
    const uint32_t out_w = src_w / scale;
    const uint32_t out_h = src_h / scale;
    const uint32_t out_st = out_w * 4u;

    uint8_t *src = (uint8_t *)malloc((size_t)src_w * (size_t)src_h * 4u);
    assert(src != NULL);
    for (uint32_t y = 0; y < src_h; ++y) {
        for (uint32_t x = 0; x < src_w; ++x) {
            uint8_t *p = src + (y * src_w + x) * 4u;
            p[0] = (uint8_t)(panel == ZIZHAN_DBG_PANEL_OUTER ? 200u : 40u); /* B */
            p[1] = (uint8_t)((x * 3u) & 0xffu);                             /* G */
            p[2] = (uint8_t)((y * 4u) & 0xffu);                             /* R */
            p[3] = 0xffu;
        }
    }

    const size_t need = (size_t)out_st * (size_t)out_h;
    uint8_t *dst = (uint8_t *)malloc(need);
    assert(dst != NULL);
    for (uint32_t oy = 0; oy < out_h; ++oy) {
        zizhan_dbg_downsample_bgra_row(dst + (size_t)oy * out_st, src, src_w * 4u, src_w, src_h, oy, scale);
    }
    free(src);

    memset(hdr, 0, sizeof(*hdr));
    hdr->width = out_w;
    hdr->height = out_h;
    hdr->stride = out_st;
    hdr->format = 1u;
    hdr->panel = panel;
    hdr->seq = 77u;
    hdr->src_width = src_w;
    hdr->src_height = src_h;
    *pixels_out = dst;
    *pixels_len_out = need;
    pthread_mutex_unlock(&g_mock_mtx);
    return 0;
}

static int mock_ctl(const ZizhanDbgCtlReq *req, ZizhanDbgStatusResp *st) {
    pthread_mutex_lock(&g_mock_mtx);
    int32_t op_res = 0;
    if (req->op == ZIZHAN_DBG_OP_EXTEND_WDT) {
        int32_t want = (int32_t)(req->duration_ms < 30u ? 30u : (req->duration_ms > 3600u ? 3600u : req->duration_ms));
        if (req->y0 != 0 || want > g_mock_wdt_rem) {
            g_mock_wdt_rem = want;
        }
        op_res = g_mock_wdt_rem;
    } else if (req->op == ZIZHAN_DBG_OP_HALL_OVERRIDE) {
        g_mock_hall_ovr = req->x0;
        g_mock_lid_closed = (req->x0 == 1) ? 1 : 0;
        op_res = req->x0;
    } else if (req->op == ZIZHAN_DBG_OP_ACCEL_OVERRIDE) {
        op_res = (req->target == 1u) ? 1 : 0;
    } else if (req->op == ZIZHAN_DBG_OP_TOUCH) {
        g_mock_last_touch[0] = (int32_t)req->target;
        g_mock_last_touch[1] = req->x0;
        g_mock_last_touch[2] = req->y0;
        g_mock_last_touch[3] = req->x1;
        g_mock_last_touch[4] = req->y1;
        char tline[96];
        snprintf(tline, sizeof(tline), "MOCK_TOUCH_OK p=%u x0=%d y0=%d x1=%d y1=%d\n",
                 req->target, req->x0, req->y0, req->x1, req->y1);
        mock_ring_append(tline);
    } else if (req->op == ZIZHAN_DBG_OP_KEY) {
        char line[64];
        snprintf(line, sizeof(line), "MOCK_KEY_%u\n", req->target);
        mock_ring_append(line);
    } else if (req->op == ZIZHAN_DBG_OP_SAMPLE_PROC) {
        char line[64];
        snprintf(line, sizeof(line), "ZIZHAN_SAMPLE proc=%s s=%u\n", req->text, req->duration_ms);
        mock_ring_append(line);
        op_res = (int32_t)req->duration_ms;
    } else if (req->op == ZIZHAN_DBG_OP_HOT_UI) {
        uint32_t raw_st = zizhan_hot_ui_ctl_step(&g_mock_hot, req->target, 1000ull);
        if (raw_st == 0xffffffffu) {
            pthread_mutex_unlock(&g_mock_mtx);
            return ENOENT;
        }
        op_res = (int32_t)raw_st;
    } else if (req->op == ZIZHAN_DBG_OP_SIGNAL_SB) {
        if (req->target == 15u) {
            (void)zizhan_hot_ui_ctl_step(&g_mock_hot, ZIZHAN_HOT_UI_NOTE_RESTART, 1000ull);
        }
        g_mock_sb_signals += 1u;
        g_mock_last_sb_sig = (int)req->target;
        op_res = 1234;
    } else if (req->op == ZIZHAN_DBG_OP_REBOOT) {
        g_mock_last_reboot = (int)req->target;
        __atomic_store_n(&g_zdbg_stop_flag, 1, __ATOMIC_RELEASE);
        int wfd = socket(AF_INET, SOCK_STREAM, 0);
        if (wfd >= 0) {
            struct sockaddr_in wsin;
            memset(&wsin, 0, sizeof(wsin));
            wsin.sin_family = AF_INET;
            wsin.sin_port = htons(g_zdbg_bound_port);
            (void)inet_pton(AF_INET, "127.0.0.1", &wsin.sin_addr);
            (void)connect(wfd, (struct sockaddr *)&wsin, sizeof(wsin));
            close(wfd);
        }
    }

    memset(st, 0, sizeof(*st));
    st->uptime_ms = 123456ull;
    st->klog_total_bytes = g_mock_ring_total;
    st->pmsg_bytes = g_mock_pmsg_len;
    st->autoreset_rem_s = g_mock_wdt_rem;
    st->autoreset_pings = g_mock_wdt_pings;
    st->lid_closed = g_mock_lid_closed;
    st->hall_override = g_mock_hall_ovr;
    st->outer_active_view = g_mock_lid_closed ? 3u : 0u;
    st->inner_display_pwr = g_mock_lid_closed ? 0 : 1;
    st->zc_flipped_tag = 900u;
    st->batt_soc_pct = 84;
    st->batt_mv = 4120;
    st->batt_ma = -215;
    st->batt_charging = 0u;
    st->hot_ui_state = g_mock_hot.state;
    st->hot_ui_rollbacks = g_mock_hot.rollbacks;
    st->hot_ui_sb_execs = g_mock_hot.sb_execs;
    st->op_result = op_res;
    st->inner_w = 2160u;
    st->inner_h = 1916u;
    st->outer_w = 1080u;
    st->outer_h = 2520u;
    pthread_mutex_unlock(&g_mock_mtx);
    return 0;
}

static int mock_sysctl_get(const char *name, char *val_out, size_t val_cap) {
    if (strcmp(name, "kern.zizhan_cam_ctrl") == 0) {
        snprintf(val_out, val_cap, "%d", g_mock_sysctl_cam);
        return 0;
    }
    if (strcmp(name, "kern.zizhan_bootargs") == 0) {
        if (val_cap < 1501u) {
            return ENOMEM;
        }
        memset(val_out, 'B', 1500u);
        val_out[1500u] = '\0';
        return 0;
    }
    return ENOENT;
}

static int mock_sysctl_set(const char *name, const char *val_str) {
    if (strcmp(name, "kern.zizhan_cam_ctrl") == 0) {
        g_mock_sysctl_cam = atoi(val_str);
        return 0;
    }
    return ENOENT;
}

static int mock_open_cmd(const char *cmd) {
    pthread_mutex_lock(&g_mock_mtx);
    snprintf(g_mock_last_open, sizeof(g_mock_last_open), "%s", cmd);
    char line[280];
    snprintf(line, sizeof(line), "MOCK_OPEN:%s\n", cmd);
    mock_ring_append(line);
    pthread_mutex_unlock(&g_mock_mtx);
    return 0;
}

static int mock_stage_ui(const uint8_t *bytes, size_t len) {
    if (!bytes || len < 64u) {
        return EINVAL;
    }
    uint32_t mhdr[4] = {0};
    memcpy(mhdr, bytes, sizeof(mhdr));
    if (mhdr[0] != 0xfeedfacfu || mhdr[1] != 0x0100000cu || mhdr[3] != 6u) {
        return EINVAL;
    }
    pthread_mutex_lock(&g_mock_mtx);
    uint32_t slot = zizhan_hot_ui_pick_stage_slot(&g_mock_hot);
    zizhan_hot_ui_mark_staged(&g_mock_hot, slot, 1);
    pthread_mutex_unlock(&g_mock_mtx);
    return 0;
}

/* Synthesize a valid minimal thin arm64 MH_DYLIB signed with 4K SHA-256 CodeDirectory for upload test. */
static size_t make_valid_4k_dylib(uint8_t *buf, size_t cap) {
    memset(buf, 0, cap);
    const uint32_t text_off = 4096u, text_sz = 4096u;
    const uint32_t le_off = 8192u, le_sz = 64u;
    zizhan_ipa_put_le32(buf + 0u,  0xfeedfacfu); /* MH_MAGIC_64 */
    zizhan_ipa_put_le32(buf + 4u,  0x0100000cu); /* CPU_TYPE_ARM64 */
    zizhan_ipa_put_le32(buf + 8u,  0u);
    zizhan_ipa_put_le32(buf + 12u, 6u);          /* MH_DYLIB */
    zizhan_ipa_put_le32(buf + 16u, 2u);          /* ncmds = 2 (__TEXT + __LINKEDIT) */
    zizhan_ipa_put_le32(buf + 20u, 144u);        /* sizeofcmds = 2 * 72 */
    zizhan_ipa_put_le32(buf + 24u, 0u);

    /* LC_SEGMENT_64 __TEXT */
    uint8_t *c0 = buf + 32u;
    zizhan_ipa_put_le32(c0 + 0u, 0x19u);
    zizhan_ipa_put_le32(c0 + 4u, 72u);
    memcpy(c0 + 8u, "__TEXT", 6u);
    zizhan_ipa_put_le64(c0 + 24u, 0ull);
    zizhan_ipa_put_le64(c0 + 32u, 8192ull);
    zizhan_ipa_put_le64(c0 + 40u, 0ull);
    zizhan_ipa_put_le64(c0 + 48u, 8192ull);

    /* LC_SEGMENT_64 __LINKEDIT */
    uint8_t *c1 = buf + 104u;
    zizhan_ipa_put_le32(c1 + 0u, 0x19u);
    zizhan_ipa_put_le32(c1 + 4u, 72u);
    memcpy(c1 + 8u, "__LINKEDIT", 10u);
    zizhan_ipa_put_le64(c1 + 24u, 8192ull);
    zizhan_ipa_put_le64(c1 + 32u, 16384ull);
    zizhan_ipa_put_le64(c1 + 40u, le_off);
    zizhan_ipa_put_le64(c1 + 48u, le_sz);

    (void)text_off;
    (void)text_sz;
    size_t signed_len = 0u;
    int rc = zizhan_macho_sign_adhoc_4k(buf, le_off + le_sz, cap, "org.unixnu.zizhan.hotui", &signed_len);
    assert(rc == ZIZHAN_IPA_OK);
    return signed_len;
}

static void test_phase101g_staged_fb_downsample(void);
static void test_phase101_staged_downsample_boundaries(void);
static void test_uat39_fast_downsample_and_png(void);

static void run_unit_tests(void) {
    /* 1. Constant-time token & bind-IP policy checks */
    const char *good = "0123456789abcdef0123456789abcdef";
    assert(zizhan_dbg_token_eq(good, strlen(good), good, strlen(good)) == 1);
    assert(zizhan_dbg_token_eq(good, strlen(good), "0123456789abcdef0123456789abcdee", 32) == 0);
    assert(zizhan_dbg_token_eq(good, strlen(good), "0123456789abcdef", 16) == 0);
    assert(zizhan_dbg_token_eq("short", 5, "short", 5) == 0); /* < 16 bytes refused */
    char long_tok[256];
    memset(long_tok, 'a', sizeof(long_tok) - 1u);
    long_tok[sizeof(long_tok) - 1u] = '\0';
    assert(zizhan_dbg_token_eq(good, strlen(good), long_tok, strlen(long_tok)) == 0); /* > MAX_LEN refused */
    assert(zdbg_query_i64("ms=999999999999999999999999999", "ms", 55) == 55); /* ERANGE -> default */
    assert(zdbg_clamp_u32(-5, 10u, 5000u) == 10u); /* negative clamped instead of wrapping */
    assert(zdbg_clamp_u32(99999, 10u, 5000u) == 5000u);
    const char *am = NULL;
    assert(strcmp(zizhan_dbg_select_bind_ip(64u, 0, &am), "0.0.0.0") == 0 && strcmp(am, "bearer-token") == 0);
    /* HIGH-NEW-1: zizhan_dbg_notoken=1 MUST force 127.0.0.1 even if /chosen/zizhan-dbg-token is 64B! */
    assert(strcmp(zizhan_dbg_select_bind_ip(64u, 1, &am), "127.0.0.1") == 0 && strcmp(am, "loopback-or-notoken") == 0);
    assert(strcmp(zizhan_dbg_select_bind_ip(0u, 1, &am), "127.0.0.1") == 0 && strcmp(am, "loopback-or-notoken") == 0);

    /* 2. Unattended silence & security sysctl policy */
    assert(zizhan_dbg_sysctl_name_valid("kern.zizhan_cam_ctrl") == 1);
    assert(zizhan_dbg_sysctl_name_valid("kern.zizhan_dbg_token") == 0);
    assert(zizhan_dbg_sysctl_name_valid("kern.exec_inject") == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_cam_ctrl", "2", 0) == 1);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_outer_mode", "1", 0) == 1);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_outer_mode", "2", 0) == 1);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_outer_mode", "0", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_outer_mode", "3", 0) == 0);
    /* HIGH-3: block haptics (0x101) and speaker routing (0x201) via cam_ctrl when user_present==0! */
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_cam_ctrl", "0x101", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_cam_ctrl", "0x201", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_cam_ctrl", "0x101", 1) == 1);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_audio_attended", "1", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_pulse_dry", "0", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_haptics_dry", "0", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.pong_audio", "1", 0) == 0);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_audio_attended", "1", 1) == 1);
    assert(zizhan_dbg_sysctl_write_allowed("kern.zizhan_inject_apps", "1", 1) == 0);

    /* 3. Wrap-around monotonic ring reader */
    uint8_t ring[100];
    memset(ring, 0, sizeof(ring));
    uint64_t total = 0;
    for (unsigned i = 0; i < 260u; ++i) {
        ring[total % sizeof(ring)] = (uint8_t)('A' + (i % 26u));
        total += 1ull;
    }
    uint8_t out[128];
    ZizhanDbgKlogHdr khdr;
    zizhan_dbg_ring_read(ring, sizeof(ring), total, 10u, 50ull, 64u, out, &khdr);
    assert(khdr.dropped == 1u);
    assert(khdr.start_seq == 170ull); /* 260 - (100 - 10) */
    assert(khdr.byte_len == 64u);
    for (unsigned i = 0; i < khdr.byte_len; ++i) {
        assert(out[i] == (uint8_t)('A' + ((170u + i) % 26u)));
    }

    /* 4. BGRA8 downsampler & stored PNG encoder */
    uint8_t fb[16 * 12 * 4];
    for (unsigned i = 0; i < 16u * 12u; ++i) {
        fb[i * 4u + 0u] = 10u;
        fb[i * 4u + 1u] = 20u;
        fb[i * 4u + 2u] = 30u;
        fb[i * 4u + 3u] = 255u;
    }
    uint8_t ds[8 * 6 * 4];
    for (unsigned y = 0; y < 6u; ++y) {
        zizhan_dbg_downsample_bgra_row(ds + y * 32u, fb, 64u, 16u, 12u, y, 2u);
    }
    assert(ds[0] == 10u && ds[1] == 20u && ds[2] == 30u && ds[3] == 255u);
    uint8_t png[4096];
    size_t png_len = zizhan_dbg_encode_png_stored(ds, 8u, 6u, 32u, png, sizeof(png));
    assert(png_len > 60u);
    assert(png[0] == 0x89u && png[1] == 'P' && png[2] == 'N' && png[3] == 'G');

    /* 5. BootResetCore normal vs bootloader SDAM reason */
    uint32_t core[0x3000 / 4] = {0}, cnfg[0x4000 / 4] = {0};
    core[0] = BR_VERSION_V7_MIN;
    core[BR_FEATURES / 4] = 4u;
    core[(BR_APID_MAP + 4 * 1) / 4] = (uint32_t)BR_SDAM_PPID << 8;
    cnfg[(BR_CNFG_OWNER + 4 * 1) / 4] = 0u;
    struct br_arbiter arb = { core, cnfg, 0 };
    struct br_found fnd;
    assert(br_find(&arb, &fnd) == 0 && fnd.apid == 1);
    /* Simulate write mirroring into RDATA0: test bit math directly on cell 0x05 -> 0x01 for Android! */
    uint8_t expected_android = (uint8_t)((0x05u & ~BR_REBOOT_MASK) | (BR_REBOOT_NORMAL << BR_REBOOT_SHIFT));
    assert(expected_android == 0x01u);

    /* 6. Hot-UI crash-rollback & inactive-slot staging state machine */
    ZizhanHotUiTracker ht;
    memset(&ht, 0, sizeof(ht));
    /* CRITICAL-NEW-2: ARM without staged_valid MUST fail (0xffffffff) without entering TRIAL! */
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_ARM, 900ull) == 0xffffffffu);
    assert(ht.state == ZIZHAN_HOT_UI_STATE_STOCK);
    assert(zizhan_hot_ui_pick_stage_slot(&ht) == 0u);
    zizhan_hot_ui_mark_staged(&ht, 0u, 1);
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_ARM, 1000ull) == ZIZHAN_HOT_UI_STATE_TRIAL);
    assert(ht.active_slot == 0u && ht.staged_valid == 0u);
    /* backboardd and installd are NEVER overridden */
    assert(zizhan_hot_ui_step_exec(&ht, "backboardd", 10u, 0, 1100ull) == 0);
    assert(zizhan_hot_ui_step_exec(&ht, "installd", 8u, 0, 1100ull) == 0);
    /* Apps stay on stock during TRIAL before SpringBoard confirms */
    assert(zizhan_hot_ui_step_exec(&ht, "MyThirdPartyApp", 15u, 1, 1200ull) == 0);
    /* First SpringBoard respawn gets candidate */
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 1300ull) == 1);
    /* MEDIUM-1: Unconfirmed 2nd SpringBoard respawn even >15s later (+25s) MUST auto-rollback! */
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 26500ull) == 0);
    assert(ht.state == ZIZHAN_HOT_UI_STATE_STOCK && ht.rollbacks == 1u);

    /* Re-stage + re-arm, SpringBoard spawns at t=5100, confirms at t=10100:
     * MEDIUM-1: normal respawn at t=21000 (>=15s after exec t=5100, even though <15s after confirm!) MUST NOT rollback! */
    zizhan_hot_ui_mark_staged(&ht, zizhan_hot_ui_pick_stage_slot(&ht), 1);
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_ARM, 5000ull) == ZIZHAN_HOT_UI_STATE_TRIAL);
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 5100ull) == 1);
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_CONFIRM, 10100ull) == ZIZHAN_HOT_UI_STATE_CONFIRMED);
    assert(ht.active_slot == 0u);
    /* CRITICAL-NEW-2: Staging twice while CONFIRMED on slot 0 MUST keep picking slot 1 and NEVER flip active_slot early! */
    assert(zizhan_hot_ui_pick_stage_slot(&ht) == 1u);
    zizhan_hot_ui_mark_staged(&ht, 1u, 1);
    assert(ht.active_slot == 0u);
    assert(zizhan_hot_ui_pick_stage_slot(&ht) == 1u);
    assert(zizhan_hot_ui_step_exec(&ht, "MyThirdPartyApp", 15u, 1, 12000ull) == 1);
    assert(ht.active_slot == 0u);
    assert(zizhan_hot_ui_step_exec(&ht, "backboardd", 10u, 0, 12000ull) == 0);
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 21000ull) == 1);
    assert(ht.state == ZIZHAN_HOT_UI_STATE_CONFIRMED && ht.rollbacks == 1u);
    /* Intentional respring within 2s via NOTE_RESTART MUST NOT rollback! */
    (void)zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_NOTE_RESTART, 22000ull);
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 23000ull) == 1);
    assert(ht.state == ZIZHAN_HOT_UI_STATE_CONFIRMED && ht.rollbacks == 1u);
    /* ARM now atomically promotes staged slot 1 -> active_slot 1! */
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_ARM, 23500ull) == ZIZHAN_HOT_UI_STATE_TRIAL);
    assert(ht.active_slot == 1u && ht.staged_valid == 0u);
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 24000ull) == 1);
    assert(zizhan_hot_ui_ctl_step(&ht, ZIZHAN_HOT_UI_CONFIRM, 29000ull) == ZIZHAN_HOT_UI_STATE_CONFIRMED);
    /* Unexpected crash 4s later (no NOTE_RESTART, <15s since exec t=24000) -> auto-rollback! */
    assert(zizhan_hot_ui_step_exec(&ht, "SpringBoard", 11u, 0, 31000ull) == 0);
    assert(ht.state == ZIZHAN_HOT_UI_STATE_STOCK && ht.rollbacks == 2u);

    /* 7. DU-727: Delayed input thread handles >= 1000 ms via nanosleep (zdbg_sleep_ms) without EINVAL skip */
    {
        int (*prev_ctl)(const ZizhanDbgCtlReq *, ZizhanDbgStatusResp *) = g_zdbg_host_ops.ctl;
        g_zdbg_host_ops.ctl = mock_ctl;
        ZdbgDelayedInput *di = (ZdbgDelayedInput *)calloc(1u, sizeof(*di));
        assert(di != NULL);
        di->req.op = ZIZHAN_DBG_OP_STATUS;
        di->delay_ms = 1050u;
        uint64_t t0 = zdbg_mono_ms();
        (void)zdbg_delayed_input_thread(di);
        uint64_t elapsed = zdbg_mono_ms() - t0;
        assert(elapsed >= 950ull && elapsed < 4000ull);
        g_zdbg_host_ops.ctl = prev_ctl;
    }

    /* 8. Phase 82: header count, image geometry guard, exact=2^32, revert-ui & klog byte_len bounds */
    {
        const char *dup_hdrs = "POST /api/status HTTP/1.1\r\nContent-Length: 4\r\ncontent-length: 8\r\n\r\n";
        assert(zdbg_header_count(dup_hdrs, "Content-Length") == 2u);
        assert(zdbg_header_count("GET / HTTP/1.1\r\nHost: x\r\n\r\n", "Content-Length") == 0u);

        uint8_t tiny[16] = {0};
        size_t out_len = 99u;
        const char *mime = NULL;
        assert(zdbg_encode_image(tiny, 0u, 4u, 16u, false, 80, &out_len, &mime) == NULL && out_len == 0u);
        assert(zdbg_encode_image(tiny, 8u, 2u, 16u, false, 80, &out_len, &mime) == NULL && out_len == 0u);
        assert(zdbg_encode_image(tiny, 5000u, 2u, 20000u, false, 80, &out_len, &mime) == NULL && out_len == 0u);
    }
    test_phase101g_staged_fb_downsample();
    test_phase101_staged_downsample_boundaries();
    test_uat39_fast_downsample_and_png();
}

typedef struct {
    const volatile uint8_t *va_seq[8];
    uint32_t seq_vals[8];
    uint32_t w;
    uint32_t h;
    uint32_t stride;
    uint32_t idx;
    uint32_t max_idx;
    uint32_t sleep_calls;
    uint32_t last_sleep_ms;
} StageSnapMock;

static uint32_t stage_mock_snap(void *ctx,
                                const volatile uint8_t **va_out,
                                uint32_t *w_out,
                                uint32_t *h_out,
                                uint32_t *stride_out) {
    StageSnapMock *m = (StageSnapMock *)ctx;
    uint32_t i = m->idx < m->max_idx ? m->idx : m->max_idx;
    if (m->idx < m->max_idx) {
        m->idx++;
    }
    if (va_out) {
        *va_out = m->va_seq[i];
    }
    if (w_out) {
        *w_out = m->w;
    }
    if (h_out) {
        *h_out = m->h;
    }
    if (stride_out) {
        *stride_out = m->stride;
    }
    return m->seq_vals[i];
}

static void stage_mock_sleep(void *ctx, uint32_t ms) {
    StageSnapMock *m = (StageSnapMock *)ctx;
    m->sleep_calls++;
    m->last_sleep_ms = ms;
}

static void test_phase101g_staged_fb_downsample(void) {
    /* 1. Staging eligibility bounds: scale=2 inner 1080x958 (~4.14 MiB) staged; scale=1 or >6 MiB falls back */
    assert(zizhan_dbg_should_stage_frame(2u, 1080u * 4u, 958u) == 1);
    assert(zizhan_dbg_should_stage_frame(4u, 540u * 4u, 479u) == 1);
    assert(zizhan_dbg_should_stage_frame(2u, 540u * 4u, 1260u) == 1); /* outer scale=2 (~2.72 MiB) */
    assert(zizhan_dbg_should_stage_frame(1u, 1080u * 4u, 958u) == 0);
    assert(zizhan_dbg_should_stage_frame(2u, 2048u * 4u, 1024u) == 0); /* 8 MiB > 6 MiB */
    assert(zizhan_dbg_should_stage_frame(2u, 0u, 958u) == 0);

    uint8_t fb_a[16 * 12 * 4];
    uint8_t fb_b[16 * 12 * 4];
    for (unsigned i = 0; i < 16u * 12u; ++i) {
        fb_a[i * 4u + 0u] = 10u; fb_a[i * 4u + 1u] = 20u; fb_a[i * 4u + 2u] = 30u; fb_a[i * 4u + 3u] = 255u;
        fb_b[i * 4u + 0u] = 90u; fb_b[i * 4u + 1u] = 100u; fb_b[i * 4u + 2u] = 110u; fb_b[i * 4u + 3u] = 255u;
    }
    uint8_t stage[8 * 6 * 4];

    /* 2. Stable on first pass: 1 attempt, 0 sleeps */
    StageSnapMock m_ok = {
        .va_seq = { fb_a },
        .seq_vals = { 42u },
        .w = 16u, .h = 12u, .stride = 64u, .idx = 0u, .max_idx = 0u
    };
    uint32_t attempts = 0u;
    int stable = 0;
    uint32_t seq = zizhan_dbg_downsample_staged(
        stage, 6u, 32u, 2u, fb_a, 16u, 12u, 64u, 42u,
        stage_mock_snap, &m_ok, stage_mock_sleep, &m_ok, &attempts, &stable);
    assert(seq == 42u && attempts == 1u && stable == 1 && m_ok.sleep_calls == 0u);
    assert(stage[0] == 10u && stage[1] == 20u && stage[2] == 30u && stage[3] == 255u);

    /* 3. Mid-copy flip (seq 42->43, va fb_a->fb_b) retries once after 2 ms and captures clean fb_b */
    StageSnapMock m_flip = {
        .va_seq = { fb_b, fb_b, fb_b },
        .seq_vals = { 43u, 43u, 43u },
        .w = 16u, .h = 12u, .stride = 64u, .idx = 0u, .max_idx = 2u
    };
    seq = zizhan_dbg_downsample_staged(
        stage, 6u, 32u, 2u, fb_a, 16u, 12u, 64u, 42u,
        stage_mock_snap, &m_flip, stage_mock_sleep, &m_flip, &attempts, &stable);
    assert(seq == 43u && attempts == 2u && stable == 1);
    assert(m_flip.sleep_calls == 1u && m_flip.last_sleep_ms == 2u);
    assert(stage[0] == 90u && stage[1] == 100u && stage[2] == 110u && stage[3] == 255u);

    /* 4. Continuous flips cap strictly at 4 attempts (3 retries) and return last frame without hanging */
    StageSnapMock m_busy = {
        .va_seq = { fb_b, fb_a, fb_b, fb_a, fb_b, fb_a, fb_b },
        .seq_vals = { 101u, 102u, 103u, 104u, 105u, 106u, 107u },
        .w = 16u, .h = 12u, .stride = 64u, .idx = 0u, .max_idx = 6u
    };
    seq = zizhan_dbg_downsample_staged(
        stage, 6u, 32u, 2u, fb_a, 16u, 12u, 64u, 100u,
        stage_mock_snap, &m_busy, stage_mock_sleep, &m_busy, &attempts, &stable);
    assert(attempts == 4u && stable == 0 && m_busy.sleep_calls == 3u && seq == 106u);
}

/* Host Task #43: boundary / hostile-geometry cases of the zero-tear staged framebuffer downsample.
 * Every stage buffer below is a heap block of EXACTLY the bytes the caller owns, so AddressSanitizer
 * faults on any write past it; refused frames must leave the buffer untouched (sentinel 0xA5). */
static uint8_t *boundary_stage_new(size_t bytes) {
    uint8_t *p = (uint8_t *)malloc(bytes ? bytes : 1u);
    assert(p != NULL);
    memset(p, 0xA5, bytes);
    return p;
}

static int boundary_stage_untouched(const uint8_t *p, size_t bytes) {
    for (size_t i = 0; i < bytes; ++i) {
        if (p[i] != 0xA5u) {
            return 0;
        }
    }
    return 1;
}

static void test_phase101_staged_downsample_boundaries(void) {
    uint8_t fb[16 * 16 * 4];
    for (unsigned i = 0; i < 16u * 16u; ++i) {
        fb[i * 4u + 0u] = 40u; fb[i * 4u + 1u] = 80u; fb[i * 4u + 2u] = 120u; fb[i * 4u + 3u] = 7u;
    }
    uint32_t attempts = 99u;
    int stable = 99;

    /* 1. Eligibility bounds: exactly 6 MiB is staged, one row more is not; only scale 2 and 4 stage. */
    assert(zizhan_dbg_should_stage_frame(2u, 4096u, 1536u) == 1);            /* 6291456 == 6 MiB */
    assert(zizhan_dbg_should_stage_frame(2u, 4096u, 1537u) == 0);
    assert(zizhan_dbg_should_stage_frame(4u, 4096u, 1536u) == 1);
    assert(zizhan_dbg_should_stage_frame(3u, 16u, 16u) == 0);                /* not a box filter */
    assert(zizhan_dbg_should_stage_frame(0u, 16u, 16u) == 0);
    assert(zizhan_dbg_should_stage_frame(8u, 16u, 16u) == 0);
    assert(zizhan_dbg_should_stage_frame(2u, 0xFFFFFFFFu, 0xFFFFFFFFu) == 0); /* product overflows 32 bits */
    assert(zizhan_dbg_should_stage_frame(2u, 0xFFFFFFFFu, 2u) == 0);
    assert(zizhan_dbg_should_stage_frame(2u, 1u, 0xFFFFFFFFu) == 0);
    assert(zizhan_dbg_should_stage_frame(2u, 0u, 8u) == 0);
    assert(zizhan_dbg_should_stage_frame(2u, 8u, 0u) == 0);

    /* 2. scale=1/2/4 produce exact box-filter output into an exactly-sized heap stage. */
    {
        const uint32_t scales[3] = { 1u, 2u, 4u };
        for (unsigned k = 0; k < 3u; ++k) {
            const uint32_t sc = scales[k];
            const uint32_t ow = 16u / sc, oh = 16u / sc, ost = ow * 4u;
            uint8_t *stage = boundary_stage_new((size_t)ost * oh);
            uint32_t seq = zizhan_dbg_downsample_staged(stage, oh, ost, sc, fb, 16u, 16u, 64u, 5u,
                                                        NULL, NULL, NULL, NULL, &attempts, &stable);
            assert(seq == 5u && attempts == 1u && stable == 1);
            for (uint32_t i = 0; i < ow * oh; ++i) {
                assert(stage[i * 4u + 0u] == 40u && stage[i * 4u + 1u] == 80u && stage[i * 4u + 2u] == 120u);
                /* The box filter (2:1, 4:1) forces opaque alpha; the 1:1 copy keeps the source byte as is (7). */
                assert(stage[i * 4u + 3u] == (sc == 1u ? 7u : 255u));
            }
            free(stage);
        }
    }

    /* 3. NULL stage / NULL framebuffer / zero extents: no work, no crash, `init_seq` handed back, not stable. */
    {
        uint8_t *stage = boundary_stage_new(64u);
        assert(zizhan_dbg_downsample_staged(NULL, 4u, 16u, 2u, fb, 16u, 16u, 64u, 77u, NULL, NULL, NULL, NULL, &attempts, &stable) == 77u);
        assert(attempts == 0u && stable == 0);
        attempts = 99u; stable = 99;
        assert(zizhan_dbg_downsample_staged(stage, 4u, 16u, 2u, NULL, 16u, 16u, 64u, 78u, NULL, NULL, NULL, NULL, &attempts, &stable) == 78u);
        assert(attempts == 0u && stable == 0);
        assert(zizhan_dbg_downsample_staged(stage, 0u, 16u, 2u, fb, 16u, 16u, 64u, 79u, NULL, NULL, NULL, NULL, NULL, NULL) == 79u);
        assert(zizhan_dbg_downsample_staged(stage, 4u, 0u, 2u, fb, 16u, 16u, 64u, 80u, NULL, NULL, NULL, NULL, NULL, NULL) == 80u);
        assert(boundary_stage_untouched(stage, 64u));
        free(stage);
    }

    /* 4. Hostile geometry is refused BEFORE any write (sentinel intact, 0 attempts, not stable). */
    {
        uint8_t *stage = boundary_stage_new(8u * 8u * 4u);
        /* out_stride 16 < (16/2)*4 = 32 bytes per row: the last rows would run past the buffer. */
        attempts = 99u; stable = 99;
        assert(zizhan_dbg_downsample_staged(stage, 8u, 16u, 2u, fb, 16u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && stable == 0 && boundary_stage_untouched(stage, 8u * 8u * 4u));
        /* scale 3 is the 1:1 copy (64 bytes per row), so a stride sized for 16/3 pixels is too small. */
        assert(zizhan_dbg_downsample_staged(stage, 5u, 20u, 3u, fb, 16u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && stable == 0 && boundary_stage_untouched(stage, 8u * 8u * 4u));
        /* scale 0 behaves like 1 and is held to the same rule. */
        assert(zizhan_dbg_downsample_staged(stage, 5u, 20u, 0u, fb, 16u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && boundary_stage_untouched(stage, 8u * 8u * 4u));
        /* source narrower than one output pixel (init_w < scale), and a source stride below init_w * 4. */
        assert(zizhan_dbg_downsample_staged(stage, 1u, 4u, 4u, fb, 3u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && boundary_stage_untouched(stage, 8u * 8u * 4u));
        assert(zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 60u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && boundary_stage_untouched(stage, 8u * 8u * 4u));
        /* Over the 6 MiB staging cap and 32/64-bit product overflow: refused without touching a 288-byte buffer. */
        assert(zizhan_dbg_downsample_staged(stage, 1537u, 4096u, 2u, fb, 16u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && boundary_stage_untouched(stage, 8u * 8u * 4u));
        assert(zizhan_dbg_downsample_staged(stage, 0xFFFFFFFFu, 0xFFFFFFFFu, 2u, fb, 16u, 16u, 64u, 9u, NULL, NULL, NULL, NULL, &attempts, &stable) == 9u);
        assert(attempts == 0u && boundary_stage_untouched(stage, 8u * 8u * 4u));
        free(stage);
    }

    /* 5. More output rows than the source has: the rows past the source are skipped (not read, not written). */
    {
        uint8_t *stage = boundary_stage_new(10u * 32u);
        uint32_t seq = zizhan_dbg_downsample_staged(stage, 10u, 32u, 2u, fb, 16u, 16u, 64u, 3u, NULL, NULL, NULL, NULL, &attempts, &stable);
        assert(seq == 3u && attempts == 1u && stable == 1);
        assert(stage[7u * 32u + 0u] == 40u);                         /* last real row (out_y 7 -> src rows 14, 15) */
        assert(boundary_stage_untouched(stage + 8u * 32u, 2u * 32u)); /* rows 8, 9 had no source */
        free(stage);
    }

    /* 6. `seq` wrap-around UINT32_MAX -> 0 is a flip (unstable), and 0 -> 0 with the same frame is stable. */
    {
        uint8_t *stage = boundary_stage_new(8u * 32u);
        StageSnapMock wrap = {
            .va_seq = { fb, fb },
            .seq_vals = { 0u, 0u },
            .w = 16u, .h = 16u, .stride = 64u, .idx = 0u, .max_idx = 1u
        };
        uint32_t seq = zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 64u, 0xFFFFFFFFu,
                                                    stage_mock_snap, &wrap, stage_mock_sleep, &wrap, &attempts, &stable);
        assert(seq == 0u && attempts == 2u && stable == 1 && wrap.sleep_calls == 1u);
        StageSnapMock same = {
            .va_seq = { fb },
            .seq_vals = { 0u },
            .w = 16u, .h = 16u, .stride = 64u, .idx = 0u, .max_idx = 0u
        };
        seq = zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 64u, 0u,
                                           stage_mock_snap, &same, stage_mock_sleep, &same, &attempts, &stable);
        assert(seq == 0u && attempts == 1u && stable == 1 && same.sleep_calls == 0u);
        free(stage);
    }

    /* 7. A flip into a different geometry or an absurd stride stops retrying and keeps the last copied frame. */
    {
        uint8_t *stage = boundary_stage_new(8u * 32u);
        StageSnapMock bad_geo = {
            .va_seq = { fb, fb },
            .seq_vals = { 2u, 2u },
            .w = 16u, .h = 12u, .stride = 64u, .idx = 0u, .max_idx = 1u   /* height changed from 16 */
        };
        uint32_t seq = zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 64u, 1u,
                                                    stage_mock_snap, &bad_geo, stage_mock_sleep, &bad_geo, &attempts, &stable);
        assert(seq == 1u && attempts == 1u && stable == 0);
        StageSnapMock bad_stride = {
            .va_seq = { fb, fb },
            .seq_vals = { 2u, 2u },
            .w = 16u, .h = 16u, .stride = 16385u, .idx = 0u, .max_idx = 1u
        };
        seq = zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 64u, 1u,
                                           stage_mock_snap, &bad_stride, stage_mock_sleep, &bad_stride, &attempts, &stable);
        assert(seq == 1u && attempts == 1u && stable == 0);
        StageSnapMock no_va = {
            .va_seq = { fb, NULL },
            .seq_vals = { 2u, 3u },
            .w = 16u, .h = 16u, .stride = 64u, .idx = 0u, .max_idx = 1u
        };
        seq = zizhan_dbg_downsample_staged(stage, 8u, 32u, 2u, fb, 16u, 16u, 64u, 1u,
                                           stage_mock_snap, &no_va, stage_mock_sleep, &no_va, &attempts, &stable);
        assert(seq == 1u && attempts == 1u && stable == 0);
        free(stage);
    }
}

static void ref_downsample_bgra_row(uint8_t *dst_row,
                                    const uint8_t *src_base,
                                    uint32_t src_stride,
                                    uint32_t src_w, uint32_t src_h,
                                    uint32_t out_y, uint32_t scale) {
    if (scale != 2u && scale != 4u) {
        scale = 1u;
    }
    const uint32_t out_w = src_w / scale;
    const uint32_t sy0 = out_y * scale;
    if (sy0 + scale > src_h) {
        return;
    }
    if (scale == 1u) {
        memcpy(dst_row, src_base + (size_t)sy0 * src_stride, (size_t)out_w * 4u);
        return;
    }
    const uint32_t shift = (scale == 2u) ? 2u : 4u;
    const uint32_t half = 1u << (shift - 1u);
    for (uint32_t ox = 0u; ox < out_w; ++ox) {
        uint32_t b = 0u, g = 0u, r = 0u;
        const uint32_t sx0 = ox * scale;
        for (uint32_t dy = 0u; dy < scale; ++dy) {
            const uint8_t *p = src_base + (size_t)(sy0 + dy) * src_stride + (size_t)sx0 * 4u;
            for (uint32_t dx = 0u; dx < scale; ++dx) {
                b += p[dx * 4u + 0u];
                g += p[dx * 4u + 1u];
                r += p[dx * 4u + 2u];
            }
        }
        dst_row[ox * 4u + 0u] = (uint8_t)((b + half) >> shift);
        dst_row[ox * 4u + 1u] = (uint8_t)((g + half) >> shift);
        dst_row[ox * 4u + 2u] = (uint8_t)((r + half) >> shift);
        dst_row[ox * 4u + 3u] = 0xffu;
    }
}

static void test_uat39_fast_downsample_and_png(void) {
    /* 1. Verify fast aligned & unaligned 1x/2x/4x downsamplers match scalar reference bit-for-bit. */
    const uint32_t widths[2] = { 36u, 52u };
    const uint32_t heights[2] = { 24u, 28u };
    const uint32_t scales[3] = { 1u, 2u, 4u };
    const size_t align_offsets[3] = { 0u, 4u, 1u };
    for (unsigned gi = 0u; gi < 2u; ++gi) {
        const uint32_t w = widths[gi];
        const uint32_t h = heights[gi];
        const uint32_t stride = w * 4u + 16u; /* padded stride */
        uint8_t *raw_alloc = (uint8_t *)malloc((size_t)stride * h + 16u);
        assert(raw_alloc != NULL);
        for (unsigned ai = 0u; ai < 3u; ++ai) {
            uint8_t *fb = raw_alloc + align_offsets[ai];
            for (uint32_t y = 0u; y < h; ++y) {
                uint8_t *row = fb + (size_t)y * stride;
                for (uint32_t x = 0u; x < w; ++x) {
                    row[x * 4u + 0u] = (uint8_t)((x * 7u + y * 13u + ai * 19u) & 0xffu);
                    row[x * 4u + 1u] = (uint8_t)((x * 11u + y * 5u + 31u) & 0xffu);
                    row[x * 4u + 2u] = (uint8_t)((x * 3u + y * 17u + 73u) & 0xffu);
                    row[x * 4u + 3u] = (uint8_t)((x + y) & 0xffu);
                }
            }
            for (unsigned si = 0u; si < 3u; ++si) {
                const uint32_t sc = scales[si];
                const uint32_t ow = w / sc;
                const uint32_t oh = h / sc;
                const uint32_t ost = ow * 4u;
                uint8_t *got = (uint8_t *)malloc((size_t)ost * oh);
                uint8_t *exp = (uint8_t *)malloc((size_t)ost * oh);
                assert(got != NULL && exp != NULL);
                for (uint32_t oy = 0u; oy < oh; ++oy) {
                    zizhan_dbg_downsample_bgra_row(got + (size_t)oy * ost, fb, stride, w, h, oy, sc);
                    ref_downsample_bgra_row(exp + (size_t)oy * ost, fb, stride, w, h, oy, sc);
                }
                assert(memcmp(got, exp, (size_t)ost * oh) == 0);
                free(got);
                free(exp);
            }
        }
        free(raw_alloc);
    }

    /* 2. Large synthetic frame stored-PNG multi-block (> 65535 B) split & CRC/Adler integrity. */
    const uint32_t lw = 320u;
    const uint32_t lh = 240u;
    const uint32_t lstride = lw * 4u + 16u;
    uint8_t *lfb = (uint8_t *)malloc((size_t)lstride * lh);
    assert(lfb != NULL);
    for (uint32_t y = 0u; y < lh; ++y) {
        uint8_t *row = lfb + (size_t)y * lstride;
        for (uint32_t x = 0u; x < lw; ++x) {
            row[x * 4u + 0u] = (uint8_t)((x * 5u + y) & 0xffu);
            row[x * 4u + 1u] = (uint8_t)((y * 3u + 17u) & 0xffu);
            row[x * 4u + 2u] = (uint8_t)((x ^ y) & 0xffu);
            row[x * 4u + 3u] = 0x55u;
        }
    }
    const size_t png_cap = zizhan_dbg_png_stored_bound(lw, lh);
    uint8_t *png = (uint8_t *)malloc(png_cap);
    assert(png != NULL);
    const size_t png_len = zizhan_dbg_encode_png_stored(lfb, lw, lh, lstride, png, png_cap);
    assert(png_len > 307200u && png_len <= png_cap);
    assert(memcmp(png, "\x89PNG\r\n\x1a\n", 8u) == 0);
    assert(memcmp(png + png_len - 8u, "IEND", 4u) == 0);
    free(png);
    free(lfb);
}

int main(int argc, char **argv) {
#ifdef SIGPIPE
    signal(SIGPIPE, SIG_IGN);
#endif
    if (argc == 2 && strcmp(argv[1], "--unit") == 0) {
        run_unit_tests();
        printf("zizhan-debugd unit tests: PASS\n");
        return 0;
    }
    if (argc == 4 && strcmp(argv[1], "--emit-dylib") == 0) {
        uint8_t *buf = (uint8_t *)malloc(65536u);
        assert(buf != NULL);
        size_t sz = make_valid_4k_dylib(buf, 65536u);
        FILE *fp = fopen(argv[2], "wb");
        assert(fp != NULL);
        assert(fwrite(buf, 1u, sz, fp) == sz);
        fclose(fp);
        free(buf);
        (void)argv[3];
        return 0;
    }
    if (argc == 4 && strcmp(argv[1], "--serve") == 0) {
        snprintf(g_zdbg_token, sizeof(g_zdbg_token), "%s", argv[2]);
        g_zdbg_token_len = strlen(g_zdbg_token);
        snprintf(g_zdbg_hot_ui_dir_override, sizeof(g_zdbg_hot_ui_dir_override), "%s", argv[3]);

        g_zdbg_host_ops.read_klog = mock_read_klog;
        g_zdbg_host_ops.read_fb = mock_read_fb;
        g_zdbg_host_ops.ctl = mock_ctl;
        g_zdbg_host_ops.sysctl_get = mock_sysctl_get;
        g_zdbg_host_ops.sysctl_set = mock_sysctl_set;
        g_zdbg_host_ops.open_cmd = mock_open_cmd;
        g_zdbg_host_ops.stage_ui = mock_stage_ui;

        mock_ring_append("BOOT_CONSOLE_LINE_1\n");
        const char *pmsg_init = "PONG DIAGNOSTIC v92: isolated pmsg ready\n";
        memcpy(g_mock_pmsg, pmsg_init, strlen(pmsg_init));
        g_mock_pmsg_len = (uint32_t)strlen(pmsg_init);

        if (zdbg_start_listener("127.0.0.1", 0) != 0) {
            fprintf(stderr, "bind 127.0.0.1:0 failed\n");
            return 1;
        }
        struct timeval ltv = { .tv_sec = 0, .tv_usec = 100000 };
        (void)setsockopt(g_zdbg_listen_fd, SOL_SOCKET, SO_RCVTIMEO, &ltv, sizeof(ltv));
        printf("PORT=%u\n", (unsigned)g_zdbg_bound_port);
        fflush(stdout);

        (void)zdbg_accept_loop(NULL);
        close(g_zdbg_listen_fd);
        /* Wait briefly for detached response worker to finish closing client socket */
        for (int i = 0; i < 50 && __atomic_load_n(&g_zdbg_active_clients, __ATOMIC_ACQUIRE) != 0u; ++i) {
            zdbg_sleep_ms(10u);
        }
        return 0;
    }
    fprintf(stderr, "usage: %s --unit | --emit-dylib <out> - | --serve <tok> <hot_dir>\n", argv[0]);
    return 2;
}
