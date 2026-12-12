// SPDX-License-Identifier: BSD-2-Clause-Patent
// zizhan F-03b: zizhan_webkit_gpu_inject=0 runtime switch (userland/zizhan-inject18.h), ASan/UBSan, no phone.
// argv[1] = the init.c injection list as built (library path + process names).
#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "zizhan-inject18.h"

static int count_word(const char *list, const char *word)
{
    int n = 0;
    char copy[ZIZHAN_EXEC_INJECT_MAX];
    snprintf(copy, sizeof copy, "%s", list);
    for (char *t = strtok(copy, " "); t; t = strtok(NULL, " ")) {
        if (strcmp(t, word) == 0) {
            ++n;
        }
    }
    return n;
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    const char *built = argv[1];
    char out[ZIZHAN_EXEC_INJECT_MAX];
    assert(strlen(built) + 1u <= sizeof out);
    assert(count_word(built, ZIZHAN_WEBKIT_GPU_PROCESS) == 1);

    /* Default (no switch, unrelated arguments, or =1): byte-for-byte the built list, GPU process included. */
    static const char *const keep[] = {
        "", "pong_autoreset=300 zizhan_longform_route=1", "zizhan_webkit_gpu_inject=1",
        "zizhan_webkit_gpu_inject=00", "xzizhan_webkit_gpu_inject=0", "zizhan_webkit_gpu_inject=0x",
    };
    for (size_t i = 0; i < sizeof keep / sizeof keep[0]; ++i) {
        assert(zizhan_inject_filter(keep[i], built, out, sizeof out) == 0);
        assert(strcmp(out, built) == 0);
    }
    assert(zizhan_inject_filter(NULL, built, out, sizeof out) == 0 && strcmp(out, built) == 0);

    /* Switch off, at any position and with tabs: only that name leaves the list, order kept. */
    static const char *const off[] = {
        "zizhan_webkit_gpu_inject=0", "pong_touch=1 zizhan_webkit_gpu_inject=0",
        "zizhan_webkit_gpu_inject=0 pong_wifi=1", "a=1\tzizhan_webkit_gpu_inject=0\tb=2",
    };
    for (size_t i = 0; i < sizeof off / sizeof off[0]; ++i) {
        assert(zizhan_inject_filter(off[i], built, out, sizeof out) == 1);
        assert(count_word(out, ZIZHAN_WEBKIT_GPU_PROCESS) == 0);
        assert(strncmp(out, "/pong/libpong-ui18.dylib ", 25) == 0);
        assert(count_word(out, "SpringBoard") == 1 && count_word(out, "MobileSlideShow") == 1);
        assert(strlen(out) + strlen(ZIZHAN_WEBKIT_GPU_PROCESS) + 1u == strlen(built));
    }

    /* Prefix-similar names are never dropped; repeated names all are. */
    assert(zizhan_inject_filter("zizhan_webkit_gpu_inject=0",
                                "/lib com.apple.WebKit.GPUx com.apple.WebKit.GPU SpringBoard com.apple.WebKit.GPU",
                                out, sizeof out) == 2);
    assert(strcmp(out, "/lib com.apple.WebKit.GPUx SpringBoard") == 0);

    /* Bounded output: too small fails closed with an empty string (init then uses the built list). */
    char tiny[8];
    assert(zizhan_inject_filter("", built, tiny, sizeof tiny) == -1 && tiny[0] == '\0');
    assert(zizhan_inject_filter("zizhan_webkit_gpu_inject=0", built, tiny, sizeof tiny) == -1 && tiny[0] == '\0');
    assert(zizhan_inject_filter("", NULL, out, sizeof out) == -1 && out[0] == '\0');
    assert(zizhan_inject_filter("", built, out, 0) == -1);
    puts("PASS zizhan-inject18: default injects com.apple.WebKit.GPU, zizhan_webkit_gpu_inject=0 removes only it");
    return 0;
}
