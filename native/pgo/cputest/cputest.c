/*
 * Does the emulated CPU compute the same as a real one?  Random programs of integer and vector instructions, and
 * string copies.  Run on a real x86-64 CPU with "gen" it writes the expected results (one hash per program); as
 * /init of a small Linux it compares and prints "CPUTEST PASS" or "CPUTEST FAIL".
 * Built with: gcc -O2 -static -s -o cputest cputest.c      (see make.sh)
 */
#define _GNU_SOURCE
#include <signal.h>
#include <sys/wait.h>
#include <setjmp.h>
#include <ucontext.h>
#include <pthread.h>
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

/* ---- vector instructions ---- */
typedef struct { uint8_t map,pp,op,sz; const char*f; } s_Ins;
/* L legacy, V vex, 2 vex256 too, 1 only vex256, h uses vvvv, i imm, m s_mem only, r reg only, g rm is gpr, G reg is gpr, w W0/W1 both, W only W1,
   S store (rm is the destination), u legacy unaligned ok, a aligned always, E reg is /ext (digits in sz) , s sizes by W */
static const s_Ins s_T[]={
#define P01(op,sz,f) {1,0,op,sz,f},{1,1,op,sz,f}
#define ALL4(op) {1,0,op,16,"LV2h"},{1,1,op,16,"LV2h"},{1,2,op,4,"LVh"},{1,3,op,8,"LVh"}
P01(0x10,16,"LV2u"),{1,2,0x10,4,"LVm"},{1,3,0x10,8,"LVm"},{1,2,0x10,4,"LVrh"},{1,3,0x10,8,"LVrh"},
P01(0x11,16,"LV2uS"),{1,2,0x11,4,"LVmS"},{1,3,0x11,8,"LVmS"},{1,2,0x11,4,"LVrh"},{1,3,0x11,8,"LVrh"},
{1,0,0x12,8,"LVh"},{1,1,0x12,8,"LVhm"},P01(0x13,8,"LVmS"),{1,0,0x16,8,"LVh"},{1,1,0x16,8,"LVhm"},P01(0x17,8,"LVmS"),
{1,2,0x12,16,"LV2"},{1,3,0x12,8,"LV2"},{1,2,0x16,16,"LV2"},P01(0x14,16,"LV2h"),P01(0x15,16,"LV2h"),
P01(0x28,16,"LV2a"),P01(0x29,16,"LV2aS"),P01(0x2b,16,"LV2amS"),
{1,2,0x2a,4,"LVhgw"},{1,3,0x2a,4,"LVhgw"},{1,2,0x2c,4,"LVGw"},{1,3,0x2c,8,"LVGw"},{1,2,0x2d,4,"LVGw"},{1,3,0x2d,8,"LVGw"},
{1,0,0x2e,4,"LV"},{1,1,0x2e,8,"LV"},{1,0,0x2f,4,"LV"},{1,1,0x2f,8,"LV"},P01(0x50,0,"LV2rG"),
P01(0x51,16,"LV2"),{1,2,0x51,4,"LVh"},{1,3,0x51,8,"LVh"},
P01(0x54,16,"LV2h"),P01(0x55,16,"LV2h"),P01(0x56,16,"LV2h"),P01(0x57,16,"LV2h"),
ALL4(0x58),ALL4(0x59),ALL4(0x5c),ALL4(0x5d),ALL4(0x5e),ALL4(0x5f),
{1,0,0x5a,8,"LV2"},{1,1,0x5a,16,"LV2"},{1,2,0x5a,4,"LVh"},{1,3,0x5a,8,"LVh"},{1,0,0x5b,16,"LV2"},{1,1,0x5b,16,"LV2"},{1,2,0x5b,16,"LV2"},
#define V66(op) {1,1,op,16,"LV2h"}
V66(0x60),V66(0x61),V66(0x62),V66(0x63),V66(0x64),V66(0x65),V66(0x66),V66(0x67),V66(0x68),V66(0x69),V66(0x6a),V66(0x6b),V66(0x6c),V66(0x6d),
{1,1,0x6e,4,"LVgw"},{1,1,0x7e,4,"LVgwS"},{1,1,0x6f,16,"LV2a"},{1,2,0x6f,16,"LV2u"},{1,1,0x7f,16,"LV2aS"},{1,2,0x7f,16,"LV2uS"},
{1,1,0x70,16,"LV2i"},{1,2,0x70,16,"LV2i"},{1,3,0x70,16,"LV2i"},
{1,1,0x71,2,"LV2irE"},{1,1,0x71,4,"LV2irE"},{1,1,0x71,6,"LV2irE"},{1,1,0x72,2,"LV2irE"},{1,1,0x72,4,"LV2irE"},{1,1,0x72,6,"LV2irE"},
{1,1,0x73,2,"LV2irE"},{1,1,0x73,3,"LV2irE"},{1,1,0x73,6,"LV2irE"},{1,1,0x73,7,"LV2irE"},
V66(0x74),V66(0x75),V66(0x76),{1,1,0x7c,16,"LV2h"},{1,3,0x7c,16,"LV2h"},{1,1,0x7d,16,"LV2h"},{1,3,0x7d,16,"LV2h"},
{1,2,0x7e,8,"LV"},{1,1,0xd6,8,"LVS"},
{1,0,0xc2,16,"LV2hi"},{1,1,0xc2,16,"LV2hi"},{1,2,0xc2,4,"LVhi"},{1,3,0xc2,8,"LVhi"},{1,1,0xc4,2,"LVhgi"},{1,1,0xc5,0,"LVrGi"},P01(0xc6,16,"LV2hi"),
{1,1,0xd0,16,"LV2h"},{1,3,0xd0,16,"LV2h"},{1,1,0xd7,0,"LV2rG"},{1,1,0xe6,16,"LV2"},{1,2,0xe6,8,"LV2"},{1,3,0xe6,16,"LV2"},{1,1,0xe7,16,"LV2amS"},{1,3,0xf0,16,"LV2mu"},
V66(0xd1),V66(0xd2),V66(0xd3),V66(0xd4),V66(0xd5),V66(0xd8),V66(0xd9),V66(0xda),V66(0xdb),V66(0xdc),V66(0xdd),V66(0xde),V66(0xdf),
V66(0xe0),V66(0xe1),V66(0xe2),V66(0xe3),V66(0xe4),V66(0xe5),V66(0xe8),V66(0xe9),V66(0xea),V66(0xeb),V66(0xec),V66(0xed),V66(0xee),V66(0xef),
V66(0xf1),V66(0xf2),V66(0xf3),V66(0xf4),V66(0xf5),V66(0xf6),V66(0xf8),V66(0xf9),V66(0xfa),V66(0xfb),V66(0xfc),V66(0xfd),V66(0xfe),
#define T38(op) {2,1,op,16,"LV2h"}
T38(0),T38(1),T38(2),T38(3),T38(4),T38(5),T38(6),T38(7),T38(8),T38(9),T38(10),T38(11),{2,1,0x0c,16,"V2h"},{2,1,0x0d,16,"V2h"},{2,1,0x0e,16,"V2"},{2,1,0x0f,16,"V2"},
{2,1,0x10,16,"L"},{2,1,0x14,16,"L"},{2,1,0x15,16,"L"},{2,1,0x13,8,"V2"},{2,1,0x16,16,"V1h"},{2,1,0x36,16,"V1h"},{2,1,0x17,16,"LV2"},
{2,1,0x18,4,"V2"},{2,1,0x19,8,"V1"},{2,1,0x1a,16,"V1m"},{2,1,0x5a,16,"V1m"},{2,1,0x1c,16,"LV2"},{2,1,0x1d,16,"LV2"},{2,1,0x1e,16,"LV2"},
{2,1,0x20,8,"LV2"},{2,1,0x21,4,"LV2"},{2,1,0x22,2,"LV2"},{2,1,0x23,8,"LV2"},{2,1,0x24,4,"LV2"},{2,1,0x25,8,"LV2"},
{2,1,0x30,8,"LV2"},{2,1,0x31,4,"LV2"},{2,1,0x32,2,"LV2"},{2,1,0x33,8,"LV2"},{2,1,0x34,4,"LV2"},{2,1,0x35,8,"LV2"},
T38(0x28),T38(0x29),T38(0x2b),{2,1,0x2a,16,"LV2ma"},T38(0x37),T38(0x38),T38(0x39),T38(0x3a),T38(0x3b),T38(0x3c),T38(0x3d),T38(0x3e),T38(0x3f),T38(0x40),
{2,1,0x41,16,"LV"},{2,1,0x45,16,"V2hw"},{2,1,0x46,16,"V2h"},{2,1,0x47,16,"V2hw"},{2,1,0x58,4,"V2"},{2,1,0x59,8,"V2"},{2,1,0x78,1,"V2"},{2,1,0x79,2,"V2"},
#define FM(b) {2,1,b+6,16,"V2hw"},{2,1,b+7,16,"V2hw"},{2,1,b+8,16,"V2hw"},{2,1,b+9,4,"Vhws"},{2,1,b+10,16,"V2hw"},{2,1,b+11,4,"Vhws"},{2,1,b+12,16,"V2hw"},{2,1,b+13,4,"Vhws"},{2,1,b+14,16,"V2hw"},{2,1,b+15,4,"Vhws"}
FM(0x90),FM(0xa0),FM(0xb0),{2,1,0xdb,16,"LV"},{2,1,0xdc,16,"LVh"},{2,1,0xdd,16,"LVh"},{2,1,0xde,16,"LVh"},{2,1,0xdf,16,"LVh"},
{2,1,0x2c,16,"V2hm"},{2,1,0x2d,16,"V2hm"},{2,1,0x8c,16,"V2hmw"},{2,1,0x2e,16,"V2hmS"},{2,1,0x8e,16,"V2hmwS"},
{3,1,0x00,16,"V1iW"},{3,1,0x01,16,"V1iW"},{3,1,0x02,16,"V2hi"},{3,1,0x04,16,"V2i"},{3,1,0x05,16,"V2i"},{3,1,0x06,16,"V1hi"},{3,1,0x46,16,"V1hi"},
{3,1,0x08,16,"LV2i"},{3,1,0x09,16,"LV2i"},{3,1,0x0a,4,"LVhi"},{3,1,0x0b,8,"LVhi"},{3,1,0x0c,16,"LV2hi"},{3,1,0x0d,16,"LV2hi"},{3,1,0x0e,16,"LV2hi"},{3,1,0x0f,16,"LV2hi"},
{3,1,0x14,1,"LVgiS"},{3,1,0x15,2,"LVgiS"},{3,1,0x16,4,"LVgiwS"},{3,1,0x17,4,"LVgiS"},{3,1,0x18,16,"V1hi"},{3,1,0x38,16,"V1hi"},{3,1,0x19,16,"V1iS"},{3,1,0x39,16,"V1iS"},
{3,1,0x1d,8,"V2iS"},{3,1,0x20,1,"LVhgi"},{3,1,0x21,4,"LVhi"},{3,1,0x22,4,"LVhgiw"},/* dpps and dppd: AMD and Intel differ when there are several NaNs */ {3,1,0x42,16,"LV2hi"},{3,1,0x44,16,"LVhi"},
{3,1,0x4a,16,"V2hi"},{3,1,0x4b,16,"V2hi"},{3,1,0x4c,16,"V2hi"},{3,1,0xdf,16,"LVi"},{3,1,0x62,16,"LViu"},{3,1,0x63,16,"LViu"},
{2,0,0xc8,16,"L"},{2,0,0xc9,16,"L"},{2,0,0xca,16,"L"},{2,0,0xcb,16,"L"},{2,0,0xcc,16,"L"},{2,0,0xcd,16,"L"},{3,0,0xcc,16,"Li"},{2,0,0xcb,16,"L"},{2,0,0xcb,16,"L"},
};
#define s_NT ((int)(sizeof s_T/sizeof*s_T))
#define s_MEMSZ 12288
typedef struct { uint8_t y[16][32]; uint64_t g[16]; uint64_t fl; uint32_t mxcsr, res; } s_St;   /* 512+128+16 = 656 */
static uint8_t *s_code,*s_cp; static uint8_t *s_mem;
static void s_e8(int x){*s_cp++=x;} static void s_e32(uint32_t x){memcpy(s_cp,&x,4);s_cp+=4;}
static int s_has(const char*f,char c){return strchr(f,c)!=0;}
static int s_gprs[]={0,1,2,3,7,8,9,10,11,12,13,14};
static char s_desc[4096];
static void s_emit(const s_Ins*t,int nomem){
  int leg=s_has(t->f,'L'),vex=s_has(t->f,'V'); if(leg&&vex) vex=rnd()&1; else vex=!leg;
  int L=0; if(vex){ if(s_has(t->f,'1'))L=1; else if(s_has(t->f,'2'))L=rnd()&1; }
  int W=s_has(t->f,'W')?1:s_has(t->f,'w')?rnd()&1:0;
  int reg=rnd()&15, rm=rnd()&15, v=rnd()&15, m; int h=s_has(t->f,'h');
  if(s_has(t->f,'G')) reg=s_gprs[rnd()%12];
  if(s_has(t->f,'E')) reg=t->sz;
  m=s_has(t->f,'m')?1:s_has(t->f,'r')?0:(nomem?0:rnd()&1);
  if(!m&&s_has(t->f,'g')) rm=s_gprs[rnd()%12];
  int sz=s_has(t->f,'E')?0:t->sz; if(s_has(t->f,'s')&&W) sz=8; if(L&&sz==16) sz=32;
  int al=(sz>=16&&((!vex&&!s_has(t->f,'u'))||s_has(t->f,'a')))?sz:1;
  int disp=0; if(m){ disp=(int)(rnd()%7000)+2000; if(rnd()%4==0) disp=4096-(rnd()%40); if(rnd()%4==0) disp=2048+(rnd()%16)*32; disp-=(disp%al); disp-=6144; }
  int imm=rnd()&255; if(rnd()&1) imm&=15; if(rnd()%4==0) imm&=3;
  if(t->map==3&&t->op>=0x4a&&t->op<=0x4c) imm=(imm&15)|(rnd()&15)<<4; 
  if(t->map==3&&(t->op==0x20||t->op==0x22||t->op==0x14)) ;
  uint8_t*b0=s_cp; int B=m?6:rm;
  if(vex){ int s_R=!(reg&8)||s_has(t->f,'E'); int vv=s_has(t->f,'E')?v:h?v:0;
    s_e8(0xc4); s_e8((s_R?0x80:0)|0x40|((B&8)?0:0x20)|t->map); s_e8((W?0x80:0)|((~vv&15)<<3)|(L<<2)|t->pp);
  } else { if(t->pp==1)s_e8(0x66); if(t->pp==2)s_e8(0xf3); if(t->pp==3)s_e8(0xf2); if(s_has(t->f,'E')) rm=v,B=rm;
    int rex=(W?8:0)|((reg&8)&&!s_has(t->f,'E')?4:0)|((B&8)?1:0); if(rex) s_e8(0x40|rex); s_e8(0x0f); if(t->map==2)s_e8(0x38); if(t->map==3)s_e8(0x3a); }
  s_e8(t->op);
  if(m){ s_e8(0x80|(reg&7)<<3|6); s_e32(disp); } else s_e8(0xc0|(reg&7)<<3|(rm&7));
  if(s_has(t->f,'i')) s_e8(imm);
  char*d=s_desc+strlen(s_desc); if(d-s_desc<3500){ d+=sprintf(d,"  map%d pp%d op%02x %s L%d W%d reg%d v%d rm%d s_mem%d disp%d imm%02x al%d :",t->map,t->pp,t->op,vex?"vex":"leg",L,W,reg,v,rm,m,disp,imm,al); for(uint8_t*q=b0;q<s_cp;q++) d+=sprintf(d," %02x",*q); sprintf(d,"\n"); }
}
static void s_vmov(int st,int y,int ofs){ /* vmovdqu ymm,[r15+ofs] */ s_e8(0xc4); s_e8(((y&8)?0:0x80)|0x40|0|1); s_e8(0x7c|2); s_e8(st?0x7f:0x6f); s_e8(0x80|(y&7)<<3|7); s_e32(ofs); }
static void s_gmov(int st,int g,int ofs){ s_e8(0x49|((g&8)?4:0)); s_e8(st?0x89:0x8b); s_e8(0x80|(g&7)<<3|7); s_e32(ofs); }
static void s_build(int n,const int*idx,int nomem){
  s_cp=s_code; s_desc[0]=0; s_e8(0x53);s_e8(0x55);s_e8(0x41);s_e8(0x54);s_e8(0x41);s_e8(0x55);s_e8(0x41);s_e8(0x56);s_e8(0x41);s_e8(0x57); /* push rbx rbp r12-15 */
  s_e8(0x49);s_e8(0x89);s_e8(0xff); /* mov r15,rdi */
  s_e8(0x41);s_e8(0x0f);s_e8(0xae);s_e8(0x97);s_e32(offsetof(s_St,mxcsr)); /* ldmxcsr */
  for(int i=0;i<16;i++) s_vmov(0,i,i*32);
  s_e8(0x41);s_e8(0xff);s_e8(0xb7);s_e32(offsetof(s_St,fl)); s_e8(0x9d); /* push [fl]; popfq */
  for(int i=0;i<15;i++) if(i!=4) s_gmov(0,i,offsetof(s_St,g)+i*8);
  for(int i=0;i<n;i++) s_emit(&s_T[idx[i]],nomem);
  s_e8(0x9c); s_e8(0x41);s_e8(0x8f);s_e8(0x87);s_e32(offsetof(s_St,fl)); /* pushfq; pop [fl] */
  for(int i=0;i<16;i++) s_vmov(1,i,i*32);
  for(int i=0;i<15;i++) if(i!=4) s_gmov(1,i,offsetof(s_St,g)+i*8);
  s_e8(0x41);s_e8(0x0f);s_e8(0xae);s_e8(0x9f);s_e32(offsetof(s_St,mxcsr)); /* stmxcsr */
  s_e8(0xc5);s_e8(0xf8);s_e8(0x77); s_e8(0x41);s_e8(0x5f);s_e8(0x41);s_e8(0x5e);s_e8(0x41);s_e8(0x5d);s_e8(0x41);s_e8(0x5c);s_e8(0x5d);s_e8(0x5b);s_e8(0xc3);
}
static uint32_t s_sf[]={0,0x80000000,0x3f800000,0xbf800000,0x7f800000,0xff800000,0x7fc00000,0x7f800001,0xffc12345,1,0x007fffff,0x80000123,0x00800000,0x7f7fffff,0x4f000000,0xcf000000,0x4effffff,0x3f000000,0x40490fdb,0x42c80000,0x3fc00000,0x4b000001};
static uint64_t s_sd[]={0,0x8000000000000000ull,0x3ff0000000000000ull,0xbff0000000000000ull,0x7ff0000000000000ull,0xfff0000000000000ull,0x7ff8000000000000ull,0x7ff0000000000001ull,0xfff8000000012345ull,1,0x000fffffffffffffull,0x0010000000000000ull,0x7fefffffffffffffull,0x41e0000000000000ull,0x43e0000000000000ull,0xc3e0000000000000ull,0x41dfffffffc00000ull,0x3fe0000000000000ull,0x400921fb54442d18ull,0x4059000000000000ull,0x3ff8000000000000ull,0x36a0000000000000ull,0x47f0000000000000ull};
static void s_fill(uint8_t*p,int n){ int k=rnd()%6; for(int i=0;i+8<=n;i+=8){ uint64_t v; if((i&31)==0) k=rnd()%6; switch(k){
  case 0: v=rnd(); break; case 1: v=s_sf[rnd()%22]|(uint64_t)s_sf[rnd()%22]<<32; break; case 2: v=s_sd[rnd()%23]; break;
  case 3:{ float a=(float)((int)(rnd()%2000)-1000)/8.0f,b=(float)((int64_t)rnd()>>40)*1e-3f; memcpy(&v,&a,4); memcpy((char*)&v+4,&b,4);} break;
  case 4:{ double a=(double)((int64_t)rnd()>>(rnd()%60))*0.37; memcpy(&v,&a,8);} break; default: v=rnd()&0x0f0f80ff007f00ffull; } memcpy(p+i,&v,8);} }
