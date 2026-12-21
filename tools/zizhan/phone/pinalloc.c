// pinalloc: create f2fs pinned (GC-immovable), fully allocated files and print
// their physical extents, so XNU can address them as raw UFS windows while
// Android keeps its /data. Freestanding aarch64 Linux binary (no libc).
//
//   pinalloc create [--allow-fragmented] PATH BYTES   new pinned file, fallocated, verified
//   pinalloc map PATH                                 print "pin=N size=S" and "EXT ..."
//
/* Build: clang --target=aarch64-linux-gnu -static -nostdlib -ffreestanding -fno-stack-protector
 *        -O2 -fuse-ld=lld -o pinalloc pinalloc.c */
typedef unsigned long u64;
typedef unsigned int u32;
typedef long i64;

#define AT_FDCWD (-100)
#define O_RDONLY 0
#define O_WRONLY 1
#define O_CREAT 0100
#define O_EXCL 0200
#define F2FS_IOC_SET_PIN_FILE 0x4004f50dUL
#define F2FS_IOC_GET_PIN_FILE 0x8004f50eUL
/* On 64-bit Linux (aarch64), FS_IOC_GETFLAGS = _IOR('f', 1, long) = 0x80086601.
 * In Linux F2FS (fs/f2fs/file.c), F2FS_IOC_GET_PIN_FILE writes i_gc_failures[GC_FAILURE_PIN]
 * (0 for a healthy pinned file), while FS_IOC_GETFLAGS sets FS_NOCOW_FL iff FI_PIN_FILE is set. */
#define FS_IOC_GETFLAGS 0x80086601UL
#define FS_NOCOW_FL 0x00800000UL
#define FS_IOC_FIEMAP 0xc020660bUL
#define FIEMAP_FLAG_SYNC 1u
#define FIEMAP_EXTENT_LAST 1u
#define FIEMAP_EXTENT_UNKNOWN 0x00000002u
#define FIEMAP_EXTENT_DELALLOC 0x00000004u
#define FIEMAP_EXTENT_ENCODED 0x00000008u
#define FIEMAP_EXTENT_NOT_ALIGNED 0x00000100u
#define FIEMAP_EXTENT_DATA_INLINE 0x00000200u
#define FIEMAP_EXTENT_DATA_TAIL 0x00000400u
#define PINALLOC_BAD_EXTENT_FLAGS \
  (FIEMAP_EXTENT_UNKNOWN | FIEMAP_EXTENT_DELALLOC | FIEMAP_EXTENT_ENCODED | \
   FIEMAP_EXTENT_NOT_ALIGNED | FIEMAP_EXTENT_DATA_INLINE | FIEMAP_EXTENT_DATA_TAIL)

struct fiemap_extent { u64 logical, physical, length, r1, r2; u32 flags, r3, r4, r5; };
struct fiemap { u64 start, length; u32 flags, mapped, count, reserved; struct fiemap_extent ext[256]; };

struct pinalloc_extent_scan {
  u64 expected_pos;
  u64 first_phys;
  int have_first;
  int fragmented;
};

static inline int pinalloc_eq(const char *a, const char *b) {
  if (!a || !b) {
    return 0;
  }
  while (*a && *a == *b) {
    a++;
    b++;
  }
  return *a == *b;
}

/* Parse a positive 4 KiB-aligned byte count fitting in signed 64-bit off_t. */
static inline int pinalloc_parse_bytes(const char *s, u64 *out_bytes) {
  if (!s || !*s || !out_bytes) {
    return -1;
  }
  const u64 kMaxOff = 0x7ffffffffffff000UL;
  u64 v = 0;
  while (*s) {
    if (*s < '0' || *s > '9') {
      return -1;
    }
    const u64 d = (u64)(*s - '0');
    if (v > (kMaxOff - d) / 10UL) {
      return -1;
    }
    v = v * 10UL + d;
    s++;
  }
  if (v == 0UL || (v & 4095UL) != 0UL) {
    return -1;
  }
  *out_bytes = v;
  return 0;
}

