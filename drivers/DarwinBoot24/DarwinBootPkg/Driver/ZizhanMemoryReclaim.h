// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan U-04 Tier 1 opt-in high-memory reclaim ([0xa_7000_0000, 0xa_8000_0000), +256 MiB).
//
// Pure freestanding C helper shared between DarwinBoot24.efi and host ASan/UBSan tests.
// Never invokes UEFI BootServices, StdErr DebugLib or dynamic allocation, making
// zizhan_reclaim_post_exit_ram safe immediately after ExitBootServices succeeds.
#ifndef ZIZHAN_MEMORY_RECLAIM_H_
#define ZIZHAN_MEMORY_RECLAIM_H_

#ifndef BR_NO_STDINT
#include <stddef.h>
#include <stdint.h>
#endif

#define ZIZHAN_TIER1_VERSION          1ULL
#define ZIZHAN_TIER1_WIRE_BYTES       24U

#define ZIZHAN_M3_HIGH_GUARD_BASE     0x880000000ULL
#define ZIZHAN_M3_HIGH_GUARD_BYTES    0x10000ULL
#define ZIZHAN_M3_LOW_GUARD_BASE      0x85200000ULL
#define ZIZHAN_M3_LOW_GUARD_END       0x85700000ULL
#define ZIZHAN_M3_DIRECT_GUARD_BASE   0xA7400000ULL
#define ZIZHAN_M3_DIRECT_GUARD_END    0xA7600000ULL
#define ZIZHAN_XBL_RAMDUMP_BASE       0x80640000ULL
#define ZIZHAN_XBL_RAMDUMP_END        0x80800000ULL
#define ZIZHAN_HYP_RESERVED_BASE      0x830000000ULL
#define ZIZHAN_HYP_RESERVED_END       0x840000000ULL

#define ZIZHAN_HIGH_RAM_FLOOR         0x100000000ULL
#define ZIZHAN_SMMU_36BIT_LIMIT       0x1000000000ULL
#define ZIZHAN_XNU_MAX_RAM_BYTES      (12ULL << 30)
#define ZIZHAN_EFI_PAGE_SIZE          0x1000ULL
#define ZIZHAN_EFI_PAGE_MASK          0xFFFULL
#define ZIZHAN_XNU_PAGE_MASK          0x3FFFULL
#define ZIZHAN_MAX_U64                0xFFFFFFFFFFFFFFFFULL

#define ZIZHAN_EFI_CONVENTIONAL_MEM   7U
#define ZIZHAN_EFI_MEMORY_WB          0x8ULL

#define ZIZHAN_RAM_MAX_BANKS          64U
#define ZIZHAN_RAM_WIRE_BYTES         (32U + ZIZHAN_RAM_MAX_BANKS * 16U)

struct zizhan_efi_mem_desc {
  uint32_t type;
  uint32_t pad;
  uint64_t physical_start;
  uint64_t virtual_start;
  uint64_t number_of_pages;
  uint64_t attribute;
};

struct zizhan_ram_bank {
  uint64_t start;
  uint64_t size;
};

static inline uint32_t
zizhan_get_le32 (const uint8_t *p)
{
  return (uint32_t)p[0] |
         ((uint32_t)p[1] << 8) |
         ((uint32_t)p[2] << 16) |
         ((uint32_t)p[3] << 24);
}

static inline uint64_t
zizhan_get_le64 (const uint8_t *p)
{
  return (uint64_t)zizhan_get_le32 (p) |
         ((uint64_t)zizhan_get_le32 (p + 4) << 32);
}

static inline void
zizhan_put_le64 (uint8_t *p, uint64_t v)
{
  unsigned i;
  for (i = 0; i < 8U; i++) {
    p[i] = (uint8_t)((v >> (i * 8U)) & 0xFFU);
  }
}

static inline int
zizhan_spans_overlap (uint64_t a_start, uint64_t a_end, uint64_t b_start, uint64_t b_end)
{
  if (a_start >= a_end || b_start >= b_end) {
    return 0;
  }
  return (a_start < b_end && b_start < a_end) ? 1 : 0;
}

