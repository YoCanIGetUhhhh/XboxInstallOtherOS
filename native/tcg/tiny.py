#!/usr/bin/env python3
"""tiny.py <qemu-src> (after tbindex.py): blocks take a third less memory, and code that does not depend on addresses.

  - the way out of a block is a call to a common routine and 4 bytes of data;
  - the slow path of a guest memory access: a call to a common routine and 4 to 8 bytes of data;
  - lists of blocks have 32 bit offsets instead of pointers;
  - functions of the emulator are called by way of one table at the start of the code buffer. With this, generated code
    has no address of anything outside of the buffer, and store.py can use it again after the next start.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("tiny.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("tiny: %s OK" % path)


# ---------------------------------------------------------------------------------------------------------------------
# 1. The structure
# ---------------------------------------------------------------------------------------------------------------------
sub("include/exec/translation-block.h", [
("""struct tb_tc {
    const void *ptr;    /* pointer to the translated code */
    size_t size;
};
""", """struct tb_tc {
    const void *ptr;    /* pointer to the translated code */
    uint32_t size;
} __attribute__((packed, aligned(4)));
"""),
("""    uint64_t cs_base;
""", """    uint32_t cs_base;
"""),
("""    uint32_t page2_skip;
""", """    uint16_t page2_skip;

    /* Bit n: exit n is a jump to another page, see tb_link_miss() */
    uint8_t page_exits;
"""),
("""    uintptr_t page_next[2];
    tb_page_addr_t page_addr[2];
""", """    /* References as in tb_to_ref() */
    uint32_t page_next[2];
    uint32_t page_nr[2];
"""),
("""    uintptr_t jmp_target_addr[2]; /* target address */
""", ""),
("""    uintptr_t jmp_list_head;
    uintptr_t jmp_list_next[2];
    uintptr_t jmp_dest[2];
};

/* The alignment given to TranslationBlock during allocation. */
#define CODE_GEN_ALIGN  16
""", """    uint32_t jmp_list_head;
    uint32_t jmp_list_next[2];
    uint32_t jmp_dest[2];
};

/* The alignment given to TranslationBlock during allocation. */
#define CODE_GEN_ALIGN  16

/*
 * The place of a block in the code buffer, in place of a pointer.  It has as
 * many unused low bits, for a number.
 */
extern char *tcg_tb_base;

static inline uint32_t tb_to_ref(const TranslationBlock *tb, unsigned n)
{
    return ((const char *)tb - tcg_tb_base) | n;
}

static inline TranslationBlock *tb_from_ref(uint32_t ref)
{
    ref &= ~7u;
    return ref ? (TranslationBlock *)(tcg_tb_base + ref) : NULL;
}
"""),
])
sub("include/exec/exec-all.h", [
("""    return tb->page_addr[0];
""", """    /* Each block belongs to one physical page, but the lower bits of the PC are always the same. */
    return tb->page_nr[0] == -1u ? -1 :
           ((tb_page_addr_t)tb->page_nr[0] << TARGET_PAGE_BITS) |
           (tb->pc & ~TARGET_PAGE_MASK);
"""),
("""    return tb->page_addr[1];
""", """    return tb->page_nr[1] == -1u ? -1 :
           (tb_page_addr_t)tb->page_nr[1] << TARGET_PAGE_BITS;
