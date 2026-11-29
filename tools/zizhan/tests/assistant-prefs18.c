/* SPDX-License-Identifier: MIT */
/* zizhan U-05: ASan/UBSan pure-C unit tests for AFPreferences default seeding plan. */
#include <assert.h>
#include <stdbool.h>
#include <stdio.h>
#include "../../../userland/zizhan-assistant-prefs18.h"

int main(void) {
    /* 1. Fresh skipped-Setup state: all three keys missing -> seed all & sync both domains */
    ZizhanAssistantPrefsPlan p0 = zizhan_assistant_prefs_plan(false, false, false, false);
    assert(p0.write_assistant_false && p0.write_dictation_false && p0.sync_support);
    assert(p0.write_session_language && p0.sync_backedup);

    /* 2. Idempotent second launch: all keys present -> zero writes, zero CFPreferencesSynchronize */
    ZizhanAssistantPrefsPlan p1 = zizhan_assistant_prefs_plan(false, true, true, true);
    assert(!p1.write_assistant_false && !p1.write_dictation_false && !p1.sync_support);
    assert(!p1.write_session_language && !p1.sync_backedup);

    /* 3. Partial state: Assistant Enabled present, Dictation missing -> write Dictation only */
    ZizhanAssistantPrefsPlan p2 = zizhan_assistant_prefs_plan(false, true, false, true);
    assert(!p2.write_assistant_false && p2.write_dictation_false && p2.sync_support);
    assert(!p2.write_session_language && !p2.sync_backedup);

    /* 4. Support complete, backedup Session Language missing -> sync backedup only */
    ZizhanAssistantPrefsPlan p3 = zizhan_assistant_prefs_plan(false, true, true, false);
    assert(!p3.write_assistant_false && !p3.write_dictation_false && !p3.sync_support);
    assert(p3.write_session_language && p3.sync_backedup);

    /* 5. Explicit opt-out (zizhan_assistant_defaults=0) -> never touch preferences */
    for (unsigned mask = 0u; mask < 8u; ++mask) {
        ZizhanAssistantPrefsPlan po = zizhan_assistant_prefs_plan(
            true, (mask & 1u) != 0u, (mask & 2u) != 0u, (mask & 4u) != 0u);
        assert(!po.write_assistant_false && !po.write_dictation_false && !po.sync_support);
        assert(!po.write_session_language && !po.sync_backedup);
    }

    printf("assistant-prefs18 unit tests: PASS\n");
    return 0;
}
