/* SPDX-License-Identifier: MIT
 * Two bounded, process-local startup snapshots. No service answers, render
 * gates, explicit thread suspension or persistent polling are changed here.
 */
#include <dlfcn.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <mach/arm/thread_status.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static char process_name_buf[64];
static uint32_t snapshot_started;

static void snapshot(int fd,unsigned elapsed)
{
    const char *pname = process_name_buf[0] ? process_name_buf : "unknown";
    thread_act_array_t threads=NULL;
    mach_msg_type_number_t count=0;
    kern_return_t result=task_threads(mach_task_self(),&threads,&count);
    if(result!=KERN_SUCCESS) {
        dprintf(fd,"Pong boot snapshot: %s task_threads=%d\n",pname,result);
        return;
    }
    mach_port_t self=mach_thread_self();
    size_t cache_size=0;
    const void *(*cache_range)(size_t *)=dlsym(RTLD_DEFAULT,"_dyld_get_shared_cache_range");
    const void *cache=cache_range?cache_range(&cache_size):NULL;
    dprintf(fd,"Pong boot snapshot: %s pid=%d seconds=%u time=%lld image_slide=%llx cache=%p size=%zx threads=%u\n",
        pname,getpid(),elapsed,(long long)time(NULL),
        (unsigned long long)_dyld_get_image_vmaddr_slide(0),cache,cache_size,count);
    for(mach_msg_type_number_t i=0;i<count;i++) {
        if(i<16 && threads[i]!=self) {
            arm_thread_state64_t state={0};
            mach_msg_type_number_t words=ARM_THREAD_STATE64_COUNT;
            result=thread_get_state(threads[i],ARM_THREAD_STATE64,(thread_state_t)&state,&words);
            thread_basic_info_data_t info={0};
            words=THREAD_BASIC_INFO_COUNT;
            kern_return_t ir=thread_info(threads[i],THREAD_BASIC_INFO,(thread_info_t)&info,&words);
            char line[1024];
            line[0]='\0';
            int n=snprintf(line,sizeof(line),"thread=%u state_result=%d info_result=%d run=%d cpu=%d pc=%llx lr=%llx fp=%llx sp=%llx frames:",
                i,result,ir,info.run_state,info.cpu_usage,
                (unsigned long long)arm_thread_state64_get_pc(state),
                (unsigned long long)arm_thread_state64_get_lr(state),
                (unsigned long long)arm_thread_state64_get_fp(state),
                (unsigned long long)arm_thread_state64_get_sp(state));
            if(result==KERN_SUCCESS && n>0 && (size_t)n<sizeof(line)) {
                uint64_t fp=arm_thread_state64_get_fp(state),sp=arm_thread_state64_get_sp(state);
                for(unsigned j=0;j<16 && fp>=sp && fp-sp<8*1024*1024 && !(fp&15);j++) {
                    uint64_t pair[2];vm_size_t got=0;
                    if(vm_read_overwrite(mach_task_self(),(vm_address_t)fp,sizeof(pair),
                        (vm_address_t)pair,&got)!=KERN_SUCCESS || got!=sizeof(pair)) { break; }
                    int used=snprintf(line+n,sizeof(line)-(size_t)n," %llx",(unsigned long long)pair[1]);
                    if(used<0 || (size_t)used>=sizeof(line)-(size_t)n) { break; }
                    n+=used;
                    if(pair[0]<=fp) { break; }
                    fp=pair[0];
                }
            }
            if(n>0) {
                dprintf(fd,"%s\n",line);
            }
        }
        (void)mach_port_deallocate(mach_task_self(),threads[i]);
    }
    (void)mach_port_deallocate(mach_task_self(),self);
    (void)vm_deallocate(mach_task_self(),(vm_address_t)threads,count*sizeof(*threads));
    (void)fsync(fd);
}

/* sleep() returns early when a signal arrives; keep both snapshots at or
 * after their requested elapsed time instead of logging an early wakeup. */
static void sleep_seconds(unsigned seconds)
{
    while (seconds > 0u) {
        unsigned unslept = sleep(seconds);
        if (unslept == 0u) {
            break;
        }
        seconds = unslept;
    }
}

static void *worker(void *unused)
{
    (void)unused;
    const char *pname = process_name_buf[0] ? process_name_buf : "unknown";
    char path[256];
    snprintf(path,sizeof(path),"%s/PongBoot-%s.txt",
        geteuid()==0?"/private/var/logs":"/private/var/mobile/Library/Logs",pname);
    int fd=open(path,O_WRONLY|O_CREAT|O_TRUNC|O_CLOEXEC|O_NOFOLLOW,0600);
    if(fd>=0) { (void)fchmod(fd,0600); }
    if(fd<0) { fd=dup(STDERR_FILENO); }
    if(fd<0) { return NULL; }
    sleep_seconds(35);snapshot(fd,35);
    sleep_seconds(55);snapshot(fd,90);
    close(fd);
    return NULL;
}

void pong_boot_snapshot_start(const char *name)
{
    if (!name) {
        return;
    }
    if(strcmp(name,"SpringBoard") && strcmp(name,"backboardd") && strcmp(name,"lsd") &&
       strcmp(name,"containermanagerd") && strcmp(name,"containermanagerd_system") &&
       strcmp(name,"runningboardd") && strcmp(name,"PosterBoard")) { return; }
    if(__atomic_exchange_n(&snapshot_started,1u,__ATOMIC_ACQ_REL)!=0u) {
        return;
    }
    strlcpy(process_name_buf,name,sizeof(process_name_buf));
    pthread_attr_t attr;
    if(pthread_attr_init(&attr)) {
        __atomic_store_n(&snapshot_started,0u,__ATOMIC_RELEASE);
        return;
    }
    pthread_t thread;
    if(pthread_attr_setdetachstate(&attr,PTHREAD_CREATE_DETACHED)!=0 ||
       pthread_create(&thread,&attr,worker,NULL)!=0) {
        __atomic_store_n(&snapshot_started,0u,__ATOMIC_RELEASE);
    }
    pthread_attr_destroy(&attr);
}