static inline int pinalloc_scan_extent(struct pinalloc_extent_scan *sc,
                                const struct fiemap_extent *e) {
  if (!sc || !e || e->length == 0UL) {
    return -1;
  }
  if ((e->flags & PINALLOC_BAD_EXTENT_FLAGS) != 0u) {
    return -2;
  }
  if (((e->logical | e->physical | e->length) & 4095UL) != 0UL) {
    return -3;
  }
  if (e->logical != sc->expected_pos) {
    return -4;
  }
  if (e->length > (~0UL - sc->expected_pos)) {
    return -5;
  }
  if (!sc->have_first) {
    if (e->physical == 0UL) {
      return -6;
    }
    sc->first_phys = e->physical;
    sc->have_first = 1;
  } else if (e->physical != sc->first_phys + e->logical) {
    sc->fragmented = 1;
  }
  sc->expected_pos += e->length;
  return 0;
}

static inline u32 pinalloc_resolve_pin_state(i64 get_pin_rc,
                                             u32 gc_failures,
                                             i64 getflags_rc,
                                             u64 fsflags) {
  if (get_pin_rc < 0) {
    return 0u;
  }
  if (getflags_rc == 0 && (fsflags & FS_NOCOW_FL) != 0UL) {
    return 1u;
  }
  if (gc_failures > 0u) {
    return 1u;
  }
  return 0u;
}

static inline int pinalloc_finish_scan(const struct pinalloc_extent_scan *sc,
                                u32 pin,
                                u64 st_size,
                                u64 want_size,
                                int require_contiguous) {
  if (!sc || pin != 1u || st_size < want_size || !sc->have_first || sc->expected_pos < want_size) {
    return -1;
  }
  if (require_contiguous && sc->fragmented) {
    return -2;
  }
  return 0;
}

#ifndef PINALLOC_HOST_TEST
static i64 sys(long n, long a, long b, long c, long d) {
  register long x8 __asm__("x8") = n;
  register long x0 __asm__("x0") = a;
  register long x1 __asm__("x1") = b;
  register long x2 __asm__("x2") = c;
  register long x3 __asm__("x3") = d;
  __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory");
  return x0;
}
enum { SYS_ioctl = 29, SYS_unlinkat = 35, SYS_fallocate = 47, SYS_openat = 56, SYS_close = 57,
       SYS_write = 64, SYS_fstat = 80, SYS_fsync = 82, SYS_exit = 93 };

static struct fiemap fm;

static u64 slen(const char *s) {
  u64 n = 0;
  while (s[n]) {
    n++;
  }
  return n;
}
static void out(const char *s) { sys(SYS_write, 1, (long)s, slen(s), 0); }
static void num(u64 v) {
  char b[24];
  int i = 23;
  b[i] = 0;
  do {
    b[--i] = (char)('0' + (v % 10UL));
    v /= 10UL;
  } while (v);
  out(b + i);
}
static __attribute__((noreturn)) void die_cleanup(const char *what, i64 err, long fd, const char *unlink_path) {
  if (fd >= 0) {
    sys(SYS_close, fd, 0, 0, 0);
  }
  if (unlink_path) {
    sys(SYS_unlinkat, AT_FDCWD, (long)unlink_path, 0, 0);
  }
  out("ERR ");
  out(what);
  out(" errno=");
  num(err < 0 ? (u64)(-err) : (u64)err);
  out("\n");
  sys(SYS_exit, 1, 0, 0, 0);
  __builtin_unreachable();
}

static void map_and_verify(long fd, u64 want_size, int verify_create, int require_contiguous, const char *cleanup_path) {
  u32 gc_failures = 0;
  i64 r_pin = sys(SYS_ioctl, fd, F2FS_IOC_GET_PIN_FILE, (long)&gc_failures, 0);
  u64 fsflags = 0;
  i64 r_flags = sys(SYS_ioctl, fd, FS_IOC_GETFLAGS, (long)&fsflags, 0);
  const u32 eff_pin = pinalloc_resolve_pin_state(r_pin, gc_failures, r_flags, fsflags);
  u64 st[16];
  i64 r = sys(SYS_fstat, fd, (long)st, 0, 0);
  if (r < 0) {
    die_cleanup("fstat", r, fd, cleanup_path);
  }
  out("pin=");
  num(eff_pin);
  out(" size=");
  num(st[6]);
  out("\n");   // struct stat st_size at byte 48 on aarch64
  struct pinalloc_extent_scan scan = {0UL, 0UL, 0, 0};
  u64 pos = 0;
  for (;;) {
    fm.start = pos;
    fm.length = ~0UL;
    fm.flags = FIEMAP_FLAG_SYNC;
    fm.count = 256;
    fm.mapped = 0;
    r = sys(SYS_ioctl, fd, FS_IOC_FIEMAP, (long)&fm, 0);
    if (r < 0) {
      die_cleanup("FIEMAP", r, fd, cleanup_path);
    }
    if (!fm.mapped) {
      break;
    }
    for (u32 i = 0; i < fm.mapped; i++) {
      struct fiemap_extent *e = &fm.ext[i];
      if (verify_create) {
        const int sr = pinalloc_scan_extent(&scan, e);
        if (sr != 0) {
          die_cleanup("bad_extent", sr, fd, cleanup_path);
        }
      }
      out("EXT ");
      num(e->logical);
      out(" ");
      num(e->physical);
      out(" ");
      num(e->length);
      out(" ");
      num(e->flags);
      out("\n");
      pos = e->logical + e->length;
      if (e->flags & FIEMAP_EXTENT_LAST) {
        goto done_extents;
      }
    }
  }
done_extents:
  if (verify_create) {
    const int fr = pinalloc_finish_scan(&scan, eff_pin, st[6], want_size, require_contiguous);
    if (fr == -2) {
      die_cleanup("fragmented", 22, fd, cleanup_path);
    }
    if (fr != 0) {
      die_cleanup("incomplete_pin", 22, fd, cleanup_path);
    }
  }
}

