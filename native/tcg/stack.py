#!/usr/bin/env python3
"""stack.py <qemu-src>: a shorter address check for the guest's stack.

More than a fifth of all address checks are for accesses relative to RSP, and nearly all of them hit the same page as the
one before.  This page is remembered for each virtual CPU, once for user programs and once for the kernel, in the
quickly reached part of the CPU state: the check needs four instructions in place of eight, and no access to the big
table (which has to share the small first level cache with the data of the guest).

If the page is another one, a common routine looks it up in the table and remembers it.  Only pages that can be read and
written directly are remembered.  All functions that take an entry out of the table, or make it stricter, forget it.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("stack.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("stack: %s OK" % path)


sub("include/hw/core/cpu.h", [("""    IcountDecr icount_decr;
    bool can_do_io;
    /* MXCSR for generated code""", """    /*
     * The page of the guest's stack that was used last, and the distance to
     * its place in the memory of the host.  [0] is for the kernel, [1] for
     * user programs.  See tcg_out_x86_stack_check().
     */
#define STACK_PAGE_NONE  (UINT64_C(1) << 62)    /* no valid address */
    struct {
        uint64_t page;
        uintptr_t dist;
    } stack_page[2];
    IcountDecr icount_decr;
    bool can_do_io;
    /* MXCSR for generated code""")])

LOCK = """    qemu_spin_lock(&cpu->neg.tlb.c.lock);
"""
sub("accel/tcg/cputlb.c", [
    ("""static void tlb_flush_one_mmuidx_locked(CPUState *cpu, int mmu_idx)
{
""", """/* The remembered pages of the stack are copies of entries of the TLB. */
static void tlb_forget_stack(CPUState *cpu)
{
    for (int i = 0; i < ARRAY_SIZE(cpu->neg.stack_page); i++) {
        qatomic_set(&cpu->neg.stack_page[i].page, STACK_PAGE_NONE);
    }
}