static void s_mkstate(s_St*s){ s_fill((uint8_t*)s->y,512); for(int i=0;i<16;i++) s->g[i]=rnd()&((rnd()&1)?~0ull:0xffff); s->g[6]=(uint64_t)s_mem+6144; s->fl=0x202|(rnd()&0x8d5);
  static const int rc[]={0x1f80,0x1f80,0x1f80,0x3f80,0x5f80,0x7f80,0x9f80,0x1fc0,0x9fc0}; s->mxcsr=rc[rnd()%9]; s->res=0; }
static sigjmp_buf s_jb; static volatile int s_sig; static void s_onsig(int s){ s_sig=s; siglongjmp(s_jb,1); }
static uint64_t s_hash(const void*p,size_t n){ const uint8_t*b=p; uint64_t h=1469598103934665603ull; for(size_t i=0;i<n;i+=8){ uint64_t v; memcpy(&v,b+i,8); h=(h^v)*1099511628211ull; h^=h>>29; } return h; }
typedef struct { s_St s; uint64_t mh; int s_sig, pad; } s_Rec;
static uint8_t s_mem0[s_MEMSZ];
static int simd_main(int c,char**v){
  int gen=c>1; int n1=s_NT*30, n2=10000, total; uint64_t seed=1234567; int only=-1;
  FILE*f=fopen(gen?"simd.ref":"/simd.ref",gen?"wb":"rb"); if(!f){ printf("no ref\n"); return 2; }
  if(gen){ fwrite(&n2,4,1,f); fwrite(&seed,8,1,f);} else { if(fread(&n2,4,1,f)!=1||fread(&seed,8,1,f)!=1) return 2; }
  total=n1+n2; if(getenv("only")) only=atoi(getenv("only"));
  s_code=mmap((void*)0x10000000,65536,7,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0); { int fd=memfd_create("m",0); ftruncate(fd,s_MEMSZ+8192); s_mem=mmap((void*)0x20000000,s_MEMSZ+8192,3,MAP_SHARED|MAP_FIXED,fd,0); }
  struct sigaction sa={0}; sa.sa_handler=s_onsig; sa.sa_flags=SA_NODEFER; sigaction(SIGILL,&sa,0); sigaction(SIGSEGV,&sa,0); sigaction(SIGFPE,&sa,0); sigaction(SIGBUS,&sa,0); sigaction(SIGTRAP,&sa,0);
  int bad=0, sigs=0; static int badop[2048]; double t0=now();
  for(int k=0;k<total;k++){
    rs=seed+k*0x9E3779B97F4A7C15ull; if(!rs)rs=1; for(int i=0;i<4;i++) rnd();
    int idx[40],n=1; if(k<n1) idx[0]=k/30; else { n=2+rnd()%30; for(int i=0;i<n;i++) idx[i]=rnd()%s_NT; }
    s_St in,s; s_mkstate(&in); s_fill(s_mem,s_MEMSZ); if(only==k) memcpy(s_mem0,s_mem,s_MEMSZ);
    s_build(n,idx,0); s=in; s_sig=0; madvise(s_mem,s_MEMSZ+8192,MADV_DONTNEED); /* page faults inside of blocks */ int reps=(k%8)==0?2:1; (void)reps;
    if(!sigsetjmp(s_jb,1)) ((void(*)(s_St*))s_code)(&s); else sigs++;
    s_Rec r; memset(&r,0,sizeof r); r.s=s; r.s.fl&=0x8d5; r.s.mxcsr&=~0x3f; r.mh=s_hash(s_mem,s_MEMSZ); r.s_sig=s_sig;
    uint64_t h=s_hash(&r,sizeof r),q;
    if(gen){ fwrite(&h,8,1,f); continue; }
    if(fread(&q,8,1,f)!=1){ printf("short ref\n"); bad++; break; }
    if(h!=q){ bad++; if(k<n1) badop[idx[0]]++; if(bad<=6) printf("DIFF simd test %d n%d s_sig %d\n%s",k,n,r.s_sig,n<8?s_desc:""); }
  }
  fclose(f); if(!gen){ for(int i=0;i<s_NT;i++) if(badop[i]) printf("op map%d pp%d %02x: %d of 30 differ\n",s_T[i].map,s_T[i].pp,s_T[i].op,badop[i]); }
  printf("SIMD %s: %d tests, %d differ, %d signals, %.1f s\n",gen?"reference":bad?"TEST FAILED":"TEST PASS",total,bad,sigs,now()-t0); return bad?1:0;
}

