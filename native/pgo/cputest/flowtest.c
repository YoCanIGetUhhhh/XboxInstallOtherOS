/* flow: calls, returns and jumps between pages while the pages are remapped or changed, on several CPUs */
#include "gt.h"
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <setjmp.h>
#include <signal.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#define PG 4096
typedef unsigned char u8;
static int fd, bad, ncpu;
#define FAIL(...) do{ if(__atomic_fetch_add(&bad,1,__ATOMIC_RELAXED)<20){ printf("FLOW " __VA_ARGS__); printf("\n"); } }while(0)
#ifdef __x86_64__
#define SPSAVE "mov %%rsp,%%rbx\n and $-16,%%rsp\n sub $8,%%rsp\n call *%1\n mov %%rbx,%%rsp\n"
#define CLOB "rbx","rcx","rdx","rdi","r8","r9","r10","r11","cc","memory"
#else
#define SPSAVE "mov %%esp,%%ebx\n and $-16,%%esp\n call *%1\n mov %%ebx,%%esp\n"
#define CLOB "ebx","ecx","edx","cc","memory"
#endif
static __attribute__((noinline)) int callA(void*a,void*g){ int r; asm volatile(SPSAVE:"=a"(r),"+D"(a),"+S"(g)::
#ifdef __x86_64__
 "rbx","rcx","rdx","r8","r9","r10","r11","cc","memory"
#else
 "ebx","ecx","edx","cc","memory"
#endif
 ); return r; }
static u8*p32(u8*p,uint32_t v){ memcpy(p,&v,4); return p+4; }
static u8*mov(u8*p,uint32_t v){ *p++=0xb8; return p32(p,v); }
/* rel32 for code that will run at 'at' */
static u8*rel(u8*p,int op,u8*at,u8*to){ if(op>=0x0f80){ *p++=0x0f; at++; } *p++=op; at++; return p32(p,(uint32_t)(to-(at+4))); }
static void remap(void*a,int page){ if(mmap(a,PG,PROT_READ|PROT_WRITE|PROT_EXEC,MAP_SHARED|MAP_FIXED,fd,(off_t)page*PG)==MAP_FAILED){ perror("mmap"); gt_end(1);} }
static void put(int page,int ofs,const void*d,int n){ if(pwrite(fd,d,n,(off_t)page*PG+ofs)!=n){ perror("pwrite"); gt_end(1);} }
static u8*area(int n){ u8*p=mmap(0,(n)*PG,PROT_READ|PROT_WRITE|PROT_EXEC,MAP_PRIVATE|MAP_ANONYMOUS,-1,0); if(p==MAP_FAILED){perror("area");gt_end(1);} return p; }

/* 1: the page of the caller is replaced while its call is running */
static u8*t1_a; static int t1_next;
static void t1_g(void){ if(t1_next>=0) remap(t1_a,t1_next); }
static void t1(void){ t1_a=area(1); for(int ofs=0;ofs<4096-16;ofs+=1361){ for(int v=0;v<4;v++){ u8 b[16],*p=b; *p++=0xff;*p++=0xd6; p=mov(p,1000+v); *p++=0xc3; put(10+v,ofs,b,p-b);} 
  int cur=0; remap(t1_a,10); for(int i=0;i<3000;i++){ int nx=(rnd()%5)?-1:(int)(rnd()%4); t1_next=nx<0?-1:10+nx; int r=callA(t1_a+ofs,t1_g); if(nx>=0) cur=nx; if(r!=1000+cur) FAIL("1: caller remapped, step %d got %d want %d",i,r,1000+cur); } } }

