#define _GNU_SOURCE
/* tiny helper: a static program that is /init in the guest, or a normal program on the host */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <unistd.h>
#include <fcntl.h>
#include <time.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <sys/reboot.h>
#include <sys/sysmacros.h>
static int is_init;
static void gt_start(void){
  if(getpid()==1){ is_init=1; mkdir("/dev",0755); mount("devtmpfs","/dev","devtmpfs",0,0); mkdir("/proc",0755); mount("proc","/proc","proc",0,0);
    int fd=open("/dev/ttyS0",O_RDWR); if(fd<0) fd=open("/dev/console",O_RDWR); if(fd>=0){dup2(fd,0);dup2(fd,1);dup2(fd,2);} }
  setvbuf(stdout,0,_IOLBF,0);
}
static void gt_end(int rc){ printf("GTEND %d\n",rc); fflush(stdout); if(is_init){ sync(); usleep(100000); reboot(RB_AUTOBOOT); for(;;)pause(); } exit(rc); }
static uint64_t rs=88172645463325252ull;
static inline uint64_t rnd(void){ rs^=rs<<13; rs^=rs>>7; rs^=rs<<17; return rs*2685821657736338717ull; }
static double now(void){ struct timespec t; clock_gettime(CLOCK_MONOTONIC,&t); return t.tv_sec+t.tv_nsec*1e-9; }
