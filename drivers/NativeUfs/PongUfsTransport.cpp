// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pong/SM8475 UFS transport. Writes are boot-arg gated and limited to the
// declared SHNGROOT windows, including the independent persistent APFS Data.
// Shared queue/protocol code derives
// from Sheng; board addresses and stream ID come from Pong's live DT.
#include <IOKit/IOService.h>
#include <IOKit/IOBufferMemoryDescriptor.h>
#include <IOKit/IOBSD.h>
#include <IOKit/storage/IOBlockStorageDevice.h>
#include <IOKit/storage/IOMedia.h>
#include <IOKit/IOLib.h>
#include <vm/vm_kern.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <mach/mach_time.h>
#include <libkern/c++/OSBoolean.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSIterator.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSSymbol.h>
#include <libkern/c++/OSString.h>
#include <libkern/OSKextLib.h>
#include <libkern/crypto/sha2.h>
#include <pexpert/pexpert.h>
#include <sys/param.h>
#include <sys/types.h>
#include "../PongProbe.h"

namespace {
#include "RootTransportLayout.h"
#include "RootDiagnostics.h"
#include "TransferPoll.h"
#include "UfsRecoveryPolicy.h"
#include "SmmuTakeover.h"
static UfsRootDiagnostics gRootDiagnostic;
struct UfsHost {
  OSSharedPtr<IOMemoryMap> hcMap, smmuMap;
  uintptr_t hc = 0, smmu = 0, cb = 0;
  IOBufferMemoryDescriptor *dma = nullptr;
  uint8_t *virt = nullptr;
  uint64_t phys = 0, blocks = 0;
  IOLock *lock = nullptr;
  bool ready = false, poisoned = false;
  bool writable = false;
};
static UfsHost gHost;
static uint32_t gWifiUfsReady;
static bool gTransportAttempted;
enum : uint64_t {
  // zizhan (MIX Fold 2) LUN0 GPT entry "userdata" (sda36), read from the live device;
  // Pong's were 0x413248 / 0x75a40ea. Names kept so the shared code stays unchanged.
  kPongUserdataFirst4k = 0x2dfa00ULL,
  kPongUserdataLast4k = 0x76753faULL,
  kRootLogicalBlock = 512,
};
struct RootDiskWindow {
  const char *name;
  const char *product;
  const char *signature;
  unsigned signatureOffset;
  uint64_t baseByte;
  uint64_t size;
};
static RootDiskWindow gRootWindows[3];
static unsigned gRootWindowCount;
static uint32_t read32(uintptr_t base, unsigned offset) {
  return *reinterpret_cast<volatile uint32_t *>(base + offset);
}
static void write32(uintptr_t base, unsigned offset, uint32_t value) {
  __asm__ volatile("dsb sy" ::: "memory");
  *reinterpret_cast<volatile uint32_t *>(base + offset) = value;
  __asm__ volatile("dsb sy" ::: "memory");
}
static uintptr_t mapPhys(uint64_t base, uint64_t size, OSSharedPtr<IOMemoryMap> &keep) {
  OSSharedPtr<IOMemoryDescriptor> memory(IOMemoryDescriptor::withPhysicalAddress(base, size, kIODirectionInOut), OSNoRetain);
  if (memory) keep = OSSharedPtr<IOMemoryMap>(memory->map(kIOMapAnywhere | kIOMapInhibitCache), OSNoRetain);
  return keep ? keep->getVirtualAddress() : 0;
}
static IOReturn recordTransport(IOReturn result, uint32_t ocs) {
  gRootDiagnostic.result = static_cast<uint32_t>(result); gRootDiagnostic.ocs = ocs;
  gRootDiagnostic.hcs = read32(gHost.hc, 0x30);
  gRootDiagnostic.hce = read32(gHost.hc, 0x34);
  gRootDiagnostic.doorbell = read32(gHost.hc, 0x58);
  gRootDiagnostic.interrupt = read32(gHost.hc, 0x20);
  gRootDiagnostic.list = uint64_t(read32(gHost.hc, 0x50)) | (uint64_t(read32(gHost.hc, 0x54)) << 32);
  gRootDiagnostic.runStop = read32(gHost.hc, 0x60);
  gRootDiagnostic.ahit = read32(gHost.hc, 0x18);
  for (unsigned i = 0; i < 5; ++i) gRootDiagnostic.uic[i] = read32(gHost.hc, 0x38 + i * 4);
  if (gHost.smmu && gHost.cb) {
    gRootDiagnostic.gfsr = read32(gHost.smmu, 0x48);
    gRootDiagnostic.gsyn = read32(gHost.smmu, 0x54);
    gRootDiagnostic.fsr = read32(gHost.cb, 0x58);
    gRootDiagnostic.fsyn = read32(gHost.cb, 0x68);
    gRootDiagnostic.far = uint64_t(read32(gHost.cb, 0x60)) | (uint64_t(read32(gHost.cb, 0x64)) << 32);
  }
  return result;
}
static void cacheCivac(const void *start, size_t size) {
  uintptr_t end = reinterpret_cast<uintptr_t>(start) + size;
  for (uintptr_t at = reinterpret_cast<uintptr_t>(start) & ~uintptr_t(63); at < end; at += 64)
    __asm__ volatile("dc civac, %0" :: "r"(at) : "memory");
  __asm__ volatile("dsb sy" ::: "memory");
}
static void cacheInvalidate(const void *start, size_t size) {
  __asm__ volatile("dsb sy" ::: "memory");
  uintptr_t end = reinterpret_cast<uintptr_t>(start) + size;
  for (uintptr_t at = reinterpret_cast<uintptr_t>(start); at < end; at += 64)
    __asm__ volatile("dc ivac, %0" :: "r"(at) : "memory");
  __asm__ volatile("dsb sy" ::: "memory");
}
static void hostWrite(unsigned offset, uint32_t value) { write32(gHost.hc, offset, value); }
#include "RootQueue.h"
#include "RootCommands.h"
#include "RootLayout.h"

static bool transportFailure(const char *why) {
  gHost.ready = false;
  // Serialize first fatal failure across concurrent window workers before touching static text[2400].
  static uint32_t gTransportFailedOnce = 0;
  if (__atomic_exchange_n(&gTransportFailedOnce, 1u, __ATOMIC_ACQ_REL) != 0u) {
    return false;
  }
  // No panic, reset, retry or DMA release after a timeout. The controller
  // may still own the allocation. Preserve evidence and let BSD continue.
  // Static: keeps 2.4 KiB off the worker stack (11-18 stack audit).
  static char text[2400];
  formatUfsRootDiagnostics(text, sizeof(text), gRootDiagnostic, why, "PONG_UFS TRANSPORT");
  IOLog("%s\nPONG_UFS: no media published; continue boot\n", text);
  PongProbeRecord(4, "ufs-transport", PongProbeFail, why, gRootDiagnostic.result);
  snprintf(text, sizeof(text), "stage=%s op=%x ocs=%x scsi=%x protocol=%u", gRootDiagnostic.stage,
           gRootDiagnostic.opcode, gRootDiagnostic.ocs, gRootDiagnostic.scsi, gRootDiagnostic.protocol);
  PongProbeRecord(5, "ufs-command", PongProbeFail, text, gRootDiagnostic.dma);
  snprintf(text, sizeof(text), "hcs=%x db=%x is=%x fsr=%x syn=%x", gRootDiagnostic.hcs,
           gRootDiagnostic.doorbell, gRootDiagnostic.interrupt, gRootDiagnostic.fsr, gRootDiagnostic.fsyn);
  PongProbeRecord(6, "ufs-hardware", PongProbeFail, text, gRootDiagnostic.far);
  return false;
}

static bool hostBringUp() {
  uint32_t requestWrites = 0;
  gHost.writable = PE_parse_boot_argn("pong_ufs_readwrite", &requestWrites, sizeof(requestWrites)) &&
      requestWrites == 1;
  IOLog("PONG_UFS: storage write path %s by pong_ufs_readwrite boot-arg\n",
        gHost.writable ? "enabled" : "disabled");
  gRootDiagnostic.stage = "controller map";
  gHost.hc = mapPhys(0x01d84000, 0x3000, gHost.hcMap);
  if (!gHost.hc) return transportFailure("controller map");
  gRootDiagnostic.cap = read32(gHost.hc, 0);
  gRootDiagnostic.version = read32(gHost.hc, 8);
  recordTransport(kIOReturnNotReady, 15);
  gRootDiagnostic.stage = "DMA allocation";
  gHost.dma = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,
    IOOptionBits(kIODirectionInOut) | IOOptionBits(kIOMemoryPhysicallyContiguous) | IOOptionBits(kIOMemoryMapperNone), kDmaBytes, 4096);
  gHost.lock = IOLockAlloc();
  if (!gHost.dma || !gHost.lock) return transportFailure("DMA allocation");
  gHost.virt = static_cast<uint8_t *>(gHost.dma->getBytesNoCopy());
  IOByteCount contiguous = 0;
  gHost.phys = gHost.dma->getPhysicalSegment(0, &contiguous, kIOMemoryMapperNone);
  gRootDiagnostic.dma = gHost.phys; gRootDiagnostic.contiguous = contiguous;
  if (!gHost.virt || !gHost.phys || (gHost.phys & 4095) || contiguous < kDmaBytes ||
      (!(gRootDiagnostic.cap & 0x01000000) && gHost.phys + kDmaBytes > 0x100000000ULL))
    return transportFailure("DMA address/contiguity");
  bzero(gHost.virt, kDmaBytes); cacheCivac(gHost.virt, kDmaBytes);
  gRootDiagnostic.stage = "quiesce firmware queue";
  const char *why = nullptr;
  if (!hostStopQueue(&why)) return transportFailure(why);
  gRootDiagnostic.stage = "SMMU plan";
  gHost.smmu = mapPhys(0x15000000, 0x100000, gHost.smmuMap);
  if (!gHost.smmu) return transportFailure("SMMU map");
  auto read = [](unsigned offset) { return read32(gHost.smmu, offset); };
  UfsSmmuPlan plan = planUfsSmmu(0xe0, gHost.phys, kDmaBytes, read, 78, 120);
  gRootDiagnostic.smmuId1 = read(0x24); gRootDiagnostic.smmuId2 = read(0x28);
  gRootDiagnostic.smmuSlot = plan.slot; gRootDiagnostic.smr = plan.smr; gRootDiagnostic.s2cr = plan.s2cr;
  unsigned rawBanks = gRootDiagnostic.smmuId1 & 255, rawGroups = read(0x20) & 255;
  IOLog("PONG_UFS: SMMU id0=%08x id1=%08x id2=%08x HW banks=%u groups=%u effective banks=%u groups=%u\n",
        read(0x20), gRootDiagnostic.smmuId1, gRootDiagnostic.smmuId2, rawBanks, rawGroups,
        rawBanks < 78 ? rawBanks : 78, rawGroups < 120 ? rawGroups : 120);
  if (plan.error) return transportFailure(plan.error);
  IOLog("PONG_UFS: SID e0 slot=%u firmware-bank=%u target-bank=%u action=%s\n",
        plan.slot, plan.previousBank, plan.bank,
        plan.migrate ? "migrate exact firmware mapping" : plan.reuse ? "reuse bypass" : "install exact mapping");
  gHost.cb = gHost.smmu + (plan.pages + plan.bank) * 4096;
  gRootDiagnostic.stage = "SMMU stream configuration";
  why = configureUfsSmmu(plan, 0xe0, read, [](unsigned offset, uint32_t value) { write32(gHost.smmu, offset, value); });
  gRootDiagnostic.smr = read(0x800 + 4 * plan.slot); gRootDiagnostic.s2cr = read(0xc00 + 4 * plan.slot);
  gRootDiagnostic.cbar = read(0x1000 + 4 * plan.bank); gRootDiagnostic.cba2r = read(0x1800 + 4 * plan.bank);
  gRootDiagnostic.sctlr = read32(gHost.cb, 0);
  if (why) return transportFailure(why);
  gRootDiagnostic.stage = "request list start";
  if (!hostStartQueue(&why)) return transportFailure(why);
  gRootDiagnostic.stage = "NOP OUT";
  if (hostNop() != kIOReturnSuccess) return transportFailure("NOP OUT");
  uint32_t power = 0, scsi = 0;
  gRootDiagnostic.stage = "power mode query";
  if (hostQueryRead(3, 2, &power) != kIOReturnSuccess) return transportFailure("power mode query");
  gRootDiagnostic.power = power;
  if ((power & 0xff) != 0x11) {
    gRootDiagnostic.stage = "wake device";
    uint8_t ssu[6] = {0x1b, 0, 0, 0, 0x10, 0};
    if (hostScsi(0xd0, ssu, 6, false, 0, 500000, &scsi) != kIOReturnSuccess) return transportFailure("START STOP UNIT");
    IOSleep(50);
  }
  gRootDiagnostic.stage = "LUN 0 ready";
  for (unsigned attempt = 0; attempt < 20 && !gHost.poisoned; ++attempt) {
    uint8_t tur[6] = {};
    if (hostScsi(0, tur, 6, false, 0, 200000, &scsi) == kIOReturnSuccess) { gHost.ready = true; break; }
    IOSleep(10);
  }
  if (!gHost.ready) return transportFailure("LUN 0 not ready");
  gRootDiagnostic.stage = "READ CAPACITY";
  uint8_t capacity[10] = {0x25};
  if (hostScsi(0, capacity, 10, true, 8, 200000, &scsi) != kIOReturnSuccess) return transportFailure("READ CAPACITY");
  uint32_t last = loadBe32(gHost.virt + kDataOffset), blockSize = loadBe32(gHost.virt + kDataOffset + 4);
  if (!last || last == 0xffffffff || blockSize != 4096) return transportFailure("unsupported LUN geometry");
  gHost.blocks = uint64_t(last) + 1;
  IOLog("PONG_UFS: transport ready LUN=0 block=4096 blocks=%llu; WRITE(10) FUA=%s; writes stay inside declared SHNGROOT windows\n",
        gHost.blocks, gHost.writable ? "enabled" : "disabled");
  __atomic_store_n(&gWifiUfsReady,1,__ATOMIC_RELEASE);
  return true;
}
}

