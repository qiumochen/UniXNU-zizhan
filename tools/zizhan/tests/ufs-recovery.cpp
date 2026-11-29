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

  FakePanicPort fatalPort{1u, kUfsFatalStatus, 2u, 0u, 0u};
  assert(ufsDrainInFlightForPanic(fatalPort, kUfsFatalStatus, 100u) == false);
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
}

} // namespace

int main() {
  testUfs01RecoveryAndPanicDrain();
  testPinallocValidation();
  puts("PASS ufs-recovery");
  return 0;
}
