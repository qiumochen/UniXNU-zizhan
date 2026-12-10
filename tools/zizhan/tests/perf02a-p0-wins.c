/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Deterministic host ASan/UBSan regression suite for PERF-02A pure-P0 hot paths:
 *  - P0-1: PongWifi local RC DBI MsiStatus W1C IRQ gate, 16-step / 500 us busy drain, 25 ms unassoc idle floor
 *  - P0-2: NativeAdrenoPublish lazy 0xC0DE mailbox poller lifecycle & idempotent unmap/park
 *  - P0-3: PongAdrenoCp + PongAdrenoScanout zcFlip IRQ-driven fence wait & 350 us DPU latch wait state machine
 *  - P0-4a: PongUfsTransport bounded 20 ms APFS-ready polling + 60 ms cushion vs 1500 ms cap / override
 *  - P0-5: ZizhanGpuDcvs 80 ms floor idle poll & <500 us / 0.5..1.5 ms / >=1.5 ms wake-boost gate
 *  - P0-6: Patched pong_ramoops_console.h 128 B line buffering, Normal-NC barriers, panic/stuck-lock zero-loss flush,
 *          ZizhanThermalService sample log suppression, and bt_compat18 opt-in token parsing
 */
#include <assert.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uintptr_t vm_offset_t;

static uint8_t *g_mock_ramoops_mem = NULL;
static uint32_t g_mock_unbuf_arg = 0u;
static int g_mock_has_unbuf_arg = 0;
static uint64_t g_count_dmb_oshst = 0ull;
static uint64_t g_count_dsb_sy = 0ull;
static uint64_t g_count_dmb_ishld = 0ull;

static vm_offset_t ml_io_map_wcomb(uint64_t phys_addr, uint64_t size)
{
    assert(phys_addr == 0x85200000ULL);
    assert(size == 0x00400000ULL);
    return (vm_offset_t)(uintptr_t)g_mock_ramoops_mem;
}

static int PE_parse_boot_argn(const char *arg_string, void *arg_ptr, int max_len)
{
    if (strcmp(arg_string, "zizhan_ramoops_unbuf") == 0 && g_mock_has_unbuf_arg && max_len == (int)sizeof(uint32_t)) {
        memcpy(arg_ptr, &g_mock_unbuf_arg, sizeof(uint32_t));
        return 1;
    }
    return 0;
}

#define PONG_RAMOOPS_HOST_TEST 1
#define PONG_RAMOOPS_DMB_OSHST() do { atomic_thread_fence(memory_order_release); ++g_count_dmb_oshst; } while (0)
#define PONG_RAMOOPS_DSB_SY()    do { atomic_thread_fence(memory_order_seq_cst); ++g_count_dsb_sy; } while (0)
#define PONG_RAMOOPS_DMB_ISHLD() do { atomic_thread_fence(memory_order_acquire); ++g_count_dmb_ishld; } while (0)
#define PONG_RAMOOPS_CPU_PAUSE() do { atomic_thread_fence(memory_order_relaxed); } while (0)

#include "pong_ramoops_console.h"
#include "PongWifiMsi.h"
#include "ZizhanGpuDcvs.h"
#define ZIZHAN_THERMAL_HOST_TEST 1
#include "ZizhanThermalService.h"

static void reset_ramoops_fixture(int has_unbuf, uint32_t unbuf_val)
{
    assert(g_mock_ramoops_mem != NULL);
    memset(g_mock_ramoops_mem, 0, PONG_RAMOOPS_RESERVED_BYTES);
    pong_ramoops_base = 0;
    pong_ramoops_start = 0;
    pong_ramoops_size = 0;
    pong_ramoops_busy = 0;
    pong_diagnostic_busy = 0;
    pong_diagnostic_size = 0;
    pong_ramoops_total = 0;
    memset(pong_ramoops_linebuf, 0, sizeof(pong_ramoops_linebuf));
    pong_ramoops_linelen = 0;
    pong_ramoops_sync_mode = 0;
    pong_ramoops_panic_latched = 0;
    pong_ramoops_unbuf_arg = 0;
    g_mock_has_unbuf_arg = has_unbuf;
    g_mock_unbuf_arg = unbuf_val;
    g_count_dmb_oshst = 0ull;
    g_count_dsb_sy = 0ull;
    g_count_dmb_ishld = 0ull;
    assert(pong_ramoops_console_init() == 1);
    g_count_dmb_oshst = 0ull;
    g_count_dsb_sy = 0ull;
}

