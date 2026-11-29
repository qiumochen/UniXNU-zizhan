#!/usr/bin/env python3
"""Verify U-05 22H374 AFPreferences seeding plists, pure-C planner, and live CFPreferences replay."""
from pathlib import Path
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile

REPO = Path(__file__).resolve().parents[3]
SRC_C = Path(__file__).with_suffix(".c")


def find_cc() -> list[str]:
    for cand in ("clang", "gcc", "cc"):
        if shutil.which(cand):
            return [cand]
    raise RuntimeError("No C compiler found")


def extract_c_func(text: str, sig: str) -> str:
    start = text.index(sig)
    begin = text.index("{", start)
    depth, end = 1, begin + 1
    while depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    return text[start:end]


def main() -> None:
    # 1. Verify Data-image template plists and build-ipados18.py registration
    sup_plist = REPO / "userland/var/mobile/Library/Preferences/com.apple.assistant.support.plist"
    bak_plist = REPO / "userland/var/mobile/Library/Preferences/com.apple.assistant.backedup.plist"
    assert plistlib.loads(sup_plist.read_bytes()) == {
        "Assistant Enabled": False,
        "Dictation Enabled": False,
    }
    assert plistlib.loads(bak_plist.read_bytes()) == {
        "Session Language": "zh-CN",
    }
    build_py = (REPO / "userland/build-ipados18.py").read_text(encoding="utf-8")
    assert "'com.apple.assistant.support.plist'" in build_py
    assert "'com.apple.assistant.backedup.plist'" in build_py

    # 2. Portable C ASan/UBSan unit test (runs on Ubuntu CI and macOS)
    cc = find_cc()
    with tempfile.TemporaryDirectory(prefix="zizhan-assistant-prefs-") as td:
        td_p = Path(td)
        bin_p = td_p / "assistant-prefs18"
        subprocess.run(
            [*cc, "-std=c11", "-O1", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
             str(SRC_C), "-o", str(bin_p)],
            check=True,
            timeout=30,
        )
        subprocess.run(
            [str(bin_p)],
            check=True,
            env=dict(os.environ, ASAN_OPTIONS="detect_leaks=0"),
            timeout=10,
        )

        # 3. On macOS, extract and replay the actual zizhan_assistant_defaults() from ui_compat18.c
        if sys.platform == "darwin":
            ui_src = (REPO / "userland/ui_compat18.c").read_text(encoding="utf-8")
            fn_body = extract_c_func(ui_src, "static void zizhan_assistant_defaults(void)")
            cf_harness = r"""
#include <CoreFoundation/CoreFoundation.h>
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include <string.h>
#include "zizhan-assistant-prefs18.h"

static CFTypeRef g_asst, g_dict, g_lang;
static bool g_opt_out;
static unsigned g_sync_support, g_sync_backedup;

static void set_slot(CFTypeRef *slot, CFTypeRef val) {
    if (val) { CFRetain(val); }
    if (*slot) { CFRelease(*slot); }
    *slot = val;
}

static bool boot_option(const char *s) {
    if (strcmp(s, "zizhan_assistant_defaults=0") == 0) {
        return g_opt_out;
    }
    return false;
}

static CFPropertyListRef MockCopyValue(CFStringRef key, CFStringRef app, CFStringRef user, CFStringRef host) {
    (void)user; (void)host;
    CFTypeRef v = NULL;
    if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_SUPPORT_DOMAIN))) {
        if (CFEqual(key, CFSTR(ZIZHAN_ASSISTANT_ENABLED_KEY))) { v = g_asst; }
        else if (CFEqual(key, CFSTR(ZIZHAN_DICTATION_ENABLED_KEY))) { v = g_dict; }
    } else if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_BACKEDUP_DOMAIN))) {
        if (CFEqual(key, CFSTR(ZIZHAN_ASSISTANT_SESSION_LANG_KEY))) { v = g_lang; }
    }
    return v ? CFRetain(v) : NULL;
}

static void MockSetValue(CFStringRef key, CFPropertyListRef val, CFStringRef app, CFStringRef user, CFStringRef host) {
    (void)user; (void)host;
    if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_SUPPORT_DOMAIN))) {
        if (CFEqual(key, CFSTR(ZIZHAN_ASSISTANT_ENABLED_KEY))) { set_slot(&g_asst, val); }
        else if (CFEqual(key, CFSTR(ZIZHAN_DICTATION_ENABLED_KEY))) { set_slot(&g_dict, val); }
    } else if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_BACKEDUP_DOMAIN))) {
        if (CFEqual(key, CFSTR(ZIZHAN_ASSISTANT_SESSION_LANG_KEY))) { set_slot(&g_lang, val); }
    }
}

static Boolean MockSync(CFStringRef app, CFStringRef user, CFStringRef host) {
    (void)user; (void)host;
    if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_SUPPORT_DOMAIN))) { ++g_sync_support; }
    else if (CFEqual(app, CFSTR(ZIZHAN_ASSISTANT_BACKEDUP_DOMAIN))) { ++g_sync_backedup; }
    return true;
}

#define CFPreferencesCopyValue MockCopyValue
#define CFPreferencesSetValue MockSetValue
#define CFPreferencesSynchronize MockSync
/* ACTUAL_ASSISTANT_DEFAULTS */

int main(void) {
    /* 1. Empty preferences -> seeds false/false/zh-CN once */
    zizhan_assistant_defaults();
    assert(g_asst == kCFBooleanFalse && g_dict == kCFBooleanFalse);
    assert(g_lang && CFEqual(g_lang, CFSTR("zh-CN")));
    assert(g_sync_support == 1u && g_sync_backedup == 1u);

    /* 2. Repeat call -> preserves values, zero extra syncs */
    zizhan_assistant_defaults();
    assert(g_sync_support == 1u && g_sync_backedup == 1u);

    /* 3. User-modified choices (true / en-US) -> preserved untouched! */
    set_slot(&g_asst, kCFBooleanTrue);
    set_slot(&g_lang, CFSTR("en-US"));
    zizhan_assistant_defaults();
    assert(g_asst == kCFBooleanTrue && CFEqual(g_lang, CFSTR("en-US")));
    assert(g_sync_support == 1u && g_sync_backedup == 1u);

    /* 4. Explicit opt-out on empty state -> writes nothing */
    set_slot(&g_asst, NULL);
    set_slot(&g_dict, NULL);
    set_slot(&g_lang, NULL);
    g_opt_out = true;
    zizhan_assistant_defaults();
    assert(g_asst == NULL && g_dict == NULL && g_lang == NULL);
    assert(g_sync_support == 1u && g_sync_backedup == 1u);
    return 0;
}
"""
            cf_src = td_p / "cf_replay.c"
            cf_bin = td_p / "cf_replay"
            cf_src.write_text(cf_harness.replace("/* ACTUAL_ASSISTANT_DEFAULTS */", fn_body), encoding="utf-8")
            subprocess.run(
                ["xcrun", "--sdk", "macosx", "clang", "-std=c11", "-Wall", "-Wextra", "-Werror",
                 "-I" + str(REPO / "userland"), str(cf_src), "-framework", "CoreFoundation", "-o", str(cf_bin)],
                check=True,
                timeout=30,
            )
            subprocess.run([str(cf_bin)], check=True, timeout=10)

    print("assistant-prefs18 host suite: PASS")


if __name__ == "__main__":
    main()
