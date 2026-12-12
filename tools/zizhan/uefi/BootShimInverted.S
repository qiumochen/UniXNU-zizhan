/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * DU-804: Zizhan M4 Route 2 Inverted BootShim (0 ms default stock Android).
 *
 * Unlike M3 (which defaulted to UEFI and required RAM magic 0x5241 to enter
 * Android — causing warm-reset loops whenever RAM magic was lost), M4 inverts
 * the polarity:
 *   - Default (no trigger): 0 ms straight jump to stock Android Image
 *     (x0 = ABL FDT untouched, x1=x2=x3=0, stock initrd preserved).
 *   - One-shot trigger (high-RAM 0x880000000 or low-RAM 0x85600000 filled with
 *     128 x 0x494F "IO" magic, or ZIZHAN_FORCE_UEFI=1 for RAM rehearsal):
 *     clear & dc civac both trigger regions BEFORE jumping, arm 120 s Gunyah
 *     WDT, record Android direct handoff at 0xA75FF000, patch /chosen initrd
 *     if PONGFAT size > 0, and enter UEFI FD at FD_BASE.
 */
.global _Head
_Head:
  adr   x1, _Payload
  b     _Start

#if REQUIRES_KERNEL_HEADER == 1
_StackBase:
  .quad 0
_StackSize:
  .quad FD_SIZE + (_Payload - _Head)
  .quad 0
  .quad 0
  .quad 0
  .quad 0
  .ascii "ARM\x64"
  .long 0
#endif

_Start:
#if ZIZHAN_FORCE_UEFI == 1
  b     _EnterUefi
#endif
  /* Check one-shot iPadOS/UEFI trigger magic 0x494F ("IO") x 128 at 0x880000000 */
  mov   w7, #0x494F
  ldr   x4, =0x880000000
  mov   x6, #128
_TrigLoopHigh:
  ldrh  w5, [x4], #2
  cmp   w5, w7
  b.ne  _TrigLow
  subs  x6, x6, #1
  b.ne  _TrigLoopHigh
  b     _ClearAndEnterUefi

_TrigLow:
  ldr   x4, =0x85600000
  mov   x6, #128
_TrigLoopLow:
  ldrh  w5, [x4], #2
  cmp   w5, w7
  b.ne  _AndroidDefault
  subs  x6, x6, #1
  b.ne  _TrigLoopLow

_ClearAndEnterUefi:
  /* Clear BOTH one-shot trigger copies BEFORE entering UEFI so any crash or
   * warm reset automatically falls back to stock Android in 0 ms. */
  ldr   x4, =0x880000000
  mov   x10, #2
_ClearCopy:
  mov   x6, #4
_ClearLine:
  mov   x8, x4
  mov   x9, #8
_ClearWords:
  str   xzr, [x8], #8
  subs  x9, x9, #1
  b.ne  _ClearWords
  dc    civac, x4
  add   x4, x4, #64
  subs  x6, x6, #1
  b.ne  _ClearLine
  ldr   x4, =0x85600000
  subs  x10, x10, #1
  b.ne  _ClearCopy
  dsb   sy

_EnterUefi:
  mov   x19, x0                 /* ABL FDT */
  mov   x20, x1                 /* _Payload */
  /* Arm 120 s Gunyah WDT before UEFI so any hang resets back to stock Android */
  ldr   x0, =0x86000005
  mov   x1, #2
  mov   x2, #0
  mov   x3, #0
  smc   #0
  ldr   x0, =0x86000008
  ldr   x1, =120000
  mov   x2, x1
  mov   x3, #0
  smc   #0
  ldr   x0, =0x86000005
  mov   x1, #3
  mov   x2, #0
  mov   x3, #0
  smc   #0

  mov   x21, sp
  ldr   x9, =0xA74FF000
  mov   sp, x9
  mov   x0, x19
  adr   x1, _Head
  ldr   x2, _AndroidOffset
  ldr   x3, _AndroidSize
  ldr   x4, _AndroidCrc
  bl    pong_record_direct
  ldr   x3, _PongFatSize
  cbz   x3, _SkipFdtInitrd
  ldr   x2, _PongFatOffset
  add   x2, x20, x2
  add   x3, x2, x3
  mov   x0, x19
  mov   x1, x2
  mov   x2, x3
  bl    pong_fdt_set_initrd
_SkipFdtInitrd:
  mov   sp, x21
  mov   x0, x19
  mov   x1, x20
  ldr   x4, _FdOffset
  add   x4, x1, x4
  ldr   x5, =FD_BASE
  cmp   x4, x5
  beq   _Entry
  ldr   x6, =FD_SIZE
_CopyLoop:
  ldp   x2, x3, [x4], #16
  stp   x2, x3, [x5], #16
  subs  x6, x6, #16
  b.ne  _CopyLoop
  ldr   x5, =FD_BASE
_Entry:
  br    x5

_AndroidDefault:
  /* 0 ms default path: preserve x0 (ABL FDT), zero x1..x3, jump to Android Image */
  ldr   x6, _AndroidOffset
  cbz   x6, _EnterUefi          /* safety guard: if no Android payload, fall back to UEFI */
  mov   x1, xzr
  mov   x2, xzr
  mov   x3, xzr
  adr   x5, _Head
  add   x5, x5, x6
  br    x5

.text
.align 4
.align 3
_AndroidOffset:
  .quad 0x1111111111111111
_PongFatOffset:
  .quad 0x2222222222222222
_PongFatSize:
  .quad 0x3333333333333333
_FdOffset:
  .quad 0x4444444444444444
_AndroidSize:
  .quad 0
_AndroidCrc:
  .quad 0
.ltorg