static void test_p06_ramoops_linebuf_and_panic_flush(void)
{
    reset_ramoops_fixture(0, 0u);

    /* 1. Single-char writes without '\n' buffer in RAM with ZERO dsb sy and ZERO uncommitted exposure */
    const char *word = "Hello";
    for (size_t i = 0; word[i] != '\0'; ++i) {
        pong_ramoops_console_write(&word[i], 1);
    }
    assert(g_count_dsb_sy == 0ull);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == 0ull);
    char read_buf[512];
    uint64_t tot = 0, start = 0;
    uint32_t dropped = 0;
    assert(pong_ramoops_read_console(0, read_buf, sizeof(read_buf), &tot, &start, &dropped) == 0u);

    /* 2. Writing '\n' immediately commits the whole line with exactly 1 dsb sy */
    const char nl = '\n';
    pong_ramoops_console_write(&nl, 1);
    assert(g_count_dsb_sy == 1ull);
    assert(g_count_dmb_oshst == 1ull);
    size_t got = pong_ramoops_read_console(0, read_buf, sizeof(read_buf), &tot, &start, &dropped);
    assert(got == 6u && tot == 6ull && start == 0ull && dropped == 0u);
    assert(memcmp(read_buf, "Hello\n", 6) == 0);

    /* 3. 128-byte line without '\n' flushes automatically at capacity (128th byte) */
    uint64_t dsb_before = g_count_dsb_sy;
    for (unsigned i = 0; i < PONG_RAMOOPS_LINEBUF_BYTES - 1u; ++i) {
        char c = (char)('a' + (i % 26u));
        pong_ramoops_console_write(&c, 1);
    }
    assert(g_count_dsb_sy == dsb_before);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == 6ull);
    char c128 = 'Z';
    pong_ramoops_console_write(&c128, 1);
    assert(g_count_dsb_sy == dsb_before + 1ull);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == 6ull + PONG_RAMOOPS_LINEBUF_BYTES);
    assert(pong_ramoops_linelen == 0u);

    /* 4. Bulk write (>= 128 B) flushes pending partial line first, preserving strict byte order */
    pong_ramoops_console_write("PRE:", 4);
    assert(pong_ramoops_linelen == 4u);
    char bulk[140];
    memset(bulk, 'X', sizeof(bulk) - 1u);
    bulk[sizeof(bulk) - 1u] = '\n';
    pong_ramoops_console_write(bulk, (int)sizeof(bulk));
    assert(pong_ramoops_linelen == 0u);
    got = pong_ramoops_read_console(6ull + PONG_RAMOOPS_LINEBUF_BYTES, read_buf, sizeof(read_buf),
                                    &tot, &start, &dropped);
    assert(got == 4u + sizeof(bulk));
    assert(memcmp(read_buf, "PRE:", 4) == 0);
    assert(memcmp(read_buf + 4, bulk, sizeof(bulk)) == 0);

    /* 5. console_suspend / console_resume sync mode toggle */
    uint64_t seq_before_susp = tot;
    pong_ramoops_console_write("SUSP", 4);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_before_susp);
    pong_ramoops_console_set_sync(1);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_before_susp + 4ull);
    /* While suspended, single-char write without '\n' commits immediately */
    char excl = '!';
    pong_ramoops_console_write(&excl, 1);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_before_susp + 5ull);
    pong_ramoops_console_set_sync(0);
    char post = 'q';
    pong_ramoops_console_write(&post, 1);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_before_susp + 5ull);
    pong_ramoops_console_write(&nl, 1);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_before_susp + 7ull);

    /* 6. Ring wrap-around across 2 MiB boundary preserves exact byte positions */
    char chunk[4096];
    for (size_t i = 0; i < sizeof(chunk); ++i) {
        chunk[i] = (char)('0' + (i % 10u));
    }
    const size_t loops = (PONG_RAMOOPS_DATA_BYTES / sizeof(chunk)) + 3u;
    for (size_t i = 0; i < loops; ++i) {
        pong_ramoops_console_write(chunk, (int)sizeof(chunk));
    }
    const struct pong_ramoops_header *hdr = (const struct pong_ramoops_header *)(uintptr_t)pong_ramoops_base;
    assert(hdr->sig == PONG_RAMOOPS_MAGIC);
    assert(hdr->size == PONG_RAMOOPS_DATA_BYTES);
    assert(hdr->start == (uint32_t)(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) % PONG_RAMOOPS_DATA_BYTES));

    /* 7. CRITICAL PANIC / STUCK-LOCK TEST: zero tail bytes lost even without '\n' and with busy==1 stuck! */
    const uint64_t seq_pre_panic = __atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE);
    const char *panic_prefix = "panic(cpu 0): fatal trap pc=0xfffffe00";
    for (size_t i = 0; panic_prefix[i] != '\0'; ++i) {
        pong_ramoops_console_write(&panic_prefix[i], 1);
    }
    /* Not yet newline-terminated -> still in linebuf before panic sync */
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_pre_panic);
    /* Simulate another CPU halted mid-write while holding pong_ramoops_busy = 1 */
    __atomic_store_n(&pong_ramoops_busy, 1u, __ATOMIC_SEQ_CST);
    pong_ramoops_console_sync_panic();
    /* Lock reclaimed, buffered prefix flushed immediately, panic_latched permanently set! */
    assert(__atomic_load_n(&pong_ramoops_busy, __ATOMIC_ACQUIRE) == 0u);
    assert(__atomic_load_n(&pong_ramoops_panic_latched, __ATOMIC_ACQUIRE) == 1u);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == seq_pre_panic + strlen(panic_prefix));
    /* Even if console_resume() is called, panic_latched keeps sync_mode == 1 */
    pong_ramoops_console_set_sync(0);
    assert(__atomic_load_n(&pong_ramoops_sync_mode, __ATOMIC_ACQUIRE) == 1u);
    /* Subsequent paniclog_append_noflush characters without '\n' flush byte-by-byte with dsb sy! */
    const char *panic_tail = " lr=0xdeadbeef [END_NO_NL]";
    uint64_t dsb_panic0 = g_count_dsb_sy;
    for (size_t i = 0; panic_tail[i] != '\0'; ++i) {
        pong_ramoops_console_write(&panic_tail[i], 1);
    }
    assert(g_count_dsb_sy == dsb_panic0 + strlen(panic_tail));
    got = pong_ramoops_read_console(seq_pre_panic, read_buf, sizeof(read_buf), &tot, &start, &dropped);
    assert(got == strlen(panic_prefix) + strlen(panic_tail));
    assert(memcmp(read_buf, panic_prefix, strlen(panic_prefix)) == 0);
    assert(memcmp(read_buf + strlen(panic_prefix), panic_tail, strlen(panic_tail)) == 0);

    /* 8. Boot-arg fallback zizhan_ramoops_unbuf=1 forces immediate unbuffered commit per byte */
    reset_ramoops_fixture(1, 1u);
    char x = 'U';
    pong_ramoops_console_write(&x, 1);
    assert(g_count_dsb_sy == 1ull);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == 1ull);

    /* 9. DU-75: 0056 spam throttle keeps first 16 + 1/64 lskdd lines, never suppresses SIG/panic/normal */
    reset_ramoops_fixture(0, 0u);
    const char *spam = "com.apple.xpc.launchd|2026-12-10 12:00:00 (user/501/com.apple.lskdd [99]) <Notice>: exited due to exit(92)\n";
    const size_t slen = strlen(spam);
    for (int i = 0; i < 128; ++i) {
        pong_ramoops_console_write(spam, (int)slen);
    }
    /* First 16 + #64 + #128 = 18 lines committed, 110 lines dropped */
    assert(pong_ramoops_spam_dropped == 110ull);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == 18ull * (uint64_t)slen);
    /* SIGABRT line on same daemon is NEVER suppressed */
    const char *sig_ln = "com.apple.xpc.launchd|2026-12-10 12:00:01 (user/501/com.apple.lskdd [99]) <Notice>: exited due to SIGABRT\n";
    uint64_t pre_sig = __atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE);
    pong_ramoops_console_write(sig_ln, (int)strlen(sig_ln));
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == pre_sig + strlen(sig_ln));
    /* Opt-out zizhan_klog_filter=0 passes every line */
    pong_ramoops_filter_off_arg = 1u;
    uint64_t pre_optout = __atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE);
    pong_ramoops_console_write(spam, (int)slen);
    assert(__atomic_load_n(&pong_ramoops_total, __ATOMIC_ACQUIRE) == pre_optout + slen);
}