static inline int
zizhan_token_equals (const char *s, unsigned len, const char *lit)
{
  unsigned i = 0;
  while (lit[i] != '\0') {
    if (i >= len || s[i] != lit[i]) {
      return 0;
    }
    i++;
  }
  return (i == len) ? 1 : 0;
}

// Evaluate runtime boot-arg overrides on DarwinBoot24's ASCII command line.
// pong_ram_banks=0 unconditionally disables extra banks; zizhan_mem_tier=0
// disables Tier 1 reclaim (last zizhan_mem_tier={0,1} token wins).
static inline int
zizhan_tier1_cmdline_enabled (const char *cmdline)
{
  unsigned pos = 0;
  int enabled = 1;

  if (cmdline == 0) {
    return 1;
  }
  while (cmdline[pos] != '\0') {
    unsigned start;
    unsigned len;
    while (cmdline[pos] == ' ' || cmdline[pos] == '\t') {
      pos++;
    }
    if (cmdline[pos] == '\0') {
      break;
    }
    start = pos;
    while (cmdline[pos] != '\0' && cmdline[pos] != ' ' && cmdline[pos] != '\t') {
      pos++;
    }
    len = pos - start;
    if (zizhan_token_equals (cmdline + start, len, "pong_ram_banks=0")) {
      return 0;
    }
    if (zizhan_token_equals (cmdline + start, len, "zizhan_mem_tier=0")) {
      enabled = 0;
    } else if (zizhan_token_equals (cmdline + start, len, "zizhan_mem_tier=1")) {
      enabled = 1;
    }
  }
  return enabled;
}

// Validate /chosen/zizhan-memory-tier1 (24 bytes: <QQQ> version=1, guard_base, guard_bytes)
// and confirm /chosen/pong-allocatable-ram stays strictly in [4 GiB, 64 GiB), 16 KiB aligned,
// sorted, non-overlapping, and disjoint from M3 high magic guard and Gunyah HYP Reserved.
static inline int
zizhan_tier1_contract_valid (
  const uint8_t *tree,
  uint64_t       tree_size,
  uint64_t       tier1_offset,
  uint64_t       allowed_offset,
  uint64_t       allowed_count,
  uint64_t      *out_guard_base,
  uint64_t      *out_guard_bytes
  )
{
  uint64_t ver;
  uint64_t guard_base;
  uint64_t guard_bytes;
  uint64_t prev_end = 0;
  uint64_t i;

  if (tree == 0 || out_guard_base == 0 || out_guard_bytes == 0) {
    return 0;
  }
  if (tier1_offset > tree_size || tree_size - tier1_offset < ZIZHAN_TIER1_WIRE_BYTES) {
    return 0;
  }
  if (allowed_count == 0 || allowed_count > ZIZHAN_RAM_MAX_BANKS) {
    return 0;
  }
  if (allowed_offset > tree_size || allowed_count * 16ULL > tree_size - allowed_offset) {
    return 0;
  }

  ver = zizhan_get_le64 (tree + tier1_offset);
  guard_base = zizhan_get_le64 (tree + tier1_offset + 8U);
  guard_bytes = zizhan_get_le64 (tree + tier1_offset + 16U);
  if (ver != ZIZHAN_TIER1_VERSION ||
      guard_base != ZIZHAN_M3_HIGH_GUARD_BASE ||
      guard_bytes != ZIZHAN_M3_HIGH_GUARD_BYTES) {
    return 0;
  }

  for (i = 0; i < allowed_count; i++) {
    const uint8_t *entry = tree + allowed_offset + i * 16ULL;
    uint64_t base = zizhan_get_le64 (entry);
    uint64_t bytes = zizhan_get_le64 (entry + 8U);
    uint64_t end;

    if (bytes == 0 || base > ZIZHAN_MAX_U64 - bytes) {
      return 0;
    }
    end = base + bytes;
    if (((base | bytes) & ZIZHAN_XNU_PAGE_MASK) != 0) {
      return 0;
    }
    if (base < ZIZHAN_HIGH_RAM_FLOOR || end > ZIZHAN_SMMU_36BIT_LIMIT) {
      return 0;
    }
    if (i > 0 && base < prev_end) {
      return 0;
    }
    if (zizhan_spans_overlap (base, end, guard_base, guard_base + guard_bytes)) {
      return 0;
    }
    if (zizhan_spans_overlap (base, end, ZIZHAN_HYP_RESERVED_BASE, ZIZHAN_HYP_RESERVED_END)) {
      return 0;
    }
    prev_end = end;
  }

  *out_guard_base = guard_base;
  *out_guard_bytes = guard_bytes;
  return 1;
}

