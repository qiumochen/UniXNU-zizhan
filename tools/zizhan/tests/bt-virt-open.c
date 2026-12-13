/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#define _DEFAULT_SOURCE 1
#include "../../../userland/zizhan-bt-virt-open18.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

struct mock_tty_ctx {
    int base_fd;
    int opened_count;
    int force_wronly_only;
    int refuse_second_open;
    int last_flags;
};

static int mock_tty_open(int open_flags, void *raw_ctx)
{
    struct mock_tty_ctx *ctx = (struct mock_tty_ctx *)raw_ctx;
    ctx->last_flags = open_flags;
    int acc = open_flags & O_ACCMODE;
    if (ctx->refuse_second_open && ctx->opened_count >= 1) {
        errno = EBUSY;
        return -1;
    }
    if (ctx->force_wronly_only && acc == O_RDWR) {
        errno = ENXIO;
        return -1;
    }
    if (ctx->force_wronly_only && acc == O_RDONLY) {
        errno = EBUSY;
        return -1;
    }
    int d = dup(ctx->base_fd);
    if (d >= 0) {
        ctx->opened_count += 1;
    }
    return d;
}

static void test_ebusy_fallback_bidirectional_rw(void)
{
    int sv[2] = {-1, -1};
    assert(socketpair(AF_UNIX, SOCK_STREAM, 0, sv) == 0);

    struct mock_tty_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.base_fd = sv[0];
    ctx.refuse_second_open = 1;

    ZizhanBtVirtState st;
    zizhan_bt_virt_state_init(&st);

    /* 1. Unrelated path returns -2 so regular open() handles it */
    assert(zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/etc/hosts", O_RDONLY, mock_tty_open, &ctx) == -2);

    /* 2. "-in" opens with O_RDWR | O_NOCTTY */
    int tx_fd = zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-in", O_WRONLY, mock_tty_open, &ctx);
    assert(tx_fd >= 0);
    assert((ctx.last_flags & O_ACCMODE) == O_RDWR);
    assert(zizhan_bt_fd_is_readable(tx_fd) == 1);

    /* 3. "-out" hits EBUSY on second open -> safely dups readable write_fd with O_NONBLOCK */
    int rx_fd = zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-out", O_RDONLY | O_NONBLOCK, mock_tty_open, &ctx);
    assert(rx_fd >= 0);
    assert(rx_fd != tx_fd);
    assert((fcntl(rx_fd, F_GETFL) & O_NONBLOCK) != 0);

    /* 4. Both write(tx_fd) and read(rx_fd) succeed with ZERO EBADF! */
    const uint8_t hci_cmd[4] = {0x01, 0x03, 0x0c, 0x00};
    const uint8_t hci_evt[7] = {0x04, 0x0e, 0x04, 0x01, 0x03, 0x0c, 0x00};
    assert(write(tx_fd, hci_cmd, sizeof(hci_cmd)) == (ssize_t)sizeof(hci_cmd));
    uint8_t peer_rx[4] = {0};
    assert(read(sv[1], peer_rx, sizeof(peer_rx)) == (ssize_t)sizeof(peer_rx));
    assert(memcmp(peer_rx, hci_cmd, sizeof(hci_cmd)) == 0);

    assert(write(sv[1], hci_evt, sizeof(hci_evt)) == (ssize_t)sizeof(hci_evt));
    uint8_t host_rx[7] = {0};
    ssize_t got = read(rx_fd, host_rx, sizeof(host_rx));
    assert(got == (ssize_t)sizeof(hci_evt));
    assert(memcmp(host_rx, hci_evt, sizeof(hci_evt)) == 0);

    /* 5. Closing tx_fd and rx_fd clears cached descriptors so soft-restart never dups a stale FD */
    close(rx_fd);
    zizhan_bt_virt_note_close(&st, rx_fd);
    assert(st.rx_fd == -1 && st.write_fd == tx_fd);
    close(tx_fd);
    zizhan_bt_virt_note_close(&st, tx_fd);
    assert(st.write_fd == -1 && st.tx_fd == -1);

    /* With write_fd cleared and second open still EBUSY, "-out" cleanly fails with -1 instead of dup'ing stale FD */
    int retry_rx = zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-out", O_RDONLY, mock_tty_open, &ctx);
    assert(retry_rx == -1);

    close(sv[0]);
    close(sv[1]);
}

static void test_wronly_pipe_never_duped_as_rx(void)
{
    int pfd[2] = {-1, -1};
    assert(pipe(pfd) == 0);
    /* pfd[1] is strictly O_WRONLY */
    assert(zizhan_bt_fd_is_readable(pfd[1]) == 0);
    assert(zizhan_bt_fd_is_readable(pfd[0]) == 1);

    struct mock_tty_ctx ctx;
    memset(&ctx, 0, sizeof(ctx));
    ctx.base_fd = pfd[1];
    ctx.force_wronly_only = 1;
    ctx.refuse_second_open = 1;

    ZizhanBtVirtState st;
    zizhan_bt_virt_state_init(&st);

    int tx_fd = zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-in", O_WRONLY, mock_tty_open, &ctx);
    assert(tx_fd >= 0);
    assert(zizhan_bt_fd_is_readable(tx_fd) == 0);

    /* Because write_fd is O_WRONLY, "-out" MUST NOT dup(write_fd) into a poison rx_fd that fails read() with EBADF */
    int rx_fd = zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-out", O_RDONLY, mock_tty_open, &ctx);
    assert(rx_fd == -1);
    assert(st.rx_fd == -1);

    close(tx_fd);
    zizhan_bt_virt_note_close(&st, tx_fd);
    close(pfd[0]);
    close(pfd[1]);
}

static int mock_tty_enoent(int open_flags, void *raw_ctx)
{
    (void)open_flags;
    int *calls = (int *)raw_ctx;
    *calls += 1;
    errno = ENOENT;
    return -1;
}

static void test_enoent_does_not_retry_twice(void)
{
    ZizhanBtVirtState st;
    zizhan_bt_virt_state_init(&st);
    int calls = 0;
    errno = 0;
    assert(zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-in", O_WRONLY, mock_tty_enoent, &calls) == -1);
    assert(calls == 1 && errno == ENOENT);
    calls = 0;
    errno = 0;
    assert(zizhan_bt_virt_open_with(&st, "/dev/bt-virt", "/dev/bt-virt-out", O_RDONLY, mock_tty_enoent, &calls) == -1);
    assert(calls == 1 && errno == ENOENT);
}

int main(void)
{
    test_ebusy_fallback_bidirectional_rw();
    test_wronly_pipe_never_duped_as_rx();
    test_enoent_does_not_retry_twice();
    puts("PASS bt-virt-open: O_RDWR EBUSY fallback bidirectional read/write, O_WRONLY guard, ENOENT single-try, and close cleanup");
    return 0;
}
