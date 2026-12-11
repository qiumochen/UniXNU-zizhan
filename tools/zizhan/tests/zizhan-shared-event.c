/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan test for ZizhanSharedEventPlan.h cross-process IOSurfaceSharedEvent core. */
#include <assert.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>

#include "ZizhanSharedEventPlan.h"

static void test_cross_process_signal_and_rollback(void) {
    ZizhanSharedEventTable tbl;
    zizhan_se_table_init(&tbl);

    uint32_t eid = 0u;
    uint64_t tid = 0ull;
    assert(zizhan_se_create(&tbl, 0u, &eid, &tid) == ZIZHAN_SE_OK);
    assert(eid == 1u && tid == 0x1000ull);

    /* Process B imports event via Mach port (ref_count = 2) and registers a listener */
    assert(zizhan_se_retain(&tbl, eid) == ZIZHAN_SE_OK);
    const uint64_t aref_b[3] = { 0x1111ull, 0x2222ull, 0x3333ull };
    uint32_t li_b = 99u;
    assert(zizhan_se_add_listener(&tbl, 200u, 0xfeedfaceull, aref_b, &li_b) == ZIZHAN_SE_OK);

    /* Process B asks for notifications at values 3 and 7 */
    ZizhanSharedEventDelivery imm;
    int fired = 0;
    assert(zizhan_se_notify_at(&tbl, eid, li_b, 3ull, 0xaaa1ull, &imm, &fired) == ZIZHAN_SE_OK);
    assert(fired == 0);
    assert(zizhan_se_notify_at(&tbl, eid, li_b, 7ull, 0xaaa2ull, &imm, &fired) == ZIZHAN_SE_OK);
    assert(fired == 0);

    /* Process A signals value=5 -> fires waiter(3) only, leaves waiter(7) pending */
    ZizhanSharedEventDelivery deliv[4];
    uint32_t n = 0u;
    assert(zizhan_se_signal(&tbl, eid, 5ull, deliv, 4u, &n) == ZIZHAN_SE_OK);
    assert(n == 1u);
    assert(deliv[0].event_id == eid && deliv[0].client_id == 200u &&
           deliv[0].wake_port == 0xfeedfaceull && deliv[0].reached_value == 5ull &&
           deliv[0].block_cookie == 0xaaa1ull);

    /* Monotonic guard rejects rollback to 4 when ZIZHAN_SE_OPT_ALLOW_ROLLBACK is unset */
    assert(zizhan_se_signal(&tbl, eid, 4ull, deliv, 4u, &n) == ZIZHAN_SE_ERR_ROLLBACK);
    uint64_t cur = 0ull;
    assert(zizhan_se_query_value(&tbl, eid, &cur) == ZIZHAN_SE_OK && cur == 5ull);

    /* Notify at already-reached value 5 fires immediately */
    assert(zizhan_se_notify_at(&tbl, eid, li_b, 5ull, 0xbbb1ull, &imm, &fired) == ZIZHAN_SE_OK);
    assert(fired == 1 && imm.reached_value == 5ull && imm.block_cookie == 0xbbb1ull);

    /* Process A signals 7 -> fires remaining waiter(7) */
    assert(zizhan_se_signal(&tbl, eid, 7ull, deliv, 4u, &n) == ZIZHAN_SE_OK);
    assert(n == 1u && deliv[0].block_cookie == 0xaaa2ull && deliv[0].reached_value == 7ull);

    /* Process A releases; event stays alive while Process B holds its reference */
    assert(zizhan_se_release(&tbl, eid) == ZIZHAN_SE_OK);
    assert(zizhan_se_query_value(&tbl, eid, &cur) == ZIZHAN_SE_OK && cur == 7ull);

    /* Process B closes listener and releases -> event freed */
    assert(zizhan_se_remove_listener(&tbl, 200u, 0xfeedfaceull) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&tbl, eid) == ZIZHAN_SE_OK);
    assert(zizhan_se_query_value(&tbl, eid, &cur) == ZIZHAN_SE_ERR_NOT_FOUND);
}

static void test_rollback_option_and_client_cleanup(void) {
    ZizhanSharedEventTable tbl;
    zizhan_se_table_init(&tbl);

    uint32_t eid = 0u;
    uint64_t tid = 0ull;
    assert(zizhan_se_create(&tbl, ZIZHAN_SE_OPT_ALLOW_ROLLBACK, &eid, &tid) == ZIZHAN_SE_OK);

    uint32_t n = 0u;
    assert(zizhan_se_signal(&tbl, eid, 10ull, NULL, 0u, &n) == ZIZHAN_SE_OK);
    assert(zizhan_se_signal(&tbl, eid, 2ull, NULL, 0u, &n) == ZIZHAN_SE_OK);
    uint64_t cur = 0ull;
    assert(zizhan_se_query_value(&tbl, eid, &cur) == ZIZHAN_SE_OK && cur == 2ull);

    /* Client disconnect removes listener and cancels pending waiters without crashing */
    uint32_t li = 0u;
    assert(zizhan_se_add_listener(&tbl, 300u, 0xcafeull, NULL, &li) == ZIZHAN_SE_OK);
    int fired = 0;
    assert(zizhan_se_notify_at(&tbl, eid, li, 99ull, 0x1234ull, NULL, &fired) == ZIZHAN_SE_OK);
    assert(fired == 0);
    assert(zizhan_se_remove_listener(&tbl, 300u, 0ull) == ZIZHAN_SE_OK);
    ZizhanSharedEventDelivery deliv[2];
    assert(zizhan_se_signal(&tbl, eid, 100ull, deliv, 2u, &n) == ZIZHAN_SE_OK);
    assert(n == 0u);
    assert(zizhan_se_release(&tbl, eid) == ZIZHAN_SE_OK);
}

