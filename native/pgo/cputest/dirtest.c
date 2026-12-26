/*
 * Random programs of the instructions that tcg/direct.c.inc translates (and some others between them): addresses that
 * share a check, the stack, calls, flags that are needed later, R8 to R15, parts of registers, page faults in the
 * middle.  "gen" on a real x86-64 CPU writes the expected results (one hash for each program) to dir.ref; in the guest
 * the results are compared.  "trace K" (or the kernel argument dtrace=K) prints the state after each step of program K.
 * Built with: gcc -O2 -static -s -w -o dirtest dirtest.c
 */
#define _GNU_SOURCE
#include <signal.h>
#include <setjmp.h>
#include <ucontext.h>
#include "gt.h"

#define M32 (sizeof(void *) == 4)
#define NR  (M32 ? 8 : 16)      /* registers */
#define WS  ((int)sizeof(void *))
typedef struct { uint64_t g[16], fl, rsp0; uint8_t x[16][16]; uint64_t sig, rip; } St;
#define CODE  0x10000000ul
#define DATA  0x20000000ul
#define STK   0x28000000ul
#define STATE 0x30000000ul
#define BADA  0x40000000ul
#define PAGES 4
#define SZ    (PAGES * 4096)
static St *const S = (St *)STATE;
static uint8_t *cp, *code0;
static int known[16]; static uint64_t val[16];
static int undef;               /* flags that have no defined value now */
static int depth, inner, fault_ok;
static int first_after_jump;
enum { CF = 1, PF = 4, AF = 16, ZF = 64, SF = 128, OF = 0x800, ALLF = 0x8d5 };

static void e8(int v) { *cp++ = v; }
static void e16(int v) { memcpy(cp, &v, 2); cp += 2; }
static void e32(uint32_t v) { memcpy(cp, &v, 4); cp += 4; }
static void e64(uint64_t v) { memcpy(cp, &v, 8); cp += 8; }
static int pick(int n) { return rnd() % n; }
/* The prefix for 64 bit operations with register @r in the lower part of ModRM */
static void rexw(int r) { if (!M32) e8(0x48 | (r & 8 ? 1 : 0)); }

/* An operand: register, or memory with a known address */
typedef struct { int mem, r, base, idx, sc, rip, seg; int32_t disp; } Opd;
static void rexop(int pre, int w, int reg, Opd *o, int bytereg, int byterm, int two, int op)
{
    int rex = (w ? 8 : 0) | (reg & 8 ? 4 : 0);
    if (o->seg) e8(o->seg);
    if (pre == 0x66 || pre == 0xf2 || pre == 0xf3) e8(pre);
    if (o->mem) { if (o->base >= 0 && o->base & 8) rex |= 1; if (o->idx >= 0 && o->idx & 8) rex |= 2; }
    else rex |= o->r & 8 ? 1 : 0;
    if ((bytereg && reg >= 4 && reg < 16) || (byterm && !o->mem && o->r >= 4 && o->r < 16)) rex |= 0x40;
    if (rex && !M32) e8(0x40 | rex);
    if (two) e8(0x0f);
    e8(op);
}
/* @tail: bytes behind the operand (for RIP) */
static void modrm(int reg, Opd *o, int tail)
{
    reg &= 7;
    if (!o->mem) { e8(0xc0 | reg << 3 | (o->r & 7)); return; }
    if (M32 && o->base < 0 && o->idx < 0) { e8(reg << 3 | 5); e32(o->disp); return; }
    if (o->rip) { e8(reg << 3 | 5); e32(o->disp - (int32_t)((uint64_t)(uintptr_t)cp + 4 + tail)); return; }
    if (o->base < 0 && o->idx < 0) { e8(reg << 3 | 4); e8(0x25); e32(o->disp); return; }
    if (o->base < 0) { e8(reg << 3 | 4); e8(o->sc << 6 | (o->idx & 7) << 3 | 5); e32(o->disp); return; }
    int m = o->disp == 0 && (o->base & 7) != 5 ? 0 : o->disp == (int8_t)o->disp && pick(8) ? 1 : 2;
    if (o->idx >= 0 || (o->base & 7) == 4) { e8(m << 6 | reg << 3 | 4); e8(o->sc << 6 | ((o->idx < 0 ? 4 : o->idx) & 7) << 3 | (o->base & 7)); }
    else e8(m << 6 | reg << 3 | (o->base & 7));
    if (m == 1) e8(o->disp); else if (m == 2) e32(o->disp);
}

static int anyreg(void)         /* not RSP */
{
    int r;
    do r = pick(3) ? pick(NR) : pick(8); while (r == 4 || (inner && r == inner));
    return r;
}
static void setknown(int r, uint64_t v)
{
    if (M32) { e8(0xb8 | r); e32(v); known[r] = 1; val[r] = (uint32_t)v; return; }
    if (v < 0x80000000ul && pick(3)) { if (r & 8) e8(0x41); e8(0xb8 | (r & 7)); e32(v); }
    else if (v == (uint64_t)(int32_t)v && pick(2)) { e8(0x48 | (r & 8 ? 1 : 0)); e8(0xc7); e8(0xc0 | (r & 7)); e32(v); }
    else { e8(0x48 | (r & 8 ? 1 : 0)); e8(0xb8 | (r & 7)); e64(v); }
    known[r] = 1; val[r] = v;
}
static void clobber(int r) { known[r & 15] = 0; }

