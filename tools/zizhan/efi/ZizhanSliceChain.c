/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/** @file
  Zizhan M4 Stage-1 -> Stage-2 [[block_slice]] UEFI chainloader.

  Freestanding C11 AArch64 UEFI application with zero external EDK2 headers.

  Supports two backward-compatible runtime modes:
  - Mode A (Stage-1 volume has NO \EFI\UniXNU\AndroidHandoff.efi, e.g. UAT-11
    pure-RAM rehearsal shell):
    If a valid ZIZ1SHOT block exists at byte offset [4096, 8192) of the
    [[block_slice]] ESP and BlockIo is writable, clear + flush + read-back
    verify it, then chainload Stage-2 \EFI\BOOT\BOOTAA64.EFI directly.
  - Mode B (Stage-1 volume hosts \EFI\UniXNU\AndroidHandoff.efi, M4 boot_b
    dual-boot):
    1. Read byte offset [4096, 8192) from the [[block_slice]] EFI_BLOCK_IO_PROTOCOL
       (automatically adapting to BlockSize == 4096 or BlockSize == 512).
    2. If a valid ZIZ1SHOT block (version 1, auto_boot_stage2 flag, IEEE CRC32)
       is present: strictly Clear-Before-Jump — require writable BlockIo, write
       4096 zero bytes, FlushBlocks, ReadBlocks back, and verify all 4096 bytes
       are 0x00. If any step fails or any non-zero byte remains, REFUSE Stage-2
       and chainload Stage-1 \EFI\UniXNU\AndroidHandoff.efi to fall back safely
       to stock Android. Only when read-back confirms 100% zeroed does it
       immediately (0s wait) chainload Stage-2 \EFI\BOOT\BOOTAA64.EFI.
    3. Otherwise (all-zero normal boot / iOS return / corrupt CRC): display a
       10-second countdown on ConOut. Any key (including Volume Up/Down or
       Power / SCAN_SUSPEND) immediately chainloads Stage-2 \EFI\BOOT\BOOTAA64.EFI;
       timeout automatically chainloads Stage-1 \EFI\UniXNU\AndroidHandoff.efi.

  Build (AArch64 PE32+ EFI_APPLICATION):
    clang --target=aarch64-unknown-windows -ffreestanding -fno-builtin \
      -fno-stack-protector -fshort-wchar -mno-red-zone -O2 -nostdlib \
      -fuse-ld=lld-link -Wl,-entry:efi_main -Wl,-subsystem:efi_application \
      -o ZizhanSliceChain.efi ZizhanSliceChain.c
**/
#include <stddef.h>
#include <stdint.h>

#define ZSC_DP_MEDIA_TYPE               0x04u
#define ZSC_DP_MEDIA_VENDOR_SUBTYPE     0x03u
#define ZSC_DP_MEDIA_FILEPATH_SUBTYPE   0x04u
#define ZSC_DP_END_TYPE                 0x7Fu
#define ZSC_DP_END_ENTIRE_SUBTYPE       0xFFu
#define ZSC_DP_MIN_NODE_LEN             4u
#define ZSC_DP_VENDOR_MIN_LEN           20u
#define ZSC_DP_MAX_WALK_BYTES           4096u

#define ZSC_ONESHOT_OFFSET_BYTES        4096u
#define ZSC_ONESHOT_BLOCK_BYTES         4096u
#define ZSC_ONESHOT_HEADER_CRC_LEN      24u
#define ZSC_ONESHOT_MAGIC_LE            0x544F4853315A495AULL /* "ZIZ1SHOT" */
#define ZSC_ONESHOT_VERSION             1u
#define ZSC_ONESHOT_FLAG_AUTO_BOOT      (1u << 0)
#define ZSC_DEFAULT_MENU_TIMEOUT_S      10u

/*
 * 4 KiB one-shot trigger control block stored in esp.img reserved sector area
 * at byte offset [4096, 8192) (4K LBA 1 / 512B LBA 8..15).
 */
typedef struct {
  uint8_t  magic[8];       /* "ZIZ1SHOT" (0x544F4853315A495A LE) */
  uint32_t version;        /* 1 */
  uint32_t flags;          /* bit 0: 1 = auto_boot_stage2 */
  uint64_t sequence;       /* monotonic trigger sequence */
  uint32_t crc32;          /* IEEE 802.3 CRC32 over bytes [0..23] */
  uint8_t  reserved[4068]; /* zero-padded to exact 4096 bytes */
} ZizhanEspOneshotBlock;

_Static_assert(sizeof(ZizhanEspOneshotBlock) == ZSC_ONESHOT_BLOCK_BYTES, "ZizhanEspOneshotBlock must be 4096 bytes");
_Static_assert(offsetof(ZizhanEspOneshotBlock, magic) == 0u, "magic offset");
_Static_assert(offsetof(ZizhanEspOneshotBlock, version) == 8u, "version offset");
_Static_assert(offsetof(ZizhanEspOneshotBlock, flags) == 12u, "flags offset");
_Static_assert(offsetof(ZizhanEspOneshotBlock, sequence) == 16u, "sequence offset");
_Static_assert(offsetof(ZizhanEspOneshotBlock, crc32) == 24u, "crc32 offset");
_Static_assert(offsetof(ZizhanEspOneshotBlock, reserved) == 28u, "reserved offset");

static const uint8_t kZscOneshotMagicBytes[8] = {
  'Z', 'I', 'Z', '1', 'S', 'H', 'O', 'T'
};

/*
 * UNIXNU_BLOCK_SLICE_GUID:
 *   { 0x63e1d76a, 0x715f, 0x4b8c, { 0x85, 0x0a, 0xe1, 0x58, 0xd1, 0x27, 0x0f, 0x9f } }
 */
static const uint8_t kUniXNUBlockSliceGuidBytes[16] = {
  0x6au, 0xd7u, 0xe1u, 0x63u,
  0x5fu, 0x71u,
  0x8cu, 0x4bu,
  0x85u, 0x0au, 0xe1u, 0x58u, 0xd1u, 0x27u, 0x0fu, 0x9fu
};

static int zsc_bytes_eq(const uint8_t *a, const uint8_t *b, size_t n) {
  for (size_t i = 0; i < n; ++i) {
    if (a[i] != b[i]) {
      return 0;
    }
  }
  return 1;
}

static void zsc_bytes_copy(uint8_t *dst, const uint8_t *src, size_t n) {
  volatile uint8_t *vdst = dst;
  for (size_t i = 0; i < n; ++i) {
    vdst[i] = src[i];
  }
}

static void zsc_bytes_fill(uint8_t *dst, uint8_t val, size_t n) {
  volatile uint8_t *vdst = dst;
  for (size_t i = 0; i < n; ++i) {
    vdst[i] = val;
  }
}

