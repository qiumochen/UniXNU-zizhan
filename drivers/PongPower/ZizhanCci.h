/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* CAM-01 prerequisite: CCI (camera control I2C) register read, polled (host tested, not wired into the kernel yet).
 * Linux drivers/i2c/busses/i2c-qcom-cci.c (cci_v2: 2 masters, queues 64/16 words) and camcc-sm8450.c:
 * every clock the CCI needs can run from the 19.2 MHz XO (no camera PLL): slow AHB RCG 0x10034, CAMNOC AXI RCG
 * 0x13194, CCI1 RCG 0x13148; branches CPAS AHB 0x13164, CAMNOC AXI 0x131ac, core AHB 0x131f0 (halt-delay),
 * CCI1 0x13160; all under titan_top_gdsc. CCI1 sits at 0xac16000; the front IMX596 is on master 0.
 * A sensor register read is a write of the 16-bit register address (queue 0) then a read (queue 1); CCI has no
 * repeated start, Sony sensors accept the stop in between. */
#ifndef ZIZHAN_CCI_H
#define ZIZHAN_CCI_H
#include <stdint.h>
#include "ZizhanCamCc.h"

enum { ZizhanCciOk = 0, ZizhanCciArgument, ZizhanCciTimeout, ZizhanCciNack, ZizhanCciError, ZizhanCciLength, ZizhanCciClock };
enum { ZizhanCciBase1 = 0x0ac16000u };

/* CAM_CC part: GDSC, then the XO roots, then the branches (core AHB is halt-delay: enable only, no poll).
 * cci_rcg/cci_cbcr: CCI0 0x1312c/0x13144, CCI1 0x13148/0x13160.
 * Unwinds every newly enabled branch, core AHB bit, and GDSC in strict reverse order on partial failure. */
static inline int zizhan_cci_clocks_on_for(const ZizhanCamCcOps *c, uint32_t cci_rcg, uint32_t cci_cbcr) {
  if (!c || !c->read || !c->write || !c->pause_us || !c->polls) {
    return ZizhanCciClock;
  }
  const uint32_t rcgs[3] = {0x10034u, 0x13194u, cci_rcg};
  const uint32_t branches[3] = {0x13164u, 0x131acu, cci_cbcr};
  const int had_gdsc = (c->read(c->context, ZizhanCamCcTitanGdscr) & 0x80000000u) != 0u;
  const int had_core_ahb = (c->read(c->context, 0x131f0u) & 1u) != 0u;
  int had_branch[3] = {0, 0, 0};
  for (unsigned i = 0; i < 3u; ++i) {
    had_branch[i] = (c->read(c->context, branches[i]) & 1u) != 0u;
  }

  if (zizhan_camcc_gdsc(c, ZizhanCamCcTitanGdscr, 1)) {
    if (!had_gdsc) {
      (void)zizhan_camcc_gdsc(c, ZizhanCamCcTitanGdscr, 0);
    }
    return ZizhanCciClock;
  }
  for (unsigned i = 0; i < 3u; ++i) {
    if (zizhan_camcc_rcg_xo(c, rcgs[i])) {
      if (!had_gdsc) {
        (void)zizhan_camcc_gdsc(c, ZizhanCamCcTitanGdscr, 0);
      }
      return ZizhanCciClock;
    }
  }
  c->write(c->context, 0x131f0u, c->read(c->context, 0x131f0u) | 1u);
  for (unsigned i = 0; i < 3u; ++i) {
    if (zizhan_camcc_branch(c, branches[i], 1)) {
      for (unsigned j = i + 1u; j-- > 0u;) {
        if (!had_branch[j]) {
          (void)zizhan_camcc_branch(c, branches[j], 0);
        }
      }
      if (!had_core_ahb) {
        c->write(c->context, 0x131f0u, c->read(c->context, 0x131f0u) & ~1u);
      }
      if (!had_gdsc) {
        (void)zizhan_camcc_gdsc(c, ZizhanCamCcTitanGdscr, 0);
      }
      return ZizhanCciClock;
    }
  }
  return ZizhanCciOk;
}
static inline int zizhan_cci_clocks_off_for(const ZizhanCamCcOps *c, uint32_t cci_cbcr) {
  if (!c || !c->read || !c->write || !c->pause_us || !c->polls) {
    return ZizhanCciClock;
  }
  const uint32_t branches_rev[3] = {cci_cbcr, 0x131acu, 0x13164u};
  int first_err = ZizhanCciOk;
  for (unsigned i = 0; i < 3u; ++i) {
    if (zizhan_camcc_branch(c, branches_rev[i], 0) && first_err == ZizhanCciOk) {
      first_err = ZizhanCciClock;
    }
  }
  c->write(c->context, 0x131f0u, c->read(c->context, 0x131f0u) & ~1u);
  if (zizhan_camcc_gdsc(c, ZizhanCamCcTitanGdscr, 0) && first_err == ZizhanCciOk) {
    first_err = ZizhanCciClock;
  }
  return first_err;
}
static inline int zizhan_cci_clocks_on(const ZizhanCamCcOps *c) { return zizhan_cci_clocks_on_for(c, 0x13148u, 0x13160u); }

