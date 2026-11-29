/* SPDX-License-Identifier: MIT
 * zizhan U-05: 22H374 UIKeyboard AFPreferences synchronous IPC freeze prevention.
 *
 * Setup is skipped on this port, leaving com.apple.assistant.support without
 * Assistant Enabled / Dictation Enabled and com.apple.assistant.backedup
 * without Session Language. On iPadOS 18.7.10 (22H374), UIKeyboard invokes
 * -[AFPreferences _languageCodeWithFallback:] in a tight main-thread loop
 * (~1400/s) whenever a text field opens if those keys are absent, stalling
 * Preferences/InputUI and dropping key taps. Seed missing keys only; preserve
 * any explicit user choice, and allow opt-out via zizhan_assistant_defaults=0.
 */
#ifndef ZIZHAN_ASSISTANT_PREFS18_H
#define ZIZHAN_ASSISTANT_PREFS18_H

#include <stdbool.h>

#define ZIZHAN_ASSISTANT_SUPPORT_DOMAIN   "com.apple.assistant.support"
#define ZIZHAN_ASSISTANT_BACKEDUP_DOMAIN  "com.apple.assistant.backedup"
#define ZIZHAN_ASSISTANT_ENABLED_KEY      "Assistant Enabled"
#define ZIZHAN_DICTATION_ENABLED_KEY      "Dictation Enabled"
#define ZIZHAN_ASSISTANT_SESSION_LANG_KEY "Session Language"
#define ZIZHAN_ASSISTANT_DEFAULT_LANG     "zh-CN"

typedef struct {
    bool write_assistant_false;
    bool write_dictation_false;
    bool sync_support;
    bool write_session_language;
    bool sync_backedup;
} ZizhanAssistantPrefsPlan;

static inline ZizhanAssistantPrefsPlan zizhan_assistant_prefs_plan(
    bool opt_out,
    bool has_assistant_enabled,
    bool has_dictation_enabled,
    bool has_session_language)
{
    ZizhanAssistantPrefsPlan plan = { false, false, false, false, false };
    if (opt_out) {
        return plan;
    }
    if (!has_assistant_enabled) {
        plan.write_assistant_false = true;
    }
    if (!has_dictation_enabled) {
        plan.write_dictation_false = true;
    }
    plan.sync_support = plan.write_assistant_false || plan.write_dictation_false;
    if (!has_session_language) {
        plan.write_session_language = true;
        plan.sync_backedup = true;
    }
    return plan;
}

#endif /* ZIZHAN_ASSISTANT_PREFS18_H */
