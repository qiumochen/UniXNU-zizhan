#!/usr/bin/env python3
"""Install a rebuilt SystemOS, relocating existing Data before committing SHNGROOT."""
import argparse
import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MIB = 1 << 20
sys.path.insert(0, str(ROOT / 'scripts'))
import pong_paths


def parse_shngroot(blob):
    if not isinstance(blob, (bytes, bytearray)) or len(blob) != 4096 or blob[:8] != b'SHNGROOT':
        raise ValueError('Invalid SHNGROOT header magic or length')
    count = struct.unpack_from('<I', blob, 12)[0]
    if count == 0 or count > 31 or 24 + count * 128 > len(blob):
        raise ValueError(f'Invalid SHNGROOT entry count: {count}')
    entries = {}
    for i in range(count):
        raw_name, offset, size = struct.unpack_from('<32sQQ', blob, 24 + i * 128)
        if b'\0' not in raw_name:
            raise ValueError('Unterminated SHNGROOT window name')
        name = raw_name.split(b'\0', 1)[0].decode('ascii')
        if not name or name in entries:
            raise ValueError(f'Invalid or duplicate SHNGROOT entry: {name!r}')
        entries[name] = (offset, size)
    return entries


def validate_replacement_layouts(old, new, shngroot_new_bytes=None):
    if not isinstance(old, dict) or not isinstance(new, dict):
        raise ValueError('Layouts must be JSON objects')
    if new.get('build') != '22H374':
        raise ValueError('Expected 22H374 layout build')
    if (old.get('partition_first_4k') != new.get('partition_first_4k') or
            old.get('partition_last_4k') != new.get('partition_last_4k')):
        raise ValueError('Partition 4K bounds changed between old and new layouts')
    new_list = new.get('windows') or []
    old_list = old.get('windows') or []
    new_names = [w.get('name') for w in new_list]
    old_names = [w.get('name') for w in old_list]
    if len(new_names) != len(set(new_names)) or set(new_names) != {'OS', 'SystemOS', 'Data'}:
        raise ValueError('New layout must contain unique OS, SystemOS and Data windows')
    if len(old_names) != len(set(old_names)) or set(old_names) != {'OS', 'SystemOS', 'Data'}:
        raise ValueError('Old layout must contain unique OS, SystemOS and Data windows')
    if old_list[0].get('name') != 'OS' or new_list[0].get('name') != 'OS':
        raise ValueError('First window must be OS')
    windows = {w['name']: w for w in new_list}
    before = {w['name']: w for w in old_list}
    if (before['OS'] != windows['OS'] or
            before['Data']['size'] != windows['Data']['size'] or
            before['Data']['volume_uuid'] != windows['Data']['volume_uuid']):
        raise ValueError('OS and Data identity must be preserved')
    partition_bytes = (new['partition_last_4k'] - new['partition_first_4k'] + 1) * 4096
    for w in new_list:
        off, sz = w['offset'], w['size']
        if not isinstance(off, int) or not isinstance(sz, int) or off < MIB or sz <= 0:
            raise ValueError(f'Invalid window bounds for {w["name"]}')
        if off % MIB or sz % 4096:
            raise ValueError(f'Unaligned window {w["name"]}')
        if off + sz > partition_bytes:
            raise ValueError(f'Window {w["name"]} exceeds userdata partition')
    ordered = sorted(new_list, key=lambda w: w['offset'])
    for prev, cur in zip(ordered, ordered[1:]):
        if prev['offset'] + prev['size'] > cur['offset']:
            raise ValueError(f'Windows overlap: {prev["name"]} and {cur["name"]}')
    src = before['Data']
    dst = windows['Data']
    system = windows['SystemOS']
    delta = dst['offset'] - src['offset']
    if delta < 0 or 0 < delta < 64 * MIB:
        raise ValueError('Keep Data in place or relocate it higher by at least 64 MiB')
    if src['offset'] % MIB or dst['offset'] % MIB or src['size'] % MIB or system['offset'] % MIB:
        raise ValueError('Data relocation and SystemOS offset must be 1 MiB aligned')
    if system['offset'] < windows['OS']['offset'] + windows['OS']['size']:
        raise ValueError('SystemOS overlaps OS window')
    if system['offset'] + system['size'] > dst['offset']:
        raise ValueError('SystemOS overlaps destination Data window')
    if shngroot_new_bytes is not None:
        parsed = parse_shngroot(shngroot_new_bytes)
        expected = {w['name']: (w['offset'], w['size']) for w in new_list}
        if parsed != expected:
            raise ValueError('shngroot-ipados18.bin entries disagree with new layout')
    return windows, before, delta


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--layout', type=Path, default=ROOT / 'out/ipados18/ufs/ufs-layout.json')
    p.add_argument('--old-installation', type=Path, default=ROOT / 'out/ipados18/install/installation.json')
    p.add_argument('--boot-image', type=Path, required=True)
    p.add_argument('--serial', required=True)
    p.add_argument('--port', type=int, default=5038)
    p.add_argument('--adb', type=Path, default=pong_paths.adb())
    p.add_argument('--output-dir', type=Path, default=ROOT / 'out/ipados18/install-systemos4')
    p.add_argument('--stream-compression', choices=('none', 'gzip'), default='none',
                   help='compress only the USB stream; leave the installed filesystem uncompressed')
    p.add_argument('--resume', action='store_true')
    a = p.parse_args()

    new = json.loads(a.layout.read_text())
    previous = json.loads(a.old_installation.read_text())
    if previous.get('state') != 'complete':
        raise SystemExit('The previous installation must have committed its directory')
    old = previous.get('layout', previous.get('new_layout'))
    if old is None:
        raise SystemExit('The previous installation has no completed layout')

    new_header_path = a.layout.parent / 'shngroot-ipados18.bin'
    if not new_header_path.is_file():
        raise SystemExit(f'Missing validated SHNGROOT header: {new_header_path}')
    new_header_bytes = new_header_path.read_bytes()
    try:
        windows, before, delta = validate_replacement_layouts(old, new, new_header_bytes)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None

    report = json.loads((a.boot_image.parent / 'PONG_BUILD_RESULT.json').read_text())
    if (not a.boot_image.is_file() or not report.get('build_complete') or
            report.get('profile') != 'Pong-iPadOS18-22H374-Darwin24' or
            (report.get('settings') or {}).get('XNU_OWNER_CACHE_VOLUME_UUID') != windows['SystemOS']['volume_uuid']):
        raise SystemExit('Build the matching SystemOS boot package first')

    system = windows['SystemOS']
    src = before['Data']
    dst = windows['Data']
    target = '/dev/block/by-name/userdata'
    if Path(system['image']).stat().st_size != system['size']:
        raise SystemExit('SystemOS input size changed')

    cmd = [str(a.adb), '-P', str(a.port), '-s', a.serial]

    def run(args, **kw):
        return subprocess.run(args, check=True, **kw)

    def shell(s):
        return run(cmd + ['shell', s], capture_output=True, text=True).stdout.strip()

    if run(cmd + ['get-state'], capture_output=True, text=True).stdout.strip() != 'recovery':
        raise SystemExit('Enter recovery first')
    if a.stream_compression == 'gzip':
        shell('command -v gzip >/dev/null && set -o pipefail')
    userdata_bytes = int(shell('blockdev --getsize64 ' + target))
    if (shell('readlink -f ' + target) != '/dev/block/sda13' or
            userdata_bytes != (new['partition_last_4k'] - new['partition_first_4k'] + 1) * 4096 or
            int(shell('cat /sys/class/block/sda13/start')) != new['partition_first_4k'] * 8):
        raise SystemExit('Pong userdata geometry differs')
    if (shell('ls /sys/class/block/sda13/holders') or
            any(l.split()[0] in (target, '/dev/block/sda13') for l in shell('cat /proc/mounts').splitlines())):
        raise SystemExit('userdata must have no active mounts or holders')
    if dst['offset'] + dst['size'] > userdata_bytes or system['offset'] + system['size'] > dst['offset']:
        raise SystemExit('Window bounds overlap or exceed userdata')

    a.output_dir.mkdir(parents=True, exist_ok=True)
    record = a.output_dir / 'replacement.json'
    if a.resume:
        state = json.loads(record.read_text())
        if state['new_layout'] != new or state['old_layout'] != old or state['serial'] != a.serial:
            raise SystemExit('Resume record differs')
        if state.get('state') == 'complete':
            print('Replacement already complete; refusing to rewrite SHNGROOT', flush=True)
            return
    else:
        if record.exists():
            raise SystemExit('Use --resume for an existing replacement')
        header = run(cmd + ['exec-out', 'dd', 'if=' + target, 'bs=4096', 'count=1', 'status=none'],
                     capture_output=True).stdout
        try:
            entries = parse_shngroot(header)
        except ValueError as exc:
            raise SystemExit('Missing or corrupt current SHNGROOT directory: ' + str(exc)) from None
        if entries != {w['name']: (w['offset'], w['size']) for w in old['windows']}:
            raise SystemExit('Current directory differs from the installed layout')
        (a.output_dir / 'shngroot-before.bin').write_bytes(header)
        state = dict(build='22H374', serial=a.serial, old_layout=old, new_layout=new,
                     data_moved=0 if delta else src['size'], data_relocated=bool(delta),
                     systemos_written=0,
                     state='relocating_data' if delta else 'writing_systemos',
                     stream_compression=a.stream_compression,
                     image_verification='skipped by request', image_readback=False)

    def save():
        temp = record.with_suffix('.next')
        with temp.open('w') as f:
            f.write(json.dumps(state, indent=2) + '\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, record)

    save()
    remote = '/tmp/pong-data-relocate.part'
    while state['data_moved'] < src['size']:
        amount = min(64 * MIB, src['size'] - state['data_moved'])
        relative = src['size'] - state['data_moved'] - amount
        read = (src['offset'] + relative) // MIB
        write = (dst['offset'] + relative) // MIB
        shell(f'dd if={target} of={remote} bs=1048576 skip={read} count={amount // MIB} status=none')
        if int(shell('stat -c %s ' + remote)) != amount:
            raise SystemExit('Data relocation encountered a short read')
        shell(f'dd if={remote} of={target} bs=1048576 seek={write} conv=notrunc,fsync status=none')
        state['data_moved'] += amount
        save()
        if state['data_moved'] % (512 * MIB) == 0:
            print(f'Data relocated: {state["data_moved"]}/{src["size"]}', flush=True)
    shell('rm -f ' + remote)
    state['state'] = 'writing_systemos'
    save()

    with Path(system['image']).open('rb', buffering=0) as f:
        f.seek(state['systemos_written'])
        while state['systemos_written'] < system['size']:
            amount = min(512 * MIB, system['size'] - state['systemos_written'])
            offset = system['offset'] + state['systemos_written']
            device_write = f'dd of={target} bs=1048576 seek={offset // MIB} conv=notrunc,fsync status=none'
            codec = zlib.compressobj(level=1, wbits=31) if a.stream_compression == 'gzip' else None
            if codec:
                device_write = 'set -o pipefail; gzip -dc | ' + device_write
            # exec-in uses the raw exec service: its process return code does not
            # provide shell-v2's remote command status. Use binary-safe shell-v2 and
            # require a device-side completion receipt after both pipeline stages.
            receipt = f'PONG_SYSTEMOS_WRITE_DONE_{offset}_{amount}'
            device_write += ' && printf "%s\\n" ' + receipt
            proc = subprocess.Popen(cmd + ['shell', '-T', device_write],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                left = amount
                while left:
                    data = f.read(min(8 * MIB, left))
                    if not data:
                        raise RuntimeError('Unexpected end of SystemOS input')
                    encoded = codec.compress(data) if codec else data
                    if encoded:
                        proc.stdin.write(encoded)
                    left -= len(data)
                if codec:
                    proc.stdin.write(codec.flush())
                proc.stdin.close()
                proc.stdin = None
                stdout, stderr = proc.communicate()
                if proc.returncode or stdout.strip() != receipt.encode():
                    raise RuntimeError('Device did not acknowledge the write: ' +
                                       stderr.decode(errors='replace') + ' ' +
                                       stdout.decode(errors='replace'))
            except BaseException:
                if proc.poll() is None:
                    proc.kill()
                proc.wait()
                raise
            state['systemos_written'] += amount
            state['device_write_receipts'] = state.get('device_write_receipts', 0) + 1
            save()
            print(f'SystemOS device acknowledged: {state["systemos_written"]}/{system["size"]}', flush=True)

    run(cmd + ['push', str(new_header_path), '/tmp/pong-systemos-header.bin'])
    if int(shell('stat -c %s /tmp/pong-systemos-header.bin')) != 4096:
        raise SystemExit('Pushed SHNGROOT header size mismatch on device')
    shell(f'dd if=/tmp/pong-systemos-header.bin of={target} bs=4096 count=1 conv=notrunc,fsync status=none && sync')
    state['state'] = 'complete'
    save()
    print('SystemOS replaced; existing 8 GiB Data preserved; directory committed last', flush=True)


if __name__ == '__main__':
    main()
