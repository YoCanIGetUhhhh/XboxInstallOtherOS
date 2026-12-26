// Tests of accesses relative to the stack pointer while the page changes: own code on the stack, code run by another CPU,
// fork, mprotect, madvise, several stacks. gcc -O2 -static -pthread stk.c -o stk64
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
#include <pthread.h>
#include <signal.h>
#include <setjmp.h>
#include <unistd.h>
#include <sched.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <sys/reboot.h>
#include <sys/mount.h>
static int bad;
#define CHECK(c,...) do { if (!(c)) { if (bad++ < 20) { printf("STK FAIL: "); printf(__VA_ARGS__); printf("\n"); } } } while (0)
/* store v at sp+d with a store relative to RSP, sp becomes the stack for a moment */
static inline void st(void *sp, uint64_t v) { asm volatile("mov %%rsp,%%rbx; mov %0,%%rsp; mov %1,0x40(%%rsp); mov %%rbx,%%rsp"::"r"((char *)sp - 0x40),"r"(v):"rbx","memory"); }
static inline uint64_t ld(void *sp) { uint64_t v; asm volatile("mov %%rsp,%%rbx; mov %1,%%rsp; mov 0x40(%%rsp),%0; mov %%rbx,%%rsp":"=r"(v):"r"((char *)sp - 0x40):"rbx","memory"); return v; }
static inline void push2(void *sp, uint64_t a, uint64_t b) { asm volatile("mov %%rsp,%%rbx; mov %0,%%rsp; push %1; push %2; mov %%rbx,%%rsp"::"r"(sp),"r"(a),"r"(b):"rbx","memory"); }
static inline uint32_t callit(void *code, void *sp) { uint32_t r; asm volatile("mov %%rsp,%%rbx; mov %1,%%rsp; call *%2; mov %%rbx,%%rsp":"=a"(r):"r"(sp),"r"(code):"rbx","rcx","rdx","memory"); return r; }
#define CODE(v) (0xc3000000b8ull | ((uint64_t)(uint32_t)(v) << 8) | 0xc30000000000ull) /* mov eax,v ; ret */
static uint64_t code_of(uint32_t v) { return 0xb8ull | (uint64_t)v << 8 | 0xc3ull << 40; }
static char *S;           /* 64 KB, read, write, execute */
static volatile int turn, stop; static volatile uint32_t want; static char *volatile where;
static void *runner(void *p) { char *own = (char *)p; int n = 0;
    while (!stop) { while (turn != 1) { if (stop) return 0; if (!(++n & 1023)) sched_yield(); asm volatile("pause"); }
        asm volatile("xor %%eax,%%eax; cpuid":::"rax","rbx","rcx","rdx");
        uint32_t r = callit(where, own); CHECK(r == want, "other CPU ran old code: %u, expected %u", r, want); turn = 0; }
    return 0; }
