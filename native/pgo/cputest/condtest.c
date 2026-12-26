/*
 * Every conditional jump, set and move after ADD, SUB and CMP with a constant, INC and DEC, for all operand sizes, in one
 * block and in two; and SETcc to a page that is not there yet: the instruction runs twice, with the same flags.
 */
#include "gt.h"
typedef unsigned long ul;
static int bad; static long cnt; static long one=1;
#define BITS (sizeof(long)*8)
static int cond(int c,int cf,int pf,int zf,int sf,int of){ int r; switch(c>>1){ case 0:r=of;break; case 1:r=cf;break; case 2:r=zf;break; case 3:r=cf|zf;break; case 4:r=sf;break; case 5:r=pf;break; case 6:r=sf!=of;break; default:r=zf|(sf!=of);} return r^(c&1); }
static int par(ul v){ return !(__builtin_popcount(v&255)&1); }
static ul m(ul v,int s){ return s==(int)sizeof(long)?v:v&((1ul<<(8*s))-1); }
static int top(ul v,int s){ return (v>>(8*s-1))&1; }
#define ONE(ins,rg,c,cc) case c: \
 asm volatile("btl $0,%[cy]\n " ins " %" rg "[a]\n j" cc " 1f\n movl $0,%[j]\n jmp 2f\n .p2align 3\n1: movl $1,%[j]\n2: pushf\n pop %[f]\n" :[a]"+q"(a),[j]"=m"(j),[f]"=&r"(f):[cy]"r"(cy):"cc"); \
 asm volatile("btl $0,%[cy]\n " ins " %" rg "[x]\n set" cc " %[s]\n" :[x]"+q"(x),[s]"=m"(st):[cy]"r"(cy):"cc"); \
 asm volatile("btl $0,%[cy]\n " ins " %" rg "[y]\n jmp 1f\n nop\n1: cmov" cc " %[k],%[q]\n" :[y]"+q"(y),[q]"+r"(q):[k]"m"(one),[cy]"r"(cy):"cc"); \
 asm volatile("btl $0,%[cy]\n " ins " %" rg "[z]\n jmp 1f\n nop\n1: j" cc " 1f\n movl $0,%[j]\n jmp 2f\n1: movl $1,%[j]\n2: pushf\n pop %[f]\n" :[z]"+q"(z),[j]"=m"(j2),[f]"=&r"(f2):[cy]"r"(cy):"cc"); break;
#define ALL(ins,rg) switch(c){ ONE(ins,rg,0,"o") ONE(ins,rg,1,"no") ONE(ins,rg,2,"b") ONE(ins,rg,3,"ae") ONE(ins,rg,4,"e") ONE(ins,rg,5,"ne") ONE(ins,rg,6,"be") ONE(ins,rg,7,"a") ONE(ins,rg,8,"s") ONE(ins,rg,9,"ns") ONE(ins,rg,10,"p") ONE(ins,rg,11,"np") ONE(ins,rg,12,"l") ONE(ins,rg,13,"ge") ONE(ins,rg,14,"le") ONE(ins,rg,15,"g") }
#ifdef __x86_64__
#define SZ(op,ib,iw,il,iq) switch(s){ case 1: ALL(op "b " ib,"b") break; case 2: ALL(op "w " iw,"w") break; case 4: ALL(op "l " il,"k") break; default: ALL(op "q " iq,"q") }
#else
#define SZ(op,ib,iw,il,iq) switch(s){ case 1: ALL(op "b " ib,"b") break; case 2: ALL(op "w " iw,"w") break; default: ALL(op "l " il,"k") }
#endif
#define T(n,op,kind,ib,iw,il,iq,vb,vw,vl,vq) static __attribute__((noinline)) void t##n(int s,int c,ul a0,int cy){ ul a=a0,x=a0,y=a0,z=a0,f=0,f2=0; long q=0; int j=0,j2=0; unsigned char st=0; SZ(op,ib,iw,il,iq) \
 chk(kind,s,c,a0,s==1?(ul)(long)(signed char)(vb):s==2?(ul)(long)(short)(vw):s==4?(ul)(long)(int)(vl):(ul)(long)(vq),cy,a,x,y,z,f,f2,j,j2,st,q); }
static void chk(int o,int s,int c,ul a0,ul b,int cy,ul a,ul x,ul y,ul z,ul f,ul f2,int j,int j2,int st,long q){
 ul A=m(a0,s),B=m(b,s),r; int cf,of; if(o==0||o==3){ r=m(A+B,s); cf=r<A; of=top(~(A^B)&(A^r),s); } else { r=m(A-B,s); cf=A<B; of=top((A^B)&(A^r),s); } if(o>=3) cf=cy;
 int zf=r==0,sf=top(r,s),pf=par(r),w=cond(c,cf,pf,zf,sf,of); ul ef=(ul)(cf|pf<<2|zf<<6|sf<<7|of<<11); ul want=o==2?a0:(s==4&&sizeof(long)==8)?r:(a0&~m(~0ul,s))|r;
 cnt++; if(j!=w||j2!=w||st!=w||q!=w||(f&0x8c5)!=ef||(f2&0x8c5)!=ef||a!=want||x!=want||y!=want||z!=want){ if(bad++<12) printf("COND op %d size %d cond %d a %lx b %lx: jump %d %d set %d cmov %ld want %d flags %lx %lx want %lx result %lx want %lx\n",o,s,c,a0,b,j,j2,st,q,w,f&0x8c5,f2&0x8c5,ef,a,want); } }