typedef ZizhanCamCcOps ZizhanCciOps;   /* same read/write/pause/poll shape, offsets relative to the CCI base */

static inline int zizhan_cci_wait(const ZizhanCciOps *o, uint32_t done_mask, uint32_t nack_mask, uint32_t err_mask) {
  if (!o || !o->read || !o->write || !o->pause_us) {
    return ZizhanCciArgument;
  }
  for (unsigned i = 0u; ; ++i) {
    const uint32_t st = o->read(o->context, 0xc0c);          /* IRQ_STATUS_0 */
    if (st) {
      o->write(o->context, 0xc08, st);
      o->write(o->context, 0xc00, 1);
    }   /* IRQ_CLEAR_0, GLOBAL_CLEAR */
    if (st & nack_mask) {
      return ZizhanCciNack;
    }
    if (st & err_mask) {
      return ZizhanCciError;
    }
    if (st & done_mask) {
      return ZizhanCciOk;
    }
    if (i >= o->polls) {
      break;
    }
    o->pause_us(o->context, 10);
  }
  return ZizhanCciTimeout;
}

/* Reset the controller, then master m standard mode (100 kHz) timings for a 19.2 MHz CCI clock. */
static inline int zizhan_cci_reset_init_m(const ZizhanCciOps *o, unsigned m) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || m > 1u) {
    return ZizhanCciArgument;
  }
  const uint32_t stale = o->read(o->context, 0xc0c);
  if (stale) {
    o->write(o->context, 0xc08, stale);
    o->write(o->context, 0xc00, 1);
  }
  o->write(o->context, 0xc04, 0x7fffffffu & (0x00111111u | 0x07000000u | 0x18000ee6u | 0x60ee6000u));   /* IRQ_MASK_0, both masters */
  o->write(o->context, 0x004, 0x0f73f3f7u);                  /* RESET_CMD */
  const int rc = zizhan_cci_wait(o, 1u << 24, 0, 0);
  if (rc) {
    return rc;
  }
  const uint32_t b = 0x100u * m;
  o->write(o->context, b + 0x100, 78u << 16 | 114u);         /* SCL_CTL thigh/tlow */
  o->write(o->context, b + 0x104, 28u << 16 | 28u);          /* SDA_CTL_0 tsu_sto/tsu_sta */
  o->write(o->context, b + 0x108, 10u << 16 | 77u);          /* SDA_CTL_1 thd_dat/thd_sta */
  o->write(o->context, b + 0x10c, 118u);                     /* SDA_CTL_2 tbuf */
  o->write(o->context, b + 0x110, 1u << 8 | 6u << 4 | 1u);   /* MISC_CTL stretch, trdhld, tsp */
  return ZizhanCciOk;
}
static inline int zizhan_cci_reset_init(const ZizhanCciOps *o) { return zizhan_cci_reset_init_m(o, 0); }