"""),
("""    tb->page_addr[0] = addr;
""", """    tb->page_nr[0] = addr >> TARGET_PAGE_BITS;
"""),
("""    tb->page_addr[1] = addr;
""", """    tb->page_nr[1] = addr >> TARGET_PAGE_BITS;
"""),
])
sub("accel/tcg/monitor.c", [("""    if (tb->page_addr[1] != -1) {
""", """    if (tb->page_nr[1] != -1u) {
""")])
sub("accel/tcg/tb-maint.c", [
("""#define TB_FOR_EACH_TAGGED(head, tb, n, field)                          \\
    for (n = (head) & 1, tb = (TranslationBlock *)((head) & ~1);        \\
         tb; tb = (TranslationBlock *)tb->field[n], n = (uintptr_t)tb & 1, \\
             tb = (TranslationBlock *)((uintptr_t)tb & ~1))
""", """#define TB_FOR_EACH_TAGGED(head, tb, n, field)                          \\
    for (n = (head) & 1, tb = tb_from_ref(head);                        \\
         tb; tb = tb_next_ref(tb->field[n], &n))

static inline TranslationBlock *tb_next_ref(uint32_t ref, int *n)
{
    *n = ref & 1;
    return tb_from_ref(ref);
}
"""),
("""    uint32_t link_id;           /* see tb_link_page_id() */
    /* list of TBs intersecting this ram page */
    uintptr_t first_tb;
""", """    uint32_t link_id;           /* see tb_link_page_id() */
    /* list of TBs intersecting this ram page */
    uint32_t first_tb;
"""),
("""            pd[i].first_tb = (uintptr_t)NULL;
""", """            pd[i].first_tb = 0;
"""),
("""    p->first_tb = (uintptr_t)tb | n;
""", """    p->first_tb = tb_to_ref(tb, n);
"""),
("""        tlb_protect_code(tb->page_addr[n] & TARGET_PAGE_MASK);
""", """        tlb_protect_code((n ? tb_page_addr1(tb) : tb_page_addr0(tb)) &
                         TARGET_PAGE_MASK);
"""),
("""    TranslationBlock *tb1;
    uintptr_t *pprev;
""", """    TranslationBlock *tb1;
    uint32_t *pprev;
"""),
("""    uintptr_t ptr, ptr_locked;
    TranslationBlock *dest;
    TranslationBlock *tb;
    uintptr_t *pprev;
""", """    uint32_t ptr, ptr_locked;
    TranslationBlock *dest;
    TranslationBlock *tb;
    uint32_t *pprev;
"""),
("""    dest = (TranslationBlock *)(ptr & ~1);
""", """    dest = tb_from_ref(ptr);
"""),
("""        qatomic_and(&tb->jmp_dest[n], (uintptr_t)NULL | 1);
""", """        qatomic_and(&tb->jmp_dest[n], 1);
"""),
("""    dest->jmp_list_head = (uintptr_t)NULL;
""", """    dest->jmp_list_head = 0;
"""),
])
sub("accel/tcg/translate-all.c", [
("""    tb->jmp_list_head = (uintptr_t)NULL;
    tb->jmp_list_next[0] = (uintptr_t)NULL;
    tb->jmp_list_next[1] = (uintptr_t)NULL;
    tb->jmp_dest[0] = (uintptr_t)NULL;
    tb->jmp_dest[1] = (uintptr_t)NULL;
""", """    tb->jmp_list_head = 0;
    tb->jmp_list_next[0] = 0;
    tb->jmp_list_next[1] = 0;
    tb->jmp_dest[0] = 0;
    tb->jmp_dest[1] = 0;
"""),
])
sub("accel/tcg/cpu-exec.c", [
("""                      cpu->cpu_index, tb->tc.ptr, tb->cs_base, pc,
""", """                      cpu->cpu_index, tb->tc.ptr, (uint64_t)tb->cs_base, pc,
"""),
("""    /*
     * Get the rx view of the structure, from which we find the
     * executable code address, and tb_target_set_jmp_target can
     * produce a pc-relative displacement to jmp_target_addr[n].
     */
    const TranslationBlock *c_tb = tcg_splitwx_to_rx(tb);
    uintptr_t offset = tb->jmp_insn_offset[n];
""", """    uintptr_t offset = tb->jmp_insn_offset[n];
"""),
("""    tb->jmp_target_addr[n] = addr;
    tb_target_set_jmp_target(c_tb, n, jmp_rx, jmp_rw);
""", """    qatomic_set((int32_t *)jmp_rw, addr - (jmp_rx + 4));
"""),
("""    uintptr_t old;

    qemu_thread_jit_write();
""", """    uint32_t old;

    qemu_thread_jit_write();
"""),
("""    old = qatomic_cmpxchg(&tb->jmp_dest[n], (uintptr_t)NULL,
                          (uintptr_t)tb_next);
""", """    old = qatomic_cmpxchg(&tb->jmp_dest[n], 0, tb_to_ref(tb_next, 0));
"""),
("""    tb_next->jmp_list_head = (uintptr_t)tb | n;
""", """    tb_next->jmp_list_head = tb_to_ref(tb, n);
"""),
])
sub("tcg/region.c", [
("""static uint32_t *tb_index;
""", """static uint32_t *tb_index;
char *tcg_tb_base;
"""),
("""    tb_index = g_new0(uint32_t, (region.total_size >> TB_INDEX_BITS) + 1);
""", """    tb_index = g_new0(uint32_t, (region.total_size >> TB_INDEX_BITS) + 1);
    tcg_tb_base = region.start_aligned;
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# 2. Operations
# ---------------------------------------------------------------------------------------------------------------------
sub("include/tcg/tcg-opc.h", [("""DEF(goto_page, 0, 0, 5, TCG_OPF_BB_EXIT | TCG_OPF_BB_END | TCG_OPF_NOT_PRESENT)
""", """DEF(goto_page, 0, 0, 5, TCG_OPF_BB_EXIT | TCG_OPF_BB_END | TCG_OPF_NOT_PRESENT)
DEF(exit_page, 0, 0, 2, TCG_OPF_BB_EXIT | TCG_OPF_BB_END | TCG_OPF_NOT_PRESENT)
""")])
sub("include/tcg/tcg-op-common.h", [("""/*
 * tcg_gen_goto_page() - a direct jump to another page
""", """/*
 * As tcg_gen_exit_tb() for exit @idx of the current block, and the program
 * counter of the guest (see tcg_guest_pc_ofs) gets the lower bits @ofs.
 */
void tcg_gen_exit_page(unsigned idx, int ofs);
/*
 * tcg_gen_goto_page() - a direct jump to another page
""")])
sub("tcg/tcg-op.c", [("""void tcg_gen_goto_page(int how, intptr_t link_ofs, intptr_t pc_ofs,
""", """void tcg_gen_exit_page(unsigned idx, int ofs)
{
    TCGOp *op = tcg_emit_op(INDEX_op_exit_page, 2);

    op->args[0] = ofs;
    op->args[1] = idx;
}

void tcg_gen_goto_page(int how, intptr_t link_ofs, intptr_t pc_ofs,
""")])
sub("tcg/optimize.c", [("""        case INDEX_op_goto_page:
""", """        case INDEX_op_goto_page:
        case INDEX_op_exit_page:
""")])
sub("include/tcg/tcg.h", [("""#define TB_LINK_DISP 12
""", """#define TB_LINK_DISP 12
/* The offset of the guest's program counter in env */
extern const intptr_t tcg_guest_pc_ofs;
/* The slow path of memory accesses, see tcg_out_x86_slow_rec() */
void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                         uint8_t (*vregs)[32]);
""")])
sub("tcg/tcg.c", [
("""    case INDEX_op_goto_page:
    case INDEX_op_qemu_ld_i32:
""", """    case INDEX_op_goto_page:
    case INDEX_op_exit_page:
    case INDEX_op_qemu_ld_i32:
"""),
("""        case INDEX_op_goto_page:
            /* Unconditional branches; everything following is dead.  */
""", """        case INDEX_op_goto_page:
        case INDEX_op_exit_page:
            /* Unconditional branches; everything following is dead.  */
"""),
("""static void tcg_out_goto_tb(TCGContext *s, int which);
""", """static void tcg_out_goto_tb(TCGContext *s, int which);
static void tcg_out_exit_page(TCGContext *s, int ofs, int n);
"""),
("""    return (uintptr_t)tcg_splitwx_to_rx(&s->gen_tb->jmp_target_addr[which]);
""", """    g_assert_not_reached();
"""),
("""    tb->page2_skip = 0;
""", """    tb->page2_skip = 0;
    tb->page_exits = 0;
"""),
("""    tb = (void *)ROUND_UP((uintptr_t)s->cold_gen_ptr, 32);
""", """    tb = (void *)ROUND_UP((uintptr_t)s->cold_gen_ptr, 8);
"""),
("""    s->code_ptr = s->code_gen_ptr;
    s->code_buf = s->code_gen_ptr;
    s->data_gen_ptr = NULL;

#ifndef CONFIG_TCG_INTERPRETER
""", """    s->code_ptr = s->code_gen_ptr;
    s->code_buf = s->code_gen_ptr;
    s->data_gen_ptr = NULL;

    tcg_out_extern_table(s);

#ifndef CONFIG_TCG_INTERPRETER
"""),
])
s = open(ROOT + "tcg/tcg.c").read()
i = s.index("        case INDEX_op_goto_tb:\n            ", s.index("int tcg_gen_code(TCGContext *s, TranslationBlock *tb, uint64_t pc_start)"))
s = s[:i] + """        case INDEX_op_exit_page:
            tcg_debug_assert(s->in_cold);
            tcg_out_exit_page(s, op->args[0], op->args[1]);
            tcg_out_section(s, false);
            break;
""" + s[i:]
open(ROOT + "tcg/tcg.c", "w").write(s)

# ---------------------------------------------------------------------------------------------------------------------
# 3. The code
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""static const tcg_insn_unit *tcg_link_miss;
""", """static const tcg_insn_unit *tcg_link_miss;
static const tcg_insn_unit *tcg_exit_stub, *tcg_link_stub, *x86_slow_stub;
"""),
# only numbers
("""static void tcg_out_movi_int(TCGContext *s, TCGType type,
""", """/* The address of something in the code buffer */
static void tcg_out_lea_code(TCGContext *s, TCGReg ret, const void *p)
{
    tcg_out_opc(s, OPC_LEA | P_REXW, ret, 0, 0);
    tcg_out8(s, (LOWREGMASK(ret) << 3) | 5);
    tcg_out32(s, tcg_pcrel_diff(s, p) - 4);
}

static void tcg_out_movi_int(TCGContext *s, TCGType type,
"""),
("""static void tcg_out_branch(TCGContext *s, int call, const tcg_insn_unit *dest)
{
    intptr_t disp = tcg_pcrel_diff(s, dest) - 5;

    if (disp == (int32_t)disp) {
        tcg_out_opc(s, call ? OPC_CALL_Jz : OPC_JMP_long, 0, 0, 0);
        tcg_out32(s, disp);
    } else {
        /* rip-relative addressing into the constant pool.
           This is 6 + 8 = 14 bytes, as compared to using an
           immediate load 10 + 6 = 16 bytes, plus we may
           be able to re-use the pool constant for more calls.  */
        tcg_out_opc(s, OPC_GRP5, 0, 0, 0);
        tcg_out8(s, (call ? EXT5_CALLN_Ev : EXT5_JMPN_Ev) << 3 | 5);
        new_pool_label(s, (uintptr_t)dest, R_386_PC32, s->code_ptr, -4);
        tcg_out32(s, 0);
    }
}
""", """/*
 * Functions of the emulator that generated code calls: a table of pointers at
 * the start of the code buffer.
 */
#define X86_EXTERN_MAX   4096
#define X86_EXTERN_HASH  (4 * X86_EXTERN_MAX)
static const void **x86_extern;
static unsigned x86_nb_extern;
static uint16_t x86_extern_hash[X86_EXTERN_HASH];  /* index + 1 */
static QemuSpin x86_extern_lock;

static void tcg_out_extern_table(TCGContext *s)
{
    x86_extern = (void *)QEMU_ALIGN_PTR_UP(s->code_ptr, 64);
    s->code_ptr = (void *)&x86_extern[X86_EXTERN_MAX];
    s->code_buf = s->code_ptr;
}

static unsigned x86_extern_index(const void *fn)
{
    uint32_t h0 = ((uintptr_t)fn * 0x9e3779b97f4a7c15ull) >> 40, h;
    unsigned i;

    for (h = h0 % X86_EXTERN_HASH; (i = qatomic_load_acquire(&x86_extern_hash[h]));
         h = (h + 1) % X86_EXTERN_HASH) {
        if (x86_extern[i - 1] == fn) {
            return i - 1;
        }
    }
    qemu_spin_lock(&x86_extern_lock);
    for (h = h0 % X86_EXTERN_HASH; (i = x86_extern_hash[h]);
         h = (h + 1) % X86_EXTERN_HASH) {
        if (x86_extern[i - 1] == fn) {
            goto found;
        }
    }
    g_assert(x86_nb_extern < X86_EXTERN_MAX);
    x86_extern[x86_nb_extern++] = fn;
    i = x86_nb_extern;
    qatomic_store_release(&x86_extern_hash[h], i);
 found:
    qemu_spin_unlock(&x86_extern_lock);
    return i - 1;
}

static void tcg_out_branch(TCGContext *s, int call, const tcg_insn_unit *dest)
{
    if (in_code_gen_buffer((const char *)dest - tcg_splitwx_diff)) {
        intptr_t disp = tcg_pcrel_diff(s, dest) - 5;

        tcg_out_opc(s, call ? OPC_CALL_Jz : OPC_JMP_long, 0, 0, 0);
        tcg_out32(s, disp);
    } else {
        const void **p = &x86_extern[x86_extern_index(dest)];

        tcg_out_opc(s, OPC_GRP5, 0, 0, 0);
        tcg_out8(s, (call ? EXT5_CALLN_Ev : EXT5_JMPN_Ev) << 3 | 5);
        tcg_out32(s, tcg_pcrel_diff(s, tcg_splitwx_to_rx(p)) - 4);
    }
}
"""),
("""    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_L1, (uintptr_t)tcg_code_gen_epilogue);
    tgen_arithr(s, ARITH_ADD + P_REXW, TCG_REG_EAX, TCG_REG_L1);
""", """    tcg_out_lea_code(s, TCG_REG_L1, tcg_code_gen_epilogue);
    tgen_arithr(s, ARITH_ADD + P_REXW, TCG_REG_EAX, TCG_REG_L1);
"""),
("""        tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_EAX, a0);
        tcg_out_jmp(s, tb_ret_addr);
""", """        tcg_out_lea_code(s, TCG_REG_EAX, (void *)a0);
        tcg_out_jmp(s, tb_ret_addr);
"""),
("""    tcg_out_movi(s, TCG_TYPE_PTR, t2, (uintptr_t)tcg_code_gen_epilogue);
""", """    tcg_out_lea_code(s, t2, tcg_code_gen_epilogue);
"""),
# exits
("""static void tcg_out_goto_page(TCGContext *s, const TCGArg *args)
{
    uintptr_t tb = (uintptr_t)tcg_splitwx_to_rx((void *)s->gen_tb);
    int n = args[0] & 1,""", """/*
 * A call to one of the exit stubs, see tcg_out_exit_stubs(): 12 bits offset in
 * the page, 4 bits number of the exit, 16 bits distance from the structure.
 */
static void tcg_out_exit_data(TCGContext *s, const tcg_insn_unit *stub,
                              int ofs, int n)
{
    ptrdiff_t dist;

    tcg_debug_assert(s->in_cold);
    tcg_out_branch(s, 1, stub);
    dist = (char *)s->code_ptr - (char *)s->gen_tb;
    if (dist > UINT16_MAX) {
        /* Try again with fewer instructions. */
        tcg_raise_tb_overflow(s);
    }
    tcg_out32(s, ofs | n << 12 | (uint32_t)dist << 16);
}

static void tcg_out_exit_page(TCGContext *s, int ofs, int n)
{
    tcg_out_exit_data(s, tcg_exit_stub, ofs, n);
}

/*
 * Leave the block by way of tcg_exit_stub or (still in generated code)
 * tcg_link_stub.  Falls through to tcg_link_miss.
 */
static void tcg_out_exit_stubs(TCGContext *s)
{
    for (int link = 0; link < 2; link++) {
        TCGReg tb = link ? TCG_REG_RDX : TCG_REG_RAX;

        if (link) {
            tcg_link_stub = tcg_splitwx_to_rx(s->code_ptr);
        } else {
            tcg_exit_stub = tcg_splitwx_to_rx(s->code_ptr);
        }
        tcg_out_pop(s, tb);
        tcg_out_ld(s, TCG_TYPE_I32, TCG_REG_RCX, tb, 0);
        tcg_out_mov(s, TCG_TYPE_I32, TCG_REG_R8, TCG_REG_RCX);
        tcg_out_shifti(s, SHIFT_SHR, TCG_REG_R8, 16);
        tgen_arithr(s, ARITH_SUB + P_REXW, tb, TCG_REG_R8);
        tcg_out_mov(s, TCG_TYPE_I32, TCG_REG_R8, TCG_REG_RCX);
        tgen_arithi(s, ARITH_AND, TCG_REG_R8, TB_LINK_LOW, 0);
        tcg_out_shifti(s, SHIFT_SHR, TCG_REG_RCX, 12);
        tgen_arithi(s, ARITH_AND, TCG_REG_RCX, TB_EXIT_MASK, 0);
        tgen_arithr(s, ARITH_ADD + P_REXW, tb, TCG_REG_RCX);
        tcg_out_ld(s, TCG_TYPE_I64, TCG_REG_R10, TCG_AREG0, tcg_guest_pc_ofs);
        tgen_arithi(s, ARITH_AND + P_REXW, TCG_REG_R10,
                    -(1 << TB_JC_PAGE_SHIFT), 0);
        tgen_arithr(s, ARITH_ADD + P_REXW, TCG_REG_R10, TCG_REG_R8);
        tcg_out_st(s, TCG_TYPE_I64, TCG_REG_R10, TCG_AREG0, tcg_guest_pc_ofs);
        if (!link) {
            tcg_out_jmp(s, tb_ret_addr);
        }
    }
}

static void tcg_out_goto_page(TCGContext *s, const TCGArg *args)
{
    int n = args[0] & 1,"""),
("""    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_ADD, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, ofs - TB_LINK_LOW);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_EDX, tb | n);
    tcg_out_jmp(s, tcg_link_miss);
""", """    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_exit_data(s, tcg_link_stub, ofs, n);
    s->gen_tb->page_exits |= 1 << n;
"""),
("""static void tcg_out_page2_check(TCGContext *s, const TCGArg *args)
{
    uintptr_t tb = (uintptr_t)tcg_splitwx_to_rx((void *)s->gen_tb);
""", """static void tcg_out_page2_check(TCGContext *s, const TCGArg *args)
{
"""),
("""    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_AND, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, -(1 << TB_JC_PAGE_SHIFT));
    tcg_out_modrm_offset(s, OPC_ARITH_EvIz + rexw, ARITH_OR, TCG_AREG0,
                         pc_ofs);
    tcg_out32(s, args[4]);
    tcg_out_movi(s, TCG_TYPE_PTR, TCG_REG_EDX, tb | 2);
    tcg_out_jmp(s, tcg_link_miss);
""", """    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_exit_data(s, tcg_link_stub, args[4], 2);
"""),
("""    /* patch the branch destination */
    uintptr_t addr = tb->jmp_target_addr[n];
    qatomic_set((int32_t *)jmp_rw, addr - (jmp_rx + 4));
    /* no need to flush icache explicitly */
""", """    /* See tb_set_jmp_target() */
    g_assert_not_reached();
"""),
("""    /* RDX is the parameter of tb_link_miss(). */
""", """    tcg_out_exit_stubs(s);
    /* RDX is the parameter of tb_link_miss(). */
"""),
# slow paths
("""static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

""", """/*
 * The slow path of most accesses: a call to a common routine, which returns to
 * a jump back.  Behind this jump follow the parameters.  All registers but the
 * one with the result are preserved.
 */
#define X86_SLOW_DISP8   1
#define X86_SLOW_DISP32  2
#define X86_SLOW_I64     4      /* sign extension to 64 bits */
#define X86_SLOW_VEC     8      /* the data is in a vector register */
#define X86_SLOW_ST      16
#define X86_SLOW_LAZY    32     /* a list of values to store first */

static bool tcg_out_x86_slow_rec(TCGContext *s, TCGLabelQemuLdst *l)
{
    TCGReg lo = l->datalo_reg;
    int fl = 0, n = 0;
    uint8_t *nb;

    if (l->fpu_insn || !have_avx1 ||
        ((get_memop(l->oi) & MO_SIZE) >= MO_128 && lo < TCG_REG_XMM0)) {
        return false;
    }
    fl |= !l->disp ? 0 : l->disp == (int8_t)l->disp ? X86_SLOW_DISP8 : X86_SLOW_DISP32;
    fl |= l->type == TCG_TYPE_I64 ? X86_SLOW_I64 : 0;
    fl |= lo >= TCG_REG_XMM0 ? X86_SLOW_VEC : 0;
    fl |= l->is_ld ? 0 : X86_SLOW_ST;
    fl |= l->nb_lazy ? X86_SLOW_LAZY : 0;

    tcg_out_branch(s, 1, x86_slow_stub);
    tcg_out_jmp(s, l->raddr);
    tcg_debug_assert(l->oi == (uint16_t)l->oi);
    tcg_out16(s, l->oi);
    tcg_out8(s, l->addr_reg | (lo & 15) << 4);
    tcg_out8(s, fl);
    if (fl & X86_SLOW_DISP8) {
        tcg_out8(s, l->disp);
    } else if (fl & X86_SLOW_DISP32) {
        tcg_out32(s, l->disp);
    }
    if (!l->nb_lazy) {
        return true;
    }
    /*
     * Number of entries; each has: offset in env (16 bits), register, or
     * 0x80 and 4 bytes value, + type << 5: 32, 64, 128, 256 bits
     */
    nb = s->code_ptr++;
    for (int i = 0; i < l->nb_lazy; i++) {
        const struct TCGLazy *z = &l->lazy[i];
        TCGTemp *ts = &s->temps[z->temp];
        int type = ts->type == TCG_TYPE_I32 ? 0 : ts->type == TCG_TYPE_I64 ? 1 :
                   ts->type == TCG_TYPE_V128 ? 2 : 3;

        tcg_debug_assert(ts->mem_offset == (int16_t)ts->mem_offset);
        tcg_debug_assert(ts->type != TCG_TYPE_V64);
        n++;
        tcg_out16(s, ts->mem_offset);
        if (z->reg >= 0) {
            tcg_out8(s, z->reg | type << 5);
        } else if (type == 0 || z->val == (int32_t)z->val) {
            tcg_out8(s, 0x80 | type << 5);
            tcg_out32(s, z->val);
        } else {
            tcg_out8(s, 0x80);
            tcg_out32(s, z->val);
            n++;
            tcg_out16(s, ts->mem_offset + 4);
            tcg_out8(s, 0x80);
            tcg_out32(s, z->val >> 32);
        }
    }
    *nb = n;
    return true;
}

static void tcg_out_pins(TCGContext *s, bool is_ld, TCGRegSet which);

static void tcg_out_x86_slow_stub(TCGContext *s)
{
    const int vec_size = 16 * 32;
    /* the registers and the return address */
    const int size = vec_size + 16 * 8 + 8;

    x86_slow_stub = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
    for (int r = 15; r >= 0; r--) {
        tcg_out_push(s, r);
    }
    tcg_out_move_sp(s, -vec_size);
    for (int i = 0; i < 16; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, i * 32);
    }
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_ld(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[1], TCG_REG_ESP, size - 8);
    tcg_out_modrm_offset(s, OPC_LEA + P_REXW, tcg_target_call_iarg_regs[2],
                         TCG_REG_ESP, vec_size);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[3], TCG_REG_ESP);
    tcg_out_modrm_offset(s, OPC_LEA + P_REXW, TCG_REG_EAX, TCG_REG_ESP, size);
    tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_EAX, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
    tcg_out_branch(s, 1, (const tcg_insn_unit *)tcg_x86_slow_access);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_move_sp(s, -size);
    for (int i = 0; i < 16; i++) {
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx | P_VEXL, TCG_REG_XMM0 + i,
                                 0, TCG_REG_ESP, i * 32);
    }
    tcg_out_move_sp(s, vec_size);
    for (int r = 0; r < 16; r++) {
        if (r == TCG_REG_ESP) {
            tcg_out_move_sp(s, 8);
        } else {
            tcg_out_pop(s, r);
        }
    }
    tcg_out_opc(s, OPC_RET, 0, 0, 0);
}

