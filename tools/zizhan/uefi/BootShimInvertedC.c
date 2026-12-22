/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * M4 ESP A' Inverted BootShim freestanding C helpers:
 *   1. zizhan_sdam_check_and_clear(): one-shot PMIC sdam@7100 offset 0x54
 *      (0xA5 from reboot-to-ipados.sh or 0x5A from zizhan-bootshim-policy.h)
 *      over the SM8475 SPMI v7 PMIC arbiter (BootResetCore.h constants).
 *      Strictly enforces clear-before-jump: writes 0x00 and reads back 0x00
 *      BEFORE returning 1; any unexpected byte, SPMI error, owner mismatch,
 *      or clear failure returns 0 -> 0 ms fallback to stock Android.
 *   2. pong_fdt_set_initrd(): hardened bounds-checked ABL FDT /chosen
 *      linux,initrd-start/end patcher for Stage-1 kernel-less PONGFAT1.
 *   3. pong_record_direct(): records stock Android handoff metadata at
 *      0xA75FF000 before /chosen initrd is redirected to PONGFAT1.
 *
 * Freestanding C11, zero libc, zero mutable cache-visible globals on target,
 * and 100% host-testable under ASan/UBSan with -DZIZHAN_BOOTSHIM_HOST_TEST=1.
 */
#include <stdint.h>

#include "BootResetCore.h"

#define ZIZHAN_SPMI_CORE_BASE       0x0C400000ULL
#define ZIZHAN_SPMI_CNFG_BASE       0x0C42D000ULL
#define ZIZHAN_SPMI_OBSRVR_BASE     0x0C440000ULL
#define ZIZHAN_SPMI_CHNLS_BASE      0x0C500000ULL
#define ZIZHAN_SPMI_EE              0u

#define ZIZHAN_SDAM_TRIGGER_CELL    0x54u
#define ZIZHAN_SDAM_MAGIC_NONE      0x00u
#define ZIZHAN_SDAM_MAGIC_REBOOT_SH 0xA5u
#define ZIZHAN_SDAM_MAGIC_POLICY    0x5Au

#define FDT_MAGIC                   0xD00DFEEDu
#define FDT_HEADER_SIZE             40u
#define FDT_MAX_TOTALSIZE           0x200000u
#define FDT_BEGIN_NODE              1u
#define FDT_END_NODE                2u
#define FDT_PROP                    3u
#define FDT_NOP                     4u
#define FDT_END                     9u

#define PONG_DIRECT_MAGIC           0x5A5A414E44524431ULL /* "ZZANDRD1" */

#ifdef ZIZHAN_BOOTSHIM_HOST_TEST
uint64_t pong_direct_record_host[8];
unsigned pong_fdt_host_cleans;
unsigned pong_fdt_host_dsbs;
void (*zizhan_host_spmi_on_write)(volatile uint32_t *obsrvr, uint32_t apid, uint8_t cell, uint8_t val);
#define PONG_DIRECT_RECORD pong_direct_record_host
#else
#define PONG_DIRECT_RECORD ((volatile uint64_t *)0xA75FF000ULL)
#endif

/*
 * Check PMIC sdam@7100 cell 0x54 via SPMI v7 arbiter and atomically clear it
 * to 0x00 with read-back verification BEFORE returning 1 (enter UEFI).
 * Returns 0 on normal boot (0x00), unknown value, SPMI unavailable, owner
 * mismatch, write error, or stuck non-zero read-back -> strict 0 ms Android.
 */
