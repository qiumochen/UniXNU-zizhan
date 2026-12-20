#!/usr/bin/env python3
"""Host Task #51: static safety invariants for ZizhanAudioPlugIn.c and zizhan-debugd18.h."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
AUDIO = ROOT / "userland/ZizhanAudioPlugIn.c"
DEBUGD = ROOT / "userland/zizhan-debugd18.h"


class AudioDebugdAuditTests(unittest.TestCase):
    def test_audio_property_entry_and_reply_guard_null_ptrs(self) -> None:
        src = AUDIO.read_text(encoding="utf-8")
        self.assertIn(
            "#define REPLY(type, value) do { if (!outData || !outDataSize) { return kAudioHardwareIllegalOperationError; }",
            src,
        )
        size_fn = src.index("static OSStatus GetPropertyDataSize(")
        size_guard = src.index("if (!a || !size) {", size_fn)
        self.assertLess(size_fn, size_guard)

        prop_fn = src.index("static OSStatus propertyData(")
        prop_guard = src.index("if (!a || !outDataSize || (inDataSize > 0u && !outData)) {", prop_fn)
        selector_read = src.index("const AudioObjectPropertySelector s = a->mSelector;", prop_fn)
        self.assertLess(prop_guard, selector_read)

        get_fn = src.rindex("static OSStatus GetPropertyData(")
        self.assertIn("if(r && a) {", src[get_fn:get_fn + 400])

    def test_audio_cfsz_log_contract_preserved(self) -> None:
        src = AUDIO.read_text(encoding="utf-8")
        self.assertIn(
            'syslog(LOG_NOTICE, "ZizhanAudio HAL: cfsz query req=%u reply=%u pid=%d",',
            src,
        )

    def test_debugd_json_escape_and_timeout_bounds(self) -> None:
        src = DEBUGD.read_text(encoding="utf-8")
        self.assertIn("for (size_t i = 0u; src && src[i] != '\\0' && j + 6u < cap; ++i)", src)
        self.assertIn("tv.tv_usec = (suseconds_t)((rem % 1000ull) * 1000ull);", src)


if __name__ == "__main__":
    unittest.main()
