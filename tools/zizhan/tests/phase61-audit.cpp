// SPDX-License-Identifier: BSD-2-Clause-Patent
// Phase 61 ASan/UBSan + stack-frame regression tests for NativeRamBlock (PersistOverlay + DirectDisk),
// QcomSmem, QcomMdt, and QcomSmp2p.
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

#include "PersistOverlay.h"
#include "SeedDisk.h"
#include "DirectDisk.h"

extern "C" {
#include "QcomSmem.h"
#include "QcomMdt.h"
#include "QcomSmp2p.h"
}

namespace {

struct FakeStoreOps {
  std::vector<uint8_t> blocks;
  uint64_t totalBlocks = 0;
  uint64_t failWriteBlock = ~0ULL;

  explicit FakeStoreOps(uint64_t n) : blocks(n * persist::kBlock, 0), totalBlocks(n) {}

  bool read(uint64_t lba, uint32_t count, void *dst) {
    if (lba > totalBlocks || count > totalBlocks - lba) {
      return false;
    }
    memcpy(dst, blocks.data() + lba * persist::kBlock, (size_t)count * persist::kBlock);
    return true;
  }

  bool write(uint64_t lba, uint32_t count, const void *src) {
    if (lba > totalBlocks || count > totalBlocks - lba) {
      return false;
    }
    if (failWriteBlock >= lba && failWriteBlock < lba + count) {
      return false;
    }
    memcpy(blocks.data() + lba * persist::kBlock, src, (size_t)count * persist::kBlock);
    return true;
  }