static uint32_t zsc_read_u32_le(const uint8_t *p) {
  return (uint32_t)p[0] |
         ((uint32_t)p[1] << 8u) |
         ((uint32_t)p[2] << 16u) |
         ((uint32_t)p[3] << 24u);
}

static uint64_t zsc_read_u64_le(const uint8_t *p) {
  return (uint64_t)zsc_read_u32_le(p) |
         ((uint64_t)zsc_read_u32_le(p + 4u) << 32u);
}

static void zsc_write_u32_le(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)(v & 0xFFu);
  p[1] = (uint8_t)((v >> 8u) & 0xFFu);
  p[2] = (uint8_t)((v >> 16u) & 0xFFu);
  p[3] = (uint8_t)((v >> 24u) & 0xFFu);
}

static void zsc_write_u64_le(uint8_t *p, uint64_t v) {
  zsc_write_u32_le(p, (uint32_t)(v & 0xFFFFFFFFULL));
  zsc_write_u32_le(p + 4u, (uint32_t)((v >> 32u) & 0xFFFFFFFFULL));
}

/*
 * Standard IEEE 802.3 CRC32 (matches Python zlib.crc32(data) & 0xFFFFFFFF).
 * Pure C with zero lookup tables or external dependencies; directly testable
 * under host ASan/UBSan.
 */
uint32_t zsc_crc32_ieee(const uint8_t *data, size_t len) {
  if (data == NULL && len > 0u) {
    return 0u;
  }
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < len; ++i) {
    crc ^= (uint32_t)data[i];
    for (unsigned bit = 0u; bit < 8u; ++bit) {
      if ((crc & 1u) != 0u) {
        crc = (crc >> 1u) ^ 0xEDB88320u;
      } else {
        crc >>= 1u;
      }
    }
  }
  return crc ^ 0xFFFFFFFFu;
}

/*
 * Pack a 4096-byte ZizhanEspOneshotBlock into out_buf (size >= 4096).
 * Returns 0 on success, -1 on invalid arguments.
 */
int zsc_oneshot_pack(uint8_t *out_buf, size_t out_len, uint32_t flags, uint64_t sequence) {
  if (out_buf == NULL || out_len < ZSC_ONESHOT_BLOCK_BYTES) {
    return -1;
  }
  zsc_bytes_fill(out_buf, 0u, ZSC_ONESHOT_BLOCK_BYTES);
  zsc_bytes_copy(out_buf, kZscOneshotMagicBytes, 8u);
  zsc_write_u32_le(out_buf + 8u, ZSC_ONESHOT_VERSION);
  zsc_write_u32_le(out_buf + 12u, flags);
  zsc_write_u64_le(out_buf + 16u, sequence);
  const uint32_t crc = zsc_crc32_ieee(out_buf, ZSC_ONESHOT_HEADER_CRC_LEN);
  zsc_write_u32_le(out_buf + 24u, crc);
  return 0;
}

/*
 * Validate a 4096-byte ZizhanEspOneshotBlock buffer.
 * Returns 1 if magic == "ZIZ1SHOT", version == 1, CRC32 over first 24 bytes
 * matches, and auto_boot_stage2 flag (bit 0) is set. Returns 0 otherwise.
 */
int zsc_oneshot_validate(const uint8_t *buf,
                         size_t len,
                         uint32_t *out_flags,
                         uint64_t *out_sequence) {
  if (buf == NULL || len < ZSC_ONESHOT_BLOCK_BYTES) {
    return 0;
  }
  if (!zsc_bytes_eq(buf, kZscOneshotMagicBytes, 8u)) {
    return 0;
  }
  if (zsc_read_u64_le(buf) != ZSC_ONESHOT_MAGIC_LE) {
    return 0;
  }
  const uint32_t version = zsc_read_u32_le(buf + 8u);
  if (version != ZSC_ONESHOT_VERSION) {
    return 0;
  }
  const uint32_t flags = zsc_read_u32_le(buf + 12u);
  if ((flags & ZSC_ONESHOT_FLAG_AUTO_BOOT) == 0u) {
    return 0;
  }
  const uint32_t stored_crc = zsc_read_u32_le(buf + 24u);
  const uint32_t computed_crc = zsc_crc32_ieee(buf, ZSC_ONESHOT_HEADER_CRC_LEN);
  if (stored_crc != computed_crc) {
    return 0;
  }
  if (out_flags != NULL) {
    *out_flags = flags;
  }
  if (out_sequence != NULL) {
    *out_sequence = zsc_read_u64_le(buf + 16u);
  }
  return 1;
}

/*
 * Return 1 iff every byte in buf[0..len-1] is 0x00 (and buf != NULL, len > 0).
 */
int zsc_buffer_is_all_zero(const uint8_t *buf, size_t len) {
  if (buf == NULL || len == 0u) {
    return 0;
  }
  uint8_t acc = 0u;
  for (size_t i = 0; i < len; ++i) {
    acc |= buf[i];
  }
  return (acc == 0u) ? 1 : 0;
}

/*
 * Compute LBA and block count for byte range [4096, 8192) given BlockSize and
 * LastBlock from EFI_BLOCK_IO_MEDIA. Supports BlockSize dividing 4096 (e.g.
 * 4096 -> LBA 1 / 1 block, 512 -> LBA 8 / 8 blocks) and rejects out-of-range
 * media geometry. Returns 0 on success, -1 on error.
 */
int zsc_oneshot_block_geometry(uint32_t block_size,
                               uint64_t last_block,
                               uint64_t *out_lba,
                               uint64_t *out_blocks) {
  if (out_lba == NULL || out_blocks == NULL) {
    return -1;
  }
  if (block_size == 0u || block_size > ZSC_ONESHOT_BLOCK_BYTES) {
    return -1;
  }
  if ((ZSC_ONESHOT_OFFSET_BYTES % block_size) != 0u ||
      (ZSC_ONESHOT_BLOCK_BYTES % block_size) != 0u) {
    return -1;
  }
  const uint64_t lba = (uint64_t)(ZSC_ONESHOT_OFFSET_BYTES / block_size);
  const uint64_t blocks = (uint64_t)(ZSC_ONESHOT_BLOCK_BYTES / block_size);
  if (blocks == 0u || last_block < lba) {
    return -1;
  }
  if ((last_block - lba) + 1ULL < blocks) {
    return -1;
  }
  *out_lba = lba;
  *out_blocks = blocks;
  return 0;
}

/*
 * Walk a raw EFI_DEVICE_PATH_PROTOCOL byte buffer up to max_bytes and return 1
 * if any node is MEDIA_DEVICE_PATH(4) / MEDIA_VENDOR_DP(3) with Length >= 20
 * carrying UNIXNU_BLOCK_SLICE_GUID. Returns 0 on mismatch, NULL, empty, or
 * truncated/malformed device path nodes.
 */
