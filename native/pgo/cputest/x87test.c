/* x87f.c: random x87 and MMX instructions, compared with a reference that this program writes on a real CPU.
   gen: x87f out.bin [n] [seed]; in the guest: /ref.bin.  -DNOTRANS: no transcendental instructions. */
#define _GNU_SOURCE
#include "gt.h"
#include <signal.h>
#include <setjmp.h>
#include <stddef.h>
#include <sys/ucontext.h>
#define MEMSZ 12288
#define FRESH 0x21000000u            /* pages that are new for each test */
#define GUARD 0x22000000u            /* no access */
typedef struct { uint8_t in[108], pad0[4]; uint64_t gin[8]; uint8_t xin[4][16]; uint8_t out[108], pad1[4]; uint64_t g[8]; uint8_t x[4][16]; uint64_t fl; } St;
#define X64 (sizeof(void*)==8)
static uint8_t *code,*cp,*mem; static char desc[8192];
static void e8(int x){*cp++=x;} static void e32(uint32_t x){memcpy(cp,&x,4);cp+=4;} static void e16(int x){e8(x);e8(x>>8);}
/* [rbp+ofs] */
static void mrbp(int reg,int ofs){ e8(0x80|reg<<3|5); e32(ofs); }
static int fault_ok;
/* memory operand of size sz: [rsi+disp32] or absolute through edi-less forms */
static void mrm(int reg,int sz,int al){
  int disp=(int)(rnd()%5000)+1000; if(rnd()%5==0) disp=4096-(rnd()%14); if(rnd()%5==0) disp=2048+(rnd()%16)*16; if(al>1) disp-=disp%al;
  if(rnd()%12==0){ uint32_t a=FRESH+(rnd()%4)*4096+(rnd()%4080); if(rnd()%4==0) a=FRESH+4096-(rnd()%12); if(al>1) a-=a%al; if(X64){ e8(reg<<3|4); e8(0x25); e32(a);} else { e8(reg<<3|5); e32(a);} return; }
  if(fault_ok&&rnd()%60==0){ uint32_t a=GUARD+(rnd()%4000); if(rnd()&1) a=GUARD-(rnd()%sz); if(al>1) a-=a%al; if(X64){ e8(reg<<3|4); e8(0x25); e32(a);} else { e8(reg<<3|5); e32(a);} return; }
  (void)sz; e8(0x80|reg<<3|6); e32(disp-6144); }
static int gr(void){ static const int g[]={0,1,2,3,7}; return g[rnd()%5]; }
static void x87reg(void){ int i=rnd()&7; switch(rnd()%26){
  case 0 ... 2: e8(0xd8); e8(0xc0|rnd()%64); break;
  case 3: case 4: e8(0xdc); { int r=rnd()&7; e8(0xc0|r<<3|i);} break;
  case 5 ... 7: e8(0xde); { static const int r[]={0,1,2,4,5,6,7}; e8(0xc0|r[rnd()%7]<<3|i);} break;
  case 8: e8(0xde); e8(0xd9); break;
  case 9 ... 11: e8(0xd9); e8(0xc0|i); break;                 /* fld */
  case 12: case 13: e8(0xd9); e8(0xc8|i); break;              /* fxch */
  case 14: e8(0xd9); { static const int o[]={0xd0,0xe0,0xe1,0xe4,0xe5}; e8(o[rnd()%5]);} break;
  case 15: e8(0xd9); e8(0xe8+rnd()%7); break;
  case 16: case 17: e8(0xd9);
#ifdef NOTRANS
    { static const int o[]={0xf4,0xf6,0xf7,0xfa,0xfc,0xfd,0xf5,0xf8}; e8(o[rnd()%8]); }
#else
    e8(0xf0+rnd()%16);
#endif
    break;
  case 18: e8(0xda); e8(0xc0|(rnd()&3)<<3|i); break; case 19: e8(0xdb); e8(0xc0|(rnd()&3)<<3|i); break;   /* fcmov */
  case 20: e8(0xdb); e8((rnd()&1?0xe8:0xf0)|i); goto fl; case 21: e8(0xdf); e8((rnd()&1?0xe8:0xf0)|i); fl:
    if(rnd()&1){ e8(0x0f); e8(0x90|"\2\3\4\5\6\7\12\13"[rnd()%8]); e8(0xc0|rnd()%4);} break;             /* fcomi, setcc */
  case 22: e8(0xdd); { static const int r[]={0,1,2,3,4,5}; e8(0xc0|r[rnd()%6]<<3|i);} break;
  case 23: e8(0xdf); { static const int r[]={0,1,2,3}; e8(0xc0|r[rnd()%4]<<3|i);} break;
  case 24: e8(0xda); e8(0xe9); break; case 25: e8(0xdf); e8(0xe0); break; } }
