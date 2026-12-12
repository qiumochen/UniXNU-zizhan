// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test suite for drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h.
#include <assert.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../../../drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h"

enum {
  EFI_RESERVED_MEM = 0U,
  EFI_LOADER_CODE = 1U,
  EFI_LOADER_DATA = 2U,
  EFI_BS_CODE = 3U,
  EFI_BS_DATA = 4U,
  EFI_RT_DATA = 6U,
  EFI_CONV_MEM = 7U,
  EFI_MMIO_MEM = 11U
};

static const struct zizhan_ram_bank k_tier2_allowed[9] = {
  { 0xA2E00000ULL, 0x3200000ULL },
  { 0xA8000000ULL, 0x10000000ULL },
  { 0xBAB00000ULL, 0x500000ULL },
  { 0xE5700000ULL, 0x3100000ULL },
  { 0xF4600000ULL, 0xBA00000ULL },
  { 0x800000000ULL, 0x30000000ULL },
  { 0x840000000ULL, 0x40000000ULL },
  { 0x880010000ULL, 0x7FFF0000ULL },
  { 0x900000000ULL, 0x180000000ULL }
};

static void
put_tier1_tree (
  uint8_t                      *buf,
  uint64_t                     *out_tier1_off,
  uint64_t                     *out_allowed_off,
  const struct zizhan_ram_bank *allowed,
  uint64_t                      allowed_count,
  uint64_t                      ver,
  uint64_t                      guard_base,
  uint64_t                      guard_bytes
  )
{
  uint64_t i;
  *out_tier1_off = 16U;
  zizhan_put_le64 (buf + 16U, ver);
  zizhan_put_le64 (buf + 24U, guard_base);
  zizhan_put_le64 (buf + 32U, guard_bytes);
  *out_allowed_off = 48U;
  for (i = 0; i < allowed_count; i++) {
    zizhan_put_le64 (buf + 48U + i * 16U, allowed[i].start);
    zizhan_put_le64 (buf + 56U + i * 16U, allowed[i].size);
  }
}

static void
put_desc (
  uint8_t  *map,
  uint64_t  stride,
  uint64_t  idx,
  uint32_t  type,
  uint64_t  pa,
  uint64_t  bytes,
  uint64_t  attr
  )
{
  uint8_t *d = map + idx * stride;
  memset (d, 0, (size_t)stride);
  d[0] = (uint8_t)(type & 0xFFU);
  d[1] = (uint8_t)((type >> 8) & 0xFFU);
  d[2] = (uint8_t)((type >> 16) & 0xFFU);
  d[3] = (uint8_t)((type >> 24) & 0xFFU);
  zizhan_put_le64 (d + 8U, pa);
  zizhan_put_le64 (d + 24U, bytes / ZIZHAN_EFI_PAGE_SIZE);
  zizhan_put_le64 (d + 32U, attr);
}

static uint64_t
overlap_bytes_between (uint64_t a_start, uint64_t a_end, uint64_t b_start, uint64_t b_end)
{
  uint64_t lo = (a_start > b_start) ? a_start : b_start;
  uint64_t hi = (a_end < b_end) ? a_end : b_end;
  if (lo >= hi) {
    return 0ULL;
  }
  return hi - lo;
}

static void
init_pre_exit_high_owned (struct zizhan_ram_bank *owned, uint64_t *owned_count_out)
{
  memset (owned, 0, sizeof (*owned) * ZIZHAN_RAM_MAX_BANKS);
  owned[0] = (struct zizhan_ram_bank){ 0x880200000ULL, 0x100000000ULL };
  owned[1] = (struct zizhan_ram_bank){ 0x800000000ULL, 0x30000000ULL };
  owned[2] = (struct zizhan_ram_bank){ 0x840000000ULL, 0x40000000ULL };
  owned[3] = (struct zizhan_ram_bank){ 0x880010000ULL, 0x1F0000ULL };
  owned[4] = (struct zizhan_ram_bank){ 0x980200000ULL, 0xEFE00000ULL };
  *owned_count_out = 5ULL;
}

static void
test_cmdline_parser (void)
{
  assert (zizhan_tier1_cmdline_enabled (NULL) == 1);
  assert (zizhan_tier1_cmdline_enabled ("") == 1);
  assert (zizhan_tier1_cmdline_enabled ("-v keepsyms=1 cpus=8 pong_autoreset=300") == 1);
  assert (zizhan_tier1_cmdline_enabled ("-v zizhan_mem_tier=0 cpus=8") == 0);
  assert (zizhan_tier1_cmdline_enabled ("zizhan_mem_tier=0 zizhan_mem_tier=1") == 1);
  assert (zizhan_tier1_cmdline_enabled ("zizhan_mem_tier=1 zizhan_mem_tier=0") == 0);
  assert (zizhan_tier1_cmdline_enabled ("zizhan_mem_tier=1 pong_ram_banks=0") == 0);
  assert (zizhan_tier1_cmdline_enabled ("foo_zizhan_mem_tier=0 bar_pong_ram_banks=0") == 1);

  assert (zizhan_pong_ram_banks_disabled (NULL) == 0);
  assert (zizhan_pong_ram_banks_disabled ("bar_pong_ram_banks=0") == 0);
  assert (zizhan_pong_ram_banks_disabled ("-v pong_ram_banks=0 cpus=8") == 1);

  // Version 1 clamps zizhan_mem_tier=2 down to 1:
  assert (zizhan_effective_mem_tier (1ULL, "zizhan_mem_tier=2") == 1);
  // Version 2 requires explicit zizhan_mem_tier=2:
  assert (zizhan_effective_mem_tier (2ULL, NULL) == 1);
  assert (zizhan_effective_mem_tier (2ULL, "") == 1);
  assert (zizhan_effective_mem_tier (2ULL, "-v keepsyms=1 cpus=8") == 1);
  assert (zizhan_effective_mem_tier (2ULL, "zizhan_mem_tier=2") == 2);
  assert (zizhan_effective_mem_tier (2ULL, "zizhan_mem_tier=2 zizhan_mem_tier=1") == 1);
  assert (zizhan_effective_mem_tier (2ULL, "zizhan_mem_tier=2 zizhan_mem_tier=0") == 0);
  assert (zizhan_effective_mem_tier (2ULL, "zizhan_mem_tier=2 pong_ram_banks=0") == 0);
  assert (zizhan_effective_mem_tier (3ULL, "zizhan_mem_tier=2") == 0);
}