int zizhan_sdam_check_and_clear_arb (
  volatile uint32_t *core,
  volatile uint32_t *cnfg,
  volatile uint32_t *obsrvr,
  volatile uint32_t *chnls,
  uint8_t ee
) {
  struct br_arbiter arb;
  struct br_found   found;
  uint8_t           val = 0u;
  uint8_t           after = 0xFFu;

  if (core == 0 || cnfg == 0 || obsrvr == 0 || chnls == 0) {
    return 0;
  }

  arb.core = core;
  arb.cnfg = cnfg;
  arb.ee   = ee;

  if (br_find (&arb, &found) != 0) {
    return 0;
  }
  if (found.apid < 0 || found.owner != (int)ee) {
    return 0;
  }
  if (br_read8 (obsrvr, &arb, found.apid, ZIZHAN_SDAM_TRIGGER_CELL, &val) != 0) {
    return 0;
  }
  if (val != ZIZHAN_SDAM_MAGIC_REBOOT_SH && val != ZIZHAN_SDAM_MAGIC_POLICY) {
    /* 0x00 normal boot or any unrecognized byte: zero writes, 0 ms Android. */
    return 0;
  }
  if (br_write8 (chnls, found.apid, ZIZHAN_SDAM_TRIGGER_CELL, ZIZHAN_SDAM_MAGIC_NONE) != 0) {
    return 0;
  }
#ifdef ZIZHAN_BOOTSHIM_HOST_TEST
  if (zizhan_host_spmi_on_write != 0) {
    zizhan_host_spmi_on_write (obsrvr, (uint32_t)found.apid, ZIZHAN_SDAM_TRIGGER_CELL, ZIZHAN_SDAM_MAGIC_NONE);
  }
#endif
  if (br_read8 (obsrvr, &arb, found.apid, ZIZHAN_SDAM_TRIGGER_CELL, &after) != 0) {
    return 0;
  }
  if (after != ZIZHAN_SDAM_MAGIC_NONE) {
    return 0;
  }
  return 1;
}

#ifndef ZIZHAN_BOOTSHIM_HOST_TEST
int zizhan_sdam_check_and_clear (void) {
  return zizhan_sdam_check_and_clear_arb (
    (volatile uint32_t *)(uintptr_t)ZIZHAN_SPMI_CORE_BASE,
    (volatile uint32_t *)(uintptr_t)ZIZHAN_SPMI_CNFG_BASE,
    (volatile uint32_t *)(uintptr_t)ZIZHAN_SPMI_OBSRVR_BASE,
    (volatile uint32_t *)(uintptr_t)ZIZHAN_SPMI_CHNLS_BASE,
    ZIZHAN_SPMI_EE
  );
}
#endif

static uint32_t be32 (const void *p) {
  const uint8_t *b = (const uint8_t *)p;
  return ((uint32_t)b[0] << 24) | ((uint32_t)b[1] << 16) |
         ((uint32_t)b[2] << 8) | (uint32_t)b[3];
}

static void put_be32 (void *p, uint32_t v) {
  uint8_t *b = (uint8_t *)p;
  b[0] = (uint8_t)(v >> 24);
  b[1] = (uint8_t)(v >> 16);
  b[2] = (uint8_t)(v >> 8);
  b[3] = (uint8_t)v;
}

static void put_be64 (void *p, uint64_t v) {
  uint8_t *b = (uint8_t *)p;
  for (unsigned i = 0u; i < 8u; ++i) {
    b[i] = (uint8_t)(v >> (56u - 8u * i));
  }
}

static uint64_t be64 (const void *p) {
  return ((uint64_t)be32 (p) << 32) | be32 ((const uint8_t *)p + 4);
}

static int name_is (const char *s, const char *lit, unsigned n) {
  for (unsigned i = 0u; i < n; ++i) {
    if (s[i] != lit[i]) {
      return 0;
    }
  }
  return s[n] == 0;
}

static int prop_name_is (const char *strings, uint32_t size_strings,
                         uint32_t nameoff, const char *lit, uint32_t n) {
  if (nameoff > size_strings || size_strings - nameoff <= n) {
    return 0;
  }
  for (uint32_t i = 0u; i < n; ++i) {
    if (strings[nameoff + i] != lit[i]) {
      return 0;
    }
  }
  return strings[nameoff + n] == 0;
}

