// SPDX-License-Identifier: BSD-2-Clause-Patent
// Host ASan/UBSan regression suite for UFS-01 (UfsRecoveryPolicy.h + TransferPoll.h)
// and WIFI-03 second half (tools/zizhan/phone/pinalloc.c parsing & extent validation).
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include "TransferPoll.h"
#include "UfsRecoveryPolicy.h"

#define PINALLOC_HOST_TEST 1
#include "../phone/pinalloc.c"

namespace {

struct FakePanicPort {
  uint32_t db = 1u;
  uint32_t irq = 0u;
  uint32_t clear_after = 0u;
  uint32_t polls = 0u;
  uint32_t acked = 0u;

  uint32_t doorbell() { return db; }
  uint32_t interrupt() { return irq; }
  void ackCompletion() { acked++; }
  void delay() {
    polls++;
    if (clear_after && polls >= clear_after) {
      db = 0u;
    }
  }
};

void testUfs01RecoveryAndPanicDrain() {
  // 1. Transient SCSI CHECK CONDITION / UNIT ATTENTION (!host_poisoned) retries up to 3 total attempts
  assert(ufsShouldRetryScsiBlock(false, false, 0u, 3u) == true);
  assert(ufsShouldRetryScsiBlock(false, false, 1u, 3u) == true);
  assert(ufsShouldRetryScsiBlock(false, false, 2u, 3u) == false);
  // Poisoned controller never retries
  assert(ufsShouldRetryScsiBlock(false, true, 0u, 3u) == false);
  assert(ufsShouldRetryScsiBlock(true, false, 0u, 3u) == false);

  // 2. Non-fatal kIOReturnUnderrun, kIOReturnNotWritable, and non-poisoned SCSI errors keep gHost.ready alive
  assert(ufsShouldDisableTransport(true, false, false, false) == false);
  assert(ufsShouldDisableTransport(false, true, false, false) == false);
  assert(ufsShouldDisableTransport(false, false, true, false) == false);
  assert(ufsShouldDisableTransport(false, false, false, false) == false);
  // Real hardware timeout / fatal IRQ / protocol error (host_poisoned == true) disables transport
  assert(ufsShouldDisableTransport(false, false, false, true) == true);

  // 3. Panic klog flush drains an in-flight slot-0 transfer cleanly instead of self-poisoning
  FakePanicPort idlePort{0u, 0u, 0u, 0u, 0u};
  assert(ufsDrainInFlightForPanic(idlePort, kUfsFatalStatus, 100u) == true);
  assert(idlePort.acked == 0u);

  FakePanicPort activePort{1u, 0u, 12u, 0u, 0u};
  assert(ufsDrainInFlightForPanic(activePort, kUfsFatalStatus, 100u) == true);
  assert(activePort.polls == 12u && activePort.acked == 1u);

  // Hung controller or fatal UFSHCI status returns false (quarantines safely)
  FakePanicPort hungPort{1u, 0u, 500u, 0u, 0u};
  assert(ufsDrainInFlightForPanic(hungPort, kUfsFatalStatus, 32u) == false);
  assert(hungPort.acked == 0u);

  // Phase 61: klogInit 64 GiB boundary & uint64 overflow validation
  const uint64_t udFirst = 1000000ULL;
  const uint64_t udBlocks = 121198075ULL;
  const uint64_t udLast = udFirst + udBlocks - 1ULL;
  const uint64_t manifest4k = 87919104ULL;
  const uint64_t rootImageBytes = (manifest4k + 16777216ULL) * 4096ULL; // 64 GiB image end relative to userdata
  const uint64_t klogData4k = 1024ULL;
  uint64_t lba = 0;

  // klog right after 64 GiB root image MUST pass (previously rejected due to double-adding manifest4k)
  assert(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, manifest4k + 16777216ULL, klogData4k, &lba) == nullptr);
  assert(lba == udFirst + manifest4k + 16777216ULL);
  // klog right before manifest4k MUST pass
  assert(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, manifest4k - 1025ULL, klogData4k, &lba) == nullptr);
  assert(lba == udFirst + manifest4k - 1025ULL);
  // klog overlapping tail or head of root image MUST fail with "overlaps the root image"
  assert(strcmp(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, manifest4k + 16777215ULL, klogData4k, &lba), "overlaps the root image") == 0);
  assert(strcmp(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, manifest4k - 1024ULL, klogData4k, &lba), "overlaps the root image") == 0);
  // uint64 wraparound around userdataFirst + klog4k MUST fail with "outside userdata"
  assert(strcmp(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, (~0ULL - udFirst) + 1ULL, klogData4k, &lba), "outside userdata") == 0);
  assert(strcmp(ufsValidateKlogRange(udFirst, udLast, manifest4k, rootImageBytes, udBlocks - 1024ULL, klogData4k, &lba), "outside userdata") == 0);
}