#define ADDS(n,b,w,l,q) T(n,"add",0,"$" #b ",","$" #w ",","$" #l ",","$" #q ",",b,w,l,q)
#define SUBS(n,b,w,l,q) T(n,"sub",1,"$" #b ",","$" #w ",","$" #l ",","$" #q ",",b,w,l,q)
#define CMPS(n,b,w,l,q) T(n,"cmp",2,"$" #b ",","$" #w ",","$" #l ",","$" #q ",",b,w,l,q)
ADDS(0,1,1,1,1) ADDS(1,-1,-1,-1,-1) ADDS(2,32,32,32,32) ADDS(3,-90,-90,-90,-90) ADDS(4,127,32767,0x7fffffff,0x7fffffff) ADDS(5,-128,-32768,-0x80000000,-0x80000000L) ADDS(6,0,0,0,0) ADDS(7,-123,0x1234,0x12345678,-0x12345678)
SUBS(10,1,1,1,1) SUBS(11,-1,-1,-1,-1) SUBS(12,32,32,32,32) SUBS(13,-90,-90,-90,-90) SUBS(14,127,32767,0x7fffffff,0x7fffffff) SUBS(15,-128,-32768,-0x80000000,-0x80000000L) SUBS(16,0,0,0,0)
CMPS(20,1,1,1,1) CMPS(21,-1,-1,-1,-1) CMPS(22,9,300,70000,70000) CMPS(23,-128,-32768,-0x80000000,-0x80000000L)
T(30,"inc",3,"","","","",1,1,1,1) T(31,"dec",4,"","","","",1,1,1,1)
static void (*const F[])(int,int,ul,int)={t0,t1,t2,t3,t4,t5,t6,t7,t10,t11,t12,t13,t14,t15,t16,t20,t21,t22,t23,t30,t31};
/* The flags are overwritten right after SETcc, so generated code could have thrown away what it needs for the second time. */
#define FT(n,ins,cc) static __attribute__((noinline)) int f##n(ul v,unsigned char*p){ asm volatile(ins "\n set" cc " 0x978(%[p])\n orl $0x1f,%%ecx\n cmpl %%edx,%%ecx\n" :"+d"(v):[p]"r"(p):"cc","memory","ecx"); return p[0x978]; }
FT(0,"addb $0xa6,%%dl","g") FT(1,"addb $0xa6,%%dl","l") FT(2,"subb $0x25,%%dl","le") FT(3,"decb %%dl","g") FT(4,"incb %%dl","ge") FT(5,"addl $0x12345678,%%edx","g") FT(6,"decl %%edx","le") FT(7,"addw $-3,%%dx","l") FT(8,"subl $77,%%edx","b") FT(9,"addb $0xa6,%%dl","o")
static int (*const FP[])(ul,unsigned char*)={f0,f1,f2,f3,f4,f5,f6,f7,f8,f9};
static int fwant(int n,ul v){ signed char b=v; int l=v; short w=v; long long r; switch(n){ case 0:return b-90>0; case 1:return b-90<0; case 2:return b-0x25<=0; case 3:return b-1>0; case 4:return b+1>=0; case 5:r=(long long)l+0x12345678;return r>0; case 6:return (long long)l-1<=0; case 7:return w-3<0; case 8:return (unsigned)l<77; default:return b-90<-128; } }
static void faults(void){ unsigned char*p=mmap(0,8192,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
 for(int n=0;n<10;n++) for(int i=0;i<600;i++){ ul v=i<256?(ul)i:i&1?rnd():(ul)(long)(int)((rnd()&255)-128); madvise(p,8192,MADV_DONTNEED); int g=FP[n](v,p),w=fwant(n,v); cnt++; if(g!=w&&bad++<12) printf("COND fault %d value %lx: %d want %d\n",n,v,g,w); } }
int main(void){ gt_start(); static const ul v[]={0,1,2,3,31,32,33,89,90,91,0x7e,0x7f,0x80,0x81,0xa6,0xfe,0xff,0x100,0x7ffe,0x7fff,0x8000,0x8001,0xfffe,0xffff,0x10000,0x7ffffffe,0x7fffffff,0x80000000ul,0x80000001ul,0xfffffffeu,0xffffffffu,
#ifdef __x86_64__
 0x100000000ul,0x100000001ul,0x7fffffff80000000ul,0x7ffffffffffffffeul,0x7ffffffffffffffful,0x8000000000000000ul,0x8000000000000001ul,0xffffffff00000000ul,0xffffffff80000000ul,0xfffffffffffffffeul,0xfffffffffffffffful,
#endif
 }; int n=sizeof v/sizeof*v;
 for(int o=0;o<(int)(sizeof F/sizeof*F);o++) for(int s=1;s<=(int)sizeof(long);s*=2) for(int c=0;c<16;c++){ for(int i=0;i<n;i++){ F[o](s,c,v[i],i&1); F[o](s,c,-v[i],~i&1); } for(int i=0;i<100;i++){ ul a=rnd(); if(i&1) a&=(1ul<<(rnd()%BITS))-1; F[o](s,c,a,rnd()&1); } }
 faults();
 printf("COND %s: %ld tests, %d differ\n",bad?"TEST FAILED":"TEST PASS",cnt,bad); if(!is_init) exit(bad!=0); gt_end(bad!=0); }
