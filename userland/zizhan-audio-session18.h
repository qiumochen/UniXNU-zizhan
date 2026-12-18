/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* zizhan F-03b / F-06 (daily fix pack A, 2026-12-02 attended next-defaulton-attended-1202 klog).
 *
 * Pure decisions behind the AVAudioSession hooks in userland/ui_compat18.c, kept free of Objective-C
 * so tools/zizhan/tests/zizhan-audio-session18.c replays them on the host (ASan/UBSan, no phone).
 *
 * What the 12-02 klog shows (ZizhanAudio HAL syslog + kernel lines):
 *   - Every StartIO of the run came from a Default route-sharing session: InputUI/SpringBoard system
 *     sounds (sessions 5 and 7) and the compatibility suite's AudioQueue chime (session 6, mode Default).
 *   - Safari/bilibili (22:47:53-22:49:18): the route reached this device (audiomxd applied the media
 *     volume seven times) and VideoToolbox decoded, but no client ever called StartIO. WebKit's GPU
 *     process sets AVAudioSessionCategoryPlayback with routeSharingPolicy LongFormAudio for audible
 *     video (WebCore MediaSessionManagerCocoa::updateSessionState / AudioSessionIOS::setCategory).
 *     Long-form sessions follow the system long-form route that MediaExperience arbitrates with its
 *     endpoint/route-session machinery; this port runs that machinery without an AirPlay endpoint
 *     provider (userland/init.c prepare_audio_policy) and exposes its one speaker as an ASPL device
 *     without Apple's built-in port descriptions (ZizhanAudioPlugIn.c transport type), so a long-form
 *     session never gets a startable route. The same session with the Default policy takes the
 *     app's own route, the one every working session above used.
 *   - Compatibility suite earpiece (22:52:00): setMode:VoiceChat on an inactive session, then an
 *     AudioQueue start, produced the receiver mode lines but no StartIO; the next tap (mode Default)
 *     started session 6. VoiceChat asks MediaExperience for a voice route (receiver + voice processing
 *     on the built-in microphone) that this ASPL device cannot describe. The earpiece itself is not a
 *     CoreAudio route here: it is the kernel's CS35L41 0x40-only -12 dB arming
 *     (ZIZHAN_CAM_CMD_AUDIO_RECEIVER, read when StartIO arms the amplifiers). So the session keeps the
 *     Default mode it can start, the receiver command goes to the kernel before that start, and the
 *     app keeps seeing the VoiceChat mode it asked for.
 *
 * Opt-outs (boot arguments, absent = fix on), applied at hook installation (zizhan_audio_hook_plan):
 *   zizhan_longform_route=1   no route-sharing setter/getter hook is installed for the policy; the WebKit
 *                             GPU process gets no AVAudioSession hook at all. In app processes the full
 *                             setter is still hooked only while the VoiceChat mapping needs it, and then
 *                             passes the requested policy through unchanged.
 *   zizhan_voicechat_native=1 the VoiceChat mapping hooks (setCategory:mode:options:error:, mode,
 *                             setCategory:error:, setCategory:withOptions:error:) are not installed; app
 *                             processes keep only the pre-pack-A setMode:error: / overrideOutputAudioPort:error:
 *                             pair that arms the kernel receiver, with the mode passed through unchanged.
 * Both on: an app process has exactly the pre-pack-A hook pair, the GPU process none.
 * zizhan_webkit_gpu_inject=0 (userland/zizhan-inject18.h, read by init) keeps the UI library out of
 * com.apple.WebKit.GPU altogether. */
#ifndef ZIZHAN_AUDIO_SESSION18_H
#define ZIZHAN_AUDIO_SESSION18_H

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* AVAudioSessionRouteSharingPolicy (AVFAudio AVAudioSessionTypes.h). */
#define ZIZHAN_ROUTE_SHARING_DEFAULT 0ul
#define ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO 1ul
#define ZIZHAN_ROUTE_SHARING_INDEPENDENT 2ul
#define ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO 3ul

/* AVAudioSessionPortOverrideSpeaker = 'spkr'. */
#define ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER 0x73706b72ul

#define ZIZHAN_AUDIO_MODE_VOICE_CHAT "AVAudioSessionModeVoiceChat"
#define ZIZHAN_AUDIO_MODE_DEFAULT "AVAudioSessionModeDefault"