// Boot-time I/O accounting per window (OS, SystemOS, Data), printed every 5 s
// while the root is being found: tells a stalled transport from a stalled consumer.
struct UfsIoStat { uint64_t count, bytes, since, longest; };
static UfsIoStat gIoStat[3];
extern "C" struct vnode *rootvnode;
// osfmk/kern/thread.c (patches/xnu-ipados18/0005): one console line per waiting thread with its wait event and frames.
extern "C" void pong_dump_waiting_threads(const char *why);
static void ufsIoMonitor(void *, wait_result_t) {
  static const char *const names[3] = {"OS", "SystemOS", "Data"};
  for (unsigned tick = 1; tick <= 36; ++tick) {
    IOSleep(5000);
    char line[400]; int n = snprintf(line, sizeof(line), "PONG_UFS IO t=%us", tick * 5);
    const uint64_t now = mach_absolute_time();
    for (unsigned i = 0; i < 3 && n > 0 && n < int(sizeof(line)); ++i) {
      const uint64_t since = __atomic_load_n(&gIoStat[i].since, __ATOMIC_RELAXED);
      uint64_t busy = 0, longest = 0;
      if (since && now > since) {
        absolutetime_to_nanoseconds(now - since, &busy);
      }
      absolutetime_to_nanoseconds(__atomic_load_n(&gIoStat[i].longest, __ATOMIC_RELAXED), &longest);
      n += snprintf(line + n, sizeof(line) - n, " %s n=%llu KiB=%llu busy=%llums longest=%llums", names[i],
                    __atomic_load_n(&gIoStat[i].count, __ATOMIC_RELAXED),
                    __atomic_load_n(&gIoStat[i].bytes, __ATOMIC_RELAXED) / 1024, busy / 1000000, longest / 1000000);
    }
    IOLog("%s\n", line);
    // A good boot has the root mounted within ~10 s. A failed one stalls with the transport idle (g14, g22, g24),
    // so show where every thread waits, twice, to tell stuck threads from slow ones.
    if ((tick == 5 || tick == 9) && !__atomic_load_n(&rootvnode, __ATOMIC_ACQUIRE))
      pong_dump_waiting_threads(tick == 5 ? "root not mounted at 25 s" : "root not mounted at 45 s");
  }
  thread_terminate(current_thread());
}
class PongUfsBlock : public IOBlockStorageDevice {
  OSDeclareDefaultStructors(PongUfsBlock)
  unsigned slot = 2;
  uint8_t *bounce = nullptr;
  IOLock *mutex = nullptr;
  bool online = false;
  RootDiskWindow window = {};
public:
  bool init(OSDictionary *properties, const RootDiskWindow &selected);
  bool start(IOService *provider) override;
  void free() override;
  IOReturn doEjectMedia() override { return kIOReturnUnsupported; }
  IOReturn doFormatMedia(UInt64) override { return kIOReturnNotWritable; }
  UInt32 doGetFormatCapacities(UInt64 *, UInt32) const override { return 0; }
  char *getVendorString() override { return const_cast<char *>("Pong"); }
  char *getProductString() override { return const_cast<char *>(window.product); }
  char *getRevisionString() override { return const_cast<char *>("1"); }
  char *getAdditionalDeviceInfoString() override { return const_cast<char *>(window.name); }
  IOReturn reportBlockSize(UInt64 *v) override { *v = kRootLogicalBlock; return kIOReturnSuccess; }
  IOReturn reportMaxValidBlock(UInt64 *v) override { *v = window.size / kRootLogicalBlock - 1; return kIOReturnSuccess; }
  IOReturn reportEjectability(bool *v) override { *v = false; return kIOReturnSuccess; }
  IOReturn reportRemovability(bool *v) override { *v = false; return kIOReturnSuccess; }
  IOReturn reportWriteProtection(bool *v) override {
    *v = !gHost.writable || (window.baseByte & 4095) || (window.size & 4095);
    return kIOReturnSuccess;
  }
  IOReturn reportMediaState(bool *v, bool *changed) override { *v = online && gHost.ready; if (changed) *changed = false; return kIOReturnSuccess; }
  IOReturn doSynchronizeCache() override { return hostSyncCache(); }
  IOReturn doSynchronize(UInt64, UInt64, IOOptionBits) override { return doSynchronizeCache(); }
  IOReturn getWriteCacheState(bool *v) override { *v = false; return kIOReturnSuccess; }
  IOReturn setWriteCacheState(bool) override { return kIOReturnNotWritable; }
  IOReturn doAsyncReadWrite(IOMemoryDescriptor *, UInt64, UInt64, IOStorageAttributes *, IOStorageCompletion *) override;
  void completeTransfer(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count, IOStorageCompletion completion);
};
OSDefineMetaClassAndStructors(PongUfsBlock, IOBlockStorageDevice)
// zizhan: the ramoops console comes back from DRAM with flipped bits once the phone is warm (the reset's self-refresh;
// g54-g104 lost most summaries). pong_klog_4k=<4 KiB block relative to userdata> names a pinned Android file
// (tools/mac/klog.py) whose first block holds "PONGKLOG", that block number and the data block count. pong_klog_flush()
// copies both ramoops zones (CONSOLE and DIAG, raw, as RamoopsDump reads them) behind that block with FUA writes and
// then marks the header written; the host reads the file's blocks from the userdata partition. Called before the deadline
// and panic resets (ArmDTPlatform/PongBootReset.h). Nothing is written unless the header names itself.
extern "C" vm_offset_t ml_io_map_wcomb(vm_offset_t phys_addr, vm_size_t size);
enum : uint64_t {kKlogRamoops = 0x85200000ULL, kKlogBytes = 0x400000ULL, kKlogData4k = kKlogBytes / 4096};
static uint64_t gKlog4k, gKlogLba, gKlogFlushes;
static vm_offset_t gKlogSource;
static void klogHeader(uint8_t *h, uint32_t state, uint32_t reason, uint32_t status) {
  bzero(h, 4096);
  memcpy(h, "PONGKLOG", 8);
  memcpy(h + 8, &gKlog4k, 8);
  const uint32_t data = kKlogData4k;
  memcpy(h + 16, &data, 4);
  memcpy(h + 20, &state, 4);
  memcpy(h + 24, &gKlogFlushes, 8);
  const uint64_t now = mach_absolute_time();
  memcpy(h + 32, &now, 8);
  memcpy(h + 40, &reason, 4);
  memcpy(h + 44, &status, 4);
}
static void klogInit(const RootLayout &layout, uint64_t manifest4k) {
  uint64_t klog4k = 0;
  if (!PE_parse_boot_argn("pong_klog_4k", &klog4k, sizeof(klog4k)) || !klog4k) {
    return;
  }
  uint64_t lba = 0;
  const char *why = ufsValidateKlogRange(
      layout.userdataFirst, layout.userdataLast, manifest4k, layout.imageBytes, klog4k, kKlogData4k, &lba);
  if (!why && hostRead4k(0, lba, 1, gScratch) != kIOReturnSuccess) {
    why = "header read";
  } else if (!why && (memcmp(gScratch, "PONGKLOG", 8) || le64(gScratch + 8) != klog4k || le32(gScratch + 16) != kKlogData4k)) {
    why = "header does not name this block";
  } else if (!why && !gHost.writable) {
    why = "writes disabled (pong_ufs_readwrite)";
  } else if (!why && !(gKlogSource = ml_io_map_wcomb(kKlogRamoops, kKlogBytes))) {
    why = "ramoops map";
  }
  if (why) {
    IOLog("PONG KLOG: userdata+%llu not used: %s\n", klog4k, why);
    return;
  }
  gKlog4k = klog4k;
  __atomic_store_n(&gKlogLba, lba, __ATOMIC_RELEASE);
  IOLog("PONG KLOG: ramoops copies go to userdata+%llu (LUN 0 block %llu), %llu blocks\n", klog4k, lba, 1 + kKlogData4k);
}
// reason 1 = deadline, 2 = panic. In a panic the other cores are stopped: no lock (a transfer cut off midway fails or
// times out, and the ramoops stays in DRAM as before). Returns 0 when the copy and its header are on the medium.
extern "C" int pong_klog_flush(int reason) {
  const uint64_t lba = __atomic_load_n(&gKlogLba, __ATOMIC_ACQUIRE);
  if (!lba || !gKlogSource || !gHost.hc || !gHost.virt) {
    return -1;
  }
  const bool panicking = (reason == 2);
  if (!panicking) {
    if (!gHost.lock) {
      return -1;
    }
    IOLockLock(gHost.lock);
  } else if (!gHost.poisoned && gHost.ready) {
    struct PanicDrainPort {
      uint32_t doorbell() { return read32(gHost.hc, 0x58); }
      uint32_t interrupt() { return read32(gHost.hc, 0x20); }
      void ackCompletion() { hostWrite(0x20, 1u); }
      void delay() { IODelay(2); }
    } drainPort;
    if (!ufsDrainInFlightForPanic(drainPort, kUfsFatalStatus, 25000u)) {
      gHost.poisoned = true;
      gHost.ready = false;
    }
  }
  if (gHost.poisoned || !gHost.ready) {
    if (!panicking) {
      IOLockUnlock(gHost.lock);
    }
    return -1;
  }
  IOReturn status = kIOReturnSuccess;
  uint8_t *data = gHost.virt + kDataOffset;
  for (uint64_t done = 0; done < kKlogBytes && status == kIOReturnSuccess; done += kDataMax) {
    memcpy(data, reinterpret_cast<const void *>(gKlogSource + done), kDataMax);
    status = hostWrite4kLocked(0, lba + 1 + done / 4096, kDataMax / 4096);
  }
  ++gKlogFlushes;
  klogHeader(data, status == kIOReturnSuccess ? 1 : 2, uint32_t(reason), uint32_t(status));
  const IOReturn headerStatus = hostWrite4kLocked(0, lba, 1);
  if (!panicking) {
    IOLockUnlock(gHost.lock);
  }
  return status == kIOReturnSuccess && headerStatus == kIOReturnSuccess ? 0 : int(status ? status : headerStatus);
}