/* 2: a jump, conditional jump, call or plain execution into a page that is replaced */
static void t2(void){ u8*a=area(4), *b=a+PG;
  for(int kind=0;kind<5;kind++) for(int back=0;back<2;back++){ if(kind==4&&back) continue; u8*src=back?a+2*PG:a, *dst=b; int so=kind==4?PG-3:64;
    for(int v=0;v<4;v++){ u8 c[16],*p=c; p=mov(p,2000+v); *p++=0xc3; put(20+v,0,c,p-c); put(20+v,128,c,p-c);} 
    u8 c[32],*p=c; u8*at=src+so; int to=128;
    switch(kind){ case 0: p=rel(p,0xe9,at,dst+to); break; case 1: *p++=0x39;*p++=0xc0; p=rel(p,0x0f84,at+2,dst+to); p=mov(p,1); *p++=0xc3; break; case 2: p=rel(p,0xe8,at,dst+to); *p++=0x83;*p++=0xc0;*p++=7; *p++=0xc3; break;
      case 3: *p++=0x39;*p++=0xc0; p=rel(p,0x0f85,at+2,dst+to); p=rel(p,0xe9,at+8,dst+to); break; case 4: *p++=0x90;*p++=0x90;*p++=0x90; break; }
    memcpy(at,c,p-c); int cur=0; remap(dst,20);
    for(int i=0;i<4000;i++){ if(rnd()%6==0){ cur=rnd()%4; remap(dst,20+cur);} int r=callA(at,0), w=2000+cur+(kind==2?7:0); if(r!=w) FAIL("2: kind %d back %d step %d got %d want %d",kind,back,i,r,w); } } }

/* 3: the same address with different contents in several processes */
static void t3n(int n){ u8*a=area(2); u8 c[16],*p; p=rel(c,0xe8,a+32,a+PG+64); *p++=0xc3; memcpy(a+32,c,p-c); p=mov(c,3000); *p++=0xc3; memcpy(a+PG+64,c,p-c);
  for(int i=0;i<50;i++) callA(a+32,0);
  pid_t k[8]; for(int j=0;j<n;j++){ k[j]=fork(); if(!k[j]){ int b0=0; u8 d[8]; p32(d,3001+j); memcpy(a+PG+65,d,4); for(int i=0;i<30000;i++){ int r=callA(a+32,0); if(r!=3001+j) b0++; if(i%50==0) sched_yield(); if(i%500==250){ p32(d,3001+j); memcpy(a+PG+65,d,4); sched_yield(); } } _exit(b0?1:0);} }
  for(int i=0;i<30000;i++){ int r=callA(a+32,0); if(r!=3000){ FAIL("3: parent got %d",r); break;} if(i%50==0) sched_yield(); if(i%500==100){ u8 d[8]; p32(d,3000); memcpy(a+PG+65,d,4); sched_yield(); } }
  for(int j=0;j<n;j++){ int st; waitpid(k[j],&st,0); if(st) FAIL("3: child %d status %x",j,st);} }

/* the same, but the page of the caller, and the other processes run during the call */
static void t3_g(void){ sched_yield(); }
static void t3c(int n){ u8*a=area(1); u8 c[16],*p=c; *p++=0xff;*p++=0xd6; p=mov(p,3100); *p++=0xc3; memcpy(a+200,c,p-c); callA(a+200,t3_g);
  pid_t k[8]; for(int j=0;j<=n;j++){ if(j<n) k[j]=fork(); if(j==n||!k[j]){ int b0=0; p32(a+203,3100+j); for(int i=0;i<4000;i++){ int r=callA(a+200,t3_g); if(r!=3100+j) b0++; } if(j<n) _exit(b0?1:0); if(b0) FAIL("3: parent, caller page, %d wrong",b0); } }
  for(int j=0;j<n;j++){ int st; waitpid(k[j],&st,0); if(st) FAIL("3: child %d, caller page, status %x",j,st);} }
static void t3(void){ t3n(1); t3n(2); t3n(6); t3c(1); t3c(2); t3c(6); }

