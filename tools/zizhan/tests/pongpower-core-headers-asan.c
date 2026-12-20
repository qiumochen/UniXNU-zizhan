/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Host Task #54: compact ASan/UBSan boundary regression for the five PongPower
 * QCOM IPC/DSP/firmware parsing headers and their implementations:
 *   QcomGlink, QcomSmem, QcomMdt, QcomQmp, ShengGpr.
 * Exact-size heap buffers make any over-read/over-write an immediate ASan fault. */
#include "../../../drivers/PongPower/QcomGlink.h"
#include "../../../drivers/PongPower/QcomSmem.h"
#include "../../../drivers/PongPower/QcomMdt.h"
#include "../../../drivers/PongPower/QcomQmp.h"
#include "../../../drivers/PongPower/ShengGpr.h"

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int g_checks = 0;
static const char *g_filter = NULL;

#define CHECK(cond)                                                                       \
    do {                                                                                  \
        ++g_checks;                                                                       \
        if (!(cond)) {                                                                    \
            fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);       \
            exit(1);                                                                      \
        }                                                                                 \
    } while (0)

static int selected(const char *name)
{
    return g_filter == NULL || strstr(name, g_filter) != NULL;
}

static uint8_t *heap_bytes(size_t n)
{
    uint8_t *p = (uint8_t *)malloc(n ? n : 1u);
    CHECK(p != NULL);
    if (n) {
        memset(p, 0, n);
    }
    return p;
}

static void put16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)v;
    p[1] = (uint8_t)(v >> 8);
}

static void put32(uint8_t *p, uint32_t v)
{
    put16(p, (uint16_t)v);
    put16(p + 2, (uint16_t)(v >> 16));
}

static void put64(uint8_t *p, uint64_t v)
{
    put32(p, (uint32_t)v);
    put32(p + 4, (uint32_t)(v >> 32));
}

static uint32_t get32(const uint8_t *p)
{
    return (uint32_t)p[0] | (uint32_t)p[1] << 8 | (uint32_t)p[2] << 16 | (uint32_t)p[3] << 24;
}

static uint16_t get16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | (uint16_t)p[1] << 8);
}

/* ------------------------------------------------------------------ QcomGlink */

typedef struct {
    QcomGlink g;
    uint32_t desc[4];
    uint8_t txbuf[1024];
    uint8_t rxbuf[1024];
    uint8_t store[2 * 64];
    QcomGlinkChannel *ch;
    unsigned kicks, up, down, rx_calls;
    uint32_t last_rx_len;
    uint8_t last_rx[256];
} Peer;

static void peer_kick(void *context)
{
    ++((Peer *)context)->kicks;
}

static void peer_state(void *context, QcomGlinkChannel *c, int up)
{
    Peer *p = (Peer *)context;
    (void)c;
    if (up) {
        ++p->up;
    } else {
        ++p->down;
    }
}

static void peer_receive(void *context, QcomGlinkChannel *c, const uint8_t *data, uint32_t length)
{
    Peer *p = (Peer *)context;
    (void)c;
    ++p->rx_calls;
    p->last_rx_len = length;
    if (length <= sizeof(p->last_rx)) {
        memcpy(p->last_rx, data, length);
    }
}

static void peer_init(Peer *p, uint32_t fifo_len)
{
    memset(p, 0, sizeof(*p));
    QcomGlinkFifo tx = {&p->desc[1], &p->desc[0], p->txbuf, fifo_len};
    QcomGlinkFifo rx = {&p->desc[3], &p->desc[2], p->rxbuf, fifo_len};
    qcom_glink_init(&p->g, tx, rx, peer_kick, p);
    static const QcomGlinkClient client = {peer_state, peer_receive};
    p->ch = qcom_glink_channel(&p->g, "TEST", 64u, 2u, p->store, &client, p, 1);
    CHECK(p->ch != NULL);
}

static void peer_push_rx(Peer *p, const uint8_t *src, uint32_t n)
{
    uint32_t h = *p->g.rx.head;
    for (uint32_t i = 0; i < n; ++i) {
        p->rxbuf[h] = src[i];
        if (++h == p->g.rx.length) {
            h = 0;
        }
    }
    *p->g.rx.head = h;
}

static uint32_t peer_pop_tx(Peer *p, uint8_t *dst, uint32_t cap)
{
    uint32_t head = *p->g.tx.head, tail = *p->g.tx.tail;
    uint32_t avail = head >= tail ? head - tail : p->g.tx.length - tail + head;
    uint32_t n = avail < cap ? avail : cap;
    for (uint32_t i = 0; i < n; ++i) {
        dst[i] = p->txbuf[tail];
        if (++tail == p->g.tx.length) {
            tail = 0;
        }
    }
    *p->g.tx.tail = tail;
    return n;
}

static void peer_handshake(Peer *p)
{
    uint8_t m[32], drained[256];
    /* VERSION out, VERSION_ACK in. */
    CHECK(qcom_glink_poll(&p->g) == 0);
    CHECK(peer_pop_tx(p, drained, sizeof(drained)) == 8u);
    CHECK(get16(drained) == QCOM_GLINK_VERSION && get16(drained + 2) == 1u);
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_VERSION_ACK);
    put16(m + 2, 1u);
    put32(m + 4, QCOM_GLINK_FEATURE_INTENT_REUSE);
    peer_push_rx(p, m, 8u);
    CHECK(qcom_glink_poll(&p->g) == 1);
    CHECK(p->g.version_agreed == 1);
    /* OPEN out (8 + "TEST\\0" = 13 -> 16). */
    CHECK(peer_pop_tx(p, drained, sizeof(drained)) == 16u);
    CHECK(get16(drained) == QCOM_GLINK_OPEN && get32(drained + 4) == 5u);
    /* Remote OPEN_ACK + OPEN("TEST", rcid=7). */
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_OPEN_ACK);
    put16(m + 2, p->ch->lcid);
    peer_push_rx(p, m, 8u);
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_OPEN);
    put16(m + 2, 7u);
    put32(m + 4, 5u);
    memcpy(m + 8, "TEST", 5u);
    peer_push_rx(p, m, 16u);
    CHECK(qcom_glink_poll(&p->g) == 2);
    CHECK(p->ch->up == 1 && p->up == 1u);
    /* OPEN_ACK (8) + two INTENT advertisements (2 * 16). */
    CHECK(peer_pop_tx(p, drained, sizeof(drained)) == 8u + 2u * 16u);
    CHECK(get16(drained) == QCOM_GLINK_OPEN_ACK);
    /* Remote INTENT with max 32-bit size. */
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_INTENT);
    put16(m + 2, 7u);
    put32(m + 4, 1u);
    put32(m + 8, 0xffffffffu);
    put32(m + 12, 0x1234u);
    peer_push_rx(p, m, 16u);
    CHECK(qcom_glink_poll(&p->g) == 1);
    CHECK(p->ch->remote[0].valid && !p->ch->remote[0].busy && p->ch->remote[0].size == 0xffffffffu);
}