/* Kernel receiver commands (userland/zizhan-cam-proto.h). */
#define ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER 0x200
#define ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER 0x201

static inline bool zizhan_audio_policy_is_long_form(unsigned long policy)
{
    return policy == ZIZHAN_ROUTE_SHARING_LONG_FORM_AUDIO || policy == ZIZHAN_ROUTE_SHARING_LONG_FORM_VIDEO;
}

/* The policy handed to AVAudioSession. Long-form becomes Default unless the stock behaviour was asked
 * for; Default and Independent (and unknown future values) pass through unchanged. */
static inline unsigned long zizhan_audio_effective_route_policy(unsigned long requested, bool native_long_form)
{
    if (!native_long_form && zizhan_audio_policy_is_long_form(requested)) {
        return ZIZHAN_ROUTE_SHARING_DEFAULT;
    }
    return requested;
}

/* What -[AVAudioSession routeSharingPolicy] reports. WebKit compares this with the policy it asked
 * for on every session update (AudioSessionIOS::setCategory needSessionUpdate); reporting the
 * downgraded value would make it reconfigure the active session on every media state change.
 * remembered is the requested policy + 1 (0 = nothing recorded for this session). */
static inline unsigned long zizhan_audio_reported_route_policy(unsigned long actual, uintptr_t remembered)
{
    if (remembered == 0u || actual != ZIZHAN_ROUTE_SHARING_DEFAULT) {
        return actual;
    }
    const unsigned long requested = (unsigned long)(remembered - 1u);
    return zizhan_audio_policy_is_long_form(requested) ? requested : actual;
}

/* The value to remember for a request (requested + 1 when it was downgraded, else 0 = forget). */
static inline uintptr_t zizhan_audio_route_memory(unsigned long requested, unsigned long effective)
{
    return requested != effective ? (uintptr_t)requested + 1u : 0u;
}

static inline bool zizhan_audio_mode_is_voice_chat(const char *mode)
{
    return mode != NULL && strcmp(mode, ZIZHAN_AUDIO_MODE_VOICE_CHAT) == 0;
}

/* True when the AVAudioSession should receive Default instead of the requested VoiceChat. */
static inline bool zizhan_audio_map_voice_chat(const char *mode, bool native_voice_chat)
{
    return !native_voice_chat && zizhan_audio_mode_is_voice_chat(mode);
}

/* The kernel speaker/receiver route is one global setting shared by every process.
 * One process's transition: entering (or re-asserting) VoiceChat arms the receiver; leaving it returns
 * to the speaker; a process that never armed the receiver writes nothing (0), so an unrelated app setting
 * Default can no longer drop another app's earpiece call back to the speaker. */
static inline int zizhan_audio_receiver_transition(bool was_voice_chat, bool now_voice_chat)
{
    if (now_voice_chat) {
        return ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER;
    }
    return was_voice_chat ? ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER : 0;
}

/* The command that undoes a transition whose AVAudioSession setter then failed (0 = nothing to undo). */
static inline int zizhan_audio_receiver_rollback(bool was_voice_chat, bool now_voice_chat)
{
    if (was_voice_chat == now_voice_chat && !was_voice_chat) {
        return 0;
    }
    return zizhan_audio_receiver_transition(now_voice_chat, was_voice_chat);
}

/* Kernel speaker/receiver arming for a mode change: VoiceChat selects the top receiver. */
static inline int zizhan_audio_receiver_cmd_for_mode(const char *mode)
{
    return zizhan_audio_mode_is_voice_chat(mode) ? ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER : ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER;
}

/* ... and for overrideOutputAudioPort inside this process's VoiceChat: Speaker wins, None keeps the
 * receiver. Outside VoiceChat the process does not own the receiver: 0, nothing is written. */
static inline int zizhan_audio_receiver_cmd_for_port(bool voice_chat_active, unsigned long port)
{
    if (!voice_chat_active) {
        return 0;
    }
    return port == ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER ? ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER
                                                      : ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER;
}

/* What -[AVAudioSession mode] reports: VoiceChat when this layer mapped it to Default. */
static inline bool zizhan_audio_report_voice_chat(const char *actual_mode, bool mapped)
{
    return mapped && actual_mode != NULL && strcmp(actual_mode, ZIZHAN_AUDIO_MODE_DEFAULT) == 0;
}

