// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host Task #55: ASan/UBSan boundary regression for the storage headers shared by
// NativeUfs and NativeRamBlock.
#include <limits>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string>
#include <string.h>
#include <utility>
#include <vector>

#include "PersistOverlay.h"
#include "SparseDisk.h"

static int gChecks = 0;

#define CHECK(cond)                                                                       \
  do {                                                                                    \
    ++gChecks;                                                                            \
    if (!(cond)) {                                                                        \
      fprintf(stderr, "CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond);             \
      exit(1);                                                                            \
    }                                                                                     \
  } while (0)

static void putLe32 (uint8_t *p, uint32_t v)
{
  p[0] = uint8_t (v);
  p[1] = uint8_t (v >> 8);
  p[2] = uint8_t (v >> 16);
  p[3] = uint8_t (v >> 24);
}

static void putLe64 (uint8_t *p, uint64_t v)
{
  for (unsigned i = 0; i < 8; ++i) {
    p[i] = uint8_t (v >> (8 * i));
  }
}

struct FakeStoreOps {
  std::vector<uint8_t> blocks;
  uint64_t totalBlocks = 0;
  uint64_t failWriteBlock = ~0ULL;
  uint64_t readCalls = 0;
  uint64_t writeCalls = 0;

  explicit FakeStoreOps (uint64_t n) : blocks (size_t (n) * persist::kBlock, 0), totalBlocks (n) {}

  bool read (uint64_t lba, uint32_t count, void *dst)
  {
    ++readCalls;
    if (lba > totalBlocks || count > totalBlocks - lba) {
      return false;
    }
    if (count) {
      memcpy (dst, blocks.data() + size_t (lba) * persist::kBlock, size_t (count) * persist::kBlock);
    }
    return true;
  }

  bool write (uint64_t lba, uint32_t count, const void *src)
  {
    ++writeCalls;
    if (lba > totalBlocks || count > totalBlocks - lba) {
      return false;
    }
    if (failWriteBlock >= lba && failWriteBlock - lba < count) {
      return false;
    }
    if (count) {
      memcpy (blocks.data() + size_t (lba) * persist::kBlock, src, size_t (count) * persist::kBlock);
    }
    return true;
  }

  bool sync () { return true; }
};

struct FakeBufOps {
  std::vector<uint8_t> buf;
  uint64_t shortLimit = ~0ULL;

  uint8_t *allocate ()
  {
    uint8_t *p = static_cast<uint8_t *> (calloc (4096, 1));
    CHECK (p != nullptr);
    return p;
  }

  uint64_t read (uint64_t at, void *p, uint64_t n)
  {
    if (at > buf.size() || n > buf.size() - at) {
      return 0;
    }
    uint64_t done = n < shortLimit ? n : shortLimit;
    if (done) {
      memcpy (p, buf.data() + size_t (at), size_t (done));
    }
    return done;
  }

  uint64_t copy (uint64_t at, const void *p, uint64_t n)
  {
    if (at > buf.size() || n > buf.size() - at) {
      return 0;
    }
    uint64_t done = n < shortLimit ? n : shortLimit;
    if (done) {
      memcpy (buf.data() + size_t (at), p, size_t (done));
    }
    return done;
  }
};

struct AllocateOps {
  bool fail = false;
  unsigned calls = 0;
  uint8_t *allocate ()
  {
    ++calls;
    if (fail) {
      return nullptr;
    }
    uint8_t *p = static_cast<uint8_t *> (calloc (4096, 1));
    CHECK (p != nullptr);
    return p;
  }
  uint64_t read (uint64_t, void *, uint64_t) { return 0; }
  uint64_t copy (uint64_t, const void *, uint64_t) { return 0; }
};

struct OverReturnBufOps {
  uint8_t *allocate () { return nullptr; }
  uint64_t read (uint64_t, const void *, uint64_t n) { return n + 1; }
  uint64_t copy (uint64_t, const void *, uint64_t n) { return n + 1; }
};

struct RecordLoad {
  std::vector<uint64_t> *indices;
  bool operator() (uint64_t index, const uint8_t *)
  {
    indices->push_back (index);
    return true;
  }
};

static void testSparseFindBounds ()
{
  uint8_t *one[1] = { nullptr };
  RamSparseDisk disk = { one, 4096, 0 };
  CHECK (disk.find (0) == nullptr);
  CHECK (disk.find (1) == nullptr);
  CHECK (disk.find (UINT64_MAX) == nullptr);
  disk.pages = nullptr;
  CHECK (disk.find (0) == nullptr);
}

static void makePackedSeed (std::vector<uint8_t> &out)
{
  const uint64_t payload = 8192;
  out.assign (size_t (48 + payload), 0);
  memcpy (out.data(), "DBRDISK1", 8);
  putLe32 (out.data() + 8, 1);
  putLe32 (out.data() + 12, 4096);
  putLe64 (out.data() + 16, payload);
  putLe64 (out.data() + 24, 1);
  putLe64 (out.data() + 32, 0);
  putLe64 (out.data() + 40, payload);
  memset (out.data() + 48 + 4096, 0xab, 4096);
}

static void testSparseLayoutNull ()
{
  std::vector<uint8_t> packed;
  makePackedSeed (packed);
  uint64_t logical = 0;
  CHECK (ramPackedLayout (packed.data(), packed.size(), &logical));
  CHECK (logical == 8192);
  CHECK (!ramPackedLayout (packed.data(), packed.size(), nullptr));
}

static void testSparsePackedBounds ()
{
  std::vector<uint8_t> packed;
  makePackedSeed (packed);
  uint64_t logical = 0;
  CHECK (!ramPackedLayout (nullptr, packed.size(), &logical));
  CHECK (!ramPackedLayout (packed.data(), 31, &logical));
  CHECK (!ramPackedLayout (packed.data(), 0x10000001ULL, &logical));

  std::vector<uint8_t> bad = packed;
  bad[0] = 'X';
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe32 (bad.data() + 8, 2);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe32 (bad.data() + 12, 2048);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 16, 0);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 16, 4097);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 16, (1ULL << 40) + 4096);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 24, 65537);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 24, 514);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 32, 1);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 40, 0);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 32, 12288);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 32, 4096);
  putLe64 (bad.data() + 40, 8192);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 40, UINT64_MAX - 4095ULL);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 40, 4096);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
  bad = packed;
  putLe64 (bad.data() + 16, 16384);
  putLe64 (bad.data() + 40, 16384);
  CHECK (!ramPackedLayout (bad.data(), bad.size(), &logical));
}