/* An address for @size bytes, in the data or on the stack; pointers are made when there is none. */
static Opd mem(int size, int align)
{
    Opd o = { .mem = 1, .base = -1, .idx = -1 };
    int c[16], n = 0, b, lo, hi;
    uint64_t area, a;

    if (fault_ok && pick(60) == 0) { b = anyreg(); setknown(b, BADA + pick(5000)); o.base = b; o.disp = pick(200); return o; }
    if (pick(14) == 0) { o.rip = 1; o.disp = DATA + (pick(SZ - size) & -align); return o; }
    if (pick(20) == 0) { o.disp = DATA + (pick(SZ - size) & -align); return o; }
    if (pick(30) == 0) { o.seg = M32 ? 0x64 : 0x65; o.disp = pick(1000) & -align; return o; }      /* GS = the data */
    for (int r = 0; r < NR; r++) if (known[r] && ((val[r] >= DATA && val[r] < DATA + SZ) || (val[r] >= STK && val[r] < STK + SZ))) c[n++] = r;
    if (!n || pick(12) == 0) { b = anyreg(); a = DATA + pick(SZ); if (pick(3) == 0) a = DATA + 4096 * (1 + pick(3)) - pick(40); setknown(b, a); }
    else b = pick(4) ? c[n - 1 - pick(n > 2 ? 2 : n)] : c[pick(n)];
    area = val[b] >= STK ? STK : DATA;
    o.base = b; lo = area - val[b]; hi = area + SZ - size - val[b];
    if (b != 4 && pick(5) == 0) {
        int x; do x = anyreg(); while (x == b); o.sc = pick(4); setknown(x, pick(40)); o.idx = x; lo -= val[x] << o.sc; hi -= val[x] << o.sc;
    } else if (pick(5) == 0 && b != 4) {
        for (int x = 0; x < NR; x++) if (x != 4 && x != b && known[x] && val[x] < 100) { o.idx = x; o.sc = pick(4); lo -= val[x] << o.sc; hi -= val[x] << o.sc; break; }
    }
    if (b == 4 && lo < 0) lo = -8 * 0;
    switch (pick(6)) { case 0: o.disp = pick(200) - 100; break; case 1: o.disp = pick(1200) - 600; break; default: o.disp = pick(12) * 8; break; case 5: o.disp = pick(64); }
    if (o.disp < lo) o.disp = lo + pick(30); if (o.disp > hi) o.disp = hi - pick(30);
    a = val[b] + o.disp + (o.idx >= 0 ? val[o.idx] << o.sc : 0);
    if (align > 1) o.disp -= a & (align - 1);
    a = val[b] + o.disp + (o.idx >= 0 ? val[o.idx] << o.sc : 0);
    if (a < area || a + size > area + SZ) { o.idx = -1; o.base = -1; o.disp = area + (pick(SZ - size) & -align); }
    return o;
}
static Opd rm(int size, int memchance)   /* a register, or memory once in @memchance */
{
    int r;
    if (pick(memchance) == 0) return mem(size, 1);
    do r = anyreg() & (M32 && size == 1 ? 3 : 15); while (inner && r == inner);
    return (Opd) { .r = r };
}
static void setall(void) { undef = 0; }

/* The flags that condition @cc reads */
static int ccneeds(int cc) { static const int t[8] = { OF, CF, ZF, CF | ZF, SF, PF, SF | OF, SF | OF | ZF }; return t[cc >> 1]; }
static int okcc(void) { for (int i = 0; i < 40; i++) { int cc = pick(16); if (!(ccneeds(cc) & undef)) return cc; } return -1; }

static void item(void);
static void alu(int op, int sz, Opd *o, int r, int dir)
{
    int pre = sz == 1 ? 0x66 : 0;
    rexop(pre, sz == 3, r, o, sz == 0, sz == 0, 0, op << 3 | (dir ? 2 : 0) | (sz ? 1 : 0)); modrm(r, o, 0);
}
static void imm(int sz, int64_t v) { if (sz == 0) e8(v); else if (sz == 1) e16(v); else e32(v); }
static int64_t rimm(void) { return pick(3) ? (int8_t)rnd() : pick(2) ? pick(5000) : (int32_t)rnd(); }

