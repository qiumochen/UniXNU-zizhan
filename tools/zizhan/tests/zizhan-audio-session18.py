#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""zizhan F-03b / F-06: AVAudioSession policy hooks, compatibility-suite chime and HAL client diagnostics.

Static wiring checks on the sources that cannot be built without the iOS SDK (ui_compat18.c,
ZizhanCompatSuite.m, ZizhanAudioPlugIn.c, init's injection list), then the pure decision header under
ASan/UBSan (zizhan-audio-session18.c). No phone. ZIZHAN_HOST_NO_CC=1 skips only the compile step
on a host without a C compiler; CI always compiles."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def section(text: str, start: str, end: str) -> str:
    a = text.index(start)
    return text[a:text.index(end, a)]


def check_ui_compat() -> None:
    ui = read("userland/ui_compat18.c")
    assert '#include "zizhan-audio-session18.h"' in ui
    # WebKit GPU / mediaplaybackd process: early, minimal branch before any other per-process policy;
    # the injection switch and an empty plan (zizhan_longform_route=1) return before anything is installed.
    ctor = section(ui, "__attribute__((constructor)) static void pong_ui18_start(void)", "if(!strcmp(name,\"weatherd\"))")
    gpu = section(ctor, "if(zizhan_audio_is_media_route_daemon(name))", "\n    }\n")
    assert gpu.index('boot_option("zizhan_webkit_gpu_inject=0")') < \
        gpu.index("if(!zizhan_audio_session_policy(false)) {")
    assert '!zizhan_audio_session_plan(false)' in gpu
    assert "_dyld_register_func_for_add_image(zizhan_webkit_gpu_audio_image);" in gpu
    for forbidden in ("dup2", "zizhan_app_sandbox_compat_policy", "zizhan_cllocation", "zizhan_avcapture", "sysctlbyname"):
        assert forbidden not in gpu, forbidden
    # Installer: each hook group only when zizhan_audio_hook_plan asks for it (opt-outs install nothing).
    install = section(ui, "static bool zizhan_audio_session_policy(bool app_process) {", "static void zizhan_webkit_gpu_audio_image")
    assert install.count("method_setImplementation") == 0, "all replacements go through zizhan_avas_hook"
    hook = section(ui, "static bool zizhan_avas_hook(", "static bool zizhan_audio_session_policy(")
    assert hook.count("method_setImplementation") == 1
    plan_fn = section(ui, "static unsigned zizhan_audio_session_plan(bool app_process) {", "static bool zizhan_avas_hook(")
    assert 'boot_option("zizhan_voicechat_native=1")' in plan_fn and 'boot_option("zizhan_longform_route=1")' in plan_fn
    assert 'boot_option("zizhan_no_audio_retry=1")' in plan_fn
    groups = {
        "ZIZHAN_AVAS_HOOK_RECEIVER": ('"setMode:error:"', '"overrideOutputAudioPort:error:"'),
        "ZIZHAN_AVAS_HOOK_VOICE_MAP": ('"setCategory:mode:options:error:"', '"mode"', '"setCategory:error:"',
                                       '"setCategory:withOptions:error:"'),
        "ZIZHAN_AVAS_HOOK_ROUTE_SETTER": ('"setCategory:mode:routeSharingPolicy:options:error:"',),
        "ZIZHAN_AVAS_HOOK_ROUTE_GETTER": ('"routeSharingPolicy"',),
        "ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY": ('"setActive:error:"', '"setActive:withOptions:error:"'),
    }
    for flag, selectors in groups.items():
        start = install.rindex(f"if (plan & {flag}) {{")  # the hook block (VOICE_MAP also has an earlier flag store)
        block = install[start:install.index("\n    }\n", start)]
        for selector in selectors:
            assert selector in block, (flag, selector)
            assert install.count(selector) == 1, selector
    assert "static __thread unsigned gAudioActivateDepth;" in ui
    assert "gOrigBiliAvasSetActive" not in ui, "duplicate bili-only setActive swizzle must be removed"
    assert install.index("ZIZHAN_AVAS_HOOK_VOICE_MAP) {\n        /* Set before") < install.index("if (plan & ZIZHAN_AVAS_HOOK_RECEIVER)")
    assert "if (!plan) {" in install and "atomic_load(&gAudioHooksComplete)" in install
    assert "pthread_mutex_lock(&gAudioSessionInstallLock);" in install and "pthread_mutex_unlock(&gAudioSessionInstallLock);" in install
    # App processes install through the existing app-compat policy (no duplicate old hook block).
    compat = section(ui, "static void zizhan_app_sandbox_compat_policy(void) {", "static void zizhan_app_sandbox_image")
    assert "(void)zizhan_audio_session_policy(true);" in compat
    assert compat.count("setMode:error:") == 0, "old inline setMode hook must be gone"
    # Kernel receiver arming happens before the real setter (StartIO reads it when it arms the amps).
    prep = section(ui, "static id zizhan_avas_prepare_mode(", "static void zizhan_avas_undo_mode(")
    assert "*was = atomic_exchange(&gVoiceChatModeActive, now);" in prep
    assert prep.index("zizhan_audio_receiver_transition(*was, now)") < prep.index("zizhan_cam_ctl_write(cmd)") < \
        prep.index("return *mapped")
    # Gate A: the receiver state is atomic, a refused setter undoes its kernel change (only if no newer one).
    assert "static _Atomic bool gVoiceChatModeActive;" in ui
    assert "gVoiceChatModeActive =" not in ui, "plain stores to the shared receiver state"
    undo = section(ui, "static void zizhan_avas_undo_mode(", "static id zizhan_avas_nested_mode(")
    assert "atomic_compare_exchange_strong(&gVoiceChatModeActive, &expected, was)" in undo
    assert undo.index("atomic_compare_exchange_strong") < undo.index("zizhan_audio_receiver_rollback(was, now)")
    setmode = section(ui, "static BOOL zizhan_avas_set_mode(", "static BOOL zizhan_avas_override_port(")
    assert "__atomic_load_n(&gOrigAudioSetMode, __ATOMIC_ACQUIRE)" in setmode
    assert setmode.index("zizhan_avas_prepare_mode(") < setmode.index("orig)(self, _cmd, effective, err)")
    hook_fn = section(ui, "static bool zizhan_avas_hook(", "static bool zizhan_audio_session_policy(")
    assert hook_fn.index("__atomic_store_n(original, prev, __ATOMIC_RELEASE)") < hook_fn.index("method_setImplementation(m, replacement)")
    port = section(ui, "static BOOL zizhan_avas_override_port(", "static BOOL zizhan_avas_set_category_mode_options(")
    assert "zizhan_audio_receiver_cmd_for_port(atomic_load(&gVoiceChatModeActive), port)" in port
    assert "if (ok && !gAudioHookDepth) {" in port, "a refused override leaves the kernel route alone"
    for start, end, guard in (
            ("static BOOL zizhan_avas_set_mode(", "static BOOL zizhan_avas_override_port(", "if (!ok) {"),
            ("static BOOL zizhan_avas_set_category_mode_options(", "static BOOL zizhan_avas_set_category_mode_policy(",
             "if (!ok) {"),
            ("static BOOL zizhan_avas_set_category_mode_policy(", "static unsigned long zizhan_avas_route_policy(",
             "if (voice_hooks && !ok) {")):
        body = section(ui, start, end)
        rollback = section(body, guard, "\n    }\n")
        assert "zizhan_avas_undo_mode(m, was);" in rollback, start
        assert body.index("gAudioHookDepth--;") < body.index(guard), start
    policy = section(ui, "static BOOL zizhan_avas_set_category_mode_policy(", "static unsigned long zizhan_avas_route_policy(")
    assert 'zizhan_audio_effective_route_policy(policy, boot_option("zizhan_longform_route=1"))' in policy
    assert "effective_mode, effective_policy, options, err" in policy
    assert "const bool voice_hooks = atomic_load(&gAudioSessionVoiceHooks);" in policy and "if (voice_hooks) {" in policy, \
        "GPU process must not arm the kernel receiver"
    assert 'boot_option("zizhan_voicechat_native=1")' in ui
    # Reentrancy: AVFAudio's convenience setters forward to the full setter; only the outermost hooked call
    # decides, nested calls keep the session at Default without touching the kernel route.
    assert "static __thread unsigned gAudioHookDepth;" in ui
    for start, end in (("static BOOL zizhan_avas_set_mode(", "static BOOL zizhan_avas_override_port("),
                       ("static BOOL zizhan_avas_set_category_mode_options(", "static BOOL zizhan_avas_set_category_mode_policy("),
                       ("static BOOL zizhan_avas_set_category_mode_policy(", "static unsigned long zizhan_avas_route_policy(")):
        body = section(ui, start, end)
        nested = section(body, "if (gAudioHookDepth) {", "\n    }\n")
        assert "zizhan_avas_nested_mode(mode)" in nested and "zizhan_cam_ctl_write" not in nested, start
        assert body.index("if (gAudioHookDepth) {") < body.index("gAudioHookDepth++;") < body.index("gAudioHookDepth--;"), start
    for start, end in (("static BOOL zizhan_avas_set_category(", "static BOOL zizhan_avas_set_category_options("),
                       ("static BOOL zizhan_avas_set_category_options(", "static BOOL zizhan_avas_set_category_mode_options(")):
        body = section(ui, start, end)
        assert body.index("gAudioHookDepth++;") < body.index("gAudioHookDepth--;") and "zizhan_cam_ctl_write" not in body, start
    getter = section(ui, "static unsigned long zizhan_avas_route_policy(", "static id zizhan_avas_mode(")
    assert "zizhan_audio_reported_route_policy(actual" in getter
    # AVFAudio's own constants, so pointer comparisons in apps still match.
    assert '"AVAudioSessionModeVoiceChat" : "AVAudioSessionModeDefault"' in ui
    # Single-statement control flow keeps braces in the new code (GCC -Werror=misleading-indentation policy).
    new_code = section(ui, "static const char *zizhan_avas_utf8(id value) {", "static void zizhan_app_win_layout(")
    for line in new_code.splitlines():
        stripped = line.strip()
        if re.match(r"^(if|for|while)\s*\(.*\)\s*[^{;]*;$", stripped) or re.match(r"^(if|for|while)\s*\(.*\)\s*$", stripped):
            raise AssertionError("brace-less control statement: " + stripped)


def check_injection() -> None:
    build = read("userland/build-ipados18.py")
    m = re.search(r'-DPONG_UI_EXTRA_PROCESSES=" ([^"]*)"', build)
    assert m, "missing PONG_UI_EXTRA_PROCESSES"
    extra = m.group(1).split()
    assert "com.apple.WebKit.GPU" in extra, extra
    init = read("userland/init.c")
    base = re.search(r'PONG_UI_LIBRARY_PATH " ([^"]*)" PONG_UI_EXTRA_PROCESSES', init)
    assert base, "init.c injection base list changed"
    conf = "/pong/libpong-ui18.dylib " + base.group(1) + " " + " ".join(extra)
    assert len(conf) + 1 <= 512, f"kern.exec_inject holds 512 bytes, list needs {len(conf) + 1}"
    tz = read("tools/zizhan/tests/tz-wake-sync.py")
    assert m.group(0) in tz, "tz-wake-sync.py must compile init with the same injection list"


def check_compat_suite() -> None:
    suite = read("userland/installer/ZizhanCompatSuite.m")
    assert "static OSStatus play_test_chime_48k(void)" in suite
    chime = section(suite, "static NSString *suite_play_chime(", "@interface ZizhanCompatController")
    order = [chime.index(x) for x in ("setCategory:category", "setMode:mode", "overrideOutputAudioPort:port",
                                      "setActive:YES", "play_test_chime_48k()")]
    assert order == sorted(order), "category, mode, port, activation, then the queue start"
    assert "if (started != noErr) {" in chime and chime.count("play_test_chime_48k()") == 2, "one bounded retry"
    assert "aq_start=%d" in chime and "active=%d(%ld)" in chime, "statuses reach the ZIZHAN_COMPATSUITE ACTION line"
    ear = section(suite, "- (void)onTapEarpiece {", "- (void)onTapSpeaker {")
    assert "AVAudioSessionModeVoiceChat" in ear and "AVAudioSessionPortOverrideNone" in ear and "suite_play_chime(" in ear
    spk = section(suite, "- (void)onTapSpeaker {", "- (void)onTapRerun {")
    assert "AVAudioSessionModeDefault" in spk and "AVAudioSessionPortOverrideSpeaker" in spk and "suite_play_chime(" in spk
    start = section(suite, "static OSStatus play_test_chime_48k(void) {", "static NSString *suite_play_chime(")
    assert "AudioQueueDispose(q, true);" in start, "a refused start must not leak the queue"


def check_hal_diagnostics() -> None:
    hal = read("userland/ZizhanAudioPlugIn.c")
    add = section(hal, "static OSStatus AddDeviceClient(", "static OSStatus RemoveDeviceClient(")
    assert 'logDeviceClient("add"' in add and "return 0;" in add
    remove = section(hal, "static OSStatus RemoveDeviceClient(", "static OSStatus PerformDeviceConfigurationChange(")
    assert 'logDeviceClient("remove"' in remove and "return 0;" in remove
    assert "client %s id=%u pid=%d bundle=%s" in hal
    wrapper = section(hal, "static OSStatus SetPropertyData(", "static Boolean HasProperty(")
    assert "setPropertyData(d, o, pid, a, qs, q, size, data)" in wrapper and "set refused object=" in wrapper
    # Behaviour unchanged: the wrapper returns the inner result, the 48 kHz-only answers stay.
    assert "return r;" in wrapper
    assert "*(const Float64 *)data == kRate ? 0 : kAudioDeviceUnsupportedFormatError" in hal
    assert "StartIO result=%d client=%u users=%u" in hal


def compile_and_run() -> None:
    cc = os.environ.get("CC") or shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
    if not cc:
        if os.environ.get("ZIZHAN_HOST_NO_CC") == "1":
            print("zizhan-audio-session18.py: static checks PASS; compile SKIP (ZIZHAN_HOST_NO_CC=1)")
            return
        raise SystemExit("no C compiler available")
    with tempfile.TemporaryDirectory(prefix="zizhan-audio-session18-") as td:
        exe = Path(td) / "audio-session18"
        subprocess.run([cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-Werror=misleading-indentation",
                        "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                        "-I" + str(ROOT / "userland"),
                        str(ROOT / "tools/zizhan/tests/zizhan-audio-session18.c"), "-o", str(exe)],
                       check=True, timeout=60)
        subprocess.run([str(exe)], check=True, timeout=30)


def main() -> None:
    check_ui_compat()
    check_injection()
    check_compat_suite()
    check_hal_diagnostics()
    compile_and_run()
    print("zizhan-audio-session18.py: PASS")


if __name__ == "__main__":
    main()