/* 4: code is changed in place: the callee, and the caller behind its call */
static u8*t4_a; static int t4_v;
static void t4_g(void){ if(t4_v){ if(t4_v&1){ t4_a[PG-20]=0xff; t4_a[PG-19]=0xd6; } p32(t4_a+PG-20+3,(uint32_t)t4_v);} }
static void t4(void){ u8*a=t4_a=area(3); u8 c[32],*p; p=rel(c,0xe8,a+16,a+2*PG+16); *p++=0xc3; memcpy(a+16,c,p-c); p=mov(c,1); *p++=0xc3; memcpy(a+2*PG+16,c,p-c);
  p=c; *p++=0xff;*p++=0xd6; p=mov(p,1); *p++=0xc3; memcpy(a+PG-20,c,p-c); int cur=1;
  for(int i=1;i<4000;i++){ if(i%3==0) p32(a+2*PG+17,(uint32_t)i); int r=callA(a+16,0), w=i/3*3; if(w==0) w=1; if(r!=w) FAIL("4: callee step %d got %d want %d",i,r,w);
    t4_v=i%4==0?i+100+(i%8==0):0; r=callA(a+PG-20,t4_g); if(t4_v) cur=t4_v; if(r!=cur) FAIL("4: caller step %d got %d want %d",i,r,cur); } }

/* 5: deep recursion */
static __attribute__((noinline)) long rec(int n){ if(n==0) return 0; long r=rec(n-1); asm volatile(""::"r"(&r):"memory"); return r+n; }
static __attribute__((noinline)) int ack(int m,int n){ return m==0?n+1:n==0?ack(m-1,1):ack(m-1,ack(m,n-1)); }
static __attribute__((noinline)) int fib(int n){ return n<2?n:fib(n-1)+fib(n-2); }
static void t5(void){ for(int d=1;d<3000;d=d*5/4+1) for(int k=0;k<20;k++){ long r=rec(d); if(r!=(long)d*(d+1)/2) FAIL("5: depth %d got %ld",d,r); } for(int k=0;k<3;k++){ if(ack(2,60)!=123) FAIL("5: ack"); if(fib(22)!=17711) FAIL("5: fib"); } }

/* 6: returns to another place, calls without a return */
static void t6(void){ for(int i=0;i<5000;i++){ int r;
#ifdef __x86_64__
#define SP "rsp"
#define AX "rax"
#define PT "8"
#else
#define SP "esp"
#define AX "eax"
#define PT "4"
#endif
  asm volatile("sub $256,%%" SP "\n call 3f\n mov $1,%0\n jmp 4f\n .p2align 4\n 3: mov $5f,%%" AX "\n mov %%" AX ",(%%" SP ")\n ret\n .p2align 4\n 5: mov $2,%0\n 4: add $256,%%" SP "\n":"=&r"(r)::"eax","cc","memory"); if(r!=2) FAIL("6: changed return address, got %d",r);
  asm volatile("sub $256,%%" SP "\n xor %0,%0\n call 1f\n1: add $" PT ",%%" SP "\n inc %0\n call 2f\n2: add $" PT ",%%" SP "\n inc %0\n call 3f\n jmp 4f\n .p2align 4\n3: inc %0\n ret\n4: add $256,%%" SP "\n":"=&r"(r)::"cc","memory"); if(r!=3) FAIL("6: call without return, got %d",r);
  asm volatile("sub $256,%%" SP "\n mov $6f,%%" AX "\n call 5f\n7: pause\n jmp 7b\n .p2align 4\n5: mov %%" AX ",(%%" SP ")\n ret\n .p2align 4\n6: mov $9,%0\n add $256,%%" SP "\n":"=&r"(r)::"eax","cc","memory"); if(r!=9) FAIL("6: retpoline, got %d",r); } }

