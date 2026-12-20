// SPDX-License-Identifier: BSD-2-Clause-Patent
// Shared production command path. Included inside the root transport namespace.
// The host harness replaces only MMIO, DMA synchronization, clock and lock primitives.
struct HardwareTransferPort {
  uint64_t deadline;
  uint32_t doorbell () { return read32 (gHost.hc, 0x58); }
  uint32_t interrupt () { return read32 (gHost.hc, 0x20); }
  uint32_t completedOcs () {
    cacheInvalidate (gHost.virt, 64);
    return *reinterpret_cast<volatile uint32_t *> (gHost.virt + 8) & 0xff;
  }
  bool expired () { return mach_absolute_time () >= deadline; }
  void delay () { IODelay (2); }
};

static void putBe32 (uint8_t *at, uint32_t value)
{
  at[0] = static_cast<uint8_t> (value >> 24);
  at[1] = static_cast<uint8_t> (value >> 16);
  at[2] = static_cast<uint8_t> (value >> 8);
  at[3] = static_cast<uint8_t> (value);
}

static uint32_t loadBe32 (const uint8_t *at)
{
  return (uint32_t (at[0]) << 24) | (uint32_t (at[1]) << 16) | (uint32_t (at[2]) << 8) | at[3];
}

static uint32_t ufsClampMaxTransferBytes (uint32_t kib)
{
  if (kib == 0U) {
    return kDataLegacyMax;
  }
  if (kib < 4U) {
    return 4096U;
  }
  if (kib >= (kDataMax / 1024U)) {
    return kDataMax;
  }
  return (kib & ~3U) * 1024U;
}

#if defined(ZIZHAN_UFS_HOST_TEST)
static int32_t gTestUfsMaxKib = -1;
static void ufsSetTestMaxKib (int32_t kib) { gTestUfsMaxKib = kib; }
static uint32_t ufsMaxTransferBytes (void)
{
  if (gTestUfsMaxKib < 0) {
    return kDataMax;
  }
  return ufsClampMaxTransferBytes (static_cast<uint32_t> (gTestUfsMaxKib));
}
#else
static uint32_t gUfsMaxTransferBytes = 0U;
static uint32_t ufsMaxTransferBytes (void)
{
  uint32_t cached = __atomic_load_n (&gUfsMaxTransferBytes, __ATOMIC_ACQUIRE);
  if (cached != 0U) {
    return cached;
  }
  uint32_t resolved = kDataMax;
  uint32_t kib = 0U;
  if (PE_parse_boot_argn ("zizhan_ufs_max_kib", &kib, sizeof (kib))) {
    resolved = ufsClampMaxTransferBytes (kib);
    IOLog ("PONG_UFS: zizhan_ufs_max_kib=%u -> max transfer %u KiB (%u PRDT)\n",
           kib, resolved >> 10, resolved > kPrdtSegmentMax ? 2U : 1U);
  }
  __atomic_store_n (&gUfsMaxTransferBytes, resolved, __ATOMIC_RELEASE);
  return resolved;
}
#endif