static void testSparseImportAndIo ()
{
  std::vector<uint8_t> packed;
  makePackedSeed (packed);
  RamSparseDisk disk = {};
  disk.bytes = 8192;
  std::vector<uint8_t *> pages (2, nullptr);
  disk.pages = pages.data();
  AllocateOps alloc;
  CHECK (ramSparseImport (disk, packed.data(), packed.size(), alloc));
  CHECK (disk.resident == 4096);
  CHECK (pages[0] == nullptr && pages[1] != nullptr);
  CHECK (pages[1][0] == 0xab && pages[1][4095] == 0xab);

  RamSparseDisk bad = {};
  std::vector<uint8_t *> badPages (2, nullptr);
  bad.pages = badPages.data();
  bad.bytes = 4096;
  CHECK (!ramSparseImport (bad, packed.data(), packed.size(), alloc));
  bad.bytes = 8192;
  bad.resident = 4096;
  CHECK (!ramSparseImport (bad, packed.data(), packed.size(), alloc));
  bad.resident = 0;
  bad.pages = nullptr;
  CHECK (!ramSparseImport (bad, packed.data(), packed.size(), alloc));
  bad.pages = badPages.data();
  CHECK (!ramSparseImport (bad, nullptr, packed.size(), alloc));

  FakeBufOps buf;
  buf.buf.assign (8192, 0);
  bool noMemory = false;
  CHECK (ramSparseIO (disk, false, 0, 8192, buf, noMemory) == 8192);
  CHECK (!noMemory);
  for (unsigned i = 0; i < 4096; ++i) {
    CHECK (buf.buf[i] == 0);
    CHECK (buf.buf[4096 + i] == 0xab);
  }

  buf.buf.assign (8192, 0xcd);
  CHECK (ramSparseIO (disk, true, 4090, 100, buf, noMemory) == 100);
  CHECK (disk.resident == 8192);
  for (unsigned i = 0; i < 4090; ++i) {
    CHECK (pages[0][i] == 0);
  }
  for (unsigned i = 4090; i < 4096; ++i) {
    CHECK (pages[0][i] == 0xcd);
  }
  for (unsigned i = 0; i < 94; ++i) {
    CHECK (pages[1][i] == 0xcd);
  }
  CHECK (pages[1][94] == 0xab);

  FakeBufOps readBack;
  readBack.buf.assign (8192, 0);
  CHECK (ramSparseIO (disk, false, 0, 8192, readBack, noMemory) == 8192);
  CHECK (readBack.buf[4090] == 0xcd && readBack.buf[4095] == 0xcd);
  CHECK (readBack.buf[4096] == 0xcd && readBack.buf[4096 + 93] == 0xcd &&
         readBack.buf[4096 + 94] == 0xab);

  RamSparseDisk oom = {};
  std::vector<uint8_t *> oomPages (2, nullptr);
  oom.pages = oomPages.data();
  oom.bytes = 8192;
  AllocateOps failAlloc;
  failAlloc.fail = true;
  CHECK (ramSparseIO (oom, true, 0, 8192, failAlloc, noMemory) == 0);
  CHECK (noMemory && oom.resident == 0);

  RamSparseDisk invalid = {};
  std::vector<uint8_t *> invalidPages (2, nullptr);
  invalid.pages = invalidPages.data();
  invalid.bytes = 8192;
  CHECK (ramSparseIO (invalid, false, 0, 0, buf, noMemory) == 0);
  CHECK (!noMemory);
  CHECK (ramSparseIO (invalid, false, 8192, 1, buf, noMemory) == 0);
  CHECK (ramSparseIO (invalid, false, 8193, 1, buf, noMemory) == 0);
  CHECK (ramSparseIO (invalid, false, 0, 8193, buf, noMemory) == 0);
  invalid.bytes = UINT64_MAX;
  CHECK (ramSparseIO (invalid, false, UINT64_MAX - 1ULL, 2, buf, noMemory) == 0);
  CHECK (ramSparseIO (invalid, false, 1, UINT64_MAX, buf, noMemory) == 0);
  invalid.pages = nullptr;
  CHECK (ramSparseIO (invalid, false, 0, 4096, buf, noMemory) == 0);

  RamSparseDisk shortDisk = {};
  std::vector<uint8_t *> shortPages (2, nullptr);
  shortDisk.pages = shortPages.data();
  shortDisk.bytes = 8192;
  FakeBufOps shortBuf;
  shortBuf.buf.assign (8192, 0);
  shortBuf.shortLimit = 5;
  CHECK (ramSparseIO (shortDisk, false, 0, 4096, shortBuf, noMemory) == 5);
  OverReturnBufOps overReturn;
  shortBuf.shortLimit = ~0ULL;
  CHECK (ramSparseIO (shortDisk, false, 0, 4096, overReturn, noMemory) == 0);

  free (pages[0]);
  free (pages[1]);
  for (uint8_t *p : badPages) free (p);
  for (uint8_t *p : oomPages) free (p);
  for (uint8_t *p : invalidPages) free (p);
  for (uint8_t *p : shortPages) free (p);
}

static void testPersistMathOverflow ()
{
  CHECK (persist::bitmapBlocks (0) == 0);
  CHECK (persist::bitmapBlocks (1) == 1);
  CHECK (persist::bitmapBlocks (32768) == 1);
  CHECK (persist::bitmapBlocks (32769) == 2);
  CHECK (persist::bitmapBlocks (UINT64_MAX) == (1ULL << 49));
  CHECK (persist::windowBlocks (16) == 18);
  CHECK (persist::windowBlocks (UINT64_MAX) == 0);
  CHECK (persist::pageBlock (16, 0) == 2);
  CHECK (persist::pageBlock (16, 15) == 17);
  CHECK (persist::pageBlock (16, 16) == 0);
  CHECK (persist::pageBlock (UINT64_MAX, 0) == 1 + (1ULL << 49));
  CHECK (persist::pageBlock (UINT64_MAX, UINT64_MAX) == 0);
}

static void testPersistHasBounds ()
{
  std::vector<uint8_t> bits (4096, 0);
  bits[0] = 1;
  persist::Overlay ov;
  ov.pages = 1;
  ov.bitmap = bits.data();
  CHECK (ov.has (0));
  CHECK (!ov.has (1));
  CHECK (!ov.has (32767));
  CHECK (!ov.has (32768));
  CHECK (!ov.has (UINT64_MAX));
  ov.bitmap = nullptr;
  CHECK (!ov.has (0));
}

static void testPersistOpenNullSeed ()
{
  FakeStoreOps store (persist::windowBlocks (4));
  std::vector<uint8_t> bits (4096, 0);
  uint8_t seed[32];
  memset (seed, 0x5a, sizeof (seed));
  persist::encodeHeader (bits.data(), 4, seed, 7);
  CHECK (store.write (0, 1, bits.data()));
  persist::Overlay ov;
  CHECK (ov.open (store, 4, nullptr, true, bits.data()) == persist::Open::Failed);
}

static void testPersistOpenHugePages ()
{
  FakeStoreOps store (1);
  std::vector<uint8_t> bits (4096, 0);
  uint8_t seed[32] = {};
  persist::Overlay ov;
  CHECK (ov.open (store, UINT64_MAX, seed, true, bits.data()) == persist::Open::Failed);
}

