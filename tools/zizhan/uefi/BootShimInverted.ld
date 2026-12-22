OUTPUT_ARCH(aarch64)
ENTRY(_Head)
SECTIONS
{
  . = 0;
  .text : {
    *(.text.BootShim)
    *(.text.BootShimC)
    *(.text*)
    *(.rodata*)
    *(.data.BootShimStack)
    *(.data*)
    . = ALIGN(16);
  }
  . = ALIGN(16);
  _Payload = .;
  /DISCARD/ : { *(.comment) *(.note*) *(.eh_frame*) }
}