static void insn(void)
{
    int k = pick(100), sz = pick(3) ? 2 + pick(2) : pick(4), a = anyreg(), pre = sz == 1 ? 0x66 : 0;
    Opd o;

    if (M32) { if (sz == 3) sz = 2; if (sz == 0) { do a = pick(4); while (inner && a == inner); } }

    if (pick(16) == 0) {        /* one operand is in memory and changes, with and without LOCK */
        int t = pick(9), lock = pick(2), op;
        if (sz == 0 && a >= 4 && a < 8) a &= 3;         /* not AH and so on */
        o = mem(1 << sz, 1); if (inner && a == inner) return;
        if (lock && t != 5) e8(0xf0);
        switch (t) {
        case 0: case 1: { static const int q[] = { 0, 1, 4, 5, 6 }; op = q[pick(5)]; }
            if (pick(2)) { rexop(pre, sz == 3, a, &o, sz == 0, 0, 0, op << 3 | (sz ? 1 : 0)); modrm(a, &o, 0); }
            else { int b8 = sz ? pick(2) : 0; int64_t v = rimm(); rexop(pre, sz == 3, op, &o, 0, 0, 0, sz == 0 ? 0x80 : b8 ? 0x83 : 0x81); modrm(op, &o, b8 || !sz ? 1 : sz == 1 ? 2 : 4); if (b8) e8(v); else imm(sz, v); }
            undef = op == 1 || op == 4 || op == 6 ? AF : 0; break;
        case 2: op = pick(2); rexop(pre, sz == 3, op, &o, 0, 0, 0, sz ? 0xff : 0xfe); modrm(op, &o, 0); undef &= CF; break;
        case 3: op = 2 + pick(2); rexop(pre, sz == 3, op, &o, 0, 0, 0, sz ? 0xf7 : 0xf6); modrm(op, &o, 0); if (op == 3) undef = 0; break;
        case 4: rexop(pre, sz == 3, a, &o, sz == 0, 0, 1, sz ? 0xc1 : 0xc0); modrm(a, &o, 0); clobber(a); undef = 0; break;
        case 5: rexop(pre, sz == 3, a, &o, sz == 0, 0, 0, sz ? 0x87 : 0x86); modrm(a, &o, 0); clobber(a); break;
        case 6: case 7: if (inner == 0 && 0) return; rexop(pre, sz == 3, a, &o, sz == 0, 0, 1, sz ? 0xb1 : 0xb0); modrm(a, &o, 0); clobber(0); undef = 0; break;
        default: op = 5 + pick(3); if (!sz) sz = 2; pre = sz == 1 ? 0x66 : 0; rexop(pre, sz == 3, op, &o, 0, 0, 1, 0xba); modrm(op, &o, 1); e8(rnd()); undef = (undef & ZF) | OF | SF | AF | PF; break;
        }
        return;
    }
    if (k < 14) {               /* ALU with registers and memory */
        int op = pick(8), dir;
        if ((op == 2 || op == 3) && undef & CF) op = 0;
        o = rm(1 << sz, 3); dir = pick(2);
        if (inner && !o.mem && o.r == inner) return;
        alu(op, sz, &o, a, dir);
        if (op != 7) { if (dir) clobber(a); else if (!o.mem) clobber(o.r); }
        undef = op == 1 || op == 4 || op == 6 ? AF : 0;
    } else if (k < 24) {        /* ALU with constants */
        int op = pick(8), b8 = pick(2); int64_t v = rimm();
        if ((op == 2 || op == 3) && undef & CF) op = 5;
        o = rm(1 << sz, 3);
        if (sz == 0) b8 = 0;
        rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, sz == 0 ? 0x80 : b8 ? 0x83 : 0x81); modrm(op, &o, b8 || !sz ? 1 : sz == 1 ? 2 : 4);
        if (b8) e8(v); else imm(sz, v);
        if (op != 7 && !o.mem) {
            if (known[o.r] && sz == 3 - M32 && (op == 0 || op == 5)) { int64_t w = b8 ? (int8_t)v : (int32_t)v; val[o.r] += op ? -w : w; if (M32) val[o.r] = (uint32_t)val[o.r]; } else clobber(o.r);
        }
        undef = op == 1 || op == 4 || op == 6 ? AF : 0;
    } else if (k < 34) {        /* MOV */
        int dir = pick(2);
        o = rm(1 << sz, 2);
        rexop(pre, sz == 3, a, &o, sz == 0, sz == 0, 0, (dir ? 0x8a : 0x88) | (sz ? 1 : 0)); modrm(a, &o, 0);
        if (dir) { if (!o.mem && sz == 3 - M32 && known[o.r]) { known[a] = 1; val[a] = val[o.r]; } else clobber(a); }
        else if (!o.mem) { if (sz == 3 - M32 && known[a]) { known[o.r] = 1; val[o.r] = val[a]; } else clobber(o.r); }
    } else if (k < 38) {        /* MOV with a constant */
        o = rm(1 << sz, 2);
        rexop(pre, sz == 3, 0, &o, 0, sz == 0, 0, sz ? 0xc7 : 0xc6); modrm(0, &o, sz == 0 ? 1 : sz == 1 ? 2 : 4); imm(sz, pick(4) ? rimm() : 0);
        if (!o.mem) clobber(o.r);
    } else if (k < 41) {        /* TEST */
        o = rm(1 << sz, 3);
        if (pick(2)) { if (pick(3) == 0 && !o.mem) a = o.r; rexop(pre, sz == 3, a, &o, sz == 0, sz == 0, 0, sz ? 0x85 : 0x84); modrm(a, &o, 0); }
        else { rexop(pre, sz == 3, 0, &o, 0, sz == 0, 0, sz ? 0xf7 : 0xf6); modrm(0, &o, sz == 0 ? 1 : sz == 1 ? 2 : 4); imm(sz, rnd()); }
        undef = AF;
    } else if (k < 45) {        /* INC, DEC, NOT, NEG */
        int op = pick(4);
        o = rm(1 << sz, 3);
        if (op < 2) rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, sz ? 0xff : 0xfe); else rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, sz ? 0xf7 : 0xf6);
        modrm(op, &o, 0);
        if (!o.mem) clobber(o.r);
        if (op < 2) undef &= CF; else if (op == 3) undef = 0;
    } else if (k < 50) {        /* shifts */
        static const int ops[] = { 4, 5, 7, 0, 1, 4, 5, 7, 2, 3 };
        int op = ops[pick(pick(6) ? 8 : 10)], n = 1 + pick((8 << sz) - 1), by1 = pick(4) == 0;
        if (op < 4 && sz < 2) op = 4;
        if ((op == 2 || op == 3) && undef & CF) op = 5;
        o = rm(1 << sz, 4);
        if (sz >= 2 && n >= 32 && sz == 2) n &= 31; if (!n) n = 1;
        rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, (by1 ? 0xd0 : 0xc0) | (sz ? 1 : 0)); modrm(op, &o, by1 ? 0 : 1); if (by1) n = 1; else e8(n);
        if (!o.mem) clobber(o.r);
        if (op < 4) undef = (undef & ~(CF | OF)) | (n == 1 ? 0 : OF); else undef = AF | (n == 1 ? 0 : OF) | (n >= (8 << sz) ? CF : 0);
    } else if (k < 52) {        /* shifts by CL; the flags stay as they are if it is 0 */
        static const int ops[] = { 4, 5, 7, 0, 1 };
        int op = ops[pick(5)], n = pick(8 << (sz < 2 ? 0 : sz));
        if (inner == 1) return;
        o = (Opd) { .r = anyreg() }; if (o.r == 1) return;
        setknown(1, n | (pick(3) ? 0 : 64));
        rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, sz ? 0xd3 : 0xd2); modrm(op, &o, 0); clobber(o.r);
        if (n & (sz == 3 ? 63 : 31)) { if (op < 4) undef = (undef & ~(CF | OF)) | (n == 1 ? 0 : OF); else undef = AF | (n == 1 ? 0 : OF) | ((n & (sz == 3 ? 63 : 31)) >= (8 << sz) ? CF : 0); }
    } else if (k < 54 && pick(3) == 0) {        /* MUL, IMUL, DIV, IDIV with RAX and RDX */
        int t = pick(5), op = 4 + (t < 4 ? t : pick(4)), raw = t == 4 && fault_ok;
        if (inner == 2 || (op >= 6 && inner && !raw && 0)) return;
        if (pick(5)) sz = 2 + (!M32 && pick(2)); pre = sz == 1 ? 0x66 : 0;
        o = rm(1 << sz, op < 6 || raw ? 3 : 1000);
        if (op >= 6 && !raw) {  /* one that does not fail */
            if (sz < 2) sz = 2, pre = 0;
            if (o.mem || o.r == 2 || o.r == 0) return;
            if (op == 6) { e8(0x31); e8(0xd2); } else { if (sz == 3) rexw(0); e8(0x99); }
            rexw(o.r); e8(0x83); e8(0xc8 | (o.r & 7)); e8(1); clobber(o.r);
        }
        rexop(pre, sz == 3, op, &o, 0, sz == 0, 0, sz ? 0xf7 : 0xf6); modrm(op, &o, 0);
        clobber(0); clobber(2); undef = op < 6 ? SF | ZF | AF | PF : ALLF;
    } else if (k < 54) {        /* IMUL */
        if (!sz) sz = 2; pre = sz == 1 ? 0x66 : 0;
        o = rm(1 << sz, 3);
        switch (pick(3)) {
        case 0: rexop(pre, sz == 3, a, &o, 0, 0, 1, 0xaf); modrm(a, &o, 0); break;
        case 1: rexop(pre, sz == 3, a, &o, 0, 0, 0, 0x6b); modrm(a, &o, 1); e8(rnd()); break;
        default: rexop(pre, sz == 3, a, &o, 0, 0, 0, 0x69); modrm(a, &o, sz == 1 ? 2 : 4); imm(sz, rnd()); break;
        }
        clobber(a); undef = SF | ZF | AF | PF;
    } else if (k < 60) {        /* MOVZX, MOVSX, MOVSXD */
        int s2 = pick(3), sx = pick(2);
        if (!sz) sz = 2; if (sz == 1 || (M32 && s2 == 2)) s2 = 0; pre = sz == 1 ? 0x66 : 0;
        o = rm(1 << s2, 2);
        if (s2 == 2) rexop(pre, sz == 3, a, &o, 0, 0, 0, 0x63); else rexop(pre, sz == 3, a, &o, 0, s2 == 0, 1, (sx ? 0xbe : 0xb6) | s2);
        modrm(a, &o, 0); clobber(a);
    } else if (k < 66) {        /* LEA */
        Opd q = { .mem = 1, .base = pick(6) ? anyreg() : pick(2) ? 4 : -1, .idx = pick(2) ? anyreg() : -1, .sc = pick(4), .disp = pick(3) ? (int8_t)rnd() : rnd() };
        sz = pick(3) && !M32 ? 3 : 2;
        if (pick(8) == 0) { q = (Opd) { .mem = 1, .base = -1, .idx = -1, .rip = 1, .disp = DATA + pick(SZ) }; sz = 3 - M32; }
        if (q.base >= 0 && known[q.base] && pick(2)) { q.idx = -1; q.disp = pick(300) - 150; }
        rexop(0, sz == 3, a, &q, 0, 0, 0, 0x8d); modrm(a, &q, 0);
        if (q.rip) { known[a] = 1; val[a] = (uint32_t)q.disp; }
        else if (sz == 3 - M32 && q.base >= 0 && known[q.base] && q.idx < 0) { val[a] = val[q.base] + q.disp; if (M32) val[a] = (uint32_t)val[a]; known[a] = 1; } else clobber(a);
    } else if (k < 70) {        /* CMOV */
        int cc = okcc(); if (cc < 0) return;
        if (!sz) sz = 3 - M32; pre = sz == 1 ? 0x66 : 0;
        o = rm(1 << sz, 3); if (ccneeds(cc) & undef) return;
        rexop(pre, sz == 3, a, &o, 0, 0, 1, 0x40 | cc); modrm(a, &o, 0); clobber(a);
    } else if (k < 73) {        /* SETCC */
        int cc = okcc(); if (cc < 0) return;
        o = rm(1, 3); rexop(0, 0, 0, &o, 0, 1, 1, 0x90 | cc); modrm(0, &o, 0); if (!o.mem) clobber(o.r);
    } else if (k < 76) {        /* AH, CH, DH, BH */
        static const int ops[] = { 0x88, 0x8a, 0x00, 0x02, 0x28, 0x38, 0x3a, 0x84, 0x20, 0x30, 0x08 };
        int op = ops[pick(11)], h = 4 + pick(4), l = pick(8);
        if (inner && inner < 4 && (h - 4 == inner || (l & 3) == inner)) return;
        if (pick(4) == 0) { int t = pick(3); e8(t == 0 ? 0xb0 | h : t == 1 ? 0xfe : 0xf6); if (t == 0) e8(rnd()); else if (t == 1) e8(0xc0 | pick(2) << 3 | h); else { e8(0xc0 | h); e8(rnd()); }
            clobber(h - 4); if (t == 1) undef &= CF; else if (t == 2) undef = AF; return; }
        if (pick(3) == 0) { int c2 = pick(2), d = pick(8); if (d == 4 || (inner && d == inner)) return; e8(0x0f); e8(c2 ? 0xbe : 0xb6); e8(0xc0 | d << 3 | h); clobber(d); return; }
        if (pick(2)) { e8(op); e8(0xc0 | h << 3 | l); } else { e8(op); e8(0xc0 | l << 3 | h); }
        clobber(h & 3); clobber(l & 3);
        if (op >= 0x80) { if (op == 0x84) undef = AF; } else undef = op == 0x20 || op == 0x30 || op == 0x08 ? AF : 0;
    } else if (k < 78) {        /* CDQ, CDQE ... */
        int t = pick(5);
        if ((t < 3 && inner == 0 && 0) || (t >= 3 && inner == 2)) return;
        if (t == 0) { e8(0x98); clobber(0); } else if (t == 1) { rexw(0); e8(0x98); clobber(0); } else if (t == 2) { e8(0x66); e8(0x98); clobber(0); }
        else { if (t == 4) rexw(0); e8(0x99); clobber(2); }
    } else if (k < 80) {        /* XCHG, BSWAP */
        int b = anyreg(); if (sz < 2) sz = 3 - M32;
        if (pick(2)) { o = (Opd) { .r = b }; rexop(0, sz == 3, a, &o, 0, 0, 0, 0x87); modrm(a, &o, 0); clobber(a); clobber(b); }
        else { if (!M32) e8(0x40 | (sz == 3 ? 8 : 0) | (a & 8 ? 1 : 0)); e8(0x0f); e8(0xc8 | (a & 7)); clobber(a); }
    } else if (k < 83) {        /* BT, BTS, BTR, BTC */
        int op = 4 + pick(4); if (!sz) sz = 2; pre = sz == 1 ? 0x66 : 0;
        o = (Opd) { .r = anyreg() };
        if (pick(2)) { rexop(pre, sz == 3, op, &o, 0, 0, 1, 0xba); modrm(op, &o, 1); e8(rnd()); } else { rexop(pre, sz == 3, a, &o, 0, 0, 1, 0x83 | op << 3); modrm(a, &o, 0); }
        if (op != 4) clobber(o.r);
        undef = (undef & ZF) | OF | SF | AF | PF;
    } else if (k < 84) {        /* POPCNT, TZCNT, LZCNT, BSF, BSR */
        int op = pick(5); if (sz < 2) sz = 3 - M32;
        o = rm(1 << sz, 4);
        if (op > 2) { if (o.mem) return; rexw(o.r); e8(0x83); e8(0xc8 | (o.r & 7)); e8(1); clobber(o.r); if (inner && o.r == inner) return; sz = 3 - M32; }  /* OR r, 1: the result for 0 is not defined */
        rexop(op < 3 ? 0xf3 : 0, sz == 3, a, &o, 0, 0, 1, op == 0 ? 0xb8 : op == 1 || op == 3 ? 0xbc : 0xbd); modrm(a, &o, 0); clobber(a);
        undef = op == 0 ? 0 : op < 3 ? OF | SF | AF | PF : OF | SF | AF | PF | CF;
    } else if (k < 92) {        /* the stack */
        int t = pick(9);
        if (t < 4 && depth < 60) {
            if (t == 0 && pick(3) == 0) { e8(0x6a); e8(rnd()); } else if (t == 0) { e8(0x68); e32(rnd()); }
            else if (t == 1) { o = mem(WS, 1); rexop(0, 0, 6, &o, 0, 0, 0, 0xff); modrm(6, &o, 0); }
            else { int r = pick(12) ? a : 4; if (r & 8) e8(0x41); e8(0x50 | (r & 7)); }
            depth++; val[4] -= WS;
        } else if (t < 8 && depth > 0 && a != 4) { if (a & 8) e8(0x41); e8(0x58 | (a & 7)); clobber(a); depth--; val[4] += WS; }
        else if (t == 8 && depth > 1 && pick(2)) {      /* POP into memory, POP RSP */
            int q = pick(5);
            if (q == 4) { e8(0x54); e8(0x5c); return; }
            if (q < 3) o = (Opd) { .mem = 1, .base = 4, .idx = -1, .disp = pick(depth - 1) * WS }; else { o = mem(WS, 1); if (o.base == 4) return; }
            rexop(0, 0, 0, &o, 0, 0, 0, 0x8f); modrm(0, &o, 0); depth--; val[4] += WS;
        }
        else if (t == 8 && depth > 2) { int n = 1 + pick(2); rexw(4); e8(0x83); e8(0xc4); e8(n * WS); depth -= n; val[4] += n * WS; undef = 0; }
    } else if (k < 96) {        /* vector registers */
        int x = pick(NR), y = pick(NR), w = M32 ? 0 : pick(2);
        switch (pick(9)) {
        case 0: o = mem(16, 1); rexop(0, 0, x, &o, 0, 0, 1, 0x10 | pick(2)); modrm(x, &o, 0); break;
        case 1: o = mem(16, 16); rexop(pick(2) ? 0x66 : 0, 0, x, &o, 0, 0, 1, 0x28 | pick(2)); modrm(x, &o, 0); break;
        case 2: o = mem(4, 1); rexop(0xf3, 0, x, &o, 0, 0, 1, 0x10 | pick(2)); modrm(x, &o, 0); break;
        case 3: o = mem(8, 1); rexop(0xf2, 0, x, &o, 0, 0, 1, 0x10 | pick(2)); modrm(x, &o, 0); break;
        case 4: o = mem(16, 1); rexop(0xf3, 0, x, &o, 0, 0, 1, pick(2) ? 0x6f : 0x7f); modrm(x, &o, 0); break;
        case 5: o = pick(2) ? (Opd) { .r = y } : mem(8, 1); if (pick(2)) rexop(0xf3, 0, x, &o, 0, 0, 1, 0x7e); else rexop(0x66, 0, x, &o, 0, 0, 1, 0xd6); modrm(x, &o, 0); break;
        case 6: o = pick(2) ? (Opd) { .r = a } : mem(w ? 8 : 4, 1); { int st = pick(2); if (st && !o.mem) clobber(a); rexop(0x66, w, x, &o, 0, 0, 1, st ? 0x7e : 0x6e); } modrm(x, &o, 0); break;
        case 7: if (pick(2)) y = x; o = (Opd) { .r = y }; rexop(pick(2) ? 0x66 : 0, 0, x, &o, 0, 0, 1, 0x57); modrm(x, &o, 0); break;
        default: o = (Opd) { .r = y }; { int q = pick(4); rexop(q == 0 ? 0xf3 : q == 1 ? 0xf2 : 0, 0, x, &o, 0, 0, 1, q == 3 ? 0x28 : 0x10 | pick(2)); } modrm(x, &o, 0); break;
        }
    } else if (k < 98) {        /* what TCG has to do */
        switch (pick(9)) {
        case 0: e8(0xf8 | pick(2)); undef &= ~CF; break;
        case 1: if (!(undef & CF)) e8(0xf5); break;
        case 2: { int b = anyreg(); if (sz < 2) sz = 3 - M32; o = (Opd) { .r = b }; rexop(0, sz == 3, a, &o, 0, 0, 1, pick(2) ? 0xa4 : 0xac); modrm(a, &o, 1); e8(1 + pick(30)); clobber(b); undef = AF | OF; } break;
        case 3: if (sz < 2) sz = 3 - M32; o = mem(1 << sz, 1); e8(0xf0); rexop(0, sz == 3, a, &o, 0, 0, 1, 0xc1); modrm(a, &o, 0); clobber(a); undef = 0; break;
        case 4: o = mem(8, 1); e8(0xf0); rexop(0, !M32, pick(2), &o, 0, 0, 0, 0xff); cp[-1] = 0xff; modrm(0, &o, 0); undef &= CF; break;
        case 5: e8(0xc4); { int d = anyreg(), n = anyreg(), src = anyreg(); e8((d & 8 ? 0 : 0x80) | 0x40 | (src & 8 ? 0 : 0x20) | 2); e8(0x80 | (~n & 15) << 3 | 1); e8(0xf7); e8(0xc0 | (d & 7) << 3 | (src & 7)); clobber(d); } break;
        case 6: if (inner == 0) return; if (undef) return; e8(0x9f); clobber(0); break;               /* LAHF */
        case 7: o = mem(16, 16); rexop(0x66, 0, a, &o, 0, 0, 1, 0xfe); modrm(a, &o, 0); break;         /* PADDD */
        default: if (undef) break; e8(0x9c); e8(0x9d); break;                                                             /* PUSHFQ, POPFQ */
        }
    } else {                    /* NOP */
        switch (pick(5)) { case 0: e8(0x90); break; case 1: e8(0x66); e8(0x90); break; case 2: e8(0x0f); e8(0x1f); e8(0x40); e8(0); break; case 3: e8(0xf3); e8(0x0f); e8(0x1e); e8(0xfa); break; default: e8(0x0f); e8(0x1f); e8(0x84); e8(0); e32(0); }
    }
}

