#!/usr/bin/env python3
"""Prelink matching 22H374 kexts and package them with Pong DarwinBoot24."""
import argparse,hashlib,json,os,subprocess,sys,tempfile,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
sys.path.insert(0,str(ROOT/'kits/NativePrelink'))
import pong_paths
from zizhan_boot_guards import (
 MAX_PRELINK_CMDLINE_UTF8_BYTES,
 dedupe_boot_args,
 resolve_max_unattended_autoreset,
 validate_boot_args_bounds,
 validate_chosen_boot_args_bytes,
 validate_output_dir,
 validate_unattended_args,
)
from zizhan_memory_profile import normalize_memory_profile
from emit_prelink import emit,COALESCED
from native_prelink import arm64_image,macho,plan

def _write_bytes_atomic(path,payload):
 path=Path(path)
 path.parent.mkdir(parents=True,exist_ok=True)
 fd,tmp=tempfile.mkstemp(prefix=path.name+'.',suffix='.tmp',dir=str(path.parent))
 try:
  with os.fdopen(fd,'wb') as f:
   f.write(payload);f.flush();os.fsync(f.fileno())
  os.replace(tmp,path)
 except BaseException:
  try:
   os.unlink(tmp)
  except OSError:
   pass
  raise

def _chosen_boot_args_tokens(chosen_blobs):
 tokens=[]
 for spec in chosen_blobs:
  name,sep,path=spec.partition('=')
  if sep and name=='zizhan-boot-args' and path:
   data=Path(path).read_bytes()
   validate_chosen_boot_args_bytes(data)
   tokens.extend(data.rstrip(b'\0').decode('ascii').split())
 return tokens