static sigjmp_buf jb; static volatile int faults;
static void segv(int s) { (void)s; faults++; siglongjmp(jb, 1); }
int main(void)
{
    if (getpid() == 1) { mount("proc", "/proc", "proc", 0, 0); mount("sys", "/sys", "sysfs", 0, 0); }
    setvbuf(stdout, 0, _IOLBF, 0); int cpus = sysconf(_SC_NPROCESSORS_ONLN); unsigned rnd = 1;
    S = mmap(0, 1 << 16, 7, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0); memset(S, 0, 1 << 16);
    /* own code on the stack */
    for (uint32_t i = 0; i < 60000; i++) {
        rnd = rnd * 1103515245 + 12345; char *c = S + 0x4000 + (rnd >> 8) % 0x5ff0; char *sp = S + 0x4000 + ((rnd >> 20) % 5) * 0x1000 + 0xf00;
        if (sp > c - 64 && sp < c + 80) sp = c + 256;
        if (i & 1) st(c, code_of(i)); else { push2(c + 8, code_of(i), 0x1111); }
        uint32_t r = callit(c, (char *)((uintptr_t)sp & ~15ul)); CHECK(r == i, "own code: %u, expected %u (at %p)", r, i, c);
        if (bad > 20) break;
    }
    printf("STK own code done, %d bad\n", bad);
    if (cpus > 1) { pthread_t t; pthread_create(&t, 0, runner, S + 0xe000);
        for (uint32_t i = 0; i < 30000; i++) { rnd = rnd * 1103515245 + 12345; char *c = S + 0x4000 + (rnd >> 8) % 0x2ff0;
            uint64_t x = 0; for (int k = 0; k < (int)(rnd & 7); k++) x += ld(S + 0x4000 + ((rnd >> k) % 0x2f00)), st(S + 0x7000 + k * 8, x);
            st(c, code_of(i ^ 0x5a5a)); want = i ^ 0x5a5a; where = c; __sync_synchronize(); turn = 1; while (turn != 0) asm volatile("pause"); }
        stop = 1; pthread_join(t, 0); printf("STK other CPU done, %d bad\n", bad); }
    /* fork: the pages become read-only and shared */
    for (int i = 0; i < 300; i++) { volatile uint64_t *m = (void *)(S + 0x9000 + (i % 7) * 0x400); st((void *)m, i); int p[2]; pipe(p);
        pid_t c = fork(); st((void *)m, c ? 1000000 + i : 2000000 + i); /* both write at once */
        if (!c) { char b; read(p[0], &b, 1); uint64_t v = ld((void *)m); _exit(v == (uint64_t)(2000000 + i) ? 0 : 1); }
        CHECK(ld((void *)m) == (uint64_t)(1000000 + i), "after fork the parent sees %lu", ld((void *)m)); write(p[1], "x", 1); int s; waitpid(c, &s, 0); CHECK(s == 0, "after fork the child sees another value"); close(p[0]); close(p[1]); }
    printf("STK fork done, %d bad\n", bad);
    /* read-only pages */
    static char alt[65536]; stack_t ss = { .ss_sp = alt, .ss_size = sizeof alt }; sigaltstack(&ss, 0); struct sigaction sa = { .sa_handler = segv, .sa_flags = SA_ONSTACK | SA_NODEFER }; sigaction(SIGSEGV, &sa, 0);
    for (int i = 0; i < 3000; i++) { char *c = S + 0xa000 + (i * 8) % 0xff0; st(c, i); mprotect(S + 0xa000, 4096, PROT_READ); int f = faults;
        CHECK(ld(c) == (uint64_t)i, "read-only page: read"); if (!sigsetjmp(jb, 1)) { st(c, 12345); CHECK(0, "wrote to a read-only page"); } CHECK(faults == f + 1, "no fault"); mprotect(S + 0xa000, 4096, PROT_READ | PROT_WRITE | PROT_EXEC); CHECK(ld(c) == (uint64_t)i, "value changed"); }
    printf("STK protect done, %d bad\n", bad);
    for (int i = 0; i < 3000; i++) { char *c = S + 0xb000 + (i * 8) % 0xff0; st(c, i + 1); CHECK(ld(c) == (uint64_t)(i + 1), "madvise: read"); madvise(S + 0xb000, 4096, MADV_DONTNEED); CHECK(ld(c) == 0, "old page after madvise"); }
    /* pages next to each other: accesses over the boundary */
    for (int i = 0; i < 20000; i++) { char *c = S + 0x5000 - 8 + i % 16; st(c, 0x0102030405060708ull * (i % 13)); uint64_t v; memcpy(&v, c, 8); CHECK(v == 0x0102030405060708ull * (i % 13) && ld(c) == v, "boundary"); }
    printf("STK madvise and boundary done, %d bad\n", bad);
    printf("STK TEST %s (%d CPUs)\n", bad ? "FAILED" : "PASS", cpus); fflush(stdout); sync(); if (getpid() == 1) reboot(RB_POWER_OFF); return bad != 0;
}
