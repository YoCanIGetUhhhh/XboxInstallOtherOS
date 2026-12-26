#define _GNU_SOURCE
#include "gt.h"
/* loop, loope, loopne, jcxz: taken and not taken, for each reason */
#ifdef __x86_64__
#define CX "rcx"
#else
#define CX "ecx"
#endif
static int T(int n,int cx,int zf){ int r=0,out; long c=cx;
#define L(ins) asm volatile("cmp %3,%4\n " ins " 1f\n mov $0,%0\n jmp 2f\n1: mov $1,%0\n2:" : "=r"(r),"+c"(c) : "r"(0),"r"(zf?5:6),"r"(5) : "cc")
  switch(n){ case 0: L("loop"); break; case 1: L("loope"); break; case 2: L("loopne"); break; case 3: L("j" CX "z"); break; } out=r|(int)(c&0xff)<<8; return out; }
int main(void){ gt_start(); int bad=0; for(int k=0;k<300;k++) for(int n=0;n<4;n++) for(int cx=0;cx<4;cx++) for(int z=0;z<2;z++){ int c2=n<3?(cx-1)&0xff:cx; long full=n<3?(long)cx-1:cx; int t=n==0?full!=0:n==1?full!=0&&z:n==2?full!=0&&!z:full==0; int w=t|c2<<8, g=T(n,cx,z); if(g!=w){ if(bad++<5) printf("LOOP n%d cx%d z%d got %x want %x\n",n,cx,z,g,w);} }
  printf("LOOP %s\n",bad?"TEST FAILED":"TEST PASS"); if(!is_init) exit(bad!=0); gt_end(bad!=0); }