static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

"""),
("""        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
""", """        tcg_out_jmp(s, l->raddr);
        return true;
    }
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /* The thunk leaves the value on the stack. */
"""),
("""    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /*
         * A page fault has to come before""", """    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_retry(s, l);
    if (tcg_out_x86_slow_rec(s, l)) {
        return true;
    }
    tcg_out_x86_lazy(s, l);

    if (l->fpu_insn) {
        /*
         * A page fault has to come before"""),
("""static void tcg_out_ldst_thunks(TCGContext *s)
{
""", """static void tcg_out_ldst_thunks(TCGContext *s)
{
    tcg_out_x86_slow_stub(s);
"""),
])
# no lea for plain numbers
s = open(ROOT + "tcg/i386/tcg-target.c.inc").read()
i = s.index("    /* Try a 7 byte pc-relative lea before the 10 byte movq.  */\n")
j = s.index("    }\n", i) + 6
s = s[:i] + s[j:]
i = s.index("static void tcg_out_movi_int(TCGContext *s, TCGType type,\n")
j = s.index("\n}\n", i)
assert s[i:j].count("    tcg_target_long diff;\n") == 1
s = s[:i] + s[i:j].replace("    tcg_target_long diff;\n", "") + s[j:]
open(ROOT + "tcg/i386/tcg-target.c.inc", "w").write(s)