/* 7: several stacks */
#define NCO 5
static void*co_sp[NCO+1]; static int co_cur, co_log, co_steps;
void co_switch(void**from,void*to);
#ifdef __x86_64__
asm(".text\n.globl co_switch\nco_switch: push %rbx\n push %rbp\n push %r12\n push %r13\n push %r14\n push %r15\n mov %rsp,(%rdi)\n mov %rsi,%rsp\n pop %r15\n pop %r14\n pop %r13\n pop %r12\n pop %rbp\n pop %rbx\n ret\n");
#define NSAVE 6
#else
asm(".text\n.globl co_switch\nco_switch: mov 4(%esp),%eax\n mov 8(%esp),%edx\n push %ebx\n push %ebp\n push %esi\n push %edi\n mov %esp,(%eax)\n mov %edx,%esp\n pop %edi\n pop %esi\n pop %ebp\n pop %ebx\n ret\n");
#define NSAVE 4
#endif
static void co_next(void){ int c=co_cur, n=co_steps-->0?(int)(rnd()%NCO):NCO; if(n==c) return; co_cur=n; co_switch(&co_sp[c],co_sp[n]); }
static __attribute__((noinline)) int co_deep(int d,int id){ if(d==0){ co_next(); if(co_cur!=id) FAIL("7: runs as %d not %d",co_cur,id); return id; } int r=co_deep(d-1,id); asm volatile(""::"r"(&r):"memory"); if(d%3==0) co_next(); return r+1; }
static void co_main(void){ int id=co_cur; for(;;){ int d=rnd()%40; int r=co_deep(d,id); if(r!=id+d) FAIL("7: result %d want %d",r,id+d); co_log++; } }
static void t7(void){ static u8 st[NCO][65536] __attribute__((aligned(64))); for(int i=0;i<NCO;i++){ void**s=(void**)(st[i]+65536-64); *--s=0; *--s=(void*)co_main; for(int k=0;k<NSAVE;k++) *--s=0; co_sp[i]=s; } co_steps=200000; co_cur=0; co_switch(&co_sp[NCO],co_sp[0]); if(co_log<1000) FAIL("7: only %d rounds",co_log); }

/* 8: longjmp out of deep calls, also from a signal handler */
static sigjmp_buf jb; static __attribute__((noinline)) int dive(int n){ if(n==0){ if(rnd()&1) siglongjmp(jb,1); raise(SIGUSR1); } int r=dive(n-1); asm volatile(""::"r"(&r):"memory"); return r+1; }
static void onsig(int s){ siglongjmp(jb,2); }
static void t8(void){ signal(SIGUSR1,onsig); for(int i=0;i<4000;i++){ int r=sigsetjmp(jb,1); if(r==0){ dive(rnd()%60); FAIL("8: came back"); } if(rec(20)!=210) FAIL("8: after longjmp"); } }

/* 9: another thread replaces a page; once that is finished nobody may see the old one */
static u8*t9_a; static volatile int t9_ver, t9_stop; static long t9_n;
static void*t9_run(void*x){ long n=0; while(!t9_stop){ int v0=__atomic_load_n(&t9_ver,__ATOMIC_ACQUIRE); int r=callA(t9_a+16,0); int v1=__atomic_load_n(&t9_ver,__ATOMIC_ACQUIRE); if(r<v0||r>v1+1) FAIL("9: got %d between %d and %d",r,v0,v1); if(r==v1&&v0==v1) n++; } __atomic_fetch_add(&t9_n,n,__ATOMIC_RELAXED); return 0; }
static void t9(void){ u8*a=t9_a=area(2); u8 c[16],*p; p=rel(c,0xe8,a+16,a+PG+16); *p++=0xc3; memcpy(a+16,c,p-c); p=mov(c,1); *p++=0xc3; put(40,16,c,p-c); remap(a+PG,40); t9_ver=1; pthread_t t[4]; int n=ncpu>1?3:1; for(int i=0;i<n;i++) pthread_create(&t[i],0,t9_run,0);
  double t0=now(); for(int v=2;now()-t0<3;v++){ int pg=40+v%3; p=mov(c,v); *p++=0xc3; put(pg,16,c,p-c); remap(a+PG,pg); __atomic_store_n(&t9_ver,v,__ATOMIC_RELEASE); for(int k=0;k<(int)(rnd()%2000);k++) asm volatile("pause"); if(v%16==0) usleep(100); }
  t9_stop=1; for(int i=0;i<n;i++) pthread_join(t[i],0); if(t9_n<100) FAIL("9: only %ld good runs",t9_n); }