static void testPersistOpenBounds ()
{
  const uint64_t pages = 16;
  FakeStoreOps store (persist::windowBlocks (pages));
  std::vector<uint8_t> bits (persist::bitmapBlocks (pages) * persist::kBlock, 0xaa);
  uint8_t seed[32];
  memset (seed, 0x7b, sizeof (seed));

  persist::Overlay ov;
  CHECK (ov.open (store, pages, seed, false, bits.data()) == persist::Open::Fresh);
  CHECK (ov.active && !ov.readOnly && ov.present == 0);
  for (uint8_t byte : bits) {
    CHECK (byte == 0);
  }
  CHECK (persist::checkHeader (store.blocks.data(), pages, seed, nullptr) == 0);
  CHECK (persist::checkHeader (store.blocks.data(), pages, seed, &ov.generation) == 0 &&
         ov.generation == 1);

  persist::Overlay resumed;
  CHECK (resumed.open (store, pages, seed, true, bits.data()) == persist::Open::Resumed);
  CHECK (resumed.active && resumed.readOnly && resumed.present == 0);

  uint8_t otherSeed[32];
  memset (otherSeed, 0x7c, sizeof (otherSeed));
  persist::Overlay roBlank;
  FakeStoreOps blankStore (persist::windowBlocks (pages));
  CHECK (roBlank.open (blankStore, pages, seed, true, bits.data()) == persist::Open::Blank);
  CHECK (!roBlank.active);
  persist::Overlay foreign;
  CHECK (foreign.open (store, pages, otherSeed, true, bits.data()) == persist::Open::Blank);
  CHECK (!foreign.active);

  store.blocks[persist::kBlock + 2] = 0x10;
  persist::Overlay padded;
  CHECK (padded.open (store, pages, seed, true, bits.data()) == persist::Open::Failed);
  CHECK (!padded.active);

  FakeStoreOps corruptStore (persist::windowBlocks (pages));
  CHECK (corruptStore.read (0, 1, bits.data()));
  bits[8] = 2;
  CHECK (corruptStore.write (0, 1, bits.data()));
  persist::Overlay corrupt;
  CHECK (corrupt.open (corruptStore, pages, seed, true, bits.data()) == persist::Open::Blank);
  persist::Overlay repaired;
  CHECK (repaired.open (corruptStore, pages, seed, false, bits.data()) == persist::Open::Fresh);
  CHECK (persist::checkHeader (corruptStore.blocks.data(), pages, seed, &repaired.generation) == 0);
  CHECK (repaired.generation >= 1);
}

static void testPersistIterNullScratch ()
{
  const uint64_t pages = 16;
  FakeStoreOps store (persist::windowBlocks (pages));
  std::vector<uint8_t> bits (persist::bitmapBlocks (pages) * persist::kBlock, 0);
  uint8_t seed[32] = {};
  persist::Overlay ov;
  CHECK (ov.open (store, pages, seed, false, bits.data()) == persist::Open::Fresh);
  uint8_t page[persist::kBlock];
  memset (page, 0x11, sizeof (page));
  CHECK (ov.writePage (store, 0, page));
  std::vector<uint64_t> indices;
  RecordLoad load{&indices};
  CHECK (!ov.forEachPresent (store, load, nullptr, 1));
}

static void testPersistIterInactive ()
{
  const uint64_t pages = 16;
  FakeStoreOps store (persist::windowBlocks (pages));
  std::vector<uint8_t> bits (persist::bitmapBlocks (pages) * persist::kBlock, 0);
  std::vector<uint8_t> scratch (persist::kBlock, 0);
  std::vector<uint64_t> indices;
  RecordLoad load{&indices};
  persist::Overlay inactive;
  inactive.pages = pages;
  inactive.bitmap = bits.data();
  inactive.active = false;
  CHECK (!inactive.forEachPresent (store, load, scratch.data(), 1));
}

static void testPersistWriteNullData ()
{
  const uint64_t pages = 16;
  FakeStoreOps store (persist::windowBlocks (pages));
  std::vector<uint8_t> bits (persist::bitmapBlocks (pages) * persist::kBlock, 0);
  uint8_t seed[32] = {};
  persist::Overlay ov;
  CHECK (ov.open (store, pages, seed, false, bits.data()) == persist::Open::Fresh);
  CHECK (!ov.writeRun (store, 0, 1, nullptr));
}

static void testPersistIterationAndWriteBounds ()
{
  const uint64_t pages = 16;
  FakeStoreOps store (persist::windowBlocks (pages));
  std::vector<uint8_t> bits (persist::bitmapBlocks (pages) * persist::kBlock, 0);
  uint8_t seed[32];
  memset (seed, 0x33, sizeof (seed));
  persist::Overlay ov;
  CHECK (ov.open (store, pages, seed, false, bits.data()) == persist::Open::Fresh);
  uint8_t pagesData[2 * persist::kBlock];
  memset (pagesData, 0, sizeof (pagesData));
  memset (pagesData + persist::kBlock, 0x5c, persist::kBlock);
  CHECK (ov.writeRun (store, 14, 2, pagesData));
  CHECK (ov.has (14) && ov.has (15) && ov.present == 2);
  CHECK (!ov.writeRun (store, 16, 1, pagesData));
  CHECK (!ov.writeRun (store, UINT64_MAX, 1, pagesData));
  CHECK (!ov.writeRun (store, 15, 2, pagesData));
  CHECK (!ov.writeRun (store, 0, 0, pagesData));
  CHECK (!ov.writeRun (store, 1, UINT32_MAX, pagesData));

  std::vector<uint8_t> scratch (2 * persist::kBlock, 0);
  std::vector<uint64_t> indices;
  RecordLoad load{&indices};
  CHECK (ov.forEachPresent (store, load, scratch.data(), 2));
  CHECK (indices.size() == 2 && indices[0] == 14 && indices[1] == 15);
  uint8_t byte = scratch[persist::kBlock];
  CHECK (byte == 0x5c);
  CHECK (!ov.forEachPresent (store, load, scratch.data(), 0));
  ov.readOnly = true;
  CHECK (!ov.writePage (store, 0, pagesData));
  ov.readOnly = false;
  ov.active = false;
  CHECK (!ov.writePage (store, 0, pagesData));
  ov.active = true;

  store.failWriteBlock = ~0ULL;
  CHECK (ov.writeRun (store, 0, 1, pagesData));
  CHECK (ov.active && ov.has (0));
  store.failWriteBlock = 1;
  CHECK (!ov.writeRun (store, 1, 1, pagesData));
  CHECK (!ov.active && ov.has (1));
}

