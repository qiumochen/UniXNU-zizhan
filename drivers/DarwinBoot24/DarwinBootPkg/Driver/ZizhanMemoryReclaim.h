// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan U-04 Tier 1 (+256 MiB >=4 GiB) & Tier 2 (<4 GiB 2 MiB-aligned sparse WB) opt-in memory reclaim.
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
#define ZIZHAN_TIER2_VERSION          2ULL
#define ZIZHAN_TIER1_WIRE_BYTES       24U

#define ZIZHAN_M3_HIGH_GUARD_BASE     0x880000000ULL
#define ZIZHAN_M3_HIGH_GUARD_BYTES    0x10000ULL
#define ZIZHAN_M3_LOW_GUARD_BASE      0x85200000ULL
#define ZIZHAN_M3_LOW_GUARD_END       0x85700000ULL
#define ZIZHAN_M3_DIRECT_GUARD_BASE   0xA7400000ULL
#define ZIZHAN_M3_DIRECT_GUARD_END    0xA7600000ULL
#define ZIZHAN_UEFI_CORE_GUARD_BASE   0xA7000000ULL
#define ZIZHAN_UEFI_CORE_GUARD_END    0xA8000000ULL
#define ZIZHAN_XBL_RAMDUMP_BASE       0x80640000ULL
#define ZIZHAN_XBL_RAMDUMP_END        0x80800000ULL
#define ZIZHAN_HYP_RESERVED_BASE      0x830000000ULL
#define ZIZHAN_HYP_RESERVED_END       0x840000000ULL

#define ZIZHAN_LOW_RAM_FLOOR          0x80000000ULL
#define ZIZHAN_HIGH_RAM_FLOOR         0x100000000ULL
#define ZIZHAN_HIGH_DRAM_BASE         0x800000000ULL
#define ZIZHAN_SMMU_36BIT_LIMIT       0x1000000000ULL
#define ZIZHAN_XNU_MAX_RAM_BYTES      (12ULL << 30)
#define ZIZHAN_EFI_PAGE_SIZE          0x1000ULL
#define ZIZHAN_EFI_PAGE_MASK          0xFFFULL
#define ZIZHAN_XNU_PAGE_MASK          0x3FFFULL
#define ZIZHAN_L2_BLOCK_SIZE          0x200000ULL
#define ZIZHAN_L2_BLOCK_MASK          0x1FFFFFULL
#define ZIZHAN_TIER2_MAX_OWNED_BANKS  12U
#define ZIZHAN_NOMAP_COUNT            39U
#define ZIZHAN_PHYS_HOLE_COUNT        3U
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

struct zizhan_hazard_span {
  uint64_t start;
  uint64_t end;
};

