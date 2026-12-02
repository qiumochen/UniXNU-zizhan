"""Validate Pong loader inputs consumed by Darwin 22 and AppleImage4 5.0.0.

Missing optional identity/fuse/manifest inputs must remain missing. A software
loader cannot manufacture Apple hardware identity or prior-stage authorization.
"""
import hashlib
import json
import struct
import uuid
import xml.etree.ElementTree as ET


def parse_adt(blob):
    nodes = {}

    def read(at, parent, depth=0):
        if depth > 32 or at + 8 > len(blob):
            raise ValueError('Invalid ADT node extent/depth')
        count, children = struct.unpack_from('<II', blob, at)
        at += 8
        props = {}
        if count > 4096 or children > 4096:
            raise ValueError('Invalid ADT node counts')
        for _ in range(count):
            if at + 36 > len(blob):
                raise ValueError('Truncated ADT property')
            key, size = struct.unpack_from('<32sI', blob, at)
            key = key.rstrip(b'\0').decode('ascii')
            at += 36
            if not key or key in props or size > len(blob) - at:
                raise ValueError('Invalid/duplicate ADT property')
            props[key] = blob[at:at + size]
            at += (size + 3) & ~3
        name = props.get('name', b'')
        if not name.endswith(b'\0') or b'/' in name or b'\0' in name[:-1]:
            raise ValueError('Invalid ADT name')
        path = parent + '/' + name[:-1].decode('ascii') if depth else '/'
        if path in nodes:
            raise ValueError('Duplicate ADT path')
        nodes[path] = props
        for _ in range(children):
            at = read(at, path.rstrip('/'), depth + 1)
        return at

    if read(0, '') != len(blob):
        raise ValueError('Trailing/truncated ADT bytes')
    return nodes


def require_cpu_clusters(blob, cpu_count):
    """Refuse an AMP payload that lost its actual per-CPU E/P input."""
    nodes = parse_adt(blob)
    cpus = [props for path, props in nodes.items()
            if path.startswith('/cpus/') and props.get('device_type') == b'cpu\0']
    if len(cpus) != cpu_count:
        raise ValueError('AMP ADT CPU count differs from requested payload')
    for props in cpus:
        if props.get('cluster-type') not in (struct.pack('<I', ord('E')),
                                             struct.pack('<I', ord('P'))):
            raise ValueError('AMP ADT requires real E/P cluster-type on every CPU')
    return {'cpu_count': len(cpus), 'cluster_types': 'validated actual E/P properties'}


def audit_zizhan_hall(properties):
    """Validate the read-only SM8475 Hall input contract attached to pong-touch."""
    expected = {
        'tlmm-base': (8, 0x0f000000),
        'tlmm-size': (4, 0x200000),
        'gpio-offset': (4, 0x100000),
        'hall-gpio': (4, 62),
        'hall-active-low': (4, 1),
        'hall-debounce-ms': (4, 15),
    }
    for key, (size, value) in expected.items():
        raw = properties.get(key)
        if raw is None or len(raw) != size or int.from_bytes(raw, 'little') != value:
            raise ValueError('Invalid/missing Hall input property: ' + key)
    input_offset = 0x100000 + 62 * 0x1000 + 4
    if input_offset + 4 > expected['tlmm-size'][1]:
        raise ValueError('Hall input register is outside the mapped TLMM resource')
    return {'gpio': 62, 'active_low': True, 'debounce_ms': 15,
            'register_offset': input_offset, 'readonly': True}


def audit_zizhan_ipcc(raw):
    if len(raw) != 16 or struct.unpack('<QII', raw) != (0x0ed18000, 0x1000, 261):
        raise ValueError('Invalid zizhan IPCC receiver resources')
    return {'base': 0x0ed18000, 'bytes': 0x1000, 'gic_intid': 261}


