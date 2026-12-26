/* jcc: every conditional jump, set and move after cmp, sub, test, add, and ... for all operand sizes; the flags are also read later */
#include "gt.h"
typedef unsigned long ul;
static int bad; static long cnt; static long one=1;
#define BITS (sizeof(long)*8)
static int cond(int c,int cf,int pf,int zf,int sf,int of){ int r; switch(c>>1){ case 0:r=of;break; case 1:r=cf;break; case 2:r=zf;break; case 3:r=cf|zf;break; case 4:r=sf;break; case 5:r=pf;break; case 6:r=sf!=of;break; default:r=zf|(sf!=of);} return r^(c&1); }
static int par(ul v){ return !(__builtin_popcount(v&255)&1); }
static ul m(ul v,int s){ return s==(int)sizeof(long)?v:v&((1ul<<(8*s))-1); }
static int top(ul v,int s){ return (v>>(8*s-1))&1; }
/* returns bits: jump taken | set << 1 | cmov << 2 ; *fl = flags read afterwards */
#define ONE(op,sfx,rg,c,cc) case c: \
 asm volatile(op sfx " %" rg "[b],%" rg "[a]\n j" cc " 1f\n movl $0,%[j]\n jmp 2f\n .p2align 3\n1: movl $1,%[j]\n2: pushf\n pop %[f]\n" :[a]"+q"(a),[j]"=m"(j),[f]"=&r"(f):[b]"q"(b):"cc"); \
 asm volatile(op sfx " %" rg "[b],%" rg "[x]\n set" cc " %[s]\n" :[x]"+q"(x),[s]"=m"(st):[b]"q"(b):"cc"); \
 asm volatile(op sfx " %" rg "[b],%" rg "[y]\n cmov" cc " %[k],%[q]\n" :[y]"+q"(y),[q]"+r"(q):[b]"q"(b),[k]"m"(one):"cc"); break;
#define ALL(op,sfx,rg) switch(c){ ONE(op,sfx,rg,0,"o") ONE(op,sfx,rg,1,"no") ONE(op,sfx,rg,2,"b") ONE(op,sfx,rg,3,"ae") ONE(op,sfx,rg,4,"e") ONE(op,sfx,rg,5,"ne") ONE(op,sfx,rg,6,"be") ONE(op,sfx,rg,7,"a") ONE(op,sfx,rg,8,"s") ONE(op,sfx,rg,9,"ns") ONE(op,sfx,rg,10,"p") ONE(op,sfx,rg,11,"np") ONE(op,sfx,rg,12,"l") ONE(op,sfx,rg,13,"ge") ONE(op,sfx,rg,14,"le") ONE(op,sfx,rg,15,"g") }
#ifdef __x86_64__
#define SZ(op) switch(s){ case 1: ALL(op,"b","b") break; case 2: ALL(op,"w","w") break; case 4: ALL(op,"l","k") break; default: ALL(op,"q","q") }
#else
#define SZ(op) switch(s){ case 1: ALL(op,"b","b") break; case 2: ALL(op,"w","w") break; default: ALL(op,"l","k") }
#endif
static __attribute__((noinline)) void t(int o,int s,int c,ul a0,ul b){ ul a=a0,x=a0,y=a0,f=0; long q=0; int j=0; unsigned char st=0;
 switch(o){ case 0: SZ("cmp") break; case 1: SZ("sub") break; case 2: SZ("test") break; case 3: SZ("add") break; case 4: SZ("and") break; default: SZ("xor") break; }
 ul A=m(a0,s),B=m(b,s),r; int cf=0,of=0; switch(o){ case 0: case 1: r=m(A-B,s); cf=A<B; of=top((A^B)&(A^r),s); break; case 2: case 4: r=A&B; break; case 3: r=m(A+B,s); cf=r<A; of=top(~(A^B)&(A^r),s); break; default: r=A^B; }
 int zf=r==0,sf=top(r,s),pf=par(r),w=cond(c,cf,pf,zf,sf,of); ul ef=(ul)(cf|pf<<2|zf<<6|sf<<7|of<<11), g=f&0x8c5; ul want=(o==0||o==2)?a0:(s==4&&sizeof(long)==8)?r:(a0&~m(~0ul,s))|r;
 cnt++; if(j!=w||st!=w||q!=w||g!=ef||a!=want){ if(bad++<10) printf("JCC op %d size %d cond %d a %lx b %lx: jump %d set %d cmov %ld want %d flags %lx want %lx result %lx want %lx\n",o,s,c,a0,b,j,st,q,w,g,ef,a,want); } }
/* loops: the flags die in the next block or not */
static __attribute__((noinline)) long lp(int n,ul lim){ long r=0; for(int i=0;i<n;i++){ unsigned u=(unsigned)rnd(); int v=(int)rnd(); if(u<(unsigned)lim) r+=1; if(v<(int)lim) r+=2; if(u==(unsigned)lim) r+=4; if((unsigned)(v&15)<=(unsigned)(lim&15)) r+=8; if((v&15)<=(int)(lim&15)) r+=16; if((long)rnd()>(long)lim) r+=32; } return r; }
int main(void){ gt_start(); static const ul v[]={0,1,2,0x7f,0x80,0x81,0xff,0x100,0x7fff,0x8000,0xffff,0x10000,0x7fffffff,0x80000000ul,0x80000001ul,0xffffffffu,
#ifdef __x86_64__
 0x100000000ul,0x100000001ul,0x7fffffff80000000ul,0x7ffffffffffffffful,0x8000000000000000ul,0xffffffff00000000ul,0xffffffff80000000ul,0xfffffffffffffffful,
#endif
 }; int n=sizeof v/sizeof*v;
 for(int o=0;o<6;o++) for(int s=1;s<=(int)sizeof(long);s*=2) for(int c=0;c<16;c++){ for(int i=0;i<n;i++) for(int k=0;k<n;k++) t(o,s,c,v[i],v[k]); for(int i=0;i<200;i++){ ul a=rnd(),b=rnd(); if(i&1) a&=(1ul<<(rnd()%BITS))-1; if(i&2) b&=(1ul<<(rnd()%BITS))-1; if(i%5==0) b=a^(rnd()&1)<<(rnd()%BITS); t(o,s,c,a,b); } }
 rs=1234567; long h=0; for(int i=0;i<60;i++) h=h*31+lp(3000,rnd()); long want=sizeof(long)==8?WANT64:WANT32; if(want&&h!=want){ bad++; printf("JCC loop %ld want %ld\n",h,want);} if(!want) printf("loop %ld\n",h);
 printf("JCC %s: %ld tests, %d differ\n",bad?"TEST FAILED":"TEST PASS",cnt,bad); if(!is_init) exit(bad!=0); gt_end(bad!=0); }
