/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "ZizhanBtProtocol.h"

typedef struct {
  uint8_t uart_out[2048];
  unsigned uart_len;
  uint8_t host_in[2048];
  unsigned host_len;
  unsigned cmd_logs;
} MockBridge;

static int mock_uart_tx(void *ctx, const uint8_t *data, unsigned len) {
  MockBridge *m = (MockBridge *)ctx;
  assert(m->uart_len + len <= sizeof(m->uart_out));
  memcpy(m->uart_out + m->uart_len, data, len);
  m->uart_len += len;
  return 1;
}

static void mock_host_rx(void *ctx, const uint8_t *data, unsigned len) {
  MockBridge *m = (MockBridge *)ctx;
  assert(m->host_len + len <= sizeof(m->host_in));
  memcpy(m->host_in + m->host_len, data, len);
  m->host_len += len;
}

static void mock_log_cmd(void *ctx, uint16_t op, uint8_t plen, int shimmed) {
  (void)op;
  (void)plen;
  (void)shimmed;
  ++((MockBridge *)ctx)->cmd_logs;
}

int main(void) {
  /* 1. SE20 non-DFS RCG planning: 115200 -> 7.3728 MHz (div=4) and 3 Mbps -> 48 MHz (div=1). */
  ZizhanBtRcgPlan p = {};
  assert(zizhan_bt_plan_rcg(0u, NULL, NULL, NULL, 0x00000000u, 16u, 115200u, &p) == 1);
  assert(p.dfs_enabled == 0 && p.level == 0);
  assert(p.rate_hz == 7372800u && p.clk_div == 4u);
  assert(p.rcg_m == 384u);
  assert(p.rcg_n == ((~15241u) & 0xffffu));
  assert(p.rcg_d == ((~15625u) & 0xffffu));
  assert(p.rcg_cfg == 0x2601u);

  assert(zizhan_bt_plan_rcg(0u, NULL, NULL, NULL, 0x00000000u, 16u, 3000000u, &p) == 1);
  assert(p.dfs_enabled == 0 && p.level == 0);
  assert(p.rate_hz == 48000000u && p.clk_div == 1u);
  assert(p.rcg_m == 4u);
  assert(p.rcg_n == ((~21u) & 0xffffu));
  assert(p.rcg_d == ((~25u) & 0xffffu));
  assert(p.rcg_cfg == 0x2601u);
  /* 32x oversampling cannot produce 96 MHz cleanly from 300 MHz dual-edge here -> rejected so caller falls back. */
  assert(zizhan_bt_plan_rcg(0u, NULL, NULL, NULL, 0u, 32u, 3000000u, &p) == 0);

  /* 2. SE20 DFS table planning: chooses exact multiple for 115200 and 3000000, rejects missing 3000000 entry. */
  uint32_t perf[8] = {0};
  uint32_t mreg[8] = {0};
  uint32_t nreg[8] = {0};
  perf[2] = 1u | (6u << 8) | (2u << 12);
  mreg[2] = 384u;
  nreg[2] = (~(15625u - 384u)) & 0xffffu;
  assert(zizhan_bt_plan_rcg(1u, perf, mreg, nreg, 0u, 16u, 115200u, &p) == 1);
  assert(p.dfs_enabled == 1 && p.level == 2 && p.rate_hz == 7372800u && p.clk_div == 4u);
  assert(zizhan_bt_plan_rcg(1u, perf, mreg, nreg, 0u, 16u, 3000000u, &p) == 0);

  perf[6] = 1u | (6u << 8) | (2u << 12);
  mreg[6] = 4u;
  nreg[6] = (~(25u - 4u)) & 0xffffu;
  assert(zizhan_bt_plan_rcg(1u, perf, mreg, nreg, 0u, 16u, 3000000u, &p) == 1);
  assert(p.dfs_enabled == 1 && p.level == 6 && p.rate_hz == 48000000u && p.clk_div == 1u);

  /* 3. EDL_CHANGE_BAUDRATE packet & NVM Tag 17 / Tag 27 fixup for 3 Mbps and 115200 fallback. */
  uint8_t edl[5] = {0};
  assert(zizhan_bt_edl_set_baud_pkt(3000000u, edl) == 5u);
  const uint8_t expect_3m[5] = {0x01u, 0x48u, 0xfcu, 0x01u, 0x0eu};
  assert(memcmp(edl, expect_3m, 5u) == 0);
  assert(zizhan_bt_edl_set_baud_pkt(115200u, edl) == 5u);
  assert(edl[4] == 0x00u);
  assert(zizhan_bt_edl_set_baud_pkt(921600u, edl) == 0u);
  assert(ZIZHAN_GENI_MANUAL_RFR_NOT_READY == 0x80000002u);
  assert(ZIZHAN_GENI_STATUS_S_ACTIVE == 0x1000u);
  assert(ZIZHAN_GENI_S_IRQ_CMD_CANCEL == 0x10u);

  /* Realistic Mix Fold 2 hpnv21g.bin header (type 4 wrapper + type 2 NVM + Tag 17 + Tag 27). */
  uint8_t nvm[64];
  memset(nvm, 0, sizeof(nvm));
  const uint32_t body_len = (12u + 6u) + (12u + 11u);
  nvm[0] = 0x04u;
  nvm[4] = 0x02u;
  nvm[5] = (uint8_t)body_len;
  /* Tag 17 @ offset 8: factory payload [0x95 (IBS bit7 set), 0x11 (3.2M), 0x22, 0x00, 0x2e, 0x00] */
  nvm[8] = 17u;
  nvm[10] = 6u;
  nvm[20] = 0x95u;
  nvm[21] = 0x11u;
  nvm[22] = 0x22u;
  nvm[24] = 0x2eu;
  /* Tag 27 @ offset 26: factory payload [0x01 (deep sleep), 0x01, ...] */
  nvm[26] = 27u;
  nvm[28] = 11u;
  nvm[38] = 0x01u;
  nvm[39] = 0x01u;

  unsigned hci_cnt = 0u, sleep_cnt = 0u;
  assert(zizhan_bt_nvm_fixup(nvm, 8u + body_len, 3000000u, &hci_cnt, &sleep_cnt) == 1);
  assert(hci_cnt == 1u && sleep_cnt == 1u);
  assert(nvm[20] == 0x15u); /* IBS bit cleared */
  assert(nvm[21] == 0x0eu); /* QCA_BAUDRATE_3000000 */
  assert(nvm[38] == 0x00u && nvm[39] == 0x01u);

  nvm[20] = 0x95u;
  nvm[38] = 0x01u;
  assert(zizhan_bt_nvm_fixup(nvm, 8u + body_len, 115200u, &hci_cnt, &sleep_cnt) == 1);
  assert(nvm[20] == 0x15u && nvm[21] == 0x00u && nvm[38] == 0x00u);

  /* 4. H4 TX shim: Broadcom VSC echo (fd3c), LE periodic adv list size (204a), err-data reporting (0c5a/0c5b), standard HCI & ACL forward. */
  MockBridge mb;
  memset(&mb, 0, sizeof(mb));
  ZizhanBtH4Tx h4;
  memset(&h4, 0, sizeof(h4));
  const ZizhanBtH4Ops ops = {&mb, mock_uart_tx, mock_host_rx, mock_log_cmd};

  const uint8_t vsc_fd3c[] = {0x01u, 0x3cu, 0xfdu, 0x04u, 0xa1u, 0xb2u, 0xc3u, 0xd4u};
  zizhan_bt_h4_feed(&h4, &ops, vsc_fd3c, sizeof(vsc_fd3c));
  assert(h4.shimmed == 1u && h4.forwarded == 0u && mb.uart_len == 0u);
  assert(mb.host_len == 38u);
  assert(mb.host_in[0] == 0x04u && mb.host_in[1] == 0x0eu && mb.host_in[4] == 0x3cu && mb.host_in[5] == 0xfdu && mb.host_in[6] == 0x00u);
  assert(mb.host_in[7] == 0xa1u && mb.host_in[10] == 0xd4u && mb.host_in[11] == 0x00u);

  mb.host_len = 0u;
  const uint8_t cmd_204a[] = {0x01u, 0x4au, 0x20u, 0x00u};
  const uint8_t cmd_0c5a[] = {0x01u, 0x5au, 0x0cu, 0x00u};
  const uint8_t cmd_reset[] = {0x01u, 0x03u, 0x0cu, 0x00u};
  const uint8_t acl_pkt[] = {0x02u, 0x40u, 0x00u, 0x03u, 0x00u, 0xdeu, 0xadu, 0xfdu};
  zizhan_bt_h4_feed(&h4, &ops, cmd_204a, sizeof(cmd_204a));
  zizhan_bt_h4_feed(&h4, &ops, cmd_0c5a, sizeof(cmd_0c5a));
  zizhan_bt_h4_feed(&h4, &ops, cmd_reset, sizeof(cmd_reset));
  zizhan_bt_h4_feed(&h4, &ops, acl_pkt, sizeof(acl_pkt));
  assert(h4.shimmed == 3u && h4.forwarded == 2u);
  assert(mb.host_len == 16u && mb.host_in[7] == 0x03u && mb.host_in[15] == 0x00u);
  assert(mb.uart_len == sizeof(cmd_reset) + sizeof(acl_pkt));

  /* 5. RX patcher across arbitrary chunk split: sets bits 2..3 on Supported Commands octet 18 only. */
  ZizhanBtRxPatch rxp = {0};
  uint8_t sup_ev[7 + 64];
  memset(sup_ev, 0, sizeof(sup_ev));
  const uint8_t head[7] = {0x04u, 0x0eu, 0x44u, 0x01u, 0x02u, 0x10u, 0x00u};
  memcpy(sup_ev, head, 7u);
  sup_ev[7 + 18] = 0x83u;
  zizhan_bt_rx_patch(&rxp, sup_ev, 10u);
  zizhan_bt_rx_patch(&rxp, sup_ev + 10u, sizeof(sup_ev) - 10u);
  assert(rxp.patched == 1u && sup_ev[7 + 18] == 0x8fu && rxp.state == 0u);

  /* 6. IBS framing: strips 0xfe/0xfd/0xfc between packets (acking 0xfd with 0xfc) while preserving 0xfd/0xfe inside payload. */
  memset(&mb, 0, sizeof(mb));
  ZizhanBtIbs ibs;
  memset(&ibs, 0, sizeof(ibs));
  const uint8_t rx_stream[] = {
      0xfeu,                                     /* SLEEP_IND */
      0xfdu,                                     /* WAKE_IND -> sends 0xfc */
      0x04u, 0x0eu, 0x04u, 0xfdu, 0xfeu, 0xfcu, 0x00u, /* H4 event containing 0xfd/0xfe/0xfc payload bytes! */
      0xfcu,                                     /* WAKE_ACK */
  };
  uint8_t clean[32] = {0};
  const unsigned k = zizhan_bt_ibs_rx(&ibs, mock_uart_tx, &mb, rx_stream, sizeof(rx_stream), clean);
  assert(ibs.sleep_ind == 1u && ibs.wake_ind == 1u && ibs.wake_ack == 1u);
  assert(ibs.acked == 1u && ibs.asleep == 0u);
  assert(mb.uart_len == 1u && mb.uart_out[0] == 0xfcu);
  const uint8_t expect_ev[7] = {0x04u, 0x0eu, 0x04u, 0xfdu, 0xfeu, 0xfcu, 0x00u};
  assert(k == 7u && memcmp(clean, expect_ev, 7u) == 0);

  /* 7. Stage 6 pairing readiness: Classic SSP, BLE LESC, LE Privacy Resolving List, and L2CAP SMP ACL
   *    frames (including 0xfc/0xfd/0xfe key material bytes) must forward 100% intact without shimming. */
  memset(&mb, 0, sizeof(mb));
  memset(&h4, 0, sizeof(h4));
  /* Classic SSP: Link Key Request Reply (0x040b, 22B), Set Connection Encryption (0x0413, 3B),
   * IO Capability Request Reply (0x042b, 9B), User Confirmation Request Reply (0x042c, 6B). */
  uint8_t ssp_lk_reply[4 + 22] = {0x01u, 0x0bu, 0x04u, 22u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u, 0x66u, 0xfcu, 0xfdu, 0xfeu};
  const uint8_t ssp_enc[4 + 3] = {0x01u, 0x13u, 0x04u, 0x03u, 0x40u, 0x00u, 0x01u};
  const uint8_t ssp_iocap[4 + 9] = {0x01u, 0x2bu, 0x04u, 0x09u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u, 0x66u, 0x01u, 0x00u, 0x03u};
  const uint8_t ssp_conf[4 + 6] = {0x01u, 0x2cu, 0x04u, 0x06u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u, 0x66u};
  /* BLE LESC & Privacy Resolving List: LE Enable Encryption (0x2019, 28B), LE LTK Reply (0x201a, 18B),
   * LE Read Local P-256 PubKey (0x2025, 0B), LE Generate DHKey (0x2026, 64B),
   * LE Add Device To Resolving List (0x2027, 39B), LE Set Address Resolution Enable (0x202d, 1B),
   * LE Set Privacy Mode (0x204e, 8B). */
  uint8_t le_enc[4 + 28] = {0x01u, 0x19u, 0x20u, 28u, 0x40u, 0x00u};
  le_enc[16] = 0xfdu;
  le_enc[17] = 0xfeu;
  uint8_t le_ltk[4 + 18] = {0x01u, 0x1au, 0x20u, 18u, 0x40u, 0x00u, 0xfcu};
  const uint8_t le_p256[4] = {0x01u, 0x25u, 0x20u, 0x00u};
  uint8_t le_dhkey[4 + 64] = {0x01u, 0x26u, 0x20u, 64u, 0xfdu, 0xfeu, 0xfcu};
  uint8_t le_rlist_add[4 + 39] = {0x01u, 0x27u, 0x20u, 39u, 0x01u, 0xaau, 0xbbu, 0xccu, 0xddu, 0xeeu, 0xffu, 0xfdu, 0xfeu};
  const uint8_t le_rlist_en[4 + 1] = {0x01u, 0x2du, 0x20u, 0x01u, 0x01u};
  const uint8_t le_priv_mode[4 + 8] = {0x01u, 0x4eu, 0x20u, 0x08u, 0x01u, 0xaau, 0xbbu, 0xccu, 0xddu, 0xeeu, 0xffu, 0x01u};
  /* L2CAP SMP Pairing Public Key ACL packet (type 0x02, 5B header + 69B L2CAP/SMP body containing 0xfc/0xfd/0xfe). */
  uint8_t smp_acl[5 + 69];
  memset(smp_acl, 0x5au, sizeof(smp_acl));
  smp_acl[0] = 0x02u;
  smp_acl[1] = 0x40u;
  smp_acl[2] = 0x20u;
  smp_acl[3] = 69u;
  smp_acl[4] = 0x00u;
  smp_acl[10] = 0xfcu;
  smp_acl[20] = 0xfdu;
  smp_acl[30] = 0xfeu;

  zizhan_bt_h4_feed(&h4, &ops, ssp_lk_reply, sizeof(ssp_lk_reply));
  zizhan_bt_h4_feed(&h4, &ops, ssp_enc, sizeof(ssp_enc));
  zizhan_bt_h4_feed(&h4, &ops, ssp_iocap, sizeof(ssp_iocap));
  zizhan_bt_h4_feed(&h4, &ops, ssp_conf, sizeof(ssp_conf));
  zizhan_bt_h4_feed(&h4, &ops, le_enc, sizeof(le_enc));
  zizhan_bt_h4_feed(&h4, &ops, le_ltk, sizeof(le_ltk));
  zizhan_bt_h4_feed(&h4, &ops, le_p256, sizeof(le_p256));
  zizhan_bt_h4_feed(&h4, &ops, le_dhkey, sizeof(le_dhkey));
  zizhan_bt_h4_feed(&h4, &ops, le_rlist_add, sizeof(le_rlist_add));
  zizhan_bt_h4_feed(&h4, &ops, le_rlist_en, sizeof(le_rlist_en));
  zizhan_bt_h4_feed(&h4, &ops, le_priv_mode, sizeof(le_priv_mode));
  zizhan_bt_h4_feed(&h4, &ops, smp_acl, sizeof(smp_acl));

  const unsigned expect_pair_len =
      (unsigned)(sizeof(ssp_lk_reply) + sizeof(ssp_enc) + sizeof(ssp_iocap) + sizeof(ssp_conf) +
                 sizeof(le_enc) + sizeof(le_ltk) + sizeof(le_p256) + sizeof(le_dhkey) +
                 sizeof(le_rlist_add) + sizeof(le_rlist_en) + sizeof(le_priv_mode) + sizeof(smp_acl));
  assert(h4.shimmed == 0u && h4.forwarded == 12u && mb.host_len == 0u);
  assert(mb.uart_len == expect_pair_len);
  assert(memcmp(mb.uart_out + expect_pair_len - sizeof(smp_acl), smp_acl, sizeof(smp_acl)) == 0);

  /* Inbound SMP ACL frame over IBS with 0xfc/0xfd/0xfe key bytes must not trigger spurious WAKE_ACK or byte loss. */
  memset(&mb, 0, sizeof(mb));
  memset(&ibs, 0, sizeof(ibs));
  uint8_t smp_rx_clean[128] = {0};
  const unsigned smp_rx_n = zizhan_bt_ibs_rx(&ibs, mock_uart_tx, &mb, smp_acl, sizeof(smp_acl), smp_rx_clean);
  assert(smp_rx_n == sizeof(smp_acl));
  assert(memcmp(smp_rx_clean, smp_acl, sizeof(smp_acl)) == 0);
  assert(ibs.wake_ind == 0u && ibs.sleep_ind == 0u && ibs.wake_ack == 0u && mb.uart_len == 0u);

  /* 8. K-P0-02 regression: GENI 32-bit RX FIFO pops (including RX_LAST 1..3 byte partial words) drained
   *    across arbitrary non-4-byte-aligned cap chunks must reconstruct 100% of bytes with zero drops. */
  {
    uint8_t expected[1037];
    for (unsigned i = 0u; i < sizeof(expected); ++i) {
      expected[i] = (uint8_t)((i * 131u + 0x5du) & 0xffu);
    }
    /* Encode expected[] into irregular GENI FIFO bursts of 1..61 bytes (exercising RX_LAST=1,2,3 and full words). */
    uint32_t fifo_words[512];
    unsigned fifo_valid[512];
    unsigned nw = 0u, pos = 0u, burst_seq = 0u;
    static const unsigned kBursts[] = {3u, 61u, 1u, 18u, 64u, 2u, 7u, 512u > 64u ? 59u : 15u, 4u, 29u};
    while (pos < sizeof(expected)) {
      unsigned blen = kBursts[burst_seq++ % (sizeof(kBursts) / sizeof(kBursts[0]))];
      if (pos + blen > sizeof(expected)) {
        blen = (unsigned)(sizeof(expected) - pos);
      }
      const uint32_t raw_wc = (blen + 3u) / 4u;
      const unsigned rem_b = blen % 4u;
      const uint32_t st = raw_wc | (rem_b ? (ZIZHAN_GENI_RX_STATUS_LAST | (rem_b << 28)) : 0u);
      assert(zizhan_bt_rx_poll_words(st) == raw_wc);
      for (uint32_t w = 0u; w < raw_wc; ++w) {
        uint32_t word = 0u;
        const unsigned valid = zizhan_bt_rx_word_valid(st, w, raw_wc);
        assert(pos + valid <= sizeof(expected));
        for (unsigned b = 0u; b < valid; ++b) {
          word |= (uint32_t)expected[pos++] << (8u * b);
        }
        fifo_words[nw] = word;
        fifo_valid[nw] = valid;
        ++nw;
      }
    }
    /* Corrupt/all-ones status register is safely clamped to ZIZHAN_GENI_RX_MAX_WORDS_PER_POLL. */
    assert(zizhan_bt_rx_poll_words(0xffffffffu) == ZIZHAN_GENI_RX_MAX_WORDS_PER_POLL);

    /* Replay with odd caller cap sizes (1, 2, 3, 5, 7, 13, 512) that constantly split 32-bit FIFO words. */
    static const unsigned kCaps[] = {512u, 1u, 2u, 3u, 5u, 7u, 13u, 17u};
    ZizhanBtRxFifo rxf;
    zizhan_bt_rx_fifo_reset(&rxf);
    uint8_t actual[sizeof(expected)];
    memset(actual, 0, sizeof(actual));
    unsigned out_pos = 0u, wi = 0u, ci = 0u;
    while (out_pos < sizeof(expected)) {
      unsigned cap = kCaps[ci++ % (sizeof(kCaps) / sizeof(kCaps[0]))];
      if (out_pos + cap > sizeof(expected)) {
        cap = (unsigned)(sizeof(expected) - out_pos);
      }
      unsigned got = zizhan_bt_rx_fifo_drain_carry(&rxf, actual + out_pos, cap);
      while (got < cap && wi < nw) {
        got += zizhan_bt_rx_fifo_push_word(&rxf, fifo_words[wi], fifo_valid[wi],
                                           actual + out_pos + got, cap - got);
        ++wi;
      }
      assert(got > 0u && got <= cap);
      out_pos += got;
    }
    assert(wi == nw);
    assert(rxf.rem_len == 0u && rxf.rem_at == 0u);
    assert(memcmp(actual, expected, sizeof(expected)) == 0);

    /* Resetting on stop_rx_fifo() / baud switch discards stale carry bytes cleanly. */
    uint8_t one = 0u;
    assert(zizhan_bt_rx_fifo_push_word(&rxf, 0xddccbbaau, 4u, &one, 1u) == 1u);
    assert(one == 0xaau && rxf.rem_len == 3u);
    zizhan_bt_rx_fifo_reset(&rxf);
    assert(zizhan_bt_rx_fifo_drain_carry(&rxf, &one, 1u) == 0u);
  }

  /* 9. DU-212: 20-cycle IBS deep-sleep/wake HCI resync + malformed/truncated H4 packet fuzz */
  {
    MockBridge mb2;
    memset(&mb2, 0, sizeof(mb2));
    ZizhanBtIbs ibs2;
    memset(&ibs2, 0, sizeof(ibs2));
    const uint8_t wake_ev[] = {0x04u, 0x0eu, 0x04u, 0x01u, 0x03u, 0x0cu, 0x00u};
    for (unsigned cyc = 0u; cyc < 20u; ++cyc) {
      uint8_t stream[16];
      stream[0] = 0xfeu; /* SLEEP_IND */
      stream[1] = 0xfdu; /* WAKE_IND */
      memcpy(stream + 2, wake_ev, sizeof(wake_ev));
      stream[2 + sizeof(wake_ev)] = 0xfcu; /* WAKE_ACK */
      uint8_t out_clean[16] = {0};
      mb2.uart_len = 0u;
      unsigned n = zizhan_bt_ibs_rx(&ibs2, mock_uart_tx, &mb2, stream, 3u + (unsigned)sizeof(wake_ev), out_clean);
      assert(n == sizeof(wake_ev));
      assert(memcmp(out_clean, wake_ev, sizeof(wake_ev)) == 0);
      assert(mb2.uart_len == 1u && mb2.uart_out[0] == 0xfcu);
    }
    assert(ibs2.sleep_ind == 20u && ibs2.wake_ind == 20u && ibs2.wake_ack == 20u && ibs2.acked == 1u && ibs2.asleep == 0u);

    /* Fuzz malformed/unknown packet types and byte-by-byte truncated H4 TX frames without OOB */
    ZizhanBtH4Tx fuzz_h4;
    memset(&fuzz_h4, 0, sizeof(fuzz_h4));
    memset(&mb2, 0, sizeof(mb2));
    const ZizhanBtH4Ops fops = {&mb2, mock_uart_tx, mock_host_rx, mock_log_cmd};
    const uint8_t junk[] = {0x00u, 0x05u, 0xffu, 0x01u, 0x03u, 0x0cu, 0x00u};
    for (unsigned i = 0u; i < sizeof(junk); ++i) {
      zizhan_bt_h4_feed(&fuzz_h4, &fops, junk + i, 1u);
    }
    /* Max 255-byte H4 event RX patcher chunk-by-chunk must never overflow */
    ZizhanBtRxPatch fuzz_rxp;
    memset(&fuzz_rxp, 0, sizeof(fuzz_rxp));
    uint8_t max_ev[3u + 255u];
    max_ev[0] = 0x04u;
    max_ev[1] = 0x3eu; /* LE Meta Event */
    max_ev[2] = 255u;
    memset(max_ev + 3, 0x5au, 255u);
    for (unsigned off = 0u; off < sizeof(max_ev); off += 7u) {
      unsigned chunk = (off + 7u <= sizeof(max_ev)) ? 7u : ((unsigned)sizeof(max_ev) - off);
      zizhan_bt_rx_patch(&fuzz_rxp, max_ev + off, chunk);
    }
    assert(fuzz_rxp.state == 0u);
  }

  /* 10. DU-298: 1,000-packet mixed BLE HCI Event + ACL fragmentation & IBS interleave fuzz */
  {
    MockBridge mb3;
    ZizhanBtIbs ibs3;
    ZizhanBtRxPatch rxp3;
    memset(&mb3, 0, sizeof(mb3));
    memset(&ibs3, 0, sizeof(ibs3));
    memset(&rxp3, 0, sizeof(rxp3));

    unsigned total_ev = 0u, total_acl = 0u;
    static const unsigned kFrags[4] = {1u, 3u, 7u, 19u};
    for (unsigned pkt = 0u; pkt < 1000u; ++pkt) {
      uint8_t wire[128];
      uint8_t expect[128];
      unsigned wlen = 0u, elen = 0u;

      if ((pkt & 3u) == 0u) {
        wire[wlen++] = 0xfeu; /* SLEEP_IND between frames */
        wire[wlen++] = 0xfdu; /* WAKE_IND -> must emit 0xfc */
      }
      if ((pkt & 1u) == 0u) {
        /* BLE LE Meta Event (0x04 0x3e plen ...) containing 0xfc/0xfd/0xfe payload bytes */
        const unsigned plen = 4u + (pkt % 48u);
        expect[0] = 0x04u;
        expect[1] = 0x3eu;
        expect[2] = (uint8_t)plen;
        for (unsigned j = 0u; j < plen; ++j) {
          expect[3u + j] = (j % 5u == 0u) ? (uint8_t)(0xfcu + (j % 3u)) : (uint8_t)((pkt + j) & 0xffu);
        }
        elen = 3u + plen;
        ++total_ev;
      } else {
        /* BLE ACL Data packet (0x02 handle_lo handle_hi len_lo len_hi ...) */
        const unsigned dlen = 5u + (pkt % 64u);
        expect[0] = 0x02u;
        expect[1] = 0x40u;
        expect[2] = 0x20u;
        expect[3] = (uint8_t)(dlen & 0xffu);
        expect[4] = (uint8_t)(dlen >> 8);
        for (unsigned j = 0u; j < dlen; ++j) {
          expect[5u + j] = (uint8_t)((pkt * 13u + j) & 0xffu);
        }
        elen = 5u + dlen;
        ++total_acl;
      }
      memcpy(wire + wlen, expect, elen);
      wlen += elen;
      if ((pkt & 3u) == 0u) {
        wire[wlen++] = 0xfcu; /* WAKE_ACK */
      }

      /* Feed through IBS in odd fragments and verify 100% byte-exact reassembly + RX patcher safety */
      uint8_t clean_buf[128];
      unsigned clean_len = 0u;
      const unsigned fsz = kFrags[pkt & 3u];
      for (unsigned off = 0u; off < wlen; off += fsz) {
        unsigned chunk = (off + fsz <= wlen) ? fsz : (wlen - off);
        mb3.uart_len = 0u;
        unsigned got = zizhan_bt_ibs_rx(&ibs3, mock_uart_tx, &mb3, wire + off, chunk, clean_buf + clean_len);
        assert(clean_len + got <= sizeof(clean_buf));
        clean_len += got;
      }
      assert(clean_len == elen);
      assert(memcmp(clean_buf, expect, elen) == 0);
      zizhan_bt_rx_patch(&rxp3, clean_buf, clean_len);
    }
    assert(total_ev == 500u && total_acl == 500u);
    assert(ibs3.sleep_ind == 250u && ibs3.wake_ind == 250u && ibs3.wake_ack == 250u);
    assert(rxp3.state == 0u);
  }

  /* 10. Phase 59 BT-3 regression: oversized ACL (> sizeof(h4.pkt)) and BT 5.2 ISO (0x05)
   *     carrying embedded 0x01 vendor-opcode bytes MUST pass through intact without
   *     desync or forged Command Complete events. */
  {
    MockBridge mb4;
    memset(&mb4, 0, sizeof(mb4));
    ZizhanBtH4Tx h4_big;
    memset(&h4_big, 0, sizeof(h4_big));
    const ZizhanBtH4Ops ops4 = {&mb4, mock_uart_tx, mock_host_rx, mock_log_cmd};

    uint8_t big_acl[5u + 1400u];
    big_acl[0] = 0x02u;
    big_acl[1] = 0x40u;
    big_acl[2] = 0x20u;
    big_acl[3] = (uint8_t)(1400u & 0xffu);
    big_acl[4] = (uint8_t)(1400u >> 8);
    for (unsigned j = 0u; j < 1400u; ++j) {
      big_acl[5u + j] = (uint8_t)((j * 7u) & 0xffu);
    }
    /* Embed a fake vendor HCI cmd (OGF 0x3f) inside the ACL payload */
    big_acl[5u + 20u] = 0x01u;
    big_acl[5u + 21u] = 0x01u;
    big_acl[5u + 22u] = 0xfcu;
    big_acl[5u + 23u] = 0x02u;
    big_acl[5u + 24u] = 0xdeu;
    big_acl[5u + 25u] = 0xadu;

    uint8_t iso_pkt[5u + 24u];
    iso_pkt[0] = 0x05u;
    iso_pkt[1] = 0x01u;
    iso_pkt[2] = 0x20u;
    iso_pkt[3] = 24u;
    iso_pkt[4] = 0x00u;
    memset(iso_pkt + 5u, 0x33u, 24u);
    iso_pkt[5u + 4u] = 0x01u;
    iso_pkt[5u + 5u] = 0x4au;
    iso_pkt[5u + 6u] = 0x20u;
    iso_pkt[5u + 7u] = 0x00u;

    /* Follow immediately with a real HCI vendor cmd that MUST still be shimmed cleanly. */
    const uint8_t real_vsc[] = {0x01u, 0x01u, 0xfcu, 0x01u, 0x42u};

    /* Feed in small odd chunks to stress passthrough_rem boundary */
    for (unsigned off = 0u; off < sizeof(big_acl); off += 37u) {
      unsigned take = (off + 37u <= sizeof(big_acl)) ? 37u : (unsigned)(sizeof(big_acl) - off);
      zizhan_bt_h4_feed(&h4_big, &ops4, big_acl + off, take);
    }
    assert(h4_big.passthrough_rem == 0u && h4_big.have == 0u);
    assert(h4_big.shimmed == 0u && mb4.host_len == 0u);
    assert(mb4.uart_len == sizeof(big_acl));
    assert(memcmp(mb4.uart_out, big_acl, sizeof(big_acl)) == 0);

    zizhan_bt_h4_feed(&h4_big, &ops4, iso_pkt, sizeof(iso_pkt));
    assert(h4_big.have == 0u && h4_big.shimmed == 0u && mb4.host_len == 0u);
    assert(mb4.uart_len == sizeof(big_acl) + sizeof(iso_pkt));
    assert(memcmp(mb4.uart_out + sizeof(big_acl), iso_pkt, sizeof(iso_pkt)) == 0);

    zizhan_bt_h4_feed(&h4_big, &ops4, real_vsc, sizeof(real_vsc));
    assert(h4_big.shimmed == 1u && mb4.host_len == 38u);
  }

  printf("PASS bt-hci-shim\n");
  return 0;
}