static void
test_contract_validation (void)
{
  static const struct zizhan_ram_bank good_allowed[4] = {
    { 0x800000000ULL, 0x30000000ULL },
    { 0x840000000ULL, 0x40000000ULL },
    { 0x880010000ULL, 0x7FFF0000ULL },
    { 0x900000000ULL, 0x180000000ULL }
  };
  uint8_t tree[512];
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  uint64_t ver = 0;
  uint64_t gb = 0;
  uint64_t gs = 0;

  memset (tree, 0, sizeof (tree));
  put_tier1_tree (tree, &t_off, &a_off, good_allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);
  assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 4U, &gb, &gs) == 1);
  assert (gb == 0x880000000ULL && gs == 0x10000ULL);

  // Version 2 rejected by strict Tier 1 validator, accepted by unified mem contract validator:
  put_tier1_tree (tree, &t_off, &a_off, k_tier2_allowed, 9U, 2ULL, 0x880000000ULL, 0x10000ULL);
  assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 9U, &gb, &gs) == 0);
  assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 9U, &ver, &gb, &gs) == 1);
  assert (ver == 2ULL && gb == 0x880000000ULL && gs == 0x10000ULL);

  // Wrong M3 guard rejected
  put_tier1_tree (tree, &t_off, &a_off, good_allowed, 4U, 1ULL, 0x880000000ULL, 0x4000ULL);
  assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 4U, &gb, &gs) == 0);

  // Low <4 GiB range rejected by Tier 1 contract
  {
    struct zizhan_ram_bank low_bad[2] = {
      { 0xA8000000ULL, 0x10000000ULL },
      { 0x800000000ULL, 0x30000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, low_bad, 2U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 2U, &gb, &gs) == 0);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 2U, &ver, &gb, &gs) == 0);
  }

  // UEFI Core [0xa7000000, 0xa8000000) rejected even under Tier 2 contract
  {
    struct zizhan_ram_bank uefi_core_bad[2] = {
      { 0xA7000000ULL, 0x100000ULL },
      { 0x800000000ULL, 0x30000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, uefi_core_bad, 2U, 2ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 2U, &ver, &gb, &gs) == 0);
  }

  // 28 GiB architectural gap [0x1_0000_0000, 0x8_0000_0000) rejected under Tier 2 contract
  {
    struct zizhan_ram_bank gap_bad[1] = {
      { 0x200000000ULL, 0x10000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, gap_bad, 1U, 2ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &ver, &gb, &gs) == 0);
  }

  // Overlap with 0x880000000 guard rejected
  {
    struct zizhan_ram_bank m3_bad[2] = {
      { 0x840000000ULL, 0xC0000000ULL },
      { 0x900000000ULL, 0x180000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, m3_bad, 2U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 2U, &gb, &gs) == 0);
  }

  // Overlap with Gunyah HYP Reserved [0x830000000, 0x840000000) rejected
  {
    struct zizhan_ram_bank hyp_bad[1] = {
      { 0x800000000ULL, 0x39900000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, hyp_bad, 1U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &gb, &gs) == 0);
  }

  // Exceeding 36-bit SMMU limit 0x10_0000_0000 rejected
  {
    struct zizhan_ram_bank smmu_bad[1] = {
      { 0xFF0000000ULL, 0x20000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, smmu_bad, 1U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &gb, &gs) == 0);
  }
}