static void tlb_flush_one_mmuidx_locked(CPUState *cpu, int mmu_idx)
{
    tlb_forget_stack(cpu);
"""),
    ("""    /* All tlbs are initialized flushed. */
    cpu->neg.tlb.c.dirty = 0;
""", """    tlb_forget_stack(cpu);

    /* All tlbs are initialized flushed. */
    cpu->neg.tlb.c.dirty = 0;
"""),
    ("""        tb_ras_clear(cpu);
        qemu_spin_lock(&c->lock);
""", """        tb_ras_clear(cpu);
        qemu_spin_lock(&c->lock);
        tlb_forget_stack(cpu);
"""),
    ("""    qemu_spin_lock(&cpu->neg.tlb.c.lock);

    all_dirty = cpu->neg.tlb.c.dirty;
""", """    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    tlb_forget_stack(cpu);

    all_dirty = cpu->neg.tlb.c.dirty;
"""),
    ("""    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    for (work = idxmap & cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        tlb_flush_page_locked(""", """    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    tlb_forget_stack(cpu);
    for (work = idxmap & cpu->neg.tlb.c.dirty; work != 0; work &= work - 1) {
        int i = ctz32(work);

        tlb_flush_page_locked("""),
    ("""    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    for (mmu_idx = 0; mmu_idx < NB_MMU_MODES; mmu_idx++) {
        if ((d.idxmap >> mmu_idx) & 1) {
""", """    qemu_spin_lock(&cpu->neg.tlb.c.lock);
    tlb_forget_stack(cpu);
    for (mmu_idx = 0; mmu_idx < NB_MMU_MODES; mmu_idx++) {
        if ((d.idxmap >> mmu_idx) & 1) {
"""),
    ("""            if (all) {
                tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
                                             start1, length);
            } else {
                tlb_reset_dirty_places_locked(&ctx->d[i], &ctx->f[i], rec,
                                              start1, length);
            }
        }
    }
""", """            if (all) {
                tlb_reset_dirty_table_locked(&ctx->d[i], &ctx->f[i],
                                             start1, length);
            } else {
                tlb_reset_dirty_places_locked(&ctx->d[i], &ctx->f[i], rec,
                                              start1, length);
            }
        }
    }

    /*
     * The vCPU may just remember this page of its stack: either we see it, or
     * it sees the change of the entry, see tcg_out_x86_stack_thunks().
     */
    smp_mb();
    for (int i = 0; i < ARRAY_SIZE(cpu->neg.stack_page); i++) {
        uint64_t p = qatomic_read(&cpu->neg.stack_page[i].page);

        if (p != STACK_PAGE_NONE &&
            p + qatomic_read(&cpu->neg.stack_page[i].dist) - start1 < length) {
            qatomic_set(&cpu->neg.stack_page[i].page, STACK_PAGE_NONE);
        }
    }
"""),
])

sub("tcg/tcg.c", [("""    bool own_check;         /* the failed check was not only for this access */
""", """    bool own_check;         /* the failed check was not only for this access */
    /* For accesses relative to the stack pointer, see tcg_out_x86_stack_check() */
    uint8_t stack;          /* 1 + number of the page, 0: other accesses */
    uint16_t stack_limit;   /* highest offset in the page for the first byte */
    int32_t stack_lo;       /* offset of the first byte from the pointer */
    const tcg_insn_unit *stack_back;
""")])

sub("tcg/i386/tcg-target.c.inc", [
    ("""static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l);
""", """static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l);
static void tcg_out_x86_stack_refill(TCGContext *s, TCGLabelQemuLdst *l);
static int x86_stack_page(TCGContext *s, TCGReg addr, MemOpIdx oi, int lo, int hi);
static void tcg_out_x86_stack_check(TCGContext *s, TCGLabelQemuLdst *l, int k,
                                    TCGReg addr, TCGReg g, int disp, int lo, int hi);
"""),
    ("""        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
""", """        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_stack_refill(s, l);
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
"""),
    ("""    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);
""", """    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_stack_refill(s, l);
    tcg_out_x86_retry(s, l);
"""),
    ("""static void tcg_out_x86_check_thunks(TCGContext *s);
""", """static void tcg_out_x86_check_thunks(TCGContext *s);
static void tcg_out_x86_stack_thunks(TCGContext *s);
"""),
    ("""    tcg_out_x86_check_thunks(s);
    tcg_out_x86_fpu_thunks(s);
""", """    tcg_out_x86_check_thunks(s);
    tcg_out_x86_stack_thunks(s);
    tcg_out_x86_fpu_thunks(s);
"""),
    ("""static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l)
{
""", """/*
 * Look for the page of the address in @g in the TLB, and remember it as a page
 * of the stack.  The zero flag is set on return if that was possible, and @g
 * is the offset in the page.  All other registers are preserved.
 */
#define X86_STACK_PAGES     2
static const uint8_t x86_stack_mmu_idx[X86_STACK_PAGES] = { 0, 2 };
static const tcg_insn_unit *x86_stack_thunk[X86_STACK_PAGES][X86_CHECK_REGS];

static void tcg_out_x86_stack_thunks(TCGContext *s)
{
    for (int k = 0; k < X86_STACK_PAGES; k++) {
        int fast_ofs = tlb_mask_table_ofs(s, x86_stack_mmu_idx[k]);

        for (int r = 0; r < X86_CHECK_REGS; r++) {
            TCGReg g = x86_check_regs[r];
            TCGReg t = x86_check_regs[(r + 1) % X86_CHECK_REGS];
            TCGReg u = x86_check_regs[(r + 2) % X86_CHECK_REGS];
            TCGReg v = x86_check_regs[(r + 3) % X86_CHECK_REGS];
            uint8_t *no[2], *changed;

            x86_stack_thunk[k][r] = tcg_splitwx_to_rx(s->code_ptr);
            tcg_out_push(s, t);
            tcg_out_push(s, u);
            tcg_out_push(s, v);
            tcg_out_mov(s, TCG_TYPE_I64, t, g);
            tgen_arithi(s, ARITH_AND + P_REXW, t, -4096, 0);
            tcg_out_mov(s, TCG_TYPE_I64, u, g);
            tcg_out_shifti(s, SHIFT_SHR + P_REXW, u, 12 - CPU_TLB_ENTRY_BITS);
            tcg_out_modrm_offset(s, OPC_AND_GvEv + P_REXW, u, TCG_AREG0,
                                 fast_ofs + offsetof(CPUTLBDescFast, mask));
            tcg_out_modrm_offset(s, OPC_ADD_GvEv + P_REXW, u, TCG_AREG0,
                                 fast_ofs + offsetof(CPUTLBDescFast, table));
            tgen_arithi(s, ARITH_AND, g, 4095, 0);

            /* It must be possible to read and to write it. */
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
                                 offsetof(CPUTLBEntry, addr_read));
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
            no[0] = s->code_ptr++;
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
                                 offsetof(CPUTLBEntry, addr_write));
            tcg_out8(s, OPC_JCC_short + JCC_JNE);
            no[1] = s->code_ptr++;

            tcg_out_ld(s, TCG_TYPE_PTR, v, u, offsetof(CPUTLBEntry, addend));
            tcg_out_st(s, TCG_TYPE_PTR, v, TCG_AREG0, NEG_OFS(stack_page[k].dist));
            tcg_out_mov(s, TCG_TYPE_I64, v, t);
            /* xchg: also a barrier, see tlb_reset_dirty() */
            tcg_out_modrm_offset(s, 0x87 + P_REXW, v, TCG_AREG0,
                                 NEG_OFS(stack_page[k].page));
            tcg_out_modrm_offset(s, OPC_CMP_GvEv + P_REXW, t, u,
                                 offsetof(CPUTLBEntry, addr_write));
            tcg_out8(s, OPC_JCC_short + JCC_JE);
            changed = s->code_ptr++;
            tcg_out_movi(s, TCG_TYPE_I64, v, STACK_PAGE_NONE);
            tcg_out_st(s, TCG_TYPE_I64, v, TCG_AREG0, NEG_OFS(stack_page[k].page));

            *no[0] = s->code_ptr - no[0] - 1;
            *no[1] = s->code_ptr - no[1] - 1;
            *changed = s->code_ptr - changed - 1;
            tcg_out_pop(s, v);
            tcg_out_pop(s, u);
            tcg_out_pop(s, t);
            tcg_out_opc(s, OPC_RET, 0, 0, 0);
        }
    }
}