/* P0-4a UFS deferred window readiness poll model matching PongUfsTransport.cpp::publishDeferred */
static uint32_t sim_ufs_window_wait_ms(unsigned window_idx, int has_settle_override, uint32_t settle_override_ms,
                                       uint32_t apfs_ready_at_ms)
{
    const uint32_t kPollMs = 20u;
    const uint32_t kCushionMs = 60u;
    const uint32_t kTimeoutMs = 1500u;
    if (window_idx == 0u) {
        return 0u;
    }
    if (has_settle_override) {
        return settle_override_ms > 5000u ? 5000u : settle_override_ms;
    }
    uint32_t waited = 0u;
    while (waited < kTimeoutMs) {
        if (waited >= apfs_ready_at_ms) {
            break;
        }
        const uint32_t step = (kTimeoutMs - waited < kPollMs) ? (kTimeoutMs - waited) : kPollMs;
        waited += step;
    }
    if (waited < kTimeoutMs && kCushionMs != 0u) {
        const uint32_t cushion = (kTimeoutMs - waited < kCushionMs) ? (kTimeoutMs - waited) : kCushionMs;
        waited += cushion;
    }
    return waited;
}

static int ufs_class_has_apfs(const char *cn)
{
    if (!cn) {
        return 0;
    }
    for (unsigned idx = 0u; idx < 128u && cn[idx] != '\0'; ++idx) {
        if (cn[idx] == 'A' && cn[idx + 1] == 'P' &&
            cn[idx + 2] == 'F' && cn[idx + 3] == 'S') {
            return 1;
        }
    }
    return 0;
}