static int st80; static void x87mem(void){ static const struct { uint8_t op,reg,sz; } t[]={ {0xd9,0,4},{0xd9,2,4},{0xd9,3,4},{0xdd,0,8},{0xdd,2,8},{0xdd,3,8},{0xdb,5,10},{0xdb,7,10},{0xdb,0,4},{0xdb,2,4},{0xdb,3,4},{0xdb,1,4},
   {0xdf,0,2},{0xdf,1,2},{0xdf,2,2},{0xdf,3,2},{0xdf,5,8},{0xdf,7,8},{0xdd,1,8},{0xd9,7,2},{0xdd,7,2},{0xdf,5,8},{0xdf,7,8},{0xd9,0,4},{0xdd,0,8},{0xdb,0,4} };
  int k=rnd()%40; if(k<14){ static const uint8_t o[]={0xd8,0xda,0xdc,0xde}; int j=rnd()&3; e8(o[j]); mrm(rnd()&7,"\4\4\10\2"[j],1); }
  else { k-=14; if((k==21||k==22)&&rnd()%3) k=0; if(t[k].op==0xdb&&t[k].reg==7){ e8(0xd9); e8(0xc0|rnd()%8); } e8(t[k].op); mrm(t[k].reg,t[k].sz,1);} }
static void fldcw(void){ static const int pc[]={0,2,3,3}; int cw=0x3f|pc[rnd()&3]<<8|(rnd()&3)<<10|(rnd()%4==0?0x40:0)|(rnd()%6==0?0x1000:0); /* mov word [rsi-6144+16],cw; fldcw */
  e8(0x66); e8(0xc7); e8(0x86); e32(16-6144); e16(cw); e8(0xd9); e8(0xae); e32(16-6144); }
static const uint8_t mm1[]={0x60,0x61,0x62,0x63,0x64,0x65,0x66,0x67,0x68,0x69,0x6a,0x6b,0x6f,0x74,0x75,0x76,0xd1,0xd2,0xd3,0xd4,0xd5,0xd8,0xd9,0xda,0xdb,0xdc,0xdd,0xde,0xdf,0xe0,0xe1,0xe2,0xe3,0xe4,0xe5,0xe8,0xe9,0xea,0xeb,0xec,0xed,0xee,0xef,0xf1,0xf2,0xf3,0xf4,0xf5,0xf6,0xf8,0xf9,0xfa,0xfb,0xfc,0xfd,0xfe};
static void mmx(void){ int r=rnd()&7,m=rnd()&7,ismem=rnd()%3==0,w=X64&&(rnd()&1); switch(rnd()%16){
  case 0 ... 6: { int o=mm1[rnd()%sizeof mm1]; e8(0x0f); e8(o); if(ismem) mrm(r,o<=0x62?4:8,1); else e8(0xc0|r<<3|m);} break;
  case 7: e8(0x0f); e8(0x7f); if(ismem) mrm(r,8,1); else e8(0xc0|r<<3|m); break;
  case 8: if(w)e8(0x48); e8(0x0f); e8(0x6e); if(ismem) mrm(r,w?8:4,1); else e8(0xc0|r<<3|gr()); break;
  case 9: if(w)e8(0x48); e8(0x0f); e8(0x7e); if(ismem) mrm(r,w?8:4,1); else e8(0xc0|r<<3|gr()); break;
  case 10: e8(0x0f); { int o=0x71+rnd()%3; static const int d[]={2,4,6}; int x=d[rnd()%3]; if(o==0x73&&x==4)x=2; e8(o); e8(0xc0|x<<3|m); e8(rnd()%70);} break;
  case 11: e8(0x0f); e8(0x70); if(ismem) mrm(r,8,1); else e8(0xc0|r<<3|m); e8(rnd()); break;
  case 12: e8(0x0f); if(rnd()&1){ e8(0xc4); if(ismem) mrm(r,2,1); else e8(0xc0|r<<3|gr()); } else { e8(0xc5); e8(0xc0|gr()<<3|m);} e8(rnd()); break;
  case 13: e8(0x0f); if(rnd()&1){ e8(0xd7); e8(0xc0|gr()<<3|m);} else { e8(0xe7); mrm(r,8,1);} break;
  case 14: e8(0x0f); e8(0x38); { int o=rnd()%15; if(o>11) o+=0x1c-12; e8(o);} if(ismem) mrm(r,8,1); else e8(0xc0|r<<3|m); break;
  case 15: e8(0x0f); e8(0x3a); e8(0x0f); if(ismem) mrm(r,8,1); else e8(0xc0|r<<3|m); e8(rnd()%20); break; } }