static bool ufsBuildPrdt (uint64_t dmaBasePhys, uint32_t subOffset, uint32_t dataBytes,
                          uint32_t maxTransferBytes, uint32_t hcCap,
                          uint32_t *prdOut, uint32_t *prdtCountOut)
{
  if (!prdOut || !prdtCountOut) {
    return false;
  }
  *prdtCountOut = 0U;
  for (unsigned i = 0; i < (kPrdtMaxEntries * kPrdtEntryBytes) / 4U; ++i) {
    prdOut[i] = 0U;
  }
  if (!dmaBasePhys || (dmaBasePhys & 4095ULL) != 0ULL || dmaBasePhys > UINT64_MAX - kDmaBytes) {
    return false;
  }
  if ((subOffset & 4095U) != 0U || subOffset > kDataMax) {
    return false;
  }
  if ((dataBytes & 3U) != 0U || dataBytes > kDataMax - subOffset || dataBytes > maxTransferBytes) {
    return false;
  }
  if (!(hcCap & 0x01000000U) &&
      dmaBasePhys + kDataOffset + uint64_t (subOffset) + uint64_t (dataBytes) > 0x100000000ULL) {
    return false;
  }
  if (dataBytes == 0U) {
    return true;
  }
  const uint64_t startPhys = dmaBasePhys + kDataOffset + uint64_t (subOffset);
  if ((startPhys & 4095ULL) != 0ULL || startPhys + uint64_t (dataBytes) > dmaBasePhys + kDmaBytes) {
    return false;
  }
  const uint32_t seg0 = dataBytes > kPrdtSegmentMax ? kPrdtSegmentMax : dataBytes;
  if (seg0 < 4U || (seg0 & 3U) != 0U || seg0 > kPrdtSegmentMax) {
    return false;
  }
  prdOut[0] = static_cast<uint32_t> (startPhys);
  prdOut[1] = static_cast<uint32_t> (startPhys >> 32);
  prdOut[2] = 0U;
  prdOut[3] = seg0 - 1U;
  if (dataBytes <= kPrdtSegmentMax) {
    *prdtCountOut = 1U;
    return true;
  }
  const uint32_t seg1 = dataBytes - kPrdtSegmentMax;
  const uint64_t phys1 = startPhys + kPrdtSegmentMax;
  if ((phys1 & 4095ULL) != 0ULL || seg1 < 4U || (seg1 & 3U) != 0U || seg1 > kPrdtSegmentMax ||
      phys1 + uint64_t (seg1) > dmaBasePhys + kDmaBytes) {
    return false;
  }
  prdOut[4] = static_cast<uint32_t> (phys1);
  prdOut[5] = static_cast<uint32_t> (phys1 >> 32);
  prdOut[6] = 0U;
  prdOut[7] = seg1 - 1U;
  *prdtCountOut = 2U;
  return true;
}

// Issue the UPIU already placed at gHost.virt + kUcdOffset through request slot 0. `direction` is
// the UTRD data direction (0 none, 1 to device, 2 to host). Returns the overall command status
// (0 = completed) in *ocs. Timeout/fatal status quarantines the allocation.
static IOReturn hostSubmitAt (uint32_t direction, uint32_t subOffset, uint32_t dataBytes,
                              uint32_t timeoutUs, uint32_t *ocs)
{
  if (!ocs) {
    return kIOReturnBadArgument;
  }
  *ocs = 15;
  const uint32_t maxBytes = ufsMaxTransferBytes ();
  if (!timeoutUs || subOffset > kDataMax || dataBytes > kDataMax - subOffset ||
      dataBytes > maxBytes || (subOffset & 4095U) != 0U || (dataBytes & 3U) != 0U ||
      (dataBytes ? (direction != 1 && direction != 2) : (direction != 0 || subOffset != 0U))) {
    return kIOReturnBadArgument;
  }
  if (gHost.poisoned) {
    return kIOReturnNotReady;
  }
  uint32_t prdWords[(kPrdtMaxEntries * kPrdtEntryBytes) / 4U] = {};
  uint32_t prdtCount = 0U;
  if (!ufsBuildPrdt (gHost.phys, subOffset, dataBytes, maxBytes, gRootDiagnostic.cap, prdWords, &prdtCount)) {
    return kIOReturnBadArgument;
  }
  if (read32 (gHost.hc, 0x58) != 0) {
    gHost.poisoned = true;
    gHost.ready = false;
    return recordTransport (kIOReturnBusy, *ocs);
  }
  if (read32 (gHost.hc, 0x20) & kUfsFatalStatus) {
    gHost.poisoned = true;
    gHost.ready = false;
    return recordTransport (kIOReturnIOError, *ocs);
  }
  gRootDiagnostic.command++;
  gRootDiagnostic.type = gHost.virt[kUcdOffset];
  gRootDiagnostic.lun = gHost.virt[kUcdOffset + 2];
  gRootDiagnostic.opcode = gHost.virt[kUcdOffset + (gRootDiagnostic.type == 1 ? 16 : 12)];
  gRootDiagnostic.scsi = 0xffff;
  gRootDiagnostic.response = 0;
  gRootDiagnostic.protocol = 0;
  gRootDiagnostic.residual = 0;
  gRootDiagnostic.sense = 0;
  uint8_t *utrd = gHost.virt;
  uint64_t ucdPhys = gHost.phys + kUcdOffset;
  uint32_t *words = reinterpret_cast<uint32_t *> (utrd);
  for (unsigned index = 0; index < 8; index++) {
    words[index] = 0;
  }
  words[0] = 0x10000000U | (direction << 25);
  words[2] = 0x0fU;
  words[4] = static_cast<uint32_t> (ucdPhys);
  words[5] = static_cast<uint32_t> (ucdPhys >> 32);
  words[6] = (512U >> 2) | ((kRspOffset >> 2) << 16);
  words[7] = prdtCount | ((kPrdtOffset >> 2) << 16);
  if (prdtCount != 0U) {
    uint32_t *prd = reinterpret_cast<uint32_t *> (gHost.virt + kUcdOffset + kPrdtOffset);
    for (unsigned i = 0; i < (kPrdtMaxEntries * kPrdtEntryBytes) / 4U; ++i) {
      prd[i] = prdWords[i];
    }
  }
  // Synchronize only descriptors and the active payload, not the unused gaps
  // between the request list, command table and data area.
  cacheCivac (gHost.virt, 64);
  cacheCivac (gHost.virt + kUcdOffset, kPrdtOffset + kPrdtMaxEntries * kPrdtEntryBytes);
  if (dataBytes) {
    cacheCivac (gHost.virt + kDataOffset + subOffset, dataBytes);
  }
  hostWrite (0x20, 1);  // Acknowledge completion only; preserve error evidence.
  HardwareTransferPort port;
  clock_interval_to_deadline (timeoutUs, kMicrosecondScale, &port.deadline);
  hostWrite (0x58, 1);
  UfsTransferPoll state;
  UfsTransferEnd end = pollUfsTransfer (port, state);
  gRootDiagnostic.polls = state.polls;
  gRootDiagnostic.dbSeen = state.doorbellSeen;
  gRootDiagnostic.isSeen = state.interruptSeen;
  *ocs = state.ocs;
  if (end != UfsTransferEnd::Completed) {
    // No cancel/reset/retry: the controller may still own the buffer, even
    // with DB=0. Keep it allocated and prohibit all subsequent CPU writes.
    gHost.poisoned = true;
    gHost.ready = false;
    return recordTransport (end == UfsTransferEnd::Timeout ? kIOReturnTimeout : kIOReturnIOError, *ocs);
  }
  cacheInvalidate (gHost.virt + kUcdOffset + kRspOffset, 512);
  if (direction == 2 && dataBytes) {
    cacheInvalidate (gHost.virt + kDataOffset + subOffset, dataBytes);
  }
  gRootDiagnostic.response = loadBe32 (gHost.virt + kUcdOffset + kRspOffset);
  if (*ocs != 0) {
    return recordTransport (kIOReturnIOError, *ocs);
  }
  // Keep command status current without a full UFS/SMMU MMIO snapshot on
  // every successful transfer. Failure paths still capture the registers.
  gRootDiagnostic.result = static_cast<uint32_t> (kIOReturnSuccess);
  gRootDiagnostic.ocs = *ocs;
  return kIOReturnSuccess;
}