static void forget(void) { for (int r = 0; r < NR; r++) if (r != 4) known[r] = 0; }
static void jcc(int cc, uint8_t **fix) { if (pick(4)) { e8(0x0f); e8(0x80 | cc); *fix = cp; e32(0); } else { e8(0x0f); e8(0x80 | cc); *fix = cp; e32(0); } }
static void patch(uint8_t *fix) { uint32_t n = cp - fix - 4; memcpy(fix, &n, 4); }

static int body(int n)          /* instructions that leave the stack as it was; returns the flags that may be undefined */
{
    int d0 = depth; uint64_t s0 = val[4];
    for (int i = 0; i < n; i++) insn();
    while (depth > d0) { int r; do r = pick(NR); while (r == 4 || (inner && r == inner)); if (r & 8) e8(0x41); e8(0x58 | (r & 7)); clobber(r); depth--; val[4] += WS; }
    if (depth < d0) { int k = d0 - depth; rexw(4); e8(0x8d); e8(0x64); e8(0x24); e8(-WS * k); depth = d0; val[4] -= WS * k; }
    return undef;
}

static void item(void)
{
    int k = pick(16);

    if (k == 0) {               /* a conditional jump over something */
        int cc = okcc(), u; uint8_t *fix; if (cc < 0) { insn(); return; }
        jcc(cc, &fix); u = undef; u |= body(1 + pick(5)); undef = u; forget(); patch(fix);
    } else if (k == 1 && !inner) {      /* a loop */
        int r = anyreg(), n = 1 + pick(12); uint8_t *top; int32_t d;
        setknown(r, n); known[r] = 0; inner = r; if (!r) { inner = 0; insn(); return; }
        forget(); undef = ALLF; top = cp; body(1 + pick(6));
        if (M32 && pick(3) == 0) { e8(0x48 | r); undef &= CF; }
        else if (pick(2)) { rexw(r); e8(0xff); e8(0xc8 | (r & 7)); undef &= CF; } else { rexw(r); e8(0x83); e8(0xe8 | (r & 7)); e8(1); undef = 0; }
        if (pick(3) == 0) { e8(0x90); }
        if (pick(5) == 0) { int s = anyreg(); if (s != r) { if (!M32) e8(0x48 | (s & 8 ? 5 : 0)); e8(0x89); e8(0xc0 | (s & 7) << 3 | (s & 7)); } }
        d = top - cp;
        if (d - 2 >= -128 && pick(2)) { e8(0x75); e8(d - 2); } else { e8(0x0f); e8(0x85); e32(d - 6); }
        inner = 0; forget();
    } else if (k == 2) {        /* a call */
        uint8_t *over, *f; int t = pick(4), u, r, d0 = depth, in0 = inner, frame = pick(2) && !inner;
        e8(0xe9); over = cp; e32(0); f = cp; undef = ALLF; forget(); depth = 0; known[4] = 0;       /* not the address of the return */
        if (frame) { e8(0x55); rexw(5); e8(0x89); e8(0xe5); inner = 5; body(pick(5)); if (pick(3) == 0) { e8(0x6a); e8(1); } e8(0xc9); inner = in0; }
        else body(1 + pick(5));
        if (pick(3) == 0 && inner != 2) { e8(0x6a); e8(0x11); e8(0x5a); }
        depth = d0; known[4] = 1;
        e8(0xc3); patch(over); forget(); u = undef;
        if (t < 2) { e8(0xe8); e32(f - cp - 4); }
        else if (t == 2) { r = anyreg(); setknown(r, (uintptr_t)f); if (r & 8) e8(0x41); e8(0xff); e8(0xd0 | (r & 7)); }
        else { r = anyreg(); setknown(r, (uintptr_t)f); if (r & 8) e8(0x41); e8(0x50 | (r & 7)); e8(0xff); e8(0x14); e8(0x24); rexw(4); e8(0x83); e8(0xc4); e8(WS); }
        forget(); undef = t == 3 ? 0 : u | ALLF;
    } else insn();
}