int zsc_dp_has_block_slice_guid(const uint8_t *dp, size_t max_bytes) {
  if (dp == NULL || max_bytes < ZSC_DP_MIN_NODE_LEN) {
    return 0;
  }
  size_t off = 0;
  while (off <= max_bytes - ZSC_DP_MIN_NODE_LEN) {
    const uint8_t type = dp[off];
    const uint8_t subtype = dp[off + 1u];
    const size_t len = (size_t)dp[off + 2u] | ((size_t)dp[off + 3u] << 8u);
    if (len < ZSC_DP_MIN_NODE_LEN || len > max_bytes - off) {
      return 0;
    }
    if (type == ZSC_DP_END_TYPE) {
      if (subtype == ZSC_DP_END_ENTIRE_SUBTYPE) {
        return 0;
      }
      off += len;
      continue;
    }
    if (type == ZSC_DP_MEDIA_TYPE &&
        subtype == ZSC_DP_MEDIA_VENDOR_SUBTYPE &&
        len >= ZSC_DP_VENDOR_MIN_LEN) {
      if (zsc_bytes_eq(dp + off + 4u, kUniXNUBlockSliceGuidBytes, 16u)) {
        return 1;
      }
    }
    off += len;
  }
  return 0;
}

/*
 * Return byte length of parent_dp up to (but excluding) the END_ENTIRE node.
 * Returns 0 on valid terminated device path, -1 on NULL/truncated/malformed.
 */
int zsc_dp_prefix_len(const uint8_t *dp, size_t max_bytes, size_t *out_len) {
  if (dp == NULL || out_len == NULL || max_bytes < ZSC_DP_MIN_NODE_LEN) {
    return -1;
  }
  size_t off = 0;
  while (off <= max_bytes - ZSC_DP_MIN_NODE_LEN) {
    const uint8_t type = dp[off];
    const uint8_t subtype = dp[off + 1u];
    const size_t len = (size_t)dp[off + 2u] | ((size_t)dp[off + 3u] << 8u);
    if (len < ZSC_DP_MIN_NODE_LEN || len > max_bytes - off) {
      return -1;
    }
    if (type == ZSC_DP_END_TYPE && subtype == ZSC_DP_END_ENTIRE_SUBTYPE) {
      *out_len = off;
      return 0;
    }
    off += len;
  }
  return -1;
}

/*
 * Build [parent_dp prefix] + [FILEPATH_DEVICE_PATH(path_u16)] + [END_ENTIRE].
 * If out_buf is NULL, only computes *out_total. Returns 0 on success, -1 on error.
 */
int zsc_dp_append_filepath(const uint8_t *parent_dp,
                           size_t parent_max,
                           const uint16_t *path_u16,
                           size_t path_chars_with_nul,
                           uint8_t *out_buf,
                           size_t out_cap,
                           size_t *out_total) {
  if (parent_dp == NULL || path_u16 == NULL || out_total == NULL) {
    return -1;
  }
  if (path_chars_with_nul == 0u || path_chars_with_nul > 1024u) {
    return -1;
  }
  if (path_u16[path_chars_with_nul - 1u] != 0u) {
    return -1;
  }
  size_t prefix_len = 0;
  if (zsc_dp_prefix_len(parent_dp, parent_max, &prefix_len) != 0) {
    return -1;
  }
  const size_t fp_node_len = ZSC_DP_MIN_NODE_LEN + path_chars_with_nul * 2u;
  if (fp_node_len > 0xFFFFu) {
    return -1;
  }
  const size_t total = prefix_len + fp_node_len + ZSC_DP_MIN_NODE_LEN;
  *out_total = total;
  if (out_buf == NULL) {
    return 0;
  }
  if (out_cap < total) {
    return -1;
  }

  zsc_bytes_copy(out_buf, parent_dp, prefix_len);
  size_t pos = prefix_len;
  out_buf[pos + 0u] = ZSC_DP_MEDIA_TYPE;
  out_buf[pos + 1u] = ZSC_DP_MEDIA_FILEPATH_SUBTYPE;
  out_buf[pos + 2u] = (uint8_t)(fp_node_len & 0xFFu);
  out_buf[pos + 3u] = (uint8_t)((fp_node_len >> 8u) & 0xFFu);
  pos += 4u;
  for (size_t i = 0; i < path_chars_with_nul; ++i) {
    out_buf[pos + i * 2u] = (uint8_t)(path_u16[i] & 0xFFu);
    out_buf[pos + i * 2u + 1u] = (uint8_t)((path_u16[i] >> 8u) & 0xFFu);
  }
  pos += path_chars_with_nul * 2u;
  out_buf[pos + 0u] = ZSC_DP_END_TYPE;
  out_buf[pos + 1u] = ZSC_DP_END_ENTIRE_SUBTYPE;
  out_buf[pos + 2u] = 4u;
  out_buf[pos + 3u] = 0u;
  return 0;
}

#ifndef ZIZHAN_SLICE_CHAIN_HOST_TEST

typedef uint64_t EFI_STATUS;
typedef uint64_t UINTN;
typedef uint8_t  BOOLEAN;
typedef uint16_t CHAR16;
typedef void     *EFI_HANDLE;
typedef void     *EFI_EVENT;

#define EFI_SUCCESS            0ULL
#define EFI_ERROR_BIT          0x8000000000000000ULL
#define EFI_INVALID_PARAMETER  (EFI_ERROR_BIT | 2ULL)
#define EFI_OUT_OF_RESOURCES   (EFI_ERROR_BIT | 9ULL)
#define EFI_NOT_FOUND          (EFI_ERROR_BIT | 14ULL)
#define EFI_ERROR(s)           (((s) & EFI_ERROR_BIT) != 0ULL)

#define EFI_LOCATE_BY_PROTOCOL 2u
#define EFI_LOADER_DATA        2u
#define EFI_FILE_MODE_READ     0x0000000000000001ULL

#define EFI_EVT_TIMER          0x80000000u
#define EFI_TPL_CALLBACK       8u
#define EFI_TIMER_CANCEL       0u
#define EFI_TIMER_PERIODIC     1u
#define EFI_TIMER_1S_100NS     10000000ULL

#define EFI_SCAN_UP            0x0001u
#define EFI_SCAN_DOWN          0x0002u
#define EFI_SCAN_SUSPEND       0x0102u

typedef struct {
  uint32_t Data1;
  uint16_t Data2;
  uint16_t Data3;
  uint8_t  Data4[8];
} EFI_GUID;

typedef struct {
  uint64_t Signature;
  uint32_t Revision;
  uint32_t HeaderSize;
  uint32_t CRC32;
  uint32_t Reserved;
} EFI_TABLE_HEADER;

typedef struct {
  uint8_t Type;
  uint8_t SubType;
  uint8_t Length[2];
} EFI_DEVICE_PATH_PROTOCOL;

typedef struct {
  uint16_t ScanCode;
  CHAR16   UnicodeChar;
} EFI_INPUT_KEY;

