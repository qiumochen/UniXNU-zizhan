#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""UAT-21 offline ASan/UBSan + TSan 100,000-op concurrency stress test for ZizhanSharedEventPlan.h."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
INC = ROOT / "drivers" / "PongAdreno"

HARNESS_C = r"""
#include <assert.h>
#include <inttypes.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ZizhanSharedEventPlan.h"

#define WAITER_THREADS      2u
#define WAITER_ITERS        30000u
#define TOTAL_COOKIES       (WAITER_THREADS * WAITER_ITERS)
#define SIGNAL_ITERS        40000u
#define LIFECYCLE_ITERS     20000u

enum {
    COOKIE_UNUSED = 0,
    COOKIE_EXPECTED_FIRED = 1,
    COOKIE_CANCELED = 2,
    COOKIE_SKIPPED_FULL = 3,
};

typedef struct {
    ZizhanSharedEventTable tbl;
    pthread_mutex_t mtx;
    pthread_cond_t cv;
    uint32_t main_eid;
    uint64_t cur_value;
    uint64_t rollback_rejected;
    uint64_t signals_done;
    uint64_t waiters_registered;
    uint64_t waiters_fired_imm;
    uint64_t waiters_canceled;
    uint64_t lifecycle_ops;
    uint32_t waiters_finished;
    int signaler_finished;
    _Atomic uint32_t fire_count[TOTAL_COOKIES];
    _Atomic uint32_t cookie_state[TOTAL_COOKIES];
} SharedCtx;

static void check_table_empty_and_clean(const ZizhanSharedEventTable *t)
{
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_EVENTS; ++i) {
        assert(t->events[i].in_use == 0u);
        assert(t->events[i].event_id == 0u);
        assert(t->events[i].ref_count == 0u);
        assert(t->events[i].signaled_value == 0ull);
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_LISTENERS; ++i) {
        assert(t->listeners[i].in_use == 0u);
        assert(t->listeners[i].client_id == 0u);
        assert(t->listeners[i].wake_port == 0ull);
    }
    for (uint32_t i = 0u; i < ZIZHAN_SE_MAX_PENDING_NOTIF; ++i) {
        assert(t->waiters[i].in_use == 0u);
        assert(t->waiters[i].event_id == 0u);
        assert(t->waiters[i].block_cookie == 0ull);
    }
}

static void test_boundaries_and_edge_cases(void)
{
    ZizhanSharedEventTable t;
    zizhan_se_table_init(NULL);
    zizhan_se_table_init(&t);

    uint32_t eid = 0u, li = 0u, n = 0u, canceled = 0u;
    uint64_t tid = 0ull, val = 0ull;
    int fired = 0;

    /* Null pointer & invalid arg checks across entire API */
    assert(zizhan_se_find_event(NULL, 1u) == NULL);
    assert(zizhan_se_find_event(&t, 0u) == NULL);
    assert(zizhan_se_create(NULL, 0u, &eid, &tid) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_create(&t, 0u, NULL, &tid) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_create(&t, 0u, &eid, NULL) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_retain(NULL, 1u) == ZIZHAN_SE_ERR_NOT_FOUND);
    assert(zizhan_se_release(NULL, 1u) == ZIZHAN_SE_ERR_NOT_FOUND);
    assert(zizhan_se_add_listener(NULL, 1u, 1ull, NULL, &li) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_add_listener(&t, 0u, 1ull, NULL, &li) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_add_listener(&t, 1u, 0ull, NULL, &li) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_add_listener(&t, 1u, 1ull, NULL, NULL) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_remove_listener(NULL, 1u, 0ull) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_remove_listener(&t, 0u, 0ull) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_cancel_waiter(NULL, 1u, 0u, 1ull, &canceled) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_cancel_waiter(&t, 0u, 0u, 1ull, &canceled) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_cancel_waiter(&t, 1u, ZIZHAN_SE_MAX_LISTENERS, 1ull, &canceled) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_notify_at(NULL, 1u, 0u, 1ull, 1ull, NULL, &fired) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_notify_at(&t, 1u, 0u, 1ull, 1ull, NULL, NULL) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_signal(NULL, 1u, 1ull, NULL, 0u, &n) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_signal(&t, 1u, 1ull, NULL, 0u, NULL) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_signal(&t, 1u, 1ull, NULL, 4u, &n) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_query_value(NULL, 1u, &val) == ZIZHAN_SE_ERR_ARG);
    assert(zizhan_se_query_value(&t, 1u, NULL) == ZIZHAN_SE_ERR_ARG);

    /* Event ID 32-bit wraparound collision guard + trace_id 64-bit wraparound guard */
    assert(zizhan_se_create(&t, 0u, &eid, &tid) == ZIZHAN_SE_OK);
    assert(eid == 1u);
    t.next_event_id = UINT32_MAX;
    t.next_trace_id = UINT64_MAX;
    uint32_t eid2 = 0u, eid3 = 0u;
    uint64_t tid2 = 0ull, tid3 = 0ull;
    assert(zizhan_se_create(&t, 0u, &eid2, &tid2) == ZIZHAN_SE_OK);
    assert(eid2 == UINT32_MAX && tid2 == UINT64_MAX);
    assert(zizhan_se_create(&t, 0u, &eid3, &tid3) == ZIZHAN_SE_OK);
    /* Must skip 0u AND active eid==1u, landing on 2u; trace_id skips 0ull -> 1ull */
    assert(eid3 == 2u && tid3 == 1ull);

    /* ref_count UINT32_MAX overflow guard */
    ZizhanSharedEventSlot *s1 = zizhan_se_find_event(&t, eid);
    assert(s1 != NULL);
    s1->ref_count = UINT32_MAX;
    assert(zizhan_se_retain(&t, eid) == ZIZHAN_SE_ERR_FULL);
    assert(s1->ref_count == UINT32_MAX);
    s1->ref_count = 1u;

    /* Listener async_ref refresh + batched delivery drain + single-waiter timeout cancel */
    const uint64_t ref_a[3] = { 10ull, 20ull, 30ull };
    const uint64_t ref_b[3] = { 11ull, 22ull, 33ull };
    assert(zizhan_se_add_listener(&t, 42u, 0x9001ull, ref_a, &li) == ZIZHAN_SE_OK);
    assert(t.listeners[li].async_ref[0] == 10ull);
    uint32_t li_same = 99u;
    assert(zizhan_se_add_listener(&t, 42u, 0x9001ull, ref_b, &li_same) == ZIZHAN_SE_OK);
    assert(li_same == li && t.listeners[li].async_ref[0] == 11ull && t.listeners[li].async_ref[2] == 33ull);

    for (uint64_t k = 1ull; k <= 6ull; ++k) {
        assert(zizhan_se_notify_at(&t, eid, li, 10ull, 100ull + k, NULL, &fired) == ZIZHAN_SE_OK);
        assert(fired == 0);
    }
    /* Cancel cookie 103 (timeout cancel) and verify double-cancel returns 0 */
    assert(zizhan_se_cancel_waiter(&t, eid, li, 103ull, &canceled) == ZIZHAN_SE_OK && canceled == 1u);
    assert(zizhan_se_cancel_waiter(&t, eid, li, 103ull, &canceled) == ZIZHAN_SE_OK && canceled == 0u);

    /* Drain remaining 5 waiters with small max_deliveries=2 batch buffer */
    uint32_t seen_mask = 0u;
    uint32_t total_deliv = 0u;
    for (int pass = 0; pass < 4; ++pass) {
        ZizhanSharedEventDelivery batch[2];
        assert(zizhan_se_signal(&t, eid, 10ull, batch, 2u, &n) == ZIZHAN_SE_OK);
        for (uint32_t j = 0u; j < n; ++j) {
            const uint64_t c = batch[j].block_cookie;
            assert(c >= 101ull && c <= 106ull && c != 103ull);
            const uint32_t bit = 1u << (unsigned)(c - 101ull);
            assert((seen_mask & bit) == 0u);
            seen_mask |= bit;
            ++total_deliv;
        }
    }
    assert(total_deliv == 5u);
    assert(seen_mask == ((1u << 0) | (1u << 1) | (1u << 3) | (1u << 4) | (1u << 5)));

    /* Teardown and verify 0 slot leaks */
    assert(zizhan_se_remove_listener(&t, 42u, 0x9001ull) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&t, eid) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&t, eid2) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&t, eid3) == ZIZHAN_SE_OK);
    check_table_empty_and_clean(&t);
}

static void drain_deliveries_locked(SharedCtx *ctx, uint64_t target_val)
{
    ZizhanSharedEventDelivery deliv[8];
    for (;;) {
        uint32_t n = 0u;
        int rc = zizhan_se_signal(&ctx->tbl, ctx->main_eid, target_val, deliv, 8u, &n);
        assert(rc == ZIZHAN_SE_OK);
        for (uint32_t i = 0u; i < n; ++i) {
            const uint64_t cookie = deliv[i].block_cookie;
            assert(cookie < TOTAL_COOKIES);
            assert(deliv[i].event_id == ctx->main_eid);
            assert(deliv[i].reached_value >= target_val);
            atomic_fetch_add_explicit(&ctx->fire_count[cookie], 1u, memory_order_acq_rel);
        }
        if (n < 8u) {
            break;
        }
    }
}

static void *signaler_thread(void *arg)
{
    SharedCtx *ctx = (SharedCtx *)arg;
    uint64_t rng = 0x9e3779b97f4a7c15ull;

    for (uint32_t i = 0u; ; ++i) {
        rng ^= rng >> 12;
        rng ^= rng << 25;
        rng ^= rng >> 27;
        const uint64_t step = 1ull + (rng & 3ull);

        pthread_mutex_lock(&ctx->mtx);
        if (i >= SIGNAL_ITERS && ctx->waiters_finished >= WAITER_THREADS) {
            ctx->signaler_finished = 1;
            pthread_cond_broadcast(&ctx->cv);
            pthread_mutex_unlock(&ctx->mtx);
            break;
        }
        /* Periodic rollback attempt must be rejected cleanly */
        if ((i & 31u) == 15u && ctx->cur_value > 0ull) {
            uint32_t n = 0u;
            ZizhanSharedEventDelivery dummy[2];
            int rrc = zizhan_se_signal(&ctx->tbl, ctx->main_eid, ctx->cur_value - 1ull, dummy, 2u, &n);
            assert(rrc == ZIZHAN_SE_ERR_ROLLBACK && n == 0u);
            ++ctx->rollback_rejected;
        }
        ctx->cur_value += step;
        drain_deliveries_locked(ctx, ctx->cur_value);
        ++ctx->signals_done;
        if ((i & 3u) == 0u) {
            pthread_cond_broadcast(&ctx->cv);
        }
        pthread_mutex_unlock(&ctx->mtx);
        if ((i & 15u) == 0u) {
            sched_yield();
        }
    }
    return NULL;
}

typedef struct {
    SharedCtx *ctx;
    uint32_t wid;
} WaiterArg;

static void *waiter_thread(void *arg)
{
    WaiterArg *wa = (WaiterArg *)arg;
    SharedCtx *ctx = wa->ctx;
    const uint32_t wid = wa->wid;
    const uint32_t client_id = 500u + wid;
    uint64_t port = 0x10000ull + ((uint64_t)wid << 16);
    uint32_t li = 0u;
    uint64_t rng = 0x243f6a8885a308d3ull ^ ((uint64_t)(wid + 1u) * 0x13198a2e03707344ull);

    pthread_mutex_lock(&ctx->mtx);
    assert(zizhan_se_add_listener(&ctx->tbl, client_id, port, NULL, &li) == ZIZHAN_SE_OK);
    pthread_mutex_unlock(&ctx->mtx);

    for (uint32_t iter = 0u; iter < WAITER_ITERS; ++iter) {
        rng ^= rng >> 12;
        rng ^= rng << 25;
        rng ^= rng >> 27;
        const uint64_t cookie = (uint64_t)wid * WAITER_ITERS + iter;
        const uint64_t delta = rng % 6u; /* 0..5: mixes immediate fire and pending wait */
        const int want_timeout_cancel = ((rng >> 8) % 100u) < 35u;

        pthread_mutex_lock(&ctx->mtx);
        uint64_t cur = 0ull;
        uint64_t target = 0ull;
        ZizhanSharedEventDelivery imm;
        int fired = 0;
        int rc = ZIZHAN_SE_ERR_FULL;
        for (unsigned retry = 0u; retry < 16u; ++retry) {
            assert(zizhan_se_query_value(&ctx->tbl, ctx->main_eid, &cur) == ZIZHAN_SE_OK);
            target = (delta > UINT64_MAX - cur) ? UINT64_MAX : (cur + delta);
            rc = zizhan_se_notify_at(&ctx->tbl, ctx->main_eid, li, target, cookie, &imm, &fired);
            if (rc != ZIZHAN_SE_ERR_FULL || ctx->signaler_finished) {
                break;
            }
            pthread_cond_wait(&ctx->cv, &ctx->mtx);
        }
        if (rc == ZIZHAN_SE_ERR_FULL) {
            atomic_store_explicit(&ctx->cookie_state[cookie], COOKIE_SKIPPED_FULL, memory_order_release);
            pthread_mutex_unlock(&ctx->mtx);
            continue;
        }
        assert(rc == ZIZHAN_SE_OK);
        ++ctx->waiters_registered;

        if (fired) {
            assert(imm.event_id == ctx->main_eid && imm.block_cookie == cookie && imm.reached_value >= target);
            atomic_fetch_add_explicit(&ctx->fire_count[cookie], 1u, memory_order_acq_rel);
            atomic_store_explicit(&ctx->cookie_state[cookie], COOKIE_EXPECTED_FIRED, memory_order_release);
            ++ctx->waiters_fired_imm;
            pthread_mutex_unlock(&ctx->mtx);
            continue;
        }
        pthread_mutex_unlock(&ctx->mtx);

        if (want_timeout_cancel) {
            /* Race cancel against concurrent signaler thread */
            pthread_mutex_lock(&ctx->mtx);
            uint32_t canceled = 0u;
            assert(zizhan_se_cancel_waiter(&ctx->tbl, ctx->main_eid, li, cookie, &canceled) == ZIZHAN_SE_OK);
            if (canceled == 1u) {
                atomic_store_explicit(&ctx->cookie_state[cookie], COOKIE_CANCELED, memory_order_release);
                ++ctx->waiters_canceled;
            } else {
                /* Signaler already fired and cleared this waiter before timeout cancel arrived */
                atomic_store_explicit(&ctx->cookie_state[cookie], COOKIE_EXPECTED_FIRED, memory_order_release);
            }
            pthread_mutex_unlock(&ctx->mtx);
        } else {
            atomic_store_explicit(&ctx->cookie_state[cookie], COOKIE_EXPECTED_FIRED, memory_order_release);
            /* Periodically block on condition variable to simulate trapWaitSharedEvent */
            if ((iter & 63u) == 0u) {
                pthread_mutex_lock(&ctx->mtx);
                while (!ctx->signaler_finished && ctx->cur_value < target) {
                    pthread_cond_wait(&ctx->cv, &ctx->mtx);
                }
                pthread_mutex_unlock(&ctx->mtx);
            }
        }
    }

    pthread_mutex_lock(&ctx->mtx);
    ++ctx->waiters_finished;
    pthread_mutex_unlock(&ctx->mtx);
    return NULL;
}

static void *lifecycle_thread(void *arg)
{
    SharedCtx *ctx = (SharedCtx *)arg;
    const uint32_t cid = 900u;

    for (uint32_t i = 0u; i < LIFECYCLE_ITERS; ++i) {
        uint32_t eid = 0u, li = 0u, n = 0u, canceled = 0u;
        uint64_t tid = 0ull;
        const uint64_t port = 0x80000ull + (i & 31u);
        const uint32_t opts = (i & 3u) == 0u ? ZIZHAN_SE_OPT_ALLOW_ROLLBACK : 0u;

        pthread_mutex_lock(&ctx->mtx);
        if (zizhan_se_create(&ctx->tbl, opts, &eid, &tid) == ZIZHAN_SE_OK) {
            assert(zizhan_se_retain(&ctx->tbl, eid) == ZIZHAN_SE_OK);
            if (zizhan_se_add_listener(&ctx->tbl, cid, port, NULL, &li) == ZIZHAN_SE_OK) {
                int fired = 0;
                ZizhanSharedEventDelivery imm;
                const uint64_t cookie = 0xf0000000ull + i;
                int nrc = zizhan_se_notify_at(&ctx->tbl, eid, li, 5ull, cookie, &imm, &fired);
                if (nrc == ZIZHAN_SE_OK && !fired) {
                    if ((i & 1u) == 0u) {
                        assert(zizhan_se_cancel_waiter(&ctx->tbl, eid, li, cookie, &canceled) == ZIZHAN_SE_OK);
                        assert(canceled == 1u);
                    } else {
                        ZizhanSharedEventDelivery deliv[2];
                        assert(zizhan_se_signal(&ctx->tbl, eid, 5ull, deliv, 2u, &n) == ZIZHAN_SE_OK);
                        assert(n == 1u && deliv[0].block_cookie == cookie);
                        if (opts & ZIZHAN_SE_OPT_ALLOW_ROLLBACK) {
                            assert(zizhan_se_signal(&ctx->tbl, eid, 1ull, deliv, 2u, &n) == ZIZHAN_SE_OK);
                        } else {
                            assert(zizhan_se_signal(&ctx->tbl, eid, 1ull, deliv, 2u, &n) == ZIZHAN_SE_ERR_ROLLBACK);
                        }
                    }
                }
                assert(zizhan_se_remove_listener(&ctx->tbl, cid, port) == ZIZHAN_SE_OK);
            }
            assert(zizhan_se_release(&ctx->tbl, eid) == ZIZHAN_SE_OK);
            assert(zizhan_se_release(&ctx->tbl, eid) == ZIZHAN_SE_OK);
            ++ctx->lifecycle_ops;
        }
        pthread_mutex_unlock(&ctx->mtx);
    }
    return NULL;
}

int main(void)
{
    test_boundaries_and_edge_cases();

    SharedCtx *ctx = (SharedCtx *)calloc(1u, sizeof(SharedCtx));
    assert(ctx != NULL);
    zizhan_se_table_init(&ctx->tbl);
    assert(pthread_mutex_init(&ctx->mtx, NULL) == 0);
    assert(pthread_cond_init(&ctx->cv, NULL) == 0);

    uint64_t tid = 0ull;
    assert(zizhan_se_create(&ctx->tbl, 0u, &ctx->main_eid, &tid) == ZIZHAN_SE_OK);

    /* Launch strictly 4 worker threads (1 signaler + 2 waiters/cancelers + 1 lifecycle) */
    pthread_t th_sig, th_w0, th_w1, th_life;
    WaiterArg wa0 = { ctx, 0u };
    WaiterArg wa1 = { ctx, 1u };

    assert(pthread_create(&th_sig, NULL, signaler_thread, ctx) == 0);
    assert(pthread_create(&th_w0, NULL, waiter_thread, &wa0) == 0);
    assert(pthread_create(&th_w1, NULL, waiter_thread, &wa1) == 0);
    assert(pthread_create(&th_life, NULL, lifecycle_thread, ctx) == 0);

    assert(pthread_join(th_w0, NULL) == 0);
    assert(pthread_join(th_w1, NULL) == 0);
    assert(pthread_join(th_sig, NULL) == 0);
    assert(pthread_join(th_life, NULL) == 0);

    /* Final drain up to UINT64_MAX so every non-canceled pending waiter MUST fire exactly once */
    pthread_mutex_lock(&ctx->mtx);
    drain_deliveries_locked(ctx, UINT64_MAX);
    assert(zizhan_se_remove_listener(&ctx->tbl, 500u, 0ull) == ZIZHAN_SE_OK);
    assert(zizhan_se_remove_listener(&ctx->tbl, 501u, 0ull) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&ctx->tbl, ctx->main_eid) == ZIZHAN_SE_OK);
    check_table_empty_and_clean(&ctx->tbl);
    pthread_mutex_unlock(&ctx->mtx);

    /* Audit all 50,000 waiter cookies: 0 lost wakeups, 0 double fires, 0 post-cancel fires */
    uint64_t expected_fired = 0ull, canceled_ok = 0ull, skipped_full = 0ull;
    uint64_t lost_wakeups = 0ull, double_fires = 0ull, post_cancel_fires = 0ull;
    for (uint32_t c = 0u; c < TOTAL_COOKIES; ++c) {
        const uint32_t st = atomic_load_explicit(&ctx->cookie_state[c], memory_order_acquire);
        const uint32_t fc = atomic_load_explicit(&ctx->fire_count[c], memory_order_acquire);
        if (st == COOKIE_EXPECTED_FIRED) {
            ++expected_fired;
            if (fc == 0u) {
                ++lost_wakeups;
            } else if (fc > 1u) {
                ++double_fires;
            }
        } else if (st == COOKIE_CANCELED) {
            ++canceled_ok;
            if (fc != 0u) {
                ++post_cancel_fires;
            }
        } else if (st == COOKIE_SKIPPED_FULL) {
            ++skipped_full;
            assert(fc == 0u);
        } else {
            assert(0 && "unassigned cookie state");
        }
    }

    assert(lost_wakeups == 0ull);
    assert(double_fires == 0ull);
    assert(post_cancel_fires == 0ull);
    const uint64_t total_ops = ctx->signals_done + ctx->waiters_registered + ctx->lifecycle_ops;
    assert(total_ops >= 100000ull);

    printf("PASS zizhan-shared-event-tsan: total_ops=%" PRIu64 " signals=%" PRIu64
           " rollbacks_rejected=%" PRIu64 " waiters_fired=%" PRIu64 " (imm=%" PRIu64
           ") canceled=%" PRIu64 " skipped_full=%" PRIu64 " lifecycle=%" PRIu64
           " lost=%" PRIu64 " double=%" PRIu64 " leaks=0\n",
           total_ops, ctx->signals_done, ctx->rollback_rejected, expected_fired,
           ctx->waiters_fired_imm, canceled_ok, skipped_full, ctx->lifecycle_ops,
           lost_wakeups, double_fires);

    pthread_cond_destroy(&ctx->cv);
    pthread_mutex_destroy(&ctx->mtx);
    free(ctx);
    return 0;
}
"""