static void sse(void){ int r=rnd()&3,m=rnd()&7; switch(rnd()%7){
  case 0: e8(0xf3); e8(0x0f); e8(0xd6); e8(0xc0|r<<3|m); break;                              /* movq2dq */
  case 1: e8(0xf2); e8(0x0f); e8(0xd6); e8(0xc0|m<<3|r); break;                              /* movdq2q */
  case 2: e8(0x0f); e8(0x2a); if(rnd()&1) mrm(r,8,1); else e8(0xc0|r<<3|m); break;           /* cvtpi2ps */
  case 3: e8(0x66); e8(0x0f); e8(0x2a); if(rnd()&1) mrm(r,8,1); else e8(0xc0|r<<3|m); break; /* cvtpi2pd */
  case 4: e8(0x0f); e8(0x2c+(rnd()&1)); if(rnd()&1) mrm(m,8,1); else e8(0xc0|m<<3|r); break; /* cvt(t)ps2pi */
  case 5: e8(0x66); e8(0x0f); e8(0xd4); e8(0xc0|r<<3|(rnd()&3)); break;                      /* paddq xmm */
  case 6: e8(0x66); e8(0x0f); e8(0x2c+(rnd()&1)); e8(0xc0|m<<3|r); break; } }                /* cvt(t)pd2pi */
static void other(void){ switch(rnd()%8){ case 0: e8(0xeb); e8(0); break; case 1: e8(0x01); e8(0xc0|gr()<<3|gr()); break; case 2: e8(0x89); mrm(gr(),4,1); break;
  case 3: e8(0x8b); mrm(gr(),4,1); break; case 4: e8(0x39); e8(0xc0|gr()<<3|gr()); e8(0x74); e8(0); break; case 5: e8(0x9b); break; case 6: e8(0x50); e8(0x53); e8(0x0f); e8(0xa2); e8(0x5b); e8(0x58); e8(0x31); e8(0xc9); e8(0x31); e8(0xd2); break;
  case 7: e8(0x31); e8(0xc0|gr()*9); break; } }
static void envi(void){ switch(rnd()%8){ case 0: case 1: e8(0x0f); e8(0x77); break; case 2: e8(0xdb); e8(0xe3); break; case 3: e8(0xdb); e8(0xe2); break;
  case 4: { int o=(rnd()&1)*128; e8(0xd9); e8(0xb6); e32(7168+o-6144); if(rnd()&1) e8(0xeb),e8(0); e8(0xd9); e8(0xa6); e32(7168+o-6144);} break;      /* fnstenv, fldenv */
  case 5: { int o=(rnd()&1)*128; e8(0xdd); e8(0xb6); e32(7424+o-6144); if(rnd()&1) e8(0xeb),e8(0); e8(0xdd); e8(0xa6); e32(7424+o-6144);} break;      /* fnsave, frstor */
  case 6: { int o=(rnd()&1)*512; e8(0x0f); e8(0xae); e8(0x86); e32(8192+o-6144); if(rnd()&1){ e8(0x0f); e8(0xae); e8(0x8e); e32(8192+o-6144);} } break;  /* fxsave, fxrstor */
  case 7: e8(0xdb); { static const int o[]={0xe0,0xe1,0xe4}; e8(o[rnd()%3]);} break; } }