static void
test_fastboot_full_256m_reclaim (void)
{
  static const struct zizhan_ram_bank allowed[4] = {
    { 0x800000000ULL, 0x30000000ULL },
    { 0x840000000ULL, 0x40000000ULL },
    { 0x880010000ULL, 0x7FFF0000ULL },
    { 0x900000000ULL, 0x180000000ULL }
  };
  uint8_t tree[256];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[12 * 48];
  const uint64_t stride = 48U;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 0;
  uint64_t video[6] = { 0xB8000000ULL, 1ULL, 8704ULL, 2160ULL, 1916ULL, 32ULL };
  uint64_t total;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0xAA, sizeof (wire));
  put_tier1_tree (tree, &t_off, &a_off, allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);
  init_pre_exit_high_owned (owned, &owned_count);

  put_desc (map, stride, 0, EFI_CONV_MEM, 0x80640000ULL, 0x1C0000ULL, 0x1ULL);
  put_desc (map, stride, 1, EFI_RESERVED_MEM, 0x85200000ULL, 0x1DC00000ULL, 0x1ULL);
  put_desc (map, stride, 2, EFI_BS_DATA, 0xA7400000ULL, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 3, EFI_CONV_MEM, 0xA8000000ULL, 0x8000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 4, EFI_LOADER_DATA, 0x800000000ULL, 0x30000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 5, EFI_RESERVED_MEM, 0x830000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 6, EFI_LOADER_DATA, 0x840000000ULL, 0x40000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 7, EFI_RESERVED_MEM, 0x880000000ULL, 0x10000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 8, EFI_LOADER_DATA, 0x880010000ULL, 0x1F0000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 9, EFI_LOADER_CODE, 0x880200000ULL, 0x100000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 10, EFI_LOADER_DATA, 0x980200000ULL, 0xEFE00000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 11, EFI_CONV_MEM, 0xA70000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 4U,
    wire, map, sizeof (map), stride,
    owned, &owned_count, video,
    0xB0000000ULL, 0x8000000ULL,
    0xAFFEF000ULL, 0x10000ULL,
    NULL
  );

  assert (total == (9984ULL * 1024ULL * 1024ULL - 0x10000ULL));
  assert (owned_count == 5U);
  assert (owned[0].start == 0x880200000ULL && owned[0].size == 0x100000000ULL);
  assert (owned[4].start == 0x980200000ULL && owned[4].size == 0xFFE00000ULL);

  assert (zizhan_get_le64 (wire) == 1ULL);
  assert (zizhan_get_le64 (wire + 8U) == 5ULL);
  assert (zizhan_get_le64 (wire + 16U) == total);
  assert (zizhan_get_le64 (wire + 24U) == 0ULL);
  assert (zizhan_get_le64 (wire + 32U) == owned[0].start);
  assert (zizhan_get_le64 (wire + 40U) == owned[0].size);
}

static void
test_m3_allocate_high_and_callback_carveout (void)
{
  static const struct zizhan_ram_bank allowed[4] = {
    { 0x800000000ULL, 0x30000000ULL },
    { 0x840000000ULL, 0x40000000ULL },
    { 0x880010000ULL, 0x7FFF0000ULL },
    { 0x900000000ULL, 0x180000000ULL }
  };
  uint8_t tree[256];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[6 * 48];
  const uint64_t stride = 48U;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 5U;
  uint64_t total;
  uint64_t i;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0, sizeof (wire));
  memset (owned, 0, sizeof (owned));
  put_tier1_tree (tree, &t_off, &a_off, allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);

  owned[0] = (struct zizhan_ram_bank){ 0x880200000ULL, 0x100000000ULL };
  owned[1] = (struct zizhan_ram_bank){ 0x800000000ULL, 0x30000000ULL };
  owned[2] = (struct zizhan_ram_bank){ 0x840000000ULL, 0x40000000ULL };
  owned[3] = (struct zizhan_ram_bank){ 0x880010000ULL, 0x1F0000ULL };
  owned[4] = (struct zizhan_ram_bank){ 0x980200000ULL, 0xE9E00000ULL };

  put_desc (map, stride, 0, EFI_CONV_MEM, 0xA6A000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 1, EFI_BS_DATA, 0xA70000000ULL, 0x10000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 2, EFI_CONV_MEM, 0xA70010000ULL, 0x5FE0000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 3, EFI_RT_DATA, 0xA75FF0000ULL, 0x1000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 4, EFI_CONV_MEM, 0xA75FF1000ULL, 0x400F000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 5, EFI_RESERVED_MEM, 0xA7A000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 4U,
    wire, map, sizeof (map), stride,
    owned, &owned_count, NULL, 0, 0, 0, 0,
    ""
  );

  assert (total == (9632ULL * 1024ULL * 1024ULL - 0x10000ULL) + (0x10000000ULL - 0x11000ULL));
  for (i = 0; i < owned_count; i++) {
    uint64_t b = owned[i].start;
    uint64_t e = b + owned[i].size;
    assert (!zizhan_spans_overlap (b, e, 0x880000000ULL, 0x880010000ULL));
    assert (!zizhan_spans_overlap (b, e, 0xA70000000ULL, 0xA70010000ULL));
    assert (!zizhan_spans_overlap (b, e, 0xA75FF0000ULL, 0xA75FF1000ULL));
    assert (!zizhan_spans_overlap (b, e, 0xA7A000000ULL, 0xA80000000ULL));
  }
}