/* ---- integer instructions ---- */
#define i_MEMSZ 4096
typedef struct { uint64_t g[16]; uint64_t fl, mh; } i_St;
static uint8_t *i_code,*i_cp,*i_mem; static char i_desc[8192]; static int i_depth;
static void i_e8(int x){*i_cp++=x;} static void i_e32(uint32_t x){memcpy(i_cp,&x,4);i_cp+=4;} static void i_e64(uint64_t x){memcpy(i_cp,&x,8);i_cp+=8;}
static int i_R(void){ static const int g[]={0,1,2,3,5,6,7,0,1,2,3,5,6,7,8,9,10,11,12,13}; return g[rnd()%20]; }
#define i_F_ALL 0x8d5
/* i_modrm with register or memory operand; returns 1 if memory. sz: 0..3 */
static int i_rexop(int sz,int reg,int rm,int m,int isb){ int rex=(sz==3?8:0)|((reg&8)?4:0)|((m?14:rm)&8?1:0); if(isb&&(reg>=4||(!m&&rm>=4))) rex|=0x40; return rex; }
static void i_modrm(int reg,int rm,int m){ if(m){ int d=(rnd()%3000)+500; if(rnd()%3==0) d&=~7; i_e8(0x80|(reg&7)<<3|6); i_e32(d-0); } else i_e8(0xc0|(reg&7)<<3|(rm&7)); }
static void i_op1(int sz,int opc,int reg,int rm,int m,int two){ int isb=sz==0; if(sz==1)i_e8(0x66); int rex=i_rexop(sz,reg,rm,m,isb); if(rex)i_e8((rex|0x40)); if(two)i_e8(0x0f); if(two==2)i_e8(0x38); i_e8(opc); i_modrm(reg,rm,m); }
static void i_setfl(void){ int a=i_R(),b=i_R(); i_op1(3,0x39,a,b,0,0); } /* cmp: all flags defined */
static int i_nins;
static void i_insn(int allowjmp){
  int k=rnd()%58, sz=rnd()&3, m=(rnd()%3)==0, a=i_R(), b=i_R(); i_nins++;
  if(rnd()&1) sz=(rnd()&1)?3:2;
  uint8_t*b0=i_cp;
  switch(k){
  case 0:case 1:case 2:case 3:case 4:case 5:case 6:case 7:case 8:{ int o=(rnd()&7)*8; if(o==0x10||o==0x18){ if(rnd()&1) o=0; } int dir=rnd()&1; i_op1(sz,o|(dir?2:0)|(sz?1:0),a,b,m,0); if(o==8||o==0x20||o==0x30) i_setfl(); break; } /* and/or/xor: AF undefined */
  case 9:case 10:case 11:case 12:{ int o=rnd()&7; if(sz==0){ i_op1(0,0x80,o,b,m,0); i_e8(rnd()); } else if(rnd()&1){ i_op1(sz,0x83,o,b,m,0); i_e8(rnd()); } else { i_op1(sz,0x81,o,b,m,0); if(sz==1){i_e8(rnd());i_e8(rnd());} else i_e32(rnd()); } if(o==1||o==4||o==6) i_setfl(); break; }
  case 13:case 14:case 15:case 16: i_op1(sz,(rnd()&1)?(sz?0x8b:0x8a):(sz?0x89:0x88),a,b,m,0); break;
  case 17:case 18: i_op1(sz,sz?0x85:0x84,a,b,m,0); i_setfl(); break;
  case 19: i_op1(sz,sz?0xff:0xfe,rnd()&1,b,m,0); break; /* inc dec */
  case 20: i_op1(sz,sz?0xf7:0xf6,2+(rnd()&1),b,m,0); break; /* not neg */
  case 21:case 22:{ int o=(rnd()&1)?4:(rnd()&1)?5:7; i_op1(sz,sz?0xc1:0xc0,o,b,m,0); i_e8(rnd()&63); i_setfl(); break; }
  case 23:{ int o=(rnd()&1)?4:(rnd()&1)?5:7; i_op1(sz,sz?0xd3:0xd2,o,b,m,0); i_setfl(); break; }
  case 24:{ int o=rnd()&3; if(sz<2&&o>=2) o&=1; i_op1(sz,sz?0xc1:0xc0,o,b,m,0); i_e8(rnd()&63); i_setfl(); break; } /* rol ror rcl rcr */
  case 25:{ int o=rnd()&3; i_op1(sz,sz?0xd1:0xd0,o,b,m,0); break; } /* by 1: flags defined */
  case 26: if(!sz)sz=2; i_op1(sz,(rnd()&1)?0xa4:0xac,a,b,m,1); i_e8(rnd()&(sz==1?15:63)); i_setfl(); break;
  case 27: if(!sz)sz=3; i_op1(sz,0xaf,a,b,m,1); i_setfl(); break;
  case 28: i_op1(sz,sz?0xf7:0xf6,4+(rnd()&1),b,m,0); i_setfl(); break; /* mul imul */
  case 29:case 30: if(!sz)sz=2; i_op1(sz,(rnd()&1)?0xb6:0xbe,a,b,m,1); break; /* movzx/movsx r, r/m8 : source byte needs rex for 4-7 */
  case 31: if(sz<2)sz=2; i_op1(sz,(rnd()&1)?0xb7:0xbf,a,b,m,1); break;
  case 32: { int rex=0x48|((a&8)?4:0)|((m?14:b)&8?1:0); i_e8(rex); i_e8(0x63); i_modrm(a,b,m); break; }
  case 33:case 34:case 35:{ int x=i_R(); if(sz<2)sz=3; int rex=(sz==3?8:0)|((a&8)?4:0)|((x&8)?2:0)|((b&8)?1:0); i_e8(0x40|rex); i_e8(0x8d); int d8=rnd()&1; i_e8((d8?0x40:0x80)|(a&7)<<3|4); i_e8((rnd()&3)<<6|(x&7)<<3|(b&7)); if(d8)i_e8(rnd()); else i_e32(rnd()); break; }
  case 36: i_op1(sz,sz?0x87:0x86,a,b,m,0); break; /* xchg */
  case 37: if(sz<2)sz=2; { int rex=(sz==3?8:0)|((a&8)?1:0); if(rex)i_e8(0x40|rex); i_e8(0x0f); i_e8(0xc8|(a&7)); } break;
  case 38: i_op1(2,0x90|(rnd()&15),0,b&15,m,1); break; /* setcc: rex needed for sil etc. -> may hit ah/ch: fine, same on both */
  case 39:case 40: if(!sz)sz=3; i_op1(sz,0x40|(rnd()&15),a,b,m,1); break; /* cmov */
  case 41: if(!sz)sz=2; i_op1(sz,0xba,4+(rnd()&3),b,m,1); i_e8(rnd()&63); i_setfl(); break; /* bt.. imm */
  case 42: if(!sz)sz=3; i_op1(sz,0xa3+(rnd()&3)*8,a,b,0,1); i_setfl(); break;
  case 43: if(rnd()&1) i_e8(0x48); i_e8((rnd()&1)?0x98:0x99); break; /* cdqe cqo */
  case 44:case 45:case 46: if(i_depth<6&&(rnd()&1)){ if(a&8)i_e8(0x41); i_e8(0x50|(a&7)); i_depth++; } else if(i_depth>0){ if(a&8)i_e8(0x41); i_e8(0x58|(a&7)); i_depth--; } break;
  case 47: if(sz&&m){ int o=(rnd()&7)*8; if(o==0x38)o=0; i_e8(0xf0); i_op1(sz,o|1,a,b,1,0); if(o==8||o==0x20||o==0x30) i_setfl(); } break; /* lock op [m],r */
  case 48: if(!sz)sz=3; if(m||(rnd()&1)){ if(m)i_e8(0xf0); i_op1(sz,0xc1,a,b,m,1);} break; /* xadd */
  case 49: if(!sz)sz=2; if(m)i_e8(0xf0); i_op1(sz,0xb1,a,b,m,1); break; /* cmpxchg */
  case 50: if(sz==1)sz=2; if(!sz)sz=3; { i_e8(0xf3); int rex=i_rexop(sz,a,b,m,0); if(rex)i_e8(0x40|rex); i_e8(0x0f); i_e8((int[]){0xb8,0xbc,0xbd}[rnd()%3]); i_modrm(a,b,m); i_setfl(); } break;
  case 51: { int l=rnd()%5, W=(rnd()&1); int v=i_R(); /* andn, shlx/sarx/shrx, rorx-free */ int pp=l==0?0:l; int opc=l==0?0xf2:0xf7; if(l==4){pp=0;opc=0xf5;} int B=m?14:b; i_e8(0xc4); i_e8(((a&8)?0:0x80)|0x40|((B&8)?0:0x20)|2); i_e8((W?0x80:0)|((~v&15)<<3)|pp); i_e8(opc); i_modrm(a,b,m); if(l==0||l==4) i_setfl(); } break;
  case 52: { int W=rnd()&1; int B=m?14:b; i_e8(0xc4); i_e8(((a&8)?0:0x80)|0x40|((B&8)?0:0x20)|3); i_e8((W?0x80:0)|0x78|3); i_e8(0xf0); i_modrm(a,b,m); i_e8(rnd()&63); } break; /* rorx */
  case 53: { int hr=rnd()&3, lr=rnd()&3; int o=(int[]){0x88,0x8a,0x00,0x28,0x38}[rnd()%5]; i_e8(o); i_e8(0xc0|(4+hr)<<3|((rnd()&1)?lr:4+lr)); } break; /* ah bh ch dh */
  case 54: i_e8((rnd()&1)?0xf5:(rnd()&1)?0xf8:0xf9); break; /* cmc clc stc */
  case 55: if(sz<2)sz=2; { int rex=(sz==3?8:0)|((a&8)?1:0); if(rex)i_e8(0x40|rex); if(sz==3&&(rnd()&1)){ i_e8(0xb8|(a&7)); i_e64(rnd()); } else { i_e8(0xc7); i_e8(0xc0|(a&7)); i_e32(rnd()); } } break;
  case 56:case 57: if(allowjmp){ /* jcc over a few instructions, stack i_depth must match */
      int cc=rnd()&15; i_e8(0x0f); i_e8(0x80|cc); uint8_t*fix=i_cp; i_e32(0); int d0=i_depth, n=1+rnd()%4; i_depth=99; for(int i=0;i<n;i++) i_insn(0); i_depth=d0; uint32_t len=i_cp-fix-4; memcpy(fix,&len,4); } break;
  }
  char*d=i_desc+strlen(i_desc); if(d-i_desc<7600&&i_cp>b0){ d+=sprintf(d,"  k%d:",k); for(uint8_t*q=b0;q<i_cp;q++) d+=sprintf(d," %02x",*q); sprintf(d,"\n"); }
}
static void i_gmov(int st,int g,int ofs){ i_e8(0x49|((g&8)?4:0)); i_e8(st?0x89:0x8b); i_e8(0x80|(g&7)<<3|7); i_e32(ofs); }
static void i_build(int n){
  i_cp=i_code; i_desc[0]=0; i_depth=0; i_nins=0; i_e8(0x53);i_e8(0x55);i_e8(0x41);i_e8(0x54);i_e8(0x41);i_e8(0x55);i_e8(0x41);i_e8(0x56);i_e8(0x41);i_e8(0x57);
  i_e8(0x49);i_e8(0x89);i_e8(0xff); i_e8(0x41);i_e8(0xff);i_e8(0xb7);i_e32(offsetof(i_St,fl)); i_e8(0x9d);
  for(int i=0;i<15;i++) if(i!=4) i_gmov(0,i,i*8);
  for(int i=0;i<n;i++) i_insn(1);
  while(i_depth>0){ i_e8(0x58); i_depth--; }
  i_e8(0x9c); i_e8(0x41);i_e8(0x8f);i_e8(0x87);i_e32(offsetof(i_St,fl));
  for(int i=0;i<15;i++) if(i!=4) i_gmov(1,i,i*8);
  i_e8(0x41);i_e8(0x5f);i_e8(0x41);i_e8(0x5e);i_e8(0x41);i_e8(0x5d);i_e8(0x41);i_e8(0x5c);i_e8(0x5d);i_e8(0x5b);i_e8(0xc3);
}
static sigjmp_buf i_jb; static volatile int i_sig; static void i_onsig(int s){ i_sig=s; siglongjmp(i_jb,1); }
static uint64_t i_hash(const void*p,size_t n){ const uint8_t*b=p; uint64_t h=1469598103934665603ull; for(size_t i=0;i<n;i+=8){ uint64_t v; memcpy(&v,b+i,8); h=(h^v)*1099511628211ull; h^=h>>29; } return h; }
static int int_main(int c,char**v){
  int gen=c>1; int total=40000; uint64_t seed=99;
  FILE*f=fopen(gen?"int.ref":"/int.ref",gen?"wb":"rb"); if(!f){ printf("no ref\n"); return 2; }
  if(gen){ fwrite(&total,4,1,f); fwrite(&seed,8,1,f);} else { if(fread(&total,4,1,f)!=1||fread(&seed,8,1,f)!=1) return 2; }
  i_code=mmap((void*)0x10000000,65536,7,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0); { int fd=memfd_create("m",0); ftruncate(fd,i_MEMSZ+8192); i_mem=mmap((void*)0x20000000,i_MEMSZ+8192,3,MAP_SHARED|MAP_FIXED,fd,0); }
  static uint8_t altst[65536]; stack_t ss={.ss_sp=altst,.ss_size=65536}; sigaltstack(&ss,0);
  struct sigaction sa={0}; sa.sa_handler=i_onsig; sa.sa_flags=SA_NODEFER|SA_ONSTACK; sigaction(SIGILL,&sa,0); sigaction(SIGSEGV,&sa,0); sigaction(SIGFPE,&sa,0); sigaction(SIGBUS,&sa,0); sigaction(SIGTRAP,&sa,0);
  int bad=0,sigs=0; double t0=now();
  for(int k=0;k<total;k++){
    rs=seed+k*0x9E3779B97F4A7C15ull; if(!rs)rs=1; for(int i=0;i<4;i++) rnd();
    i_St in; for(int i=0;i<16;i++){ in.g[i]=rnd(); if(rnd()&1) in.g[i]=(int64_t)in.g[i]>>(rnd()&63); if(rnd()%8==0) in.g[i]=0; } in.g[14]=(uint64_t)i_mem; in.fl=0x202|(rnd()&i_F_ALL); in.mh=0;
    for(int i=0;i<i_MEMSZ+4096;i+=8){ uint64_t x=rnd(); memcpy(i_mem+i,&x,8); }
    i_build(1+rnd()%25); __builtin___clear_cache((char*)i_code,(char*)i_cp); i_St s=in; i_sig=0; madvise(i_mem,i_MEMSZ+8192,MADV_DONTNEED);
    if(!sigsetjmp(i_jb,1)) ((void(*)(i_St*))i_code)(&s); else { sigs++; s=in; }
    s.fl&=i_F_ALL; s.mh=i_hash(i_mem,i_MEMSZ+4096)+i_sig; s.g[4]=s.g[15]=0;
    uint64_t h=i_hash(&s,sizeof s),q;
    if(gen){ fwrite(&h,8,1,f); continue; }
    if(fread(&q,8,1,f)!=1){ printf("short ref\n"); bad++; break; }
    if(h!=q){ bad++; if(bad<=6) printf("DIFF int test %d i_sig %d\n%s",k,i_sig,strlen(i_desc)<700?i_desc:""); }
  }
  fclose(f); printf("INT %s: %d tests, %d differ, %d signals, %.1f s\n",gen?"reference":bad?"TEST FAILED":"TEST PASS",total,bad,sigs,now()-t0); return bad?1:0;
}