// All 39 no-map reserved-memory regions from dts/zizhan.dts (604.14453125 MiB).
static inline const struct zizhan_hazard_span *
zizhan_nomap_spans (void)
{
  static const struct zizhan_hazard_span k_nomap[ZIZHAN_NOMAP_COUNT] = {
    { 0x80000000ULL, 0x80600000ULL }, // region0@80000000  (hyp_region)
    { 0x80600000ULL, 0x80640000ULL }, // region1@80600000  (xbl_dtlog_region)
    { 0x80800000ULL, 0x80860000ULL }, // region2@80800000  (aop_image_region)
    { 0x80860000ULL, 0x80880000ULL }, // region3@80860000  (aop_cmd_db_region)
    { 0x80880000ULL, 0x808A0000ULL }, // region4@80880000  (aop_config_region)
    { 0x808A0000ULL, 0x808E0000ULL }, // region5@808a0000  (tme_crash_dump_region)
    { 0x808E0000ULL, 0x808E4000ULL }, // region6@808e0000  (tme_log_region)
    { 0x808E4000ULL, 0x808F4000ULL }, // region7@808e4000  (uefi_log_region)
    { 0x80900000ULL, 0x80B00000ULL }, // region8@80900000  (smem_region)
    { 0x80B00000ULL, 0x80C00000ULL }, // region9@80b00000  (cpucp_fw_region)
    { 0x80C00000ULL, 0x85200000ULL }, // region10@80c00000 (cdsp_secure_heap_region)
    { 0x85200000ULL, 0x85700000ULL }, // region11@85200000 (ramoops + M3 low magic)
    { 0x85700000ULL, 0x85E00000ULL }, // region12@85700000 (video_region PAS 9)
    { 0x88000000ULL, 0x89900000ULL }, // region13@88000000 (slpi_region PAS 12)
    { 0x89900000ULL, 0x8B900000ULL }, // region14@89900000 (cdsp_region)
    { 0x8B900000ULL, 0x8B910000ULL }, // region15@8b900000 (ipa_fw_region)
    { 0x8B910000ULL, 0x8B91A000ULL }, // region16@8b910000 (ipa_gsi_region)
    { 0x8B91A000ULL, 0x8B91C000ULL }, // region17@8b91a000 (gpu_microcode_region PAS 13)
    { 0x8BA00000ULL, 0x8BB80000ULL }, // region18@8ba00000 (spss_region_region)
    { 0x8BB80000ULL, 0x8BBE0000ULL }, // region19@8bb80000 (spu_tz_shared_mem)
    { 0x8BBE0000ULL, 0x8BC00000ULL }, // region20@8bbe0000 (spu_modem_shared_mem)
    { 0x8BC00000ULL, 0x9EE00000ULL }, // region21@8bc00000 (mpss_region + PAS 36 DTB)
    { 0x9EE00000ULL, 0x9F500000ULL }, // region22@9ee00000 (cvp_region / rmtfs)
    { 0x9F500000ULL, 0x9FD00000ULL }, // region23@9f500000 (camera_region)
    { 0x9FD00000ULL, 0xA2E00000ULL }, // region24@9fd00000 (adsp_region PAS 1)
    { 0xA6B80000ULL, 0xA6E00000ULL }, // region25@a6b80000 (xbl_ramdump_region)
    { 0xA6E00000ULL, 0xA6E40000ULL }, // region26@a6e00000 (xbl_sc_region)
    { 0xA6F00000ULL, 0xA7000000ULL }, // region27@a6f00000 (global_sync_region)
    { 0xA7605000ULL, 0xA760D000ULL }, // region28@a7605000 (UEFI Log Buffer RtData)
    { 0xB8000000ULL, 0xBAB00000ULL }, // region29@b8000000 (cont_splash inner/outer FB)
    { 0xE0000000ULL, 0xE0600000ULL }, // region30@e0000000 (qheebsp_reserved_region)
    { 0xE0600000ULL, 0xE0A00000ULL }, // region31@e0600000 (cpusys_vm_region)
    { 0xE0A00000ULL, 0xE0B00000ULL }, // region32@e0a00000 (hyp_reserved_region)
    { 0xE55F3000ULL, 0xE55FC000ULL }, // region33@e55f3000 (trust_ui_vm_qrtr)
    { 0xE55FC000ULL, 0xE5600000ULL }, // region34@e55fc000 (trust_ui_vm_vblk0_ring)
    { 0xE5600000ULL, 0xE5700000ULL }, // region35@e5600000 (trust_ui_vm_swiotlb)
    { 0xE8800000ULL, 0xE8900000ULL }, // region36@e8800000 (tz_stat_region)
    { 0xE8900000ULL, 0xE9B00000ULL }, // region37@e8900000 (tags_region)
    { 0xE9B00000ULL, 0xEA000000ULL }  // region38@e9b00000 (qtee_region)
  };
  return k_nomap;
}

// All 3 physical XBL/TZApps/Gunyah carveout holes outside dts/zizhan.dts memory@80000000 (239 MiB).
static inline const struct zizhan_hazard_span *
zizhan_phys_hole_spans (void)
{
  static const struct zizhan_hazard_span k_holes[ZIZHAN_PHYS_HOLE_COUNT] = {
    { 0xEA000000ULL, 0xF4600000ULL },   // xbl_tzapps_carveout_hole@ea000000 (166 MiB)
    { 0x839900000ULL, 0x839F00000ULL }, // gunyah_hyp_carveout_hole1@839900000 (6 MiB)
    { 0x83BD00000ULL, 0x840000000ULL }  // gunyah_hyp_carveout_hole2@83bd00000 (67 MiB)
  };
  return k_holes;
}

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