_ZIZHAN_NOMAP_AND_STATIC_HAZARDS = (
    (0x80000000, 0x80600000), (0x80600000, 0x80640000),
    (0x80640000, 0x80800000),  # XBL RAMDUMP (non-WB Conv)
    (0x80800000, 0x80860000), (0x80860000, 0x80880000), (0x80880000, 0x808A0000),
    (0x808A0000, 0x808E0000), (0x808E0000, 0x808E4000), (0x808E4000, 0x808F4000),
    (0x80900000, 0x80B00000), (0x80B00000, 0x80C00000), (0x80C00000, 0x85200000),
    (0x85200000, 0x85700000), (0x85700000, 0x85E00000), (0x88000000, 0x89900000),
    (0x89900000, 0x8B900000), (0x8B900000, 0x8B910000), (0x8B910000, 0x8B91A000),
    (0x8B91A000, 0x8B91C000), (0x8BA00000, 0x8BB80000), (0x8BB80000, 0x8BBE0000),
    (0x8BBE0000, 0x8BC00000), (0x8BC00000, 0x9EE00000), (0x9EE00000, 0x9F500000),
    (0x9F500000, 0x9FD00000), (0x9FD00000, 0xA2E00000), (0xA6B80000, 0xA6E00000),
    (0xA6E00000, 0xA6E40000), (0xA6F00000, 0xA7000000),
    (0xA7000000, 0xA8000000),  # UEFI Core guard (FD / Stack / PageTables / RtData / 0xa75ff000 / region28)
    (0xB8000000, 0xBAB00000), (0xE0000000, 0xE0600000), (0xE0600000, 0xE0A00000),
    (0xE0A00000, 0xE0B00000), (0xE55F3000, 0xE55FC000), (0xE55FC000, 0xE5600000),
    (0xE5600000, 0xE5700000), (0xE8800000, 0xE8900000), (0xE8900000, 0xE9B00000),
    (0xE9B00000, 0xEA000000),
    (0xEA000000, 0xF4600000),   # Physical hole #1 (TZApps 166 MiB)
    (0x830000000, 0x840000000), # Gunyah HYP Reserved + physical holes #2/#3
)


def audit_zizhan_tier1(chosen):
    raw = chosen.get('zizhan-memory-tier1')
    if raw is None or len(raw) != 24:
        raise ValueError('zizhan-memory-tier1: expected 24-byte <QQQ> contract')
    version, guard_base, guard_bytes = struct.unpack('<QQQ', raw)
    if version not in (1, 2) or (guard_base, guard_bytes) != (0x880000000, 0x10000):
        raise ValueError('zizhan-memory-tier1: unexpected version or M3 high guard window')
    allowed = chosen.get('pong-allocatable-ram')
    if not allowed or len(allowed) % 16 != 0 or len(allowed) // 16 > 64:
        raise ValueError('zizhan-memory-tier1: invalid /chosen/pong-allocatable-ram payload')
    prev_end = 0
    total = 0
    low_banks = 0
    high_banks = 0
    for off in range(0, len(allowed), 16):
        base, size = struct.unpack_from('<QQ', allowed, off)
        end = base + size
        if size <= 0 or ((base | size) & 0x3fff) != 0:
            raise ValueError('zizhan-memory-tier1: unaligned or empty RAM bank')
        if version == 1:
            if base < 0x100000000 or end > 0x1000000000:
                raise ValueError('zizhan-memory-tier1: RAM bank outside [4 GiB, 64 GiB)')
            high_banks += 1
        else:
            in_low = 0x80000000 <= base and end <= 0x100000000
            in_high = 0x800000000 <= base and end <= 0x1000000000
            if not (in_low or in_high):
                raise ValueError('zizhan-memory-tier1: Tier 2 RAM bank outside [2 GiB, 4 GiB) U [32 GiB, 64 GiB)')
            if in_low:
                low_banks += 1
            else:
                high_banks += 1
        if base < prev_end:
            raise ValueError('zizhan-memory-tier1: unsorted or overlapping RAM banks')
        if max(base, guard_base) < min(end, guard_base + guard_bytes):
            raise ValueError('zizhan-memory-tier1: RAM bank overlaps M3 high magic guard')
        for hb, he in _ZIZHAN_NOMAP_AND_STATIC_HAZARDS:
            if max(base, hb) < min(end, he):
                raise ValueError(f'zizhan-memory-tier1: RAM bank [{base:#x}, {end:#x}) overlaps hazard [{hb:#x}, {he:#x})')
        prev_end = end
        total += size
    if version == 2 and (low_banks == 0 or high_banks == 0):
        raise ValueError('zizhan-memory-tier1: version=2 requires both <4 GiB and >=4 GiB RAM banks')
    return {'version': version, 'banks': len(allowed) // 16, 'bytes': total,
            'm3_high_guard_base': guard_base, 'm3_high_guard_bytes': guard_bytes}