typedef struct {
    ZizhanSharedEventTable *tbl;
    pthread_mutex_t *mtx;
    uint32_t worker_id;
    uint32_t delivered;
} SharedEventWorkerCtx;

static void *du299_worker(void *arg) {
    SharedEventWorkerCtx *ctx = (SharedEventWorkerCtx *)arg;
    for (uint32_t iter = 0u; iter < 64u; ++iter) {
        uint32_t eid = 0u;
        uint64_t tid = 0ull;
        uint32_t li = 0u;
        const uint32_t cid = 1000u + ctx->worker_id * 100u + (iter & 7u);
        const uint64_t port = 0x50000ull + ((uint64_t)ctx->worker_id << 12) + iter;

        pthread_mutex_lock(ctx->mtx);
        int rc = zizhan_se_create(ctx->tbl, 0u, &eid, &tid);
        if (rc == ZIZHAN_SE_OK) {
            assert(zizhan_se_retain(ctx->tbl, eid) == ZIZHAN_SE_OK);
            int lrc = zizhan_se_add_listener(ctx->tbl, cid, port, NULL, &li);
            if (lrc == ZIZHAN_SE_OK) {
                ZizhanSharedEventDelivery imm;
                int fired = 0;
                int nrc = zizhan_se_notify_at(ctx->tbl, eid, li, (uint64_t)(iter + 1u), port, &imm, &fired);
                if (nrc == ZIZHAN_SE_OK) {
                    ZizhanSharedEventDelivery deliv[4];
                    uint32_t n = 0u;
                    assert(zizhan_se_signal(ctx->tbl, eid, (uint64_t)(iter + 1u), deliv, 4u, &n) == ZIZHAN_SE_OK);
                    ctx->delivered += n;
                }
                assert(zizhan_se_remove_listener(ctx->tbl, cid, port) == ZIZHAN_SE_OK);
            }
            assert(zizhan_se_release(ctx->tbl, eid) == ZIZHAN_SE_OK);
            assert(zizhan_se_release(ctx->tbl, eid) == ZIZHAN_SE_OK);
        }
        pthread_mutex_unlock(ctx->mtx);
    }
    return NULL;
}

static void test_du299_8thread_concurrent_and_u64max_boundary(void) {
    ZizhanSharedEventTable tbl;
    zizhan_se_table_init(&tbl);
    pthread_mutex_t mtx = PTHREAD_MUTEX_INITIALIZER;

    /* 1. UINT64_MAX - 1 -> UINT64_MAX boundary & rollback guard */
    uint32_t eid = 0u;
    uint64_t tid = 0ull;
    assert(zizhan_se_create(&tbl, 0u, &eid, &tid) == ZIZHAN_SE_OK);
    uint32_t li = 0u;
    assert(zizhan_se_add_listener(&tbl, 901u, 0xbeefull, NULL, &li) == ZIZHAN_SE_OK);
    ZizhanSharedEventDelivery imm;
    int fired = 0;
    assert(zizhan_se_notify_at(&tbl, eid, li, UINT64_MAX, 0x7777ull, &imm, &fired) == ZIZHAN_SE_OK);
    assert(fired == 0);
    ZizhanSharedEventDelivery deliv[4];
    uint32_t n = 0u;
    assert(zizhan_se_signal(&tbl, eid, UINT64_MAX - 1ull, deliv, 4u, &n) == ZIZHAN_SE_OK);
    assert(n == 0u);
    assert(zizhan_se_signal(&tbl, eid, UINT64_MAX, deliv, 4u, &n) == ZIZHAN_SE_OK);
    assert(n == 1u && deliv[0].reached_value == UINT64_MAX && deliv[0].block_cookie == 0x7777ull);
    /* Rollback from UINT64_MAX -> UINT64_MAX - 1 rejected; re-signaling UINT64_MAX succeeds */
    assert(zizhan_se_signal(&tbl, eid, UINT64_MAX - 1ull, deliv, 4u, &n) == ZIZHAN_SE_ERR_ROLLBACK);
    assert(zizhan_se_signal(&tbl, eid, UINT64_MAX, deliv, 4u, &n) == ZIZHAN_SE_OK);
    assert(zizhan_se_notify_at(&tbl, eid, li, UINT64_MAX, 0x8888ull, &imm, &fired) == ZIZHAN_SE_OK);
    assert(fired == 1 && imm.reached_value == UINT64_MAX);
    assert(zizhan_se_remove_listener(&tbl, 901u, 0xbeefull) == ZIZHAN_SE_OK);
    assert(zizhan_se_release(&tbl, eid) == ZIZHAN_SE_OK);

    /* 2. 8-thread concurrent create/retain/notify/signal/release stress */
    pthread_t th[8];
    SharedEventWorkerCtx ctx[8];
    for (uint32_t i = 0u; i < 8u; ++i) {
        ctx[i].tbl = &tbl;
        ctx[i].mtx = &mtx;
        ctx[i].worker_id = i;
        ctx[i].delivered = 0u;
        assert(pthread_create(&th[i], NULL, du299_worker, &ctx[i]) == 0);
    }
    uint32_t total_delivered = 0u;
    for (uint32_t i = 0u; i < 8u; ++i) {
        assert(pthread_join(th[i], NULL) == 0);
        total_delivered += ctx[i].delivered;
    }
    assert(total_delivered == 8u * 64u);
    pthread_mutex_destroy(&mtx);
}

int main(void) {
    test_cross_process_signal_and_rollback();
    test_rollback_option_and_client_cleanup();
    test_du299_8thread_concurrent_and_u64max_boundary();
    printf("PASS zizhan-shared-event\n");
    return 0;
}
