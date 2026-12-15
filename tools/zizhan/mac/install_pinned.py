#!/usr/bin/env python3
"""Install the SHNGROOT root image into one contiguous f2fs pinned file on a live Android /data.

zizhan keeps Android: instead of overwriting userdata from block 0 (Pong), the OS / SystemOS / Data
windows are written raw (below f2fs and dm-default-key) into the physical blocks of a pinned,
fallocated file. The SHNGROOT manifest goes into the file's first 4 KiB block; boot XNU with
`pong_shngroot_4k=<printed value>`. Window offsets in the manifest are relative to the userdata
partition, so the patched NativeUfs driver needs no extent tables.

usage: install_pinned.py --layout ufs-layout.json [--file /data/hackios/root.img] [--resume] [--map-only] [--only OS]
Runs on the Mac with the phone in Android (adb root via KernelSU `su`).
"""
import argparse, gzip, hashlib, json, os, re, shlex, struct, subprocess, sys, tempfile, time
from pathlib import Path

MIB = 1 << 20
SECTION = 2 * MIB                 # f2fs section; pinned allocation is section granular
CHUNK = 64 * MIB
MAX_MANIFEST_WINDOWS = 31         # (4064 - 24) // 128 == 31
DEV = '/dev/block/by-name/userdata'
PIN = '/data/local/tmp/pinalloc'
ADB = os.environ.get('ADB', '/opt/homebrew/bin/adb')
SHA256_RE = re.compile(r'^[0-9a-fA-F]{64}$')
SAFE_ANDROID_PATH_RE = re.compile(r'^/[A-Za-z0-9._/@:+-]+$')


def _validate_android_path(path, label):
    if not isinstance(path, str) or not SAFE_ANDROID_PATH_RE.fullmatch(path) or '..' in Path(path).parts:
        raise SystemExit(f'unsafe Android path for {label}: {path!r}')
    return path