/* Drain bounded residual words from master m's READ_DATA FIFO (<= 16 words). */
static inline uint32_t zizhan_cci_drain_rx_m(const ZizhanCciOps *o, unsigned m) {
  if (!o || !o->read || m > 1u) {
    return 0u;
  }
  const uint32_t words = o->read(o->context, 0x11cu + 0x100u * m);
  const uint32_t drain = (words > 16u) ? 16u : words;
  for (uint32_t d = 0u; d < drain; ++d) {
    (void)o->read(o->context, 0x118u + 0x100u * m);
  }
  return drain;
}

/* Recover master m after a bus timeout, NACK, or FIFO desync: drain RX FIFO + reset/re-init. */
static inline int zizhan_cci_recover_m(const ZizhanCciOps *o, unsigned m) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || m > 1u) {
    return ZizhanCciArgument;
  }
  (void)zizhan_cci_drain_rx_m(o, m);
  return zizhan_cci_reset_init_m(o, m);
}

/* IRQ_STATUS_0 bits per master (i2c-qcom-cci.c): RD_DONE 0/12, Q0 report 4/16, Q1 report 8/20, NACK Q0 27/29, Q1 28/30,
 * other errors 0xee6 / 0xee6000. */
static inline int zizhan_cci_run_m(const ZizhanCciOps *o, unsigned m, unsigned queue, uint32_t done_mask) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || m > 1u || queue > 1u) {
    return ZizhanCciArgument;
  }
  const uint32_t nack = m ? (queue ? (1u << 30) : (1u << 29)) : (queue ? (1u << 28) : (1u << 27));
  const uint32_t err_mask = m ? 0x00ee6000u : 0x00000ee6u;
  const uint32_t stale = o->read(o->context, 0xc0c) & (done_mask | nack | err_mask);
  if (stale) {
    o->write(o->context, 0xc08, stale);
    o->write(o->context, 0xc00, 1);
  }
  const uint32_t q = 0x200u * m + 0x100u * queue;
  const uint32_t cur = o->read(o->context, 0x304 + q);       /* CUR_WORD_CNT */
  o->write(o->context, 0x300 + q, cur);                      /* EXEC_WORD_CNT */
  o->write(o->context, 0x008, 1u << (m * 2u + queue));       /* QUEUE_START */
  return zizhan_cci_wait(o, done_mask, nack, err_mask);
}

/* Read len (1..11) bytes at a 16-bit register of a 7-bit slave on master m. */
static inline int zizhan_cci_read16_m(const ZizhanCciOps *o, unsigned m, uint8_t addr7, uint16_t reg, uint8_t *buf, unsigned len) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || !buf || addr7 > 0x7fu || m > 1u) {
    return ZizhanCciArgument;
  }
  if (len < 1u || len > 11u) {
    return ZizhanCciLength;
  }
  const uint32_t q0 = 0x310u + 0x200u * m, q1 = q0 + 0x100u;
  o->write(o->context, q0, 1u | (uint32_t)addr7 << 4);
  o->write(o->context, q0, 9u | 2u << 4 | (uint32_t)(reg >> 8) << 8 | (uint32_t)(reg & 0xffu) << 16);
  o->write(o->context, q0, 8u | 1u << 8);
  int rc = zizhan_cci_run_m(o, m, 0, m ? (1u << 16) : (1u << 4));
  if (rc) {
    return rc;
  }
  o->write(o->context, q1, 1u | (uint32_t)addr7 << 4);
  o->write(o->context, q1, 10u | (uint32_t)len << 4);
  rc = zizhan_cci_run_m(o, m, 1, m ? (1u << 12) : (1u << 0));
  if (rc) {
    (void)zizhan_cci_drain_rx_m(o, m);
    return rc;
  }
  const uint32_t words = o->read(o->context, 0x11c + 0x100u * m);   /* READ_BUF_LEVEL */
  if (words != len / 4u + 1u) {
    (void)zizhan_cci_drain_rx_m(o, m);
    return ZizhanCciLength;
  }
  unsigned index = 0u;
  int first = 1;
  for (uint32_t w = 0u; w < words; ++w) {
    const uint32_t v = o->read(o->context, 0x118 + 0x100u * m);     /* READ_DATA: first byte is the slave id echo */
    for (unsigned b = 0u; b < 4u && index < len; ++b) {
      if (first) {
        first = 0;
        continue;
      }
      buf[index++] = (uint8_t)(v >> (8u * b));
    }
  }
  return ZizhanCciOk;
}
static inline int zizhan_cci_read16(const ZizhanCciOps *o, uint8_t addr7, uint16_t reg, uint8_t *buf, unsigned len) {
  return zizhan_cci_read16_m(o, 0, addr7, reg, buf, len);
}