namespace ufs_mock {

typedef int IOReturn;
enum : IOReturn {
  kIOReturnSuccess = 0,
  kIOReturnError = -1,
  kIOReturnBadArgument = -3,
  kIOReturnBusy = -4,
  kIOReturnTimeout = -5,
  kIOReturnIOError = -6,
  kIOReturnNotReady = -7,
  kIOReturnUnsupported = -8,
  kIOReturnNotWritable = -9
};
enum : uint32_t {
  kMicrosecondScale = 1,
  kMillisecondScale = 1
};

struct IOLock {};
static inline void IOLockLock (IOLock *) {}
static inline void IOLockUnlock (IOLock *) {}
static inline void IODelay (unsigned) {}
static uint64_t gFakeNow = 100;
static inline uint64_t mach_absolute_time () { return ++gFakeNow; }
static inline void clock_interval_to_deadline (uint32_t interval, uint32_t, uint64_t *deadline)
{
  *deadline = gFakeNow + uint64_t (interval) * 100ULL;
}
static inline void bzero (void *p, size_t n) { memset (p, 0, n); }

struct SHA256_CTX {
  uint64_t h;
};
static void SHA256_Init (SHA256_CTX *c) { c->h = 1469598103934665603ULL; }
static void SHA256_Update (SHA256_CTX *c, const void *p, size_t n)
{
  const uint8_t *bytes = static_cast<const uint8_t *> (p);
  for (size_t i = 0; i < n; ++i) {
    c->h = (c->h ^ bytes[i]) * 1099511628211ULL;
  }
}
static void SHA256_Final (uint8_t out[32], SHA256_CTX *c)
{
  for (unsigned i = 0; i < 32; ++i) {
    out[i] = uint8_t ((c->h >> ((i & 7U) * 8U)) ^ (i * 29U));
  }
}

#define ZIZHAN_UFS_HOST_TEST 1
#include "RootTransportLayout.h"
#include "RootDiagnostics.h"
#include "TransferPoll.h"
#include "UfsRecoveryPolicy.h"

static UfsRootDiagnostics gRootDiagnostic{};
struct UfsHost {
  uintptr_t hc = 0;
  uint8_t *virt = nullptr;
  uint64_t phys = 0, blocks = 0;
  IOLock *lock = nullptr;
  bool ready = false, poisoned = false, writable = false;
};
static UfsHost gHost{};
static uint32_t gHcRegs[64] = {};
static std::vector<uint8_t> gDisk;
static IOLock gUfsLock;

static uint32_t read32 (uintptr_t, unsigned offset)
{
  CHECK ((offset & 3U) == 0U && offset / 4U < 64U);
  return gHcRegs[offset / 4U];
}

static IOReturn recordTransport (IOReturn result, uint32_t ocs)
{
  gRootDiagnostic.result = uint32_t (result);
  gRootDiagnostic.ocs = ocs;
  return result;
}

static void cacheCivac (const void *start, size_t size)
{
  const uintptr_t s = reinterpret_cast<uintptr_t> (start);
  const uintptr_t base = reinterpret_cast<uintptr_t> (gHost.virt);
  CHECK (s >= base && s + size <= base + kDmaBytes);
}

static void cacheInvalidate (const void *start, size_t size)
{
  const uintptr_t s = reinterpret_cast<uintptr_t> (start);
  const uintptr_t base = reinterpret_cast<uintptr_t> (gHost.virt);
  CHECK (s >= base && s + size <= base + kDmaBytes);
}

static void simulateDoorbell0 ()
{
  const uint32_t *utrd = reinterpret_cast<const uint32_t *> (gHost.virt);
  const uint32_t prdtCount = utrd[7] & 0xffffU;
  const uint32_t prdtOff = (utrd[7] >> 16) * 4U;
  CHECK (prdtOff == kPrdtOffset && prdtCount <= kPrdtMaxEntries);
  uint8_t *ucd = gHost.virt + kUcdOffset;
  uint8_t *rsp = ucd + kRspOffset;
  memset (rsp, 0, 512);
  uint32_t ocs = 0;

  if (ucd[0] == 0x01) {
    const uint8_t *cdb = ucd + 16;
    const uint8_t opcode = cdb[0];
    if (opcode == 0x28 || opcode == 0x2a) {
      const uint32_t lba = (uint32_t (cdb[2]) << 24) | (uint32_t (cdb[3]) << 16) |
                           (uint32_t (cdb[4]) << 8) | cdb[5];
      const uint32_t blocks = (uint32_t (cdb[7]) << 8) | cdb[8];
      const uint32_t *prd = reinterpret_cast<const uint32_t *> (ucd + kPrdtOffset);
      uint64_t diskOff = uint64_t (lba) * 4096ULL;
      for (uint32_t i = 0; i < prdtCount; ++i) {
        const uint64_t phys = uint64_t (prd[i * 4U]) | (uint64_t (prd[i * 4U + 1U]) << 32);
        const uint32_t segBytes = (prd[i * 4U + 3U] & 0x3ffffU) + 1U;
        CHECK (phys >= gHost.phys + kDataOffset && phys + segBytes <= gHost.phys + kDmaBytes);
        uint8_t *dma = gHost.virt + (phys - gHost.phys);
        if (opcode == 0x28) {
          if (diskOff + segBytes <= gDisk.size()) {
            memcpy (dma, gDisk.data() + size_t (diskOff), segBytes);
          } else {
            memset (dma, 0, segBytes);
          }
        } else if (diskOff + segBytes <= gDisk.size()) {
          memcpy (gDisk.data() + size_t (diskOff), dma, segBytes);
        }
        diskOff += segBytes;
      }
      CHECK (diskOff - uint64_t (lba) * 4096ULL == uint64_t (blocks) * 4096ULL ||
             diskOff > gDisk.size());
    }
    rsp[0] = 0x21;
    rsp[2] = ucd[2];
    rsp[3] = ucd[3];
  } else {
    rsp[0] = 0x20;
    rsp[3] = ucd[3];
  }

  *reinterpret_cast<volatile uint32_t *> (gHost.virt + 8) = ocs;
  gHcRegs[0x58U / 4U] = 0;
  gHcRegs[0x20U / 4U] |= 1U;
}

static void hostWrite (unsigned offset, uint32_t value)
{
  CHECK ((offset & 3U) == 0U && offset / 4U < 64U);
  if (offset == 0x20U) {
    gHcRegs[offset / 4U] &= ~value;
    return;
  }
  gHcRegs[offset / 4U] = value;
  if (offset == 0x58U && value == 1U) {
    simulateDoorbell0 ();
  }
}

#include "RootQueue.h"
#include "RootCommands.h"
#include "RootLayout.h"

static void setupUfs ()
{
  (void)&hostNop;
  if (!gHost.virt) {
    void *dma = nullptr;
    CHECK (posix_memalign (&dma, 4096, kDmaBytes) == 0);
    gHost.virt = static_cast<uint8_t *> (dma);
  }
  memset (gHost.virt, 0, kDmaBytes);
  memset (gHcRegs, 0, sizeof (gHcRegs));
  gDisk.assign (2048 * 4096, 0);
  gHost.hc = 0;
  gHost.phys = 0x88000000ULL;
  gHost.blocks = gDisk.size() / 4096U;
  gHost.lock = &gUfsLock;
  gHost.ready = true;
  gHost.poisoned = false;
  gHost.writable = true;
  gRootDiagnostic = {};
  ufsSetTestMaxKib (-1);
}

static void testRootTransportLayout ()
{
  static_assert (kUcdOffset == 4096U && kRspOffset == 512U && kPrdtOffset == 1024U);
  static_assert (kPrdtMaxEntries == 2U && kPrdtEntryBytes == 16U);
  static_assert (kPrdtSegmentMax * kPrdtMaxEntries == kDataMax);
  static_assert (kDataOffset == 8192U && kDataMax == 524288U && kDmaBytes == 532480U);
  static_assert (kPrdtOffset + kPrdtMaxEntries * kPrdtEntryBytes <= kDataOffset - kUcdOffset);
  static_assert ((kDmaBytes & 4095U) == 0U);
  CHECK (kDataOffset + kDataMax == kDmaBytes);
}

static void testUfsRetryOverflow ()
{
  CHECK (!ufsShouldRetryScsiBlock (false, false, UINT32_MAX, UINT32_MAX));
  CHECK (!ufsShouldRetryScsiBlock (false, false, UINT32_MAX, 0U));
  CHECK (!ufsShouldRetryScsiBlock (false, false, 0U, 0U));
  CHECK (!ufsShouldRetryScsiBlock (false, false, 0U, 1U));
  CHECK (ufsShouldRetryScsiBlock (false, false, 0U, 2U));
  CHECK (!ufsShouldRetryScsiBlock (false, true, 0U, 3U));
  CHECK (!ufsShouldRetryScsiBlock (true, false, 0U, 3U));
}

static void testUfsKlogSpan ()
{
  uint64_t lba = 77;
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, 1, 2, &lba) == nullptr);
  CHECK (lba == 1);
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 100, 8192, 1, UINT64_MAX - 1ULL, &lba) != nullptr);
  CHECK (strcmp (ufsValidateKlogRange (0, UINT64_MAX, 100, 8192, 1, UINT64_MAX - 1ULL, &lba),
                 "overlaps the root image") == 0);
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, UINT64_MAX - 1ULL, 1, &lba) == nullptr);
  CHECK (lba == UINT64_MAX - 1ULL);
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, UINT64_MAX - 1ULL, 2, &lba) != nullptr);
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, 0, 1, &lba) != nullptr);
  CHECK (ufsValidateKlogRange (10, 9, 0, 0, 1, 1, &lba) != nullptr);
  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, 1, UINT64_MAX, &lba) != nullptr);

  CHECK (ufsValidateKlogRange (0, UINT64_MAX, 0, 0, 1, 1, nullptr) == nullptr);
  const uint64_t first = UINT64_MAX - 10ULL, last = UINT64_MAX;
  CHECK (ufsValidateKlogRange (first, last, 0, 0, 1, 9, &lba) == nullptr);
  CHECK (lba == first + 1ULL);
  CHECK (ufsValidateKlogRange (first, last, 0, 0, 1, 10, &lba) != nullptr);
  CHECK (ufsValidateKlogRange (first, last, 0, 0, 10, 0, &lba) == nullptr);

  const uint64_t udFirst = 1000000ULL;
  const uint64_t udLast = udFirst + 121198075ULL - 1ULL;
  const uint64_t manifest4k = 87919104ULL;
  const uint64_t imageBytes = (manifest4k + 16777216ULL) * 4096ULL;
  CHECK (ufsValidateKlogRange (udFirst, udLast, manifest4k, imageBytes,
                               manifest4k + 16777216ULL, 1024, &lba) == nullptr);
  CHECK (lba == udFirst + manifest4k + 16777216ULL);
  CHECK (ufsValidateKlogRange (udFirst, udLast, manifest4k, imageBytes,
                               manifest4k + 16777215ULL, 1024, &lba) != nullptr);
}