static IOReturn hostSubmit (uint32_t direction, uint32_t dataBytes, uint32_t timeoutUs, uint32_t *ocs)
{
  return hostSubmitAt (direction, 0U, dataBytes, timeoutUs, ocs);
}

static bool hostIdle (void)
{
  if (gHost.poisoned) return false;
  // Check before touching the command/response area, not just before ringing.
  if (read32 (gHost.hc, 0x58) != 0) {
    gHost.poisoned = true;
    gHost.ready = false;
    recordTransport (kIOReturnBusy, 15);
    return false;
  }
  if (read32 (gHost.hc, 0x20) & kUfsFatalStatus) {
    gHost.poisoned = true;
    gHost.ready = false;
    recordTransport (kIOReturnIOError, 15);
    return false;
  }
  return true;
}

static bool hostClearUcd (void)
{
  if (!hostIdle ()) {
    return false;
  }
  uint32_t *words = reinterpret_cast<uint32_t *> (gHost.virt + kUcdOffset);
  for (unsigned index = 0; index < (kPrdtOffset + kPrdtMaxEntries * kPrdtEntryBytes) / 4; index++) {
    words[index] = 0;
  }
  return true;
}

static IOReturn hostProtocolError (uint32_t reason)
{
  gRootDiagnostic.protocol = reason;
  gHost.ready = false;
  gHost.poisoned = true;
  return recordTransport (kIOReturnIOError, gRootDiagnostic.ocs);
}