/* 10: calls and jumps at the end of a page, also across it */
static void t10(void){ u8*a=area(3); for(int ofs=PG-24;ofs<PG+4;ofs++) for(int k=0;k<3;k++){ memset(a,0x90,2*PG); u8 c[32],*p=c,*at=a+ofs; if(k==0) p=rel(p,0xe8,at,a+2*PG+32); else if(k==1){ *p++=0xff;*p++=0xd6; } else { p=rel(p,0xe8,at,at+16); } *p++=0x83;*p++=0xc0;*p++=1; *p++=0xc3; memcpy(at,c,p-c); p=mov(c,500+ofs); *p++=0xc3; memcpy(a+2*PG+32,c,p-c); if(k==2) memcpy(at+16,c,p-c);
  for(int i=0;i<40;i++){ int r=callA(at,a+2*PG+32); if(r!=501+ofs) FAIL("10: ofs %d kind %d got %d want %d",ofs,k,r,501+ofs); } } }

/* 11: one page of code at two addresses, each time with other pages next to it: direct jumps, calls and an instruction that goes on in the next page */
static void t11(void){ u8 c[32],*p; u8*m[2]; for(int i=0;i<2;i++) m[i]=area(3); u8*z=(u8*)0;
  p=rel(c,0xe8,z+PG+16,z+2*PG+16); *p++=0x83;*p++=0xc0;*p++=1; *p++=0xc3; put(50,16,c,p-c);            /* call next, +1 */
  p=rel(c,0xe9,z+PG+64,z+2*PG+16); put(50,64,c,p-c);                                                  /* jump next */
  p=rel(c,0xe8,z+PG+128,z+16); *p++=0x83;*p++=0xc0;*p++=2; *p++=0xc3; put(50,128,c,p-c);               /* call previous, +2 */
  c[0]=0x90; c[1]=0xb8; put(50,PG-2,c,2);                                                             /* mov eax,imm with the number in the next page */
  p=c; *p++=0x85;*p++=0xc9; p=rel(p,0x0f85,z+PG+202,z+2*PG+16); p=rel(p,0xe9,z+PG+208,z+16); put(50,200,c,p-c); /* conditional jump next, or previous */
  for(int k=0;k<4;k++){ int pg=51+k; p32(c,7000+k); c[4]=0xc3; put(pg,0,c,5); p=mov(c,5000+100*k); *p++=0xc3; put(pg,16,c,p-c); }
  for(int i=0;i<2;i++){ remap(m[i],51+2*i); remap(m[i]+PG,50); remap(m[i]+2*PG,52+2*i); }
  for(int n=0;n<4000;n++){ int i=n<40?n&1:rnd()&1, prev=5000+200*i, next=5100+200*i, r; u8*b=m[i]+PG;
    if((r=callA(b+16,0))!=next+1) FAIL("11: call next %d: %d",i,r); if((r=callA(b+64,0))!=next) FAIL("11: jump next %d: %d",i,r); if((r=callA(b+128,0))!=prev+2) FAIL("11: call previous %d: %d",i,r);
    if((r=callA(b+PG-2,0))!=7001+2*i) FAIL("11: two pages %d: %d",i,r); r=callA(b+200,0); if(r!=next&&r!=prev) FAIL("11: conditional %d: %d",i,r); } }

int main(int ac,char**av){ gt_start(); ncpu=sysconf(_SC_NPROCESSORS_ONLN); fd=syscall(SYS_memfd_create,"code",0); if(fd<0||ftruncate(fd,64*PG)){ perror("memfd"); gt_end(1);} 
 void(*t[])(void)={t1,t2,t3,t4,t5,t6,t7,t8,t9,t10,t11}; int only=ac>1?atoi(av[1]):0; for(int i=0;i<11;i++) if(!only||only==i+1){ double t0=now(); int b0=bad; t[i](); printf("flow %d: %s %.2f s\n",i+1,bad==b0?"ok":"FAILED",now()-t0);} 
 printf("FLOW %s (%d CPUs)\n",bad?"TEST FAILED":"TEST PASS",ncpu); if(!is_init) exit(bad!=0); gt_end(bad!=0); }