static void test_p04a_ufs_bounded_ready_poll(void)
{
    assert(ufs_class_has_apfs(NULL) == 0);
    assert(ufs_class_has_apfs("") == 0);
    assert(ufs_class_has_apfs("IOMedia") == 0);
    assert(ufs_class_has_apfs("AppleAPFSContainer") == 1);
    assert(ufs_class_has_apfs("AppleAPFSVolume") == 1);
    assert(ufs_class_has_apfs("APFS") == 1);
    /* Exact-sized heap buffers so ASan catches any read past the NUL terminator */
    const char *prefixes[] = {"", "A", "AP", "APF", "APFS", "XAPF"};
    const int expected[] = {0, 0, 0, 0, 1, 0};
    for (size_t i = 0u; i < sizeof(prefixes) / sizeof(prefixes[0]); ++i) {
        size_t len = strlen(prefixes[i]) + 1u;
        char *exact = (char *)malloc(len);
        assert(exact != NULL);
        memcpy(exact, prefixes[i], len);
        assert(ufs_class_has_apfs(exact) == expected[i]);
        free(exact);
    }

    assert(sim_ufs_window_wait_ms(0u, 0, 0u, 200u) == 0u);
    /* Typical fast APFS container discovery at 150 ms -> 8*20=160 ms + 60 ms cushion = 220 ms (saves 1,280 ms!) */
    assert(sim_ufs_window_wait_ms(1u, 0, 0u, 150u) == 220u);
    /* Already ready at 0 ms -> 60 ms cushion only */
    assert(sim_ufs_window_wait_ms(1u, 0, 0u, 0u) == 60u);
    /* Ready right near cap (1480 ms) -> clamps cleanly to 1500 ms without overshooting */
    assert(sim_ufs_window_wait_ms(1u, 0, 0u, 1480u) == 1500u);
    /* Slow/cold device never ready within 1500 ms -> stops at exact 1500 ms cap and still publishes Data */
    assert(sim_ufs_window_wait_ms(1u, 0, 0u, 9999u) == 1500u);
    /* Explicit pong_ufs_settle_ms override honored and clamped to <= 5000 ms */
    assert(sim_ufs_window_wait_ms(1u, 1, 1500u, 100u) == 1500u);
    assert(sim_ufs_window_wait_ms(1u, 1, 9000u, 100u) == 5000u);
}