// Validate a completed response before interpreting zero-filled status bytes.
// Protocol codes: 1 type, 2 task tag, 3 LUN, 4 length/EHS, 5 query echo,
// 6 short/overrun transfer, 7 nonzero NOP result.
static IOReturn hostResponseHeader (uint8_t type, uint8_t lun, uint8_t tag)
{
  const uint8_t *rsp = gHost.virt + kUcdOffset + kRspOffset;
  if (rsp[0] != type) return hostProtocolError (1);
  if (rsp[3] != tag) return hostProtocolError (2);
  if (rsp[2] != lun) return hostProtocolError (3);
  unsigned length = (unsigned (rsp[10]) << 8) | rsp[11];
  if (rsp[8] || length > 512 - 32) return hostProtocolError (4);
  return kIOReturnSuccess;
}

static IOReturn hostNop (void)
{
  if (!hostClearUcd ()) return kIOReturnNotReady;
  gHost.virt[kUcdOffset + 3] = 1;
  uint32_t ocs = 15;
  IOReturn result = hostSubmit (0, 0, 200000, &ocs);
  if (result != kIOReturnSuccess) return result;
  result = hostResponseHeader (0x20, 0, 1);
  if (result != kIOReturnSuccess) return result;
  const uint8_t *rsp = gHost.virt + kUcdOffset + kRspOffset;
  if (rsp[10] || rsp[11]) return hostProtocolError (4);
  if (rsp[6] || rsp[7]) return hostProtocolError (7);
  return kIOReturnSuccess;
}

// Run a small allowlist of SCSI commands. Direction 0: none, 1: host -> device,
// 2: device -> host. Block writes are further bounded to the advertised APFS windows.
static IOReturn hostScsiDirAt (uint8_t lun, const uint8_t *cdb, unsigned cdbLength, unsigned direction,
                               uint32_t subOffset, uint32_t dataBytes,
                               uint32_t timeoutUs, uint32_t *scsiStatus)
{
  if (!scsiStatus) {
    return kIOReturnBadArgument;
  }
  *scsiStatus = 0xffff;
  const uint32_t maxBytes = ufsMaxTransferBytes ();
  if (!cdb || !cdbLength || cdbLength > 16 || subOffset > kDataMax ||
      dataBytes > kDataMax - subOffset || dataBytes > maxBytes ||
      (subOffset & 4095U) != 0U ||
      (direction != 0 && direction != 1 && direction != 2) ||
      (dataBytes & 3) || (dataBytes ? !direction : (direction != 0 || subOffset != 0U))) {
    return kIOReturnBadArgument;
  }
  bool allowed = (cdb[0] == 0x00 && !direction && cdbLength == 6 && lun == 0) ||
                 (cdb[0] == 0x1b && !direction && cdbLength == 6 && lun == 0xd0 && cdb[4] == 0x10) ||
                 (cdb[0] == 0x25 && direction == 2 && cdbLength == 10 && dataBytes == 8 && lun == 0) ||
                 // MODEM-01: LUN 4 (modem_a/b) and LUN 5 (EFS) are read-only, READ(10) only.
                 (cdb[0] == 0x28 && direction == 2 && cdbLength == 10 && (lun == 0 || lun == 4 || lun == 5)) ||
                 // APFS commits issue doSynchronize/barrier after their writes.
                 // Accept the exact whole-LUN, non-IMMED CDB produced below;
                 // rejecting 0x35 here makes tx_flush return ENOTSUP (45),
                 // which prevents every subsequent APFS transaction.
                 (cdb[0] == 0x35 && !direction && cdbLength == 10 && lun == 0 &&
                  !cdb[1] && !cdb[2] && !cdb[3] && !cdb[4] && !cdb[5] &&
                  !cdb[6] && !cdb[7] && !cdb[8] && !cdb[9]) ||
                 (cdb[0] == 0x2a && direction == 1 && cdbLength == 10 &&
                  cdb[1] == 0x08 && cdb[6] == 0 && cdb[9] == 0 && lun == 0 &&
                  ((unsigned(cdb[7]) << 8) | cdb[8]) != 0 &&
                  dataBytes == (((unsigned(cdb[7]) << 8) | cdb[8]) * 4096U));
  if (!allowed) {
    return kIOReturnUnsupported;
  }
  if (!hostClearUcd ()) {
    return kIOReturnNotReady;
  }
  uint8_t *ucd = gHost.virt + kUcdOffset;
  ucd[0] = 0x01;                      // COMMAND UPIU
  ucd[1] = direction == 2 ? 0x40 : direction == 1 ? 0x20 : 0x00;   // R: data in, W: data out
  ucd[2] = lun;
  putBe32 (ucd + 12, dataBytes);
  for (unsigned index = 0; index < cdbLength; index++) {
    ucd[16 + index] = cdb[index];
  }
  uint32_t ocs = 0xf;
  IOReturn status = hostSubmitAt (direction ? direction : 0U, subOffset, dataBytes, timeoutUs, &ocs);
  if (status != kIOReturnSuccess) {
    return status;
  }
  status = hostResponseHeader (0x21, lun, 0);
  if (status != kIOReturnSuccess) {
    return status;
  }
  const uint8_t *rsp = ucd + kRspOffset;
  *scsiStatus = (uint32_t (rsp[6]) << 8) | rsp[7];
  gRootDiagnostic.scsi = *scsiStatus;
  gRootDiagnostic.residual = loadBe32 (rsp + 12);
  unsigned length = (unsigned (rsp[10]) << 8) | rsp[11];
  if (length) {
    unsigned senseLength = (unsigned (rsp[32]) << 8) | rsp[33];
    if (length < 2 || senseLength > length - 2) {
      return hostProtocolError (4);
    }
    const uint8_t *sense = rsp + 34;
    if (senseLength >= 14 && ((sense[0] & 0x7f) == 0x70 || (sense[0] & 0x7f) == 0x71)) {
      gRootDiagnostic.sense = (uint32_t (sense[2] & 15) << 16) | (uint32_t (sense[12]) << 8) | sense[13];
    } else if (senseLength >= 4 && ((sense[0] & 0x7f) == 0x72 || (sense[0] & 0x7f) == 0x73)) {
      gRootDiagnostic.sense = (uint32_t (sense[1] & 15) << 16) | (uint32_t (sense[2]) << 8) | sense[3];
    }
  }
  if (!*scsiStatus && ((rsp[1] & 0x60) || gRootDiagnostic.residual)) {
    return hostProtocolError (6);
  }
  IOReturn result = *scsiStatus == 0 ? kIOReturnSuccess : kIOReturnNotReady;
  gRootDiagnostic.result = static_cast<uint32_t> (result);
  return result;
}