static uint8_t *istart[200]; static int ni; static int st80;
static void build(int n,int mix){
  cp=code; ni=0; st80=0; if(X64){ e8(0x53);e8(0x55);e8(0x48);e8(0x89);e8(0xfd); } else { e8(0x53);e8(0x55);e8(0x56);e8(0x57); e8(0x8b);e8(0x6c);e8(0x24);e8(20); }
  for(int i=0;i<4;i++){ e8(0x0f); e8(0x10); mrbp(i,offsetof(St,xin)+16*i); }
  e8(0xdd); mrbp(4,offsetof(St,in));                                                                  /* frstor */
  static const int g[]={0,1,2,3,7,6}; for(int i=0;i<6;i++){ if(X64)e8(0x48); e8(0x8b); mrbp(g[i],offsetof(St,gin)+8*g[i]); }
  e8(0x68); e32(0x202|(rnd()&0x8d5)); e8(0x9d);                                                       /* known flags */
  for(int i=0;i<n;i++){ istart[ni++]=cp; int k=rnd()%100; if(k<4) envi(); else if(k<8) fldcw(); else if(k<16) other(); else if(mix==0){ if(k<60) x87reg(); else x87mem(); } else if(mix==1){ if(k<92) mmx(); else sse(); }
    else { if(k<40) x87reg(); else if(k<62) x87mem(); else if(k<90) mmx(); else sse(); } }
  istart[ni]=cp; e8(0x9c); if(X64) e8(0x59); else e8(0x59);                                           /* pushf; pop rcx: ecx is lost, fine */
  if(X64)e8(0x48); e8(0x89); mrbp(1,offsetof(St,fl));
  static const int g2[]={0,2,3,7}; for(int i=0;i<4;i++){ if(X64)e8(0x48); e8(0x89); mrbp(g2[i],offsetof(St,g)+8*g2[i]); }
  e8(0xdd); mrbp(6,offsetof(St,out));                                                                 /* fnsave */
  for(int i=0;i<4;i++){ e8(0x0f); e8(0x11); mrbp(i,offsetof(St,x)+16*i); }
  if(X64){ e8(0x5d);e8(0x5b);} else { e8(0x5f);e8(0x5e);e8(0x5d);e8(0x5b);} e8(0xc3);
}
static void num(uint8_t*p,int n){ int k=rnd()%7; for(int i=0;i+8<=n;i+=8){ uint64_t v; if((i&15)==0) k=rnd()%7; switch(k){
  case 0: v=rnd(); break; case 1:{ float a=(float)((int)(rnd()%2000)-1000)/8.0f,b=(float)((int64_t)rnd()>>40)*1e-3f; memcpy(&v,&a,4); memcpy((char*)&v+4,&b,4);} break;
  case 2: case 3:{ double a=(double)((int64_t)rnd()>>(rnd()%60))*0.37; memcpy(&v,&a,8);} break; case 4: v=rnd()&0x000300ff007f00ffull; break;
  case 5: { static const uint64_t s[]={0,0x8000000000000000ull,0x3ff0000000000000ull,0x7ff0000000000000ull,0xfff0000000000000ull,0x7ff8000000000001ull,0x7ff0000000000001ull,1,0x7fefffffffffffffull,0x7f8000007fc00000ull,0x7f800001ff800000ull,0x0000000180000000ull}; v=s[rnd()%12]; } break;
  default: { long double a=(long double)(int64_t)rnd(); a*=(rnd()&1)?0x1p-60L:0x1p-20L; uint8_t t[16]; memset(t,0,16); memcpy(t,&a,10); if(i+16<=n){ memcpy(p+i,t,16); i+=8; continue;} v=5; } } memcpy(p+i,&v,8);} }