static bool deferPublish(PongUfsBlock *block);

// If an expected APFS volume is absent, list only IOMedia objects beneath the
// selected UFS window. This keeps the failure report specific to the
// SystemOS image and reveals whether the UUID, the volume, or its ancestry is
// the mismatch.
static unsigned native_pong_log_ufs_window_media(const char *windowKey) {
  OSDictionary *matching = IOService::serviceMatching("IOMedia");
  OSIterator *iterator = matching ? IOService::getMatchingServices(matching) : nullptr;
  OSSafeReleaseNULL(matching);
  if (!iterator) {
    IOLog("PONG APFS: window media enumeration unavailable window=%s\n", windowKey);
    return 0;
  }

  unsigned candidates = 0;
  while (OSObject *object = iterator->getNextObject()) {
    IOService *media = OSDynamicCast(IOService, object);
    if (!media) continue;

    bool targetWindow = false;
    bool readOnlyWindow = false;
    bool writableWindow = false;
    unsigned depth = 0;
    for (IOService *provider = media; provider && depth < 64;
         provider = provider->getProvider(), ++depth) {
      PongUfsBlock *block = OSDynamicCast(PongUfsBlock, provider);
      if (!block) continue;
      targetWindow = block->getProperty(windowKey) == kOSBooleanTrue;
      readOnlyWindow = block->getProperty("PongReadOnly") == kOSBooleanTrue;
      writableWindow = block->getProperty("PongWritable") == kOSBooleanTrue;
      break;
    }
    if (!targetWindow) continue;

    ++candidates;
    OSString *uuid = OSDynamicCast(OSString, media->getProperty("UUID"));
    OSString *name = OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey));
    IOLog("PONG APFS: window media uuid=%s bsd=%s readonly=%d writable=%d depth=%u\n",
          uuid ? uuid->getCStringNoCopy() : "?",
          name ? name->getCStringNoCopy() : "?", readOnlyWindow, writableWindow, depth);
  }
  iterator->release();
  IOLog("PONG APFS: window media count=%u window=%s\n", candidates, windowKey);
  return candidates;
}