static void test_glink_overflow(void)
{
    if (!selected("glink_overflow")) {
        return;
    }
    Peer p;
    peer_init(&p, sizeof(p.txbuf));
    peer_handshake(&p);
    const uint8_t small[16] = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16};
    /* align8(16 + length) must not wrap 32 bits and bypass the TX FIFO bound. */
    CHECK(qcom_glink_send(&p.g, p.ch, small, 0xfffffff8u) == QcomGlinkTooBig);
    CHECK(qcom_glink_send(&p.g, p.ch, small, 0xffffffffu) == QcomGlinkTooBig);
    CHECK(qcom_glink_send(&p.g, p.ch, small, 0xffffffefu) == QcomGlinkTooBig);
    CHECK(qcom_glink_send(&p.g, p.ch, small, 0xfffffff0u) == QcomGlinkTooBig);
    CHECK(qcom_glink_send(&p.g, p.ch, NULL, 1u) == QcomGlinkArgument);
    CHECK(qcom_glink_send(&p.g, NULL, small, 1u) == QcomGlinkArgument);
    CHECK(qcom_glink_send(NULL, p.ch, small, 1u) == QcomGlinkArgument);
    /* TX half is 512: 496 bytes fit (align8(16+496)=512), 497 do not. */
    uint8_t *edge = heap_bytes(497);
    memset(edge, 0x5a, 497);
    CHECK(qcom_glink_send(&p.g, p.ch, edge, 497u) == QcomGlinkTooBig);
    CHECK(qcom_glink_send(&p.g, p.ch, edge, 496u) == QcomGlinkOk);
    uint8_t drained[512];
    CHECK(peer_pop_tx(&p, drained, sizeof(drained)) == 512u);
    CHECK(get32(drained + 8) == 496u && get32(drained + 12) == 0u);
    p.ch->remote[0].busy = 0;
    CHECK(qcom_glink_send(&p.g, p.ch, NULL, 0u) == QcomGlinkOk);
    CHECK(peer_pop_tx(&p, drained, sizeof(drained)) == 16u);
    free(edge);
}

static void test_glink_fifo_alignment(void)
{
    if (!selected("glink_fifo_alignment")) {
        return;
    }
    /* A FIFO length that is not a multiple of 8 must still wrap the padded message correctly. */
    Peer p;
    peer_init(&p, 100u);
    p.desc[1] = 96u; /* our TX head just before the end */
    p.desc[0] = 30u; /* our TX tail: 34 bytes free, 10 after the 24-byte reserve */
    CHECK(qcom_glink_poll(&p.g) == 0);
    CHECK(p.g.version_sent == 1);
    CHECK(*p.g.tx.head == 4u); /* 8-byte VERSION wraps from 96 to 4, no phantom padding */
    CHECK(get16(&p.txbuf[96]) == QCOM_GLINK_VERSION);
    CHECK(get32(&p.txbuf[0]) == p.g.features);
    CHECK(p.kicks == 1u);

    /* 8 + "AB\\0" = 11 bytes -> padded to 16; 96 + 16 = 112 mod 100 = 12. */
    Peer q;
    peer_init(&q, 100u);
    q.g.channel[0].used = 0u;
    q.g.version_sent = 1u;
    q.g.version_agreed = 1u;
    QcomGlinkClient client = {peer_state, peer_receive};
    QcomGlinkChannel *ab = qcom_glink_channel(&q.g, "AB", 64u, 2u, q.store, &client, &q, 1);
    CHECK(ab != NULL && ab->lcid == 2u);
    /* head=96, tail=40: 44 free, 20 after the 24-byte reserve. */
    q.desc[1] = 96u;
    q.desc[0] = 40u;
    CHECK(qcom_glink_poll(&q.g) == 0);
    CHECK(*q.g.tx.head == 12u);
    CHECK(get16(&q.txbuf[96]) == QCOM_GLINK_OPEN);
    CHECK(q.txbuf[98] == (uint8_t)ab->lcid && q.txbuf[99] == 0u);
    CHECK(get32(&q.txbuf[0]) == 3u); /* OPEN name length n=3 wrapped at ring start */
    CHECK(q.txbuf[4] == 'A' && q.txbuf[5] == 'B' && q.txbuf[6] == 0u);

    /* RX ring with non-multiple-of-8 length: VERSION_ACK wraps and advances tail by 8. */
    Peer r;
    peer_init(&r, 100u);
    r.g.version_sent = 1u;
    r.desc[2] = 96u; /* RX tail */
    r.desc[3] = 4u;  /* RX head: 8 bytes available across the wrap */
    uint8_t m[8] = {0};
    put16(m, QCOM_GLINK_VERSION_ACK);
    put16(m + 2, 1u);
    put32(m + 4, QCOM_GLINK_FEATURE_INTENT_REUSE);
    for (uint32_t i = 0; i < 8u; ++i) {
        r.rxbuf[(96u + i) % 100u] = m[i];
    }
    CHECK(qcom_glink_poll(&r.g) == 1);
    CHECK(r.g.version_agreed == 1 && *r.g.rx.tail == 4u);
}

static void test_glink_malformed(void)
{
    if (!selected("glink_malformed")) {
        return;
    }
    Peer p;
    peer_init(&p, sizeof(p.rxbuf));
    uint8_t m[32];
    /* Truncated OPEN waits for the remaining bytes. */
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_OPEN);
    put16(m + 2, 7u);
    put32(m + 4, 5u);
    peer_push_rx(&p, m, 8u);
    CHECK(qcom_glink_poll(&p.g) == 0 && !p.g.broken);
    /* OPEN with name length 0 or too large for the ring is corrupt. */
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_OPEN);
    put32(m + 4, 0u);
    peer_init(&p, sizeof(p.rxbuf));
    peer_push_rx(&p, m, 8u);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt && p.g.broken);
    peer_init(&p, sizeof(p.rxbuf));
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_OPEN);
    put32(m + 4, 0xffffu);
    peer_push_rx(&p, m, 8u);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt);
    peer_init(&p, sizeof(p.rxbuf));
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_INTENT);
    put32(m + 4, 0xffffffffu);
    peer_push_rx(&p, m, 8u);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt);
    peer_init(&p, sizeof(p.rxbuf));
    memset(m, 0, sizeof(m));
    put16(m, QCOM_GLINK_TX_DATA);
    put32(m + 8, 0xffffffffu);
    peer_push_rx(&p, m, 16u);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt);
    peer_init(&p, sizeof(p.rxbuf));
    memset(m, 0, sizeof(m));
    put16(m, 99u);
    peer_push_rx(&p, m, 8u);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt && p.g.broken);
    CHECK(qcom_glink_poll(&p.g) == QcomGlinkCorrupt);
}

/* ------------------------------------------------------------------ QcomSmem */

static void smem_wr(QcomSmem *s, uint32_t at, uint32_t v)
{
    qcom_smem_write32(s, at, v);
}

static uint32_t smem_rd(const QcomSmem *s, uint32_t at)
{
    return qcom_smem_read32(s, at);
}