static void
test_defense_in_depth_hazard_and_non_wb_rejection (void)
{
  static const struct zizhan_ram_bank allowed[4] = {
    { 0x800000000ULL, 0x30000000ULL },
    { 0x840000000ULL, 0x40000000ULL },
    { 0x880010000ULL, 0x7FFF0000ULL },
    { 0x900000000ULL, 0x180000000ULL }
  };
  uint8_t tree[256];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[3 * 48];
  const uint64_t stride = 48U;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 1U;
  uint64_t video[6] = { 0xA78000000ULL, 1ULL, 4096ULL, 1024ULL, 4096ULL, 32ULL };
  uint64_t total;
  uint64_t i;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0, sizeof (wire));
  memset (owned, 0, sizeof (owned));
  put_tier1_tree (tree, &t_off, &a_off, allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);
  owned[0] = (struct zizhan_ram_bank){ 0x900000000ULL, 0x100000000ULL };

  put_desc (map, stride, 0, EFI_CONV_MEM, 0xA70000000ULL, 0x4000000ULL, 0x1ULL);
  put_desc (map, stride, 1, EFI_CONV_MEM, 0x87FF00000ULL, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, 2, EFI_CONV_MEM, 0xA74000000ULL, 0xC000000ULL, ZIZHAN_EFI_MEMORY_WB);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 4U,
    wire, map, sizeof (map), stride,
    owned, &owned_count, video, 0, 0, 0, 0,
    NULL
  );

  assert (total == 0x100000000ULL + 0x100000ULL + 0xF0000ULL + 0x4000000ULL + 0x7000000ULL);
  for (i = 0; i < owned_count; i++) {
    uint64_t b = owned[i].start;
    uint64_t e = b + owned[i].size;
    assert (!zizhan_spans_overlap (b, e, 0xA70000000ULL, 0xA74000000ULL));
    assert (!zizhan_spans_overlap (b, e, 0x880000000ULL, 0x880010000ULL));
    assert (!zizhan_spans_overlap (b, e, 0xA78000000ULL, 0xA79000000ULL));
  }
}

