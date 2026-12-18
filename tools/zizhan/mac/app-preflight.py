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


SHA256_HEX_RE = re.compile(r'^[0-9a-fA-F]{64}$')
PINNED_PATH_RE = re.compile(r'^/data/hackios/[A-Za-z0-9_.-]+$')


def _load_json_object(path: Path, label: str) -> dict:
    try:
        obj = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f'Failed to read {label} JSON ({path.name}): {exc}') from exc
    if not isinstance(obj, dict):
        raise RuntimeError(f'{label} metadata must be a JSON object')
    return obj


def _require_int(obj: dict, key: str, label: str) -> int:
    val = obj.get(key)
    if not isinstance(val, int) or isinstance(val, bool):
        raise RuntimeError(f'{label}.{key} must be an integer')
    return val


def _validate_pinned_path(path: object, label: str) -> str:
    if not isinstance(path, str) or not PINNED_PATH_RE.fullmatch(path):
        raise RuntimeError(f'Unexpected pinned path for {label}')
    if path.rsplit('/', 1)[-1] in ('.', '..'):
        raise RuntimeError(f'Path traversal rejected for {label}')
    return path


def _parse_pinalloc_extents(mapping: str) -> list[tuple[int, int, int, int]]:
    extents: list[tuple[int, int, int, int]] = []
    for line in mapping.splitlines():
        if not line.startswith('EXT '):
            continue
        cols = line.split()
        if len(cols) < 5:
            raise RuntimeError('Pinned file geometry output is truncated')
        try:
            logical, physical, length, flags = (int(cols[1]), int(cols[2]), int(cols[3]), int(cols[4]))
        except ValueError as exc:
            raise RuntimeError('Pinned file geometry output is malformed') from exc
        if logical < 0 or physical < 0 or length <= 0 or flags < 0:
            raise RuntimeError('Pinned file geometry contains invalid extent bounds')
        extents.append((logical, physical, length, flags))
    return extents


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


def _validate_backup_inventory(backup_dir: Path) -> list[tuple[str, str, int, str]]:
    try:
        manifest_text = (backup_dir / 'manifest.tsv').read_text(encoding='utf-8')
        errors_text = (backup_dir / 'errors.txt').read_text(encoding='utf-8')
    except OSError as exc:
        raise RuntimeError(f'Backup inventory files missing or unreadable: {exc}') from exc
    records = _parse_backup_records(manifest_text)
    if not records or errors_text.strip():
        raise RuntimeError('Backup inventory is absent or records errors')
    for name, _device, size, digest in records:
        if (
            not name
            or name in ('.', '..')
            or '/' in name
            or '\\' in name
            or Path(name).name != name
            or size <= 0
            or not re.fullmatch(r'[0-9a-f]{64}', digest)
            or not ((backup_dir / (name + '.img.gz')).is_file() or (backup_dir / name).is_file())
        ):
            raise RuntimeError('Backup inventory is incomplete')
    return records


def _validate_trial_metadata(layout: dict, state: dict, klog: dict) -> tuple[list[dict], dict, str, str]:
    if state.get('manifest') is not True:
        raise RuntimeError('Selected trial is not recorded as installed')
    state_base = _require_int(state, 'base', 'state')
    state_file_bytes = _require_int(state, 'file_bytes', 'state')
    klog_base = _require_int(klog, 'base', 'klog')
    klog_bytes = _require_int(klog, 'bytes', 'klog')
    if state_file_bytes <= 0 or klog_bytes <= 0 or state_base < 0 or klog_base < 0:
        raise RuntimeError('Invalid pinned root/klog range')
    if state_base % 4096 != 0:
        raise RuntimeError('Pinned root base is not 4096-byte aligned')
    root_file = _validate_pinned_path(state.get('file', '/data/hackios/root.img'), 'state.file')
    klog_file = _validate_pinned_path(klog.get('file'), 'klog.file')
    if not (klog_base + klog_bytes <= state_base or state_base + state_file_bytes <= klog_base):
        raise RuntimeError('Pinned root/klog ranges overlap')

    windows = layout.get('windows')
    if not isinstance(windows, list) or not (1 <= len(windows) <= install.MAX_MANIFEST_WINDOWS):
        raise RuntimeError('Trial layout missing valid windows list')

    seen_names: set[str] = set()
    spans: list[tuple[int, int, str]] = []
    os_window: dict | None = None
    for idx, window in enumerate(windows):
        if not isinstance(window, dict):
            raise RuntimeError(f'Trial layout window[{idx}] must be a JSON object')
        w_name = window.get('name')
        if not isinstance(w_name, str) or not w_name or len(w_name.encode('utf-8')) > 32:
            raise RuntimeError(f'Trial layout window[{idx}] has invalid name')
        if w_name in seen_names:
            raise RuntimeError(f'Trial layout has duplicate window name: {w_name}')
        seen_names.add(w_name)
        w_off = _require_int(window, 'offset', f'window[{w_name}]')
        w_size = _require_int(window, 'size', f'window[{w_name}]')
        w_sha = window.get('sha256')
        if w_off < 4096 or w_off % 4096 != 0 or w_size <= 0 or w_size % 4096 != 0:
            raise RuntimeError(f'Window {w_name} offset/size is not valid and 4096-byte aligned')
        if w_off + w_size > state_file_bytes:
            raise RuntimeError(f'Window {w_name} exceeds pinned root file bounds')
        if not isinstance(w_sha, str) or not SHA256_HEX_RE.fullmatch(w_sha):
            raise RuntimeError(f'Window {w_name} has invalid sha256')
        spans.append((w_off, w_off + w_size, w_name))
        if w_name == 'OS':
            os_window = window

    spans.sort(key=lambda item: item[0])
    for prev, cur in zip(spans, spans[1:]):
        if prev[1] > cur[0]:
            raise RuntimeError(f'Trial layout windows overlap: {prev[2]} vs {cur[2]}')

    if os_window is None:
        raise RuntimeError('Trial layout missing OS window')
    os_img_raw = os_window.get('image')
    if not isinstance(os_img_raw, str) or not os_img_raw.strip():
        raise RuntimeError('OS window missing image path')
    if (state_base + os_window['offset']) % 4096 != 0:
        raise RuntimeError('OS window base/offset/size is not valid and 4096-byte aligned')

    done = state.get('done')
    if not isinstance(done, dict):
        raise RuntimeError('Installed state missing done chunk map')
    missing_chunks: list[str] = []
    bad_chunks: list[str] = []
    for off in range(0, os_window['size'], install.CHUNK):
        ckey = f'OS:{off}'
        cval = done.get(ckey)
        if cval is None:
            missing_chunks.append(ckey)
        elif not isinstance(cval, str) or not SHA256_HEX_RE.fullmatch(cval):
            bad_chunks.append(ckey)
    if missing_chunks:
        raise RuntimeError(f'Installed state missing OS chunk(s): {", ".join(missing_chunks[:5])}')
    if bad_chunks:
        raise RuntimeError(f'Installed state has malformed OS chunk hash(es): {", ".join(bad_chunks[:5])}')

    return windows, os_window, root_file, klog_file