/* Write a single 8-bit value to an 8-bit register of a 7-bit slave on master m (e.g. DW9800V VCM 0x0c). */
static inline int zizhan_cci_write8_u8_m(const ZizhanCciOps *o, unsigned m, uint8_t addr7, uint8_t reg, uint8_t val) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || addr7 > 0x7fu || m > 1u) {
    return ZizhanCciArgument;
  }
  const uint32_t q0 = 0x310u + 0x200u * m;
  o->write(o->context, q0, 1u | ((uint32_t)addr7 << 4));
  o->write(o->context, q0, 9u | (2u << 4) | ((uint32_t)reg << 8) | ((uint32_t)val << 16));
  o->write(o->context, q0, 8u | (1u << 8));
  return zizhan_cci_run_m(o, m, 0, m ? (1u << 16) : (1u << 4));
}

/* Write a single 8-bit value to a 16-bit register of a 7-bit slave on master m (i2c-qcom-cci.c cci_i2c_write). */
static inline int zizhan_cci_write16_u8_m(const ZizhanCciOps *o, unsigned m, uint8_t addr7, uint16_t reg, uint8_t val) {
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || addr7 > 0x7fu || m > 1u) {
    return ZizhanCciArgument;
  }
  const uint32_t q0 = 0x310u + 0x200u * m;
  o->write(o->context, q0, 1u | ((uint32_t)addr7 << 4));
  o->write(o->context, q0, 9u | (3u << 4) | ((uint32_t)(reg >> 8) << 8) | ((uint32_t)(reg & 0xffu) << 16) | ((uint32_t)val << 24));
  o->write(o->context, q0, 8u | (1u << 8));
  return zizhan_cci_run_m(o, m, 0, m ? (1u << 16) : (1u << 4));
}

typedef struct { uint16_t reg; uint8_t val; } ZizhanCciReg8;
static inline int zizhan_cci_write16_table_m(const ZizhanCciOps *o, unsigned m, uint8_t addr7,
                                             const ZizhanCciReg8 *tbl, unsigned count, unsigned *done_out) {
  if (done_out) {
    *done_out = 0u;
  }
  if (!o || !o->read || !o->write || !o->pause_us || !o->polls || addr7 > 0x7fu || m > 1u) {
    return ZizhanCciArgument;
  }
  if (!tbl && count) {
    return ZizhanCciArgument;
  }
  for (unsigned i = 0u; i < count; ++i) {
    const int rc = zizhan_cci_write16_u8_m(o, m, addr7, tbl[i].reg, tbl[i].val);
    if (rc) {
      return rc;
    }
    if (done_out) {
      *done_out = i + 1u;
    }
    if (tbl[i].reg == 0x0103u && (tbl[i].val & 1u)) {
      o->pause_us(o->context, 1000);   /* sensor SW reset settle */
    }
  }
  return ZizhanCciOk;
}
#endif