void _start_c(long *sp) {
  long argc = sp[0];
  char **argv = (char **)(sp + 1);
  if (argc == 2 && (pinalloc_eq(argv[1], "--version") || pinalloc_eq(argv[1], "version"))) {
    out("pinalloc 2 (f2fs-nocow-pin,allow-fragmented)\n");
    sys(SYS_exit, 0, 0, 0, 0);
  }
  if ((argc == 4 || argc == 5) && pinalloc_eq(argv[1], "create")) {
    int require_contiguous = 1;
    const char *path = argv[2];
    const char *bytes_arg = argv[3];
    if (argc == 5) {
      if (pinalloc_eq(argv[2], "--allow-fragmented")) {
        require_contiguous = 0;
      } else if (pinalloc_eq(argv[2], "--contiguous") || pinalloc_eq(argv[2], "-c")) {
        require_contiguous = 1;
      } else {
        out("usage: pinalloc create [--allow-fragmented] PATH BYTES | pinalloc map PATH\n");
        sys(SYS_exit, 2, 0, 0, 0);
      }
      path = argv[3];
      bytes_arg = argv[4];
    }
    u64 size = 0;
    if (pinalloc_parse_bytes(bytes_arg, &size) != 0) {
      die_cleanup("invalid_bytes", 22, -1, (const char *)0);
    }
    long fd = sys(SYS_openat, AT_FDCWD, (long)path, O_WRONLY | O_CREAT | O_EXCL, 0600);
    if (fd < 0) {
      die_cleanup("open", fd, -1, (const char *)0);
    }
    u32 one = 1;
    i64 r = sys(SYS_ioctl, fd, F2FS_IOC_SET_PIN_FILE, (long)&one, 0);
    if (r < 0) {
      die_cleanup("SET_PIN_FILE", r, fd, path);
    }
    r = sys(SYS_fallocate, fd, 0, 0, (long)size);
    if (r < 0) {
      die_cleanup("fallocate", r, fd, path);
    }
    r = sys(SYS_fsync, fd, 0, 0, 0);
    if (r < 0) {
      die_cleanup("fsync", r, fd, path);
    }
    sys(SYS_close, fd, 0, 0, 0);
    fd = sys(SYS_openat, AT_FDCWD, (long)path, O_RDONLY, 0);
    if (fd < 0) {
      die_cleanup("reopen", fd, -1, path);
    }
    map_and_verify(fd, size, 1, require_contiguous, path);
    sys(SYS_close, fd, 0, 0, 0);
    sys(SYS_exit, 0, 0, 0, 0);
  }
  if (argc == 3 && pinalloc_eq(argv[1], "map")) {
    long fd = sys(SYS_openat, AT_FDCWD, (long)argv[2], O_RDONLY, 0);
    if (fd < 0) {
      die_cleanup("open", fd, -1, (const char *)0);
    }
    map_and_verify(fd, 0UL, 0, 0, (const char *)0);
    sys(SYS_close, fd, 0, 0, 0);
    sys(SYS_exit, 0, 0, 0, 0);
  }
  out("usage: pinalloc create [--allow-fragmented] PATH BYTES | pinalloc map PATH\n");
  sys(SYS_exit, 2, 0, 0, 0);
}
__asm__(".globl _start\n_start:\n mov x0, sp\n b _start_c\n");
#endif /* PINALLOC_HOST_TEST */