static void testUfsPolicyBounds ()
{
  CHECK (ufsShouldDisableTransport (true, false, false, false) == false);
  CHECK (ufsShouldDisableTransport (false, true, false, false) == false);
  CHECK (ufsShouldDisableTransport (false, false, true, false) == false);
  CHECK (ufsShouldDisableTransport (false, false, false, false) == false);
  CHECK (ufsShouldDisableTransport (false, false, false, true) == true);

  struct Port {
    uint32_t db = 1, irq = 0, polls = 0, acked = 0, clearAfter = 0;
    uint32_t doorbell () { return db; }
    uint32_t interrupt () { return irq; }
    void ackCompletion () { ++acked; }
    void delay ()
    {
      ++polls;
      if (clearAfter && polls >= clearAfter) {
        db = 0;
      }
    }
  };
  Port idle;
  idle.db = 0;
  CHECK (ufsDrainInFlightForPanic (idle, kUfsFatalStatus, UINT32_MAX));
  CHECK (idle.acked == 0);
  Port active;
  active.clearAfter = 7;
  CHECK (ufsDrainInFlightForPanic (active, kUfsFatalStatus, 100));
  CHECK (active.polls == 7 && active.acked == 1);
  Port fatal;
  fatal.irq = kUfsFatalStatus;
  CHECK (!ufsDrainInFlightForPanic (fatal, kUfsFatalStatus, 100));
  Port hung;
  hung.clearAfter = 1000;
  CHECK (!ufsDrainInFlightForPanic (hung, kUfsFatalStatus, 32));
  CHECK (hung.acked == 0);
}

static void testUfsSubmitNull ()
{
  setupUfs ();
  CHECK (hostSubmitAt (0, 0, 0, 100, nullptr) == kIOReturnBadArgument);
}

static void testUfsScsiNull ()
{
  setupUfs ();
  uint8_t cdb[10] = { 0x28 };
  CHECK (hostScsi (0, cdb, 10, true, 0, 100, nullptr) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 2, 0, 4096, 100, nullptr) == kIOReturnBadArgument);
}

