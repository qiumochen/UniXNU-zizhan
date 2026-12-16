#!/usr/bin/env python3
"""Read-only APP-01 prerequisites for an explicitly identified installed trial.

Do not infer the installed OS/UI from canonical prepared files. This checks
the pinned root/klog ranges, actual manifest and whole OS window against the
selected trial, and preserves the caller's expected UI/helper identities.
It never arms klog, boots a kernel or installs an image.
"""
import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

import install_pinned as install


ACTIVE_CONFLICT_MARKERS = (
    'bash cycle.sh',
    '/cycle.sh ',
    '/cycle-resume.sh ',
    '/when-back.sh ',
    'install_pinned.py --',
    'wifi-ui-next.py ',
    'post-replug-orchestrator.py',
    'run-wave-',
    'run-soak60.py',
    'usb-attach.py',
    'daily-use-regression.py',
)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _parse_battery_temperature(battery_text: str) -> int:
    for line in battery_text.splitlines():
        if line.strip().startswith('temperature:'):
            parts = line.split(':', 1)
            try:
                return int(parts[1].strip())
            except (IndexError, ValueError) as exc:
                raise RuntimeError('Battery temperature unreadable from dumpsys battery') from exc
    raise RuntimeError('Battery temperature missing from dumpsys battery')


def _parse_backup_records(manifest_text: str) -> list[tuple[str, str, int, str]]:
    records: list[tuple[str, str, int, str]] = []
    for raw_line in manifest_text.splitlines():
        if not raw_line.strip():
            continue
        cols = raw_line.split('\t')
        if len(cols) != 4:
            raise RuntimeError('Backup inventory is incomplete')
        name, device, size_s, digest = cols
        try:
            size = int(size_s)
        except ValueError as exc:
            raise RuntimeError('Backup inventory is incomplete') from exc
        records.append((name, device, size, digest))
    return records


def run(command, timeout=30):
    return subprocess.check_output(command, timeout=timeout).decode(errors='replace').strip()


def remote(command, timeout=30):
    return run([install.ADB, 'shell', '-T', f'su -c {shlex.quote(command)}'], timeout)


def sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(8 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--trial', required=True)
    parser.add_argument('--backup', required=True, type=Path)
    parser.add_argument('--expected-ui', required=True)
    parser.add_argument('--expected-helper', required=True)
    parser.add_argument('--out', required=True, type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.trial) or args.out.exists():
        parser.error('Use a safe trial name and fresh output')
    if not all(re.fullmatch(r'[0-9a-f]{64}', value)
               for value in (args.expected_ui, args.expected_helper)):
        parser.error('Require explicit SHA-256 identities from the reviewed candidate')
    root = Path(os.environ['ZIZHAN_SRC']).resolve()
    repo = Path(__file__).resolve().parents[3]
    trial = root / 'work/userland-22H374' / args.trial
    layout = json.loads((trial / 'ufs-layout.json').read_text())
    state = json.loads((trial / 'resume-install.json').read_text())
    klog = json.loads((root / 'klog.json').read_text())
    if not (isinstance(layout, dict) and isinstance(state, dict) and isinstance(klog, dict)):
        raise RuntimeError('Trial layout/state/klog metadata must be JSON objects')
    if state.get('manifest') is not True:
        raise RuntimeError('Selected trial is not recorded as installed')
    if (sha(trial / 'libpong-ui.dylib') != args.expected_ui or
        sha(trial / 'wifi-service18') != args.expected_helper):
        raise RuntimeError('Candidate UI/helper identity differs')
    windows = layout.get('windows')
    if not isinstance(windows, list):
        raise RuntimeError('Trial layout missing windows list')
    os_window = next((window for window in windows if isinstance(window, dict) and window.get('name') == 'OS'), None)
    if os_window is None:
        raise RuntimeError('Trial layout missing OS window')
    if sha(Path(os_window['image'])) != os_window['sha256']:
        raise RuntimeError('Candidate OS image differs')
    processes = run(['ps', '-axo', 'pid,command'])
    conflicts = [line for line in processes.splitlines() if any(marker in line for marker in ACTIVE_CONFLICT_MARKERS)]
    if conflicts:
        raise RuntimeError('Device cycle/writer exists; reconcile its result first')
    if (run([install.ADB, 'get-state']) != 'device' or
        run([install.ADB, 'shell', 'getprop', 'ro.product.device']) != 'zizhan' or
        run([install.ADB, 'shell', 'getprop', 'sys.boot_completed']) != '1'):
        raise RuntimeError('Target Android completion is not verified')
    battery = run([install.ADB, 'shell', 'dumpsys', 'battery'])
    temperature = _parse_battery_temperature(battery)
    # User requested unattended rounds without a cooling threshold. Retain
    # the actual reading for correlation, including sentinel/unknown values;
    # cycle deadline, identity, backup and return prerequisites still apply.
    records = _parse_backup_records((args.backup / 'manifest.tsv').read_text())
    if not records or (args.backup / 'errors.txt').read_text().strip():
        raise RuntimeError('Backup inventory is absent or records errors')
    for name, _device, size, digest in records:
        if (Path(name).name != name or size <= 0 or
            not re.fullmatch(r'[0-9a-f]{64}', digest) or
            not ((args.backup / (name + '.img.gz')).is_file() or (args.backup / name).is_file())):
            raise RuntimeError('Backup inventory is incomplete')
    if state['file_bytes'] <= 0 or klog['bytes'] <= 0 or state['base'] < 0 or klog['base'] < 0:
        raise RuntimeError('Invalid pinned root/klog range')
    if state['base'] % 4096 != 0:
        raise RuntimeError('Pinned root base is not 4096-byte aligned')
    root_file = state.get('file', '/data/hackios/root.img')
    for path, base, size in [(root_file, state['base'], state['file_bytes']),
                             (klog['file'], klog['base'], klog['bytes'])]:
        if not re.fullmatch(r'/data/hackios/[A-Za-z0-9_.-]+', path):
            raise RuntimeError('Unexpected pinned path')
        mapping = remote(f'{install.PIN} map {path}')
        extents = [tuple(map(int, line.split()[1:5])) for line in mapping.splitlines()
                   if line.startswith('EXT ')]
        if not extents or install.contiguous(extents, size) != base:
            raise RuntimeError('Pinned file geometry changed')
    if not (klog['base'] + klog['bytes'] <= state['base'] or
            state['base'] + state['file_bytes'] <= klog['base']):
        raise RuntimeError('Pinned root/klog ranges overlap')
    expected = install.manifest(windows, state['base'], state['file_bytes'])
    live = subprocess.check_output([install.ADB, 'exec-out',
            f"su -c 'dd if={install.DEV} bs=4096 skip={state['base'] // 4096} count=1 2>/dev/null'"], timeout=30)
    if live != expected:
        raise RuntimeError('Installed manifest differs from selected trial')
    if (os_window['size'] <= 0 or (state['base'] + os_window['offset']) % 4096 != 0 or
        os_window['size'] % 4096 != 0):
        raise RuntimeError('OS window base/offset/size is not valid and 4096-byte aligned')
    live_out = remote(
        f"dd if={install.DEV} bs=4096 "
        f"skip={(state['base'] + os_window['offset']) // 4096} "
        f"count={os_window['size'] // 4096} 2>/dev/null | sha256sum",
        240,
    ).split()
    live_sha = live_out[0] if live_out else ''
    if not re.fullmatch(r'[0-9a-f]{64}', live_sha) or live_sha != os_window['sha256']:
        raise RuntimeError('Whole installed OS differs from selected candidate')
    subprocess.run(['bash', str(repo / 'tools/zizhan/mac/usbkick.sh'), 'remember'],
                   check=True, timeout=30, stdout=subprocess.DEVNULL)
    result = {'result': 'PASS', 'observed_at': datetime.now().astimezone().isoformat(),
              'source_revision': run(['git', '-C', str(repo), 'rev-parse', 'HEAD']),
              'dirty': run(['git', '-C', str(repo), 'status', '--short']).splitlines(),
              'operational_os': args.trial, 'temperature_tenths_c': temperature,
              'backup_manifest_entries': len(records),
              'backup_scope': 'presence and recorded errors; not a fresh complete backup hash audit',
              'root_base': state['base'], 'root_bytes': state['file_bytes'], 'klog': klog,
              'manifest_sha256': hashlib.sha256(expected).hexdigest(),
              'os_sha256': live_sha, 'live_os_verified': True,
              'ui_sha256': args.expected_ui, 'helper_sha256': args.expected_helper,
              'device_writes': False}
    _atomic_write_text(args.out, json.dumps(result, indent=2) + '\n')
    print('PASS explicit installed trial, target, backup, ranges, manifest and whole OS')


if __name__ == '__main__':
    main()