/* ---- string copies ---- */
#define r_SZ (64*1024)
static uint8_t *r_a,*r_b,*r_ra,*r_rb;
static void ref_movs(uint8_t*m,size_t d,size_t s,size_t n,int ot,int df){ size_t e=1u<<ot; for(size_t i=0;i<n;i++){ uint64_t t=0; memcpy(&t,m+s,e); memcpy(m+d,&t,e); if(df){s-=e;d-=e;}else{s+=e;d+=e;} } }
static void ref_stos(uint8_t*m,size_t d,uint64_t v,size_t n,int ot,int df){ size_t e=1u<<ot; for(size_t i=0;i<n;i++){ memcpy(m+d,&v,e); if(df)d-=e;else d+=e; } }
#define MOVS(sfx) asm volatile("rep movs" sfx:"+S"(S),"+D"(D),"+c"(C)::"memory","cc")
#define MOVSD(sfx) asm volatile("std; rep movs" sfx "; cld":"+S"(S),"+D"(D),"+c"(C)::"memory","cc")
#define STOS(sfx) asm volatile("rep stos" sfx:"+D"(D),"+c"(C):"a"(v):"memory","cc")
#define STOSD(sfx) asm volatile("std; rep stos" sfx "; cld":"+D"(D),"+c"(C):"a"(v):"memory","cc")
#ifdef __i386__
#define REG_RSI REG_ESI
#define REG_RDI REG_EDI
#define REG_RCX REG_ECX
#endif
#ifdef __i386__
#define QM
#define QS
#define QMD
#define QSD
#else
#define QM MOVS("q")
#define QS STOS("q")
#define QMD MOVSD("q")
#define QSD STOSD("q")
#endif
static sigjmp_buf r_jb; static volatile size_t f_si,f_di,f_cx; static volatile int r_nf;
static void r_segv(int s,siginfo_t*i,void*u){ ucontext_t*c=u; f_si=c->uc_mcontext.gregs[REG_RSI]; f_di=c->uc_mcontext.gregs[REG_RDI]; f_cx=c->uc_mcontext.gregs[REG_RCX]; r_nf++; siglongjmp(r_jb,1); }
static int rep_main(void){
  int bad=0; int iters=3000;
  r_a=mmap(0,r_SZ,3,MAP_PRIVATE|MAP_ANONYMOUS,-1,0); r_ra=malloc(r_SZ);
  for(int i=0;i<r_SZ;i++) r_a[i]=r_ra[i]=rnd();
  for(int it=0;it<iters&&bad<10;it++){
    int ot=rnd()%(sizeof(long)==8?4:3), e=1<<ot, df=(rnd()%6)==0, op=rnd()&1; size_t mx=(rnd()&3)?(rnd()&3?300:5000):20000; size_t n=(rnd()%mx)/e;
    size_t span=n*e; size_t d,s;
    if(span+64>=r_SZ) continue;
    d=rnd()%(r_SZ-span-16); s=(rnd()%3)?rnd()%(r_SZ-span-16):(size_t)-1; if(s==(size_t)-1){ long q=(long)d+(long)(rnd()%200)-100; if(q<0)q=0; if(q>(long)(r_SZ-span-16)) q=r_SZ-span-16; s=q; }
    if(rnd()%4==0){ d&=~4095ul; }
    if(df&&n){ d+=span-e; s+=span-e; }
    uint8_t*D=r_a+d; const uint8_t*S=r_a+s; size_t C=n, v=rnd(); if(rnd()%3==0) v=0;
    if(op==0){ if(!df){ switch(ot){case 0:MOVS("b");break;case 1:MOVS("w");break;case 2:MOVS("l");break;case 3:QM;} } else { switch(ot){case 0:MOVSD("b");break;case 1:MOVSD("w");break;case 2:MOVSD("l");break;case 3:QMD;} } ref_movs(r_ra,d,s,n,ot,df);}
    else { if(!df){ switch(ot){case 0:STOS("b");break;case 1:STOS("w");break;case 2:STOS("l");break;case 3:QS;} } else { switch(ot){case 0:STOSD("b");break;case 1:STOSD("w");break;case 2:STOSD("l");break;case 3:QSD;} } ref_stos(r_ra,d,v,n,ot,df);}
    long dd=df?-(long)span:(long)span;
    if(D!=r_a+d+dd||(op==0&&S!=r_a+s+dd)||C){ printf("BAD regs op%d ot%d df%d n%zu\n",op,ot,df,n); bad++; }
    if(memcmp(r_a,r_ra,r_SZ)){ printf("BAD mem op%d ot%d df%d n%zu d%zx s%zx\n",op,ot,df,n,d,s); bad++; memcpy(r_a,r_ra,r_SZ);}
  }
  /* faults in the middle: register state must be exact */
  struct sigaction sa={0}; sa.sa_sigaction=r_segv; sa.sa_flags=SA_SIGINFO|SA_NODEFER; sigaction(SIGSEGV,&sa,0); sigaction(SIGBUS,&sa,0);
  uint8_t*g=mmap(0,8*4096,3,MAP_PRIVATE|MAP_ANONYMOUS,-1,0); mprotect(g+4*4096,4096,0); 
  for(int it=0;it<400&&bad<10;it++){
    int ot=rnd()%(sizeof(long)==8?4:3),e=1<<ot,op=rnd()&1; int off=rnd()%8000; uint8_t*D=g+4*4096-off; const uint8_t*S=r_a+rnd()%4096; if(rnd()&1&&op==0){ S=g+4*4096-off; D=r_a+rnd()%4096; }
    uint8_t*D0=D; const uint8_t*S0=S; size_t n=off/e+1+rnd()%100, C=n,v=rnd(); int pf=r_nf;
    if(!sigsetjmp(r_jb,1)){ if(op==0){ switch(ot){case 0:MOVS("b");break;case 1:MOVS("w");break;case 2:MOVS("l");break;case 3:QM;} } else { switch(ot){case 0:STOS("b");break;case 1:STOS("w");break;case 2:STOS("l");break;case 3:QS;} } }
    uint64_t dn=off/e;
    if(r_nf!=pf+1||f_cx!=n-dn||f_di!=(size_t)D0+dn*e||(op==0&&f_si!=(size_t)S0+dn*e)){ printf("BAD fault op%d ot%d off%d n%zu: r_nf%d cx%zu want %zu\n",op,ot,off,n,r_nf-pf,f_cx,(size_t)(n-dn)); bad++; }
  }
  /* speed */
  uint8_t*x=mmap(0,1<<20,3,MAP_PRIVATE|MAP_ANONYMOUS,-1,0),*y=mmap(0,1<<20,3,MAP_PRIVATE|MAP_ANONYMOUS,-1,0); memset(x,1,1<<20); memset(y,2,1<<20);
  int szs[]={8,16,32,64,256,1024,4096,65536};
  for(int k=0;k<8;k++){ int z=szs[k]; int R=2000000/(z+200)+10; double t0=now(); for(int r=0;r<R;r++){ uint8_t*D=x; const uint8_t*S=y; size_t C=z; MOVS("b"); } double t1=now(); for(int r=0;r<R;r++){ uint8_t*D=x; size_t C=z,v=0; STOS("b"); } double t2=now(); printf("speed %6d bytes: movsb %8.1f ns  stosb %8.1f ns\n",z,(t1-t0)/R*1e9,(t2-t1)/R*1e9); }
  { double t0=now(); for(int i=0;i<100;i++){ struct timespec t={0,1000000}; nanosleep(&t,0); } printf("speed  a sleep of 1 ms takes %.2f ms\n",(now()-t0)*10); }
  printf(bad?"REP TEST FAILED\n":"REP TEST PASS (faults %d)\n",r_nf); return bad?1:0;
}

int main(int c,char**v){
  gt_start(); if(is_init) c=1;
  int r=int_main(c,v)|simd_main(c,v); if(c==1) r|=rep_main();
  if(c==1) for(int i=0;i<2;i++){ const char*p=i?"/x87test32":"/x87test64"; int st=1; pid_t k=fork(); if(k==0){ execl(p,p,"hrun",i?"/x87-32.ref":"/x87-64.ref",(char*)0); _exit(1); } waitpid(k,&st,0); r|=st!=0; }
  if(c==1) for(int i=0;i<12;i++){ static const char*const ps[]={"/looptest64","/looptest32","/flowtest64","/flowtest32","/jcctest64","/jcctest32","/condtest64","/condtest32","/stktest64","/dirtest64","/dirtest32","/spacetest64"}; const char*p=ps[i]; int st=1; pid_t k=fork(); if(k==0){ execl(p,p,(char*)0); _exit(1); } waitpid(k,&st,0); r|=st!=0; }
  printf(r?"CPUTEST FAIL\n":"CPUTEST PASS\n"); gt_end(r);
}