static void smem_build_toc(QcomSmem *s, uint32_t toc, uint32_t count, uint32_t offset, uint32_t size,
                           uint32_t hosts, uint32_t cacheline)
{
    smem_wr(s, toc, 0x434f5424u);
    smem_wr(s, toc + 4, 1u);
    smem_wr(s, toc + 8, count);
    smem_wr(s, toc + 32, offset);
    smem_wr(s, toc + 36, size);
    smem_wr(s, toc + 44, hosts);
    smem_wr(s, toc + 48, cacheline);
}

static void smem_build_partition(QcomSmem *s, uint32_t offset, uint32_t size, uint32_t hosts,
                                 uint32_t free_uncached, uint32_t free_cached)
{
    smem_wr(s, offset, 0x54525024u);
    smem_wr(s, offset + 4, hosts);
    smem_wr(s, offset + 8, size);
    smem_wr(s, offset + 12, free_uncached);
    smem_wr(s, offset + 16, free_cached);
}

static void test_smem_uncached_bounds(void)
{
    if (!selected("smem_uncached_bounds")) {
        return;
    }
    /* Partition free_uncached comes from shared memory and must never escape p->size. */
    const uint32_t bytes = 0x8000u;
    uint8_t *mem = heap_bytes(bytes);
    QcomSmem s = {mem, bytes};
    smem_build_toc(&s, 0x7000u, 1u, 0x1000u, 0x1000u, 0x00030000u, 8u);
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 32u, 0x1000u);
    QcomSmemPartition p;
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemOk);
    /* Keep the walk alive with forward canaries all the way past the buffer. */
    for (uint32_t at = 32u; 0x1000u + at + 16u <= bytes; at += 32u) {
        smem_wr(&s, p.offset + at, 0x0002a5a5u);
        smem_wr(&s, p.offset + at + 4u, 16u);
        smem_wr(&s, p.offset + at + 8u, 0u);
        smem_wr(&s, p.offset + at + 12u, 0u);
    }
    smem_wr(&s, p.offset + 12u, 0x7fffffffu);
    uint32_t off = 0, sz = 0;
    CHECK(qcom_smem_find(&s, &p, 0x1234u, &off, &sz) == QcomSmemCorrupt);
    /* Slightly past the partition boundary is corrupt too, even inside the SMEM buffer. */
    smem_wr(&s, p.offset + 12u, 0x1004u);
    CHECK(qcom_smem_find(&s, &p, 0x1234u, &off, &sz) == QcomSmemCorrupt);
    CHECK(qcom_smem_alloc(&s, &p, 0x1234u, 16u) == QcomSmemCorrupt);
    free(mem);
}

static void test_smem_alignment(void)
{
    if (!selected("smem_alignment")) {
        return;
    }
    const uint32_t bytes = 0x5000u;
    uint8_t *mem = heap_bytes(bytes);
    QcomSmem s = {mem, bytes};
    QcomSmemPartition p;
    /* Partition size and both free marks must keep every 32-bit access aligned. */
    smem_build_toc(&s, 0x4000u, 1u, 0x1000u, 0xffu, 0x00030000u, 8u);
    smem_build_partition(&s, 0x1000u, 0xffu, 0x00030000u, 32u, 0x80u);
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemBadPartition);
    smem_build_toc(&s, 0x4000u, 1u, 0x1000u, 0x1000u, 0x00030000u, 8u);
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 33u, 0x100u);
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemBadPartition);
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 32u, 0x101u);
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemBadPartition);
    /* Valid partition; unaligned uncached item size leaves the next header misaligned. */
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 0x100u, 0x1000u);
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemOk);
    CHECK(smem_rd(&s, p.offset) == 0x54525024u && smem_rd(&s, p.offset + 8u) == p.size);
    smem_wr(&s, 0x1000u + 32u, 0x000aa5a5u);
    smem_wr(&s, 0x1000u + 36u, 1u);
    smem_wr(&s, 0x1000u + 40u, 0u);
    smem_wr(&s, 0x1000u + 49u, 0x000ba5a5u);
    smem_wr(&s, 0x1000u + 53u, 4u);
    smem_wr(&s, 0x1000u + 57u, 0u);
    uint32_t off = 0, sz = 0;
    CHECK(qcom_smem_find(&s, &p, 11u, &off, &sz) == QcomSmemCorrupt);
    /* Unaligned padding_header must not shift the next header off a 4-byte boundary. */
    smem_wr(&s, 0x1000u + 32u, 0x000aa5a5u);
    smem_wr(&s, 0x1000u + 36u, 8u);
    smem_wr(&s, 0x1000u + 40u, 0x00030000u);
    CHECK(qcom_smem_find(&s, &p, 10u, &off, &sz) == QcomSmemCorrupt);
    /* Cached item sizes must stay 4-byte aligned as the walk subtracts bytes + header. */
    smem_build_toc(&s, 0x4000u, 1u, 0x1000u, 0x100u, 0x00030000u, 8u);
    smem_build_partition(&s, 0x1000u, 0x100u, 0x00030000u, 32u, 32u);
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemOk);
    for (uint32_t e = 0xf0u; e > 32u; e -= 17u) {
        smem_wr(&s, 0x1000u + e, 0x0037a5a5u);
        smem_wr(&s, 0x1000u + e + 4u, 1u);
        smem_wr(&s, 0x1000u + e + 8u, 0u);
    }
    CHECK(qcom_smem_find(&s, &p, 999u, &off, &sz) == QcomSmemCorrupt);
    /* Unvalidated partition structs (NULL/short RAM/tiny size) are rejected, not dereferenced. */
    QcomSmem bad = {mem, 0x100u};
    CHECK(qcom_smem_find(&bad, &p, 1u, &off, &sz) == QcomSmemCorrupt);
    CHECK(qcom_smem_find(&s, NULL, 1u, &off, &sz) == QcomSmemCorrupt);
    CHECK(qcom_smem_find(&s, &p, 1u, NULL, &sz) == QcomSmemCorrupt);
    CHECK(qcom_smem_alloc(&s, NULL, 1u, 16u) == QcomSmemCorrupt);
    CHECK(qcom_smem_partition(NULL, 0u, 3u, &p) == QcomSmemNoTable);
    free(mem);
}

static void test_smem_alloc_error(void)
{
    if (!selected("smem_alloc_error")) {
        return;
    }
    const uint32_t bytes = 0x5000u;
    uint8_t *mem = heap_bytes(bytes);
    QcomSmem s = {mem, bytes};
    smem_build_toc(&s, 0x4000u, 1u, 0x1000u, 0x1000u, 0x00030000u, 8u);
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 32u, 0x800u);
    QcomSmemPartition p;
    CHECK(qcom_smem_partition(&s, 0u, 3u, &p) == QcomSmemOk);
    /* Corrupt cached list must propagate out of alloc instead of writing a new item. */
    smem_wr(&s, 0x1000u + 0xff0u, 0x0037a5a5u);
    smem_wr(&s, 0x1000u + 0xff4u, 0x2000u);
    smem_wr(&s, 0x1000u + 0xff8u, 0u);
    uint8_t before[0x5000];
    memcpy(before, mem, sizeof(before));
    CHECK(qcom_smem_alloc(&s, &p, 200u, 16u) == QcomSmemCorrupt);
    CHECK(memcmp(before, mem, sizeof(before)) == 0);
    /* Clean partition: boundary allocation and size-wraparound rejection. */
    smem_build_partition(&s, 0x1000u, 0x1000u, 0x00030000u, 32u, 0x1000u);
    CHECK(qcom_smem_alloc(&s, &p, 200u, 0xfffffff0u) == QcomSmemNoSpace);
    CHECK(qcom_smem_alloc(&s, &p, 200u, 0xffffffe9u) == QcomSmemNoSpace);
    CHECK(qcom_smem_alloc(&s, &p, 200u, 16u) == QcomSmemOk);
    uint32_t off = 0, sz = 0;
    CHECK(qcom_smem_find(&s, &p, 200u, &off, &sz) == QcomSmemOk && sz == 16u);
    CHECK(qcom_smem_alloc(&s, &p, 200u, 16u) == QcomSmemExists);
    CHECK(qcom_smem_alloc(&s, &p, 201u, 0u) == QcomSmemNoSpace);
    free(mem);
}