typedef struct _EFI_SIMPLE_TEXT_INPUT_PROTOCOL EFI_SIMPLE_TEXT_INPUT_PROTOCOL;
struct _EFI_SIMPLE_TEXT_INPUT_PROTOCOL {
  EFI_STATUS (*Reset)(EFI_SIMPLE_TEXT_INPUT_PROTOCOL *This, BOOLEAN ExtendedVerification);
  EFI_STATUS (*ReadKeyStroke)(EFI_SIMPLE_TEXT_INPUT_PROTOCOL *This, EFI_INPUT_KEY *Key);
  EFI_EVENT  WaitForKey;
};

typedef struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL;
struct _EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL {
  void       *Reset;
  EFI_STATUS (*OutputString)(EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL *This, CHAR16 *String);
};

typedef struct _EFI_FILE_PROTOCOL EFI_FILE_PROTOCOL;
struct _EFI_FILE_PROTOCOL {
  uint64_t   Revision;
  EFI_STATUS (*Open)(EFI_FILE_PROTOCOL *This,
                     EFI_FILE_PROTOCOL **NewHandle,
                     CHAR16 *FileName,
                     uint64_t OpenMode,
                     uint64_t Attributes);
  EFI_STATUS (*Close)(EFI_FILE_PROTOCOL *This);
};

typedef struct _EFI_SIMPLE_FILE_SYSTEM_PROTOCOL EFI_SIMPLE_FILE_SYSTEM_PROTOCOL;
struct _EFI_SIMPLE_FILE_SYSTEM_PROTOCOL {
  uint64_t   Revision;
  EFI_STATUS (*OpenVolume)(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *This, EFI_FILE_PROTOCOL **Root);
};

typedef struct {
  uint32_t MediaId;
  BOOLEAN  RemovableMedia;
  BOOLEAN  MediaPresent;
  BOOLEAN  LogicalPartition;
  BOOLEAN  ReadOnly;
  BOOLEAN  WriteCaching;
  uint8_t  Pad0[3];
  uint32_t BlockSize;
  uint32_t IoAlign;
  uint8_t  Pad1[4];
  uint64_t LastBlock;
} EFI_BLOCK_IO_MEDIA;

typedef struct _EFI_BLOCK_IO_PROTOCOL EFI_BLOCK_IO_PROTOCOL;
struct _EFI_BLOCK_IO_PROTOCOL {
  uint64_t           Revision;
  EFI_BLOCK_IO_MEDIA *Media;
  EFI_STATUS (*Reset)(EFI_BLOCK_IO_PROTOCOL *This, BOOLEAN ExtendedVerification);
  EFI_STATUS (*ReadBlocks)(EFI_BLOCK_IO_PROTOCOL *This,
                           uint32_t MediaId,
                           uint64_t Lba,
                           UINTN BufferSize,
                           void *Buffer);
  EFI_STATUS (*WriteBlocks)(EFI_BLOCK_IO_PROTOCOL *This,
                            uint32_t MediaId,
                            uint64_t Lba,
                            UINTN BufferSize,
                            void *Buffer);
  EFI_STATUS (*FlushBlocks)(EFI_BLOCK_IO_PROTOCOL *This);
};

typedef struct {
  EFI_TABLE_HEADER Hdr;
  /* 0x18..0x38 */
  void       *RaiseTPL;
  void       *RestoreTPL;
  void       *AllocatePages;
  void       *FreePages;
  void       *GetMemoryMap;
  /* 0x40..0x48 */
  EFI_STATUS (*AllocatePool)(uint32_t PoolType, UINTN Size, void **Buffer);
  EFI_STATUS (*FreePool)(void *Buffer);
  /* 0x50..0x78 */
  EFI_STATUS (*CreateEvent)(uint32_t Type,
                            UINTN NotifyTpl,
                            void *NotifyFunction,
                            void *NotifyContext,
                            EFI_EVENT *Event);
  EFI_STATUS (*SetTimer)(EFI_EVENT Event, uint32_t Type, uint64_t TriggerTime);
  EFI_STATUS (*WaitForEvent)(UINTN NumberOfEvents, EFI_EVENT *Event, UINTN *Index);
  void       *SignalEvent;
  EFI_STATUS (*CloseEvent)(EFI_EVENT Event);
  void       *CheckEvent;
  /* 0x80..0x90 */
  void       *InstallProtocolInterface;
  void       *ReinstallProtocolInterface;
  void       *UninstallProtocolInterface;
  /* 0x98 */
  EFI_STATUS (*HandleProtocol)(EFI_HANDLE Handle, const EFI_GUID *Protocol, void **Interface);
  /* 0xA0..0xC0 */
  void       *Reserved;
  void       *RegisterProtocolNotify;
  void       *LocateHandle;
  void       *LocateDevicePath;
  void       *InstallConfigurationTable;
  /* 0xC8..0xE8 */
  EFI_STATUS (*LoadImage)(BOOLEAN BootPolicy,
                          EFI_HANDLE ParentImageHandle,
                          EFI_DEVICE_PATH_PROTOCOL *DevicePath,
                          void *SourceBuffer,
                          UINTN SourceSize,
                          EFI_HANDLE *ImageHandle);
  EFI_STATUS (*StartImage)(EFI_HANDLE ImageHandle, UINTN *ExitDataSize, CHAR16 **ExitData);
  void       *Exit;
  EFI_STATUS (*UnloadImage)(EFI_HANDLE ImageHandle);
  void       *ExitBootServices;
  /* 0xF0..0x130 */
  void       *GetNextMonotonicCount;
  EFI_STATUS (*Stall)(UINTN Microseconds);
  void       *SetWatchdogTimer;
  void       *ConnectController;
  void       *DisconnectController;
  void       *OpenProtocol;
  void       *CloseProtocol;
  void       *OpenProtocolInformation;
  void       *ProtocolsPerHandle;
  /* 0x138 */
  EFI_STATUS (*LocateHandleBuffer)(uint32_t SearchType,
                                   const EFI_GUID *Protocol,
                                   void *SearchKey,
                                   UINTN *NoHandles,
                                   EFI_HANDLE **Buffer);
  /* 0x140..0x170 */
  void       *LocateProtocol;
  void       *InstallMultipleProtocolInterfaces;
  void       *UninstallMultipleProtocolInterfaces;
  void       *CalculateCrc32;
  void       *CopyMem;
  void       *SetMem;
  void       *CreateEventEx;
} EFI_BOOT_SERVICES;

typedef struct {
  EFI_TABLE_HEADER                 Hdr;
  CHAR16                           *FirmwareVendor;
  uint32_t                         FirmwareRevision;
  EFI_HANDLE                       ConsoleInHandle;
  EFI_SIMPLE_TEXT_INPUT_PROTOCOL   *ConIn;
  EFI_HANDLE                       ConsoleOutHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL  *ConOut;
  EFI_HANDLE                       StandardErrorHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL  *StdErr;
  void                             *RuntimeServices;
  EFI_BOOT_SERVICES                *BootServices;
  UINTN                            NumberOfTableEntries;
  void                             *ConfigurationTable;
} EFI_SYSTEM_TABLE;

