// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan test suite for drivers/DarwinBoot24/DarwinBootPkg/Driver/ZizhanMemoryReclaim.h.
#include <assert.h>
#include <stdio.h>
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

static void
put_tier1_tree (
  uint8_t               *buf,
  uint64_t              *out_tier1_off,
  uint64_t              *out_allowed_off,
  const struct zizhan_ram_bank *allowed,
  uint64_t               allowed_count,
  uint64_t               ver,
  uint64_t               guard_base,
  uint64_t               guard_bytes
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
  // Substring false-positive protection:
  assert (zizhan_tier1_cmdline_enabled ("foo_zizhan_mem_tier=0 bar_pong_ram_banks=0") == 1);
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
  uint8_t tree[256];
  uint64_t t_off = 0;
  uint64_t a_off = 0;
  uint64_t gb = 0;
  uint64_t gs = 0;

  memset (tree, 0, sizeof (tree));
  put_tier1_tree (tree, &t_off, &a_off, good_allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);
  assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 4U, &gb, &gs) == 1);
  assert (gb == 0x880000000ULL && gs == 0x10000ULL);

  // Wrong version rejected
  put_tier1_tree (tree, &t_off, &a_off, good_allowed, 4U, 2ULL, 0x880000000ULL, 0x10000ULL);
  assert (zizhan_tier1_contract_valid (tree, sizeof (tree), t_off, a_off, 4U, &gb, &gs) == 0);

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
  // Models zizhan fastboot boot on out/zizhan-uefi.img:
  // - [0x880000000, 0x880010000) reserved before AllocateWindow
  // - Primary 4 GiB window at [0x880200000, 0x980200000)
  // - Pre-ExitBootServices ClaimPongRam owns 768M + 1024M + 0x1f0000 + 0xefe00000 (= 9728M - 64K)
  // - [0xa70000000, 0xa80000000) (256 MiB) remains EfiConventionalMemory | EFI_MEMORY_WB at ExitBootServices
  // - Hazards present in Map (XBL RAMDUMP Conv non-WB, UEFI FD Reserved BsData with 0xa75ff000, GOP FB, panel pool)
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
  uint64_t owned_count = 5U;
  uint64_t video[6] = { 0xB8000000ULL, 1ULL, 8704ULL, 2160ULL, 1916ULL, 32ULL };
  uint64_t total;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0xAA, sizeof (wire));
  memset (owned, 0, sizeof (owned));
  put_tier1_tree (tree, &t_off, &a_off, allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);

  owned[0] = (struct zizhan_ram_bank){ 0x880200000ULL, 0x100000000ULL };
  owned[1] = (struct zizhan_ram_bank){ 0x800000000ULL, 0x30000000ULL };
  owned[2] = (struct zizhan_ram_bank){ 0x840000000ULL, 0x40000000ULL };
  owned[3] = (struct zizhan_ram_bank){ 0x880010000ULL, 0x1F0000ULL };
  owned[4] = (struct zizhan_ram_bank){ 0x980200000ULL, 0xEFE00000ULL };

  // Populate realistic UEFI descriptors including hazards
  put_desc (map, stride, 0, EFI_CONV_MEM, 0x80640000ULL, 0x1C0000ULL, 0x1ULL);              // XBL RAMDUMP (non-WB!)
  put_desc (map, stride, 1, EFI_RESERVED_MEM, 0x85200000ULL, 0x1DC00000ULL, 0x1ULL);        // PIL / 0x85600000
  put_desc (map, stride, 2, EFI_BS_DATA, 0xA7400000ULL, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB); // 0xa75ff000 PONG_DIRECT_RECORD
  put_desc (map, stride, 3, EFI_CONV_MEM, 0xA8000000ULL, 0x8000000ULL, ZIZHAN_EFI_MEMORY_WB); // <4G WB Conv (Tier 2 deferred, must NOT be claimed)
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
    0xAFFEF000ULL, 0x10000ULL
  );

  // Exact expected total: 9984 MiB - 64 KiB M3 guard = 0x2_6fff_0000 bytes (+256 MiB over 9728M-64K!)
  assert (total == (9984ULL * 1024ULL * 1024ULL - 0x10000ULL));
  // Coalesced cleanly onto owned[4]: still 5 banks total!
  assert (owned_count == 5U);
  assert (owned[0].start == 0x880200000ULL && owned[0].size == 0x100000000ULL);
  assert (owned[4].start == 0x980200000ULL && owned[4].size == 0xFFE00000ULL);

  // Verify XNU wire contract layout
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
  // Models M3 UEFI where PongBootMemoryDxe AllocateHigh placed a 96 MiB EfiReservedMemoryType
  // PONGFAT copy at [0xa7a000000, 0xa80000000), AND a firmware ExitBootServices callback
  // allocated 64 KiB of EfiBootServicesData at [0xa70000000, 0xa70010000) and 4 KiB of
  // EfiRuntimeServicesData at [0xa75ff0000, 0xa75ff1000).
  // Pre-ExitBootServices ClaimPongRam held back [0xa6a000000, 0xa7a000000) (256 MiB).
  // Post-ExitBootServices reclaim must claim ONLY the exact WB EfiConventionalMemory sub-spans!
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
  owned[4] = (struct zizhan_ram_bank){ 0x980200000ULL, 0xE9E00000ULL }; // ends at 0xa6a000000 (9632M - 64K)

  put_desc (map, stride, 0, EFI_CONV_MEM, 0xA6A000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);      // 96 MiB WB Conv
  put_desc (map, stride, 1, EFI_BS_DATA, 0xA70000000ULL, 0x10000ULL, ZIZHAN_EFI_MEMORY_WB);         // 64 KiB BS callback
  put_desc (map, stride, 2, EFI_CONV_MEM, 0xA70010000ULL, 0x5FE0000ULL, ZIZHAN_EFI_MEMORY_WB);      // WB Conv
  put_desc (map, stride, 3, EFI_RT_DATA, 0xA75FF0000ULL, 0x1000ULL, ZIZHAN_EFI_MEMORY_WB);          // 4 KiB RT data
  put_desc (map, stride, 4, EFI_CONV_MEM, 0xA75FF1000ULL, 0x400F000ULL, ZIZHAN_EFI_MEMORY_WB);      // WB Conv
  put_desc (map, stride, 5, EFI_RESERVED_MEM, 0xA7A000000ULL, 0x6000000ULL, ZIZHAN_EFI_MEMORY_WB);  // 96 MiB M3 PONGFAT

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 4U,
    wire, map, sizeof (map), stride,
    owned, &owned_count, NULL, 0, 0, 0, 0
  );

  // Reclaimed: 256 MiB - 64 KiB BS - 4 KiB RT = 0xFFEF000 bytes over 9632M-64K
  assert (total == (9632ULL * 1024ULL * 1024ULL - 0x10000ULL) + (0x10000000ULL - 0x11000ULL));
  // Verify zero overlap with BS, RT, M3 PONGFAT, and M3 0x880000000 guard across all banks!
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
  // Even if faulty firmware marked GOP framebuffer, non-WB Conv, or M3 0x880000000 guard
  // as EfiConventionalMemory, zizhan_reclaim_post_exit_ram must never claim a single byte of them.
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
  // Synthetic high GOP framebuffer inside [0xa78000000, 0xa79000000)
  uint64_t video[6] = { 0xA78000000ULL, 1ULL, 4096ULL, 1024ULL, 4096ULL, 32ULL };
  uint64_t total;
  uint64_t i;

  memset (tree, 0, sizeof (tree));
  memset (wire, 0, sizeof (wire));
  memset (owned, 0, sizeof (owned));
  put_tier1_tree (tree, &t_off, &a_off, allowed, 4U, 1ULL, 0x880000000ULL, 0x10000ULL);
  owned[0] = (struct zizhan_ram_bank){ 0x900000000ULL, 0x100000000ULL };

  // 1) Non-WB EfiConventionalMemory at [0xa70000000, 0xa74000000) -> MUST be rejected!
  put_desc (map, stride, 0, EFI_CONV_MEM, 0xA70000000ULL, 0x4000000ULL, 0x1ULL);
  // 2) Faulty firmware claiming [0x87ff00000, 0x880100000) is WB Conv -> 0x880000000..0x880010000 MUST be carved out!
  put_desc (map, stride, 1, EFI_CONV_MEM, 0x87FF00000ULL, 0x200000ULL, ZIZHAN_EFI_MEMORY_WB);
  // 3) [0xa74000000, 0xa80000000) WB Conv containing high GOP FB [0xa78000000, 0xa79000000) -> FB MUST be carved out!
  put_desc (map, stride, 2, EFI_CONV_MEM, 0xA74000000ULL, 0xC000000ULL, ZIZHAN_EFI_MEMORY_WB);

  total = zizhan_reclaim_post_exit_ram (
    tree, sizeof (tree), t_off, a_off, 4U,
    wire, map, sizeof (map), stride,
    owned, &owned_count, video, 0, 0, 0, 0
  );

  // Expected: 4 GiB owned[0] + 1 MiB [0x87ff00000, 0x880000000) + (1 MiB - 64 KiB) [0x880010000, 0x880100000)
  //           + 64 MiB [0xa74000000, 0xa78000000) + 112 MiB [0xa79000000, 0xa80000000)
  assert (total == 0x100000000ULL + 0x100000ULL + 0xF0000ULL + 0x4000000ULL + 0x7000000ULL);
  for (i = 0; i < owned_count; i++) {
    uint64_t b = owned[i].start;
    uint64_t e = b + owned[i].size;
    assert (!zizhan_spans_overlap (b, e, 0xA70000000ULL, 0xA74000000ULL));
    assert (!zizhan_spans_overlap (b, e, 0x880000000ULL, 0x880010000ULL));
    assert (!zizhan_spans_overlap (b, e, 0xA78000000ULL, 0xA79000000ULL));
  }
}

int
main (void)
{
  test_cmdline_parser ();
  test_contract_validation ();
  test_fastboot_full_256m_reclaim ();
  test_m3_allocate_high_and_callback_carveout ();
  test_defense_in_depth_hazard_and_non_wb_rejection ();
  printf ("PASS zizhan-memory-reclaim: cmdline/contract/256MiB-reclaim/M3-guard/WB-hazard suites\n");
  return 0;
}