/* ------------------------------------------------------------------ QcomMdt */

struct Buf {
    const uint8_t *data;
    size_t len;
};

static int buf_read(void *context, uint64_t off, void *to, size_t len)
{
    struct Buf *f = (struct Buf *)context;
    if (off > f->len || len > f->len - off) {
        return -1;
    }
    memcpy(to, f->data + off, len);
    return 0;
}

struct Pieces {
    const uint8_t *data[QCOM_MDT_MAX_SEGMENTS];
    size_t len[QCOM_MDT_MAX_SEGMENTS];
    unsigned count;
};

static int pieces_read(void *context, unsigned piece, uint64_t off, void *to, size_t len)
{
    struct Pieces *p = (struct Pieces *)context;
    if (piece >= p->count || off > p->len[piece] || len > p->len[piece] - off) {
        return -1;
    }
    memcpy(to, p->data[piece] + off, len);
    return 0;
}

static void mdt_header(uint8_t *e, int elf64, uint64_t phoff, uint16_t phentsize, uint16_t phnum)
{
    e[0] = 0x7f;
    e[1] = 'E';
    e[2] = 'L';
    e[3] = 'F';
    e[4] = (uint8_t)(elf64 ? 2 : 1);
    e[5] = 1;
    if (elf64) {
        put64(e + 32, phoff);
        put16(e + 54, phentsize);
        put16(e + 56, phnum);
    } else {
        put32(e + 28, (uint32_t)phoff);
        put16(e + 42, phentsize);
        put16(e + 44, phnum);
    }
}

static void mdt_phdr64(uint8_t *p, uint32_t type, uint32_t flags, uint64_t off, uint64_t addr,
                       uint64_t filesz, uint64_t memsz)
{
    put32(p, type);
    put32(p + 4, flags);
    put64(p + 8, off);
    put64(p + 16, addr);
    put64(p + 24, addr);
    put64(p + 32, filesz);
    put64(p + 40, memsz);
}

static void mdt_phdr32(uint8_t *p, uint32_t type, uint32_t flags, uint32_t off, uint32_t addr,
                       uint32_t filesz, uint32_t memsz)
{
    put32(p, type);
    put32(p + 4, off);
    put32(p + 8, addr);
    put32(p + 12, addr);
    put32(p + 16, filesz);
    put32(p + 20, memsz);
    put32(p + 24, flags);
}