typedef struct {
  uint32_t                 Revision;
  uint32_t                 Pad0;
  EFI_HANDLE               ParentHandle;
  EFI_SYSTEM_TABLE         *SystemTable;
  EFI_HANDLE               DeviceHandle;
  EFI_DEVICE_PATH_PROTOCOL *FilePath;
} EFI_LOADED_IMAGE_PROTOCOL;

_Static_assert(sizeof(EFI_GUID) == 16, "EFI_GUID size");
_Static_assert(sizeof(EFI_TABLE_HEADER) == 24, "EFI_TABLE_HEADER size");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, ConIn) == 0x30, "ConIn offset");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, ConOut) == 0x40, "ConOut offset");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, BootServices) == 0x60, "BootServices offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, AllocatePool) == 0x40, "AllocatePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, FreePool) == 0x48, "FreePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, CreateEvent) == 0x50, "CreateEvent offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, SetTimer) == 0x58, "SetTimer offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, WaitForEvent) == 0x60, "WaitForEvent offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, CloseEvent) == 0x70, "CloseEvent offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, HandleProtocol) == 0x98, "HandleProtocol offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, LoadImage) == 0xC8, "LoadImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, StartImage) == 0xD0, "StartImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, UnloadImage) == 0xE0, "UnloadImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, Stall) == 0xF8, "Stall offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, LocateHandleBuffer) == 0x138, "LocateHandleBuffer offset");
_Static_assert(offsetof(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL, OpenVolume) == 0x08, "OpenVolume offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Open) == 0x08, "File Open offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Close) == 0x10, "File Close offset");
_Static_assert(offsetof(EFI_BLOCK_IO_MEDIA, ReadOnly) == 0x07, "BlockIo Media ReadOnly offset");
_Static_assert(offsetof(EFI_BLOCK_IO_MEDIA, BlockSize) == 0x0C, "BlockIo Media BlockSize offset");
_Static_assert(offsetof(EFI_BLOCK_IO_MEDIA, LastBlock) == 0x18, "BlockIo Media LastBlock offset");
_Static_assert(offsetof(EFI_BLOCK_IO_PROTOCOL, Media) == 0x08, "BlockIo Media offset");
_Static_assert(offsetof(EFI_BLOCK_IO_PROTOCOL, ReadBlocks) == 0x18, "BlockIo ReadBlocks offset");
_Static_assert(offsetof(EFI_BLOCK_IO_PROTOCOL, WriteBlocks) == 0x20, "BlockIo WriteBlocks offset");
_Static_assert(offsetof(EFI_BLOCK_IO_PROTOCOL, FlushBlocks) == 0x28, "BlockIo FlushBlocks offset");
_Static_assert(offsetof(EFI_LOADED_IMAGE_PROTOCOL, DeviceHandle) == 0x18, "LoadedImage DeviceHandle offset");

