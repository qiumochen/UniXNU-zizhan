/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan test for ZizhanSharedEventPlan.h cross-process IOSurfaceSharedEvent core. */
#include <assert.h>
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

int main(void) {
    test_cross_process_signal_and_rollback();
    test_rollback_option_and_client_cleanup();
    printf("PASS zizhan-shared-event\n");
    return 0;
}
