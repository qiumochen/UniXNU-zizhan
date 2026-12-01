// SPDX-License-Identifier: BSD-2-Clause-Patent
enum : uint32_t {
  kUcdOffset = 4096,
  kRspOffset = 512,
  kPrdtOffset = 1024,
  kPrdtMaxEntries = 2,
  kPrdtEntryBytes = 16,
  kPrdtSegmentMax = 262144,
  kDataOffset = 8192,
  kDataLegacyMax = 131072,
  kDataMax = 524288,
  kDmaBytes = kDataOffset + kDataMax,
};