static IOReturn hostScsiDir (uint8_t lun, const uint8_t *cdb, unsigned cdbLength, unsigned direction, uint32_t dataBytes,
                             uint32_t timeoutUs, uint32_t *scsiStatus)
{
  return hostScsiDirAt (lun, cdb, cdbLength, direction, 0U, dataBytes, timeoutUs, scsiStatus);
}

// The original read-only entry point: data, when present, always flows device -> host.
static IOReturn hostScsi (uint8_t lun, const uint8_t *cdb, unsigned cdbLength, bool toHost, uint32_t dataBytes,
                          uint32_t timeoutUs, uint32_t *scsiStatus)
{
  if (!scsiStatus) {
    return kIOReturnBadArgument;
  }
  if (dataBytes && !toHost) { *scsiStatus = 0xffff; return kIOReturnBadArgument; }
  return hostScsiDir (lun, cdb, cdbLength, dataBytes ? 2U : 0U, dataBytes, timeoutUs, scsiStatus);
}

// Query read request (opcode 0x03 READ ATTRIBUTE / 0x05 READ FLAG). Returns the value field.
static IOReturn hostQueryRead (uint8_t opcode, uint8_t idn, uint32_t *value)
{
  if (!value || (opcode != 3 && opcode != 5)) return kIOReturnBadArgument;
  if (!hostClearUcd ()) return kIOReturnNotReady;
  uint8_t *ucd = gHost.virt + kUcdOffset;
  ucd[0] = 0x16;                      // QUERY REQUEST
  ucd[3] = 1;
  ucd[5] = 0x01;                      // standard read request (header dword 1, byte 1)
  ucd[12] = opcode;
  ucd[13] = idn;
  uint32_t ocs = 0xf;
  IOReturn status = hostSubmit (0, 0, 200000, &ocs);
  if (status != kIOReturnSuccess) {
    return status;
  }
  status = hostResponseHeader (0x36, 0, 1);
  if (status != kIOReturnSuccess) return status;
  const uint8_t *rsp = ucd + kRspOffset;
  if (rsp[10] || rsp[11]) return hostProtocolError (4);
  if (rsp[12] != opcode || rsp[13] != idn || rsp[14] || rsp[15]) return hostProtocolError (5);
  if (rsp[6] != 0) {
    gRootDiagnostic.result = static_cast<uint32_t> (kIOReturnError);
    return kIOReturnError;
  }
  *value = loadBe32 (rsp + 20);
  return kIOReturnSuccess;
}