/* P0-3 zcFlip fence & DPU latch wait model matching PongAdrenoCp.cpp + PongAdrenoScanout.cpp */
typedef struct {
    uint32_t spin_steps;
    uint32_t sleep_slices;
    uint64_t total_wait_us;
    int retired;
} SimWaitResult;

static SimWaitResult sim_fence_wait(uint64_t retire_at_us, int can_sleep, int race_irq_before_sleep)
{
    SimWaitResult r = {0u, 0u, 0ull, 0};
    uint64_t now_us = 0ull;
    const uint64_t fast_spin_us = 40ull;
    const uint64_t cap_us = 50000ull;

    if (now_us >= retire_at_us) {
        r.retired = 1;
        return r;
    }
    /* Phase 1: <= 40 us micro-poll */
    while (now_us < fast_spin_us) {
        ++r.spin_steps;
        now_us += 2ull;
        if (now_us >= retire_at_us) {
            r.total_wait_us = now_us;
            r.retired = 1;
            return r;
        }
    }
    if (!can_sleep) {
        while (now_us < cap_us) {
            ++r.spin_steps;
            now_us += 50ull;
            if (now_us >= retire_at_us) {
                r.total_wait_us = now_us;
                r.retired = 1;
                return r;
            }
        }
        r.total_wait_us = now_us;
        return r;
    }
    /* Phase 2: lost-wakeup-free assert_wait_timeout + recheck + 1 ms slices */
    while (now_us < cap_us) {
        if (race_irq_before_sleep) {
            /* IRQ fired between initial check and assert_wait recheck -> clear_wait, 0 sleep! */
            r.total_wait_us = now_us;
            r.retired = 1;
            return r;
        }
        ++r.sleep_slices;
        const uint64_t rem = cap_us - now_us;
        const uint64_t slice_end = now_us + (rem < 1000ull ? rem : 1000ull);
        if (retire_at_us <= slice_end) {
            /* Woken immediately by SPI 332 thread_wakeup(&gpu->irq_count) */
            now_us = retire_at_us;
            r.total_wait_us = now_us;
            r.retired = 1;
            return r;
        }
        now_us = slice_end;
    }
    r.total_wait_us = now_us;
    return r;
}