/* WebKit's GPU process (the XPC service executable; argv[0] basename). It owns Safari's and every
 * WKWebView's AVAudioSession; only the route-sharing hook is installed there. */
static inline bool zizhan_audio_is_webkit_gpu_process(const char *name)
{
    return name != NULL && strcmp(name, "com.apple.WebKit.GPU") == 0;
}

/* OBS-13: System media daemons that configure AVAudioSession routeSharingPolicy=LongFormAudio/Video
 * on behalf of Safari / AVPlayer (com.apple.WebKit.GPU and mediaplaybackd). Only the lightweight
 * route-sharing downgrade hook runs in these daemons. */
static inline bool zizhan_audio_is_media_route_daemon(const char *name)
{
    return zizhan_audio_is_webkit_gpu_process(name) ||
           (name != NULL && strcmp(name, "mediaplaybackd") == 0);
}

/* Which AVAudioSession methods ui_compat18.c replaces (method_setImplementation). An opt-out removes
 * its hooks instead of installing pass-through ones. */
#define ZIZHAN_AVAS_HOOK_RECEIVER 0x1u      /* setMode:error:, overrideOutputAudioPort:error: (pre-pack-A pair) */
#define ZIZHAN_AVAS_HOOK_VOICE_MAP 0x2u     /* setCategory:mode:options:error:, mode, setCategory:error:,
                                             * setCategory:withOptions:error: */
#define ZIZHAN_AVAS_HOOK_ROUTE_SETTER 0x4u  /* setCategory:mode:routeSharingPolicy:options:error: */
#define ZIZHAN_AVAS_HOOK_ROUTE_GETTER 0x8u  /* routeSharingPolicy */
#define ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY 0x10u /* setActive:error:, setActive:withOptions:error: */

static inline unsigned zizhan_audio_hook_plan(bool app_process, bool native_voice_chat, bool native_long_form)
{
    unsigned plan = 0u;
    if (app_process) {
        plan |= ZIZHAN_AVAS_HOOK_RECEIVER;
        if (!native_voice_chat) {
            plan |= ZIZHAN_AVAS_HOOK_VOICE_MAP;
        }
    }
    if (!native_long_form) {
        plan |= ZIZHAN_AVAS_HOOK_ROUTE_SETTER | ZIZHAN_AVAS_HOOK_ROUTE_GETTER;
    } else if (plan & ZIZHAN_AVAS_HOOK_VOICE_MAP) {
        /* The full setter also carries a VoiceChat mode; the policy itself passes through unchanged. */
        plan |= ZIZHAN_AVAS_HOOK_ROUTE_SETTER;
    }
    return plan;
}

/* Phase 57: Extended hook plan including universal wake/foreground AVAudioSession activation
 * self-healing retry across all app processes and media route daemons (Safari WebKit.GPU,
 * mediaplaybackd, Bilibili, Xiaohongshu, etc.). Opt-out: zizhan_no_audio_retry=1.
 * When native_long_form=true on a media route daemon, the daemon keeps plan==0 (zero hooks). */
static inline unsigned zizhan_audio_hook_plan_ex(
    bool app_process, bool native_voice_chat, bool native_long_form, bool retry_disabled)
{
    unsigned plan = zizhan_audio_hook_plan(app_process, native_voice_chat, native_long_form);
    if (!retry_disabled && (app_process || !native_long_form)) {
        plan |= ZIZHAN_AVAS_HOOK_ACTIVATE_RETRY;
    }
    return plan;
}

/* Phase 56: Transient AVAudioSession activation errors seen immediately after deep-sleep wake
 * or background-to-foreground resume while audiomxd / ZizhanAudio HAL re-establishes the route.
 * Values match AVFAudio AVAudioSessionErrorCode FourCCs + OSStatus param/unspecified (-50). */