// Development APFS handoff: resolve a unique APFS IOMedia by its observed
// volume UUID and prove that it descends from the matching SHNGROOT UFS window.
// This is device ancestry, not cryptographic image authentication.
extern "C" int native_pong_ufs_volume_device(const char *uuid, int kind,
                                               dev_t *device, char *path, size_t pathSize) {
  if (!uuid || strlen(uuid) != 36 || !device || !path || pathSize < 8 || kind<0 || kind>2) return 0;
  const char *windowName=kind==2?"Data":kind==1?"SystemOS":"OS";
  const char *windowKey=kind==2?"PongDataWindow":kind==1?"PongSystemOSWindow":"PongRootWindow";
  *device = NODEV;
  path[0] = 0;

  OSDictionary *matching = IOService::serviceMatching("IOMedia");
  OSDictionary *properties = OSDictionary::withCapacity(1);
  OSString *wanted = OSString::withCString(uuid);
  if (!matching || !properties || !wanted) {
    OSSafeReleaseNULL(wanted);
    OSSafeReleaseNULL(properties);
    OSSafeReleaseNULL(matching);
    return 0;
  }
  bool ready = properties->setObject("UUID", wanted) &&
      matching->setObject("IOPropertyMatch", properties);
  wanted->release();
  properties->release();
  OSIterator *iterator = nullptr;
  if (ready && kind) {
    IOLog("PONG APFS: wait for %s UUID %.36s, timeout=5s\n", windowName,uuid);
    auto published = IOService::waitForMatchingService(matching, 5ULL * 1000000000ULL);
    if (published) {
      published->release();
      IOLog("PONG APFS: %s UUID appeared; rechecking IOMedia\n",windowName);
      iterator = IOService::getMatchingServices(matching);
    } else {
      IOLog("PONG APFS: %s UUID wait timed out\n",windowName);
    }
  } else if (ready) {
    iterator = IOService::getMatchingServices(matching);
  }
  matching->release();
  if (!iterator) {
    IOLog("PONG APFS: UUID lookup unavailable uuid=%.36s window=%s\n", uuid,
          windowName);
    if (kind) native_pong_log_ufs_window_media(windowKey);
    return 0;
  }

  unsigned matches = 0;
  bool accepted = false;
  dev_t selected = NODEV;
  char selectedPath[64] = {};
  while (OSObject *object = iterator->getNextObject()) {
    IOService *media = OSDynamicCast(IOService, object);
    if (!media) continue;
    ++matches;
    if (matches != 1) { accepted = false; break; }
    OSString *identity = OSDynamicCast(OSString, media->getProperty("UUID"));
    OSString *name = OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey));
    OSNumber *major = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMajorKey));
    OSNumber *minor = OSDynamicCast(OSNumber, media->getProperty(kIOBSDMinorKey));
    if (!identity || strcmp(identity->getCStringNoCopy(), uuid) || !name || !major || !minor ||
        !name->getLength() || name->getLength() >= sizeof(selectedPath) - 6 ||
        name->getLength() >= pathSize - 6 || major->unsigned64BitValue() > 255 ||
        minor->unsigned64BitValue() > 0xffffff) {
      IOLog("PONG APFS: UUID candidate malformed uuid=%.36s identity=%d bsd=%d major=%d minor=%d\n",
            uuid, identity != nullptr, name != nullptr, major != nullptr, minor != nullptr);
      continue;
    }

    bool validWindow = false;
    bool foundUfsWindow = false;
    unsigned depth = 0;
    for (IOService *provider = media; provider && depth < 64;
         provider = provider->getProvider(), ++depth) {
      PongUfsBlock *block = OSDynamicCast(PongUfsBlock, provider);
      if (!block) continue;
      foundUfsWindow = true;
      validWindow = block->getProperty(windowKey) == kOSBooleanTrue &&
          block->getProperty("PongUfsWindow") == kOSBooleanTrue;
      if(kind==2) {
        validWindow=validWindow && block->getProperty("PongWritable")==kOSBooleanTrue &&
            media->getProperty(kIOMediaWritableKey)==kOSBooleanTrue;
      }
      break;
    }
    if (!validWindow) {
      IOLog("PONG APFS: UUID candidate rejected uuid=%.36s bsd=%s ufs-window=%d depth=%u window=%s\n",
            uuid, name->getCStringNoCopy(), foundUfsWindow, depth,
            windowName);
      continue;
    }

    selected = static_cast<dev_t>(makedev(major->unsigned32BitValue(), minor->unsigned32BitValue()));
    snprintf(selectedPath, sizeof(selectedPath), "/dev/%s", name->getCStringNoCopy());
    accepted = true;
  }
  iterator->release();
  if (!accepted || matches != 1) {
    IOLog("PONG APFS: UUID lookup miss wanted=%.36s matches=%u accepted=%d window=%s\n",
          uuid, matches, accepted, windowName);
    if (kind) native_pong_log_ufs_window_media(windowKey);
    return 0;
  }
  *device = selected;
  strlcpy(path, selectedPath, pathSize);
  IOLog("PONG APFS: UUID %.36s bound to %s UFS window %s\n", uuid,
        windowName, selectedPath);
  return 1;
}