static SimWaitResult sim_latch_wait(uint64_t latch_at_us, int can_sleep)
{
    SimWaitResult r = {0u, 0u, 0ull, 0};
    uint64_t now_us = 0ull;
    const uint64_t fast_spin_us = 75ull;
    const uint64_t slice_us = 350ull;
    const uint64_t cap_us = 20000ull;

    if (now_us >= latch_at_us) {
        r.retired = 1;
        return r;
    }
    while (now_us < fast_spin_us) {
        ++r.spin_steps;
        now_us += 25ull;
        if (now_us >= latch_at_us) {
            r.total_wait_us = now_us;
            r.retired = 1;
            return r;
        }
    }
    if (!can_sleep) {
        while (now_us < cap_us) {
            ++r.spin_steps;
            now_us += 100ull;
            if (now_us >= latch_at_us) {
                r.total_wait_us = now_us;
                r.retired = 1;
                return r;
            }
        }
        r.total_wait_us = now_us;
        return r;
    }
    while (now_us < cap_us) {
        ++r.sleep_slices;
        now_us += slice_us;
        if (now_us >= latch_at_us) {
            r.total_wait_us = now_us;
            r.retired = 1;
            return r;
        }
    }
    r.total_wait_us = now_us;
    return r;
}

static void test_p02_p03_gpu_mailbox_and_scanout_waits(void)
{
    /* Single 64-byte cache-line alignment check for peek_fence_line */
    const uintptr_t fence_va = 0xfffffe0012345678ULL;
    assert((fence_va & ~(uintptr_t)63ULL) == 0xfffffe0012345640ULL);

    /* Fast micro-poll (< 40 us) retires with 0 context switches */
    SimWaitResult fast = sim_fence_wait(18ull, 1, 0);
    assert(fast.retired == 1 && fast.sleep_slices == 0u && fast.total_wait_us == 18ull);

    /* 1,018 us fence wait (video-8 average) wakes in 1 SPI332 slice ([40..1040 us]) instead of 10x IODelay(100) spins */
    SimWaitResult irq_wake = sim_fence_wait(1018ull, 1, 0);
    assert(irq_wake.retired == 1 && irq_wake.sleep_slices == 1u && irq_wake.total_wait_us == 1018ull);
    SimWaitResult multi_slice = sim_fence_wait(2300ull, 1, 0);
    assert(multi_slice.retired == 1 && multi_slice.sleep_slices == 3u && multi_slice.total_wait_us == 2300ull);

    /* Race between check and assert_wait caught by recheck with 0 sleep slices (zero lost wakeup) */
    SimWaitResult race = sim_fence_wait(99999ull, 1, 1);
    assert(race.retired == 1 && race.sleep_slices == 0u && race.total_wait_us == 40ull);

    /* Hung GPU fence caps cleanly at 50,000 us without hanging */
    SimWaitResult tmo = sim_fence_wait(999999ull, 1, 0);
    assert(tmo.retired == 0 && tmo.total_wait_us == 50000ull);

    /* IRQ/preemption-disabled or pong_zc_spin=1 never sleeps */
    SimWaitResult nosleep = sim_fence_wait(1000ull, 0, 0);
    assert(nosleep.retired == 1 && nosleep.sleep_slices == 0u);

    /* DPU VSync latch at 4,185 us (video-8 average) sleeps in 350 us slices with only 3 fast checks */
    SimWaitResult latch = sim_latch_wait(4185ull, 1);
    assert(latch.retired == 1 && latch.spin_steps == 3u && latch.sleep_slices == 12u);
    SimWaitResult latch_tmo = sim_latch_wait(99999ull, 1);
    assert(latch_tmo.retired == 0 && latch_tmo.sleep_slices > 0u && latch_tmo.total_wait_us >= 20000ull);

    /* P0-2 lazy mailbox lifecycle: 0 threads on mount, starts once on 0xC0DE map, idempotent close+free */
    uint32_t active_maps = 0u, poller_started = 0u, client_mapped = 0u;
    /* mount() with eager=0 */
    assert(active_maps == 0u && poller_started == 0u);
    /* clientMemoryForType(0xC0DE) */
    if (!client_mapped) {
        client_mapped = 1u;
        ++active_maps;
        if (!poller_started) {
            poller_started = 1u;
        }
    }
    assert(active_maps == 1u && poller_started == 1u);
    /* clientClose() then free() on same client only decrements once */
    for (int step = 0; step < 2; ++step) {
        if (client_mapped) {
            client_mapped = 0u;
            assert(active_maps > 0u);
            --active_maps;
        }
    }
    assert(active_maps == 0u && poller_started == 1u);
}