static void f80(uint8_t*p){ int k=rnd()%10; long double a; if(k<6) a=(long double)(double)((int64_t)rnd()>>(rnd()%60))*0.001L; else if(k<8) a=(long double)(int)(rnd()%100); else { memset(p,0,10); uint64_t m=rnd()|1ull<<63; int e=(int[]){0x7fff,0,0x3fff,0x4000+rnd()%60}[rnd()%4]; if(e==0&&rnd()&1) m&=~(1ull<<63); if(e==0x7fff&&rnd()&1) m=1ull<<63; if(rnd()%8==0){m=0;e=0;} memcpy(p,&m,8); p[8]=e; p[9]=e>>8|(rnd()&1)<<7; return; } if(rnd()&1)a=-a; memcpy(p,&a,10); }
static void mkstate(St*s,int mix){ memset(s,0,sizeof*s); uint32_t*w=(uint32_t*)s->in; int top=rnd()&7,used=rnd()%9; if(rnd()%3==0) used=rnd()%4; static const int pc[]={0,2,3,3};
  w[0]=0xffff0000u|0x3f|(rnd()&1?0x300:pc[rnd()&3]<<8|(rnd()&3)<<10); w[1]=0xffff0000u|top<<11|(rnd()%3==0?rnd()&0x4700:0); uint32_t tw=0; for(int i=0;i<8;i++){ int phys=(top+i)&7; if(i>=used) tw|=3u<<(2*phys); } if(mix==1&&rnd()&1) tw=rnd()&1?0:0xffff; if(rnd()%10==0) tw=0,tw|=(rnd()&1?3:0)|(rnd()&1?0x300:0);
  w[2]=0xffff0000u|tw; w[6]=0xffff0000u; for(int i=0;i<8;i++) f80(s->in+28+10*i);
  for(int i=0;i<8;i++) s->gin[i]=rnd()&((rnd()&1)?~0ull:0xffff); s->gin[6]=(uint64_t)(uintptr_t)mem+6144; num((uint8_t*)s->xin,64); }
static sigjmp_buf jb; static volatile int sig; static uint64_t sigfp[14]; static long sigip;
static void onsig(int s,siginfo_t*si,void*u){ ucontext_t*c=u; sig=s; memset(sigfp,0,sizeof sigfp);
#ifdef __x86_64__
  sigip=c->uc_mcontext.gregs[REG_RIP]; struct _libc_fpstate*f=c->uc_mcontext.fpregs; sigfp[0]=(f->cwd&0x1f3f)|(uint64_t)f->swd<<16|(uint64_t)f->ftw<<32; for(int i=0;i<8;i++) memcpy((char*)(sigfp+1)+10*i,&f->_st[i],10);
#else
  sigip=c->uc_mcontext.gregs[REG_EIP]; struct _libc_fpstate*f=c->uc_mcontext.fpregs; sigfp[0]=(f->cw&0x1f3f)|(uint64_t)(f->sw&0xffff)<<16; int tw=0; for(int i=0;i<8;i++) if(((f->tag>>(2*i))&3)!=3) tw|=1<<i; sigfp[0]|=(uint64_t)tw<<32; for(int i=0;i<8;i++) memcpy((char*)(sigfp+1)+10*i,&f->_st[i],10);
#endif
  { char t[80]; memcpy(t,sigfp+1,80); int top=(sigfp[0]>>27)&7; for(int i=0;i<8;i++) memcpy((char*)(sigfp+1)+10*((top+i)&7),t+10*i,10); sigfp[0]&=~(7ull<<27|1ull<<25); }   /* order of the registers; a page fault in an MMX store can have changed TOP */
  siglongjmp(jb,1); }