def main():
 p=argparse.ArgumentParser(description=__doc__)
 p.add_argument('--artifact-dir',type=Path,default=ROOT/'out/ipados18/kernel')
 p.add_argument('--original',type=Path,default=ROOT/'apple/ipados18-22H374/components/kernelcache.release.ipad7c.decompressed/kernelcache.release.ipad7c.decompressed')
 p.add_argument('--volume-layout',type=Path,default=pong_paths.volume_layout())
 p.add_argument('--output-dir',type=Path,required=True)
 p.add_argument('--cpus',type=int,choices=range(1,9),default=8,
                help='actual Pong CPU nodes; use --cpus 1 for isolated bring-up')
 p.add_argument('--window-size',type=lambda s:int(s,0),default=0x100000000)
 p.add_argument('--kernel-arg',action='append',default=[])
 p.add_argument('--cs35l41-protection',type=Path,default=None)
 p.add_argument('--cs35l41-coefficients',type=Path,default=None)
 p.add_argument('--chosen-blob',action='append',default=[])
 p.add_argument('--bt-node',default=None)
 p.add_argument('--identity',default='ipad7-12')
 p.add_argument('--memory-profile',type=normalize_memory_profile,default='zizhan-tier1',
                help='memory allocation profile: zizhan-tier1 (default, +256 MiB high WB reclaim), baseline (9728 MiB) or zizhan-tier2 (opt-in <4 GiB 2 MiB-aligned + high WB reclaim)')
 p.add_argument('--loader',type=Path,default=None,
                help='optional DarwinBoot24.efi path; defaults to darwinboot24-tier1 for zizhan-tier1, darwinboot24-tier2 for zizhan-tier2, or mac-build/darwinboot24/DarwinBoot24.efi')
 a=p.parse_args()
 try:
  validate_output_dir(a.output_dir)
 except ValueError as exc:
  raise SystemExit(str(exc)) from None
 if (a.output_dir/'pong-xnu-initial.img').exists():raise SystemExit('Existing boot image retained; choose another --output-dir before prelinking')
 report=json.loads((a.artifact_dir/'PONG_BUILD_RESULT.json').read_text())
 if not report.get('build_complete') or report.get('profile')!='Pong-iPadOS18-22H374-Darwin24':raise SystemExit('A completed Darwin 24 build is required')
 if report.get('tree'):
  active=Path(report['tree']).parent/'PONG_BUILD_RESULT.json'
  if active.exists():
   current=json.loads(active.read_text())
   if not current.get('build_complete') or current.get('log')!=report.get('log'):raise SystemExit('Kernel build/export still pending; package after the current build completes')
 settings=report.get('settings') or {}
 gpu=settings.get('XNU_PONG_ADRENO_PLATFORM')=='1'
 opts=['pong_allow_unauthenticated_root=1','cs_enforcement_disable=1','cs_library_val_enable=0','amfi_get_out_of_my_way=1','-apfs_shared_datavolume','debug=0x14e','serial=0','pong_disable_swap=1','pong_skip_setup=1','pong_adsp=2','pong_audio=0','pong_ufs_readwrite=1','ignition_level=1','dyld_flags=0x8','launchd_rd=md0','pong_init_trace=1','applog=1','applog_name=launchd,backboardd,SpringBoard,containermanagerd,lsd,runningboardd,logd_helper,powerd','pong_software_keybag=1','pong_display=1','pong_software_ui=1','pong_ui_software=1','pong_touch=1','pong_buttons=1','pong_init_path=/pong/init','pong_build=ipados18-22H374','epoch='+str(int(time.time()))]
 # The existing CPU scanout scaler divides independent rows among workers.
 # Leave CPU time for the software compositor and stock service startup.
 if gpu:
  opts=[x for x in opts if x not in ('pong_ui_software=1','pong_software_ui=1')]
  # Absent means off for both software-UI switches (ui_compat18.c, kern_persona.c): leaving them out keeps the GPU build
  # software-free and saves the command line's bytes (DarwinBoot24 caps it at 1020; 11-01 g223 missed by one).
  opts+=['pong_adreno_start=1','pong_metal=1',
         'pong_gpu_scanout=1','pong_gpu_pool_mib=1536','pong_metal_global=1',
         # ASTC through the GPU in SpringBoard/backboardd (ui_compat18.c): renders correctly since the bridge's ASTC block
         # layout work (11-20 astc-0/1 and app checks); 11-01 measured 88.6 vs 46.9 moving fps. pong_astc=0 restores native.
         'pong_astc=1']
  # pong_gpu_pool_mib=768 (UX-03, 11-21): app open/exit loops peaked at 684 MiB of BO pool; a full 256 MiB pool sent BOs to scattered
  # 4 KiB spans whose BoAlloc/BoFree took 40-77 ms inside animations (pool-256/512/1024 A/B).
  # pong_gpu_pool_mib=1024 (zizhan F-03a, 12-02 attended): Safari/bilibili held the 768 MiB pool at 755 MiB and fell back to
  # 20k-52k scattered spans (BoAlloc max 44 ms).
  # pong_gpu_pool_mib=1536 (zizhan OBS-03, 12-12 attended): Safari/bilibili pushed the 1024 MiB pool to 997 MiB, falling back to
  # 111 scattered BOs (900k spans) and triggering 71x native-metal OutOfMemory(Device). 1536 is the kernel cap on 10 GiB RAM;
  # a miss steps down 128 MiB at a time to 512 MiB (ZizhanGpuWindows.h zizhan_gpu_pool_next), then halves. +0 command-line bytes.
 # PCM stays optional and publishes only after the real APM/amp/DMA route
 # is ready. Do not silently disable it in an otherwise audio-enabled build.
 # Match Wi-Fi startup to the actual compiled driver. The default device
 # configuration includes it; the reduced CI kernel does not.
 # pong_ram_banks: DarwinBoot24 only looks for pong_ram_banks=0, so the default needs no argument.
 opts+=['launchd_unsecure_cache=1',
        'pong_wifi='+str(int(settings.get('XNU_PONG_WIFI')=='1')),
        'pong_poster_snapshot=1',f'fb_threads={min(a.cpus,4)}']
 if settings.get('XNU_PONG_BACKLIGHT')=='1':opts+=['pong_backlight=1']
 # PE_parse_boot_argn can select the first duplicate. Apply command-line
 # overrides before packaging so there is exactly one value per named key.
 opts=dedupe_boot_args([f'keepsyms=1',f'cpus={a.cpus}',*opts,*a.kernel_arg])
 preview_tokens=[v for v in opts if v!='-v']
 preview_boot_args='-v '+(' '.join(preview_tokens))
 allow_long=os.environ.get('ALLOW_LONG_CMDLINE')=='1'
 try:
  validate_boot_args_bounds(
   preview_boot_args,
   a.chosen_blob,
   max_cmdline=4096 if allow_long else MAX_PRELINK_CMDLINE_UTF8_BYTES,
  )
  if os.environ.get('ZIZHAN_REQUIRE_AUTORESET')=='1':
   attended=os.environ.get('ZIZHAN_USER_PRESENT')=='yes' or os.environ.get('ATTENDED')=='1'
   combined_tokens=opts+_chosen_boot_args_tokens(a.chosen_blob)
   validate_unattended_args(
    combined_tokens,
    attended=attended,
    max_autoreset=resolve_max_unattended_autoreset(),
   )
 except ValueError as exc:
  raise SystemExit(str(exc)) from None
 native=(a.artifact_dir/'mach.development.pong').read_bytes()
 if native[:4] not in (b'\xcf\xfa\xed\xfe',b'\xca\xfe\xba\xbe',b'\xbe\xba\xfe\xca'):
  raise SystemExit('Input mach.development.pong is not a Mach-O image')
 recorded_kernel=report.get('kernel') or {}
 if recorded_kernel.get('bytes') not in (None,len(native)):
  raise SystemExit('Input mach.development.pong size differs from PONG_BUILD_RESULT.json')
 if recorded_kernel.get('sha256') and recorded_kernel['sha256']!=hashlib.sha256(native).hexdigest():
  raise SystemExit('Input mach.development.pong sha256 differs from PONG_BUILD_RESULT.json')
 original=arm64_image(a.original.read_bytes());m=macho(original)
 bindings=json.loads((ROOT/'mac-build/native-ufs/bindings.json').read_text())
 if bindings['build']!='22H374':raise SystemExit('Storage imports belong to another restore')
 base=min(s['va'] for s in m['segments'] if s['name'] in COALESCED and s['size']);slide=int(bindings['fixed_prelink_base'],16)-base
 roots=['com.apple.kec.corecrypto','com.apple.kec.pthread','com.apple.filesystems.apfs','com.apple.kec.Compression','com.apple.AppleFSCompression.AppleFSCompressionTypeZlib']
 library={'com.apple.driver.AppleARMWatchdogTimer','com.apple.driver.AppleARMPlatform','com.apple.driver.ApplePMGR','com.apple.driver.AppleEffaceableStorage','com.apple.driver.AppleMobileFileIntegrity'}
 if gpu:
  roots.append('com.apple.iokit.IOGPUFamily')
  library.update({'com.apple.iokit.IOGPUFamily','com.apple.iokit.IOSurface',
                  'com.apple.iokit.IOReportFamily','com.apple.iokit.IOSlowAdaptiveClockingFamily'})
 a.output_dir.mkdir(parents=True,exist_ok=True)
 closure=plan(native,original,roots,slide,verify_images=False)
 library&=set(closure['components'])
 candidate,selection=emit(native,original,roots,slide,verify_images=False,library_only_components=library)
 kernel=a.output_dir/'kernel-ipados18.macho';_write_bytes_atomic(kernel,candidate)
 _write_bytes_atomic(a.output_dir/'prelink.json',(json.dumps(selection,indent=2)+'\n').encode())
 report['base_kernel']=report.get('kernel');report['kernel']={'path':str(kernel),'bytes':len(candidate),'sha256':hashlib.sha256(candidate).hexdigest()};report['prelink']={'components':selection['components'],'library_only_components':selection['library_only_components']};report['image_verification']='skipped by request'
 result=a.output_dir/'PONG_BUILD_RESULT.json';_write_bytes_atomic(result,(json.dumps(report,indent=2)+'\n').encode())
 layout=json.loads(a.volume_layout.read_text())
 loader=a.loader
 if loader is None:
  tier2_loader=ROOT/'mac-build/darwinboot24-tier2/DarwinBoot24.efi'
  tier1_loader=ROOT/'mac-build/darwinboot24-tier1/DarwinBoot24.efi'
  if a.memory_profile=='zizhan-tier2' and tier2_loader.is_file():
   loader=tier2_loader
  elif a.memory_profile=='zizhan-tier1' and tier1_loader.is_file():
   loader=tier1_loader
  else:
   loader=ROOT/'mac-build/darwinboot24/DarwinBoot24.efi'
 cmd=[sys.executable,str(ROOT/'scripts/build-ipados18-bootimg-local.py'),'--kernel',str(kernel),'--result',str(result),'--output-dir',str(a.output_dir),'--loader',str(loader),'--cpus',str(a.cpus),'--fat-mib','96','--window-size',hex(a.window_size),'--ufs','--root-match-volume-uuid',layout['os']['uuid'],'--development-debug','--verbose-console','--skip-image-verification','--require-cpu-clusters','--memory-profile',a.memory_profile]
 auth=ROOT/'out/ipados18/system-volume-auth-blob.bin'
 if auth.is_file():
  cmd+=['--system-volume-auth-blob',str(auth)]
  auth_record={'packaged':True,'path':str(auth)}
 else:
  auth_record={'packaged':False,'path':str(auth),
               'reason':'system-volume auth blob is absent; the root-hash payload was not packaged'}
  print(auth_record['reason'],file=sys.stderr)
 _write_bytes_atomic(a.output_dir/'system-volume-auth-blob.json',(json.dumps(auth_record,indent=2)+'\n').encode())
 cmd+=['--kernel-arg='+v for v in opts]
 if a.cs35l41_protection:cmd+=['--cs35l41-protection',str(a.cs35l41_protection)]
 if a.cs35l41_coefficients:cmd+=['--cs35l41-coefficients',str(a.cs35l41_coefficients)]
 for spec in a.chosen_blob:cmd+=['--chosen-blob',spec]
 if a.bt_node:cmd+=['--bt-node',a.bt_node]
 if a.identity:cmd+=['--identity',a.identity]
 env=dict(os.environ)
 # This maintained 22H374 recipe always applies the AMP patch. Direct use of
 # this entry point must carry the same input as ci_boot_ufs.sh; an explicit
 # disabling override is caught by the actual emitted-ADT check above.
 env.setdefault('PONG_ADT_CLUSTERS','1')
 if report.get('schema_version')==2:
  hardware=Path(report['hardware_dtb'])
  if not hardware.is_file():raise RuntimeError('Compiled format2 hardware DTB required')
  env['PONG_HARDWARE_DTB']=str(hardware)
 subprocess.run(cmd,check=True,env=env)
if __name__=='__main__':main()