def _verify_optional_trial_plan(trial_dir: Path) -> None:
    plan_path = trial_dir / 'prepared-only.json'
    if not plan_path.is_file():
        return
    plan = _load_json_object(plan_path, 'prepared-only')
    init_sha = plan.get('init_sha256')
    if isinstance(init_sha, str) and init_sha.strip():
        if not SHA256_HEX_RE.fullmatch(init_sha.strip()):
            raise RuntimeError('Trial prepared-only.json has invalid init_sha256')
        init_path = trial_dir / 'init'
        if not init_path.is_file():
            raise RuntimeError('Trial prepared-only.json records init_sha256 but init binary is missing')
        if sha(init_path) != init_sha.strip().lower():
            raise RuntimeError('Candidate init identity differs from prepared-only.json')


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
    layout = _load_json_object(trial / 'ufs-layout.json', 'ufs-layout')
    state = _load_json_object(trial / 'resume-install.json', 'resume-install')
    klog = _load_json_object(root / 'klog.json', 'klog')
    windows, os_window, root_file, klog_file = _validate_trial_metadata(layout, state, klog)
    if (sha(trial / 'libpong-ui.dylib') != args.expected_ui or
        sha(trial / 'wifi-service18') != args.expected_helper):
        raise RuntimeError('Candidate UI/helper identity differs')
    _verify_optional_trial_plan(trial)
    os_image_path = Path(os_window['image'])
    if not os_image_path.is_file():
        raise RuntimeError('Candidate OS image is missing')
    if os_image_path.stat().st_size != os_window['size']:
        raise RuntimeError(
            f"Candidate OS image size differs ({os_image_path.stat().st_size} != {os_window['size']})"
        )
    if sha(os_image_path) != os_window['sha256'].lower():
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
    records = _validate_backup_inventory(args.backup)
    for path, base, size in [(root_file, state['base'], state['file_bytes']),
                             (klog_file, klog['base'], klog['bytes'])]:
        mapping = remote(f'{install.PIN} map {path}')
        extents = _parse_pinalloc_extents(mapping)
        if not extents or install.contiguous(extents, size) != base:
            raise RuntimeError('Pinned file geometry changed')
    expected = install.manifest(windows, state['base'], state['file_bytes'])
    live = subprocess.check_output([install.ADB, 'exec-out',
            f"su -c 'dd if={install.DEV} bs=4096 skip={state['base'] // 4096} count=1 2>/dev/null'"], timeout=30)
    if len(live) != len(expected):
        raise RuntimeError(f'Installed manifest readback truncated ({len(live)} != {len(expected)} bytes)')
    if live != expected:
        raise RuntimeError('Installed manifest differs from selected trial')
    live_out = remote(
        f"dd if={install.DEV} bs=4096 "
        f"skip={(state['base'] + os_window['offset']) // 4096} "
        f"count={os_window['size'] // 4096} 2>/dev/null | sha256sum",
        240,
    ).split()
    live_sha = live_out[0].lower() if live_out else ''
    if not re.fullmatch(r'[0-9a-f]{64}', live_sha) or live_sha != os_window['sha256'].lower():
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