static inline int
zizhan_pong_ram_banks_disabled (const char *cmdline)
{
  unsigned pos = 0;
  if (cmdline == 0) {
    return 0;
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
      return 1;
    }
  }
  return 0;
}

// Compute effective runtime memory reclaim tier in {0, 1, 2}:
// - Requires contract_ver in {1, 2}; pong_ram_banks=0 unconditionally yields 0.
// - Default requested tier is 1 (preserving Tier 1 compatibility when no zizhan_mem_tier=
//   token is passed, while locking contract_ver==2 at Tier 1 unless zizhan_mem_tier=2 is
//   explicitly present on the command line).
// - Last zizhan_mem_tier={0,1,2} token wins, clamped to contract_ver.
static inline int
zizhan_effective_mem_tier (uint64_t contract_ver, const char *cmdline)
{
  unsigned pos = 0;
  int tier = 1;

  if (contract_ver != ZIZHAN_TIER1_VERSION && contract_ver != ZIZHAN_TIER2_VERSION) {
    return 0;
  }
  if (cmdline != 0) {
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
        tier = 0;
      } else if (zizhan_token_equals (cmdline + start, len, "zizhan_mem_tier=1")) {
        tier = 1;
      } else if (zizhan_token_equals (cmdline + start, len, "zizhan_mem_tier=2")) {
        tier = 2;
      }
    }
  }
  if ((uint64_t)tier > contract_ver) {
    tier = (int)contract_ver;
  }
  return tier;
}

static inline int
zizhan_tier1_cmdline_enabled (const char *cmdline)
{
  return (zizhan_effective_mem_tier (ZIZHAN_TIER1_VERSION, cmdline) >= 1) ? 1 : 0;
}

// Secondary defense-in-depth static hazard overlap check across all 39 no-map regions,
// 3 physical holes, 28 GiB non-DRAM architectural gap, XBL RAMDUMP, UEFI Core [0xa7000000, 0xa8000000),
// M3 low/direct/high magic guards, Gunyah HYP Reserved, GOP FB, panel pool and audio DMA.
static inline int
zizhan_overlaps_any_hazard (
  uint64_t start,
  uint64_t end,
  uint64_t guard_base,
  uint64_t guard_bytes,
  uint64_t fb_start,
  uint64_t fb_end,
  uint64_t panel_start,
  uint64_t panel_end,
  uint64_t audio_start,
  uint64_t audio_end
  )
{
  const struct zizhan_hazard_span *nomap = zizhan_nomap_spans ();
  const struct zizhan_hazard_span *holes = zizhan_phys_hole_spans ();
  unsigned k;

  if (start >= end) {
    return 1;
  }
  if (start < ZIZHAN_LOW_RAM_FLOOR || end > ZIZHAN_SMMU_36BIT_LIMIT) {
    return 1;
  }
  if (zizhan_spans_overlap (start, end, ZIZHAN_HIGH_RAM_FLOOR, ZIZHAN_HIGH_DRAM_BASE)) {
    return 1;
  }
  uint64_t guard_end = (guard_bytes == 0ULL)
                       ? guard_base
                       : ((guard_base <= ZIZHAN_MAX_U64 - guard_bytes)
                          ? (guard_base + guard_bytes)
                          : ZIZHAN_MAX_U64);
  if (zizhan_spans_overlap (start, end, ZIZHAN_XBL_RAMDUMP_BASE, ZIZHAN_XBL_RAMDUMP_END) ||
      zizhan_spans_overlap (start, end, ZIZHAN_M3_LOW_GUARD_BASE, ZIZHAN_M3_LOW_GUARD_END) ||
      zizhan_spans_overlap (start, end, ZIZHAN_M3_DIRECT_GUARD_BASE, ZIZHAN_M3_DIRECT_GUARD_END) ||
      zizhan_spans_overlap (start, end, ZIZHAN_UEFI_CORE_GUARD_BASE, ZIZHAN_UEFI_CORE_GUARD_END) ||
      zizhan_spans_overlap (start, end, ZIZHAN_HYP_RESERVED_BASE, ZIZHAN_HYP_RESERVED_END) ||
      zizhan_spans_overlap (start, end, guard_base, guard_end) ||
      zizhan_spans_overlap (start, end, fb_start, fb_end) ||
      zizhan_spans_overlap (start, end, panel_start, panel_end) ||
      zizhan_spans_overlap (start, end, audio_start, audio_end)) {
    return 1;
  }
  for (k = 0; k < ZIZHAN_NOMAP_COUNT; k++) {
    if (zizhan_spans_overlap (start, end, nomap[k].start, nomap[k].end)) {
      return 1;
    }
  }
  for (k = 0; k < ZIZHAN_PHYS_HOLE_COUNT; k++) {
    if (zizhan_spans_overlap (start, end, holes[k].start, holes[k].end)) {
      return 1;
    }
  }
  return 0;
}