/* mov [abs], r and back */
static void absreg(int load, int r, uint64_t a) { if (M32) { e8(load ? 0x8b : 0x89); e8(r << 3 | 5); e32(a); return; } e8(0x48 | (r & 8 ? 4 : 0)); e8(load ? 0x8b : 0x89); e8((r & 7) << 3 | 4); e8(0x25); e32(a); }
static void absx(int load, int x, uint64_t a) { if (x & 8) e8(0x44); e8(0x0f); e8(load ? 0x10 : 0x11); if (M32) { e8(x << 3 | 5); e32(a); return; } e8((x & 7) << 3 | 4); e8(0x25); e32(a); }
#define OF_(f) (STATE + offsetof(St, f))
static uint64_t start_rsp;
static int final_undef;

static uint8_t *build(int items, int upto)
{
    uint8_t *start;

    cp = code0 = (uint8_t *)CODE + pick(8192); start = cp;
    for (int r = 3; r < NR; r++) if (r == 3 || r == 5 || r >= (M32 ? 6 : 12)) { if (r & 8) e8(0x41); e8(0x50 | (r & 7)); }
    absreg(0, 4, OF_(rsp0));
    for (int x = 0; x < NR; x++) absx(1, x, OF_(x) + x * 16);
    e8(0xff); if (M32) e8(0x35); else { e8(0x34); e8(0x25); } e32(OF_(fl)); e8(0x9d);
    for (int r = 0; r < NR; r++) absreg(1, r, OF_(g) + r * 8);
    memset(known, 0, sizeof known); known[4] = 1; val[4] = start_rsp; undef = 0; depth = 0; inner = 0;
    if (pick(3)) { rexw(0); e8(0x39); e8(0xd8); }
    for (int i = 0; i < items && i < upto; i++) item();
    final_undef = undef;
    /* the end */
    absreg(0, 4, OF_(g) + 32);
    e8(0x9c); e8(0x8f); if (M32) e8(0x05); else { e8(0x04); e8(0x25); } e32(OF_(fl));
    for (int r = 0; r < NR; r++) if (r != 4) absreg(0, r, OF_(g) + r * 8);
    for (int x = 0; x < NR; x++) absx(0, x, OF_(x) + x * 16);
    absreg(1, 4, OF_(rsp0));
    for (int r = NR - 1; r >= 3; r--) if (r == 3 || r == 5 || r >= (M32 ? 6 : 12)) { if (r & 8) e8(0x41); e8(0x58 | (r & 7)); }
    e8(0xc3);
    return start;
}