static inline uint64_t
zizhan_write_ram_wire (
  uint8_t                      *wire,
  const struct zizhan_ram_bank *owned,
  uint64_t                      count
  )
{
  uint64_t total = 0;
  uint64_t i;

  for (i = 0; i < ZIZHAN_RAM_WIRE_BYTES; i++) {
    wire[i] = 0;
  }
  zizhan_put_le64 (wire, 1ULL);
  zizhan_put_le64 (wire + 8U, count);
  for (i = 0; i < count; i++) {
    zizhan_put_le64 (wire + 32U + i * 16U, owned[i].start);
    zizhan_put_le64 (wire + 40U + i * 16U, owned[i].size);
    total += owned[i].size;
  }
  zizhan_put_le64 (wire + 16U, total);
  return total;
}

// Advance *cursor_io past any exclusion containing cur, or set *next_cut_out to the
// nearest exclusion start in (cur, limit). Returns 1 if cur was inside an exclusion.
static inline int
zizhan_step_exclusion (
  uint64_t  ex_start,
  uint64_t  ex_end,
  uint64_t *cursor_io,
  uint64_t *next_cut_io
  )
{
  uint64_t cur = *cursor_io;
  if (ex_start >= ex_end) {
    return 0;
  }
  if (ex_start <= cur && cur < ex_end) {
    *cursor_io = ex_end;
    return 1;
  }
  if (ex_start > cur && ex_start < *next_cut_io) {
    *next_cut_io = ex_start;
  }
  return 0;
}

static inline int
zizhan_page_span (uint64_t raw_base, uint64_t raw_bytes, uint64_t *out_start, uint64_t *out_end)
{
  uint64_t s;
  uint64_t e;
  if (raw_base == 0 || raw_bytes == 0 || raw_base > ZIZHAN_MAX_U64 - raw_bytes) {
    *out_start = 0;
    *out_end = 0;
    return 0;
  }
  s = raw_base & ~ZIZHAN_EFI_PAGE_MASK;
  if (raw_base + raw_bytes > ZIZHAN_MAX_U64 - ZIZHAN_EFI_PAGE_MASK) {
    e = ZIZHAN_MAX_U64 & ~ZIZHAN_EFI_PAGE_MASK;
  } else {
    e = (raw_base + raw_bytes + ZIZHAN_EFI_PAGE_MASK) & ~ZIZHAN_EFI_PAGE_MASK;
  }
  *out_start = s;
  *out_end = e;
  return (s < e) ? 1 : 0;
}

