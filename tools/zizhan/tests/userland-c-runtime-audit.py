#!/usr/bin/env python3
"""Host Task #50: pure-host static safety invariants for touch.c and ui_compat18.c."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
TOUCH = ROOT / "userland/touch.c"
UI = ROOT / "userland/ui_compat18.c"


class UserlandRuntimeAuditTests(unittest.TestCase):
    def test_touch_service_callbacks_guard_refcon(self) -> None:
        src = TOUCH.read_text(encoding="utf-8")
        self.assertRegex(src, r"if \(!state \|\| !state->properties\) \{")
        self.assertRegex(src, r"if \(!state\) \{\n\s+return false;\n\s+\}")
        self.assertNotIn("((struct service *)refcon)->", src)

    def test_touch_callback_guards_are_braced(self) -> None:
        src = TOUCH.read_text(encoding="utf-8")
        self.assertIn("if (!state || !state->properties) {\n        return NULL;\n    }", src)
        self.assertIn("if (!state) {\n        return false;\n    }", src)

    def test_touch_constructor_bootarg_termination(self) -> None:
        src = TOUCH.read_text(encoding="utf-8")
        self.assertIn("testargs[sizeof testargs-1]=0;", src)
        self.assertIn("bootargs[sizeof(bootargs)-1]=0;", src)
        self.assertIn("args[sizeof(args)-1]=0;", src)

    def test_ui_swizzle_install_is_mutexed_and_release_ordered(self) -> None:
        src = UI.read_text(encoding="utf-8")
        self.assertIn("static pthread_mutex_t gSwizzleInstallLock = PTHREAD_MUTEX_INITIALIZER;", src)
        self.assertNotIn("gSwizzleInstallBusy", src)
        idx_lock = src.index("pthread_mutex_lock(&gSwizzleInstallLock);")
        idx_recheck = src.index("if (!__atomic_load_n(orig_slot, __ATOMIC_ACQUIRE)) {", idx_lock)
        idx_publish = src.index("__atomic_store_n(orig_slot, prev, __ATOMIC_RELEASE);", idx_recheck)
        idx_swap = src.index("method_setImplementation(m, replacement);", idx_publish)
        idx_unlock = src.index("pthread_mutex_unlock(&gSwizzleInstallLock);", idx_swap)
        self.assertLess(idx_lock, idx_recheck)
        self.assertLess(idx_recheck, idx_publish)
        self.assertLess(idx_publish, idx_swap)
        self.assertLess(idx_swap, idx_unlock)

    def test_ui_no_unchecked_snprintf_return_as_length(self) -> None:
        src = UI.read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"(?:pos|len|off|used)\s*\+=\s*snprintf\s*\(", src))
        for line in src.splitlines():
            if "snprintf(" in line:
                self.assertNotRegex(line, r"^\s*(?:pos|len|off|used)\s*=\s*snprintf\s*\(")

    def test_ui_method_type_and_swizzle_guards(self) -> None:
        src = UI.read_text(encoding="utf-8")
        self.assertIn("if(!method || method_getNumberOfArguments(method)!=argc+2)return false;", src)
        self.assertIn("if(!type)return 0;", src)
        self.assertIn("if (!prev || prev == replacement) {", src)
        self.assertIn("return prev == replacement;", src)
        self.assertIn("if (prev && prev != replacement) {", src)

    def test_ui_high_risk_globals_are_atomic_or_confined(self) -> None:
        src = UI.read_text(encoding="utf-8")
        for declaration in (
            "static pthread_mutex_t gSwizzleInstallLock = PTHREAD_MUTEX_INITIALIZER;",
            "static _Atomic bool gVoiceChatModeActive;",
            "static _Atomic bool gAudioSessionVoiceHooks;",
            "static _Atomic unsigned gAudioCategoryLogs = 0;",
            "static __thread unsigned gAudioHookDepth;",
            "static __thread unsigned gAudioActivateDepth;",
        ):
            self.assertIn(declaration, src)
        self.assertIn("notify_register_dispatch(volume18_names[i],&token,dispatch_get_main_queue()", src)
        self.assertIn("notify_register_dispatch(ZIZHAN_GNSS_NOTIFY_UPDATED,&cl_tok_upd,dispatch_get_main_queue()", src)
        self.assertIn("notify_register_dispatch(ZIZHAN_DBG_DARWIN_NOTIFY,&zdbg_sb_tok,dispatch_get_main_queue()", src)


if __name__ == "__main__":
    unittest.main()
