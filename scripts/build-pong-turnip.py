#!/usr/bin/env python3
"""Cross-build the Darwin Turnip library for Pong's iOS16.6.1 userland.

Mesa must already contain the UniXNU Darwin backend patches. This compiles
the library only: it does not install an ICD, publish a GPU, run a workload,
generate shader packs, hash images or contact the phone.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import pong_paths

# Homebrew bison (3.x). macOS ships /usr/bin/bison 2.3, which cannot build Mesa's
# ir3_parser.y (-Werror -Wcounterexamples).
HOMEBREW_BISON_DIRS = ('/opt/homebrew/opt/bison/bin', '/usr/local/opt/bison/bin')
SYSTEM_BIN_DIRS = frozenset(('/usr/bin', '/bin', '/usr/sbin', '/sbin'))
DEFAULT_NINJA_JOBS = 4  # host-wide parallelism ceiling


def ninja_jobs(environ=None):
    """ninja -j value from PONG_NINJA_JOBS: default 4, never above 4, bad values fall back to 4."""
    raw = (os.environ if environ is None else environ).get('PONG_NINJA_JOBS', '')
    try:
        jobs = int(str(raw).strip())
    except ValueError:
        return str(DEFAULT_NINJA_JOBS)
    if jobs < 1 or jobs > DEFAULT_NINJA_JOBS:
        return str(DEFAULT_NINJA_JOBS)
    return str(jobs)


def build_path_entries(tools_directory, venv, executable=None):
    """Leading PATH entries for the Turnip build, most specific first.

    The venv (meson, mako) comes first so a Homebrew python3 passed as --tools-directory
    cannot shadow it. Then come the explicit tools, Homebrew bison and the directory of
    the running interpreter, all ahead of /usr/bin. A system interpreter directory is
    left out: promoting /usr/bin would put bison 2.3 ahead of the inherited Homebrew
    entries.
    """
    entries = [str(Path(venv) / 'bin'), str(tools_directory)]
    entries += [d for d in HOMEBREW_BISON_DIRS if Path(d).is_dir()]
    interpreter = str(Path(executable or sys.executable).parent)
    if interpreter not in SYSTEM_BIN_DIRS:
        entries.append(interpreter)
    entries.append(pong_paths.extra_path())
    if pong_paths.macports():
        entries.append('/opt/local/bin')
    seen, unique = set(), []
    for entry in entries:
        if entry and entry not in seen:
            seen.add(entry)
            unique.append(entry)
    return unique


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mesa', type=Path, required=True)
    p.add_argument('--abi-directory', type=Path, required=True)
    p.add_argument('--tools-directory', type=Path, required=True)
    p.add_argument('--venv', type=Path, required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--guest-build',choices=('20G81','22H374'),default='20G81')
    p.add_argument('--developer-dir', type=Path, default=pong_paths.developer_dir())
    a = p.parse_args()
    backend = a.mesa / 'src/freedreno/vulkan/tu_knl_darwin.cc'
    if 'MIN2(tu_get_system_heap_size(device), info->va_size)' not in backend.read_text():
        subprocess.run(['git', 'apply', str(ROOT / 'patches/mesa/0001-pong-scoped-gpu-heap.patch')],
                       cwd=a.mesa, check=True)
    if 'NativeAdrenoMethodSubmitBatch' not in backend.read_text():
        subprocess.run(['git','apply',str(ROOT/'patches/mesa/0003-pong-atomic-batches-and-fence-wait.patch')],cwd=a.mesa,check=True)
    copies = a.mesa / 'src/freedreno/vulkan/tu_clear_blit.cc'
    if 'reserve_buffer_copy_step' not in copies.read_text():
        subprocess.run(['git', 'apply', str(ROOT / 'patches/mesa/0004-pong-buffer-copy-allocation-errors.patch')],
                       cwd=a.mesa, check=True)
    os_misc = a.mesa / 'src/util/os_misc.c'
    if 'HAVE_SYSCONF && !DETECT_OS_APPLE' not in os_misc.read_text():
        subprocess.run(['git', 'apply', str(ROOT / 'patches/mesa/0005-zizhan-darwin-os-misc-sysctl.patch')],
                       cwd=a.mesa, check=True)
    if 'darwin_drain_for_pressure' not in backend.read_text():
        subprocess.run(['git', 'apply', str(ROOT / 'patches/mesa/0006-zizhan-darwin-bo-pressure-drain.patch')],
                       cwd=a.mesa, check=True)
    if 'darwin_pop_inflight_locked' not in backend.read_text():
        subprocess.run(['git', 'apply', str(ROOT / 'patches/mesa/0007-zizhan-darwin-submit-busy-retire-pop.patch')],
                       cwd=a.mesa, check=True)
    abi=a.abi_directory/'NativeAdrenoABI.h'
    if 'NativeAdrenoMethodSubmitBatch' not in abi.read_text():
        raise SystemExit('Use the Pong ABI header with negotiated 128-IB submissions: '+str(abi))
    out = a.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    minimum='18.0' if a.guest_build=='22H374' else '16.6.1'
    env = dict(os.environ, DEVELOPER_DIR=str(a.developer_dir),
               IPHONEOS_DEPLOYMENT_TARGET=minimum)
    env['PATH'] = pong_paths.path_with(*build_path_entries(a.tools_directory, a.venv))
    # Do not inherit another Vulkan/IR3 build's diagnostic or compiler knobs.
    for key in list(env):
        if key.startswith(('IR3_', 'FD_MESA_', 'NIR_', 'MESA_SHADER_', 'TU_')):
            del env[key]

    def sdk_read(*args):
        return subprocess.check_output(['xcrun', '--sdk', 'iphoneos', *args],
            env=env, text=True).strip()

    sdk = sdk_read('--show-sdk-path')
    flags = ['-target', 'arm64-apple-ios'+minimum, '-isysroot', sdk,
             '-fstack-protector-strong']
    cross = out/('pong-'+a.guest_build+'.cross')
    cross.write_text('[binaries]\n' + ''.join(
        name+' = '+repr(sdk_read('--find', tool))+'\n'
        for name, tool in [('c', 'clang'), ('cpp', 'clang++'), ('objc', 'clang'),
                           ('ar', 'ar'), ('strip', 'strip')]) +
        "pkg-config = '/usr/bin/false'\n"
        "[host_machine]\nsystem = 'darwin'\ncpu_family = 'aarch64'\n"
        "cpu = 'arm64'\nendian = 'little'\n"
        "[properties]\nneeds_exe_wrapper = true\n[built-in options]\n" +
        ''.join(key+' = '+repr(flags)+'\n' for key in
            ['c_args', 'cpp_args', 'objc_args', 'c_link_args', 'cpp_link_args',
             'objc_link_args']))
    env.update(CC=sdk_read('--find', 'clang'), CXX=sdk_read('--find', 'clang++'),
               CFLAGS='', CXXFLAGS='', CPPFLAGS='', LDFLAGS='')
    options = ['-Dgallium-drivers=', '-Dvulkan-drivers=freedreno',
        '-Dfreedreno-kmds=darwin', '-Dtu-darwin-abi-dir='+str(a.abi_directory.resolve()),
        '-Dplatforms=macos', '-Dglx=disabled', '-Degl=disabled', '-Dgbm=disabled',
        '-Dopengl=false', '-Dgles1=disabled', '-Dgles2=disabled', '-Dllvm=disabled',
        '-Dshared-glapi=disabled', '-Dxmlconfig=disabled', '-Dshader-cache=disabled',
        '-Dtools=', '-Dbuild-tests=false', '-Dvideo-codecs=', '-Dvulkan-layers=',
        '-Dlibunwind=disabled', '-Dlmsensors=disabled', '-Dvalgrind=disabled',
        '-Dexpat=disabled', '-Dzstd=disabled', '-Dbuildtype=release', '-Db_ndebug=true',
        # No raw offline variant pack is accepted or generated in this build.
        # Normal runtime IR3 compilation remains available; empty source ID
        # leaves the optional pack exporter inactive rather than relabelling it.
        '-Dtu-builtin-source-id=', '-Dtu-builtin-pack-header=']
    meson = str(a.venv/'bin/meson')
    command = ([meson, 'configure', str(out)] if (out/'build.ninja').exists()
        else [meson, 'setup', str(out), str(a.mesa.resolve()),
              '--wrap-mode=nodownload', '--cross-file', str(cross)]) + options
    with (out/'configure.log').open('w') as log:
        result = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise SystemExit('Turnip configure failed: '+str(out/'configure.log'))
    build = [pong_paths.tool('ninja', 'PONG_NINJA', ('/opt/local/bin/ninja',)), '-C', str(out), '-j'+ninja_jobs()]
    with (out/'build.log').open('w') as log:
        result = subprocess.run(build, env=env, stdout=log, stderr=subprocess.STDOUT)
    if result.returncode:
        raise SystemExit('Turnip build failed: '+str(out/'build.log'))
    library = out/'src/freedreno/vulkan/libvulkan_freedreno.dylib'
    (out/'build-report.json').write_text(json.dumps(dict(library=str(library),
        guest=a.guest_build,deployment=minimum, cpu_page_bytes=4096, chip_id='0x07030002',
        automatic_install=False, hardware_executed=False, commands=[command, build],
        image_verification='skipped by request'), indent=2)+'\n')
    print(library)


if __name__ == '__main__':
    main()
