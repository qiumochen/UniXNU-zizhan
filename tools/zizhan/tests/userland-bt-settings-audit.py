#!/usr/bin/env python3
"""Host Task #52: pure-host static and TSan invariants for bt_compat18.c and settings_compat18.c."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BT = ROOT / "userland/bt_compat18.c"
SETTINGS = ROOT / "userland/settings_compat18.c"

BT_RACE_HARNESS = r'''
#include <fcntl.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>
#include "bt_compat18.c"
CFTypeRef MGCopyAnswer(CFStringRef k, CFDictionaryRef o) { (void)k; (void)o; return NULL; }
static int txfd, rxfd, go;
static void wait_go(void) { while (!__atomic_load_n(&go, __ATOMIC_ACQUIRE)) sched_yield(); }
static void *writer(void *unused) {
    (void)unused; const uint8_t cmd[5] = {0x01, 0x6d, 0xfc, 0x02, 0x01};
    wait_go();
    for (int i = 0; i < 20000; i++) if (bt_write(txfd, cmd, sizeof(cmd)) != 5) break;
    return NULL;
}
static void *reader(void *unused) {
    (void)unused; uint8_t buf[64];
    wait_go();
    for (int i = 0; i < 20000; i++) if (bt_read(rxfd, buf, sizeof(buf)) <= 0) break;
    return NULL;
}
int main(void) {
    txfd = open("/dev/null", O_WRONLY); rxfd = open("/dev/zero", O_RDONLY);
    if (txfd < 0 || rxfd < 0) return 2;
    __atomic_store_n(&bt_virt_tx_fd, txfd, __ATOMIC_RELEASE);
    __atomic_store_n(&bt_virt_rx_fd, rxfd, __ATOMIC_RELEASE);
    __atomic_store_n(&bt_hci_log_enabled, 0, __ATOMIC_RELEASE);
    pthread_t tw, tr;
    if (pthread_create(&tw, NULL, writer, NULL) || pthread_create(&tr, NULL, reader, NULL)) return 3;
    __atomic_store_n(&go, 1, __ATOMIC_RELEASE);
    pthread_join(tw, NULL); pthread_join(tr, NULL);
    close(txfd); close(rxfd); puts("PASS bt-diag-race"); return 0;
}
'''


def between(src: str, start: str, end: str) -> str:
    first = src.index(start)
    return src[first:src.index(end, first)]


class BtSettingsAuditTests(unittest.TestCase):
    def test_bt_bootargs_bounds_and_snprintf_checks(self) -> None:
        src = BT.read_text(encoding="utf-8")
        for needle in (
            "static pthread_once_t g_bt_vendor_once = PTHREAD_ONCE_INIT;",
            "static pthread_once_t g_bt_script_once = PTHREAD_ONCE_INIT;",
            "pthread_once(&g_bt_vendor_once, read_vendor_once);",
            "pthread_once(&g_bt_script_once, read_script_mode_once);",
            "if (n == 0 || n >= sizeof(vendor)) {",
            "args[length < sizeof(args) ? length : sizeof(args) - 1] = 0;",
        ):
            self.assertIn(needle, src)
        hci = between(src, "static void bt_hci_log(", "/* bt-44:")
        for needle in (
            "i < n && i < 24 && (size_t)k + 1 < sizeof(line)",
            "int w = snprintf(line + k, sizeof(line) - (size_t)k, \"%02x \", b[i]);",
            "if (w <= 0) {",
            "if ((size_t)w >= sizeof(line) - (size_t)k) {",
            "k += w;",
        ):
            self.assertIn(needle, hci)
        self.assertNotRegex(hci, r"k\s*\+=\s*snprintf\s*\(")
        oi = between(src, "static void bt_oi_log(", "static int bt_patch_jump(")
        for needle in (
            "k + 40 < sizeof(out)",
            "int w;",
            "if (w > 0) {",
            "k += ((size_t)w < sizeof(out) - k) ? (size_t)w : (sizeof(out) - 1 - k);",
        ):
            self.assertIn(needle, oi)
        self.assertNotRegex(oi, r"k\s*\+=\s*(?:\(size_t\)\s*)?snprintf\s*\(")

    def test_bt_locks_and_atomic_state(self) -> None:
        src = BT.read_text(encoding="utf-8")
        for needle in (
            "static pthread_mutex_t g_bt_diag_lock = PTHREAD_MUTEX_INITIALIZER;",
            "static pthread_mutex_t g_bt_virt_lock = PTHREAD_MUTEX_INITIALIZER;",
            "static pthread_mutex_t g_bt_virt_open_lock = PTHREAD_MUTEX_INITIALIZER;",
            "return buf && n >= 4 && b[0] == 0x01",
            "if (!__atomic_load_n(&bt_hci_log_enabled, __ATOMIC_ACQUIRE) || n <= 0 || !buf) {",
            "__atomic_store_n(&bt_hci_log_enabled, hci_log_on, __ATOMIC_RELEASE);",
            "const int show = logged++ < 16;",
            "const int show = runs++ < 24;",
        ):
            self.assertIn(needle, src)
        hci = between(src, "static void bt_hci_log(", "/* bt-44:")
        self.assertIn("if (bt_hci_logged >= 600) {", hci)
        self.assertIn("bt_hci_logged++;", hci)
        write_fn = between(src, "static ssize_t bt_write(", "static ssize_t bt_read(")
        self.assertIn("pthread_mutex_lock(&g_bt_diag_lock);", write_fn)
        self.assertIn("bt_rx_follow = 4;", write_fn)
        read_fn = between(src, "static ssize_t bt_read(", "static ZizhanBtVirtState g_bt_virt")
        self.assertIn("if (bt_rx_follow > 0) {", read_fn)
        self.assertIn("bt_rx_follow--;", read_fn)
        oi = between(src, "static void bt_oi_log(", "static int bt_patch_jump(")
        self.assertIn("if (bt_oi_lines >= 600) {", oi)
        self.assertIn("bt_oi_lines++;", oi)
        open_fn = between(src, "static int bt_virt_open(", "static int bt_close(")
        self.assertIn("__atomic_store_n(&bt_virt_tx_fd, g_bt_virt.tx_fd, __ATOMIC_RELEASE);", open_fn)
        self.assertIn("__atomic_store_n(&bt_virt_rx_fd, g_bt_virt.rx_fd, __ATOMIC_RELEASE);", open_fn)
        log_fn = between(src, "static void log_key(", "static CFTypeRef bt_copy_answer(")
        self.assertIn("static pthread_mutex_t seen_lock = PTHREAD_MUTEX_INITIALIZER;", log_fn)
        self.assertIn("pthread_mutex_lock(&seen_lock);", log_fn)
        self.assertIn("if (!seen || CFSetContainsValue(seen, key) || CFSetGetCount(seen) >= 64)", log_fn)
        self.assertIn('section("__DATA,__interpose")', src)

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("clang"),
        "requires macOS clang with ThreadSanitizer",
    )
    def test_bt_diag_state_has_no_tsan_race(self) -> None:
        with tempfile.TemporaryDirectory(prefix="bt-settings-tsan-") as td:
            harness = Path(td) / "bt_diag_race.c"
            exe = Path(td) / "bt_diag_race"
            harness.write_text(BT_RACE_HARNESS, encoding="utf-8")
            subprocess.run(
                [
                    shutil.which("clang") or "clang", "-O1", "-g", "-fsanitize=thread",
                    "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
                    "-framework", "CoreFoundation", "-I", str(ROOT / "userland"),
                    str(harness), "-o", str(exe),
                ],
                check=True,
                timeout=30,
            )
            proc = subprocess.run(
                [str(exe)],
                capture_output=True,
                text=True,
                env=dict(os.environ, TSAN_OPTIONS="halt_on_error=1"),
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertNotIn("ThreadSanitizer", proc.stdout + proc.stderr)
            self.assertIn("PASS bt-diag-race", proc.stdout)

    def test_settings_runtime_guards_and_bounds(self) -> None:
        src = SETTINGS.read_text(encoding="utf-8")
        for needle in (
            "if(!m || method_getNumberOfArguments(m)!=argc+2)return false;",
            "if(!t)return 0;",
            "char *s=method_copyReturnType(m);char k=abi_kind(s);bool good=k && strchr(ret,k);free(s);",
            "s=method_copyArgumentType(m,i+2);good=abi_kind(s)==args[i];free(s);",
            "static _Thread_local bool asset_fallback;",
            "if(!phone_identity || asset_fallback || !name || !orig)return nil;",
            "if(!head || head->magic!=MH_MAGIC_64)return false;",
            "if(h->ncmds>1024 || h->sizeofcmds>1024*1024)return false;",
            "if(!bytes || bytes>vm_page_size || memcmp((const void *)target,old,bytes))return false;",
            "if(target-page>vm_page_size-bytes)return false;",
            "if(!input || !isfinite(scale) || scale<=0)return NULL;",
            "if(!iw || !ih || !isfinite(dw) || !isfinite(dh) || dw<0.5 || dh<0.5 || dw>4096 || dh>4096)return NULL;",
            "char product[64]={0};size_t size=sizeof(product)-1;",
            'phone_identity=sysctlbyname("hw.product",product,&size,NULL,0)==0 && !strcmp(product,"iPhone17,1");',
        ):
            self.assertIn(needle, src)
        escape = between(src, "static const char *ui_escape(", "/* SwiftUI content")
        for needle in (
            "for(const unsigned char *p=(const unsigned char *)text;*p && k+5<size;p++) {",
            "int n=snprintf(out+k,size-k,\"\\\\x%02x\",*p);",
            "if(n<0 || (size_t)n>=size-k) {",
            "k+=(size_t)n;",
        ):
            self.assertIn(needle, escape)
        battery = between(src, "static void ui_battery_inputs(", "static void ui_power_source_inputs(")
        for needle in (
            "char out[400]=\"\";size_t k=0;",
            "int n=snprintf(out+k,sizeof(out)-k,\"%s=%ld \",ints[i],value);",
            "if(n<0 || (size_t)n>=sizeof(out)-k) {",
        ):
            self.assertIn(needle, battery)
        for path in (BT, SETTINGS):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("strncpy(", text)
            self.assertNotIn("malloc(", text)
            self.assertNotIn("calloc(", text)
            self.assertNotRegex(text, r"\b(?:k|off|len|used)\s*\+=\s*(?:\(size_t\)\s*)?snprintf\s*\(")

    def test_settings_swizzle_and_cf_lifetimes(self) -> None:
        src = SETTINGS.read_text(encoding="utf-8")
        helper = between(src, "static void swizzle_publish_imp(", "static void methods(")
        self.assertIn("if(!prev || prev==repl)return;", helper)
        self.assertLess(
            helper.index("atomic_store_explicit(slot,prev,memory_order_release);"),
            helper.index("(void)method_setImplementation(m,repl);"),
        )
        added = between(src, "static void added(", "static void exception(")
        self.assertIn("pthread_mutex_lock(&settings_hook_lock);", added)
        self.assertLess(added.index("methods();"), added.index("battery_hw_install();"))
        self.assertLess(added.index("battery_hw_install();"), added.index("pthread_mutex_unlock(&settings_hook_lock);"))
        battery = between(src, "static void battery_hw_install(", "static void added(")
        self.assertIn("if(m_ins==sup_ins) {", battery)
        self.assertIn(
            "(void)class_addMethod(bui,s_ins,(IMP)zizhan_bui_insert_contiguous,method_getTypeEncoding(m_ins));",
            battery,
        )
        self.assertIn("(void)method_setImplementation(m_ins,(IMP)zizhan_bui_insert_contiguous);", battery)
        telemetry = between(src, "static bool read_battery_hw_telemetry(", "static id cfstr_autoreleased(")
        for needle in (
            "if(io_create_props(entry,&props,kCFAllocatorDefault,0)==KERN_SUCCESS && props) {",
            "CFRelease(props);",
            "(void)io_release(entry);",
            "if(sources)CFRelease(sources);",
            "CFRelease(sources);",
        ):
            self.assertIn(needle, telemetry)
        build = between(src, "static CFArrayRef build_battery_hw_specifiers(", "static bool specifiers_has_id(")
        self.assertIn("if(!items)return NULL;", build)
        self.assertIn("if(CFArrayGetCount(items)<=1){CFRelease(items);return NULL;}", build)
        insert = between(src, "static void zizhan_bui_insert_contiguous(", "static id zizhan_bui_specifiers(")
        self.assertIn("if(filtered)CFRelease(filtered);", insert)
        power = between(src, "static void ui_power_source_inputs(", "static void ui_dump(")
        for needle in (
            "if(sources)CFRelease(sources);",
            "CFRelease(sources);",
            "if(description)CFRelease(description);",
            "if(key)CFRelease(key);",
        ):
            self.assertIn(needle, power)


if __name__ == "__main__":
    unittest.main()