static void testUfsCommandsBounds ()
{
  setupUfs ();
  CHECK (ufsClampMaxTransferBytes (0) == kDataLegacyMax);
  CHECK (ufsClampMaxTransferBytes (1) == 4096U);
  CHECK (ufsClampMaxTransferBytes (3) == 4096U);
  CHECK (ufsClampMaxTransferBytes (4) == 4096U);
  CHECK (ufsClampMaxTransferBytes (7) == 4096U);
  CHECK (ufsClampMaxTransferBytes (8) == 8192U);
  CHECK (ufsClampMaxTransferBytes (511) == 520192U);
  CHECK (ufsClampMaxTransferBytes (512) == kDataMax);
  CHECK (ufsClampMaxTransferBytes (UINT32_MAX) == kDataMax);

  uint32_t prd[8] = {};
  uint32_t count = 99;
  const uint64_t base = 0x88000000ULL;
  const uint32_t cap64 = 0x01000000U;
  CHECK (!ufsBuildPrdt (base, 0, 0, kDataMax, cap64, nullptr, &count));
  CHECK (!ufsBuildPrdt (base, 0, 0, kDataMax, cap64, prd, nullptr));
  CHECK (ufsBuildPrdt (base, 0, 0, kDataMax, cap64, prd, &count) && count == 0);
  for (uint32_t word : prd) {
    CHECK (word == 0);
  }
  CHECK (!ufsBuildPrdt (0, 0, 4096, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base + 4, 0, 4096, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (0xfffffffffffff000ULL, 0, 0, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, 2048, 4096, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, kDataMax + 4096, 0, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, kDataMax, 4, kDataMax, cap64, prd, &count));
  CHECK (ufsBuildPrdt (base, kDataMax, 0, kDataMax, cap64, prd, &count) && count == 0);
  CHECK (!ufsBuildPrdt (base, 0, 4098, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, 0, kDataMax + 4, kDataMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, 0, kDataMax, kPrdtSegmentMax, cap64, prd, &count));
  CHECK (!ufsBuildPrdt (base, 0, 4, 0, cap64, prd, &count));
  CHECK (ufsBuildPrdt (base, 0, 4, kDataMax, cap64, prd, &count) && count == 1 && prd[3] == 3);
  CHECK (ufsBuildPrdt (base, 0, 262144, kDataMax, cap64, prd, &count) &&
         count == 1 && prd[3] == 262143);
  CHECK (ufsBuildPrdt (base, 0, 262148, kDataMax, cap64, prd, &count) &&
         count == 2 && prd[3] == 262143 && prd[7] == 3);
  CHECK (ufsBuildPrdt (base, 0, kDataMax, kDataMax, cap64, prd, &count) &&
         count == 2 && prd[7] == 262143);

  const uint64_t exact4g = 0x100000000ULL - kDmaBytes;
  const uint64_t over4g = exact4g + 4096ULL;
  CHECK (ufsBuildPrdt (exact4g, 0, kDataMax, kDataMax, 0, prd, &count) && count == 2);
  CHECK (!ufsBuildPrdt (over4g, 0, kDataMax, kDataMax, 0, prd, &count));
  CHECK (ufsBuildPrdt (over4g, 0, kDataMax, kDataMax, cap64, prd, &count) && count == 2);

  uint8_t *buffer = static_cast<uint8_t *> (malloc (kDataMax));
  CHECK (buffer != nullptr);
  IOLock lock;
  CHECK (hostRead4k (0, 0, 1, nullptr) == kIOReturnBadArgument);
  gHost.lock = nullptr;
  CHECK (hostRead4k (0, 0, 1, buffer) == kIOReturnBadArgument);
  gHost.lock = &lock;
  CHECK (hostRead4kLocked (0, 0, 0) == kIOReturnBadArgument);
  CHECK (hostRead4kLocked (0, 0, 129) == kIOReturnBadArgument);
  CHECK (hostWrite4kLocked (0, 0, 0) == kIOReturnBadArgument);
  CHECK (hostWrite4kLocked (0, 0, 129) == kIOReturnBadArgument);
  gHost.blocks = 1ULL << 32;
  CHECK (hostRead4k (0, 0xffffffffULL, 1, buffer) == kIOReturnSuccess);
  CHECK (hostRead4k (0, 0xffffffffULL, 2, buffer) == kIOReturnBadArgument);
  CHECK (hostRead4k (0, 0xfffffffeULL, 2, buffer) == kIOReturnSuccess);
  gHost.writable = false;
  CHECK (hostWrite4kLocked (0, 0, 1) == kIOReturnNotWritable);
  gHost.writable = true;
  CHECK (hostWrite4kLocked (0, 0xffffffffULL, 2) == kIOReturnBadArgument);
  gHost.blocks = gDisk.size() / 4096U;

  memset (buffer, 0, kDataMax);
  CHECK (hostRead4k (0, 0, 128, buffer) == kIOReturnSuccess);
  memset (gHost.virt + kDataOffset, 0x5a, kDataMax);
  CHECK (hostWrite4kLocked (0, 10, 128) == kIOReturnSuccess);
  memset (buffer, 0, kDataMax);
  CHECK (hostRead4k (0, 10, 128, buffer) == kIOReturnSuccess);
  for (uint32_t i = 0; i < kDataMax; ++i) {
    CHECK (buffer[i] == 0x5a);
  }

  uint32_t scsi = 0;
  uint8_t cdb[16] = {};
  cdb[0] = 0x28;
  CHECK (hostScsiDirAt (0, nullptr, 10, 2, 0, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 0, 2, 0, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 17, 2, 0, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 2, 2048, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 2, kDataMax, 4, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 3, 0, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 0, 0, 4096, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 2, 0, 0, 100, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (0, cdb, 10, 2, 0, 4098, 100, &scsi) == kIOReturnBadArgument);
  uint8_t nopCdb[6] = {};
  CHECK (hostScsiDirAt (0, nopCdb, 6, 0, 0, 0, 0, &scsi) == kIOReturnBadArgument);
  CHECK (hostScsiDirAt (1, cdb, 10, 2, 0, 4096, 100, &scsi) == kIOReturnUnsupported);
  cdb[0] = 0x2a;
  cdb[1] = 0x08;
  CHECK (hostScsiDirAt (0, cdb, 10, 1, 0, 0, 100, &scsi) == kIOReturnBadArgument);
  cdb[7] = 0;
  cdb[8] = 1;
  CHECK (hostScsiDirAt (0, cdb, 10, 1, 0, 8192, 100, &scsi) == kIOReturnUnsupported);
  CHECK (hostScsiDirAt (0, cdb, 10, 1, 0, 4096, 100, &scsi) == kIOReturnSuccess);
  cdb[7] = 0xff;
  cdb[8] = 0xff;
  CHECK (hostScsiDirAt (0, cdb, 10, 1, 0, 4096, 100, &scsi) == kIOReturnUnsupported);
  cdb[0] = 0x28;
  cdb[7] = 0;
  cdb[8] = 1;
  CHECK (hostScsiDirAt (4, cdb, 10, 2, 0, 4096, 100, &scsi) == kIOReturnSuccess);
  CHECK (hostScsiDirAt (5, cdb, 10, 2, 0, 4096, 100, &scsi) == kIOReturnSuccess);

  uint32_t ocs = 0;
  CHECK (hostSubmitAt (0, 0, 0, 0, &ocs) == kIOReturnBadArgument);
  CHECK (hostSubmitAt (0, 0, 4, 100, &ocs) == kIOReturnBadArgument);
  uint32_t value = 0;
  CHECK (hostQueryRead (3, 0, nullptr) == kIOReturnBadArgument);
  CHECK (hostQueryRead (4, 0, &value) == kIOReturnBadArgument);
  gHost.lock = nullptr;
  CHECK (hostSyncCache () == kIOReturnNotReady);
  gHost.lock = &lock;
  gHost.ready = false;
  CHECK (hostSyncCache () == kIOReturnNotReady);
  gHost.ready = true;
  CHECK (hostSyncCache () == kIOReturnSuccess);

  free (buffer);
}

static void testQueueStopNull ()
{
  setupUfs ();
  CHECK (!hostStopQueue (nullptr));
  gHcRegs[0x34U / 4U] = 1;
  gHcRegs[0x30U / 4U] = 0x0f;
  gHcRegs[0x58U / 4U] = 0;
  gHcRegs[0x78U / 4U] = 0;
  gHcRegs[0x20U / 4U] = 0;
  gHcRegs[0x60U / 4U] = 1;
  const char *why = nullptr;
  CHECK (hostStopQueue (&why));
  CHECK (gHcRegs[0x60U / 4U] == 0);
  gHcRegs[0x34U / 4U] = 0;
  why = nullptr;
  CHECK (!hostStopQueue (&why));
  CHECK (why != nullptr);
}

static void testQueueStartNull ()
{
  setupUfs ();
  CHECK (!hostStartQueue (nullptr));
  gHcRegs[0x30U / 4U] = 3;
  gHcRegs[0x60U / 4U] = 0;
  const char *why = nullptr;
  CHECK (hostStartQueue (&why));
  CHECK (gHcRegs[0x50U / 4U] == uint32_t (gHost.phys));
  CHECK (gHcRegs[0x54U / 4U] == uint32_t (gHost.phys >> 32));
  CHECK (gHcRegs[0x60U / 4U] == 1);
}

static void refreshGptHeader ()
{
  uint8_t *h = gDisk.data() + 4096;
  putLe32 (h + 16, 0);
  putLe32 (h + 16, rootCrc32 (h, 92, true));
}

static void refreshGptEntriesCrc ()
{
  uint8_t *h = gDisk.data() + 4096;
  uint8_t *entries = gDisk.data() + 2 * 4096;
  putLe32 (h + 88, rootCrc32 (entries, 4U * 128U));
}

struct WindowSpec {
  std::vector<uint8_t> name;
  uint64_t offset;
  uint64_t size;
};

static WindowSpec makeWindow (const char *name, uint64_t offset, uint64_t size)
{
  WindowSpec w;
  w.name.assign (name, name + strlen (name) + 1);
  w.offset = offset;
  w.size = size;
  return w;
}

static void writeManifestAt (uint64_t block, const std::vector<WindowSpec> &wins,
                             uint64_t imageBytes)
{
  uint8_t *m = gDisk.data() + size_t (block) * 4096;
  memset (m, 0, 4096);
  memcpy (m, "SHNGROOT", 8);
  putLe32 (m + 8, 1);
  putLe32 (m + 12, uint32_t (wins.size()));
  putLe64 (m + 16, imageBytes);
  for (uint32_t i = 0; i < wins.size(); ++i) {
    uint8_t *e = m + 24 + 128 * i;
    CHECK (wins[i].name.size() <= 33);
    const size_t nameBytes = wins[i].name.size() < 32 ? wins[i].name.size() : 32;
    memcpy (e, wins[i].name.data(), nameBytes);
    putLe64 (e + 32, wins[i].offset);
    putLe64 (e + 40, wins[i].size);
    putLe32 (e + 48, 512);
    putLe32 (e + 52, 1);
    memset (e + 56, uint8_t (0x30 + i), 32);
  }
  SHA256_CTX ctx;
  uint8_t digest[32];
  SHA256_Init (&ctx);
  SHA256_Update (&ctx, m, 4064);
  SHA256_Final (digest, &ctx);
  memcpy (m + 4064, digest, 32);
}

static void rehashManifestAt (uint64_t block)
{
  uint8_t *m = gDisk.data() + size_t (block) * 4096;
  SHA256_CTX ctx;
  uint8_t digest[32];
  SHA256_Init (&ctx);
  SHA256_Update (&ctx, m, 4064);
  SHA256_Final (digest, &ctx);
  memcpy (m + 4064, digest, 32);
}

static void buildDefaultLayout (uint64_t manifest4k = 0)
{
  gDisk.assign (2048 * 4096, 0);
  uint8_t *h = gDisk.data() + 4096;
  memcpy (h, "EFI PART", 8);
  putLe32 (h + 8, 0x00010000);
  putLe32 (h + 12, 92);
  putLe32 (h + 16, 0);
  putLe64 (h + 24, 1);
  putLe64 (h + 32, 502);
  putLe64 (h + 40, 10);
  putLe64 (h + 48, 500);
  putLe64 (h + 72, 2);
  putLe32 (h + 80, 4);
  putLe32 (h + 84, 128);

  uint8_t *e = gDisk.data() + 2 * 4096;
  e[0] = 0x11;
  putLe64 (e + 32, 100);
  putLe64 (e + 40, 399);
  static const char userdata[] = "userdata";
  for (unsigned i = 0; i < sizeof (userdata); ++i) {
    e[56 + 2 * i] = static_cast<uint8_t> (userdata[i]);
    e[57 + 2 * i] = 0;
  }
  refreshGptEntriesCrc ();
  refreshGptHeader ();

  std::vector<WindowSpec> wins;
  wins.push_back (makeWindow ("OS", 8192, 8192));
  wins.push_back (makeWindow ("Data", 32768, 4096));
  writeManifestAt (100 + manifest4k, wins, 163840);
}

static bool findLayout (RootLayout &layout, const char **why, uint64_t manifest4k = 0)
{
  *why = nullptr;
  return findRootLayout (&layout, why, manifest4k);
}

static void testLayoutNullOut ()
{
  setupUfs ();
  buildDefaultLayout ();
  const char *why = nullptr;
  CHECK (!findRootLayout (nullptr, &why, 0));
}

static void testLayoutNullWhy ()
{
  setupUfs ();
  gHost.ready = false;
  RootLayout layout;
  CHECK (!findRootLayout (&layout, nullptr, 0));
}

static void testLayoutGptManifest ()
{
  setupUfs ();
  buildDefaultLayout ();
  RootLayout layout;
  const char *why = nullptr;
  CHECK (findLayout (layout, &why));
  CHECK (layout.manifestStatus == 0 && layout.windows == 2);
  CHECK (layout.userdataFirst == 100 && layout.userdataLast == 399);
  CHECK (layout.imageBytes == 163840);
  CHECK (strcmp (layout.window[0].name, "OS") == 0 && layout.window[0].offset == 8192);
  CHECK (strcmp (layout.window[1].name, "Data") == 0 && layout.window[1].offset == 32768);
  CHECK (rootCrc32 (nullptr, 0) == 0);
  static const uint8_t crcVector[9] = { '1', '2', '3', '4', '5', '6', '7', '8', '9' };
  CHECK (rootCrc32 (crcVector, sizeof (crcVector)) == 0xcbf43926U);

  buildDefaultLayout (1);
  layout = {};
  CHECK (findLayout (layout, &why, 1));
  CHECK (layout.manifestStatus == 0);

  buildDefaultLayout ();
  uint8_t *h = gDisk.data() + 4096;
  putLe64 (h + 32, 1ULL << 32);
  refreshGptHeader ();
  CHECK (!findLayout (layout, &why));
  CHECK (why != nullptr && strcmp (why, "GPT usable range") == 0);

  buildDefaultLayout ();
  putLe32 (h + 84, 129);
  CHECK (!findLayout (layout, &why));
  buildDefaultLayout ();
  putLe64 (h + 72, 65);
  CHECK (!findLayout (layout, &why));
  buildDefaultLayout ();
  putLe64 (h + 40, 2);
  refreshGptHeader ();
  CHECK (!findLayout (layout, &why));

  buildDefaultLayout ();
  uint8_t *entries = gDisk.data() + 2 * 4096;
  putLe64 (entries + 40, 501);
  refreshGptEntriesCrc ();
  refreshGptHeader ();
  CHECK (!findLayout (layout, &why));

  buildDefaultLayout ();
  entries = gDisk.data() + 2 * 4096;
  uint8_t *e1 = entries + 128;
  e1[0] = 0x22;
  putLe64 (e1 + 32, 350);
  putLe64 (e1 + 40, 450);
  refreshGptEntriesCrc ();
  refreshGptHeader ();
  CHECK (!findLayout (layout, &why));
  CHECK (why != nullptr && strcmp (why, "GPT partition overlap") == 0);

  buildDefaultLayout ();
  entries = gDisk.data() + 2 * 4096;
  e1 = entries + 128;
  e1[0] = 0x22;
  putLe64 (e1 + 32, 410);
  putLe64 (e1 + 40, 450);
  for (unsigned i = 0; i < sizeof ("userdata"); ++i) {
    e1[56 + 2 * i] = entries[56 + 2 * i];
    e1[57 + 2 * i] = entries[57 + 2 * i];
  }
  refreshGptEntriesCrc ();
  refreshGptHeader ();
  CHECK (!findLayout (layout, &why));
  CHECK (why != nullptr && strcmp (why, "duplicate userdata partition") == 0);

  buildDefaultLayout ();
  uint8_t *m = gDisk.data() + 100 * 4096;
  putLe32 (m + 8, 2);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 2);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe32 (m + 12, 5);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 2);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  m[100] ^= 1;
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 3);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe64 (m + 16, (1ULL << 63));
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 4);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe64 (m + 16, 4097);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 4);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe64 (m + 16, 4096);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 4);

  const uint64_t partitionBytes = 300ULL * 4096ULL;
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe64 (m + 16, partitionBytes);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 0);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe64 (m + 16, partitionBytes + 4096);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 4);

  auto manifestCase = [&] (const std::vector<WindowSpec> &wins, uint64_t imageBytes) -> uint32_t {
    buildDefaultLayout ();
    writeManifestAt (100, wins, imageBytes);
    RootLayout out;
    const char *reason = nullptr;
    CHECK (findLayout (out, &reason));
    return out.manifestStatus;
  };
  CHECK (manifestCase ({ makeWindow ("OS", 8192, 512) }, 163840) == 0);
  CHECK (manifestCase ({ makeWindow ("OS", 8192, 0) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", 8192, 513) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", 8193, 512) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", 0, 4096) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", 8192, UINT64_MAX - 511ULL) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", UINT64_MAX - 4095ULL, 4096) }, 163840) == 4);
  CHECK (manifestCase ({ makeWindow ("OS", 8192, 8192), makeWindow ("Data", 12288, 4096) }, 163840) == 6);
  CHECK (manifestCase ({ makeWindow ("OS", 8192, 4096), makeWindow ("OS", 32768, 4096) }, 163840) == 5);
  std::string name31 (31, 'A'), name32 (32, 'B');
  CHECK (manifestCase ({ makeWindow (name31.c_str(), 8192, 4096) }, 163840) == 0);
  CHECK (manifestCase ({ makeWindow (name32.c_str(), 8192, 4096) }, 163840) == 5);

  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  putLe32 (m + 24 + 48, 1024);
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 7);
  buildDefaultLayout ();
  m = gDisk.data() + 100 * 4096;
  m[24 + 32] = 0;
  m[24 + 33] = 0;
  rehashManifestAt (100);
  CHECK (findLayout (layout, &why) && layout.manifestStatus == 4);
}

}  // namespace ufs_mock