  bool sync() { return true; }
};

struct FakeBufOps {
  std::vector<uint8_t> buf;
  uint64_t read(uint64_t at, void *p, uint64_t n) {
    if (at + n > buf.size()) {
      return 0;
    }
    memcpy(p, buf.data() + at, (size_t)n);
    return n;
  }
  uint64_t copy(uint64_t at, const void *p, uint64_t n) {
    if (at + n > buf.size()) {
      return 0;
    }
    memcpy(buf.data() + at, p, (size_t)n);
    return n;
  }
};

void testPersistOverlayAndDirectDisk() {
  const uint64_t pages = 16;
  const uint64_t bb = persist::bitmapBlocks(pages);
  FakeStoreOps store(persist::windowBlocks(pages));
  std::vector<uint8_t> bits(bb * persist::kBlock, 0xAA);
  std::vector<uint8_t> stage(4 * persist::kBlock, 0);
  uint8_t seed[32];
  memset(seed, 0x5A, sizeof(seed));

  persist::Overlay ov;
  assert(ov.open(store, pages, seed, false, bits.data(), false) == persist::Open::Fresh);
  assert(ov.active == true);
  assert(ov.present == 0);
  // Header reuse of bitmap[0..4095] MUST be zeroed back before returning Open::Fresh
  for (size_t i = 0; i < bits.size(); ++i) {
    assert(bits[i] == 0);
  }

  // Reopen read-only on fresh empty store -> Resumed with 0 present
  persist::Overlay ovRo;
  assert(ovRo.open(store, pages, seed, true, bits.data(), false) == persist::Open::Resumed);
  assert(ovRo.active == true && ovRo.readOnly == true && ovRo.present == 0);

  // Bitmap write failure MUST deactivate overlay so directDiskIO cannot serve uncommitted dirty data
  uint64_t nz = 0;
  assert(!seedCountNonzero(nullptr, 0, &nz));
  SeedDisk disk;
  disk.bytes = pages * persist::kBlock;
  disk.count = 0;
  disk.capacity = 0;
  disk.index = nullptr;
  disk.page = nullptr;

  store.failWriteBlock = 1; // fail bitmap block 0 write after data page succeeds
  FakeBufOps wbuf;
  wbuf.buf.assign(persist::kBlock, 0xCD);
  bool storeErr = false;
  uint64_t wrote = directDiskIO(disk, ov, store, stage.data(), 4, true, 0, persist::kBlock, wbuf, &storeErr);
  assert(wrote == 0 && storeErr == true);
  assert(ov.active == false);

  // Subsequent direct read MUST NOT return the uncommitted 0xCD page
  store.failWriteBlock = ~0ULL;
  FakeBufOps rbuf;
  rbuf.buf.assign(persist::kBlock, 0x00);
  bool readErr = false;
  uint64_t got = directDiskIO(disk, ov, store, stage.data(), 4, false, 0, persist::kBlock, rbuf, &readErr);
  assert(got == 0);
}

static uint8_t gSmemMem[4096];

void testQcomSmemBounds() {
  memset(gSmemMem, 0, sizeof(gSmemMem));
  QcomSmem smem = {gSmemMem, (uint32_t)sizeof(gSmemMem)};
  QcomSmemPartition part = {0u, 256u, 64u, 0u, 2u};

  // Uncached free = 32, cached free = 32 -> 1 cached item of 64B header at e=192 + 64B payload at [128..192),
  // second cached item header at e=64 + 32B payload at [32..64) so e - bytes == last (32) and last < header (64).
  qcom_smem_write32(&smem, 12u, 32u); // free_uncached = 32
  qcom_smem_write32(&smem, 16u, 32u); // free_cached = 32
  // Item 1 at e = 256 - 64 = 192, bytes = 64
  qcom_smem_write32(&smem, 192u, 0xa5a5u | (100u << 16));
  qcom_smem_write32(&smem, 196u, 64u);
  qcom_smem_write32(&smem, 200u, 0u);
  // Item 2 at e = 192 - (64 + 64) = 64, bytes = 32 (payload [32..64), touches last == 32)
  qcom_smem_write32(&smem, 64u, 0xa5a5u | (101u << 16));
  qcom_smem_write32(&smem, 68u, 32u);
  qcom_smem_write32(&smem, 72u, 0u);

  uint32_t off = 0, sz = 0;
  assert(qcom_smem_find(&smem, &part, 100u, &off, &sz) == QcomSmemOk && off == 128u && sz == 64u);
  assert(qcom_smem_find(&smem, &part, 101u, &off, &sz) == QcomSmemOk && off == 32u && sz == 32u);
  // Missing item on completely full cached partition MUST return QcomSmemMissing, NOT QcomSmemCorrupt
  assert(qcom_smem_find(&smem, &part, 999u, &off, &sz) == QcomSmemMissing);

  // 32-bit wraparound in qcom_smem_alloc(size = 0xfffffff0u) MUST return QcomSmemNoSpace (no OOB zeroing!)
  qcom_smem_write32(&smem, 16u, 128u);
  assert(qcom_smem_alloc(&smem, &part, 200u, 0xfffffff0u) == QcomSmemNoSpace);
  assert(qcom_smem_alloc(&smem, &part, 200u, 0xffffffe9u) == QcomSmemNoSpace);

  // Corrupt cached item crossing below free_cached (last=32, e=64, bytes=40 -> 64-40=24 < 32) MUST return Corrupt
  qcom_smem_write32(&smem, 16u, 32u);
  qcom_smem_write32(&smem, 68u, 40u);
  assert(qcom_smem_find(&smem, &part, 101u, &off, &sz) == QcomSmemCorrupt);
}

struct BufFile {
  const uint8_t *data;
  size_t len;
};
static int bufFileRead(void *ctx, uint64_t off, void *to, size_t n) {
  auto *f = static_cast<BufFile *>(ctx);
  if (off > f->len || n > f->len - off) {
    return -1;
  }
  memcpy(to, f->data + off, n);
  return 0;
}
static void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
static void put32(uint8_t *p, uint32_t v) { put16(p, (uint16_t)v); put16(p + 2, (uint16_t)(v >> 16)); }
static void put64(uint8_t *p, uint64_t v) { put32(p, (uint32_t)v); put32(p + 4, (uint32_t)(v >> 32)); }

void testQcomMdtOverflow() {
  static uint8_t elf[512];
  static QcomMdtImage img;
  memset(elf, 0, sizeof(elf));
  memset(&img, 0, sizeof(img));
  // ELF64 header
  elf[0] = 0x7f; elf[1] = 'E'; elf[2] = 'L'; elf[3] = 'F';
  elf[4] = 2; // ELF64
  elf[5] = 1; // LE
  put64(elf + 32, 64);   // e_phoff
  put16(elf + 54, 56);   // e_phentsize
  put16(elf + 56, 3);    // e_phnum

  // phdr 0: PT_NULL header segment (file_size = 256)
  uint8_t *p0 = elf + 64;
  put32(p0 + 0, 0);
  put64(p0 + 32, 256);

  // phdr 1: HASH segment with overflowing file_size = UINT64_MAX - 200
  uint8_t *p1 = elf + 64 + 56;
  put32(p1 + 0, 0);
  put32(p1 + 4, QCOM_MDT_TYPE_HASH);
  put64(p1 + 32, UINT64_MAX - 200ULL);

  // phdr 2: normal PT_LOAD
  uint8_t *p2 = elf + 64 + 112;
  put32(p2 + 0, 1); // PT_LOAD
  put64(p2 + 24, 0x80000000ULL);
  put64(p2 + 32, 0x100ULL);
  put64(p2 + 40, 0x1000ULL);

  BufFile f{elf, sizeof(elf)};
  assert(qcom_mdt_parse(&img, sizeof(elf), bufFileRead, &f) == QcomMdtBadHeaders);

  // Fix hash size, now test max_address wraparound at + 0xfff saturates qcom_mdt_span() to UINT64_MAX
  put64(p1 + 32, 64ULL);
  put64(p2 + 24, 0xfffffffffffff000ULL);
  put64(p2 + 32, 0ULL);
  put64(p2 + 40, 0x800ULL);
  assert(qcom_mdt_parse(&img, sizeof(elf), bufFileRead, &f) == QcomMdtOk);
  assert(qcom_mdt_span(&img) == UINT64_MAX);
}

void testQcomSmp2pBounds() {
  static uint32_t outWords[128];
  static uint32_t inWords[128];
  memset(outWords, 0, sizeof(outWords));
  memset(inWords, 0, sizeof(inWords));
  QcomSmp2p s{};
  qcom_smp2p_init_out(&s, outWords, 0u, 2u);
  s.in = inWords;
  outWords[4] = 0x12345678u; // W_FLAGS sentinel

  // index == -1 MUST NOT overwrite W_FLAGS (outWords[4])!
  assert(qcom_smp2p_update(&s, -1, 0xffffffffu, 0xdeadbeefu) == 0);
  assert(outWords[4] == 0x12345678u);
  assert(qcom_smp2p_update(&s, QCOM_SMP2P_MAX_ENTRIES, 1u, 1u) == 0);
  assert(qcom_smp2p_out_value(&s, -1) == 0u);
  assert(qcom_smp2p_out_value(&s, QCOM_SMP2P_MAX_ENTRIES) == 0u);
  assert(qcom_smp2p_in_value(&s, -1) == 0u);
  assert(qcom_smp2p_in_value(&s, QCOM_SMP2P_MAX_ENTRIES) == 0u);

  int idx = qcom_smp2p_add_entry(&s, "master-kernel");
  assert(idx == 0);
  assert(qcom_smp2p_update(&s, idx, 0xffu, 0x42u) == 1);
  assert(qcom_smp2p_out_value(&s, idx) == 0x42u);
}

} // namespace

int main() {
  testPersistOverlayAndDirectDisk();
  testQcomSmemBounds();
  testQcomMdtOverflow();
  testQcomSmp2pBounds();
  puts("PASS phase61-audit");
  return 0;
}