// Insert or coalesce [seg_start, seg_end) into owned[1..*count_io-1].
// Entry 0 (the contiguous bootstrap window) is never resized so XNU's
// wire[4]==physBase && wire[5]==memSize check always holds.
static inline uint64_t
zizhan_insert_or_coalesce_extra_bank (
  struct zizhan_ram_bank *owned,
  uint64_t               *count_io,
  uint64_t                seg_start,
  uint64_t                seg_end
  )
{
  uint64_t count = *count_io;
  uint64_t seg_bytes = seg_end - seg_start;
  uint64_t left_idx = ZIZHAN_RAM_MAX_BANKS;
  uint64_t right_idx = ZIZHAN_RAM_MAX_BANKS;
  uint64_t i;

  for (i = 1; i < count; i++) {
    if (owned[i].start + owned[i].size == seg_start) {
      left_idx = i;
    }
    if (seg_end == owned[i].start) {
      right_idx = i;
    }
  }

  if (left_idx < count && right_idx < count && left_idx != right_idx) {
    owned[left_idx].size += seg_bytes + owned[right_idx].size;
    for (i = right_idx; i + 1U < count; i++) {
      owned[i] = owned[i + 1U];
    }
    *count_io = count - 1U;
    return seg_bytes;
  }
  if (left_idx < count) {
    owned[left_idx].size += seg_bytes;
    return seg_bytes;
  }
  if (right_idx < count) {
    owned[right_idx].start = seg_start;
    owned[right_idx].size += seg_bytes;
    return seg_bytes;
  }
  if (count >= ZIZHAN_RAM_MAX_BANKS) {
    return 0;
  }
  owned[count].start = seg_start;
  owned[count].size = seg_bytes;
  *count_io = count + 1U;
  return seg_bytes;
}