static uint64_t hash(const void*p,size_t n){ const uint8_t*b=p; uint64_t h=1469598103934665603ull; for(size_t i=0;i<n;i+=8){ uint64_t v; memcpy(&v,b+i,8); h=(h^v)*1099511628211ull; h^=h>>29; } return h; }
typedef struct { uint8_t f[112]; uint64_t g[8]; uint8_t x[4][16]; uint64_t mh,fh; uint64_t sf[14]; int sig,ip; } Rec;
static void pr(const char*n,const uint8_t*f){ const uint32_t*w=(void*)f; printf("  %s cw %04x sw %04x tw %04x\n",n,w[0]&0xffff,w[1]&0xffff,w[2]&0xffff); for(int i=0;i<8;i++){ printf("     st%d ",i); for(int j=9;j>=0;j--) printf("%02x%s",f[28+10*i+j],j==8?" ":""); printf("\n"); } }
int main(int c,char**v){
  gt_start(); if(is_init) c=1; int gen=c>2&&strstr(v[1],"gen"),hm=c>2&&v[1][0]=='h'; int total=60000; uint64_t seed=99; int only=-1; if(gen&&c>3) total=atoi(v[3]); if(gen&&c>4) seed=strtoull(v[4],0,0);
  /* gen/hgen <file> [n] [seed]: write results or only hashes;  hrun <file>: compare with hashes;  no arguments: compare with /ref.bin */
  FILE*f=fopen(c>2?v[2]:"/ref.bin",gen?"wb":"rb"); if(!f){ printf("no ref\n"); gt_end(2); } if(gen){ fwrite(&total,4,1,f); fwrite(&seed,8,1,f);} else if(fread(&total,4,1,f)!=1||fread(&seed,8,1,f)!=1) gt_end(2);
  if(getenv("only")) only=atoi(getenv("only"));
  code=mmap((void*)0x10000000,65536,7,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0); mem=mmap((void*)0x20000000,MEMSZ+8192,3,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0);
  uint8_t*fr=mmap((void*)(uintptr_t)FRESH,20480,3,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0); mmap((void*)(uintptr_t)(GUARD-4096),4096,3,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0); mmap((void*)(uintptr_t)GUARD,8192,0,MAP_PRIVATE|MAP_ANONYMOUS|MAP_FIXED,-1,0);
  struct sigaction sa; memset(&sa,0,sizeof sa); sa.sa_sigaction=onsig; sa.sa_flags=SA_NODEFER|SA_SIGINFO; int ss[]={SIGILL,SIGSEGV,SIGFPE,SIGBUS,SIGTRAP}; for(int i=0;i<5;i++) sigaction(ss[i],&sa,0);
  int bad=0,sigs=0; double t0=now();
  for(int k=0;k<total;k++){
    rs=seed+k*0x9E3779B97F4A7C15ull; if(!rs)rs=1; for(int i=0;i<4;i++) rnd(); int mix=rnd()%3; int n=k<total/3?1+rnd()%3:3+rnd()%40; fault_ok=rnd()%3==0;
    static St in,s; mkstate(&in,mix); num(mem,MEMSZ); madvise(fr,20480,MADV_DONTNEED); build(n,mix); s=in; sig=0; sigip=0; memset(sigfp,0,sizeof sigfp);
    if(!sigsetjmp(jb,1)) ((void(*)(St*))code)(&s); else sigs++;
    asm volatile("fninit; emms");
    Rec r,q; memset(&r,0,sizeof r);
    if(!sig){ memcpy(r.f,s.out,108); uint32_t*w=(void*)r.f; w[0]&=0x1f3f; w[1]&=0xffff; w[2]&=0xffff; w[3]=w[4]=w[5]=w[6]=0; memcpy(r.g,s.g,64); r.g[1]=0; memcpy(r.x,s.x,64); }
    /* pointers in images are not compared; unused bits neither */
    for(int o=0;o<256;o+=128) memset(mem+7168+o+12,0,16),memset(mem+7424+o+12,0,16),mem[7168+o]&=0x3f,mem[7424+o]&=0x3f; for(int o=0;o<256;o+=128) for(int i=0;i<3;i++) memset(mem+7168+o+4*i+2,0,2),memset(mem+7424+o+4*i+2,0,2); for(int o=0;o<1024;o+=512){ memset(mem+8192+o+6,0,18); mem[8192+o]&=0x3f; memset(mem+8192+o+28,0,4); memset(mem+8192+o+160+64,0,512-160-64);
      for(int i=0;i<8;i++) memset(mem+8192+o+32+16*i+10,0,6); }
    r.mh=hash(mem,MEMSZ); r.fh=hash(fr,16384); r.sig=sig; r.ip=sigip; memcpy(r.sf,sigfp,sizeof sigfp);
    /* fstp m80 leaves another value in a register that is empty */
    if(st80&&!sig){ uint32_t*w=(void*)r.f; for(int i=0;i<8;i++){ int ph=((w[1]>>11)+i)&7; if(((w[2]>>(2*ph))&3)==3) memset(r.f+28+10*i,0,10); } } if(st80&&sig) for(int i=0;i<8;i++) if(!((sigfp[0]>>(32+((((sigfp[0]>>16)>>11)+i)&7)))&1)) memset((char*)r.sf+8+10*i,0,10);
    if(hm){ uint32_t h=hash(&r,sizeof r),w=0; if(gen){ fwrite(&h,4,1,f); continue; } if(fread(&w,4,1,f)!=1){ printf("short ref\n"); bad=1; break; } if(h!=w&&bad++<8&&n<16){ printf("DIFF x87 test %d mix %d n %d sig %d %x\n",k,mix,n,r.sig,r.ip); for(int i=0;i<ni;i++){ printf("%p:",istart[i]); for(uint8_t*z=istart[i];z<istart[i+1];z++) printf(" %02x",*z); printf("\n"); } pr("in",in.in); pr("got",r.f); } continue; }
    if(gen){ fwrite(&r,sizeof r,1,f); if(only==k){ for(int i=0;i<ni;i++){ printf("%p:",istart[i]); for(uint8_t*z=istart[i];z<istart[i+1];z++) printf(" %02x",*z); printf("\n"); } pr("in",in.in); pr("out",r.f);} continue; }
    if(fread(&q,sizeof q,1,f)!=1){ printf("short ref\n"); break; }
    if(getenv("loose")) for(int i=0;i<8;i++) if(q.f[28+10*i+8]==0xff&&q.f[28+10*i+9]==0xff) r.f[28+10*i+8]=r.f[28+10*i+9]=0xff;
    if(memcmp(&r,&q,sizeof r)){ if(bad++<12){ printf("DIFF test %d mix %d n %d sig %d/%d ip %x/%x mem %d fresh %d g %d x %d f %d sf %d\n",k,mix,n,r.sig,q.sig,r.ip,q.ip,r.mh!=q.mh,r.fh!=q.fh,!!memcmp(r.g,q.g,64),!!memcmp(r.x,q.x,64),!!memcmp(r.f,q.f,112),!!memcmp(r.sf,q.sf,sizeof r.sf));
        if(n<16) for(int i=0;i<ni;i++){ printf("%p:",istart[i]); for(uint8_t*z=istart[i];z<istart[i+1];z++) printf(" %02x",*z); printf("\n"); } if(bad<4){ pr("in",in.in); pr("got",r.f); pr("want",q.f); for(int i=0;i<8;i++) if(r.g[i]!=q.g[i]) printf("  g%d %llx want %llx\n",i,(long long)r.g[i],(long long)q.g[i]); for(int i=0;i<14;i++) if(r.sf[i]!=q.sf[i]) printf("  sf%d %llx want %llx\n",i,(long long)r.sf[i],(long long)q.sf[i]); } } }
  }
  fclose(f); printf("X87 (%d bit) %s: %d tests, %d differ, %d signals, %.1f s\n",(int)sizeof(void*)*8,gen?"reference":bad?"TEST FAILED":"TEST PASS",total,bad,sigs,now()-t0); if(!is_init) exit(bad?1:0); gt_end(bad?1:0);
}