#define ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING    561015905L  /* '!pla' (AVAudioSessionErrorCodeCannotStartPlaying) */
#define ZIZHAN_AVAS_ERR_CANNOT_INTERRUPT_OTHERS 560557684L  /* '!int' (AVAudioSessionErrorCodeCannotInterruptOthers) */
#define ZIZHAN_AVAS_ERR_RESOURCE_NOT_AVAIL      561145187L  /* '!rec' (AVAudioSessionErrorCodeCannotStartRecording; legacy macro name kept) */
#define ZIZHAN_AVAS_ERR_MEDIA_SERVICES_FAILED   1836282486L /* 'msrv' (AVAudioSessionErrorCodeMediaServicesFailed) */
#define ZIZHAN_AVAS_ERR_IS_BUSY                 560030580L  /* '!act' (AVAudioSessionErrorCodeIsBusy) */
#define ZIZHAN_AVAS_ERR_UNSPECIFIED             (-50L)

static inline bool zizhan_audio_is_transient_activate_error(long err_code)
{
    return err_code == ZIZHAN_AVAS_ERR_CANNOT_START_PLAYING ||
           err_code == ZIZHAN_AVAS_ERR_CANNOT_INTERRUPT_OTHERS ||
           err_code == ZIZHAN_AVAS_ERR_RESOURCE_NOT_AVAIL ||
           err_code == ZIZHAN_AVAS_ERR_MEDIA_SERVICES_FAILED ||
           err_code == ZIZHAN_AVAS_ERR_IS_BUSY ||
           err_code == ZIZHAN_AVAS_ERR_UNSPECIFIED;
}

/* Bounded 1-shot retry policy for -[AVAudioSession setActive:YES (withOptions:)error:] after
 * wake / foreground transitions. Never retries deactivation, permission denials, or >1 attempt. */
static inline bool zizhan_audio_should_retry_activate(
    bool active, bool ok, long err_code, unsigned attempt, bool retry_disabled)
{
    if (!active || ok || retry_disabled || attempt > 0u) {
        return false;
    }
    return zizhan_audio_is_transient_activate_error(err_code);
}

/* Reentrancy-guarded decision when both setActive:error: and setActive:withOptions:error: are
 * hooked: only the outermost call (depth == 0) may sleep and issue the single bounded retry, so
 * internal AVFAudio forwarding between selectors never doubles the 50 ms delay or retry count. */
static inline bool zizhan_audio_should_retry_activate_nested(
    bool active, bool ok, long err_code, unsigned attempt, unsigned depth, bool retry_disabled)
{
    if (depth > 0u) {
        return false;
    }
    return zizhan_audio_should_retry_activate(active, ok, err_code, attempt, retry_disabled);
}

/* Phase 89 C2: On this port audiomxd rejects background audio assertions for third-party apps
 * ("background audio processAllowed = 0"), yet an app that leaves its Playback AVAudioSession
 * active across backgrounding (e.g. KumoneIOS calling setActive:YES at idle launch and never
 * deactivating) stalls subsequent cold-launched Playback clients (Safari WebKit.GPU /
 * mediaplaybackd and bili-universal) from reaching ZizhanAudio HAL StartIO.
 * Release the app process's active AVAudioSession on UIApplicationDidEnterBackgroundNotification
 * with NotifyOthersOnDeactivation (1). Media route daemons (app_process=false) are untouched.
 * Opt-out: zizhan_audio_keep_bg=1. */
#define ZIZHAN_AVAS_DEACTIVATE_NOTIFY_OTHERS 1ul

static inline bool zizhan_audio_should_deactivate_on_background(
    bool app_process, bool session_active, bool keep_bg)
{
    return app_process && session_active && !keep_bg;
}

static inline bool zizhan_audio_should_log_activate(unsigned depth, unsigned prev_count, unsigned max_logs)
{
    return depth == 0u && prev_count < max_logs;
}

static inline bool zizhan_audio_should_log_category(
    unsigned depth, unsigned prev_count, unsigned max_logs, bool ok)
{
    return depth == 0u && (prev_count < max_logs || !ok);
}