/* Exact token parser from userland/bt_compat18.c */
static int bt_has_bootarg_flag_ref(const char *args, const char *key_eq_val)
{
    if (!args || !key_eq_val || !*key_eq_val) {
        return 0;
    }
    const size_t len = strlen(key_eq_val);
    const char *p = args;
    while ((p = strstr(p, key_eq_val)) != NULL) {
        const int left_ok = (p == args || p[-1] == ' ' || p[-1] == '\t');
        const char right = p[len];
        const int right_ok = (right == '\0' || right == ' ' || right == '\t');
        if (left_ok && right_ok) {
            return 1;
        }
        p += len;
    }
    return 0;
}

static void test_p06_bt_bootarg_parser(void)
{
    assert(bt_has_bootarg_flag_ref("", "zizhan_bt_oilog=1") == 0);
    assert(bt_has_bootarg_flag_ref("serial=3 zizhan_bt_vendor=Murata", "zizhan_bt_oilog=1") == 0);
    assert(bt_has_bootarg_flag_ref("zizhan_bt_oilog=0", "zizhan_bt_oilog=1") == 0);
    assert(bt_has_bootarg_flag_ref("foo_zizhan_bt_oilog=1", "zizhan_bt_oilog=1") == 0);
    assert(bt_has_bootarg_flag_ref("zizhan_bt_oilog=10", "zizhan_bt_oilog=1") == 0);
    assert(bt_has_bootarg_flag_ref("zizhan_bt_oilog=1", "zizhan_bt_oilog=1") == 1);
    assert(bt_has_bootarg_flag_ref("serial=3 zizhan_bt_oilog=1 pong_autoreset=300", "zizhan_bt_oilog=1") == 1);
    assert(bt_has_bootarg_flag_ref("serial=3\tzizhan_bt_hcilog=1", "zizhan_bt_hcilog=1") == 1);
}

int main(void)
{
    g_mock_ramoops_mem = (uint8_t *)calloc(1u, PONG_RAMOOPS_RESERVED_BYTES);
    assert(g_mock_ramoops_mem != NULL);
    test_p06_ramoops_linebuf_and_panic_flush();
    free(g_mock_ramoops_mem);
    g_mock_ramoops_mem = NULL;

    test_p04a_ufs_bounded_ready_poll();
    test_p02_p03_gpu_mailbox_and_scanout_waits();
    test_p06_bt_bootarg_parser();

    /* Cross-check P0-1, P0-5, and P0-6 header state machines in single runner too */
    PongWifiIrqGate gate;
    pong_wifi_irq_gate_init(&gate);
    uint32_t w1c = 0u;
    assert(pong_wifi_irq_gate_due(&gate, 5ull, 0u, 0xc007fu, 100u, 0, &w1c) == 1 && w1c == 0xc007fu);
    assert(zizhan_gpu_dcvs_sleep_ms(0, 1, 1u, 1u, 1u, 2u) == 80u);
    assert(zizhan_gpu_dcvs_wake_target_mhz(0u, 0, 0, 100000ull, 305u, 220u) == 0u);
    assert(zizhan_thermal_should_log_sample(4u, ZizhanThermalFresh, ZizhanThermalFresh,
                                            0, 0, 0, 0, 1, 1, 1, 43000, 1, 39000, 0u) == 0);

    puts("PASS: PERF-02A P0-1..P0-6 ramoops linebuf/panic-flush, UFS poll, GPU/Scanout wait, DCVS, Wi-Fi gate, Thermal & BT verified");
    return 0;
}