/* Which page to look at for this access, or -1 */
static int x86_stack_page(TCGContext *s, TCGReg addr, MemOpIdx oi, int lo, int hi)
{
    if (addr != TCG_REG_RBX /* the guest's RSP */ || s->addr_type != TCG_TYPE_I64 ||
        x86_align_mask(s, get_memop(oi)) || hi - lo > 2048) {
        return -1;
    }
    for (int k = 0; k < X86_STACK_PAGES; k++) {
        if (get_mmuidx(oi) == x86_stack_mmu_idx[k]) {
            return k;
        }
    }
    return -1;
}

/* Is [@addr + @disp + @lo, @addr + @disp + @hi] in the remembered page @k? */
static void tcg_out_x86_stack_check(TCGContext *s, TCGLabelQemuLdst *l, int k,
                                    TCGReg addr, TCGReg g, int disp, int lo, int hi)
{
    l->stack = k + 1;
    l->stack_lo = disp + lo;
    l->stack_limit = 4095 - (hi - lo);
    if (l->stack_lo) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, addr, l->stack_lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, g, addr);
    }
    tcg_out_modrm_offset(s, 0x33 /* xor */ + P_REXW, g, TCG_AREG0, NEG_OFS(stack_page[k].page));
    tgen_arithi(s, ARITH_CMP + P_REXW, g, l->stack_limit, 0);
    tcg_out_jcc_slow(s, l, 0, JCC_JA);
    l->stack_back = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_ld(s, TCG_TYPE_PTR, g, TCG_AREG0, NEG_OFS(stack_page[k].dist));
}

/* The cold part: another page?  Go on if it can be remembered. */
static void tcg_out_x86_stack_refill(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg g = l->dist_reg;
    uint8_t *no;
    int r;

    if (!l->stack) {
        return;
    }
    for (r = 0; r < X86_CHECK_REGS && x86_check_regs[r] != g; r++) {
    }
    if (r == X86_CHECK_REGS) {
        return;
    }
    if (l->stack_lo) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, l->addr_reg, l->stack_lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, g, l->addr_reg);
    }
    tcg_out_branch(s, 1, x86_stack_thunk[l->stack - 1][r]);
    tcg_out8(s, OPC_JCC_short + JCC_JNE);
    no = s->code_ptr++;
    tgen_arithi(s, ARITH_CMP, g, l->stack_limit, 0);
    tcg_out_opc(s, OPC_JCC_long + JCC_JBE, 0, 0, 0);
    tcg_out32(s, tcg_pcrel_diff(s, l->stack_back) - 4);
    *no = s->code_ptr - no - 1;
}

static void tcg_out_x86_retry(TCGContext *s, TCGLabelQemuLdst *l)
{
"""),
    ("""    l->own_check = lo != 0 || hi != memop_size(get_memop(oi)) - 1 || wr == is_ld;
    tcg_out_tlb_cmp(s, addr, disp, g, t, oi, wr, lo, hi);
    tcg_out_jcc_slow(s, l, 0, JCC_JNE);
    tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
""", """    l->own_check = lo != 0 || hi != memop_size(get_memop(oi)) - 1 || wr == is_ld;
    k = x86_stack_page(s, addr, oi, lo, hi);
    if (k >= 0) {
        l->own_check = true;
        tcg_out_x86_stack_check(s, l, k, addr, g, disp, lo, hi);
    } else {
        tcg_out_tlb_cmp(s, addr, disp, g, t, oi, wr, lo, hi);
        tcg_out_jcc_slow(s, l, 0, JCC_JNE);
        tcg_out_ld(s, TCG_TYPE_PTR, g, g, offsetof(CPUTLBEntry, addend));
    }
    tcg_out_x86_access(s, data, addr, disp, g, oi, type, is_ld, fpu_insn);
"""),
    ("""    int lo = (int16_t)range, hi = (int16_t)(range >> 16);
    bool wr = range >> 32;

    l->fpu_insn = fpu_insn;
""", """    int lo = (int16_t)range, hi = (int16_t)(range >> 16), k;
    bool wr = range >> 32;

    l->fpu_insn = fpu_insn;
"""),
])
