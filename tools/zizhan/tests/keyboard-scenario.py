#!/usr/bin/env python3
"""Exercise actual opt-in URL token, HID keyboard metadata, and submit-sequence policy without a device."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[3]


def main():
    text = (ROOT / 'userland/zizhan-keyboard-test18.h').read_text()
    touch_text = (ROOT / 'userland/touch.c').read_text()
    assert 'CFSTR("CountryCode")' in touch_text and 'CFSTR("StandardType")' in touch_text
    actual = text[text.index('static unsigned app_ascii_usage'):text.index('static void *app_keyboard_thread')]
    checks = r'''
int main(void){
 bool shift;char value[160];
 assert(app_ascii_usage('a',&shift)==4&&!shift);
 assert(app_ascii_usage('A',&shift)==4&&shift);
 assert(app_ascii_usage(':',&shift)==51&&shift);
 assert(app_ascii_usage('/',&shift)==56&&!shift);
 assert(app_ascii_usage(0x80,&shift)==0);
 assert(app_type_option("x=1 zizhan_type_url=https://example.com/ end=1","zizhan_type_url=",value,sizeof value));
 assert(!strcmp(value,"https://example.com/"));
 assert(!app_type_option("xxzizhan_type_url=https://bad","zizhan_type_url=",value,sizeof value));
 assert(!app_type_option("zizhan_type_url=https://example.com/","zizhan_type_url=",value,5));
 assert(!app_type_option("zizhan_type_url=","zizhan_type_url=",value,sizeof value));

 /* D2-06: HID keyboard CountryCode=33 / StandardType=0 match only PrimaryUsagePage=1, PrimaryUsage=6 */
 int cc=-1,st=-1;
 assert(zizhan_kbd_keyboard_defaults(1,6,&cc,&st) && cc==33 && st==0);
 assert(!zizhan_kbd_keyboard_defaults(0x0d,0x04,&cc,&st));

 /* D2-06: zizhan_key_submit=1/2/3 parsing & MobileSafari IME dual-step submit timing */
 unsigned mode=0;
 assert(zizhan_kbd_parse_submit_mode("zizhan_type_url=https://example.com/",&mode) && mode==1u);
 assert(zizhan_kbd_parse_submit_mode("zizhan_key_submit=2",&mode) && mode==2u);
 assert(zizhan_kbd_parse_submit_mode("zizhan_key_submit=3",&mode) && mode==3u);
 assert(!zizhan_kbd_parse_submit_mode("zizhan_key_submit=0",&mode));
 assert(!zizhan_kbd_parse_submit_mode("zizhan_key_submit=4",&mode));
 assert(!zizhan_kbd_parse_submit_mode("zizhan_key_submit=abc",&mode));

 ZizhanKbdStep steps[4];
 assert(zizhan_kbd_build_submit_sequence(1u,100u,steps,4u)==2u);
 assert(steps[0].usage==40u && steps[0].down && steps[0].delay_after_us==100000u);
 assert(steps[1].usage==40u && !steps[1].down && steps[1].delay_after_us==0u);

 assert(zizhan_kbd_build_submit_sequence(2u,80u,steps,4u)==4u);
 assert(steps[0].usage==40u && steps[0].down && steps[0].delay_after_us==80000u);
 assert(steps[1].usage==40u && !steps[1].down && steps[1].delay_after_us==350000u);
 assert(steps[2].usage==40u && steps[2].down && steps[2].delay_after_us==80000u);
 assert(steps[3].usage==40u && !steps[3].down && steps[3].delay_after_us==0u);

 assert(zizhan_kbd_build_submit_sequence(3u,80u,steps,4u)==4u);
 assert(steps[0].usage==41u && steps[1].usage==41u && steps[1].delay_after_us==350000u);
 assert(steps[2].usage==40u && steps[3].usage==40u);
 assert(zizhan_kbd_build_submit_sequence(2u,80u,steps,3u)==0u);
 puts("PASS actual URL token bounds, ANSI CountryCode/StandardType, and IME dual-submit sequence; no device input claim");
 return 0;
}
'''
    cc = os.environ.get('CC') or shutil.which('clang') or shutil.which('cc') or shutil.which('gcc')
    with tempfile.TemporaryDirectory(prefix='zizhan-keyboard-') as temporary:
        source, executable = Path(temporary) / 'keys.c', Path(temporary) / 'keys'
        source.write_text('#include <stdbool.h>\n#include <stddef.h>\n#include <stdint.h>\n'
                          '#include <string.h>\n#include <assert.h>\n#include <stdio.h>\n' + actual + checks)
        subprocess.run([cc, '-std=c11', '-Wall', '-Wextra', '-Werror', '-Werror=misleading-indentation',
                        '-fsanitize=address,undefined', '-fno-sanitize-recover=all',
                        str(source), '-o', str(executable)], check=True)
        subprocess.run([str(executable)], check=True, timeout=10)
        if sys.platform == 'darwin' and shutil.which('xcrun'):
            sdk = subprocess.check_output(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
            subprocess.run([
                'xcrun', '--sdk', 'iphoneos', 'clang', '-target', 'arm64-apple-ios18.0',
                '-isysroot', sdk, '-Os', '-fblocks', '-Wall', '-Wextra', '-Werror',
                '-I' + str(ROOT / 'userland'), '-c', str(ROOT / 'userland/touch.c'),
                '-o', str(Path(temporary) / 'touch.o'),
            ], check=True, timeout=30)


if __name__ == '__main__':
    main()