extern "C" int native_pong_ufs_data_volume_device(const char *uuid,dev_t *device,
    char *path,size_t pathSize,uint64_t *bytes) {
  if(!bytes)return 0;
  *bytes=0;
  if(!native_pong_ufs_volume_device(uuid,2,device,path,pathSize))return 0;
  for(unsigned i=0;i<gRootWindowCount;++i)if(!strcmp(gRootWindows[i].name,"Data")) {
    *bytes=gRootWindows[i].size;return 1;
  }
  return 0;
}

bool PongUfsBlock::init(OSDictionary *properties, const RootDiskWindow &selected) {
  if (!selected.name || !selected.product || !selected.signature || !selected.size ||
      (selected.baseByte & 4095) || (selected.size & 511) ||
      !IOBlockStorageDevice::init(properties)) return false;
  window = selected;
  slot = !strcmp(selected.name, "OS") ? 0 : !strcmp(selected.name, "SystemOS") ? 1 : 2;
  return true;
}
bool PongUfsBlock::start(IOService *provider) {
  bounce = static_cast<uint8_t *>(IOMalloc(4096)); mutex = IOLockAlloc();
  if (!bounce || !mutex || !gHost.ready || !window.size || !IOBlockStorageDevice::start(provider)) return false;
  gRootDiagnostic.stage = "first root read";
  if (hostRead4k(0, window.baseByte / 4096, 1, bounce) != kIOReturnSuccess)
    return transportFailure("first root read");
  const bool expected = !memcmp(bounce + window.signatureOffset, window.signature, strlen(window.signature));
  // New restores publish a raw APFS OS container, while older OS inputs use
  // a GPT disk. Both are actual media formats handled by IOStorage/APFS.
  const bool rawApfsRoot = !strcmp(window.name, "OS") && !memcmp(bounce + 32, "NXSB", 4) &&
    OSReadLittleInt32(bounce, 36) == 4096;
  if (!expected && !rawApfsRoot) {
    // Invalid filesystem contents belong to this window, not to the shared
    // UFS controller. Do not invalidate already published OS/SystemOS disks.
    IOLog("PONG_UFS: %s window has no supported filesystem header base=%llx bytes=%llx; media not published\n",
          window.name, window.baseByte, window.size);
    char detail[96];
    snprintf(detail, sizeof(detail), "%s filesystem header invalid", window.name);
    PongProbeRecord(4, "ufs-transport", PongProbeFail, detail, window.baseByte);
    return false;
  }
  gRootDiagnostic.first = kPongUserdataFirst4k;
  gRootDiagnostic.last = kPongUserdataLast4k;
  gRootDiagnostic.windowBytes = window.size;
  const bool writableWindow = gHost.writable && !(window.baseByte & 4095) && !(window.size & 4095);
  IOLog("PONG_UFS: SHNGROOT %s first read complete signature=1 base=%llx bytes=%llx; publish 512-byte %s disk\n",
        window.name, window.baseByte, window.size, writableWindow ? "read-write" : "read-only");
  setProperty("PongReadOnly", !writableWindow);
  setProperty("PongWritable", writableWindow);
  setProperty("PongUfsWindow", true);
  setProperty("PongRootWindow", !strcmp(window.name, "OS"));
  setProperty("PongSystemOSWindow", !strcmp(window.name, "SystemOS"));
  setProperty("PongDataWindow", !strcmp(window.name, "Data"));
  setProperty("Physical Interconnect", "UFS");
  online = true;
  if (!deferPublish(this)) registerService();
  char detail[96];
  snprintf(detail, sizeof(detail), "SHNGROOT %s disk published", window.name);
  PongProbeRecord(4, "ufs-transport", PongProbePass, detail, window.size);
  return true;
}
void PongUfsBlock::free() {
  if (bounce) IOFree(bounce, 4096);
  if (mutex) IOLockFree(mutex);
  IOBlockStorageDevice::free();
}
// Requests complete on transport worker threads, as a hardware driver's would
// from its interrupt context. Completing on the issuing thread, inside
// doAsyncReadWrite, intermittently hung the concurrent APFS container probes
// with every request retired (g14). Off by default (pong_ufs_async=1 turns it on): with it the phone hung in g16.
struct UfsRequest {
  UfsRequest *next;
  PongUfsBlock *device;
  IOMemoryDescriptor *buffer;
  UInt64 block, count;
  IOStorageCompletion completion;
};
// SystemOS and Data are published only after the root volume is mounted, one at a time. In every failed root mount
// (g9, g14, g22) the OS, SystemOS and Data containers ran nx_mount concurrently and all three stopped after the
// checkpoint search with the transport idle. Their consumers (native_pong_ufs_volume_device) already wait 5 s for the
// volume to appear. pong_ufs_defer=0 publishes all windows at once as before.
static PongUfsBlock *gDeferred[2];
static unsigned gDeferredCount;
static bool deferPublish(PongUfsBlock *block) {
  unsigned defer = 1;
  PE_parse_boot_argn("pong_ufs_defer", &defer, sizeof(defer));
  if (defer != 1 || block->getProperty("PongRootWindow") == kOSBooleanTrue || gDeferredCount >= 2) return false;
  block->retain();
  gDeferred[gDeferredCount++] = block;
  return true;
}
static bool ufsClassHasApfs(const char *cn) {
  if (!cn) {
    return false;
  }
  for (unsigned idx = 0; idx < 128u && cn[idx] != '\0'; ++idx) {
    if (cn[idx] == 'A' && cn[idx + 1] == 'P' &&
        cn[idx + 2] == 'F' && cn[idx + 3] == 'S') {
      return true;
    }
  }
  return false;
}
static bool ufsWindowApfsReady(const char *windowKey) {
  if (!windowKey) {
    return false;
  }
  OSDictionary *matching = IOService::serviceMatching("IOMedia");
  OSIterator *iterator = matching ? IOService::getMatchingServices(matching) : nullptr;
  OSSafeReleaseNULL(matching);
  if (!iterator) {
    return false;
  }
  bool ready = false;
  while (OSObject *object = iterator->getNextObject()) {
    IOService *media = OSDynamicCast(IOService, object);
    if (!media || media->getProperty(kIOMediaWholeKey) == kOSBooleanTrue) {
      continue;
    }
    if (!OSDynamicCast(OSString, media->getProperty("UUID")) ||
        !OSDynamicCast(OSString, media->getProperty(kIOBSDNameKey))) {
      continue;
    }
    bool sawApfs = false;
    bool matchedWindow = false;
    unsigned depth = 0;
    for (IOService *provider = media; provider && depth < 64;
         provider = provider->getProvider(), ++depth) {
      const OSMetaClass *mc = provider->getMetaClass();
      const char *cn = mc ? mc->getClassName() : nullptr;
      if (ufsClassHasApfs(cn)) {
        sawApfs = true;
      }
      PongUfsBlock *block = OSDynamicCast(PongUfsBlock, provider);
      if (block) {
        matchedWindow = (block->getProperty(windowKey) == kOSBooleanTrue);
        break;
      }
    }
    if (sawApfs && matchedWindow) {
      ready = true;
      break;
    }
  }
  iterator->release();
  return ready;
}
static void publishDeferred(void *, wait_result_t) {
  unsigned waited = 0;
  for (; waited < 1200 && !__atomic_load_n(&rootvnode, __ATOMIC_ACQUIRE); ++waited) {
    IOSleep(100);
  }
  IOLog("PONG_UFS: root %s after %u ms; publishing %u deferred windows\n",
        __atomic_load_n(&rootvnode, __ATOMIC_ACQUIRE) ? "mounted" : "still missing", waited * 100, gDeferredCount);
  uint32_t fixedSettleMs = 0;
  (void)PE_parse_boot_argn("pong_ufs_settle_ms", &fixedSettleMs, sizeof(fixedSettleMs));
  if (fixedSettleMs > 5000u) {
    fixedSettleMs = 5000u;
  }
  const char *prevWindowKey = nullptr;
  for (unsigned i = 0; i < gDeferredCount; ++i) {
    const bool isSystemOS = (gDeferred[i]->getProperty("PongSystemOSWindow") == kOSBooleanTrue);
    const char *curName = isSystemOS ? "SystemOS" : "Data";
    if (i) {
      if (fixedSettleMs != 0u) {
        IOSleep(fixedSettleMs);
      } else {
        unsigned settleMs = 0;
        bool prevReady = false;
        while (settleMs < 1500u) {
          if (ufsWindowApfsReady(prevWindowKey)) {
            prevReady = true;
            IOSleep(60);
            settleMs += 60u;
            break;
          }
          IOSleep(20);
          settleMs += 20u;
        }
        IOLog("PONG_UFS: prior deferred window %s after %u ms before %s\n",
              prevReady ? "APFS-ready" : "cap-reached", settleMs, curName);
      }
    }
    prevWindowKey = isSystemOS ? "PongSystemOSWindow" : "PongDataWindow";
    IOLog("PONG_UFS: publish deferred %s window\n", curName);
    gDeferred[i]->registerService();
    gDeferred[i]->release();
    gDeferred[i] = nullptr;
  }
  thread_terminate(current_thread());
  thread_block(THREAD_CONTINUE_NULL);
}
static IOLock *gQueueLock;
static UfsRequest *gQueueHead, *gQueueTail;
static constexpr unsigned kUfsWorkers = 4;
static void ufsWorker(void *, wait_result_t) {
  for (;;) {
    IOLockLock(gQueueLock);
    while (!gQueueHead) IOLockSleep(gQueueLock, &gQueueHead, THREAD_UNINT);
    UfsRequest *request = gQueueHead;
    gQueueHead = request->next;
    if (!gQueueHead) gQueueTail = nullptr;
    IOLockUnlock(gQueueLock);
    request->device->completeTransfer(request->buffer, request->block, request->count, request->completion);
    request->buffer->release();
    request->device->release();
    IOFreeType(request, UfsRequest);
  }
}
static void ufsQueueStart() {
  unsigned async = 0;   // pong_ufs_async=1 opts in: it hung the phone in g16 and every round since turned it off
  PE_parse_boot_argn("pong_ufs_async", &async, sizeof(async));
  if (async != 1 || !(gQueueLock = IOLockAlloc())) return;
  unsigned started = 0;
  for (unsigned i = 0; i < kUfsWorkers; ++i) {
    thread_t worker = THREAD_NULL;
    if (kernel_thread_start(ufsWorker, nullptr, &worker) != KERN_SUCCESS) break;
    thread_deallocate(worker);
    ++started;
  }
  if (!started) { IOLockFree(gQueueLock); gQueueLock = nullptr; }
  IOLog("PONG_UFS: %u transport workers complete requests off the issuing thread\n", started);
}
static bool ufsQueue(PongUfsBlock *device, IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                     const IOStorageCompletion &completion) {
  if (!gQueueLock) return false;
  UfsRequest *request = IOMallocType(UfsRequest);
  if (!request) return false;
  device->retain();
  buffer->retain();
  *request = {nullptr, device, buffer, block, count, completion};
  IOLockLock(gQueueLock);
  if (gQueueTail) gQueueTail->next = request; else gQueueHead = request;
  gQueueTail = request;
  IOLockWakeup(gQueueLock, &gQueueHead, true);
  IOLockUnlock(gQueueLock);
  return true;
}