// 1. All 39 no-map + 3 physical holes + 4 hardware/runtime hazards (46 total) forged as Conv|WB.
static void
test_tier2_all_39_nomap_and_holes_rejected (const char *hazards_file)
{
  const uint64_t panel_pa = 0xAA000000ULL;
  const uint64_t panel_bytes = 0x8000000ULL;
  const uint64_t audio_pa = 0xF9DAA000ULL;
  const uint64_t audio_bytes = 0x10000ULL;
  const struct zizhan_hazard_span *nomap = zizhan_nomap_spans ();
  const struct zizhan_hazard_span *holes = zizhan_phys_hole_spans ();
  struct zizhan_hazard_span hazards[46];
  unsigned hcount = 0U;
  uint8_t tree[512];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[64 * 48];
  const uint64_t stride = 48U;
  uint64_t desc_count = 0;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 0;
  uint64_t video[6] = { 0xB8000000ULL, 1ULL, 8704ULL, 2160ULL, 1916ULL, 32ULL };
  uint64_t total;
  uint64_t overlap_sum = 0;
  unsigned h;
  uint64_t i;

  if (hazards_file != NULL) {
    FILE *fp = fopen (hazards_file, "r");
    char line[256];
    assert (fp != NULL);
    while (fgets (line, (int)sizeof (line), fp) != NULL) {
      unsigned long long s = 0ULL;
      unsigned long long e = 0ULL;
      if (line[0] == '#' || line[0] == '\n' || line[0] == '\r') {
        continue;
      }
      if (sscanf (line, "%llx %llx", &s, &e) == 2) {
        assert (hcount < 46U);
        hazards[hcount].start = (uint64_t)s;
        hazards[hcount].end = (uint64_t)e;
        hcount++;
      }
    }
    fclose (fp);
    assert (hcount == 46U);
    // Verify live dts/zizhan.dts parsed hazards match ZizhanMemoryReclaim.h 1:1
    for (h = 0U; h < 39U; h++) {
      assert (hazards[h].start == nomap[h].start);
      assert (hazards[h].end == nomap[h].end);
    }
    for (h = 0U; h < 3U; h++) {
      assert (hazards[39U + h].start == holes[h].start);
      assert (hazards[39U + h].end == holes[h].end);
    }
  } else {
    for (h = 0U; h < 39U; h++) {
      hazards[hcount++] = nomap[h];
    }
    for (h = 0U; h < 3U; h++) {
      hazards[hcount++] = holes[h];
    }
    hazards[hcount++] = (struct zizhan_hazard_span){ ZIZHAN_XBL_RAMDUMP_BASE, ZIZHAN_XBL_RAMDUMP_END };
    hazards[hcount++] = (struct zizhan_hazard_span){ ZIZHAN_UEFI_CORE_GUARD_BASE, ZIZHAN_UEFI_CORE_GUARD_END };
    hazards[hcount++] = (struct zizhan_hazard_span){ panel_pa, panel_pa + panel_bytes };
    hazards[hcount++] = (struct zizhan_hazard_span){ audio_pa, audio_pa + audio_bytes };
    assert (hcount == 46U);
  }

  // (A) Contract gate: tampering /chosen/pong-allocatable-ram with any of the 44 static DT/FW hazards must fail.
  for (h = 0U; h < 44U; h++) {
    uint64_t b = hazards[h].start & ~ZIZHAN_XNU_PAGE_MASK;
    uint64_t e = (hazards[h].end + ZIZHAN_XNU_PAGE_MASK) & ~ZIZHAN_XNU_PAGE_MASK;
    struct zizhan_ram_bank bad_allowed[1];
    uint64_t ver = 0;
    uint64_t gb = 0;
    uint64_t gs = 0;

    bad_allowed[0].start = b;
    bad_allowed[0].size = e - b;
    memset (tree, 0, sizeof (tree));
    put_tier1_tree (tree, &t_off, &a_off, bad_allowed, 1U, 2ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &ver, &gb, &gs) == 0);
  }

  // (B) End-to-end zizhan_reclaim_post_exit_ram with all 46 hazards forged as EfiConventionalMemory | EFI_MEMORY_WB
  //     plus all legitimate L1..L5 and Tier 1 WB ranges.
  memset (tree, 0, sizeof (tree));
  memset (wire, 0, sizeof (wire));
  memset (map, 0, sizeof (map));
  put_tier1_tree (tree, &t_off, &a_off, k_tier2_allowed, 9U, 2ULL, 0x880000000ULL, 0x10000ULL);
  init_pre_exit_high_owned (owned, &owned_count);

  for (h = 0U; h < 46U; h++) {
    put_desc (map, stride, desc_count++, EFI_CONV_MEM,
              hazards[h].start, hazards[h].end - hazards[h].start, ZIZHAN_EFI_MEMORY_WB);
  }
  // Legitimate non-hazard WB sub-ranges around panel_pool and audio_dma + high Tier 1:
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA2E00000ULL, 0x3200000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA8000000ULL, 0x2000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xB2000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xBAB00000ULL, 0x500000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xE5700000ULL, 0x3100000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xF4600000ULL, 0x57AA000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xF9DBA000ULL, 0x6246000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA70000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, video,
    panel_pa, panel_bytes, audio_pa, audio_bytes,
    "zizhan_mem_tier=2"
  );

  // Expected: 9983.9375 MiB high + (50 + 32 + 96 + 4 + 48 + 86 + 98 = 414 MiB) <4 GiB 2 MiB-aligned
  assert (total == (9984ULL * 1024ULL * 1024ULL - 0x10000ULL) + (414ULL * 1024ULL * 1024ULL));
  assert (owned_count == 12U);
  for (i = 0; i < owned_count; i++) {
    uint64_t b = owned[i].start;
    uint64_t e = b + owned[i].size;
    if (b < ZIZHAN_HIGH_RAM_FLOOR) {
      assert (((b | owned[i].size) & ZIZHAN_L2_BLOCK_MASK) == 0ULL);
    }
    for (h = 0U; h < 46U; h++) {
      overlap_sum += overlap_bytes_between (b, e, hazards[h].start, hazards[h].end);
    }
  }
  assert (overlap_sum == 0ULL);

  // (C) Defense-in-depth raw full-envelope bypass sweep: even if raw [2 GiB, 4 GiB) and [32 GiB, 42 GiB)
  //     windows were passed directly to zizhan_carve_wb_windows with one giant malicious Conv|WB descriptor,
  //     the built-in C static exclusion tables still reject all 46 hazards with 0 bytes overlap.
  {
    struct zizhan_ram_bank raw_windows[2] = {
      { 0x80000000ULL, 0x80000000ULL },
      { 0x800000000ULL, 0x280000000ULL }
    };
    uint8_t giant_map[2 * 48];
    struct zizhan_ram_bank raw_owned[ZIZHAN_RAM_MAX_BANKS];
    uint64_t raw_owned_count = 0;
    uint64_t pre_total = 0;

    init_pre_exit_high_owned (raw_owned, &raw_owned_count);
    for (i = 0; i < raw_owned_count; i++) {
      pre_total += raw_owned[i].size;
    }
    put_desc (giant_map, stride, 0, EFI_CONV_MEM, 0x80000000ULL, 0x80000000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (giant_map, stride, 1, EFI_CONV_MEM, 0x800000000ULL, 0x280000000ULL, ZIZHAN_EFI_MEMORY_WB);

    (void)zizhan_carve_wb_windows (
      raw_windows, 2U, 1,
      ZIZHAN_M3_HIGH_GUARD_BASE, ZIZHAN_M3_HIGH_GUARD_BYTES,
      giant_map, sizeof (giant_map), stride,
      raw_owned, &raw_owned_count, pre_total,
      video[0], video[0] + 0x2B00000ULL,
      panel_pa, panel_pa + panel_bytes,
      audio_pa, audio_pa + audio_bytes
    );
    assert (raw_owned_count <= ZIZHAN_TIER2_MAX_OWNED_BANKS);
    for (i = 0; i < raw_owned_count; i++) {
      uint64_t b = raw_owned[i].start;
      uint64_t e = b + raw_owned[i].size;
      for (h = 0U; h < 46U; h++) {
        assert (overlap_bytes_between (b, e, hazards[h].start, hazards[h].end) == 0ULL);
      }
    }
  }

  printf ("TIER2_46_HAZARDS_PASS hazards_checked=%u overlap_bytes=%" PRIu64 " owned_count=%" PRIu64 "\n",
          hcount, overlap_sum, owned_count);
}

