/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* DAILY-02 (D2-03): Zizhan virtual Bluetooth TTY open/close state machine.
 *
 * Fixes deterministic EBADF in bluetoothd / BlueTool virtual H4 transport
 * when opening "<BT_VIRT>-out" hits EBUSY on a second open and falls back to
 * dup(write_fd): previously bt_virt_open opened "-in" with O_WRONLY, so the
 * duplicated descriptor rejected every read() with EBADF, and closing the
 * descriptor left a stale cached write_fd across daemon soft-restarts.
 *
 * Gate B merge 2-line hook point in userland/bt_compat18.c:
 *   1. #include "zizhan-bt-virt-open18.h"  (keep static ZizhanBtVirtState g_bt_virt = {-1, -1, -1};)
 *   2. Delegate bt_virt_open() to zizhan_bt_virt_open_with(&g_bt_virt, BT_VIRT_NAME, path, flags, ...)
 *      and call zizhan_bt_virt_note_close(&g_bt_virt, fd) inside the close() interposer.
 */
#ifndef ZIZHAN_BT_VIRT_OPEN18_H
#define ZIZHAN_BT_VIRT_OPEN18_H

#include <errno.h>
#include <fcntl.h>
#include <stddef.h>
#include <string.h>
#include <unistd.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef struct {
    int write_fd;
    int tx_fd;
    int rx_fd;
} ZizhanBtVirtState;

typedef int (*ZizhanBtTtyOpenFn)(int open_flags, void *ctx);

static inline void zizhan_bt_virt_state_init(ZizhanBtVirtState *st)
{
    if (!st) {
        return;
    }
    st->write_fd = -1;
    st->tx_fd = -1;
    st->rx_fd = -1;
}

static inline int zizhan_bt_fd_is_readable(int fd)
{
    if (fd < 0) {
        return 0;
    }
    int fl = fcntl(fd, F_GETFL);
    if (fl < 0) {
        return 0;
    }
    int acc = fl & O_ACCMODE;
    return (acc == O_RDONLY || acc == O_RDWR) ? 1 : 0;
}

static inline void zizhan_bt_virt_note_close(ZizhanBtVirtState *st, int fd)
{
    if (!st || fd < 0) {
        return;
    }
    if (st->write_fd == fd) {
        st->write_fd = -1;
    }
    if (st->tx_fd == fd) {
        st->tx_fd = -1;
    }
    if (st->rx_fd == fd) {
        st->rx_fd = -1;
    }
}

/* Returns:
 *  >= 0 : opened / duplicated file descriptor for "<prefix>-in" or "<prefix>-out"
 *  -1   : matched "<prefix>-in" or "<prefix>-out", but underlying TTY open failed (errno preserved)
 *  -2   : path does not match "<prefix>-in" or "<prefix>-out" (caller should fall through to regular open)
 */
static inline int zizhan_bt_virt_open_with(
    ZizhanBtVirtState *st,
    const char *virt_prefix,
    const char *path,
    int flags,
    ZizhanBtTtyOpenFn tty_open_fn,
    void *ctx)
{
    if (!st || !virt_prefix || !path || !tty_open_fn) {
        errno = EINVAL;
        return -1;
    }
    size_t n = strlen(virt_prefix);
    if (strncmp(path, virt_prefix, n) != 0) {
        return -2;
    }
    const char *suffix = path + n;
    int nonblock = flags & O_NONBLOCK;
    int fd = -1;

    if (strcmp(suffix, "-in") == 0) {
        /* Prefer O_RDWR so a later "-out" EBUSY fallback can dup() a readable description.
         * Fall back to O_WRONLY only when a synthetic unidirectional FIFO rejects O_RDWR
         * (never retry when the device node itself is missing with ENOENT). */
        fd = tty_open_fn(O_RDWR | O_NOCTTY | nonblock, ctx);
        if (fd < 0 && errno != ENOENT) {
            fd = tty_open_fn(O_WRONLY | O_NOCTTY | nonblock, ctx);
        }
        st->write_fd = fd;
        st->tx_fd = fd;
        return fd;
    }

    if (strcmp(suffix, "-out") == 0) {
        fd = tty_open_fn(O_RDWR | O_NOCTTY | nonblock, ctx);
        if (fd < 0 && errno != ENOENT) {
            fd = tty_open_fn(O_RDONLY | O_NOCTTY | nonblock, ctx);
        }
        if (fd < 0 && st->write_fd >= 0) {
            int saved_err = errno ? errno : EBUSY;
            if (zizhan_bt_fd_is_readable(st->write_fd)) {
                fd = dup(st->write_fd);
                if (fd >= 0 && nonblock != 0) {
                    int cur_fl = fcntl(fd, F_GETFL);
                    if (cur_fl >= 0 && (cur_fl & O_NONBLOCK) == 0) {
                        (void)fcntl(fd, F_SETFL, cur_fl | O_NONBLOCK);
                    }
                }
            } else {
                errno = saved_err;
                fd = -1;
            }
        }
        st->rx_fd = fd;
        return fd;
    }

    return -2;
}

#ifdef __cplusplus
}
#endif

#endif /* ZIZHAN_BT_VIRT_OPEN18_H */