IOReturn PongUfsBlock::doAsyncReadWrite(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                                      IOStorageAttributes *, IOStorageCompletion *completion) {
  const uint64_t rootBlocks = window.size / kRootLogicalBlock;
  const bool write = buffer && buffer->getDirection() == kIODirectionOut;
  if (!buffer || !completion || !completion->action || !count || block >= rootBlocks ||
      count > rootBlocks - block || count > UINT64_MAX / kRootLogicalBlock ||
      buffer->getLength() < count * kRootLogicalBlock ||
      (buffer->getDirection() != kIODirectionIn && !write))
    return kIOReturnBadArgument;
  if (write && (!gHost.writable || (window.baseByte & 4095) || (window.size & 4095)))
    return kIOReturnNotWritable;
  if (!online || !gHost.ready) return kIOReturnNotReady;
  if (ufsQueue(this, buffer, block, count, *completion)) return kIOReturnSuccess;
  completeTransfer(buffer, block, count, *completion);
  return kIOReturnSuccess;
}
// Does one validated request and calls its completion. Runs on a transport
// worker (never the issuing thread) unless the queue is unavailable.
void PongUfsBlock::completeTransfer(IOMemoryDescriptor *buffer, UInt64 block, UInt64 count,
                                    IOStorageCompletion completion) {
  const bool write = buffer->getDirection() == kIODirectionOut;
  uint64_t done = 0, bytes = count * kRootLogicalBlock;
  IOReturn result = kIOReturnSuccess;
  const uint64_t queued = mach_absolute_time();
  __atomic_store_n(&gIoStat[slot].since, queued, __ATOMIC_RELAXED);
  bool poisonedAbort = false;
  IOLockLock(mutex);
  while (done < bytes) {
    const uint64_t absolute = window.baseByte + block * kRootLogicalBlock + done;
    const uint32_t inside = static_cast<uint32_t>(absolute & 4095);
    uint64_t wanted = bytes - done;
    if (wanted > kDataMax - inside) {
      wanted = kDataMax - inside;
    }
    uint32_t physicalBlocks = static_cast<uint32_t>((inside + wanted + 4095) / 4096);
    uint64_t available = uint64_t(physicalBlocks) * 4096 - inside;
    uint64_t take = wanted < available ? wanted : available;
    if (write) {
      uint64_t writeStart = absolute & ~UINT64_C(4095);
      uint64_t writeEnd = writeStart + uint64_t(physicalBlocks) * 4096;
      uint64_t windowEnd = window.baseByte + window.size;
      if (writeStart < window.baseByte || writeEnd < writeStart || writeEnd > windowEnd) {
        result = kIOReturnNotWritable;
        break;
      }
    }
    constexpr unsigned kMaxBlockAttempts = 3u;
    IOLockLock(gHost.lock);
    if (!gHost.ready || gHost.poisoned) {
      result = kIOReturnNotReady;
      poisonedAbort = gHost.poisoned;
    } else {
      // Prepared storage descriptors can copy directly to/from the shared
      // payload. Keep ownership until the copy and any RMW write complete.
      // Full physical-block writes need no read of the old contents.
      if (!write || inside || take != uint64_t(physicalBlocks) * 4096) {
        for (unsigned attempt = 0u; attempt < kMaxBlockAttempts; ++attempt) {
          result = hostRead4kLocked(0, absolute / 4096, physicalBlocks);
          if (!ufsShouldRetryScsiBlock(result == kIOReturnSuccess, gHost.poisoned, attempt, kMaxBlockAttempts)) {
            break;
          }
        }
      }
      if (result == kIOReturnSuccess && write && !hostIdle()) {
        result = kIOReturnNotReady;
      }
      if (result == kIOReturnSuccess) {
        uint8_t *data = gHost.virt + kDataOffset + inside;
        uint64_t copied = write ? buffer->readBytes(done, data, take) : buffer->writeBytes(done, data, take);
        if (copied != take) {
          result = kIOReturnUnderrun;
        } else if (write) {
          for (unsigned attempt = 0u; attempt < kMaxBlockAttempts; ++attempt) {
            result = hostWrite4kLocked(0, absolute / 4096, physicalBlocks);
            if (!ufsShouldRetryScsiBlock(result == kIOReturnSuccess, gHost.poisoned, attempt, kMaxBlockAttempts)) {
              break;
            }
          }
        }
      }
      poisonedAbort = gHost.poisoned;
    }
    IOLockUnlock(gHost.lock);
    if (result != kIOReturnSuccess) {
      break;
    }
    done += take;
  }
  IOLockUnlock(mutex);
  {
    UfsIoStat &st = gIoStat[slot];
    const uint64_t took = mach_absolute_time() - queued;
    __atomic_store_n(&st.since, 0, __ATOMIC_RELAXED);
    __atomic_fetch_add(&st.count, 1, __ATOMIC_RELAXED);
    __atomic_fetch_add(&st.bytes, done, __ATOMIC_RELAXED);
    if (took > st.longest) {
      st.longest = took;
    }
  }
  if (ufsShouldDisableTransport(result == kIOReturnSuccess,
                                result == kIOReturnNotWritable,
                                result == kIOReturnUnderrun,
                                poisonedAbort)) {
    transportFailure(write ? "block write failed" : "block read failed");
  }
  completion.action(completion.target, completion.parameter, result, done);
}
extern "C" bool pong_ufs_transport_start(IOService *provider) {
  if (gTransportAttempted) {
    IOLog("PONG_UFS: transport attempt already completed; skip duplicate match\n");
    return false;
  }
  gTransportAttempted = true;
  // A built-in transport has no separate kext dependency record. Explicitly
  // start the genuine family and its personalities before using its classes.
  OSReturn loaded = OSKextLoadKextWithIdentifier("com.apple.iokit.IOStorageFamily");
  if (loaded != kOSReturnSuccess) {
    gRootDiagnostic.result = static_cast<uint32_t>(loaded);
    return transportFailure("IOStorageFamily load/start failed");
  }
  loaded = OSKextLoadKextWithIdentifier("com.apple.filesystems.apfs");
  if (loaded != kOSReturnSuccess) {
    gRootDiagnostic.result = static_cast<uint32_t>(loaded);
    return transportFailure("APFS load/start failed");
  }
  // Original prelinked storage metadata must be initialized before allocation.
  OSSharedPtr<const OSSymbol> name(OSSymbol::withCStringNoCopy("IOBlockStorageDevice"), OSNoRetain);
  const OSMetaClass *meta = name ? OSMetaClass::getMetaClassWithName(name.get()) : nullptr;
  if (meta != &IOBlockStorageDevice::gMetaClass)
    return transportFailure("original storage metaclass not registered");
  if (meta->getClassSize() != sizeof(IOBlockStorageDevice) || meta->getSuperClass() != &IOService::gMetaClass)
    return transportFailure("original storage class/parent ABI mismatch");
  if (!hostBringUp()) return false;
  RootLayout layout;
  const char *why = nullptr;
  // zizhan keeps Android's f2fs /data: the SHNGROOT image is one contiguous pinned file
  // and this boot-arg gives its first 4 KiB block relative to the partition start.
  uint64_t manifest4k = 0;
  if (!PE_parse_boot_argn("pong_shngroot_4k", &manifest4k, sizeof(manifest4k))) manifest4k = 0;
  IOLog("PONG_UFS: SHNGROOT manifest at userdata+%llu (4 KiB blocks)\n", manifest4k);
  if (!findRootLayout(&layout, &why, manifest4k)) return transportFailure(why);
  {
    thread_t monitor = THREAD_NULL;
    if (kernel_thread_start(ufsIoMonitor, nullptr, &monitor) == KERN_SUCCESS) thread_deallocate(monitor);
  }
  ufsQueueStart();
  if (layout.userdataFirst != kPongUserdataFirst4k || layout.userdataLast != kPongUserdataLast4k ||
      layout.userdataLast >= gHost.blocks)
    return transportFailure("Pong userdata geometry changed");
  if (layout.manifestStatus) return transportFailure("invalid SHNGROOT manifest/hash/bounds");
  klogInit(layout, manifest4k);
  static const struct { const char *name, *product, *signature; unsigned offset; } wanted[] = {
    {"OS", "Pong OS root", "EFI PART", 512},
    {"SystemOS", "Pong SystemOS", "NXSB", 32},
#if XNU_PONG_UFS_DATA
    {"Data", "Pong persistent Data", "EFI PART", 512},
#endif
  };
  gRootWindowCount = 0;
  for (const auto &item : wanted) {
    bool found = false;
    for (uint32_t index = 0; index < layout.windows; ++index) {
      if (strcmp(layout.window[index].name, item.name)) continue;
      if (gRootWindowCount >= 3) return transportFailure("too many SHNGROOT disks");
      gRootWindows[gRootWindowCount++] = {item.name, item.product, item.signature, item.offset,
        layout.userdataFirst * 4096ULL + layout.window[index].offset, layout.window[index].size};
      found = true;
      break;
    }
    if (!found) return transportFailure("required SHNGROOT window missing");
  }
  bool rootPublished = false;
  for (unsigned index = 0; index < gRootWindowCount; ++index) {
    OSSharedPtr<PongUfsBlock> block(new PongUfsBlock, OSNoRetain);
    if (!block || !block->init(nullptr, gRootWindows[index]) || !block->attach(provider))
      return transportFailure("block allocation/attachment");
    if (!block->start(provider)) {
      block->detach(provider);
      // Actual I/O/controller failures still stop further DMA. A rejected
      // filesystem header leaves the transport usable for the other windows.
      if (!gHost.ready) return false;
      continue;
    }
    if (!strcmp(gRootWindows[index].name, "OS")) rootPublished = true;
  }
  if (gDeferredCount) {
    thread_t publisher = THREAD_NULL;
    if (kernel_thread_start(publishDeferred, nullptr, &publisher) == KERN_SUCCESS) {
      thread_deallocate(publisher);
    } else {
      for (unsigned i = 0; i < gDeferredCount; ++i) { gDeferred[i]->registerService(); gDeferred[i]->release(); }
      gDeferredCount = 0;
    }
  }
  return rootPublished;
}