s = open(ROOT + "accel/tcg/cputlb.c").read()
s += """
#if defined(TARGET_X86_64) && defined(__x86_64__)
/*
 * The slow path of an access in generated code.  @rec: where it goes on, a
 * jump with 5 bytes, and then what is to be done, see tcg_out_x86_slow_rec().
 * @regs and @vregs are the registers.
 */
void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
                         uint8_t (*vregs)[32])
{
    uintptr_t ra = (uintptr_t)rec + 5 + (int32_t)ldl_he_p(rec + 1);
    MemOpIdx oi = lduw_he_p(rec + 5);
    MemOp mop = get_memop(oi);
    int data = rec[7] >> 4, fl = rec[8];
    uint64_t addr = regs[rec[7] & 15], val;

    rec += 9;
    if (fl & 1) {
        addr += (int8_t)*rec++;
    } else if (fl & 2) {
        addr += (int32_t)ldl_he_p(rec);
        rec += 4;
    }
    if (fl & 32) {
        /* An exception must find the current values. */
        for (int n = *rec++; n; n--) {
            char *to = (char *)env + lduw_he_p(rec);
            int r = rec[2], type = (r >> 5) & 3;

            rec += 3;
            if (r & 0x80) {
                int32_t v = ldl_he_p(rec);

                rec += 4;
                if (type) {
                    *(uint64_t *)to = (int64_t)v;
                } else {
                    *(uint32_t *)to = v;
                }
            } else if (type >= 2) {
                memcpy(to, vregs[r & 15], 8 << (type - 1));
            } else if (type) {
                *(uint64_t *)to = regs[r & 15];
            } else {
                *(uint32_t *)to = regs[r & 15];
            }
        }
    }

    if (fl & 8) {
        /* The helpers need an aligned buffer. */
        uint8_t buf[32] __attribute__((aligned(32))) = { 0 };

        if (fl & 16) {
            memcpy(buf, vregs[data], 32);
            helper_stv_mmu(env, addr, buf, oi, ra);
        } else {
            helper_ldv_mmu(env, addr, buf, oi, ra);
            memcpy(vregs[data], buf, 32);
        }
        return;
    }
    if (fl & 16) {
        val = regs[data];
        switch (mop & MO_SIZE) {
        case MO_8:
            helper_stb_mmu(env, addr, val, oi, ra);
            break;
        case MO_16:
            helper_stw_mmu(env, addr, val, oi, ra);
            break;
        case MO_32:
            helper_stl_mmu(env, addr, val, oi, ra);
            break;
        default:
            helper_stq_mmu(env, addr, val, oi, ra);
            break;
        }
        return;
    }
    switch (mop & MO_SSIZE) {
    case MO_UB:
        val = (uint8_t)helper_ldub_mmu(env, addr, oi, ra);
        break;
    case MO_SB:
        val = (int8_t)helper_ldub_mmu(env, addr, oi, ra);
        break;
    case MO_UW:
        val = (uint16_t)helper_lduw_mmu(env, addr, oi, ra);
        break;
    case MO_SW:
        val = (int16_t)helper_lduw_mmu(env, addr, oi, ra);
        break;
    case MO_UL:
        val = (uint32_t)helper_ldul_mmu(env, addr, oi, ra);
        break;
    case MO_SL:
        val = (int32_t)helper_ldul_mmu(env, addr, oi, ra);
        break;
    default:
        val = helper_ldq_mmu(env, addr, oi, ra);
        break;
    }
    if (!(fl & 4)) {
        /* As with every operation with 32 bits */
        val = (uint32_t)val;
    }
    regs[data] = val;
}
#endif
"""
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("tiny: accel/tcg/cputlb.c OK")

# ---------------------------------------------------------------------------------------------------------------------
# 4. The guest
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/tcg/translate.c", [("""            tcg_gen_goto_tb(tb_num);
        }
        gen_pcrel_tl(s, cpu_eip, new_pc);
        s->eip_page_only = page_only;
        tcg_gen_exit_tb(s->base.tb, tb_num);
""", """            tcg_gen_goto_tb(tb_num);
        }
        s->eip_page_only = page_only;
        tcg_gen_exit_page(tb_num, new_pc & ~TARGET_PAGE_MASK);
"""),
("""void tcg_x86_init(void)
{
""", """const intptr_t tcg_guest_pc_ofs = offsetof(CPUX86State, eip);

void tcg_x86_init(void)
{
""")])
