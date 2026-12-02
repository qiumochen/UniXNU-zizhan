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
 * Opt-outs (boot arguments, absent = fix on): zizhan_longform_route=1 keeps the stock long-form
 * policy; zizhan_voicechat_native=1 passes VoiceChat through to AVAudioSession unchanged. */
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

/* Kernel speaker/receiver arming for a mode change: VoiceChat selects the top receiver. */
static inline int zizhan_audio_receiver_cmd_for_mode(const char *mode)
{
    return zizhan_audio_mode_is_voice_chat(mode) ? ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER : ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER;
}

/* ... and for overrideOutputAudioPort: Speaker always wins, None keeps the VoiceChat choice. */
static inline int zizhan_audio_receiver_cmd_for_port(bool voice_chat_active, unsigned long port)
{
    if (port == ZIZHAN_AUDIO_PORT_OVERRIDE_SPEAKER) {
        return ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER;
    }
    return voice_chat_active ? ZIZHAN_AUDIO_RECEIVER_CMD_RECEIVER : ZIZHAN_AUDIO_RECEIVER_CMD_SPEAKER;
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

#ifdef __cplusplus
}
#endif

#endif
