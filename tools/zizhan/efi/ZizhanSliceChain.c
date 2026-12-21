/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/** @file
  Zizhan M4 Stage-1 -> Stage-2 [[block_slice]] UEFI chainloader.

  Freestanding C11 AArch64 UEFI application with zero external EDK2 headers.
  Enumerates all EFI_SIMPLE_FILE_SYSTEM_PROTOCOL handles, locates the volume
  whose EFI_DEVICE_PATH_PROTOCOL contains a MEDIA_VENDOR_DP node matching
  UNIXNU_BLOCK_SLICE_GUID and hosts both \EFI\BOOT\BOOTAA64.EFI and
  \EFI\UniXNU\unixnu.toml, then chainloads \EFI\BOOT\BOOTAA64.EFI via
  gBS->LoadImage + gBS->StartImage.

  Build (AArch64 PE32+ EFI_APPLICATION):
    clang --target=aarch64-unknown-windows -ffreestanding -fno-stack-protector \
      -fshort-wchar -mno-red-zone -O2 -nostdlib -fuse-ld=lld-link \
      -Wl,-entry:efi_main -Wl,-subsystem:efi_application \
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
  for (size_t i = 0; i < n; ++i) {
    dst[i] = src[i];
  }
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

#define EFI_SUCCESS            0ULL
#define EFI_ERROR_BIT          0x8000000000000000ULL
#define EFI_INVALID_PARAMETER  (EFI_ERROR_BIT | 2ULL)
#define EFI_OUT_OF_RESOURCES   (EFI_ERROR_BIT | 9ULL)
#define EFI_NOT_FOUND          (EFI_ERROR_BIT | 14ULL)
#define EFI_ERROR(s)           (((s) & EFI_ERROR_BIT) != 0ULL)

#define EFI_LOCATE_BY_PROTOCOL 2u
#define EFI_LOADER_DATA        2u
#define EFI_FILE_MODE_READ     0x0000000000000001ULL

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
  void       *CreateEvent;
  void       *SetTimer;
  void       *WaitForEvent;
  void       *SignalEvent;
  void       *CloseEvent;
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
  void       *Stall;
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
  void                             *ConIn;
  EFI_HANDLE                       ConsoleOutHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL  *ConOut;
  EFI_HANDLE                       StandardErrorHandle;
  EFI_SIMPLE_TEXT_OUTPUT_PROTOCOL  *StdErr;
  void                             *RuntimeServices;
  EFI_BOOT_SERVICES                *BootServices;
  UINTN                            NumberOfTableEntries;
  void                             *ConfigurationTable;
} EFI_SYSTEM_TABLE;

_Static_assert(sizeof(EFI_GUID) == 16, "EFI_GUID size");
_Static_assert(sizeof(EFI_TABLE_HEADER) == 24, "EFI_TABLE_HEADER size");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, ConOut) == 0x40, "ConOut offset");
_Static_assert(offsetof(EFI_SYSTEM_TABLE, BootServices) == 0x60, "BootServices offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, AllocatePool) == 0x40, "AllocatePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, FreePool) == 0x48, "FreePool offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, HandleProtocol) == 0x98, "HandleProtocol offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, LoadImage) == 0xC8, "LoadImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, StartImage) == 0xD0, "StartImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, UnloadImage) == 0xE0, "UnloadImage offset");
_Static_assert(offsetof(EFI_BOOT_SERVICES, LocateHandleBuffer) == 0x138, "LocateHandleBuffer offset");
_Static_assert(offsetof(EFI_SIMPLE_FILE_SYSTEM_PROTOCOL, OpenVolume) == 0x08, "OpenVolume offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Open) == 0x08, "File Open offset");
_Static_assert(offsetof(EFI_FILE_PROTOCOL, Close) == 0x10, "File Close offset");

static const EFI_GUID gEfiSimpleFileSystemProtocolGuid = {
  0x964e5b22u, 0x6459u, 0x11d2u,
  { 0x8eu, 0x39u, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static const EFI_GUID gEfiDevicePathProtocolGuid = {
  0x09576e91u, 0x6d3fu, 0x11d2u,
  { 0x8eu, 0x39u, 0x00u, 0xa0u, 0xc9u, 0x69u, 0x72u, 0x3bu }
};

static CHAR16 kStage2BootPath[] = L"\\EFI\\BOOT\\BOOTAA64.EFI";
static CHAR16 kStage2ConfigPath[] = L"\\EFI\\UniXNU\\unixnu.toml";

static void zsc_log(EFI_SYSTEM_TABLE *st, CHAR16 *msg) {
  if (st != NULL && st->ConOut != NULL && st->ConOut->OutputString != NULL) {
    st->ConOut->OutputString(st->ConOut, msg);
  }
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

EFI_STATUS efi_main(EFI_HANDLE ImageHandle, EFI_SYSTEM_TABLE *SystemTable) {
  if (SystemTable == NULL || SystemTable->BootServices == NULL) {
    return EFI_INVALID_PARAMETER;
  }
  EFI_BOOT_SERVICES *bs = SystemTable->BootServices;

  EFI_HANDLE *handles = NULL;
  UINTN count = 0;
  EFI_STATUS status = bs->LocateHandleBuffer(
      EFI_LOCATE_BY_PROTOCOL,
      &gEfiSimpleFileSystemProtocolGuid,
      NULL,
      &count,
      &handles);
  if (EFI_ERROR(status) || handles == NULL || count == 0u) {
    zsc_log(SystemTable, L"ZizhanSliceChain: no SimpleFileSystem handles\r\n");
    return EFI_NOT_FOUND;
  }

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

    const size_t path_chars = sizeof(kStage2BootPath) / sizeof(kStage2BootPath[0]);
    size_t full_dp_size = 0;
    if (zsc_dp_append_filepath(
            (const uint8_t *)dp,
            ZSC_DP_MAX_WALK_BYTES,
            kStage2BootPath,
            path_chars,
            NULL,
            0u,
            &full_dp_size) != 0) {
      continue;
    }

    uint8_t *full_dp_buf = NULL;
    status = bs->AllocatePool(EFI_LOADER_DATA, (UINTN)full_dp_size, (void **)&full_dp_buf);
    if (EFI_ERROR(status) || full_dp_buf == NULL) {
      bs->FreePool(handles);
      return EFI_OUT_OF_RESOURCES;
    }

    if (zsc_dp_append_filepath(
            (const uint8_t *)dp,
            ZSC_DP_MAX_WALK_BYTES,
            kStage2BootPath,
            path_chars,
            full_dp_buf,
            full_dp_size,
            &full_dp_size) != 0) {
      bs->FreePool(full_dp_buf);
      continue;
    }

    zsc_log(SystemTable, L"ZizhanSliceChain: chainloading Stage-2 \\EFI\\BOOT\\BOOTAA64.EFI\r\n");
    EFI_HANDLE child = NULL;
    status = bs->LoadImage(0u, ImageHandle, (EFI_DEVICE_PATH_PROTOCOL *)full_dp_buf, NULL, 0u, &child);
    bs->FreePool(full_dp_buf);
    bs->FreePool(handles);
    if (EFI_ERROR(status)) {
      if (child != NULL && bs->UnloadImage != NULL) {
        bs->UnloadImage(child);
      }
      zsc_log(SystemTable, L"ZizhanSliceChain: LoadImage failed\r\n");
      return status;
    }

    UINTN exit_data_size = 0;
    CHAR16 *exit_data = NULL;
    status = bs->StartImage(child, &exit_data_size, &exit_data);
    if (exit_data != NULL) {
      bs->FreePool(exit_data);
    }
    return status;
  }

  bs->FreePool(handles);
  zsc_log(SystemTable, L"ZizhanSliceChain: matching [[block_slice]] ESP not found\r\n");
  return EFI_NOT_FOUND;
}

#endif /* ZIZHAN_SLICE_CHAIN_HOST_TEST */