// These helpers use the shared DMA payload. The caller holds gHost.lock
// through command completion and any CPU access to that payload.
static IOReturn hostRead4kLocked (uint8_t lun, uint64_t lba, uint32_t blocks)
{
  if (!gHost.ready || gHost.poisoned) {
    return kIOReturnNotReady;
  }
  if (!blocks || blocks > kDataMax / 4096 || lba > 0xffffffffULL - (blocks - 1) ||
      lba + blocks > gHost.blocks) {
    return kIOReturnBadArgument;
  }
  const uint32_t maxBlocks = ufsMaxTransferBytes () / 4096U;
  if (!maxBlocks) {
    return kIOReturnBadArgument;
  }
  for (uint32_t done = 0U; done < blocks;) {
    const uint32_t step = (blocks - done) > maxBlocks ? maxBlocks : (blocks - done);
    const uint64_t subLba = lba + done;
    gRootDiagnostic.lba = subLba;
    uint8_t cdb[10] = { 0x28, 0, uint8_t (subLba >> 24), uint8_t (subLba >> 16),
                        uint8_t (subLba >> 8), uint8_t (subLba),
                        0, uint8_t (step >> 8), uint8_t (step), 0 };
    uint32_t scsi = 0;
    IOReturn status = hostScsiDirAt (lun, cdb, 10, 2U, done * 4096U, step * 4096U, 1000000, &scsi);
    if (status != kIOReturnSuccess) {
      return status;
    }
    done += step;
  }
  return kIOReturnSuccess;
}

// Bring-up reads still copy into a caller-owned buffer.
static IOReturn hostRead4k (uint8_t lun, uint64_t lba, uint32_t blocks, void *dst)
{
  if (!dst || !gHost.lock) {
    return kIOReturnBadArgument;
  }
  IOLockLock (gHost.lock);
  IOReturn status = hostRead4kLocked (lun, lba, blocks);
  if (status == kIOReturnSuccess) {
    memcpy (dst, gHost.virt + kDataOffset, blocks * 4096U);
  }
  IOLockUnlock (gHost.lock);
  return status;
}

// Write through UFS with FUA. The caller holds the advertised-window bounds;
// this helper only accepts whole 4 KiB LUN blocks and a bounded WRITE(10).
static IOReturn hostWrite4kLocked (uint8_t lun, uint64_t lba, uint32_t blocks)
{
  if (!gHost.ready || gHost.poisoned) {
    return kIOReturnNotReady;
  }
  if (!gHost.writable) {
    return kIOReturnNotWritable;
  }
  if (!blocks || blocks > kDataMax / 4096 ||
      lba > 0xffffffffULL - (blocks - 1) || lba + blocks > gHost.blocks) {
    return kIOReturnBadArgument;
  }
  const uint32_t maxBlocks = ufsMaxTransferBytes () / 4096U;
  if (!maxBlocks) {
    return kIOReturnBadArgument;
  }
  for (uint32_t done = 0U; done < blocks;) {
    const uint32_t step = (blocks - done) > maxBlocks ? maxBlocks : (blocks - done);
    const uint64_t subLba = lba + done;
    gRootDiagnostic.lba = subLba;
    uint8_t cdb[10] = { 0x2a, 0x08, uint8_t (subLba >> 24), uint8_t (subLba >> 16),
                        uint8_t (subLba >> 8), uint8_t (subLba),
                        0, uint8_t (step >> 8), uint8_t (step), 0 };
    uint32_t scsi = 0;
    IOReturn status = hostScsiDirAt (lun, cdb, 10, 1U, done * 4096U, step * 4096U, 1000000, &scsi);
    if (status != kIOReturnSuccess) {
      return status;
    }
    done += step;
  }
  return kIOReturnSuccess;
}

// Sheng's durable store issues the real SYNCHRONIZE CACHE(10), rather than
// reporting success from the host-ready flag. Serialize with every FUA write.
static IOReturn hostSyncCache (void)
{
  if (!gHost.lock) {
    return kIOReturnNotReady;
  }
  IOLockLock (gHost.lock);
  if (!gHost.ready || gHost.poisoned) {
    IOLockUnlock (gHost.lock);
    return kIOReturnNotReady;
  }
  uint8_t cdb[10] = { 0x35 };
  uint32_t scsi = 0;
  IOReturn status = hostScsiDir (0, cdb, 10, 0, 0, 10000000, &scsi);
  IOLockUnlock (gHost.lock);
  return status;
}

