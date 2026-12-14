// SPDX-License-Identifier: BSD-2-Clause-Patent
// Pure UFS block error recovery & panic klog in-flight slot-0 drain policy (UFS-01).
// Preserves strict poisoning/DMA quarantine on UFSHCI timeout, fatal IRQ, busy doorbell
// or UPIU protocol corruption while keeping gHost.ready alive across non-fatal software
// underruns and transient SCSI CHECK CONDITION / UNIT ATTENTION statuses.
#ifndef PONG_UFS_RECOVERY_POLICY_H
#define PONG_UFS_RECOVERY_POLICY_H

#include <stdint.h>

static inline bool ufsShouldRetryScsiBlock(bool io_ok,
                                           bool host_poisoned,
                                           unsigned attempt,
                                           unsigned max_attempts)
{
  if (io_ok || host_poisoned) {
    return false;
  }
  return (attempt + 1u) < max_attempts;
}

static inline bool ufsShouldDisableTransport(bool request_ok,
                                             bool not_writable,
                                             bool underrun,
                                             bool host_poisoned)
{
  if (request_ok || not_writable || underrun) {
    return false;
  }
  return host_poisoned;
}

template <class Port>
static inline bool ufsDrainInFlightForPanic(Port &port, uint32_t fatalMask, uint32_t maxPolls)
{
  if ((port.interrupt() & fatalMask) != 0u) {
    return false;
  }
  if ((port.doorbell() & 1u) == 0u) {
    return true;
  }
  for (uint32_t i = 0u; i < maxPolls; ++i) {
    if ((port.interrupt() & fatalMask) != 0u) {
      return false;
    }
    if ((port.doorbell() & 1u) == 0u) {
      port.ackCompletion();
      return true;
    }
    port.delay();
  }
  if ((port.interrupt() & fatalMask) != 0u) {
    return false;
  }
  if ((port.doorbell() & 1u) == 0u) {
    port.ackCompletion();
    return true;
  }
  return false;
}

/* Validate pong_klog_4k relative to userdata without uint64 wraparound or double-adding manifest4k
 * (SHNGROOT imageBytes is already an end offset relative to userdata start). */
static inline const char *ufsValidateKlogRange(uint64_t userdataFirst,
                                               uint64_t userdataLast,
                                               uint64_t manifest4k,
                                               uint64_t imageBytes,
                                               uint64_t klog4k,
                                               uint64_t klogData4k,
                                               uint64_t *outLba)
{
  if (outLba) {
    *outLba = 0;
  }
  if (!klog4k || userdataLast < userdataFirst) {
    return "outside userdata";
  }
  const uint64_t userdataBlocks = (userdataLast - userdataFirst) + 1ULL;
  if (klogData4k == ~0ULL) {
    return "outside userdata";
  }
  const uint64_t needBlocks = 1ULL + klogData4k;
  if (klog4k > userdataBlocks || needBlocks > userdataBlocks - klog4k) {
    return "outside userdata";
  }
  const uint64_t rootEnd4k = (imageBytes / 4096ULL) + ((imageBytes & 4095ULL) ? 1ULL : 0ULL);
  if (klog4k < rootEnd4k && (klog4k + needBlocks) > manifest4k) {
    return "overlaps the root image";
  }
  if (outLba) {
    *outLba = userdataFirst + klog4k;
  }
  return nullptr;
}

#endif // PONG_UFS_RECOVERY_POLICY_H