// 2. 40 alternating 4 KiB BsData/RtData and Conv|WB fragments in DXE Heap [0xf800_0000, 0x1_0000_0000).
static void
test_tier2_dxe_heap_fragmentation_2m_coalesce (void)
{
  const uint64_t stride = 48U;
  uint8_t tree[512];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[80 * 48];
  struct zizhan_hazard_span bs_rt_spans[40];
  unsigned bs_rt_count = 0U;
  uint64_t desc_count = 0;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 0;
  uint64_t total;
  uint64_t low_unaligned = 0;
  uint64_t bs_rt_overlap = 0;
  uint64_t cursor;
  unsigned seg;
  uint64_t i;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0, sizeof (wire));
  memset (map, 0, sizeof (map));
  put_tier1_tree (tree, &t_off, &a_off, k_tier2_allowed, 9U, 2ULL, 0x880000000ULL, 0x10000ULL);
  init_pre_exit_high_owned (owned, &owned_count);

  // L1..L4 + L5a (split across a non-2MiB boundary 0xf510_0000 to verify adjacent Conv|WB coalescing!)
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA2E00000ULL, 0x3200000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA8000000ULL, 0x2000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xB2000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xBAB00000ULL, 0x500000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xE5700000ULL, 0x3100000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xF4600000ULL, 0x0B00000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xF5100000ULL, 0x2F00000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA70000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);

  // Construct 40 alternating descriptors inside DXE Heap [0xf800_0000, 0x1_0000_0000):
  // 20 x 4 KiB BsData/RtData (including Map buffer itself at 0xf800_0000) interleaved with 20 Conv|WB spans
  // of varying sub-2MiB (1.5 MiB) and multi-2MiB (6 MiB / 10 MiB) sizes totaling exact 128 MiB.
  cursor = 0xF8000000ULL;
  for (seg = 0U; seg < 20U; seg++) {
    uint32_t busy_type = ((seg & 1U) == 0U) ? EFI_BS_DATA : EFI_RT_DATA;
    uint64_t free_bytes;

    put_desc (map, stride, desc_count++, busy_type, cursor, 0x1000ULL, ZIZHAN_EFI_MEMORY_WB);
    bs_rt_spans[bs_rt_count++] = (struct zizhan_hazard_span){ cursor, cursor + 0x1000ULL };
    cursor += 0x1000ULL;

    if (seg < 16U) {
      // 16 x (4 KiB busy + 0x17F000 sub-2MiB Conv) = 16 * 1.5 MiB = 24 MiB (all sub-2MiB -> must be dropped!)
      free_bytes = 0x17F000ULL;
    } else if (seg < 19U) {
      // 3 x (4 KiB busy + 0x1BFFF000 / 3 -> 28 MiB - 4 KiB Conv each) = 84 MiB -> 26 MiB 2MiB-aligned each
      free_bytes = (28ULL * 1024ULL * 1024ULL) - 0x1000ULL;
    } else {
      // Tail to 0x1_0000_0000: 20 MiB - 4 KiB -> [0xfec0_1000, 0x1_0000_0000) -> 18 MiB [0xfee0_0000, 0x1_0000_0000)
      free_bytes = 0x100000000ULL - cursor;
    }
    put_desc (map, stride, desc_count++, EFI_CONV_MEM, cursor, free_bytes, ZIZHAN_EFI_MEMORY_WB);
    cursor += free_bytes;
  }
  assert (cursor == 0x100000000ULL);
  assert (bs_rt_count == 20U);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL,
    0xAA000000ULL, 0x8000000ULL,
    0xF9DAA000ULL, 0x10000ULL,
    "zizhan_mem_tier=2"
  );

  assert (owned_count <= ZIZHAN_TIER2_MAX_OWNED_BANKS);
  // Verify split L5a [0xf4600000, 0xf5100000) + [0xf5100000, 0xf8000000) coalesced cleanly into full 58 MiB!
  {
    int saw_full_l5a = 0;
    for (i = 0; i < owned_count; i++) {
      uint64_t b = owned[i].start;
      uint64_t e = b + owned[i].size;
      unsigned k;
      if (b < ZIZHAN_HIGH_RAM_FLOOR) {
        if (((b | owned[i].size) & ZIZHAN_L2_BLOCK_MASK) != 0ULL) {
          low_unaligned++;
        }
        if (b == 0xF4600000ULL && owned[i].size == 0x3A00000ULL) {
          saw_full_l5a = 1;
        }
      }
      for (k = 0U; k < bs_rt_count; k++) {
        bs_rt_overlap += overlap_bytes_between (b, e, bs_rt_spans[k].start, bs_rt_spans[k].end);
      }
      bs_rt_overlap += overlap_bytes_between (b, e, 0xAA000000ULL, 0xB2000000ULL);
      bs_rt_overlap += overlap_bytes_between (b, e, 0xF9DAA000ULL, 0xF9DBA000ULL);
    }
    assert (saw_full_l5a == 1);
  }
  assert (low_unaligned == 0ULL);
  assert (bs_rt_overlap == 0ULL);
  assert (total > (10272ULL * 1024ULL * 1024ULL));

  // Extreme fragmentation sub-test: 16 disjoint 2 MiB Conv blocks separated by 4 KiB RtData every 4 MiB
  // (total candidate <4G segments = 5 + 1 + 32 = 38 > budget 7 -> owned_count MUST stay capped at 12!).
  {
    uint8_t map2[96 * 48];
    uint64_t dc2 = 0;
    struct zizhan_ram_bank owned2[ZIZHAN_RAM_MAX_BANKS];
    uint64_t count2 = 0;

    memset (map2, 0, sizeof (map2));
    init_pre_exit_high_owned (owned2, &count2);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xA2E00000ULL, 0x3200000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xA8000000ULL, 0x2000000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xB2000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xBAB00000ULL, 0x500000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xE5700000ULL, 0x3100000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xF4600000ULL, 0x3A00000ULL, ZIZHAN_EFI_MEMORY_WB);
    put_desc (map2, stride, dc2++, EFI_CONV_MEM, 0xA70000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);
    for (seg = 0U; seg < 16U; seg++) {
      uint64_t base = 0xF8000000ULL + (uint64_t)seg * 0x800000ULL;
      if (base + 0x400000ULL > 0x100000000ULL) {
        break;
      }
      put_desc (map2, stride, dc2++, EFI_CONV_MEM, base, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB);
      put_desc (map2, stride, dc2++, EFI_RT_DATA, base + 0x200000ULL, 0x1000ULL, ZIZHAN_EFI_MEMORY_WB);
      put_desc (map2, stride, dc2++, EFI_CONV_MEM, base + 0x400000ULL, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB);
      put_desc (map2, stride, dc2++, EFI_BS_DATA, base + 0x600000ULL, 0x1000ULL, ZIZHAN_EFI_MEMORY_WB);
    }
    (void)zizhan_reclaim_post_exit_ram (
      tree, sizeof (tree), t_off, a_off, 9U,
      wire, map2, dc2 * stride, stride,
      owned2, &count2, NULL,
      0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
      "zizhan_mem_tier=2"
    );
    assert (count2 == ZIZHAN_TIER2_MAX_OWNED_BANKS);
    for (i = 0; i < count2; i++) {
      if (owned2[i].start < ZIZHAN_HIGH_RAM_FLOOR) {
        assert (((owned2[i].start | owned2[i].size) & ZIZHAN_L2_BLOCK_MASK) == 0ULL);
      }
    }
  }

  printf ("TIER2_DXE_FRAG_PASS fragments=40 owned_count=%" PRIu64 " low_unaligned=%" PRIu64 " bs_rt_overlap_bytes=%" PRIu64 "\n",
          owned_count, low_unaligned, bs_rt_overlap);
}