static int fdt_parse_header (const void *fdt, uint8_t **struct_start,
                             const uint8_t **struct_limit,
                             const char **strings_start,
                             uint32_t *size_strings_out) {
  uint8_t  *base = (uint8_t *)(uintptr_t)fdt;
  uint32_t totalsize;
  uint32_t off_struct;
  uint32_t off_strings;
  uint32_t size_strings;
  uint32_t size_struct;

  if (fdt == 0 || be32 (base) != FDT_MAGIC) {
    return 0;
  }
  totalsize = be32 (base + 4);
  if (totalsize < FDT_HEADER_SIZE || totalsize > FDT_MAX_TOTALSIZE) {
    return 0;
  }
  if ((uintptr_t)base > UINTPTR_MAX - (uintptr_t)totalsize) {
    return 0;
  }
  off_struct   = be32 (base + 8);
  off_strings  = be32 (base + 12);
  size_strings = be32 (base + 32);
  size_struct  = be32 (base + 36);
  if (off_struct < FDT_HEADER_SIZE || (off_struct & 3u) != 0u ||
      off_struct > totalsize || (size_struct & 3u) != 0u ||
      size_struct > totalsize - off_struct) {
    return 0;
  }
  if (off_strings < FDT_HEADER_SIZE || off_strings > totalsize ||
      size_strings > totalsize - off_strings) {
    return 0;
  }
  *struct_start     = base + off_struct;
  *struct_limit     = base + off_struct + size_struct;
  *strings_start    = (const char *)(base + off_strings);
  *size_strings_out = size_strings;
  return 1;
}

static void clean_range (const void *p, unsigned n) {
#ifdef ZIZHAN_BOOTSHIM_HOST_TEST
  (void)p;
  (void)n;
  ++pong_fdt_host_cleans;
#else
  uintptr_t a = (uintptr_t)p & ~(uintptr_t)63u;
  uintptr_t end = (uintptr_t)p + n;
  while (a < end) {
    __asm__ volatile ("dc civac, %0" : : "r" ((const void *)a) : "memory");
    a += 64u;
  }
#endif
}

void pong_fdt_set_initrd (void *fdt, uint64_t start, uint64_t end) {
  uint8_t       *p;
  const uint8_t *limit;
  const char    *strings;
  uint32_t      size_strings;
  unsigned      depth = 0u;
  unsigned      chosen_depth = 0u;
  int           in_chosen = 0;

  if (!fdt_parse_header (fdt, &p, &limit, &strings, &size_strings)) {
    return;
  }

  while ((uint32_t)(limit - p) >= 4u) {
    uint32_t token = be32 (p);
    p += 4;

    if (token == FDT_BEGIN_NODE) {
      const char *name = (const char *)p;
      uint32_t    rem  = (uint32_t)(limit - p);
      uint32_t    len  = 0u;
      uint32_t    padded;
      while (len < rem && name[len] != 0) {
        ++len;
      }
      if (len == rem) {
        break;
      }
      padded = (len + 4u) & ~3u;
      if (padded > rem) {
        break;
      }
      if ((depth == 1u) && (len == 6u) && name_is (name, "chosen", 6u)) {
        in_chosen    = 1;
        chosen_depth = depth;
      }
      ++depth;
      p += padded;
      continue;
    }

    if (token == FDT_END_NODE) {
      if (depth == 0u) {
        break;
      }
      if (in_chosen && (depth == chosen_depth + 1u)) {
        in_chosen = 0;
      }
      --depth;
      continue;
    }

    if (token == FDT_PROP) {
      uint32_t len;
      uint32_t nameoff;
      uint32_t rem;
      uint32_t padded;
      void     *value;
      if ((uint32_t)(limit - p) < 8u) {
        break;
      }
      len     = be32 (p);
      nameoff = be32 (p + 4);
      p += 8;
      rem = (uint32_t)(limit - p);
      if (len > rem) {
        break;
      }
      padded = (len + 3u) & ~3u;
      if (padded > rem) {
        break;
      }
      value = (void *)p;
      if (in_chosen && (depth == chosen_depth + 1u)) {
        if (prop_name_is (strings, size_strings, nameoff, "linux,initrd-start", 18u)) {
          if (len == 8u) {
            put_be64 (value, start);
            clean_range (value, len);
          } else if (len == 4u) {
            put_be32 (value, (uint32_t)start);
            clean_range (value, len);
          }
        } else if (prop_name_is (strings, size_strings, nameoff, "linux,initrd-end", 16u)) {
          if (len == 8u) {
            put_be64 (value, end);
            clean_range (value, len);
          } else if (len == 4u) {
            put_be32 (value, (uint32_t)end);
            clean_range (value, len);
          }
        }
      }
      p += padded;
      continue;
    }

    if (token == FDT_NOP) {
      continue;
    }
    if (token == FDT_END) {
      break;
    }
    break;
  }
#ifdef ZIZHAN_BOOTSHIM_HOST_TEST
  ++pong_fdt_host_dsbs;
#else
  __asm__ volatile ("dsb sy" : : : "memory");
#endif
}