void testPinallocValidation() {
  assert(pinalloc_eq("--allow-fragmented", "--allow-fragmented") == 1);
  assert(pinalloc_eq("create", "map") == 0);
  u64 sz = 0;
  assert(pinalloc_parse_bytes(nullptr, &sz) != 0);
  assert(pinalloc_parse_bytes("", &sz) != 0);
  assert(pinalloc_parse_bytes("0", &sz) != 0);
  assert(pinalloc_parse_bytes("4095", &sz) != 0);
  assert(pinalloc_parse_bytes("8193", &sz) != 0);
  assert(pinalloc_parse_bytes("4096x", &sz) != 0);
  assert(pinalloc_parse_bytes("18446744073709551616", &sz) != 0); // u64 overflow
  assert(pinalloc_parse_bytes("9223372036854775808", &sz) != 0);  // > INT64_MAX
  assert(pinalloc_parse_bytes("4096", &sz) == 0 && sz == 4096UL);
  assert(pinalloc_parse_bytes("68719476736", &sz) == 0 && sz == (64UL << 30));

  // Valid single contiguous run (including f2fs UNWRITTEN 0x800 + FBE ENCRYPTED 0x80 + LAST 0x1)
  pinalloc_extent_scan sc = {0UL, 0UL, 0, 0};
  fiemap_extent e0 = {0UL, 0x12000000UL, 0x200000UL, 0UL, 0UL, 0x880u, 0u, 0u, 0u};
  fiemap_extent e1 = {0x200000UL, 0x12200000UL, 0x200000UL, 0UL, 0UL, 0x881u, 0u, 0u, 0u};
  assert(pinalloc_scan_extent(&sc, &e0) == 0);
  assert(pinalloc_scan_extent(&sc, &e1) == 0);
  assert(pinalloc_finish_scan(&sc, 1u, 0x400000UL, 0x400000UL, 1) == 0);

  // Fragmented two-extent file: rejected for root/klog (require_contiguous=1), accepted for --allow-fragmented spacer
  pinalloc_extent_scan frag = {0UL, 0UL, 0, 0};
  fiemap_extent f1 = {0x200000UL, 0x25000000UL, 0x200000UL, 0UL, 0UL, 0x801u, 0u, 0u, 0u};
  assert(pinalloc_scan_extent(&frag, &e0) == 0);
  assert(pinalloc_scan_extent(&frag, &f1) == 0);
  assert(pinalloc_finish_scan(&frag, 1u, 0x400000UL, 0x400000UL, 1) == -2);
  assert(pinalloc_finish_scan(&frag, 1u, 0x400000UL, 0x400000UL, 0) == 0);

  // Bad flags (DELALLOC / ENCODED / INLINE) and pin==0 rejected
  pinalloc_extent_scan bad = {0UL, 0UL, 0, 0};
  fiemap_extent enc = {0UL, 0x12000000UL, 0x400000UL, 0UL, 0UL, FIEMAP_EXTENT_ENCODED | 1u, 0u, 0u, 0u};
  assert(pinalloc_scan_extent(&bad, &enc) != 0);
  assert(pinalloc_finish_scan(&sc, 0u, 0x400000UL, 0x400000UL, 1) != 0);

  // Linux F2FS pin state detection (F2FS_IOC_GET_PIN_FILE + FS_IOC_GETFLAGS FS_NOCOW_FL)
  assert(FS_IOC_GETFLAGS == 0x80086601UL);
  assert(FS_NOCOW_FL == 0x00800000UL);
  // Healthy pinned F2FS file: F2FS_IOC_GET_PIN_FILE returns 0 with gc_failures==0, FS_NOCOW_FL set -> pin=1
  assert(pinalloc_resolve_pin_state(0, 0u, 0, FS_NOCOW_FL) == 1u);
  assert(pinalloc_resolve_pin_state(0, 0u, 0, FS_NOCOW_FL | 0x800UL) == 1u);
  // Pinned F2FS file with GC failure count > 0 -> pin=1
  assert(pinalloc_resolve_pin_state(0, 3u, 0, FS_NOCOW_FL) == 1u);
  assert(pinalloc_resolve_pin_state(0, 2u, -25, 0UL) == 1u);
  // Unpinned F2FS file: gc_failures==0 and FS_NOCOW_FL clear -> pin=0
  assert(pinalloc_resolve_pin_state(0, 0u, 0, 0UL) == 0u);
  assert(pinalloc_resolve_pin_state(0, 0u, 0, 0x800UL) == 0u);
  // Non-F2FS filesystem (F2FS_IOC_GET_PIN_FILE returns -ENOTTY / -EOPNOTSUPP) -> always pin=0
  assert(pinalloc_resolve_pin_state(-25, 0u, 0, FS_NOCOW_FL) == 0u);
  assert(pinalloc_resolve_pin_state(-95, 5u, 0, FS_NOCOW_FL) == 0u);
  // GETFLAGS failure with zero gc_failures cannot prove FI_PIN_FILE -> pin=0
  assert(pinalloc_resolve_pin_state(0, 0u, -25, FS_NOCOW_FL) == 0u);
}

} // namespace

int main() {
  testUfs01RecoveryAndPanicDrain();
  testPinallocValidation();
  puts("PASS ufs-recovery");
  return 0;
}