static const EFI_GUID gEfiSimpleFileSystemProtocolGuid = {
  0x964e5b22u, 0x6459u, 0x11d2u,
  { 0x8eu, 0x39u, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static const EFI_GUID gEfiDevicePathProtocolGuid = {
  0x09576e91u, 0x6d3fu, 0x11d2u,
  { 0x8eu, 0x39u, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static const EFI_GUID gEfiBlockIoProtocolGuid = {
  0x964e5b21u, 0x6459u, 0x11d2u,
  { 0x8eu, 0x39u, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static const EFI_GUID gEfiLoadedImageProtocolGuid = {
  0x5b1b31a1u, 0x9562u, 0x11d2u,
  { 0x8eu, 0x3fu, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static CHAR16 kStage2BootPath[] = L"\\EFI\\BOOT\\BOOTAA64.EFI";
static CHAR16 kStage2ConfigPath[] = L"\\EFI\\UniXNU\\unixnu.toml";
static CHAR16 kAndroidHandoffPath[] = L"\\EFI\\UniXNU\\AndroidHandoff.efi";

static void zsc_log(EFI_SYSTEM_TABLE *st, CHAR16 *msg) {
  if (st != NULL && st->ConOut != NULL && st->ConOut->OutputString != NULL) {
    st->ConOut->OutputString(st->ConOut, msg);
  }
}

static void zsc_log_u32(EFI_SYSTEM_TABLE *st, uint32_t v) {
  CHAR16 buf[16];
  size_t pos = 0u;
  if (v == 0u) {
    buf[pos++] = L'0';
  } else {
    CHAR16 rev[12];
    size_t r = 0u;
    while (v > 0u && r < 12u) {
      rev[r++] = (CHAR16)(L'0' + (v % 10u));
      v /= 10u;
    }
    while (r > 0u) {
      buf[pos++] = rev[--r];
    }
  }
  buf[pos] = 0u;
  zsc_log(st, buf);
}

static int zsc_volume_has_file(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *sfs, CHAR16 *path) {
  if (sfs == NULL || sfs->OpenVolume == NULL || path == NULL) {
    return 0;
  }
  EFI_FILE_PROTOCOL *root = NULL;
  if (EFI_ERROR(sfs->OpenVolume(sfs, &root)) || root == NULL) {
    return 0;
  }
  EFI_FILE_PROTOCOL *f = NULL;
  int ok = 0;
  if (!EFI_ERROR(root->Open(root, &f, path, EFI_FILE_MODE_READ, 0ULL)) && f != NULL) {
    f->Close(f);
    ok = 1;
  }
  root->Close(root);
  return ok;
}

static int zsc_volume_has_stage2_files(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *sfs) {
  if (sfs == NULL || sfs->OpenVolume == NULL) {
    return 0;
  }
  EFI_FILE_PROTOCOL *root = NULL;
  if (EFI_ERROR(sfs->OpenVolume(sfs, &root)) || root == NULL) {
    return 0;
  }
  EFI_FILE_PROTOCOL *boot_f = NULL;
  EFI_FILE_PROTOCOL *cfg_f = NULL;
  int ok = 0;
  if (!EFI_ERROR(root->Open(root, &boot_f, kStage2BootPath, EFI_FILE_MODE_READ, 0ULL)) && boot_f != NULL) {
    boot_f->Close(boot_f);
    if (!EFI_ERROR(root->Open(root, &cfg_f, kStage2ConfigPath, EFI_FILE_MODE_READ, 0ULL)) && cfg_f != NULL) {
      cfg_f->Close(cfg_f);
      ok = 1;
    }
  }
  root->Close(root);
  return ok;
}

static EFI_STATUS zsc_chainload_on_dp(EFI_HANDLE image_handle,
                                      EFI_SYSTEM_TABLE *st,
                                      const EFI_DEVICE_PATH_PROTOCOL *vol_dp,
                                      const CHAR16 *rel_path,
                                      size_t path_chars) {
  EFI_BOOT_SERVICES *bs = st->BootServices;
  size_t full_dp_size = 0u;
  if (zsc_dp_append_filepath(
          (const uint8_t *)vol_dp,
          ZSC_DP_MAX_WALK_BYTES,
          rel_path,
          path_chars,
          NULL,
          0u,
          &full_dp_size) != 0) {
    return EFI_INVALID_PARAMETER;
  }

  uint8_t *full_dp_buf = NULL;
  EFI_STATUS status = bs->AllocatePool(EFI_LOADER_DATA, (UINTN)full_dp_size, (void **)&full_dp_buf);
  if (EFI_ERROR(status) || full_dp_buf == NULL) {
    return EFI_OUT_OF_RESOURCES;
  }

  if (zsc_dp_append_filepath(
          (const uint8_t *)vol_dp,
          ZSC_DP_MAX_WALK_BYTES,
          rel_path,
          path_chars,
          full_dp_buf,
          full_dp_size,
          &full_dp_size) != 0) {
    bs->FreePool(full_dp_buf);
    return EFI_INVALID_PARAMETER;
  }

  EFI_HANDLE child = NULL;
  status = bs->LoadImage(0u, image_handle, (EFI_DEVICE_PATH_PROTOCOL *)full_dp_buf, NULL, 0u, &child);
  bs->FreePool(full_dp_buf);
  if (EFI_ERROR(status)) {
    if (child != NULL && bs->UnloadImage != NULL) {
      bs->UnloadImage(child);
    }
    return status;
  }

  UINTN exit_data_size = 0u;
  CHAR16 *exit_data = NULL;
  status = bs->StartImage(child, &exit_data_size, &exit_data);
  if (exit_data != NULL) {
    bs->FreePool(exit_data);
  }
  return status;
}

static EFI_BLOCK_IO_PROTOCOL *zsc_find_slice_block_io(EFI_BOOT_SERVICES *bs, EFI_HANDLE fs_handle) {
  EFI_BLOCK_IO_PROTOCOL *blk = NULL;
  if (fs_handle != NULL &&
      !EFI_ERROR(bs->HandleProtocol(fs_handle, &gEfiBlockIoProtocolGuid, (void **)&blk)) &&
      blk != NULL && blk->Media != NULL) {
    return blk;
  }

  EFI_HANDLE *blk_handles = NULL;
  UINTN blk_count = 0u;
  if (EFI_ERROR(bs->LocateHandleBuffer(
          EFI_LOCATE_BY_PROTOCOL,
          &gEfiBlockIoProtocolGuid,
          NULL,
          &blk_count,
          &blk_handles)) ||
      blk_handles == NULL) {
    return NULL;
  }

  EFI_BLOCK_IO_PROTOCOL *found = NULL;
  for (UINTN i = 0; i < blk_count; ++i) {
    EFI_DEVICE_PATH_PROTOCOL *dp = NULL;
    if (EFI_ERROR(bs->HandleProtocol(blk_handles[i], &gEfiDevicePathProtocolGuid, (void **)&dp)) || dp == NULL) {
      continue;
    }
    if (!zsc_dp_has_block_slice_guid((const uint8_t *)dp, ZSC_DP_MAX_WALK_BYTES)) {
      continue;
    }
    EFI_BLOCK_IO_PROTOCOL *cand = NULL;
    if (!EFI_ERROR(bs->HandleProtocol(blk_handles[i], &gEfiBlockIoProtocolGuid, (void **)&cand)) &&
        cand != NULL && cand->Media != NULL) {
      found = cand;
      break;
    }
  }
  bs->FreePool(blk_handles);
  return found;
}

static uint8_t *zsc_alloc_4k_aligned(EFI_BOOT_SERVICES *bs, size_t size, void **out_raw_alloc) {
  if (bs == NULL || out_raw_alloc == NULL || size == 0u) {
    return NULL;
  }
  void *raw = NULL;
  if (EFI_ERROR(bs->AllocatePool(EFI_LOADER_DATA, (UINTN)(size + 4096u), &raw)) || raw == NULL) {
    *out_raw_alloc = NULL;
    return NULL;
  }
  *out_raw_alloc = raw;
  uintptr_t addr = (uintptr_t)raw;
  addr = (addr + 4095u) & ~(uintptr_t)4095u;
  return (uint8_t *)addr;
}

typedef enum {
  ZSC_ONESHOT_NONE = 0,          /* All-zero, invalid, or read failed */
  ZSC_ONESHOT_ARMED_CLEARED = 1, /* Valid ZIZ1SHOT found, zeroed, flushed, and readback verified */
  ZSC_ONESHOT_CLEAR_FAILED = 2   /* Valid ZIZ1SHOT found, but RO/write/flush/readback-zero failed */
} ZscOneshotState;

static ZscOneshotState zsc_probe_and_clear_oneshot(EFI_SYSTEM_TABLE *st,
                                                   EFI_BLOCK_IO_PROTOCOL *blk) {
  if (st == NULL || st->BootServices == NULL || blk == NULL ||
      blk->Media == NULL || blk->ReadBlocks == NULL) {
    return ZSC_ONESHOT_NONE;
  }
  EFI_BOOT_SERVICES *bs = st->BootServices;

  uint64_t lba = 0ULL;
  uint64_t blocks = 0ULL;
  if (zsc_oneshot_block_geometry(blk->Media->BlockSize, blk->Media->LastBlock, &lba, &blocks) != 0) {
    zsc_log(st, L"ZizhanSliceChain: unsupported slice block geometry for oneshot probe\r\n");
    return ZSC_ONESHOT_NONE;
  }

  void *raw_buf = NULL;
  uint8_t *buf = zsc_alloc_4k_aligned(bs, ZSC_ONESHOT_BLOCK_BYTES, &raw_buf);
  if (buf == NULL) {
    return ZSC_ONESHOT_NONE;
  }

  zsc_bytes_fill(buf, 0u, ZSC_ONESHOT_BLOCK_BYTES);
  EFI_STATUS status = blk->ReadBlocks(
      blk,
      blk->Media->MediaId,
      lba,
      (UINTN)ZSC_ONESHOT_BLOCK_BYTES,
      buf);
  if (EFI_ERROR(status)) {
    bs->FreePool(raw_buf);
    zsc_log(st, L"ZizhanSliceChain: oneshot ReadBlocks failed\r\n");
    return ZSC_ONESHOT_NONE;
  }

  uint32_t flags = 0u;
  uint64_t seq = 0ULL;
  if (!zsc_oneshot_validate(buf, ZSC_ONESHOT_BLOCK_BYTES, &flags, &seq)) {
    bs->FreePool(raw_buf);
    return ZSC_ONESHOT_NONE;
  }

  zsc_log(st, L"ZizhanSliceChain: ZIZ1SHOT hit! Clearing [4096..8192) before jump...\r\n");
  if (blk->Media->ReadOnly || blk->WriteBlocks == NULL || blk->FlushBlocks == NULL) {
    bs->FreePool(raw_buf);
    zsc_log(st, L"ZizhanSliceChain: ERROR slice is read-only or lacks WriteBlocks/FlushBlocks\r\n");
    return ZSC_ONESHOT_CLEAR_FAILED;
  }

  /* Write 4096 zero bytes to clear one-shot trigger before jumping. */
  zsc_bytes_fill(buf, 0u, ZSC_ONESHOT_BLOCK_BYTES);
  status = blk->WriteBlocks(
      blk,
      blk->Media->MediaId,
      lba,
      (UINTN)ZSC_ONESHOT_BLOCK_BYTES,
      buf);
  if (EFI_ERROR(status)) {
    bs->FreePool(raw_buf);
    zsc_log(st, L"ZizhanSliceChain: ERROR oneshot WriteBlocks(zeros) failed\r\n");
    return ZSC_ONESHOT_CLEAR_FAILED;
  }

  status = blk->FlushBlocks(blk);
  if (EFI_ERROR(status)) {
    bs->FreePool(raw_buf);
    zsc_log(st, L"ZizhanSliceChain: ERROR oneshot FlushBlocks failed\r\n");
    return ZSC_ONESHOT_CLEAR_FAILED;
  }

  /* Poison buffer with non-zero sentinel, read back, and verify every byte is 0x00. */
  zsc_bytes_fill(buf, 0xA5u, ZSC_ONESHOT_BLOCK_BYTES);
  status = blk->ReadBlocks(
      blk,
      blk->Media->MediaId,
      lba,
      (UINTN)ZSC_ONESHOT_BLOCK_BYTES,
      buf);
  if (EFI_ERROR(status) || !zsc_buffer_is_all_zero(buf, ZSC_ONESHOT_BLOCK_BYTES)) {
    bs->FreePool(raw_buf);
    zsc_log(st, L"ZizhanSliceChain: ERROR oneshot read-back verify non-zero; refusing Stage-2\r\n");
    return ZSC_ONESHOT_CLEAR_FAILED;
  }

  bs->FreePool(raw_buf);
  zsc_log(st, L"ZizhanSliceChain: ZIZ1SHOT cleared and verified 0x00 (Clear-Before-Jump PASS)\r\n");
  return ZSC_ONESHOT_ARMED_CLEARED;
}

/*
 * Wait up to timeout_s seconds for any key press (including Volume Up/Down and
 * Power / SCAN_SUSPEND). Returns 1 if a key was pressed (boot Stage-2 iPadOS),
 * or 0 on timeout (boot Stage-1 AndroidHandoff.efi -> stock Android).
 */
static int zsc_wait_menu_keypress(EFI_SYSTEM_TABLE *st, uint32_t timeout_s) {
  if (st == NULL || st->BootServices == NULL) {
    return 0;
  }
  EFI_BOOT_SERVICES *bs = st->BootServices;

  zsc_log(st, L"\r\n=== Zizhan M4 Dualboot (Stage-1 ESP Chainloader) ===\r\n");
  zsc_log(st, L"Press ANY key / Volume / Power to boot iPadOS 18 (Stage-2 ESP).\r\n");
  zsc_log(st, L"Otherwise booting stock Android in: ");

  EFI_EVENT timer = NULL;
  int use_timer = 0;
  if (bs->CreateEvent != NULL && bs->SetTimer != NULL &&
      bs->WaitForEvent != NULL && bs->CloseEvent != NULL) {
    if (!EFI_ERROR(bs->CreateEvent(EFI_EVT_TIMER, EFI_TPL_CALLBACK, NULL, NULL, &timer)) &&
        timer != NULL) {
      if (!EFI_ERROR(bs->SetTimer(timer, EFI_TIMER_PERIODIC, EFI_TIMER_1S_100NS))) {
        use_timer = 1;
      } else {
        bs->CloseEvent(timer);
        timer = NULL;
      }
    }
  }

  int key_pressed = 0;
  uint32_t remaining = timeout_s;

  while (remaining > 0u && !key_pressed) {
    zsc_log_u32(st, remaining);
    zsc_log(st, L" ");

    /* Check if a key is already queued before waiting. */
    if (st->ConIn != NULL && st->ConIn->ReadKeyStroke != NULL) {
      EFI_INPUT_KEY key;
      if (!EFI_ERROR(st->ConIn->ReadKeyStroke(st->ConIn, &key))) {
        if (key.ScanCode != 0u || key.UnicodeChar != 0u || key.ScanCode == EFI_SCAN_SUSPEND ||
            key.ScanCode == EFI_SCAN_UP || key.ScanCode == EFI_SCAN_DOWN) {
          key_pressed = 1;
          break;
        }
      }
    }

    if (use_timer) {
      EFI_EVENT events[2];
      UINTN ev_count = 0u;
      UINTN signaled = 0u;
      events[ev_count++] = timer;
      if (st->ConIn != NULL && st->ConIn->WaitForKey != NULL) {
        events[ev_count++] = st->ConIn->WaitForKey;
      }
      EFI_STATUS wst = bs->WaitForEvent(ev_count, events, &signaled);
      if (EFI_ERROR(wst)) {
        break;
      }
      if (signaled == 0u) {
        --remaining;
      } else if (st->ConIn != NULL && st->ConIn->ReadKeyStroke != NULL) {
        EFI_INPUT_KEY key;
        if (!EFI_ERROR(st->ConIn->ReadKeyStroke(st->ConIn, &key))) {
          key_pressed = 1;
        }
      }
    } else if (bs->Stall != NULL) {
      for (uint32_t sub = 0u; sub < 10u && !key_pressed; ++sub) {
        bs->Stall(100000ULL);
        if (st->ConIn != NULL && st->ConIn->ReadKeyStroke != NULL) {
          EFI_INPUT_KEY key;
          if (!EFI_ERROR(st->ConIn->ReadKeyStroke(st->ConIn, &key))) {
            key_pressed = 1;
          }
        }
      }
      if (!key_pressed) {
        --remaining;
      }
    } else {
      break;
    }
  }

  if (use_timer && timer != NULL) {
    bs->SetTimer(timer, EFI_TIMER_CANCEL, 0ULL);
    bs->CloseEvent(timer);
  }

  zsc_log(st, L"\r\n");
  return key_pressed;
}

static EFI_STATUS zsc_boot_android_handoff(EFI_HANDLE image_handle,
                                           EFI_SYSTEM_TABLE *st,
                                           const EFI_DEVICE_PATH_PROTOCOL *stage1_dp) {
  if (stage1_dp == NULL) {
    zsc_log(st, L"ZizhanSliceChain: Stage-1 device path missing for AndroidHandoff.efi\r\n");
    return EFI_NOT_FOUND;
  }
  zsc_log(st, L"ZizhanSliceChain: chainloading Stage-1 \\EFI\\UniXNU\\AndroidHandoff.efi -> stock Android\r\n");
  const size_t path_chars = sizeof(kAndroidHandoffPath) / sizeof(kAndroidHandoffPath[0]);
  EFI_STATUS status = zsc_chainload_on_dp(image_handle, st, stage1_dp, kAndroidHandoffPath, path_chars);
  if (EFI_ERROR(status)) {
    zsc_log(st, L"ZizhanSliceChain: AndroidHandoff.efi chainload failed\r\n");
  }
  return status;
}

EFI_STATUS efi_main(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
  if (SystemTable == NULL || SystemTable->BootServices == NULL) {
    return EFI_INVALID_PARAMETER;
  }
  EFI_BOOT_SERVICES *bs = SystemTable->BootServices;

  /* Detect Mode B (M4 dual-boot) by checking for \EFI\UniXNU\AndroidHandoff.efi on Stage-1 volume. */
  int has_android_handoff = 0;
  EFI_DEVICE_PATH_PROTOCOL *stage1_dp = NULL;
  EFI_LOADED_IMAGE_PROTOCOL *loaded = NULL;
  if (!EFI_ERROR(bs->HandleProtocol(ImageHandle, &gEfiLoadedImageProtocolGuid, (void **)&loaded)) &&
      loaded != NULL && loaded->DeviceHandle != NULL) {
    EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *stage1_sfs = NULL;
    if (!EFI_ERROR(bs->HandleProtocol(loaded->DeviceHandle, &gEfiSimpleFileSystemProtocolGuid, (void **)&stage1_sfs)) &&
        stage1_sfs != NULL &&
        zsc_volume_has_file(stage1_sfs, kAndroidHandoffPath)) {
      if (!EFI_ERROR(bs->HandleProtocol(loaded->DeviceHandle, &gEfiDevicePathProtocolGuid, (void **)&stage1_dp)) &&
          stage1_dp != NULL) {
        has_android_handoff = 1;
      }
    }
  }

  EFI_HANDLE *handles = NULL;
  UINTN count = 0u;
  EFI_STATUS status = bs->LocateHandleBuffer(
      EFI_LOCATE_BY_PROTOCOL,
      &gEfiSimpleFileSystemProtocolGuid,
      NULL,
      &count,
      &handles);
  if (EFI_ERROR(status) || handles == NULL || count == 0u) {
    zsc_log(SystemTable, L"ZizhanSliceChain: no SimpleFileSystem handles\r\n");
    if (has_android_handoff) {
      return zsc_boot_android_handoff(ImageHandle, SystemTable, stage1_dp);
    }
    return EFI_NOT_FOUND;
  }

  EFI_HANDLE slice_handle = NULL;
  EFI_DEVICE_PATH_PROTOCOL *slice_dp = NULL;
  for (UINTN i = 0; i < count; ++i) {
    EFI_DEVICE_PATH_PROTOCOL *dp = NULL;
    if (EFI_ERROR(bs->HandleProtocol(handles[i], &gEfiDevicePathProtocolGuid, (void **)&dp)) || dp == NULL) {
      continue;
    }
    if (!zsc_dp_has_block_slice_guid((const uint8_t *)dp, ZSC_DP_MAX_WALK_BYTES)) {
      continue;
    }

    EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *sfs = NULL;
    if (EFI_ERROR(bs->HandleProtocol(handles[i], &gEfiSimpleFileSystemProtocolGuid, (void **)&sfs)) || sfs == NULL) {
      continue;
    }
    if (!zsc_volume_has_stage2_files(sfs)) {
      continue;
    }

    slice_handle = handles[i];
    slice_dp = dp;
    break;
  }
  bs->FreePool(handles);

  if (slice_handle == NULL || slice_dp == NULL) {
    zsc_log(SystemTable, L"ZizhanSliceChain: matching [[block_slice]] ESP not found\r\n");
    if (has_android_handoff) {
      return zsc_boot_android_handoff(ImageHandle, SystemTable, stage1_dp);
    }
    return EFI_NOT_FOUND;
  }

  EFI_BLOCK_IO_PROTOCOL *slice_blk = zsc_find_slice_block_io(bs, slice_handle);
  ZscOneshotState oneshot = ZSC_ONESHOT_NONE;
  if (slice_blk != NULL) {
    oneshot = zsc_probe_and_clear_oneshot(SystemTable, slice_blk);
  }

  if (has_android_handoff) {
    /* Mode B: M4 boot_b dual-boot with Clear-Before-Jump + 10s Android fallback menu. */
    if (oneshot == ZSC_ONESHOT_CLEAR_FAILED) {
      zsc_log(SystemTable, L"ZizhanSliceChain: Clear-Before-Jump failed; falling back to stock Android\r\n");
      return zsc_boot_android_handoff(ImageHandle, SystemTable, stage1_dp);
    }
    if (oneshot != ZSC_ONESHOT_ARMED_CLEARED) {
      if (!zsc_wait_menu_keypress(SystemTable, ZSC_DEFAULT_MENU_TIMEOUT_S)) {
        return zsc_boot_android_handoff(ImageHandle, SystemTable, stage1_dp);
      }
      zsc_log(SystemTable, L"ZizhanSliceChain: key pressed -> booting Stage-2 iPadOS\r\n");
    } else {
      zsc_log(SystemTable, L"ZizhanSliceChain: one-shot armed & cleared -> immediate 0s Stage-2 boot\r\n");
    }
  } else {
    /* Mode A: UAT-11 pure-RAM rehearsal shell (backward compatible direct Stage-2 chainload). */
    zsc_log(SystemTable, L"ZizhanSliceChain: Mode A (no AndroidHandoff.efi) -> direct Stage-2 boot\r\n");
  }

  zsc_log(SystemTable, L"ZizhanSliceChain: chainloading Stage-2 \\EFI\\BOOT\\BOOTAA64.EFI\r\n");
  const size_t s2_chars = sizeof(kStage2BootPath) / sizeof(kStage2BootPath[0]);
  status = zsc_chainload_on_dp(ImageHandle, SystemTable, slice_dp, kStage2BootPath, s2_chars);
  if (EFI_ERROR(status)) {
    zsc_log(SystemTable, L"ZizhanSliceChain: Stage-2 LoadImage/StartImage failed\r\n");
    if (has_android_handoff) {
      return zsc_boot_android_handoff(ImageHandle, SystemTable, stage1_dp);
    }
  }
  return status;
}

#endif /* ZIZHAN_SLICE_CHAIN_HOST_TEST */
