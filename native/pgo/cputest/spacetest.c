/* Many programs that all use the same addresses for different memory, and change it all the time: map, unmap, protect,
   move, throw away, copy on write after fork(), large pages.  After each step a program looks at some of its pages: is it the
   right content, may it write, may it run the code there (also code that goes on in the next page, and jumps to the next
   page)?  The programs run in turn, so that Linux switches the address space each time; a second thread of each program
   looks from another CPU.  Usage: spacetest64 [programs] [rounds] */
#define _GNU_SOURCE
#include <signal.h>
#include <setjmp.h>
#include <sched.h>
#include <pthread.h>
#include <sys/wait.h>
#include <sys/prctl.h>
#include "gt.h"
#define BASE   ((uint8_t *)0x7000000000ull)
#define HUGE   ((uint8_t *)0x7100000000ull)
#define PAGES  768
#define HPAGES 2048
#define FPAGES 2048
enum { NONE, FILEP, ANON };
typedef struct { uint8_t kind, prot, priv; uint32_t k, v; } Page;         /* v: the word at 16, if it was written */
static Page M[PAGES]; static uint32_t H[HPAGES]; static uint8_t HP[HPAGES]; static int fd, me, bad, nfail; static __thread sigjmp_buf jb; static __thread volatile int armed; static __thread volatile sig_atomic_t hit;
static uint8_t (*report)[256]; static volatile int *fails;
#define FAIL(...) do { if (__sync_fetch_and_add(fails, 1) < 12) { printf("SPACE FAIL program %d: ", me); printf(__VA_ARGS__); printf("\n"); } bad++; } while (0)
static void onsig(int s, siginfo_t *si, void *c) { if (!armed) { printf("SPACE FAIL program %d: signal %d at %p\n", me, s, si->si_addr); __sync_fetch_and_add(fails, 1); _exit(3); } armed = 0; hit = s; siglongjmp(jb, 1); }
#define TRY(x) ({ hit = 0; if (!sigsetjmp(jb, 1)) { armed = 1; x; armed = 0; } hit; })
static uint64_t pat(uint32_t k) { return k * 0x9E3779B97F4A7C15ull | 1; }
/* a page of the file, or one with code for the number k */
static void content(uint8_t *p, uint32_t k)
{
    memset(p, 0xcc, 4096); p[0] = k; p[1] = 0xc3; *(uint64_t *)(p + 8) = pat(k); *(uint32_t *)(p + 16) = 0;
    p[64] = 0xb8; *(uint32_t *)(p + 65) = k; p[69] = 0xc3;                                     /* mov eax, k; ret */
    p[256] = 0xe9; *(int32_t *)(p + 257) = 4096 + 64 - 261;                                    /* jmp to the same in the next page */
    p[320] = 0xe8; *(int32_t *)(p + 321) = 4096 + 64 - 325; p[325] = 0xff; p[326] = 0xc0; p[327] = 0xc3;  /* call it; inc eax; ret */
    p[4092] = 0xb8; p[4093] = k; p[4094] = k >> 8; p[4095] = 0x77;                             /* mov eax, ... goes on in the next page */
}
static uint32_t call(uint8_t *p) { uint32_t r; asm volatile("call *%1" : "=a"(r) : "r"(p) : "rcx", "rdx", "memory"); return r; }
static void look(int p)
{
    Page *q = &M[p]; uint8_t *a = BASE + p * 4096ull; volatile uint64_t w = 0; volatile uint32_t v = 0; int s;
    int rd = q->kind && (q->prot & 7), wr = q->kind && (q->prot & PROT_WRITE), x = q->kind && (q->prot & PROT_EXEC), h;
    s = TRY({ w = *(volatile uint64_t *)(a + 8); v = *(volatile uint32_t *)(a + 16); });
    if (rd ? s || (q->kind == FILEP ? w != pat(q->k) : w != (q->k ? pat(q->k) : 0)) || v != q->v : !s) FAIL("page %d kind %d prot %d private %d number %u: signal %d, read %llx %x, expected %llx %x", p, q->kind, q->prot, q->priv, q->k, s, (long long)w, v, (long long)(q->k ? pat(q->k) : 0), q->v);
    if (!rd || !s) { s = TRY(*(volatile uint64_t *)(a + 8) = w); if (wr != !s) FAIL("page %d kind %d prot %d private %d: write gives signal %d", p, q->kind, q->prot, q->priv, s); }
    if (q->kind == ANON && !q->k) return;         /* no code there */
    s = TRY(v = call(a + 64)); if (x ? s || v != q->k : !s) FAIL("page %d kind %d prot %d number %u: code gives signal %d, %u", p, q->kind, q->prot, q->k, s, v);
    if (!x || p + 1 == PAGES) return;
    h = M[p + 1].kind && (M[p + 1].prot & PROT_EXEC) && !(M[p + 1].kind == ANON && !M[p + 1].k);
    if (M[p + 1].kind == ANON && !M[p + 1].k) return;
    s = TRY(v = call(a + 4092)); if (h ? s || v != ((q->k & 0xffff) | 0x770000 | (M[p + 1].k & 0xff) << 24) : !s) FAIL("pages %d and next, numbers %u %u, prot %d: code over the end gives signal %d, %x", p, q->k, M[p + 1].k, M[p + 1].prot, s, v);
    s = TRY(v = call(a + 256)); if (h ? s || v != M[p + 1].k : !s) FAIL("page %d, jump to the next, number %u, prot %d: signal %d, %u", p, M[p + 1].k, M[p + 1].prot, s, v);
    s = TRY(v = call(a + 320)); if (h ? s || v != M[p + 1].k + 1 : !s) FAIL("page %d, call of the next, number %u, prot %d: signal %d, %u", p, M[p + 1].k, M[p + 1].prot, s, v);
}
static void hlook(int p)
{
    uint32_t v = 0; int s = TRY(v = *(volatile uint32_t *)(HUGE + p * 4096ull + 128)); if (HP[p] ? s || v != H[p] : !s) FAIL("large page part %d prot %d: signal %d, %x, expected %x", p, HP[p], s, v, H[p]);
    s = TRY(*(volatile uint32_t *)(HUGE + p * 4096ull + 128) = v); if ((HP[p] == 3) != !s) FAIL("large page part %d prot %d: write gives signal %d", p, HP[p], s);
}
static int pick(int n) { return rnd() % n; }
static int lp, lc, lh, lhc;     /* what has just been changed */
static const uint8_t prots[] = { 0, 1, 1, 3, 3, 3, 5, 5, 5, 7, 7 };
static void step(int depth)
{
    int op = pick(13), c = pick(4) ? 1 + pick(6) : pick(3) ? 36 + pick(80) : 200 + pick(300), p = pick(PAGES - c), k, pr = prots[pick(sizeof prots)]; uint8_t *a = BASE + p * 4096ull;
    lp = p; lc = c; lhc = 0; if (c > 30) for (int i = 0; i < 24; i++) look(p + pick(c));        /* so that they are known */
    if (op <= 2) {
        k = 1 + pick(FPAGES - c - 1); int priv = pick(3) == 0;
        if (mmap(a, c * 4096ull, pr, (priv ? MAP_PRIVATE : MAP_SHARED) | MAP_FIXED, fd, k * 4096ull) != a) { FAIL("mmap"); return; }
        for (int i = 0; i < c; i++) M[p + i] = (Page){ FILEP, pr, priv, k + i, 0 };
    } else if (op == 3) {
        munmap(a, c * 4096ull); for (int i = 0; i < c; i++) M[p + i] = (Page){ 0 };
    } else if (op <= 6) {
        for (int i = 0; i < c;) { int n = 0; while (i + n < c && M[p + i + n].kind) n++; if (n) { if (mprotect(a + i * 4096ull, n * 4096ull, pr)) FAIL("mprotect"); for (int j = 0; j < n; j++) M[p + i + j].prot = pr; } i += n + 1; }
    } else if (op == 7) {
        mmap(a, c * 4096ull, 7, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
        for (int i = 0; i < c; i++) { M[p + i] = (Page){ ANON, 7, 1, 0, 0 }; if (pick(3)) { k = 1 + pick(1 << 24); content(a + i * 4096ull, k); M[p + i].k = k; } }
    } else if (op == 8) {
        for (int i = 0; i < c; i++) { Page *q = &M[p + i]; if (!q->kind) continue; madvise(a + i * 4096ull, 4096, MADV_DONTNEED); if (q->kind == ANON) q->k = q->v = 0; else if (q->priv) q->v = 0; }
    } else if (op == 9) {
        for (int i = 0; i < c && i < 40; i++) { Page *q = &M[p + i]; if (q->priv && (q->prot & PROT_WRITE)) *(volatile uint32_t *)(a + i * 4096ull + 16) = q->v = rnd() | 1; }
    } else if (op == 10) {
        int t = pick(PAGES - c); if (c > 60 || abs(t - p) < c) return; for (int i = 0; i < c; i++) if (!M[p + i].kind || M[p + i].kind != M[p].kind || M[p + i].priv != M[p].priv || M[p + i].prot != M[p].prot || (M[p].kind == FILEP && M[p + i].k != M[p].k + i)) { c = i; break; }
        if (c < 1) return; if (mremap(a, c * 4096ull, c * 4096ull, MREMAP_MAYMOVE | MREMAP_FIXED, BASE + t * 4096ull) == MAP_FAILED) return;       /* it can be several areas for Linux */
        memmove(&M[t], &M[p], 0); for (int i = 0; i < c; i++) { M[t + i] = M[p + i]; M[p + i] = (Page){ 0 }; }
    } else if (op == 11) {
        int hp = pick(HPAGES - 600), hc = pick(2) ? 1 + pick(8) : 1 + pick(599), what = pick(4); uint8_t *ha = HUGE + hp * 4096ull;
        lc = 0; lh = hp; lhc = hc; for (int i = 0; i < 24; i++) hlook(hp + pick(hc));
        if (what == 0) { pr = pick(3) ? 3 : 1; mprotect(ha, hc * 4096ull, pr); for (int i = 0; i < hc; i++) HP[hp + i] = pr; }
        else if (what == 1) { madvise(ha, hc * 4096ull, MADV_DONTNEED); for (int i = 0; i < hc; i++) H[hp + i] = 0; }
        else for (int i = 0; i < hc; i++) if (HP[hp + i] == 3) *(volatile uint32_t *)(ha + i * 4096ull + 128) = H[hp + i] = rnd();
    } else if (depth == 0) {
        pid_t kid = fork(); int st;
        if (kid == 0) { rs ^= 0x123456789abcdefull; for (int i = 0; i < 3; i++) { for (int j = 0; j < 12; j++) look(pick(PAGES)); hlook(pick(HPAGES)); step(1); } _exit(0); }
        for (int j = 0; j < 12; j++) { Page *q = &M[k = pick(PAGES)]; if (q->priv && (q->prot & PROT_WRITE)) *(volatile uint32_t *)(BASE + k * 4096ull + 16) = q->v = rnd() | 1; look(k); }
        waitpid(kid, &st, 0); if (st) FAIL("a copy of the program ended with %x", st);
    }
}
/* the thread that looks from another CPU */
static volatile int ask, quit;
static void *helper(void *x)
{
    uint8_t *st = malloc(65536); stack_t ss = { .ss_sp = st, .ss_size = 65536 }; sigaltstack(&ss, 0); uint64_t r = me * 7919 + 1;
    for (;;) { int n = 0; while (!ask) if (++n > 300) sched_yield(); if (quit) return 0; for (int i = 0; i < 6; i++) { r = r * 6364136223846793005ull + 1442695040888963407ull; look((r >> 33) % PAGES); hlook((r >> 40) % HPAGES); } ask = 0; }
}
int main(int c, char **v)
{
    int n = c > 1 ? atoi(v[1]) : 21, rounds = c > 2 ? atoi(v[2]) : 160, tokens = sysconf(_SC_NPROCESSORS_ONLN), pp[64][2]; double t0 = now(); uint8_t *f; struct sigaction sa = { .sa_sigaction = onsig, .sa_flags = SA_SIGINFO | SA_ONSTACK | SA_NODEFER };
    gt_start(); if (is_init) { n = getenv("n") ? atoi(getenv("n")) : 21; rounds = getenv("rounds") ? atoi(getenv("rounds")) : 160; }
    if (n > 64) n = 64; fails = mmap(0, 4096, 3, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    fd = memfd_create("f", 0); ftruncate(fd, FPAGES * 4096ull); f = mmap(0, FPAGES * 4096ull, 3, MAP_SHARED, fd, 0); for (int i = 0; i < FPAGES; i++) content(f + i * 4096ull, i); munmap(f, FPAGES * 4096ull);
    for (int i = 0; i < n; i++) pipe(pp[i]);
    static pid_t kids[64]; for (me = 0; me < n; me++) if (!(kids[me] = fork())) {
        static uint8_t alt[65536]; stack_t ss = { .ss_sp = alt, .ss_size = 65536 }; pthread_t th; char b;
        prctl(PR_SET_PDEATHSIG, SIGKILL); sigaltstack(&ss, 0); sigaction(SIGSEGV, &sa, 0); sigaction(SIGBUS, &sa, 0); sigaction(SIGILL, &sa, 0); sigaction(SIGTRAP, &sa, 0); rs = 88172645463325252ull * (me + 1) ^ me; for (int i = 0; i < 9; i++) rnd();
        mmap(HUGE, HPAGES * 4096ull, 3, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED | MAP_NORESERVE, -1, 0); madvise(HUGE, HPAGES * 4096ull, MADV_HUGEPAGE); memset(HP, 3, sizeof HP);
        pthread_create(&th, 0, helper, 0);
        for (int r = 0; r < rounds; r++) {
            if (read(pp[me][0], &b, 1) != 1) _exit(4);
            for (int i = 0; i < 2; i++) { step(0); for (int j = 0; j < 32 && lc; j++) look(lp + pick(lc)); for (int j = 0; j < 32 && lhc; j++) hlook(lh + pick(lhc)); for (int j = 0; j < 5; j++) look(pick(PAGES)); hlook(pick(HPAGES)); }
            if (r % 4 == 0) { ask = 1; for (int q = 0; ask;) if (++q > 300) sched_yield(); }
            if (r % 40 == 39) for (int j = 0; j < PAGES; j++) look(j);
            write(pp[(me + 1) % n][1], &b, 1);
        }
        quit = 1; ask = 1; pthread_join(th, 0); _exit(bad != 0);
    }
    for (int i = 0; i < tokens; i++) write(pp[i * n / tokens % n][1], "x", 1);
    int st, r = 0; for (int i = 0; i < n; i++) { if (wait(&st) < 0) break; r |= st != 0; if (st) { __sync_fetch_and_add(fails, 1); printf("SPACE FAIL a program ended with %x\n", st); for (int j = 0; j < n; j++) kill(kids[j], SIGKILL); } }
    r |= *fails != 0; printf("SPACE TEST %s (%d programs, %d CPUs, %d failures, %.1f s)\n", r ? "FAILED" : "PASS", n, tokens, *fails, now() - t0); if (is_init) gt_end(r); return r;
}