/* Phase 97C / 98A (Carbon R12 -> R13 C2 / OBS-17):
 * Phase 97C dual-wave live verification refuted the R12 ObjC prewarm-latch hypothesis, and
 * Carbon R13 proved MediaExperience _cmsmUpdatePrewarmStateOfAudioDeviceAndVibrator is a
 * single `ret` instruction. Default prewarm_mode is therefore restored to 1 (stock native
 * pass-through); explicit zizhan_audio_prewarm=0 (strip) and =2 (skip mediaplaybackd)
 * remain available for A/B diagnostics.
 *
 * The true culprit is audiomxd AVHapticServer -> SynthOutput::StartPrewarm() ->
 * AQMEIO_HAL::startNullIOProc() -> AudioDeviceStart('vdef', NULL) leaked across
 * AQMEIO_HAL::RouteChanged. Phase 98A coordinates:
 *   1. Blocking UIFeedbackGenerator -prepare when zizhan_haptics_dry=1 (opt-out: zizhan_haptic_prewarm_native=1).
 *   2. Posting com.zizhan.audio.drain_vdef before top-level non-prewarm AVAudioSession setActive:YES.
 *   3. Posting drain_vdef + 1x bounded retry when AudioQueueStart hits -66681 (kAudioQueueErr_CannotStart).
 * All Phase 98A drain/retry actions are disabled together by zizhan_vdef_guard=0. */
#define ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM 0x20000000ul
#define ZIZHAN_AVAS_PREWARM_MODE_DEFAULT 1
#define ZIZHAN_AQ_ERR_CANNOT_START (-66681)
#ifndef ZIZHAN_VDEF_NOTIFY_NAME
#define ZIZHAN_VDEF_NOTIFY_NAME "com.zizhan.audio.drain_vdef"
#endif

static inline int zizhan_audio_prewarm_mode_from_flags(bool opt_strip_0, bool opt_skip_2)
{
    if (opt_strip_0) {
        return 0;
    }
    if (opt_skip_2) {
        return 2;
    }
    return ZIZHAN_AVAS_PREWARM_MODE_DEFAULT;
}

static inline bool zizhan_audio_should_block_haptic_prepare(
    bool haptics_dry, bool haptic_prewarm_native)
{
    return haptics_dry && !haptic_prewarm_native;
}

static inline bool zizhan_audio_should_drain_vdef_before_activate(
    bool active, unsigned long opts, unsigned depth, bool guard_disabled)
{
    if (!active || depth > 0u || guard_disabled) {
        return false;
    }
    return (opts & ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM) == 0ul;
}

static inline bool zizhan_audio_should_retry_aq_start(int32_t rc, bool guard_disabled)
{
    return rc == ZIZHAN_AQ_ERR_CANNOT_START && !guard_disabled;
}

static inline bool zizhan_audio_should_skip_prewarm_activate(
    const char *progname,
    bool active,
    unsigned long opts,
    int prewarm_mode)
{
    if (!active || prewarm_mode != 2) {
        return false;
    }
    if (opts != ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM) {
        return false;
    }
    if (!progname) {
        return false;
    }
    return strcmp(progname, "mediaplaybackd") == 0;
}

static inline unsigned long zizhan_audio_effective_activate_options(
    bool active,
    unsigned long opts,
    int prewarm_mode)
{
    if (!active || prewarm_mode == 1) {
        return opts;
    }
    return (opts & ~ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM);
}

/* Phase 98D (OBS-17 / C2): Before top-level non-prewarm AVAudioSession setActive:YES,
 * if the session's current IOBufferDuration has jumped above 30 ms (>1440 frames, e.g.
 * 4096 frames = 85.33 ms after Safari/mediaplaybackd), request 1024/48000 s (21.33 ms)
 * so WebKit.GPU and bili-universal start AudioQueue in the healthy 1024-frame regime.
 * Single-arg rollback: zizhan_fsiz_fix=0. */
#define ZIZHAN_AUDIO_TARGET_IO_BUFFER_SEC (1024.0 / 48000.0)
#define ZIZHAN_AUDIO_IO_BUFFER_HIGH_SEC 0.030

static inline bool zizhan_audio_should_reset_io_buffer_before_activate(
    bool active,
    unsigned long opts,
    unsigned depth,
    double cur_io_sec,
    bool fsiz_fix_disabled)
{
    if (fsiz_fix_disabled || !active || depth > 0u) {
        return false;
    }
    if ((opts & ZIZHAN_AVAS_ACTIVATE_OPT_PREWARM) != 0ul) {
        return false;
    }
    if (!(cur_io_sec > ZIZHAN_AUDIO_IO_BUFFER_HIGH_SEC) || !(cur_io_sec < 10.0)) {
        return false;
    }
    return true;
}

#ifdef __cplusplus
}
#endif

#endif