static void test_mdt_boundaries(void)
{
    if (!selected("mdt_boundaries")) {
        return;
    }
    /* Valid ELF64: PT_NULL headers + HASH (packed after headers) + PT_LOAD. */
    const size_t fsize = 296u;
    uint8_t *f = heap_bytes(fsize);
    mdt_header(f, 1, 64u, 56u, 3u);
    mdt_phdr64(f + 64, 0u, 0u, 0u, 0u, 232u, 0u);
    for (size_t i = 0; i < 64u; ++i) {
        f[232u + i] = (uint8_t)(0xa0u + i);
    }
    mdt_phdr64(f + 120, 0u, QCOM_MDT_TYPE_HASH, 232u, 0u, 64u, 0u);
    mdt_phdr64(f + 176, 1u, 0u, 256u, 0x80000000ULL, 16u, 32u);
    struct Buf bf = {f, fsize};
    QcomMdtImage img;
    CHECK(qcom_mdt_parse(&img, fsize, buf_read, &bf) == QcomMdtOk);
    CHECK(img.count == 3u && img.hash == 1 && img.header_size == 232u && img.elf64 == 1u);
    CHECK(img.min_address == 0x80000000ULL && img.max_address == 0x80000020ULL && img.relocatable == 0u);
    const uint64_t msize = qcom_mdt_metadata_size(&img);
    CHECK(msize == 296u);
    uint8_t *meta = heap_bytes((size_t)msize);
    CHECK(qcom_mdt_metadata(&img, buf_read, &bf, meta, msize) == QcomMdtOk);
    CHECK(memcmp(meta, f, 232u) == 0 && memcmp(meta + 232u, f + 232u, 64u) == 0);
    CHECK(qcom_mdt_metadata(&img, buf_read, &bf, meta, msize - 1u) == QcomMdtTooSmall);
    free(meta);
    CHECK(qcom_mdt_span(&img) == 0x1000u);
    uint64_t off = 77;
    CHECK(qcom_mdt_place(&img, 2u, 0x80000000ULL, 0x1000u, &off) == QcomMdtOk && off == 0u);
    CHECK(qcom_mdt_place(&img, 2u, 0x80000000ULL, 0x10u, &off) == QcomMdtOutside);
    CHECK(qcom_mdt_place(&img, 0u, 0x80000000ULL, 0x1000u, &off) == QcomMdtOutside);
    CHECK(qcom_mdt_place(&img, 3u, 0x80000000ULL, 0x1000u, &off) == QcomMdtOutside);
    /* Split/join form over the headers-only buffer. */
    QcomMdtSplit split;
    CHECK(qcom_mdt_split(&split, f, 232u) == QcomMdtOk);
    CHECK(split.count == 3u && split.size == 296u && split.piece[0].size == 232u);
    uint8_t p1[64], p2[16], outb[296];
    for (size_t i = 0; i < sizeof(p1); ++i) {
        p1[i] = (uint8_t)(0x30u + i);
    }
    for (size_t i = 0; i < sizeof(p2); ++i) {
        p2[i] = (uint8_t)(0x80u + i);
    }
    struct Pieces pcs = {{f, p1, p2}, {232u, sizeof(p1), sizeof(p2)}, 3u};
    CHECK(qcom_mdt_split_read(&split, pieces_read, &pcs, 0u, outb, 232u) == QcomMdtOk);
    CHECK(memcmp(outb, f, 232u) == 0);
    CHECK(qcom_mdt_split_read(&split, pieces_read, &pcs, 232u, outb, 64u) == QcomMdtOk);
    CHECK(memcmp(outb, p1, 64u) == 0);
    /* Gap between pieces reads as zero. */
    QcomMdtSplit gap = {0};
    gap.count = 2u;
    gap.piece[0].offset = 0u;
    gap.piece[0].size = 232u;
    gap.piece[1].offset = 300u;
    gap.piece[1].size = 16u;
    gap.size = 316u;
    struct Pieces gaps = {{f, p2, NULL}, {232u, 16u, 0u}, 2u};
    CHECK(qcom_mdt_split_read(&gap, pieces_read, &gaps, 240u, outb, 70u) == QcomMdtOk);
    for (size_t i = 0; i < 60u; ++i) {
        CHECK(outb[i] == 0u);
    }
    CHECK(memcmp(outb + 60u, p2, 10u) == 0);
    CHECK(qcom_mdt_split_read(&gap, pieces_read, &gaps, 300u, outb, 17u) == QcomMdtOutside);
    CHECK(qcom_mdt_split_read(&gap, NULL, &gaps, 0u, outb, 1u) == QcomMdtOutside);
    CHECK(qcom_mdt_split_read(&gap, pieces_read, &gaps, 0u, NULL, 1u) == QcomMdtOutside);
    free(f);

    /* Valid ELF32. */
    uint8_t *f32 = heap_bytes(164u);
    mdt_header(f32, 0, 52u, 32u, 3u);
    mdt_phdr32(f32 + 52, 0u, 0u, 0u, 0u, 148u, 0u);
    mdt_phdr32(f32 + 84, 0u, QCOM_MDT_TYPE_HASH, 148u, 0u, 16u, 0u);
    mdt_phdr32(f32 + 116, 1u, 0u, 148u, 0x1000u, 16u, 16u);
    struct Buf b32 = {f32, 164u};
    CHECK(qcom_mdt_parse(&img, 164u, buf_read, &b32) == QcomMdtOk);
    CHECK(img.elf64 == 0u && img.hash == 1 && img.header_size == 148u && qcom_mdt_span(&img) == 0x1000u);
    free(f32);

    /* Saturation and NULL. */
    QcomMdtImage sat = {0};
    sat.min_address = 0xfffffffffffff000ULL;
    sat.max_address = 0xfffffffffffff100ULL;
    CHECK(qcom_mdt_span(&sat) == UINT64_MAX);
    sat.max_address = 0xffffffffffffefffULL;
    sat.min_address = 0xfffffffffffff000ULL;
    CHECK(qcom_mdt_span(&sat) == UINT64_MAX);
    CHECK(qcom_mdt_span(NULL) == UINT64_MAX);

    /* Malformed ELF64 variants, each in an exact-size heap buffer. */
    uint8_t *bad = heap_bytes(1024u);
    struct Buf bb = {bad, 1024u};
    memset(bad, 0, 1024u);
    CHECK(qcom_mdt_parse(NULL, 1024u, buf_read, &bb) == QcomMdtReadError);
    CHECK(qcom_mdt_parse(&img, 1024u, NULL, &bb) == QcomMdtReadError);
    bb.len = 51u;
    CHECK(qcom_mdt_parse(&img, 51u, buf_read, &bb) == QcomMdtTooSmall);
    bb.len = 1024u;
    mdt_header(bad, 1, 64u, 56u, 3u);
    bad[1] = 'X';
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtNotElf);
    mdt_header(bad, 1, 64u, 56u, 3u);
    bad[4] = 3;
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtNotElf);
    mdt_header(bad, 1, 64u, 56u, 3u);
    bad[5] = 2;
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtNotElf);
    mdt_header(bad, 1, 64u, 56u, 3u);
    bb.len = 63u;
    CHECK(qcom_mdt_parse(&img, 63u, buf_read, &bb) == QcomMdtTooSmall);
    bb.len = 1024u;
    mdt_header(bad, 1, UINT64_MAX - 8u, 56u, 1u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_header(bad, 1, 64u, 55u, 1u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_header(bad, 1, 64u, 56u, 0u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_header(bad, 1, 64u, 56u, 65u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtTooMany);
    /* Hash size overflow / hash outside file / missing segments / load overflow. */
    mdt_header(bad, 1, 64u, 56u, 3u);
    mdt_phdr64(bad + 64, 0u, 0u, 0u, 0u, 232u, 0u);
    mdt_phdr64(bad + 120, 0u, QCOM_MDT_TYPE_HASH, 232u, 0u, UINT64_MAX - 200u, 0u);
    mdt_phdr64(bad + 176, 1u, 0u, 256u, 0x1000u, 16u, 32u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_phdr64(bad + 120, 0u, QCOM_MDT_TYPE_HASH, 900u, 0u, 200u, 0u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtOk);
    uint8_t *mbuf = heap_bytes(432u);
    CHECK(qcom_mdt_metadata(&img, buf_read, &bb, mbuf, 432u) == QcomMdtOutside);
    free(mbuf);
    mdt_phdr64(bad + 120, 0u, 0u, 232u, 0u, 64u, 0u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtNoHash);
    mdt_phdr64(bad + 120, 0u, QCOM_MDT_TYPE_HASH, 232u, 0u, 64u, 0u);
    mdt_phdr64(bad + 176, 0u, 0u, 256u, 0x1000u, 16u, 0u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtNoSegments);
    mdt_phdr64(bad + 176, 1u, 0u, 256u, UINT64_MAX - 0x10u, 16u, 0x20u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_phdr64(bad + 176, 1u, 0u, 256u, 0x1000u, 64u, 32u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    mdt_phdr64(bad + 64, 0u, 0u, 0u, 0u, 0u, 0u);
    mdt_phdr64(bad + 176, 1u, 0u, 256u, 0x1000u, 16u, 32u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtBadHeaders);
    /* Relocatable placement and split edge rejection. */
    mdt_phdr64(bad + 64, 0u, 0u, 0u, 0u, 232u, 0u);
    mdt_phdr64(bad + 176, 1u, QCOM_MDT_RELOCATABLE, 256u, 0x2000u, 16u, 32u);
    CHECK(qcom_mdt_parse(&img, 1024u, buf_read, &bb) == QcomMdtOk && img.relocatable == 1u);
    CHECK(qcom_mdt_place(&img, 2u, 0u, 0x1000u, &off) == QcomMdtOk && off == 0u);
    CHECK(qcom_mdt_split(NULL, bad, 232u) == QcomMdtReadError);
    CHECK(qcom_mdt_split(&split, NULL, 232u) == QcomMdtReadError);
    CHECK(qcom_mdt_split(&split, bad, 51u) == QcomMdtTooSmall);
    CHECK(qcom_mdt_split(&split, bad, 231u) == QcomMdtBadHeaders);
    QcomMdtSplit sp;
    mdt_phdr64(bad + 176, 1u, 0u, UINT64_MAX - 10u, 0x1000u, 32u, 32u);
    CHECK(qcom_mdt_split(&sp, bad, 232u) == QcomMdtBadHeaders);
    mdt_phdr64(bad + 176, 1u, 0u, 256u, 0x1000u, 16u, 32u);
    mdt_phdr64(bad + 64, 0u, 0u, 8u, 0u, 232u, 0u);
    CHECK(qcom_mdt_split(&sp, bad, 232u) == QcomMdtBadHeaders);
    free(bad);

    /* Deterministic malformed-file sweep over exact heap buffers. */
    uint32_t seed = 0x54u;
    for (unsigned it = 0; it < 400u; ++it) {
        seed = seed * 1664525u + 1013904223u;
        size_t n = 1u + (seed % 512u);
        uint8_t *buf = heap_bytes(n);
        for (size_t i = 0; i < n; ++i) {
            seed = seed * 1664525u + 1013904223u;
            buf[i] = (uint8_t)(seed >> 24);
        }
        if ((it & 1u) && n >= 64u) {
            mdt_header(buf, 1, 64u, 56u, (uint16_t)(seed % 6u));
        }
        struct Buf sb = {buf, n};
        int rc = qcom_mdt_parse(&img, n, buf_read, &sb);
        if (rc == QcomMdtOk) {
            const uint64_t ms = qcom_mdt_metadata_size(&img);
            if (ms <= 4096u) {
                uint8_t *md = heap_bytes((size_t)ms);
                (void)qcom_mdt_metadata(&img, buf_read, &sb, md, ms);
                free(md);
            }
            (void)qcom_mdt_span(&img);
            for (unsigned k = 0; k < 64u; ++k) {
                (void)qcom_mdt_place(&img, k, 0x1000u, 0x1000u, &off);
            }
        }
        if (qcom_mdt_split(&sp, buf, n) == QcomMdtOk) {
        struct Pieces none = {{NULL, NULL, NULL}, {0u, 0u, 0u}, 0u};
            uint8_t out[64];
        (void)qcom_mdt_split_read(&sp, pieces_read, &none, 0u, out, 0u);
        }
        free(buf);
    }
}

/* ------------------------------------------------------------------ QcomQmp */

typedef struct {
    unsigned kicks;
} QmpKick;

static void qmp_kick(void *context)
{
    ++((QmpKick *)context)->kicks;
}

static void qmp_set_handshake(uint8_t *raw, int preopened)
{
    volatile uint32_t *w = (volatile uint32_t *)raw;
    if (preopened) {
        w[3] = 0xffffu;
        w[4] = 0xffffu;
        w[5] = 0xffffu;
        w[6] = 0xffffu;
        w[9] = 0xffffu;
        w[10] = 0xffffu;
        w[11] = 0xffffu;
        w[12] = 0xffffu;
    } else {
        w[13] = 0x100u;
        w[14] = 0x100u;
    }
}

static void test_qmp_boundaries(void)
{
    if (!selected("qmp_boundaries")) {
        return;
    }
    /* Short RAM sizes: exact heap allocations must never be over-read. */
    for (uint32_t sz = 0u; sz < 0x3cu; sz += 4u) {
        uint8_t *raw = heap_bytes(sz);
        if (sz >= 8u) {
            volatile uint32_t *w = (volatile uint32_t *)raw;
            w[0] = 0x4d41494cu;
            w[1] = 1u;
        }
        QcomQmp q;
        QmpKick kick = {0};
        qcom_qmp_init(&q, (volatile uint32_t *)raw, sz, qmp_kick, &kick);
        CHECK(qcom_qmp_step(&q) == QcomQmpBadDescriptor);
        free(raw);
    }
    CHECK(qcom_qmp_step(NULL) == QcomQmpBadDescriptor);
    QcomQmp q;
    qcom_qmp_init(&q, NULL, 0x400u, qmp_kick, NULL);
    CHECK(qcom_qmp_step(&q) == QcomQmpBadDescriptor);
    CHECK(qcom_qmp_send(&q, "x") == QcomQmpBadDescriptor);
    qcom_qmp_abandon(NULL);

    /* Fresh descriptor handshake and pre-opened half-open ACK completion. */
    const uint32_t rbytes = 0x400u;
    uint8_t *raw = heap_bytes(rbytes);
    QmpKick kick = {0};
    volatile uint32_t *w = (volatile uint32_t *)raw;
    memset(raw, 0, rbytes);
    w[0] = 0x4d41494cu;
    w[1] = 1u;
    w[13] = 0x100u;
    w[14] = 0x100u;
    qcom_qmp_init(&q, w, rbytes, qmp_kick, &kick);
    CHECK(qcom_qmp_step(&q) == QcomQmpLinkWait && w[9] == 0xffffu && w[4] == w[3] && kick.kicks == 1u);
    w[10] = 0xffffu;
    CHECK(qcom_qmp_step(&q) == QcomQmpChannelWait && w[11] == 0xffffu);
    w[5] = 0xffffu;
    CHECK(qcom_qmp_step(&q) == QcomQmpAckWait && w[6] == 0xffffu);
    w[12] = 0xffffu;
    CHECK(qcom_qmp_step(&q) == QcomQmpOpen);
    memset(raw, 0, rbytes);
    w[0] = 0x4d41494cu;
    w[1] = 1u;
    qmp_set_handshake(raw, 1);
    w[13] = 0x100u;
    w[14] = 0x100u;
    w[4] = 0u;
    w[6] = 0u;
    kick.kicks = 0;
    qcom_qmp_init(&q, w, rbytes, qmp_kick, &kick);
    CHECK(qcom_qmp_step(&q) == QcomQmpOpen && w[4] == 0xffffu && w[6] == 0xffffu && kick.kicks == 1u);

    /* Bad descriptors: magic/version/box alignment/size/bounds. */
    memset(raw, 0, rbytes);
    w[0] = 0x4d41494cu;
    w[1] = 1u;
    w[13] = 0x100u;
    w[14] = 0x100u;
    w[1] = 2u;
    qcom_qmp_init(&q, w, rbytes, qmp_kick, &kick);
    CHECK(qcom_qmp_step(&q) == QcomQmpBadDescriptor);
    const struct {uint32_t box, size;} badv[8] = {
        {0x100u, 103u}, {0x101u, 0x100u}, {0x38u, 0x100u}, {0x404u, 0x100u},
        {0x3fcu, 0x100u}, {0x400u, 0x100u}, {0x100u, 0x400u}, {0x100u, 0xffffffffu},
    };
    for (unsigned variant = 0u; variant < 8u; ++variant) {
        memset(raw, 0, rbytes);
        w[0] = 0x4d41494cu;
        w[1] = 1u;
        w[13] = badv[variant].size;
        w[14] = badv[variant].box;
        qcom_qmp_init(&q, w, rbytes, qmp_kick, &kick);
        CHECK(qcom_qmp_step(&q) == QcomQmpBadDescriptor);
    }

    /* Open mailbox with message boundary lengths (heap-exact strings). */
    memset(raw, 0, rbytes);
    w[0] = 0x4d41494cu;
    w[1] = 1u;
    qmp_set_handshake(raw, 1);
    w[13] = 0x100u;
    w[14] = 0x100u;
    qcom_qmp_init(&q, w, rbytes, qmp_kick, &kick);
    CHECK(qcom_qmp_step(&q) == QcomQmpOpen);
    uint8_t *s99 = heap_bytes(100u); /* 99 chars + NUL */
    memset(s99, 'a', 99u);
    s99[99] = 0;
    kick.kicks = 0;
    CHECK(qcom_qmp_send(&q, (const char *)s99) == QcomQmpSending);
    CHECK(w[0x100u / 4u] == QCOM_QMP_MESSAGE && kick.kicks == 1u);
    const uint8_t *payload = raw + 0x100u + 4u;
    for (unsigned i = 0; i < 99u; ++i) {
        CHECK(payload[i] == 'a');
    }
    CHECK(payload[99] == 0u);
    CHECK(qcom_qmp_send(&q, (const char *)s99) == QcomQmpBusy);
    w[0x100u / 4u] = 0u;
    CHECK(qcom_qmp_step(&q) == QcomQmpOpen);
    /* 100 chars is one too long; pack 100 non-NUL bytes in an exact 100-byte heap buffer. */
    uint8_t *s100 = heap_bytes(100u);
    memset(s100, 'b', 100u);
    CHECK(qcom_qmp_send(&q, (const char *)s100) == QcomQmpTooLong);
    CHECK(w[0x100u / 4u] == 0u);
    uint8_t *s101 = heap_bytes(101u);
    memset(s101, 'c', 100u);
    s101[100] = 0;
    CHECK(qcom_qmp_send(&q, (const char *)s101) == QcomQmpTooLong);
    CHECK(w[0x100u / 4u] == 0u);
    /* Empty message: full 100-byte zero-padded payload. */
    CHECK(qcom_qmp_send(&q, "") == QcomQmpSending);
    CHECK(w[0x100u / 4u] == QCOM_QMP_MESSAGE);
    for (unsigned i = 0; i < QCOM_QMP_MESSAGE; ++i) {
        CHECK(payload[i] == 0u);
    }
    w[0x100u / 4u] = 0u;
    CHECK(qcom_qmp_step(&q) == QcomQmpOpen);
    /* Busy mailbox is not touched. */
    w[0x100u / 4u] = 0x55u;
    CHECK(qcom_qmp_send(&q, "busy") == QcomQmpBusy);
    CHECK(w[0x100u / 4u] == 0x55u);
    w[0x100u / 4u] = 0u;
    /* Abandon poisons the instance against a late AOP clear. */
    CHECK(qcom_qmp_send(&q, "x") == QcomQmpSending);
    qcom_qmp_abandon(&q);
    CHECK(q.state == QcomQmpTimedOut && w[0x100u / 4u] == QCOM_QMP_MESSAGE);
    w[0x100u / 4u] = 0u;
    CHECK(qcom_qmp_step(&q) == QcomQmpTimedOut);
    CHECK(qcom_qmp_send(&q, "y") == QcomQmpBusy);
    qcom_qmp_abandon(&q);
    free(s99);
    free(s100);
    free(s101);
    free(raw);
}

/* ------------------------------------------------------------------ ShengGpr */

static void gpr_make_reply(uint8_t *out, uint32_t capacity, uint32_t dst_port, uint32_t src_domain,
                           uint32_t token, uint32_t opcode, const uint8_t *payload, uint32_t payload_bytes)
{
    GprPacket p = {0};
    p.dst_domain = GPR_DOMAIN_APPS;
    p.src_domain = src_domain;
    p.src_port = GPR_PORT_APM;
    p.dst_port = dst_port;
    p.token = token;
    p.opcode = opcode;
    CHECK(gpr_encode(out, capacity, &p, payload, payload_bytes) == GPR_HEADER_BYTES + payload_bytes);
}

static void test_gpr_boundaries(void)
{
    if (!selected("gpr_boundaries")) {
        return;
    }
    GprPacket p = {0};
    p.dst_domain = GPR_DOMAIN_ADSP;
    p.src_domain = GPR_DOMAIN_APPS;
    p.src_port = 0x2103u;
    p.dst_port = GPR_PORT_APM;
    p.token = 0x11223344u;
    p.opcode = GPR_OP_APM_GET_SPF_STATE;
    /* Exact-capacity header encode, full round-trip. */
    uint8_t *h = heap_bytes(24u);
    CHECK(gpr_encode(h, 23u, &p, NULL, 0u) == 0u);
    CHECK(gpr_encode(h, 24u, &p, NULL, 0u) == 24u);
    CHECK(gpr_encode(h, 24u, &p, h, 1u) == 0u);
    CHECK(get32(h) == ((GPR_VERSION & 0xfu) | ((GPR_HEADER_BYTES / 4u) << 4) | (24u << 8)));
    GprPacket d;
    memset(&d, 0xff, sizeof(d));
    CHECK(gpr_decode(h, 24u, &d) == GprOk);
    CHECK(d.version == GPR_VERSION && d.header_bytes == 24u && d.size == 24u && d.payload_bytes == 0u);
    CHECK(d.dst_domain == GPR_DOMAIN_ADSP && d.src_domain == GPR_DOMAIN_APPS);
    CHECK(d.src_port == 0x2103u && d.dst_port == GPR_PORT_APM && d.token == 0x11223344u);
    CHECK(d.opcode == GPR_OP_APM_GET_SPF_STATE);
    free(h);
    /* Max payload 488 -> 512 packets; 489 rejected. */
    uint8_t payload[488];
    for (size_t i = 0; i < sizeof(payload); ++i) {
        payload[i] = (uint8_t)(i * 7u + 1u);
    }
    uint8_t *big = heap_bytes(512u);
    CHECK(gpr_encode(big, 512u, &p, payload, 488u) == 512u);
    CHECK(gpr_encode(big, 512u, &p, payload, 489u) == 0u);
    CHECK(gpr_encode(big, 512u, &p, NULL, 1u) == 0u);
    CHECK(get32(big) >> 8 == 512u);
    GprPacket dmax;
    CHECK(gpr_decode(big, 512u, &dmax) == GprOk && dmax.payload_bytes == 488u);
    CHECK(memcmp(dmax.payload, payload, 488u) == 0);
    free(big);
    /* Decode size/version/header/length boundaries. */
    uint8_t *m = heap_bytes(512u);
    for (uint32_t n = 0; n < 24u; ++n) {
        CHECK(gpr_decode(m, n, &d) == GprShort);
    }
    memset(m, 0, 64u);
    put32(m, (1u & 0xfu) | (6u << 4) | (24u << 8));
    CHECK(gpr_decode(m, 24u, &d) == GprBadVersion);
    for (uint32_t words = 0; words < 6u; ++words) {
        memset(m, 0, 64u);
        put32(m, (words << 4) | (24u << 8));
        CHECK(gpr_decode(m, 24u, &d) == GprBadHeader);
    }
    for (uint32_t words = 7u; words <= 15u; ++words) {
        uint32_t hb = words * 4u;
        memset(m, 0, 64u);
        put32(m, (GPR_VERSION & 0xfu) | (words << 4) | (hb << 8));
        CHECK(gpr_decode(m, hb, &d) == GprOk && d.header_bytes == hb && d.payload_bytes == 0u);
    }
    memset(m, 0, 64u);
    put32(m, (6u << 4) | (23u << 8));
    CHECK(gpr_decode(m, 24u, &d) == GprBadSize);
    put32(m, (6u << 4) | (25u << 8));
    CHECK(gpr_decode(m, 24u, &d) == GprBadSize);
    put32(m, (6u << 4) | (0xffffffu << 8));
    CHECK(gpr_decode(m, 24u, &d) == GprBadSize);
    /* Header with 4 payload bytes at the exact end of the heap buffer. */
    uint8_t *small = heap_bytes(28u);
    memset(small, 0, 28u);
    put32(small, (6u << 4) | (28u << 8));
    put32(small + 24, 0xdeadbeefu);
    CHECK(gpr_decode(small, 28u, &d) == GprOk && d.payload_bytes == 4u && get32(d.payload) == 0xdeadbeefu);
    /* gpr_basic_result boundaries. */
    uint32_t rop = 0, rstat = 0;
    d.opcode = GPR_OP_BASIC_RESULT;
    d.payload_bytes = 8u;
    d.payload = small + 20u;
    put32(small + 20u, 0x01020304u);
    put32(small + 24u, 0x05060708u);
    CHECK(gpr_basic_result(&d, &rop, &rstat) == 0 && rop == 0x01020304u && rstat == 0x05060708u);
    d.payload_bytes = 7u;
    CHECK(gpr_basic_result(&d, &rop, &rstat) == -1);
    d.opcode = GPR_OP_APM_SPF_STATE;
    d.payload_bytes = 8u;
    CHECK(gpr_basic_result(&d, &rop, &rstat) == -1);
    free(small);

    /* SPF probe state machine including malformed replies and retry exhaustion. */
    GprSpfProbe s;
    gpr_spf_init(&s, 0x2103u, 2u);
    uint8_t *qout = heap_bytes(24u);
    uint8_t *reply = heap_bytes(64u);
    CHECK(gpr_spf_next(&s, qout) == 24u);
    CHECK(gpr_decode(qout, 24u, &d) == GprOk);
    CHECK(d.dst_domain == GPR_DOMAIN_ADSP && d.src_domain == GPR_DOMAIN_APPS);
    CHECK(d.src_port == 0x2103u && d.dst_port == GPR_PORT_APM && d.token == 1u);
    CHECK(s.queries == 1u && s.state == SpfWaiting);
    CHECK(gpr_spf_next(&s, qout) == 0u);
    put32(reply + 24, 0u);
    /* Wrong domain/port/token/short/bad packets are ignored. */
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_MODEM, 1u, GPR_OP_APM_SPF_STATE, reply + 24, 4u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfIgnored);
    gpr_make_reply(reply, 64u, 0x9999u, GPR_DOMAIN_ADSP, 1u, GPR_OP_APM_SPF_STATE, reply + 24, 4u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfIgnored);
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_ADSP, 7u, GPR_OP_APM_SPF_STATE, reply + 24, 4u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfIgnored);
    CHECK(gpr_spf_receive(&s, reply, 10u) == SpfIgnored);
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_ADSP, 1u, GPR_OP_APM_SPF_STATE, NULL, 0u);
    CHECK(gpr_spf_receive(&s, reply, 24u) == SpfIgnored);
    /* Status 0 -> not ready, retry query token 2. */
    put32(reply + 24, 0u);
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_ADSP, 1u, GPR_OP_APM_SPF_STATE, reply + 24, 4u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfNotReady);
    CHECK(s.state == SpfIdle && s.answers == 1u && s.last_status == 0u);
    CHECK(gpr_spf_next(&s, qout) == 24u && gpr_decode(qout, 24u, &d) == GprOk && d.token == 2u);
    put32(reply + 24, 1u);
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_ADSP, 2u, GPR_OP_APM_SPF_STATE, reply + 24, 4u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfIsReady);
    CHECK(s.state == SpfReady && s.answers == 2u);
    CHECK(gpr_spf_next(&s, qout) == 0u);
    CHECK(gpr_spf_receive(&s, reply, 28u) == SpfIgnored);
    /* Basic-result error path. */
    gpr_spf_init(&s, 0x2103u, 3u);
    CHECK(gpr_spf_next(&s, qout) == 24u);
    put32(reply + 24, GPR_OP_APM_GET_SPF_STATE);
    put32(reply + 28, 5u);
    gpr_make_reply(reply, 64u, 0x2103u, GPR_DOMAIN_ADSP, 1u, GPR_OP_BASIC_RESULT, reply + 24, 8u);
    CHECK(gpr_spf_receive(&s, reply, 32u) == SpfError);
    CHECK(s.errors == 1u && s.last_status == 5u && s.state == SpfIdle);
    /* Timeout exhaustion at max_queries=1. */
    gpr_spf_init(&s, 0x2103u, 1u);
    CHECK(gpr_spf_timeout(&s) == SpfIgnored);
    CHECK(gpr_spf_next(&s, qout) == 24u);
    CHECK(gpr_spf_timeout(&s) == SpfDone && s.state == SpfGaveUp && s.timeouts == 1u);
    CHECK(gpr_spf_next(&s, qout) == 0u);
    CHECK(gpr_spf_timeout(&s) == SpfIgnored);
    gpr_spf_init(&s, 0x2103u, 0u);
    CHECK(gpr_spf_next(&s, qout) == 0u);
    /* Token wraps without UB. */
    gpr_spf_init(&s, 0x2103u, 1u);
    s.token = 0xffffffffu;
    CHECK(gpr_spf_next(&s, qout) == 24u && gpr_decode(qout, 24u, &d) == GprOk && d.token == 0u);
    free(qout);
    free(reply);
    free(m);

    /* Deterministic malformed packet decode/encode sweep with exact heap buffers. */
    uint32_t seed = 0x5454u;
    for (unsigned it = 0; it < 600u; ++it) {
        seed = seed * 1664525u + 1013904223u;
        uint32_t n = seed % 600u;
        uint8_t *buf = heap_bytes(n);
        for (uint32_t i = 0; i < n; ++i) {
            seed = seed * 1664525u + 1013904223u;
            buf[i] = (uint8_t)(seed >> 24);
        }
        if (n >= 24u && (it & 1u)) {
            put32(buf, (seed & 0xfu) | ((seed >> 4 & 0xfu) << 4) | ((seed % (n + 1u)) << 8));
        }
        GprPacket dp;
        if (gpr_decode(buf, n, &dp) == GprOk) {
            uint32_t op = 0, st = 0;
            (void)gpr_basic_result(&dp, &op, &st);
        }
        uint32_t cap = seed % 513u;
        uint8_t *out = heap_bytes(cap);
        GprPacket ep = {0};
        ep.dst_domain = seed & 0xffu;
        ep.src_domain = (seed >> 8) & 0xffu;
        ep.src_port = seed;
        ep.dst_port = seed >> 3;
        ep.token = seed >> 5;
        ep.opcode = seed >> 7;
        uint32_t pb = seed % 500u;
        if (pb <= n) {
            (void)gpr_encode(out, cap, &ep, buf, pb);
        }
        free(out);
        free(buf);
    }
}

int main(int argc, char **argv)
{
    if (argc > 1) {
        g_filter = argv[1];
    }
    test_glink_overflow();
    test_glink_fifo_alignment();
    test_glink_malformed();
    test_smem_uncached_bounds();
    test_smem_alignment();
    test_smem_alloc_error();
    test_mdt_boundaries();
    test_qmp_boundaries();
    test_gpr_boundaries();
    printf("pongpower-core-headers-asan: PASS (%d checks)\n", g_checks);
    return 0;
}