static sigjmp_buf jb;
static void onsig(int s, siginfo_t *si, void *u)
{
#ifdef __i386__
    static const int m[8] = { REG_EAX, REG_ECX, REG_EDX, REG_EBX, REG_ESP, REG_EBP, REG_ESI, REG_EDI };
    enum { IP = REG_EIP };
#else
    static const int m[16] = { REG_RAX, REG_RCX, REG_RDX, REG_RBX, REG_RSP, REG_RBP, REG_RSI, REG_RDI, REG_R8, REG_R9, REG_R10, REG_R11, REG_R12, REG_R13, REG_R14, REG_R15 };
    enum { IP = REG_RIP };
#endif
    ucontext_t *c = u;
    if (S->sig) { printf("signal %d outside of a test at %llx\n", s, (long long)c->uc_mcontext.gregs[IP]); _exit(3); }
    for (int i = 0; i < NR; i++) S->g[i] = (uintptr_t)c->uc_mcontext.gregs[m[i]];
    S->fl = 0; S->sig = s; S->rip = (uintptr_t)c->uc_mcontext.gregs[IP]; siglongjmp(jb, 1);
}
static uint64_t hash(uint64_t h, const void *p, size_t n) { const uint64_t *w = p; for (size_t i = 0; i < n / 8; i++) { h = (h ^ w[i]) * 1099511628211ull; h ^= h >> 29; } return h; }