def run_mode(cc: str, mode: str, san_flags: list[str]) -> str:
    with tempfile.TemporaryDirectory(prefix=f"zizhan-se-{mode}-") as td:
        tmp = Path(td)
        src = tmp / "harness.c"
        exe = tmp / f"zizhan-shared-event-{mode}"
        src.write_text(HARNESS_C, encoding="utf-8")
        cmd = [
            cc,
            "-std=c11",
            "-O2",
            "-g",
            "-pthread",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fno-omit-frame-pointer",
            *san_flags,
            f"-I{INC}",
            str(src),
            "-o",
            str(exe),
        ]
        subprocess.run(cmd, check=True, timeout=30)
        run_cmd = [str(exe)]
        if mode == "tsan":
            import platform, shutil
            sa = shutil.which("setarch")
            if sa and os.uname().sysname == "Linux":
                run_cmd = [sa, platform.machine(), "-R", str(exe)]
        out = subprocess.check_output(run_cmd, text=True, timeout=60).strip()
        if not out.startswith("PASS zizhan-shared-event-tsan:"):
            raise SystemExit(f"[{mode}] unexpected output: {out!r}")
        return out


def main() -> int:
    cc = os.environ.get("CC", "clang")
    out_asan = run_mode(cc, "asan-ubsan", ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"])
    print(f"[ASan+UBSan] {out_asan}")
    out_tsan = run_mode(cc, "tsan", ["-fsanitize=thread"])
    print(f"[TSan]       {out_tsan}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