/* MODEM-01: byte-addressed read-only access to the firmware LUNs (4 = modem_a/b, 5 = modemst/fsg), for
 * PongPower/ZizhanModemProbe.h. Same lock and DMA payload as the root queue; there is no write path for these LUNs
 * (RootCommands.h allows only READ(10) there). A LUN's first command after reset may report a unit attention, so each
 * chunk is tried up to three times. */
extern "C" int pong_ufs_read_lun(uint8_t lun, uint64_t byte, void *dst, uint32_t length) {
  if ((lun != 4 && lun != 5) || !dst || !gHost.lock) return -1;
  uint8_t *out = static_cast<uint8_t *>(dst);
  int rc = 0;
  IOLockLock(gHost.lock);
  while (length && !rc) {
    const uint64_t lba = byte / 4096;
    const uint32_t within = uint32_t(byte % 4096), maxBlocks = kDataMax / 4096;
    uint32_t blocks = uint32_t((uint64_t(within) + length + 4095) / 4096);
    if (blocks > maxBlocks) blocks = maxBlocks;
    IOReturn status = kIOReturnError;
    for (unsigned attempt = 0; attempt < 3 && status != kIOReturnSuccess; ++attempt) status = hostRead4kLocked(lun, lba, blocks);
    if (status != kIOReturnSuccess) { rc = -2; break; }
    const uint32_t avail = blocks * 4096 - within, n = length < avail ? length : avail;
    memcpy(out, gHost.virt + kDataOffset + within, n);
    out += n; byte += n; length -= n;
  }
  IOLockUnlock(gHost.lock);
  return rc;
}
extern "C" bool pong_ufs_ready(void) { return __atomic_load_n(&gWifiUfsReady,__ATOMIC_ACQUIRE)!=0; }