static uint64_t run(int k, int upto)
{
    uint8_t *f; int items; uint64_t h;

    rs = 4711 + k * 0x9E3779B97F4A7C15ull; if (!rs) rs = 1; for (int i = 0; i < 4; i++) rnd();
    for (int i = 0; i < 16; i++) { S->g[i] = rnd(); if (rnd() & 1) S->g[i] = (int64_t)S->g[i] >> (rnd() & 63); if (rnd() % 8 == 0) S->g[i] = 0; }
    for (int i = 0; i < 256; i += 8) { uint64_t v = rnd(); memcpy((char *)S->x + i, &v, 8); }
    for (int i = 0; i < SZ; i += 8) { uint64_t v = i < 4096 || i % 512 < 32 ? rnd() : rs * i; memcpy((char *)DATA + i, &v, 8); memcpy((char *)STK + i, &v, 8); }
    if (M32) for (int i = 0; i < 16; i++) S->g[i] = i < 8 ? (uint32_t)S->g[i] : 0;
    start_rsp = STK + 4096 + (pick(2) ? 4096 - 8 * pick(12) : 8 * (pick(900) + 20)); S->g[4] = start_rsp; S->fl = 0x202 | (rnd() & ALLF); S->sig = 0; S->rip = 0;
    fault_ok = pick(4) == 0; items = 2 + pick(pick(3) ? 14 : 40);
    f = build(items, upto);
    if (pick(3) == 0) { madvise((void *)DATA, SZ, MADV_DONTNEED); madvise((void *)STK, SZ, MADV_DONTNEED); }
    if (!sigsetjmp(jb, 1)) ((void (*)(void))f)();
    S->fl &= S->sig ? 0 : ALLF & ~final_undef; S->rsp0 = 0;
    if (S->sig) memset(S->x, 0, sizeof S->x);          /* the value that the failing instruction would have replaced can be missing */
    if (!S->sig) *(uintptr_t *)(uintptr_t)(S->g[4] - WS) = 0;        /* PUSHF at the end: flags that have no defined value */
    h = hash(1469598103934665603ull, S, sizeof *S); h = hash(h, (void *)DATA, SZ); h = hash(h, (void *)STK, SZ);
    return h;
}

