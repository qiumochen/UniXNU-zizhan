/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host ASan/UBSan regression for QcomGlink RX_DONE retry under TX FIFO backpressure
 * and align8() boundary enforcement (Phase 59 SLPI-2). */
#include "../../../drivers/PongPower/QcomGlink.h"
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

static void put16(uint8_t *p, uint16_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
    p[2] = (uint8_t)(v >> 16);
    p[3] = (uint8_t)(v >> 24);
}

static uint16_t get16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}

static uint32_t get32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static void fifo_push(volatile uint32_t *head, uint8_t *buf, uint32_t len, const uint8_t *src, uint32_t n) {
    uint32_t h = *head;
    for (uint32_t i = 0; i < n; ++i) {
        buf[(h + i) % len] = src[i];
    }
    *head = (h + n) % len;
}

static uint32_t fifo_pop(uint32_t *tail, volatile uint32_t *head, const uint8_t *buf, uint32_t len, uint8_t *dst, uint32_t cap) {
    uint32_t avail = (*head >= *tail) ? (*head - *tail) : (len - *tail + *head);
    uint32_t n = avail < cap ? avail : cap;
    for (uint32_t i = 0; i < n; ++i) {
        dst[i] = buf[(*tail + i) % len];
    }
    *tail = (*tail + n) % len;
    return n;
}

static unsigned g_kicks = 0;
static void mock_kick(void *ctx) {
    (void)ctx;
    ++g_kicks;
}

static unsigned g_rx_calls = 0;
static unsigned g_up_calls = 0;
static void mock_state(void *ctx, QcomGlinkChannel *c, int up) {
    (void)ctx;
    (void)c;
    if (up) {
        ++g_up_calls;
    }
}
static void mock_recv(void *ctx, QcomGlinkChannel *c, const uint8_t *data, uint32_t len) {
    (void)ctx;
    (void)c;
    (void)data;
    assert(len == 5u);
    ++g_rx_calls;
}

int main(void) {
    uint8_t tx_buf[128], rx_buf[128];
    memset(tx_buf, 0, sizeof(tx_buf));
    memset(rx_buf, 0, sizeof(rx_buf));
    volatile uint32_t tx_h = 0, tx_t = 0, rx_h = 0, rx_t = 0;

    QcomGlink g;
    QcomGlinkFifo txf = {&tx_h, &tx_t, tx_buf, sizeof(tx_buf)};
    QcomGlinkFifo rxf = {&rx_h, &rx_t, rx_buf, sizeof(rx_buf)};
    qcom_glink_init(&g, txf, rxf, mock_kick, NULL);

    uint8_t storage[4 * 64];
    QcomGlinkClient client = {mock_state, mock_recv};
    QcomGlinkChannel *ch = qcom_glink_channel(&g, "IPCRTR", 64u, 4u, storage, &client, NULL, 1);
    assert(ch != NULL);

    /* 1. Complete VERSION + OPEN + OPEN_ACK handshake */
    assert(qcom_glink_poll(&g) == 0);
    /* Drain VERSION from TX */
    uint32_t remote_tx_tail = 0;
    uint8_t drained[128];
    assert(fifo_pop(&remote_tx_tail, &tx_h, tx_buf, sizeof(tx_buf), drained, sizeof(drained)) == 8u);
    tx_t = remote_tx_tail;

    /* Inject VERSION_ACK (with INTENT_REUSE) */
    uint8_t msg[32];
    memset(msg, 0, sizeof(msg));
    put16(msg + 0, QCOM_GLINK_VERSION_ACK);
    put16(msg + 2, 1u);
    put32(msg + 4, QCOM_GLINK_FEATURE_INTENT_REUSE);
    fifo_push(&rx_h, rx_buf, sizeof(rx_buf), msg, 8u);
    assert(qcom_glink_poll(&g) == 1);

    /* Drain OPEN */
    assert(fifo_pop(&remote_tx_tail, &tx_h, tx_buf, sizeof(tx_buf), drained, sizeof(drained)) == 16u);
    tx_t = remote_tx_tail;

    /* Inject remote OPEN("IPCRTR", rcid=7) + OPEN_ACK(lcid=1) */
    memset(msg, 0, sizeof(msg));
    put16(msg + 0, QCOM_GLINK_OPEN);
    put16(msg + 2, 7u);
    put32(msg + 4, 7u);
    memcpy(msg + 8, "IPCRTR", 7u);
    fifo_push(&rx_h, rx_buf, sizeof(rx_buf), msg, 16u);

    memset(msg, 0, sizeof(msg));
    put16(msg + 0, QCOM_GLINK_OPEN_ACK);
    put16(msg + 2, ch->lcid);
    put32(msg + 4, 0u);
    fifo_push(&rx_h, rx_buf, sizeof(rx_buf), msg, 8u);
    assert(qcom_glink_poll(&g) == 2);
    assert(ch->up == 1 && g_up_calls == 1u);

    /* Drain OPEN_ACK + 4x INTENT from TX */
    assert(fifo_pop(&remote_tx_tail, &tx_h, tx_buf, sizeof(tx_buf), drained, sizeof(drained)) == 8u + 4u * 16u);
    tx_t = remote_tx_tail;

    /* 2. Fill TX FIFO completely so command(RX_DONE_W_REUSE) returns QcomGlinkAgain! */
    tx_h = (tx_t + sizeof(tx_buf) - 1u) % sizeof(tx_buf);
    assert(qcom_glink_tx_avail(&g.tx) == 0u);

    /* Deliver a 5-byte TX_DATA packet (align8(16+5)=24) on liid=1, first partial (21 bytes < 24 -> wait) */
    memset(msg, 0, sizeof(msg));
    put16(msg + 0, QCOM_GLINK_TX_DATA);
    put16(msg + 2, 7u);
    put32(msg + 4, 1u); /* liid = 1 */
    put32(msg + 8, 5u); /* chunk = 5 */
    put32(msg + 12, 0u); /* left = 0 */
    memcpy(msg + 16, "hello", 5u);

    /* Partial write of 21 bytes (missing 3 padding bytes of align8(21)=24) MUST return 0, not corrupt FIFO! */
    fifo_push(&rx_h, rx_buf, sizeof(rx_buf), msg, 21u);
    assert(qcom_glink_poll(&g) == 0);
    assert(g_rx_calls == 0u);

    /* Push remaining 3 padding bytes -> packet delivered, RX_DONE fails due to full TX FIFO -> done_pending latched! */
    fifo_push(&rx_h, rx_buf, sizeof(rx_buf), msg + 21u, 3u);
    assert(qcom_glink_poll(&g) == 1);
    assert(g_rx_calls == 1u);
    assert(ch->local[0].done_pending == 1u);

    /* 3. Now free TX FIFO space -> next qcom_glink_poll() MUST flush RX_DONE_W_REUSE and clear done_pending! */
    tx_h = tx_t;
    remote_tx_tail = tx_t;
    assert(qcom_glink_poll(&g) == 0);
    assert(ch->local[0].done_pending == 0u);
    uint32_t got = fifo_pop(&remote_tx_tail, &tx_h, tx_buf, sizeof(tx_buf), drained, sizeof(drained));
    assert(got == 8u);
    assert(get16(drained + 0) == QCOM_GLINK_RX_DONE_W_REUSE);
    assert(get16(drained + 2) == ch->lcid);
    assert(get32(drained + 4) == 1u);

    puts("PASS glink-rx-done-retry: RX_DONE_W_REUSE retry on TX backpressure + align8 RX boundary");
    return 0;
}