// 3. Runtime command-line downgrade matrix on ver == 2 ADT:
//    zizhan_mem_tier=2 -> ~10,339.9375 MiB | missing/zizhan_mem_tier=1 -> 9,983.9375 MiB |
//    zizhan_mem_tier=0 -> 9,728 MiB (0 post-exit) | pong_ram_banks=0 -> 4,096 MiB.
static void
test_tier2_cmdline_downgrade_matrix (void)
{
  const uint64_t stride = 48U;
  uint8_t tree[512];
  uint8_t wire[ZIZHAN_RAM_WIRE_BYTES];
  uint8_t map[12 * 48];
  uint64_t desc_count = 0;
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  struct zizhan_ram_bank owned[ZIZHAN_RAM_MAX_BANKS];
  uint64_t owned_count = 0;
  uint64_t total_t2;
  uint64_t total_no_arg;
  uint64_t total_t1;
  uint64_t total_t0;
  uint64_t total_nobanks;
  uint64_t i;

  memset (tree, 0, sizeof (tree));
  memset (map, 0, sizeof (map));
  put_tier1_tree (tree, &t_off, &a_off, k_tier2_allowed, 9U, 2ULL, 0x880000000ULL, 0x10000ULL);

  // Realistic +356 MiB <4 GiB 2MiB-aligned layout (matching research report Table 2.3: 10,339.9375 MiB)
  // L1 50M + L2a 32M + L2b 96M + L3 4M + L4 48M + L5a 58M + L5b 68M = +356 MiB
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA2E00000ULL, 0x3200000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA8000000ULL, 0x2000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xB2000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xBAB00000ULL, 0x500000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xE5700000ULL, 0x3100000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xF4600000ULL, 0x7E00000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_BS_DATA, 0xFC400000ULL, 0x3C00000ULL, ZIZHAN_EFI_MEMORY_WB);
  put_desc (map, stride, desc_count++, EFI_CONV_MEM, 0xA70000000ULL, 0x10000000ULL, ZIZHAN_EFI_MEMORY_WB);

  // Case A: Explicit zizhan_mem_tier=2 -> full Tier 2 (10,339.9375 MiB = 10,842,210,304 B)
  init_pre_exit_high_owned (owned, &owned_count);
  total_t2 = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL, 0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
    "-v keepsyms=1 cpus=8 zizhan_mem_tier=2"
  );
  assert (total_t2 == 10842210304ULL);
  assert (owned_count == 11U);

  // Case B: Missing zizhan_mem_tier=2 on ver==2 ADT -> Layer 3 gate locks to Tier 1 (9,983.9375 MiB, <4G == 0)
  init_pre_exit_high_owned (owned, &owned_count);
  total_no_arg = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL, 0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
    "-v keepsyms=1 cpus=8"
  );
  assert (total_no_arg == (9984ULL * 1024ULL * 1024ULL - 0x10000ULL));
  assert (owned_count == 5U);
  for (i = 0; i < owned_count; i++) {
    assert (owned[i].start >= ZIZHAN_HIGH_RAM_FLOOR);
  }

  // Case C: Explicit downgrade zizhan_mem_tier=1 (including override after zizhan_mem_tier=2) -> Tier 1
  init_pre_exit_high_owned (owned, &owned_count);
  total_t1 = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL, 0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
    "zizhan_mem_tier=2 zizhan_mem_tier=1"
  );
  assert (total_t1 == (9984ULL * 1024ULL * 1024ULL - 0x10000ULL));
  assert (owned_count == 5U);
  for (i = 0; i < owned_count; i++) {
    assert (owned[i].start >= ZIZHAN_HIGH_RAM_FLOOR);
  }

  // Case D: Explicit downgrade zizhan_mem_tier=0 -> 9,728 MiB baseline (0 post-exit bytes added)
  memset (owned, 0, sizeof (owned));
  owned[0] = (struct zizhan_ram_bank){ 0x840000000ULL, 0x100000000ULL };
  owned[1] = (struct zizhan_ram_bank){ 0x800000000ULL, 0x30000000ULL };
  owned[2] = (struct zizhan_ram_bank){ 0x940000000ULL, 0x130000000ULL };
  owned_count = 3U;
  total_t0 = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL, 0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
    "zizhan_mem_tier=2 zizhan_mem_tier=0"
  );
  assert (total_t0 == (9728ULL * 1024ULL * 1024ULL));
  assert (owned_count == 3U);

  // Case E: pong_ram_banks=0 -> single 4,096 MiB primary window, wire zeroed
  init_pre_exit_high_owned (owned, &owned_count);
  memset (wire, 0xCC, sizeof (wire));
  total_nobanks = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 9U,
    wire, map, desc_count * stride, stride,
    owned, &owned_count, NULL, 0xAA000000ULL, 0x8000000ULL, 0ULL, 0ULL,
    "zizhan_mem_tier=2 pong_ram_banks=0"
  );
  assert (total_nobanks == (4096ULL * 1024ULL * 1024ULL));
  assert (owned_count == 1U);
  for (i = 0; i < ZIZHAN_RAM_WIRE_BYTES; i++) {
    assert (wire[i] == 0U);
  }

  printf ("TIER2_CMDLINE_MATRIX_PASS t2=%" PRIu64 " t1=%" PRIu64 " t0=%" PRIu64 " nobanks=%" PRIu64 "\n",
          total_t2, total_t1, total_t0, total_nobanks);
}