static int fdt_chosen_initrd (const void *fdt, uint64_t *start, uint64_t *end) {
  uint8_t       *p;
  const uint8_t *limit;
  const char    *strings;
  uint32_t      size_strings;
  unsigned      depth = 0u;
  int           in_chosen = 0;
  int           found = 0;

  if (!fdt_parse_header (fdt, &p, &limit, &strings, &size_strings)) {
    return 0;
  }
  while ((uint32_t)(limit - p) >= 4u) {
    uint32_t token = be32 (p);
    p += 4;
    if (token == FDT_BEGIN_NODE) {
      const char *name = (const char *)p;
      uint32_t    rem  = (uint32_t)(limit - p);
      uint32_t    len  = 0u;
      uint32_t    padded;
      while (len < rem && name[len] != 0) {
        ++len;
      }
      if (len == rem) {
        return 0;
      }
      padded = (len + 4u) & ~3u;
      if (padded > rem) {
        return 0;
      }
      if ((depth == 1u) && (len == 6u) && name_is (name, "chosen", 6u)) {
        in_chosen = 1;
      }
      ++depth;
      p += padded;
    } else if (token == FDT_END_NODE) {
      if (depth == 0u) {
        return 0;
      }
      if (in_chosen && (depth == 2u)) {
        in_chosen = 0;
      }
      --depth;
    } else if (token == FDT_PROP) {
      uint32_t len;
      uint32_t nameoff;
      uint32_t rem;
      uint32_t padded;
      if ((uint32_t)(limit - p) < 8u) {
        return 0;
      }
      len     = be32 (p);
      nameoff = be32 (p + 4);
      p += 8;
      rem = (uint32_t)(limit - p);
      if (len > rem) {
        return 0;
      }
      padded = (len + 3u) & ~3u;
      if (padded > rem) {
        return 0;
      }
      if (in_chosen && (depth == 2u) && (len == 8u || len == 4u)) {
        const uint64_t v = (len == 8u) ? be64 (p) : be32 (p);
        if (prop_name_is (strings, size_strings, nameoff, "linux,initrd-start", 18u)) {
          *start = v;
          found |= 1;
        } else if (prop_name_is (strings, size_strings, nameoff, "linux,initrd-end", 16u)) {
          *end = v;
          found |= 2;
        }
      }
      p += padded;
    } else if (token == FDT_NOP) {
      continue;
    } else if (token == FDT_END) {
      break;
    } else {
      return 0;
    }
  }
  return found == 3;
}

void pong_record_direct (const void *fdt, uint64_t head, uint64_t android_offset,
                         uint64_t android_size, uint64_t android_crc) {
  volatile uint64_t *r = PONG_DIRECT_RECORD;
  uint64_t start = 0u;
  uint64_t end = 0u;
  uint64_t x = 0u;

  r[0] = 0u;
  if (android_offset == 0u || android_size == 0u || !fdt_chosen_initrd (fdt, &start, &end)) {
    clean_range ((const void *)r, 64u);
    return;
  }
  r[1] = (uint64_t)(uintptr_t)fdt;
  r[2] = start;
  r[3] = end;
  r[4] = head + android_offset;
  r[5] = android_size;
  r[6] = android_crc;
  for (unsigned i = 1u; i < 7u; ++i) {
    x ^= r[i];
  }
  r[7] = x ^ PONG_DIRECT_MAGIC;
  r[0] = PONG_DIRECT_MAGIC;
  clean_range ((const void *)r, 64u);
#ifdef ZIZHAN_BOOTSHIM_HOST_TEST
  ++pong_fdt_host_dsbs;
#else
  __asm__ volatile ("dsb sy" : : : "memory");
#endif
}
