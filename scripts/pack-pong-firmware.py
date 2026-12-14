#!/usr/bin/env python3
"""Pack locally extracted Pong firmware into the archive a CI run expects.

A local build reads the firmware straight out of the directories a phone
extraction produced. This script turns those directories into one zip with the
same layout, so the same inputs can be handed to a GitHub Actions run without
putting any firmware in Git.

Example, after extracting the phone's partitions:

    python3 scripts/pack-pong-firmware.py \
      --wifi ../private-inputs/pong-wifi-firmware \
      --audio ../private-inputs/pong-audio-inputs \
      --adreno730 out/ipados18/firmware/adreno730 \
      --adsp ../private-inputs/pong-power \
      --output ../private-inputs/pong-firmware.zip
"""
import argparse
import hashlib
import json
import os
import tempfile
import zipfile
from pathlib import Path

WIFI_REQUIRED = ('amss.bin', 'amss20.bin', 'm3.bin', 'regdb.bin')
ADRENO_REQUIRED = ('gmu_gen70000.bin', 'a730_sqe.fw', 'a730_zap.mdt', 'a730_zap.b01', 'a730_zap.b02')


def _is_safe_regular(base, path, output):
    if path.is_symlink():
        raise SystemExit('refusing to pack symlink: ' + str(path))
    if not path.is_file():
        return False
    resolved = path.resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        raise SystemExit('refusing to pack path outside source directory: ' + str(path)) from None
    if resolved == output:
        raise SystemExit('refusing to pack output archive into itself: ' + str(path))
    return True


def _sha256_file(path):
    h = hashlib.sha256()
    total = 0
    with path.open('rb') as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def check(base, names, note, output):
    for name in names:
        p = base / name
        if p.is_symlink():
            raise SystemExit('refusing to pack symlink: ' + str(p))
    missing = [name for name in names if not (base / name).is_file()]
    if missing:
        raise SystemExit('refusing to pack: ' + str(base) + ' is missing ' + ', '.join(missing) + ' (' + note + ')')
    for name in names:
        _is_safe_regular(base, base / name, output)
    empty = [name for name in names if (base / name).stat().st_size == 0]
    if empty:
        raise SystemExit('refusing to pack: empty file in ' + str(base) + ': ' + ', '.join(empty))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--wifi', type=Path, required=True, help='directory holding amss.bin, amss20.bin, m3.bin, regdb.bin and bdwlan*')
    parser.add_argument('--audio', type=Path, required=True, help='directory holding tfa98xx.cnt')
    parser.add_argument('--adreno730', type=Path, required=True, help='directory holding the Adreno 730 GMU/SQE/ZAP files')
    parser.add_argument('--adsp', type=Path, required=True, help='directory holding adsp.mbn')
    parser.add_argument('--output', type=Path, required=True, help='zip to write; the firmware itself stays local')
    args = parser.parse_args()
    wifi, audio = args.wifi.expanduser().resolve(), args.audio.expanduser().resolve()
    adreno, adsp = args.adreno730.expanduser().resolve(), args.adsp.expanduser().resolve()
    output = args.output.expanduser().resolve()
    check(wifi, WIFI_REQUIRED, 'the phone modem image/qca6490 files', output)
    check(adreno, ADRENO_REQUIRED, 'the phone vendor GPU firmware', output)
    check(audio, ('tfa98xx.cnt',), 'the phone vendor amplifier container', output)
    check(adsp, ('adsp.mbn',), 'the phone modem ADSP firmware', output)
    bdwlans = []
    for child in sorted(wifi.iterdir()):
        if child.name.startswith('bdwlan'):
            if _is_safe_regular(wifi, child, output):
                if child.stat().st_size == 0:
                    raise SystemExit('refusing to pack empty board data: ' + str(child))
                bdwlans.append(child)
    if not bdwlans:
        raise SystemExit('refusing to pack: ' + str(wifi) + ' has no non-empty bdwlan* board data')

    output.parent.mkdir(parents=True, exist_ok=True)
    groups = {'wifi': wifi, 'audio': audio, 'adreno730': adreno, 'power': adsp}
    written = []
    seen_arcnames = set()
    fd, tmp_name = tempfile.mkstemp(prefix=output.name + '.', suffix='.tmp', dir=str(output.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, 'w', zipfile.ZIP_DEFLATED) as archive:
            for group, base in groups.items():
                for source in sorted(base.rglob('*')):
                    if source.is_dir() and not source.is_symlink():
                        continue
                    if group == 'wifi' and source.name not in WIFI_REQUIRED and not source.name.startswith('bdwlan'):
                        continue
                    if group == 'power' and source.name != 'adsp.mbn':
                        continue
                    if group == 'audio' and source.name != 'tfa98xx.cnt':
                        continue
                    if group == 'adreno730' and source.name not in ADRENO_REQUIRED:
                        continue
                    if not _is_safe_regular(base, source, output):
                        continue
                    name = group + '/' + source.name
                    if name in seen_arcnames:
                        raise SystemExit('refusing to pack duplicate archive entry: ' + name + ' (' + str(source) + ')')
                    seen_arcnames.add(name)
                    file_sha, file_bytes = _sha256_file(source)
                    if file_bytes == 0:
                        raise SystemExit('refusing to pack empty file: ' + str(source))
                    archive.write(source, name)
                    written.append({'path': name, 'bytes': file_bytes, 'sha256': file_sha})
            archive.writestr('manifest.json', json.dumps({
                'device': 'Nothing Phone (2) / Pong / SM8475',
                'layout': 'wifi/, audio/, adreno730/, power/',
                'files': written,
                'note': 'Extracted from this phone. Do not commit the archive or its contents.',
            }, indent=2) + '\n')
        with tmp_path.open('rb') as f:
            os.fsync(f.fileno())
        os.replace(tmp_path, output)
    except BaseException:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise
    digest, total_bytes = _sha256_file(output)
    print(json.dumps({'archive': str(output), 'bytes': total_bytes,
                      'sha256': digest, 'files': len(written)}, indent=2))


if __name__ == '__main__':
    main()
