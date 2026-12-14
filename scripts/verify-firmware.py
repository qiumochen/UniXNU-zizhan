#!/usr/bin/env python3
"""Check the generated FV header, required FFS modules and ARM64 PE images."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import uuid

import pefile

MODULES = {
    'UniXNU': '9b665204-a133-47a2-9396-9e2b370a4e25',
    'UniXNUDxe': '29b950cf-586d-49ea-9d71-f88645ccdaf6',
    'DarwinBoot': '1b64af87-8415-4b57-9b16-680d70913b9f',
    'PongBootMemoryDxe': '7b27b767-94a4-4a47-99dd-281f7c604faa',
}


def _write_text_atomic(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(text.encode('utf-8'))
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _parse_ffs_sections(payload):
    """Walk UEFI PI FFS sections; return (pe32_images, section_types)."""
    pe32_images = []
    section_types = []
    pos = 0
    while pos + 4 <= len(payload):
        raw_size = int.from_bytes(payload[pos:pos + 3], 'little')
        sec_type = payload[pos + 3]
        if raw_size == 0xffffff:
            if pos + 8 > len(payload):
                raise ValueError('Truncated extended FFS section header')
            sec_size = struct.unpack_from('<I', payload, pos + 4)[0]
            hdr_len = 8
        else:
            sec_size = raw_size
            hdr_len = 4
        if sec_size < hdr_len or pos + sec_size > len(payload):
            raise ValueError(f'Invalid FFS section size {sec_size} at +{pos}')
        section_types.append(sec_type)
        if sec_type == 0x10:  # EFI_SECTION_PE32
            pe32_images.append(payload[pos + hdr_len:pos + sec_size])
        pos = (pos + sec_size + 3) & ~3
    return pe32_images, section_types


def parse_fv(fv):
    if len(fv) < 56:
        raise ValueError('FV image shorter than 56-byte EFI_FIRMWARE_VOLUME_HEADER')
    if fv[40:44] != b'_FVH':
        raise ValueError('Invalid FV signature (expected _FVH)')
    fv_length = struct.unpack_from('<Q', fv, 32)[0]
    header_len = struct.unpack_from('<H', fv, 48)[0]
    ext_hdr_off = struct.unpack_from('<H', fv, 52)[0]
    if header_len < 56 or (header_len % 2) != 0 or fv_length < header_len or fv_length > len(fv):
        raise ValueError(f'Invalid FV header_len={header_len} or fv_length={fv_length} (actual={len(fv)})')
    if sum(struct.unpack('<' + 'H' * (header_len // 2), fv[:header_len])) & 0xffff != 0:
        raise ValueError('FV header checksum invalid')
    if ext_hdr_off:
        if ext_hdr_off < header_len or ext_hdr_off + 20 > fv_length:
            raise ValueError('Invalid FV extended header offset')
        ext_size = struct.unpack_from('<I', fv, ext_hdr_off + 16)[0]
        if ext_size < 20 or ext_hdr_off + ext_size > fv_length:
            raise ValueError('Invalid FV extended header size')
        at = (ext_hdr_off + ext_size + 7) & ~7
    else:
        at = (header_len + 7) & ~7

    files = {}
    while at + 24 <= fv_length and fv[at:at + 24] != b'\xff' * 24:
        attrs = fv[at + 19]
        large = bool(attrs & 0x01)
        size24 = int.from_bytes(fv[at + 20:at + 23], 'little')
        if large or size24 == 0xffffff:
            if at + 32 > fv_length:
                raise ValueError(f'Truncated FFS2 header at {at:#x}')
            hdr_len = 32
            size = struct.unpack_from('<Q', fv, at + 24)[0]
        else:
            hdr_len = 24
            size = size24
        if size < hdr_len or at + size > fv_length:
            raise ValueError(f'Invalid FFS file size {size} at {at:#x}')
        # EFI_FFS_FILE_HEADER header checksum covers header bytes excluding File checksum (byte 17) & State (byte 23).
        hdr = fv[at:at + hdr_len]
        hdr_sum = (sum(hdr) - hdr[17] - hdr[23]) & 0xff
        if hdr_sum != 0:
            raise ValueError(f'Invalid FFS header checksum at {at:#x}')
        guid = str(uuid.UUID(bytes_le=fv[at:at + 16]))
        if guid in files:
            raise ValueError(f'Duplicate FFS GUID in FV: {guid}')
        files[guid] = (at, hdr_len, size)
        at = (at + size + 7) & ~7
    return files


def verify_firmware_dir(root, modules=None):
    root = Path(root)
    modules = modules or MODULES
    fv = (root / 'FV/FVMAIN.Fv').read_bytes()
    files = parse_fv(fv)
    result = {}
    for name, guid in modules.items():
        raw = (root / 'AARCH64' / (name + '.efi')).read_bytes()
        pe = pefile.PE(data=raw)
        if pe.FILE_HEADER.Machine != 0xaa64:
            raise ValueError(f'{name}.efi is not ARM64 (Machine={pe.FILE_HEADER.Machine:#x})')
        expected_subsystem = 10 if name == 'UniXNU' else 11
        if pe.OPTIONAL_HEADER.Subsystem != expected_subsystem:
            raise ValueError(f'{name}.efi unexpected Subsystem={pe.OPTIONAL_HEADER.Subsystem}')
        if guid not in files:
            raise ValueError(f'Missing required FFS module {name} ({guid}) in FVMAIN.Fv')
        at, hdr_len, size = files[guid]
        payload = fv[at + hdr_len:at + size]
        pe32_images, section_types = _parse_ffs_sections(payload)
        if not section_types:
            raise ValueError(f'FFS module {name} ({guid}) contains no sections')
        if pe32_images:
            if raw not in pe32_images:
                raise ValueError(f'FFS module {name} ({guid}) embedded PE32 does not match AARCH64/{name}.efi')
        result[name] = {
            'machine': 'ARM64',
            'bytes': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest(),
            'fv_offset': hex(at),
            'ffs_bytes': size,
            'ffs_sha256': hashlib.sha256(fv[at:at + size]).hexdigest(),
            'pe32_verified': bool(pe32_images),
        }
    return {
        'fv_header_checksum_valid': True,
        'fv_sha256': hashlib.sha256(fv).hexdigest(),
        'fv_files': len(files),
        'modules': result,
        'hardware_tested': False,
    }


def main():
    workspace = Path(__file__).resolve().parents[2]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--build-root', type=Path,
                        default=workspace / 'Mu-Silicium/Build/pongPkg/RELEASE_CLANGPDB')
    args = parser.parse_args()
    try:
        report = verify_firmware_dir(args.build_root)
    except (ValueError, OSError, pefile.PEFormatError) as exc:
        raise SystemExit(str(exc)) from None
    out = (args.output_dir or workspace / 'UniXNU/out/pong/boot') / 'firmware-verification.json'
    _write_text_atomic(out, json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