// Reclaim remaining EfiConventionalMemory + EFI_MEMORY_WB pages in /chosen/pong-allocatable-ram
// from the final post-ExitBootServices memory map, rewrite /chosen/darwinboot-memory-ranges,
// and return the updated total managed bytes for Args->MemorySizeActual.
static inline uint64_t
zizhan_reclaim_post_exit_ram (
  const uint8_t          *tree,
  uint64_t                tree_size,
  uint64_t                tier1_offset,
  uint64_t                allowed_offset,
  uint64_t                allowed_count,
  uint8_t                *wire_out,
  const uint8_t          *map,
  uint64_t                map_size,
  uint64_t                stride,
  struct zizhan_ram_bank *owned,
  uint64_t               *owned_count_io,
  const uint64_t          video[6],
  uint64_t                panel_pa,
  uint64_t                panel_bytes,
  uint64_t                audio_pa,
  uint64_t                audio_bytes
  )
{
  uint64_t guard_base = 0;
  uint64_t guard_bytes = 0;
  uint64_t total_bytes = 0;
  uint64_t fb_start = 0;
  uint64_t fb_end = 0;
  uint64_t panel_start = 0;
  uint64_t panel_end = 0;
  uint64_t audio_start = 0;
  uint64_t audio_end = 0;
  uint64_t offset;
  uint64_t i;

  if (owned == 0 || owned_count_io == 0 || *owned_count_io == 0 || *owned_count_io > ZIZHAN_RAM_MAX_BANKS) {
    return 0;
  }
  for (i = 0; i < *owned_count_io; i++) {
    if (owned[i].size == 0 || owned[i].start > ZIZHAN_MAX_U64 - owned[i].size ||
        total_bytes > ZIZHAN_XNU_MAX_RAM_BYTES - owned[i].size) {
      return 0;
    }
    total_bytes += owned[i].size;
  }

  if (wire_out == 0 || map == 0 ||
      stride < sizeof (struct zizhan_efi_mem_desc) ||
      map_size < stride || (map_size % stride) != 0) {
    return total_bytes;
  }
  if (!zizhan_tier1_contract_valid (tree, tree_size, tier1_offset, allowed_offset,
                                    allowed_count, &guard_base, &guard_bytes)) {
    return total_bytes;
  }

  if (video != 0 && video[0] != 0 && video[2] != 0 && video[4] != 0 &&
      video[4] <= ZIZHAN_MAX_U64 / video[2]) {
    (void)zizhan_page_span (video[0], video[2] * video[4], &fb_start, &fb_end);
  }
  (void)zizhan_page_span (panel_pa, panel_bytes, &panel_start, &panel_end);
  (void)zizhan_page_span (audio_pa, audio_bytes, &audio_start, &audio_end);

  for (offset = 0; offset + stride <= map_size; offset += stride) {
    const uint8_t *d = map + offset;
    uint32_t dtype = zizhan_get_le32 (d);
    uint64_t dstart = zizhan_get_le64 (d + 8U);
    uint64_t dpages = zizhan_get_le64 (d + 24U);
    uint64_t dattr = zizhan_get_le64 (d + 32U);
    uint64_t dend;

    if (dtype != ZIZHAN_EFI_CONVENTIONAL_MEM || (dattr & ZIZHAN_EFI_MEMORY_WB) == 0) {
      continue;
    }
    if (dpages == 0 || (dstart & ZIZHAN_EFI_PAGE_MASK) != 0 ||
        dpages > (ZIZHAN_MAX_U64 - dstart) / ZIZHAN_EFI_PAGE_SIZE) {
      continue;
    }
    dend = dstart + dpages * ZIZHAN_EFI_PAGE_SIZE;

    for (i = 0; i < allowed_count; i++) {
      const uint8_t *entry = tree + allowed_offset + i * 16ULL;
      uint64_t abase = zizhan_get_le64 (entry);
      uint64_t abytes = zizhan_get_le64 (entry + 8U);
      uint64_t aend = abase + abytes;
      uint64_t cur = dstart;
      uint64_t stop = dend;

      if (abase > cur) {
        cur = abase;
      }
      if (ZIZHAN_HIGH_RAM_FLOOR > cur) {
        cur = ZIZHAN_HIGH_RAM_FLOOR;
      }
      if (aend < stop) {
        stop = aend;
      }
      if (ZIZHAN_SMMU_36BIT_LIMIT < stop) {
        stop = ZIZHAN_SMMU_36BIT_LIMIT;
      }

      while (cur < stop) {
        uint64_t next_cut = stop;
        uint64_t j;
        int stepped = 0;

        if (zizhan_step_exclusion (ZIZHAN_XBL_RAMDUMP_BASE, ZIZHAN_XBL_RAMDUMP_END, &cur, &next_cut) ||
            zizhan_step_exclusion (ZIZHAN_M3_LOW_GUARD_BASE, ZIZHAN_M3_LOW_GUARD_END, &cur, &next_cut) ||
            zizhan_step_exclusion (ZIZHAN_M3_DIRECT_GUARD_BASE, ZIZHAN_M3_DIRECT_GUARD_END, &cur, &next_cut) ||
            zizhan_step_exclusion (ZIZHAN_HYP_RESERVED_BASE, ZIZHAN_HYP_RESERVED_END, &cur, &next_cut) ||
            zizhan_step_exclusion (guard_base, guard_base + guard_bytes, &cur, &next_cut) ||
            zizhan_step_exclusion (fb_start, fb_end, &cur, &next_cut) ||
            zizhan_step_exclusion (panel_start, panel_end, &cur, &next_cut) ||
            zizhan_step_exclusion (audio_start, audio_end, &cur, &next_cut)) {
          continue;
        }
        for (j = 0; j < *owned_count_io; j++) {
          if (zizhan_step_exclusion (owned[j].start, owned[j].start + owned[j].size, &cur, &next_cut)) {
            stepped = 1;
            break;
          }
        }
        if (stepped) {
          continue;
        }

        {
          uint64_t seg_start = (cur + ZIZHAN_EFI_PAGE_MASK) & ~ZIZHAN_EFI_PAGE_MASK;
          uint64_t seg_end = next_cut & ~ZIZHAN_EFI_PAGE_MASK;
          if (seg_start < seg_end && total_bytes < ZIZHAN_XNU_MAX_RAM_BYTES) {
            uint64_t room = (ZIZHAN_XNU_MAX_RAM_BYTES - total_bytes) & ~ZIZHAN_EFI_PAGE_MASK;
            uint64_t added;
            if (seg_end - seg_start > room) {
              seg_end = seg_start + room;
            }
            if (seg_start < seg_end) {
              added = zizhan_insert_or_coalesce_extra_bank (owned, owned_count_io, seg_start, seg_end);
              total_bytes += added;
            }
          }
        }
        cur = next_cut;
      }
    }
  }

  return zizhan_write_ram_wire (wire_out, owned, *owned_count_io);
}

#endif