int main(int c, char **v)
{
    int gen = c > 1 && !strcmp(v[1], "gen"), trace = c > 2 ? atoi(v[2]) : -1, total = 60000, bad = 0, sigs = 0; FILE *f;
    static uint8_t altst[65536]; stack_t ss = { .ss_sp = altst, .ss_size = 65536 }; struct sigaction sa = { 0 };
    int fd;

    gt_start(); if (is_init) c = 1;
    if (getenv("dtrace")) trace = atoi(getenv("dtrace")); if (getenv("dtotal")) total = atoi(getenv("dtotal"));
    mmap((void *)CODE, 131072, 7, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0); mmap((void *)STATE, 8192, 3, MAP_PRIVATE | MAP_ANONYMOUS | MAP_FIXED, -1, 0);
    fd = memfd_create("a", 0); ftruncate(fd, SZ); mmap((void *)DATA, SZ, 3, MAP_SHARED | MAP_FIXED, fd, 0);
    fd = memfd_create("b", 0); ftruncate(fd, SZ); mmap((void *)STK, SZ, 3, MAP_SHARED | MAP_FIXED, fd, 0);
#ifdef __i386__
    { unsigned d[4] = { -1, DATA, 0xfffff, 0x51 }; syscall(243 /* set_thread_area */, d); asm volatile("mov %w0, %%fs" :: "r"(d[0] * 8 + 3)); }
#else
    syscall(158 /* arch_prctl */, 0x1001 /* ARCH_SET_GS */, DATA);
#endif
    sigaltstack(&ss, 0); sa.sa_sigaction = onsig; sa.sa_flags = SA_NODEFER | SA_ONSTACK | SA_SIGINFO;
    sigaction(SIGILL, &sa, 0); sigaction(SIGSEGV, &sa, 0); sigaction(SIGFPE, &sa, 0); sigaction(SIGBUS, &sa, 0); sigaction(SIGTRAP, &sa, 0);
    if (trace >= 0) {
        int n = 0; uint8_t *last = 0;
        for (n = 0; n <= 44; n++) {
            uint64_t h = run(trace, n);
            printf("TR %2d %016llx fl %03llx/%03x sig %lld rip %llx end %llx", n, (long long)h, (long long)S->fl, ALLF & ~final_undef, (long long)S->sig, (long long)S->rip, (long long)cp);
            for (int i = 0; i < 16; i++) printf(" %llx", (long long)S->g[i]);
            printf(" x %llx d %llx s %llx\n", (long long)hash(1, S->x, 256), (long long)hash(1, (void *)DATA, SZ), (long long)hash(1, (void *)STK, SZ));
        }
        printf("CODE %llx ", (long long)code0); for (uint8_t *p = code0; p < cp; p++) printf("%02x", *p); printf("\n");
        gt_end(0);
    }
    f = fopen(gen ? (M32 ? "dir32.ref" : "dir.ref") : (M32 ? "/dir32.ref" : "/dir.ref"), gen ? "wb" : "rb"); if (!f) { printf("no dir.ref\n"); gt_end(2); }
    { double t0 = now();
    for (int k = 0; k < total; k++) {
        uint64_t h = run(k, 1000), q;
        sigs += S->sig != 0;
        if (gen) { fwrite(&h, 8, 1, f); continue; }
        if (fread(&q, 8, 1, f) != 1) { total = k; break; }
        if (h != q) { if (bad++ < 40) printf("DIFF dir test %d sig %lld\n", k, (long long)S->sig); }
    }
    printf("DIR%d %s: %d tests, %d differ, %d signals, %.1f s\n", WS * 8, gen ? "reference" : bad ? "TEST FAILED" : "TEST PASS", total, bad, sigs, now() - t0); }
    fclose(f);
    gt_end(bad ? 1 : 0);
}