struct TestCase {
  const char *name;
  void (*run) ();
};

int main (int argc, char **argv)
{
  const char *filter = argc > 1 ? argv[1] : nullptr;
  const TestCase tests[] = {
    { "sparse_find_bounds", testSparseFindBounds },
    { "sparse_layout_null", testSparseLayoutNull },
    { "sparse_packed_bounds", testSparsePackedBounds },
    { "sparse_import_io", testSparseImportAndIo },
    { "persist_math_overflow", testPersistMathOverflow },
    { "persist_has_bounds", testPersistHasBounds },
    { "persist_open_null_seed", testPersistOpenNullSeed },
    { "persist_open_huge_pages", testPersistOpenHugePages },
    { "persist_open_bounds", testPersistOpenBounds },
    { "persist_iter_null_scratch", testPersistIterNullScratch },
    { "persist_iter_inactive", testPersistIterInactive },
    { "persist_write_null_data", testPersistWriteNullData },
    { "persist_iter_write_bounds", testPersistIterationAndWriteBounds },
    { "root_transport_layout", ufs_mock::testRootTransportLayout },
    { "ufs_retry_overflow", ufs_mock::testUfsRetryOverflow },
    { "ufs_klog_span", ufs_mock::testUfsKlogSpan },
    { "ufs_policy_bounds", ufs_mock::testUfsPolicyBounds },
    { "ufs_submit_null", ufs_mock::testUfsSubmitNull },
    { "ufs_scsi_null", ufs_mock::testUfsScsiNull },
    { "ufs_commands_bounds", ufs_mock::testUfsCommandsBounds },
    { "queue_stop_null", ufs_mock::testQueueStopNull },
    { "queue_start_null", ufs_mock::testQueueStartNull },
    { "layout_null_out", ufs_mock::testLayoutNullOut },
    { "layout_null_why", ufs_mock::testLayoutNullWhy },
    { "layout_gpt_manifest", ufs_mock::testLayoutGptManifest },
  };
  for (const TestCase &test : tests) {
    if (filter && !strstr (test.name, filter)) {
      continue;
    }
    test.run ();
  }
  printf ("native-storage-headers-asan: PASS (%d checks)\n", gChecks);
  return 0;
}