def _atomic_write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(obj, fh, indent=1)
            fh.flush()
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def su(cmd, data=None, check=True, timeout=600):
    try:
        r = subprocess.run([ADB, 'shell', '-T', f'su -c {shlex.quote(cmd)}'],
                           input=data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SystemExit(f'device command failed ({type(exc).__name__}): {cmd}\n{exc}')
    out = r.stdout.decode(errors='replace')
    if check and r.returncode:
        raise SystemExit(f'device command failed ({r.returncode}): {cmd}\n{out}{r.stderr.decode(errors="replace")}')
    return out


def extents(path):
    qpath = shlex.quote(_validate_android_path(path, 'extents'))
    out = su(f'{PIN} map {qpath}')
    ext = [tuple(map(int, l.split()[1:5])) for l in out.splitlines() if l.startswith('EXT ')]
    if not ext:
        raise SystemExit(f'no extents for {path}:\n{out}')
    return ext


def contiguous(ext, size):
    """Return the physical start if the file is one physically contiguous run covering size."""
    if not ext or size <= 0:
        return None
    pos, phys0 = 0, ext[0][1]
    for logical, physical, length, flags in ext:
        if length <= 0 or logical != pos or physical != phys0 + logical:
            return None
        pos += length
    return phys0 if pos >= size else None


def validate_layout(layout, file_bytes, only=()):
    """Strict pre-write validation of layout geometry, alignment, overlap, names, and hashes."""
    if not isinstance(layout, dict):
        raise SystemExit('invalid layout: top-level JSON must be an object')
    image_bytes = layout.get('image_bytes')
    if not isinstance(image_bytes, int) or isinstance(image_bytes, bool) or image_bytes <= 0:
        raise SystemExit(f'invalid layout image_bytes: {image_bytes!r}')
    windows = layout.get('windows')
    if not isinstance(windows, list) or not (1 <= len(windows) <= MAX_MANIFEST_WINDOWS):
        raise SystemExit(f'layout windows count must be 1..{MAX_MANIFEST_WINDOWS}')
    names = set()
    spans = []
    for i, w in enumerate(windows):
        if not isinstance(w, dict):
            raise SystemExit(f'window[{i}] must be an object')
        name = w.get('name')
        if not isinstance(name, str) or not name or len(name.encode('utf-8')) > 32:
            raise SystemExit(f'invalid window[{i}] name: {name!r}')
        if name in names:
            raise SystemExit(f'duplicate window name: {name!r}')
        names.add(name)
        off = w.get('offset')
        sz = w.get('size')
        sha = w.get('sha256')
        if (not isinstance(off, int) or isinstance(off, bool) or
                not isinstance(sz, int) or isinstance(sz, bool)):
            raise SystemExit(f'window {name}: offset/size must be integers')
        if off < MIB or off % MIB != 0:
            raise SystemExit(f'window {name}: offset {off:#x} must be >= 1 MiB and 1 MiB aligned')
        if sz <= 0 or sz % 4096 != 0:
            raise SystemExit(f'window {name}: size {sz} must be > 0 and 4096-byte aligned')
        if off + sz > file_bytes:
            raise SystemExit(f'window {name}: falls outside the pinned file ({off + sz} > {file_bytes})')
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            raise SystemExit(f'window {name}: invalid sha256 {sha!r}')
        spans.append((off, off + sz, name))
    spans.sort(key=lambda x: x[0])
    for prev, cur in zip(spans, spans[1:]):
        if prev[1] > cur[0]:
            raise SystemExit(f'overlapping windows: {prev[2]} [{prev[0]:#x},{prev[1]:#x}) vs {cur[2]} [{cur[0]:#x},{cur[1]:#x})')
    if only:
        unknown = [n for n in only if n not in names]
        if unknown:
            raise SystemExit(f'--only specifies unknown window(s): {", ".join(unknown)}')
    return windows


def verify_source_window(w):
    """Read-only pre-write check that the local window image matches declared size and sha256."""
    img_raw = w.get('image')
    if not isinstance(img_raw, str) or not img_raw:
        raise SystemExit(f"{w['name']}: missing or invalid source image path {img_raw!r}")
    img = Path(img_raw)
    size = w['size']
    if not img.is_file():
        raise SystemExit(f"{w['name']}: missing source image {img}")
    actual_size = img.stat().st_size
    if actual_size != size:
        raise SystemExit(f"{w['name']}: source image size {actual_size} != layout size {size}")
    h = hashlib.sha256()
    remaining = size
    with img.open('rb') as f:
        while remaining > 0:
            chunk = f.read(min(4 * MIB, remaining))
            if not chunk:
                raise SystemExit(f"{w['name']}: unexpected EOF hashing source image")
            h.update(chunk)
            remaining -= len(chunk)
    got = h.hexdigest().lower()
    want = w['sha256'].lower()
    if got != want:
        raise SystemExit(f"{w['name']}: source image sha256 mismatch want {want} got {got}")


def manifest(windows, base, file_bytes):
    if not (1 <= len(windows) <= MAX_MANIFEST_WINDOWS):
        raise SystemExit(f'manifest supports 1..{MAX_MANIFEST_WINDOWS} windows, got {len(windows)}')
    h = bytearray(4096)
    h[:8] = b'SHNGROOT'
    struct.pack_into('<IIQ', h, 8, 1, len(windows), base + file_bytes)
    for i, w in enumerate(windows):
        name_b = w['name'].encode('utf-8')
        if len(name_b) > 32 or not SHA256_RE.fullmatch(w['sha256']):
            raise SystemExit(f"invalid manifest entry for {w.get('name')!r}")
        struct.pack_into('<32sQQII32s40s', h, 24 + i * 128, name_b, base + w['offset'], w['size'],
                         512, 1, bytes.fromhex(w['sha256']), bytes(40))
    h[4064:] = hashlib.sha256(h[:4064]).digest()
    return bytes(h)


BOUNDS = None   # (first, end) byte range of the pinned file; nothing outside it is ever written


def write_region(phys, data, label):
    """Write bytes at a userdata byte offset (1 MiB aligned) and verify by reading back."""
    if not data or phys % MIB != 0 or len(data) % 4096 != 0:
        raise SystemExit(f'{label}: invalid write alignment/length phys={phys:#x} len={len(data)}')
    if not BOUNDS or phys < BOUNDS[0] or phys + len(data) > BOUNDS[1]:
        raise SystemExit(f'{label}: write [{phys:#x},{phys + len(data):#x}) outside bounds {BOUNDS}')
    want = hashlib.sha256(data).hexdigest()
    payload = gzip.compress(data, compresslevel=1)
    su(f'gzip -dc | dd of={DEV} bs=1048576 seek={phys // MIB} 2>/dev/null', payload)
    rb_out = su(f'sync; dd if={DEV} bs=4096 skip={phys // 4096} count={len(data) // 4096} 2>/dev/null | sha256sum')
    parts = rb_out.split()
    got = parts[0].lower() if parts else ''
    if not SHA256_RE.fullmatch(got):
        raise SystemExit(f'{label}: malformed readback sha256 output at {phys:#x}: {rb_out!r}')
    if got != want:
        raise SystemExit(f'{label}: readback mismatch at {phys:#x} want {want} got {got}')


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--layout', type=Path, required=True, help='ufs-layout.json from prepare-ipados18-ufs-layout.py')
    p.add_argument('--file', default='/data/hackios/root.img')
    p.add_argument('--spacer', default='/data/hackios-test/spacer.pin',
                   help='pinned filler allocated first so the root file lands in untouched, contiguous space')
    p.add_argument('--spacer-gib', type=int, default=40)
    p.add_argument('--state', type=Path, default=Path('install-pinned.json'))
    p.add_argument('--resume', action='store_true')
    p.add_argument('--map-only', action='store_true', help='allocate and map the file, write nothing')
    p.add_argument('--only', action='append', default=[],
                   help='write only these windows (e.g. --only OS after refresh_metal); the manifest is always rewritten')
    a = p.parse_args()

    _validate_android_path(a.file, '--file')
    _validate_android_path(a.spacer, '--spacer')
    if a.spacer_gib <= 0:
        raise SystemExit(f'--spacer-gib must be positive, got {a.spacer_gib}')

    try:
        layout = json.loads(a.layout.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f'failed to load layout {a.layout}: {exc}')
    if not isinstance(layout, dict):
        raise SystemExit('invalid layout: top-level JSON must be an object')
    image_bytes = layout.get('image_bytes')
    if not isinstance(image_bytes, int) or isinstance(image_bytes, bool) or image_bytes <= 0:
        raise SystemExit(f'invalid layout image_bytes: {image_bytes!r}')
    file_bytes = (image_bytes + SECTION - 1) // SECTION * SECTION
    windows = validate_layout(layout, file_bytes, only=a.only)

    if a.resume and a.state.exists():
        try:
            state = json.loads(a.state.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError) as exc:
            raise SystemExit(f'corrupt state file {a.state}: {exc}')
        if not isinstance(state, dict) or not isinstance(state.get('done'), dict):
            raise SystemExit(f'invalid state file schema: {a.state}')
        if state.get('file_bytes') not in (None, file_bytes):
            raise SystemExit(
                f"state file_bytes mismatch ({state.get('file_bytes')} != {file_bytes}); refusing to resume"
            )
        prev_file = state.get('file', '/data/hackios/root.img')
        if prev_file != a.file:
            raise SystemExit(f'state target file mismatch ({prev_file} != {a.file}); refusing to resume')
    else:
        state = {'done': {}}

    selected = [w for w in windows if not a.only or w['name'] in a.only]
    if not a.map_only:
        for w in selected:
            verify_source_window(w)

    qfile = shlex.quote(a.file)
    qspacer = shlex.quote(a.spacer)
    d = os.path.dirname(a.file)
    qd = shlex.quote(d)
    su(f'mkdir -p {qd} && chmod 700 {qd}')
    if su(f'ls {qfile} 2>/dev/null', check=False).strip():
        ext = extents(a.file)
    else:
        if not su(f'ls {qspacer} 2>/dev/null', check=False).strip():
            spacer_bytes = a.spacer_gib << 30
            sp_out = su(f'{PIN} create --allow-fragmented {qspacer} {spacer_bytes} || {PIN} create {qspacer} {spacer_bytes}')
            print(sp_out.splitlines()[0] if sp_out.splitlines() else '')
        out = su(f'{PIN} create {qfile} {file_bytes}')
        if out.startswith('ERR'):
            raise SystemExit(out)
        ext = extents(a.file)
    base = contiguous(ext, file_bytes)
    print(f'{a.file}: {len(ext)} extent(s), {file_bytes} bytes, base={base}')
    if base is None:
        raise SystemExit('root file is not one contiguous run; delete it, grow the spacer and retry')
    if base % MIB:
        raise SystemExit(f'base {base:#x} is not 1 MiB aligned')
    if state.get('base') not in (None, base):
        raise SystemExit(f'file moved since the last run ({state["base"]:#x} -> {base:#x}); refusing to resume')
    state['base'], state['file_bytes'] = base, file_bytes
    if a.file != '/data/hackios/root.img':
        state['file'] = a.file
    else:
        state.pop('file', None)
    global BOUNDS
    BOUNDS = (base, base + file_bytes)
    print(f'boot-arg: pong_shngroot_4k={base // 4096}')
    if a.map_only:
        return

    t0 = time.time()
    for w in selected:
        size, img = w['size'], Path(w['image'])
        with img.open('rb') as f:
            for off in range(0, size, CHUNK):
                key = f"{w['name']}:{off}"
                expected_len = min(CHUNK, size - off)
                f.seek(off)
                data = f.read(expected_len)
                if len(data) != expected_len:
                    raise SystemExit(f'{key}: short read {len(data)} != {expected_len}')
                chunk_sha = hashlib.sha256(data).hexdigest()
                if state['done'].get(key) == chunk_sha:
                    continue
                if state.get('manifest'):
                    state['manifest'] = False
                    _atomic_write_json(a.state, state)
                write_region(base + w['offset'] + off, data, key)
                state['done'][key] = chunk_sha
                state['manifest'] = False
                _atomic_write_json(a.state, state)
                done = off + len(data)
                print(f"{w['name']}: {done >> 20}/{size >> 20} MiB  ({time.time() - t0:.0f}s)", flush=True)
    if contiguous(extents(a.file), file_bytes) != base:
        raise SystemExit('root file moved during installation')
    write_region(base, manifest(windows, base, file_bytes), 'SHNGROOT')
    state['manifest'] = True
    _atomic_write_json(a.state, state)
    print(f'installed; boot with pong_shngroot_4k={base // 4096}')


if __name__ == '__main__':
    main()