static void
test_du279_overlap_misaligned_and_wrap_fuzz (void)
{
  /* DU-279: Reverse/overlapping contract banks, 16 KiB unaligned edges & uint64 wraparound fuzz. */
  uint8_t tree[256];
  uint64_t t_off = 0, a_off = 0, ver = 0, gb = 0, gs = 0;

  /* 1. Unaligned non-16KiB base/size in Tier 2 allowed list must be rejected */
  {
    struct zizhan_ram_bank bad_align[1] = {
      { 0x800001000ULL, 0x0FFFE000ULL } /* 4 KiB aligned, NOT 16 KiB aligned */
    };
    put_tier1_tree (tree, &t_off, &a_off, bad_align, 1U, 2ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &ver, &gb, &gs) == 0);
  }
  /* 2. Reverse-ordered / overlapping banks must be rejected */
  {
    struct zizhan_ram_bank rev_ov[2] = {
      { 0x840000000ULL, 0x40000000ULL },
      { 0x800000000ULL, 0x45000000ULL }
    };
    put_tier1_tree (tree, &t_off, &a_off, rev_ov, 2U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 2U, &gb, &gs) == 0);
  }
  /* 3. Zero-size bank & uint64_t base+size wraparound must be rejected */
  {
    struct zizhan_ram_bank zero_b[1] = { { 0x800000000ULL, 0ULL } };
    put_tier1_tree (tree, &t_off, &a_off, zero_b, 1U, 1ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &gb, &gs) == 0);

    struct zizhan_ram_bank wrap_b[1] = { { 0xFFFFFFFFFFFF0000ULL, 0x20000ULL } };
    put_tier1_tree (tree, &t_off, &a_off, wrap_b, 1U, 2ULL, 0x880000000ULL, 0x10000ULL);
    assert (zizhan_mem_contract_valid (tree, sizeof (tree), t_off, a_off, 1U, &ver, &gb, &gs) == 0);
  }
}

int
main (int argc, char **argv)
{
  const char *hazards_file = NULL;
  int i;

  for (i = 1; i < argc; i++) {
    if (strcmp (argv[i], "--hazards-file") == 0 && i + 1 < argc) {
      hazards_file = argv[++i];
    }
  }

  test_cmdline_parser ();
  test_contract_validation ();
  test_fastboot_full_256m_reclaim ();
  test_m3_allocate_high_and_callback_carveout ();
  test_defense_in_depth_hazard_and_non_wb_rejection ();
  test_tier2_all_39_nomap_and_holes_rejected (hazards_file);
  test_tier2_dxe_heap_fragmentation_2m_coalesce ();
  test_tier2_cmdline_downgrade_matrix ();
  test_du279_overlap_misaligned_and_wrap_fuzz ();
  printf ("PASS zizhan-memory-reclaim: Tier1+Tier2 cmdline/contract/46-hazards/2MiB-DXE-frag/downgrade/DU-279 fuzz suites\n");
  return 0;
}