def audit_adt(blob, *, require_manifest=True, boot_manifest=None):
    nodes = parse_adt(blob)
    touch = nodes.get('/arm-io/pong-touch')
    if touch and any(key.startswith('hall-') for key in touch):
        audit_zizhan_hall(touch)
    chosen = nodes['/chosen']
    if 'zizhan-ipcc-v1' in chosen:
        audit_zizhan_ipcc(chosen['zizhan-ipcc-v1'])
    tier1_audit = audit_zizhan_tier1(chosen) if 'zizhan-memory-tier1' in chosen else None
    manifest = nodes['/chosen/manifest-properties']

    def width(props, key, size, required=True):
        if key not in props:
            if required:
                raise ValueError('Missing loader property: ' + key)
            return
        if len(props[key]) != size:
            raise ValueError(f'{key}: expected {size} bytes')

    width(chosen, 'mix-n-match-prevention-status', 4)
    width(chosen, 'debug-enabled', 4)
    width(chosen, 'ephemeral-storage', 4, False)
    width(chosen, 'amfi-only-platform-code', 4, False)
    width(chosen, 'system-volume-auth-blob', 208, False)
    amfi_only_platform_code = False
    if 'amfi-only-platform-code' in chosen:
        if struct.unpack('<I', chosen['amfi-only-platform-code'])[0] != 1:
            raise ValueError('amfi-only-platform-code: expected Sheng strict-policy uint32 value 1')
        amfi_only_platform_code = True
    debug = struct.unpack('<I', chosen['debug-enabled'])[0]
    if debug not in (0, 1):
        raise ValueError('debug-enabled: expected explicit uint32 boolean')
    if chosen['mix-n-match-prevention-status'] != bytes(4):
        raise ValueError('Development loader has no prior Apple manifest chain')
    ephemeral = struct.unpack('<I', chosen['ephemeral-storage'])[0] if 'ephemeral-storage' in chosen else 0
    if ephemeral not in (0, 1):
        raise ValueError('ephemeral-storage: expected explicit uint32 boolean')
    memory_map = nodes['/chosen/memory-map']
    packed_ramdisk = 'PackedRAMDisk' in memory_map
    if packed_ramdisk != bool(ephemeral) or (packed_ramdisk and len(memory_map['PackedRAMDisk']) != 16):
        raise ValueError('PackedRAMDisk range and ephemeral-storage marker must appear together')
    if 'RAMDisk' in memory_map:
        raise ValueError('Pong scratch Data uses the PackedRAMDisk contract only')
    if chosen.get('crypto-hash-method') != b'sha2-384\0':
        raise ValueError('Expected SHA-384 loader digest policy')
    width(manifest, 'BNCH', 48)
    if manifest['BNCH'] == bytes(48):
        raise ValueError('Boot nonce digest must not be a zero placeholder')
    # The same runtime getter copies into fixed-size buffers. Check optional
    # properties too, so a future board addition cannot introduce EILSEQ.
    for key in ('certificate-production-status', 'certificate-security-mode',
                'effective-production-status-ap', 'effective-security-mode-ap',
                'internal-use-only-unit', 'research-enabled',
                'engineering-use-only-unit', 'factory-prerelease-global-trust',
                'chip-epoch', 'board-id', 'chip-id', 'security-domain', 'esdm-fuses'):
        width(chosen, key, 4, False)
    width(chosen, 'unique-chip-id', 8, False)
    # The chip initializer permits ENOENT under AMNM, but nonce initialization
    # at 0xfffffff00b870d4c..d68 does not. Audit every consumer, not just the first.
    width(chosen, 'boot-manifest-hash', 48, require_manifest)
    if chosen.get('boot-manifest-hash') == bytes(48):
        raise ValueError('Boot manifest digest must not be a zero placeholder')
    if boot_manifest is not None:
        if chosen.get('boot-manifest-hash') != hashlib.sha384(boot_manifest).digest():
            raise ValueError('DT boot manifest hash does not match the staged manifest')
        description = json.loads(boot_manifest)
        if (description.get('format') != 'pong-development-boot-manifest-v1' or
                description.get('apple_personalization') is not False):
            raise ValueError('Unexpected development boot manifest policy')
        if bool(debug) != description.get('development_debug', False):
            raise ValueError('DT debugger gate disagrees with boot manifest')
        if amfi_only_platform_code != description.get('amfi_only_platform_code', False):
            raise ValueError('DT AMFI policy disagrees with boot manifest')
        expected_auth_blob = description.get('system_volume_auth_blob_sha256')
        actual_auth_blob = chosen.get('system-volume-auth-blob')
        if (expected_auth_blob is None) != (actual_auth_blob is None):
            raise ValueError('DT system-volume-auth-blob disagrees with boot manifest')
        if actual_auth_blob is not None and hashlib.sha256(actual_auth_blob).hexdigest() != expected_auth_blob:
            raise ValueError('DT system-volume-auth-blob hash differs from boot manifest')
        expected_profile = description.get('memory_profile', 'baseline')
        actual_profile = (f"zizhan-tier{tier1_audit['version']}"
                          if tier1_audit is not None else 'baseline')
        if expected_profile != actual_profile:
            raise ValueError('DT memory profile disagrees with boot manifest')
        dev_args = {'pong_allow_unauthenticated_root=1', 'cs_enforcement_disable=1',
                    'cs_library_val_enable=0'}
        if dev_args.intersection(description.get('boot_args', '').split()) and not debug:
            raise ValueError('Development security options require /chosen/debug-enabled=1')
    if 'love' in manifest:
        value = manifest['love']
        if not 1 <= len(value) <= 64 or not value.endswith(b'\0'):
            raise ValueError('love: expected terminated string, at most 64 bytes')
    if 'apfs-preboot-uuid' in chosen:
        value = chosen['apfs-preboot-uuid']
        if len(value) != 37 or value[-1:] != b'\0':
            raise ValueError('apfs-preboot-uuid: expected UUID C string')
        uuid.UUID(value[:-1].decode('ascii'))
    for key in ('dram-base', 'dram-size', 'darwinboot-memory-size'):
        width(chosen, key, 8, key != 'darwinboot-memory-size')
    width(chosen, 'random-seed', 64)
    if 'root-matching' in chosen:
        value = chosen['root-matching']
        if not value.endswith(b'\0'):
            raise ValueError('root-matching must be terminated XML')
        try:
            xml = ET.fromstring(value[:-1])
        except ET.ParseError as error:
            raise ValueError('root-matching: malformed XML') from error
        values = list(xml)
        if (xml.tag != 'dict' or len(values) != 4 or
                values[0].text != 'IOProviderClass' or values[1].text != 'IOMedia' or
                values[2].text != 'IOPropertyMatch' or
                [v.tag for v in values] != ['key', 'string', 'key', 'dict']):
            raise ValueError('Unexpected root matching dictionary')
        match = list(values[3])
        if (len(match) != 2 or match[0].text != 'UUID' or
                [v.tag for v in match] != ['key', 'string']):
            raise ValueError('Root must select the installed APFS volume UUID')
        uuid.UUID(match[1].text)
    cpu_paths = [path for path in nodes
                 if path.rsplit('/', 1)[0] == '/cpus' and
                 path.rsplit('/', 1)[1].startswith('cpu') and
                 path.rsplit('/', 1)[1] != 'cpu-map']
    if cpu_paths != ['/cpus/cpu0']:
        raise ValueError('Pong single-core ADT must expose only /cpus/cpu0')
    cpu_phys_ids = set()
    boot_cpus = 0
    for path in cpu_paths:
        cpu = nodes[path]
        width(cpu, 'reg', 4)
        width(cpu, 'timebase-frequency', 4)
        if struct.unpack('<I', cpu['timebase-frequency'])[0] != 19200000:
            raise ValueError('Pong CNTV frequency must come from the SM8475 DT')
        phys_id = struct.unpack('<I', cpu['reg'])[0]
        if phys_id in cpu_phys_ids:
            raise ValueError('Duplicate Pong MPIDR affinity in /cpus')
        cpu_phys_ids.add(phys_id)
        if cpu.get('state') == b'running\0':
            boot_cpus += 1
    if boot_cpus != 1 or struct.unpack('<I', nodes['/cpus/cpu0']['reg'])[0] != 0:
        raise ValueError('Pong ADT must mark CPU0 as its unique running boot CPU')
    summary = {'status': 'PASS', 'nodes': len(nodes),
            'adt_sha256': hashlib.sha256(blob).hexdigest(),
            'nonce_digest_bytes': 48, 'nonce_scope': 'development image',
            'prior_manifest_required': require_manifest,
            'manifest_content_verified': boot_manifest is not None,
            'development_debug': bool(debug),
            'amfi_only_platform_code': amfi_only_platform_code,
            'packed_data_ramdisk': packed_ramdisk,
            'system_volume_auth_blob_bytes': len(chosen['system-volume-auth-blob']) if 'system-volume-auth-blob' in chosen else 0,
            'cpu_count': 1,
            'optional_identity_inputs': sorted(set(chosen) & {
                'unique-chip-id', 'chip-id', 'board-id', 'boot-manifest-hash'}),
            'checks': ['ADT structure', 'Image4 mandatory inputs',
                       'optional getter buffer widths', 'root match XML/UUID',
                       'AMFI policy cell', '20G81 SystemVolume auth blob',
                       'DRAM cell widths', 'Pong timer cell', 'ephemeral Data RAMDisk range']}
    if tier1_audit is not None:
        summary['memory_profile'] = f"zizhan-tier{tier1_audit['version']}"
        summary['zizhan_tier1'] = tier1_audit
        if tier1_audit['version'] == 2:
            summary['zizhan_tier2'] = tier1_audit
    return summary
