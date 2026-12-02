/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* zizhan F-03b runtime switch for the UI library injection list (kern.exec_inject, XNU patch 0047).
 *
 * Daily fix pack A adds com.apple.WebKit.GPU to the processes that load /pong/libpong-ui18.dylib, so
 * Safari's audio session gets the route-sharing policy. If the sandboxed XPC service ever rejects the
 * injected library, the boot argument zizhan_webkit_gpu_inject=0 removes that one name from the list
 * PID 1 hands to the kernel: no OS-window rebuild is needed to fall back. Absent = injected (default).
 *
 * Pure and freestanding: userland/init.c uses it with libmini, tools/zizhan/tests/zizhan-inject18.c on the
 * host under ASan/UBSan. */
#ifndef ZIZHAN_INJECT18_H
#define ZIZHAN_INJECT18_H

#ifndef MINI_H
#include <stddef.h>
#include <string.h>
#endif

#define ZIZHAN_WEBKIT_GPU_PROCESS "com.apple.WebKit.GPU"
#define ZIZHAN_WEBKIT_GPU_INJECT_OFF "zizhan_webkit_gpu_inject=0"
/* sysctl_exec_inject keeps at most this many bytes including the terminator. */
#define ZIZHAN_EXEC_INJECT_MAX 512u

static inline int zizhan_inject_is_space(char c)
{
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}

/* True when the whitespace-separated word token appears in args exactly (not as a prefix). */
static inline int zizhan_inject_has_word(const char *args, const char *token)
{
    if (!args || !token || !token[0]) {
        return 0;
    }
    const size_t n = strlen(token);
    const char *p = args;
    while (*p) {
        while (zizhan_inject_is_space(*p)) {
            ++p;
        }
        const char *word = p;
        while (*p && !zizhan_inject_is_space(*p)) {
            ++p;
        }
        if ((size_t)(p - word) == n && strncmp(word, token, n) == 0) {
            return 1;
        }
    }
    return 0;
}

/* Copies the injection list (library path, then process names, space separated) into out. With
 * zizhan_webkit_gpu_inject=0 in bootargs every com.apple.WebKit.GPU word is left out and the remaining
 * words are joined by single spaces; otherwise the list is copied byte for byte.
 * Returns the number of names dropped, or -1 when out cannot hold the result (out is then "" ). */
static inline int zizhan_inject_filter(const char *bootargs, const char *list, char *out, size_t cap)
{
    if (!out || cap == 0u) {
        return -1;
    }
    out[0] = '\0';
    if (!list) {
        return -1;
    }
    if (!zizhan_inject_has_word(bootargs, ZIZHAN_WEBKIT_GPU_INJECT_OFF)) {
        const size_t len = strlen(list);
        if (len + 1u > cap) {
            return -1;
        }
        memcpy(out, list, len + 1u);
        return 0;
    }
    const size_t drop_len = strlen(ZIZHAN_WEBKIT_GPU_PROCESS);
    size_t used = 0u;
    int dropped = 0;
    const char *p = list;
    while (*p) {
        while (zizhan_inject_is_space(*p)) {
            ++p;
        }
        const char *word = p;
        while (*p && !zizhan_inject_is_space(*p)) {
            ++p;
        }
        const size_t n = (size_t)(p - word);
        if (n == 0u) {
            continue;
        }
        if (n == drop_len && strncmp(word, ZIZHAN_WEBKIT_GPU_PROCESS, n) == 0) {
            ++dropped;
            continue;
        }
        const size_t need = n + (used ? 1u : 0u);
        if (used + need + 1u > cap) {
            out[0] = '\0';
            return -1;
        }
        if (used) {
            out[used++] = ' ';
        }
        memcpy(out + used, word, n);
        used += n;
        out[used] = '\0';
    }
    return dropped;
}

#endif