// Validate /chosen/zizhan-memory-tier1 (24 bytes: <QQQ> version in {1,2}, guard_base, guard_bytes)
// and confirm /chosen/pong-allocatable-ram is 16 KiB aligned, sorted, non-overlapping,
// confined to >=4 GiB for version=1 or {[2 GiB, 4 GiB), [32 GiB, 64 GiB)} for version=2,
// and strictly disjoint from all 39 no-map regions, 3 holes, XBL RAMDUMP, UEFI Core and M3/HYP guards.
static inline int
zizhan_mem_contract_valid (
  const uint8_t *tree,
  uint64_t       tree_size,
  uint64_t       tier1_offset,
  uint64_t       allowed_offset,
  uint64_t       allowed_count,
  uint64_t      *out_version,
  uint64_t      *out_guard_base,
  uint64_t      *out_guard_bytes
  )
{
  uint64_t ver;
  uint64_t guard_base;
  uint64_t guard_bytes;
  uint64_t prev_end = 0;
  uint64_t i;

  if (tree == 0 || out_version == 0 || out_guard_base == 0 || out_guard_bytes == 0) {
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
  if ((ver != ZIZHAN_TIER1_VERSION && ver != ZIZHAN_TIER2_VERSION) ||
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
    if (ver == ZIZHAN_TIER1_VERSION) {
      if (base < ZIZHAN_HIGH_RAM_FLOOR || end > ZIZHAN_SMMU_36BIT_LIMIT) {
        return 0;
      }
    } else {
      int in_low = (base >= ZIZHAN_LOW_RAM_FLOOR && end <= ZIZHAN_HIGH_RAM_FLOOR) ? 1 : 0;
      int in_high = (base >= ZIZHAN_HIGH_DRAM_BASE && end <= ZIZHAN_SMMU_36BIT_LIMIT) ? 1 : 0;
      if (!in_low && !in_high) {
        return 0;
      }
    }
    if (i > 0 && base < prev_end) {
      return 0;
    }
    if (zizhan_overlaps_any_hazard (base, end, guard_base, guard_bytes, 0, 0, 0, 0, 0, 0)) {
      return 0;
    }
    prev_end = end;
  }

  *out_version = ver;
  *out_guard_base = guard_base;
  *out_guard_bytes = guard_bytes;
  return 1;
}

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
  uint64_t ver = 0;
  if (!zizhan_mem_contract_valid (tree, tree_size, tier1_offset, allowed_offset, allowed_count,
                                  &ver, out_guard_base, out_guard_bytes)) {
    return 0;
  }
  return (ver == ZIZHAN_TIER1_VERSION) ? 1 : 0;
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

// Advance *cursor_io past any exclusion containing cur, or set *next_cut_io to the
// nearest exclusion start in (cur, *next_cut_io). Returns 1 if cur was inside an exclusion.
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
zizhan_step_static_hazards (
  uint64_t  guard_base,
  uint64_t  guard_bytes,
  uint64_t  fb_start,
  uint64_t  fb_end,
  uint64_t  panel_start,
  uint64_t  panel_end,
  uint64_t  audio_start,
  uint64_t  audio_end,
  uint64_t *cursor_io,
  uint64_t *next_cut_io
  )
{
  const struct zizhan_hazard_span *nomap = zizhan_nomap_spans ();
  const struct zizhan_hazard_span *holes = zizhan_phys_hole_spans ();
  unsigned k;

  uint64_t guard_end = (guard_bytes == 0ULL)
                       ? guard_base
                       : ((guard_base <= ZIZHAN_MAX_U64 - guard_bytes)
                          ? (guard_base + guard_bytes)
                          : ZIZHAN_MAX_U64);
  if (zizhan_step_exclusion (ZIZHAN_HIGH_RAM_FLOOR, ZIZHAN_HIGH_DRAM_BASE, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (ZIZHAN_XBL_RAMDUMP_BASE, ZIZHAN_XBL_RAMDUMP_END, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (ZIZHAN_M3_LOW_GUARD_BASE, ZIZHAN_M3_LOW_GUARD_END, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (ZIZHAN_M3_DIRECT_GUARD_BASE, ZIZHAN_M3_DIRECT_GUARD_END, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (ZIZHAN_UEFI_CORE_GUARD_BASE, ZIZHAN_UEFI_CORE_GUARD_END, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (ZIZHAN_HYP_RESERVED_BASE, ZIZHAN_HYP_RESERVED_END, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (guard_base, guard_end, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (fb_start, fb_end, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (panel_start, panel_end, cursor_io, next_cut_io) ||
      zizhan_step_exclusion (audio_start, audio_end, cursor_io, next_cut_io)) {
    return 1;
  }
  for (k = 0; k < ZIZHAN_NOMAP_COUNT; k++) {
    if (zizhan_step_exclusion (nomap[k].start, nomap[k].end, cursor_io, next_cut_io)) {
      return 1;
    }
  }
  for (k = 0; k < ZIZHAN_PHYS_HOLE_COUNT; k++) {
    if (zizhan_step_exclusion (holes[k].start, holes[k].end, cursor_io, next_cut_io)) {
      return 1;
    }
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

static inline int
zizhan_desc_bounds (
  const uint8_t *d,
  uint32_t      *out_type,
  uint64_t      *out_attr,
  uint64_t      *out_start,
  uint64_t      *out_end
  )
{
  uint32_t dtype = zizhan_get_le32 (d);
  uint64_t dstart = zizhan_get_le64 (d + 8U);
  uint64_t dpages = zizhan_get_le64 (d + 24U);
  uint64_t dattr = zizhan_get_le64 (d + 32U);

  if (dpages == 0 || (dstart & ZIZHAN_EFI_PAGE_MASK) != 0 ||
      dpages > (ZIZHAN_MAX_U64 - dstart) / ZIZHAN_EFI_PAGE_SIZE) {
    return 0;
  }
  *out_type = dtype;
  *out_attr = dattr;
  *out_start = dstart;
  *out_end = dstart + dpages * ZIZHAN_EFI_PAGE_SIZE;
  return 1;
}

// Find the next maximal contiguous EfiConventionalMemory + EFI_MEMORY_WB run in [pos, win_stop),
// coalescing physically adjacent WB Conventional descriptors across non-2MiB boundaries.
static inline int
zizhan_next_wb_conv_run (
  const uint8_t *map,
  uint64_t       map_size,
  uint64_t       stride,
  uint64_t       pos,
  uint64_t       win_stop,
  uint64_t      *out_run_start,
  uint64_t      *out_run_end
  )
{
  uint64_t best_start = win_stop;
  uint64_t run_end = 0;
  uint64_t offset;
  int found = 0;
  int extended;

  for (offset = 0; offset + stride <= map_size; offset += stride) {
    uint32_t dtype = 0;
    uint64_t dattr = 0;
    uint64_t dstart = 0;
    uint64_t dend = 0;
    uint64_t cand_start;

    if (!zizhan_desc_bounds (map + offset, &dtype, &dattr, &dstart, &dend)) {
      continue;
    }
    if (dtype != ZIZHAN_EFI_CONVENTIONAL_MEM || (dattr & ZIZHAN_EFI_MEMORY_WB) == 0) {
      continue;
    }
    if (dend <= pos || dstart >= win_stop) {
      continue;
    }
    cand_start = (dstart > pos) ? dstart : pos;
    if (!found || cand_start < best_start || (cand_start == best_start && dend > run_end)) {
      best_start = cand_start;
      run_end = (dend < win_stop) ? dend : win_stop;
      found = 1;
    }
  }
  if (!found) {
    return 0;
  }

  do {
    extended = 0;
    for (offset = 0; offset + stride <= map_size; offset += stride) {
      uint32_t dtype = 0;
      uint64_t dattr = 0;
      uint64_t dstart = 0;
      uint64_t dend = 0;
      uint64_t clipped_end;

      if (!zizhan_desc_bounds (map + offset, &dtype, &dattr, &dstart, &dend)) {
        continue;
      }
      if (dtype != ZIZHAN_EFI_CONVENTIONAL_MEM || (dattr & ZIZHAN_EFI_MEMORY_WB) == 0) {
        continue;
      }
      clipped_end = (dend < win_stop) ? dend : win_stop;
      if (dstart <= run_end && clipped_end > run_end) {
        run_end = clipped_end;
        extended = 1;
      }
    }
  } while (extended);

  *out_run_start = best_start;
  *out_run_end = run_end;
  return 1;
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

// Keep at most `budget` largest coalesced <4 GiB 2 MiB-aligned spans in ascending PA order
// so total owned_count never exceeds ZIZHAN_TIER2_MAX_OWNED_BANKS (<= 12 ptov_table entries).
static inline void
zizhan_push_bounded_low_bank (
  struct zizhan_ram_bank *top_low,
  uint64_t               *top_len_io,
  uint64_t                budget,
  uint64_t                seg_start,
  uint64_t                seg_bytes
  )
{
  uint64_t len = *top_len_io;
  uint64_t min_idx = 0;
  uint64_t k;

  if (budget == 0 || seg_bytes == 0) {
    return;
  }
  if (len < budget) {
    top_low[len].start = seg_start;
    top_low[len].size = seg_bytes;
    *top_len_io = len + 1U;
    return;
  }
  for (k = 1U; k < len; k++) {
    if (top_low[k].size <= top_low[min_idx].size) {
      min_idx = k;
    }
  }
  if (seg_bytes > top_low[min_idx].size) {
    for (k = min_idx; k + 1U < len; k++) {
      top_low[k] = top_low[k + 1U];
    }
    top_low[len - 1U].start = seg_start;
    top_low[len - 1U].size = seg_bytes;
  }
}

// Carve EfiConventionalMemory + EFI_MEMORY_WB sub-spans within a sorted array of candidate
// [start, start+size) windows. High (>=4 GiB) spans use 4 KiB page bounds; low (<4 GiB) spans
// are unlocked only when allow_low != 0, clipped inward to 2 MiB L2 block boundaries, verified
// against all 46 static/runtime hazards, and capped at ZIZHAN_TIER2_MAX_OWNED_BANKS total banks.
static inline uint64_t
zizhan_carve_wb_windows (
  const struct zizhan_ram_bank *windows,
  uint64_t                      window_count,
  int                           allow_low,
  uint64_t                      guard_base,
  uint64_t                      guard_bytes,
  const uint8_t                *map,
  uint64_t                      map_size,
  uint64_t                      stride,
  struct zizhan_ram_bank       *owned,
  uint64_t                     *owned_count_io,
  uint64_t                      total_bytes,
  uint64_t                      fb_start,
  uint64_t                      fb_end,
  uint64_t                      panel_start,
  uint64_t                      panel_end,
  uint64_t                      audio_start,
  uint64_t                      audio_end
  )
{
  struct zizhan_ram_bank top_low[ZIZHAN_TIER2_MAX_OWNED_BANKS];
  uint64_t top_low_len = 0;
  struct zizhan_ram_bank cur_low = { 0ULL, 0ULL };
  uint64_t low_budget;
  unsigned pass;
  uint64_t i;

  // Pass 0: reclaim >= 4 GiB high windows first so Tier 1 banks coalesce cleanly into owned[1..4].
  // Pass 1: when allow_low != 0, reclaim < 4 GiB windows clipped inward to 2 MiB L2 blocks.
  for (pass = 0U; pass < (allow_low ? 2U : 1U); pass++) {
    for (i = 0; i < window_count; i++) {
      uint64_t win_start = windows[i].start;
      uint64_t win_stop = windows[i].start + windows[i].size;
      uint64_t pos;

      if (pass == 0U) {
        if (win_start < ZIZHAN_HIGH_RAM_FLOOR) {
          win_start = ZIZHAN_HIGH_RAM_FLOOR;
        }
        if (win_stop > ZIZHAN_SMMU_36BIT_LIMIT) {
          win_stop = ZIZHAN_SMMU_36BIT_LIMIT;
        }
      } else {
        if (win_start < ZIZHAN_LOW_RAM_FLOOR) {
          win_start = ZIZHAN_LOW_RAM_FLOOR;
        }
        if (win_stop > ZIZHAN_HIGH_RAM_FLOOR) {
          win_stop = ZIZHAN_HIGH_RAM_FLOOR;
        }
      }
      if (win_start >= win_stop) {
        continue;
      }

      pos = win_start;
      while (pos < win_stop) {
        uint64_t run_start = 0;
        uint64_t run_end = 0;
        uint64_t cur;

        if (!zizhan_next_wb_conv_run (map, map_size, stride, pos, win_stop, &run_start, &run_end)) {
          break;
        }
        cur = run_start;
        while (cur < run_end) {
          uint64_t next_cut = run_end;
          uint64_t offset;
          uint64_t j;
          int stepped = 0;

          if (zizhan_step_static_hazards (guard_base, guard_bytes, fb_start, fb_end,
                                          panel_start, panel_end, audio_start, audio_end,
                                          &cur, &next_cut)) {
            continue;
          }
          // Fail-closed against overlapping non-(Conv|WB) UEFI descriptors (BsData, RtData, Reserv, non-WB).
          for (offset = 0; offset + stride <= map_size; offset += stride) {
            uint32_t dtype = 0;
            uint64_t dattr = 0;
            uint64_t dstart = 0;
            uint64_t dend = 0;
            if (!zizhan_desc_bounds (map + offset, &dtype, &dattr, &dstart, &dend)) {
              continue;
            }
            if (dtype == ZIZHAN_EFI_CONVENTIONAL_MEM && (dattr & ZIZHAN_EFI_MEMORY_WB) != 0) {
              continue;
            }
            if (zizhan_step_exclusion (dstart, dend, &cur, &next_cut)) {
              stepped = 1;
              break;
            }
          }
          if (stepped) {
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

          if (pass == 0U) {
            uint64_t seg_start = (cur + ZIZHAN_EFI_PAGE_MASK) & ~ZIZHAN_EFI_PAGE_MASK;
            uint64_t seg_end = next_cut & ~ZIZHAN_EFI_PAGE_MASK;
            if (seg_start < seg_end &&
                !zizhan_overlaps_any_hazard (seg_start, seg_end, guard_base, guard_bytes,
                                             fb_start, fb_end, panel_start, panel_end,
                                             audio_start, audio_end) &&
                total_bytes < ZIZHAN_XNU_MAX_RAM_BYTES) {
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
          } else {
            uint64_t seg_start = (cur + ZIZHAN_L2_BLOCK_MASK) & ~ZIZHAN_L2_BLOCK_MASK;
            uint64_t seg_end = next_cut & ~ZIZHAN_L2_BLOCK_MASK;
            if (seg_start < seg_end &&
                !zizhan_overlaps_any_hazard (seg_start, seg_end, guard_base, guard_bytes,
                                             fb_start, fb_end, panel_start, panel_end,
                                             audio_start, audio_end)) {
              uint64_t seg_bytes = seg_end - seg_start;
              low_budget = (*owned_count_io < ZIZHAN_TIER2_MAX_OWNED_BANKS)
                           ? ((uint64_t)ZIZHAN_TIER2_MAX_OWNED_BANKS - *owned_count_io)
                           : 0ULL;
              if (cur_low.size > 0 && cur_low.start + cur_low.size == seg_start) {
                cur_low.size += seg_bytes;
              } else {
                if (cur_low.size > 0) {
                  zizhan_push_bounded_low_bank (top_low, &top_low_len, low_budget, cur_low.start, cur_low.size);
                }
                cur_low.start = seg_start;
                cur_low.size = seg_bytes;
              }
            }
          }
          cur = next_cut;
        }
        pos = run_end;
      }
    }
  }

  if (allow_low) {
    low_budget = (*owned_count_io < ZIZHAN_TIER2_MAX_OWNED_BANKS)
                 ? ((uint64_t)ZIZHAN_TIER2_MAX_OWNED_BANKS - *owned_count_io)
                 : 0ULL;
    if (cur_low.size > 0) {
      zizhan_push_bounded_low_bank (top_low, &top_low_len, low_budget, cur_low.start, cur_low.size);
    }
    for (i = 0; i < top_low_len; i++) {
      uint64_t seg_start = top_low[i].start;
      uint64_t seg_bytes = top_low[i].size;
      if (total_bytes >= ZIZHAN_XNU_MAX_RAM_BYTES) {
        break;
      }
      {
        uint64_t room = (ZIZHAN_XNU_MAX_RAM_BYTES - total_bytes) & ~ZIZHAN_L2_BLOCK_MASK;
        if (seg_bytes > room) {
          seg_bytes = room;
        }
      }
      if (seg_bytes > 0 &&
          !zizhan_overlaps_any_hazard (seg_start, seg_start + seg_bytes, guard_base, guard_bytes,
                                       fb_start, fb_end, panel_start, panel_end,
                                       audio_start, audio_end)) {
        total_bytes += zizhan_insert_or_coalesce_extra_bank (
          owned, owned_count_io, seg_start, seg_start + seg_bytes);
      }
    }
  }

  return total_bytes;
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
  uint64_t                audio_bytes,
  const char             *cmdline
  )
{
  struct zizhan_ram_bank windows[ZIZHAN_RAM_MAX_BANKS];
  uint64_t contract_ver = 0;
  uint64_t guard_base = 0;
  uint64_t guard_bytes = 0;
  uint64_t total_bytes = 0;
  uint64_t fb_start = 0;
  uint64_t fb_end = 0;
  uint64_t panel_start = 0;
  uint64_t panel_end = 0;
  uint64_t audio_start = 0;
  uint64_t audio_end = 0;
  int effective_tier;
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

  // pong_ram_banks=0 unconditionally collapses to the primary bootstrap window owned[0].
  if (zizhan_pong_ram_banks_disabled (cmdline)) {
    *owned_count_io = 1ULL;
    if (wire_out != 0) {
      for (i = 0; i < ZIZHAN_RAM_WIRE_BYTES; i++) {
        wire_out[i] = 0;
      }
    }
    return owned[0].size;
  }

  if (wire_out == 0 || map == 0 ||
      stride < sizeof (struct zizhan_efi_mem_desc) ||
      map_size < stride || (map_size % stride) != 0) {
    return total_bytes;
  }
  if (!zizhan_mem_contract_valid (tree, tree_size, tier1_offset, allowed_offset, allowed_count,
                                  &contract_ver, &guard_base, &guard_bytes)) {
    return total_bytes;
  }

  effective_tier = zizhan_effective_mem_tier (contract_ver, cmdline);
  if (effective_tier <= 0) {
    return zizhan_write_ram_wire (wire_out, owned, *owned_count_io);
  }

  if (video != 0 && video[0] != 0 && video[2] != 0 && video[4] != 0 &&
      video[4] <= ZIZHAN_MAX_U64 / video[2]) {
    (void)zizhan_page_span (video[0], video[2] * video[4], &fb_start, &fb_end);
  }
  (void)zizhan_page_span (panel_pa, panel_bytes, &panel_start, &panel_end);
  (void)zizhan_page_span (audio_pa, audio_bytes, &audio_start, &audio_end);

  for (i = 0; i < allowed_count; i++) {
    const uint8_t *entry = tree + allowed_offset + i * 16ULL;
    windows[i].start = zizhan_get_le64 (entry);
    windows[i].size = zizhan_get_le64 (entry + 8U);
  }

  (void)zizhan_carve_wb_windows (
    windows, allowed_count, (effective_tier >= 2) ? 1 : 0,
    guard_base, guard_bytes, map, map_size, stride,
    owned, owned_count_io, total_bytes,
    fb_start, fb_end, panel_start, panel_end, audio_start, audio_end
  );

  return zizhan_write_ram_wire (wire_out, owned, *owned_count_io);
}

#endif
