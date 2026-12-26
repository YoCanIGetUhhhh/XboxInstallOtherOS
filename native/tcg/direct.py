#!/usr/bin/env python3
"""direct.py <qemu-src> (last step): simple code goes straight from the guest to the host, without operations of TCG.

97 % of the blocks that a big web page runs have only moves, additions, comparisons, jumps and calls.  direct.c.inc
makes them in one pass, about ten times as fast as TCG, and with about a quarter fewer instructions: an instruction of
the guest is mostly one of the host, with other registers.  Everything else stays with TCG.

UWP_DIRECT=0 in the environment switches it off.
"""
import os
import shutil
import sys

ROOT = sys.argv[1].rstrip("/") + "/"
HERE = os.path.dirname(os.path.abspath(__file__)) + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("direct.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("direct: %s OK" % path)


shutil.copy(HERE + "direct.c.inc", ROOT + "tcg/direct.c.inc")

sub("include/exec/translation-block.h", [(
"""    uint16_t jmp_insn_offset[2];  /* offset of direct jump insn */
""", """    int32_t jmp_insn_offset[2];   /* offset of direct jump insn */
""")])

s = open(ROOT + "include/tcg/tcg.h").read()
i = s.rindex("#endif /* TCG_H */")
s = s[:i] + r'''/* For tcg/direct.c.inc: where a x86 guest has its registers, and the numbers of the kinds of flags */
typedef struct TCGDirectEnv {
    intptr_t regs, eip, cc_dst, cc_src, cc_op, fs_base, gs_base, xmm, xmm_size;
    int cc_eflags, cc_addb, cc_subb, cc_logicb, cc_shlb, cc_sarb, cc_mulb, cc_incb, cc_decb;
} TCGDirectEnv;

/* A block for tcg_direct_gen() */
typedef struct TCGDirect {
    const TCGDirectEnv *env;
    CPUState *cpu;
    uint64_t pc;
    const uint8_t *code;        /* up to the end of the page */
    int max_insns;
    int mmu_idx;
    int slot;                   /* see tb_jc_slot() */
    uint32_t cc_op;             /* env->cc_op: how the flags of the block before are in memory now */
    intptr_t jc_ofs, link_ofs;
    bool popcnt, lzcnt, bmi1;
    bool no_group;              /* CF_NO_GROUP: each access has a check of its own */
    bool code32;                /* 32 bit code, all segments but FS and GS start at 0 */
    bool no_sse;
    /* Are the flags overwritten at @pc before something reads them? */
    bool (*flags_dead)(const struct TCGDirect *d, uint64_t pc);
} TCGDirect;

int tcg_direct_gen(TCGContext *s, const TCGDirect *d);
/* The target tries to make a block with this; 0: not possible, or as tcg_gen_code() */
extern int (*tcg_direct_code)(CPUState *cpu, TranslationBlock *tb, vaddr pc,
                              void *host_pc, int max_insns);
extern unsigned tcg_direct_blocks;

''' + s[i:]
open(ROOT + "include/tcg/tcg.h", "w").write(s)
print("direct: include/tcg/tcg.h OK")

sub("tcg/tcg.c", [(
"""    const tcg_insn_unit *raddr;   /* addr of the next IR of qemu_ld/st IR */
""", """    const tcg_insn_unit *raddr;   /* addr of the next IR of qemu_ld/st IR */
    /* Code for the slow path only: before a store, after a load; and before everything else */
    uint8_t nb_extra, extra[23];
    uint8_t nb_pre, pre[47];
""")])
s = open(ROOT + "tcg/tcg.c").read()
s += r'''
int (*tcg_direct_code)(CPUState *cpu, TranslationBlock *tb, vaddr pc, void *host_pc, int max_insns);
unsigned tcg_direct_blocks;

#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
#include "direct.c.inc"
#else
int tcg_direct_gen(TCGContext *s, const TCGDirect *d)
{
    return 0;
}
#endif
'''
open(ROOT + "tcg/tcg.c", "w").write(s)

sub("tcg/i386/tcg-target.c.inc", [
("""    tcg_debug_assert(l->oi == (uint16_t)l->oi);
    tcg_out16(s, l->oi);
""", """    tcg_debug_assert(l->oi < X86_SLOW_EXTRA);
    tcg_out16(s, l->oi | (l->nb_extra && l->is_ld ? X86_SLOW_EXTRA : 0));
"""),
("""    if (!l->nb_lazy) {
        return true;
    }
    /*
     * Number of entries; each has: offset in env (16 bits), register, or
""", """    if (!l->nb_lazy) {
        tcg_out_x86_slow_extra(s, l);
        return true;
    }
    /*
     * Number of entries; each has: offset in env (16 bits), register, or
"""),
("""    *nb = n;
    return true;
}
""", """    *nb = n;
    tcg_out_x86_slow_extra(s, l);
    return true;
}
"""),
("""static bool tcg_out_x86_slow_rec(TCGContext *s, TCGLabelQemuLdst *l, tcg_insn_unit **fill)
{
""", """/* First of all: the flags of the guest are not in memory yet. */
static void tcg_out_x86_slow_pre(TCGContext *s, TCGLabelQemuLdst *l)
{
    memcpy(s->code_ptr, l->pre, l->nb_pre);
    s->code_ptr += l->nb_pre;
}

/* Behind the record: what is left to do with the value that has been loaded */
static void tcg_out_x86_slow_extra(TCGContext *s, TCGLabelQemuLdst *l)
{
    if (l->nb_extra && l->is_ld) {
        memcpy(s->code_ptr, l->extra, l->nb_extra);
        s->code_ptr += l->nb_extra;
        tcg_out_jmp(s, l->raddr);
    }
}

static bool tcg_out_x86_slow_rec(TCGContext *s, TCGLabelQemuLdst *l, tcg_insn_unit **fill)
{
"""),
("""static bool tcg_out_qemu_st_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
""", """static bool tcg_out_qemu_st_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_slow_pre(s, l);
    if (l->nb_extra) {
        memcpy(s->code_ptr, l->extra, l->nb_extra);
        s->code_ptr += l->nb_extra;
    }
"""),
("""static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
""", """static bool tcg_out_qemu_ld_slow_path(TCGContext *s, TCGLabelQemuLdst *l)
{
    MemOp opc = get_memop(l->oi);
    TCGReg lo = l->datalo_reg;

    tcg_out_ldst_patch_labels(s, l);
    tcg_out_x86_slow_pre(s, l);
"""),
])

sub("include/tcg/tcg.h", [("""#define X86_SLOW_CC_GUESS   0xffff
""", """#define X86_SLOW_CC_GUESS   0xffff
/* Added to the MemOpIdx in a record: behind the record is code, which goes on after the load */
#define X86_SLOW_EXTRA      0x8000
""")])

sub("accel/tcg/cputlb.c", [
("""    MemOpIdx oi = lduw_he_p(rec + 5);
    MemOp mop = get_memop(oi);
    int data = rec[7] >> 4, fl = rec[8];
""", """    bool extra = lduw_he_p(rec + 5) & X86_SLOW_EXTRA;
    MemOpIdx oi = lduw_he_p(rec + 5) & (X86_SLOW_EXTRA - 1);
    MemOp mop = get_memop(oi);
    int data = rec[7] >> 4, fl = rec[8];
"""),
("""        /* As with every operation with 32 bits */
        val = (uint32_t)val;
    }
    regs[data] = val;
""", """        /* As with every operation with 32 bits */
        val = (uint32_t)val;
    }
    regs[data] = val;
    if (extra) {
        regs[16] = (uintptr_t)rec;          /* the return address */
    }
"""),
])

sub("accel/tcg/translate-all.c", [("""    tcg_func_start(tcg_ctx);

    CPUState *cs = env_cpu(env);
""", """    CPUState *cs = env_cpu(env);

    if (tcg_direct_code && host_pc) {
        ret = tcg_direct_code(cs, tb, pc, host_pc, *max_insns);
        if (ret) {
            *max_insns = tb->icount;
            qatomic_inc(&tcg_direct_blocks);
            return ret;
        }
    }
    tcg_func_start(tcg_ctx);

""")])

sub("tcg/store.c.inc", [
# Blocks that were made the other way are not used after a change of the switch.
("    uint64_t w[3] = { id, cpuinfo, sizeof(TranslationBlock) | (uint64_t)tcg_flat << 32 };\n",
 "    uint64_t w[3] = { id, cpuinfo, sizeof(TranslationBlock) | (uint64_t)tcg_flat << 32 |\n"
 "                                   (uint64_t)(tcg_direct_code != NULL) << 33 };\n"),
("""    fprintf(stderr, "translations: %u used from the file, %u new\\n", qatomic_read(&tcg_store_hits),
            qatomic_read(&tcg_store_misses));
""", """    fprintf(stderr, "translations: %u used from the file, %u new, %u directly\\n", qatomic_read(&tcg_store_hits),
            qatomic_read(&tcg_store_misses), qatomic_read(&tcg_direct_blocks));
"""),
])

s = open(ROOT + "target/i386/tcg/translate.c").read()
old = """static const TranslatorOps i386_tr_ops = {
"""
assert s.count(old) == 1
s = s.replace(old, r'''#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
static bool direct_flags_dead(const TCGDirect *d, uint64_t pc)
{
    FAContext c = {
        .cs = d->cpu, .pc_first = d->pc, .host_first = d->code, .code64 = !d->code32,
    };
    int64_t dist = (int32_t)(pc - d->pc);
    bool r = fa_flags_dead(&c, pc);

    /* As in fa_ask() */
    if (tcg_ctx->nb_ahead < TB_AHEAD_MAX && dist == sextract64(dist, 0, 30) &&
        dist == (int64_t)(pc - d->pc)) {
        tcg_ctx->ahead[tcg_ctx->nb_ahead++] = (uint32_t)dist << 2 | r;
    } else {
        tcg_ctx->nb_ahead = TB_AHEAD_MAX + 1;
    }
    return r;
}

/* See tcg/direct.c.inc */
static int x86_direct_code(CPUState *cpu, TranslationBlock *tb, vaddr pc,
                           void *host_pc, int max_insns)
{
    static const TCGDirectEnv direct_env = {
        .regs = offsetof(CPUX86State, regs),
        .eip = offsetof(CPUX86State, eip),
        .cc_dst = offsetof(CPUX86State, cc_dst),
        .cc_src = offsetof(CPUX86State, cc_src),
        .cc_op = offsetof(CPUX86State, cc_op),
        .fs_base = offsetof(CPUX86State, segs[R_FS].base),
        .gs_base = offsetof(CPUX86State, segs[R_GS].base),
        .xmm = offsetof(CPUX86State, xmm_regs),
        .xmm_size = sizeof(ZMMReg),
        .cc_eflags = CC_OP_EFLAGS,
        .cc_addb = CC_OP_ADDB,
        .cc_subb = CC_OP_SUBB,
        .cc_logicb = CC_OP_LOGICB,
        .cc_shlb = CC_OP_SHLB,
        .cc_sarb = CC_OP_SARB,
        .cc_mulb = CC_OP_MULB,
        .cc_incb = CC_OP_INCB,
        .cc_decb = CC_OP_DECB,
    };
    const uint32_t bad = HF_TF_MASK | HF_RF_MASK | HF_INHIBIT_IRQ_MASK | HF_MPX_EN_MASK | HF_GUEST_MASK | HF_VM_MASK;
    bool code64 = tb->flags & HF_CS64_MASK;
    CPUX86State *env = cpu_env(cpu);
    TCGDirect d = {
        .env = &direct_env, .cpu = cpu, .pc = pc, .code = host_pc, .max_insns = max_insns,
        .mmu_idx = cpu_mmu_index(cpu, false),
        .popcnt = env->features[FEAT_1_ECX] & CPUID_EXT_POPCNT,
        .lzcnt = env->features[FEAT_8000_0001_ECX] & CPUID_EXT3_ABM,
        .bmi1 = env->features[FEAT_7_0_EBX] & CPUID_7_0_EBX_BMI1,
        .no_group = tb_cflags(tb) & CF_NO_GROUP,
        .cc_op = env->cc_op,
        .code32 = !code64,
        .no_sse = (tb->flags & (HF_OSFXSR_MASK | HF_EM_MASK | HF_TS_MASK)) != HF_OSFXSR_MASK,
        .flags_dead = direct_flags_dead,
    };

    if ((tb->flags & (HF_PE_MASK | bad)) != HF_PE_MASK || (tb_cflags(tb) & ~CF_NO_GROUP) != cpu->tcg_cflags ||
        (!code64 && (tb->flags & (HF_CS32_MASK | HF_SS32_MASK | HF_ADDSEG_MASK)) != (HF_CS32_MASK | HF_SS32_MASK)) ||
        !(tb_cflags(tb) & CF_PCREL) || tb->cs_base || !tcg_flat ||
        (d.mmu_idx != 0 && d.mmu_idx != MMU_USER64_IDX && d.mmu_idx != MMU_USER32_IDX) ||
        qemu_loglevel_mask(CPU_LOG_TB_IN_ASM | CPU_LOG_TB_OP | CPU_LOG_TB_OP_OPT)) {
        return 0;
    }
    /* Only now: there are not many of them. */
    d.slot = tb_jc_slot(tb->flags);
    if (d.slot < 0) {
        return 0;
    }
    d.jc_ofs = (intptr_t)offsetof(X86CPU, parent_obj.tb_jmp_cache[d.slot]) -
               (intptr_t)offsetof(X86CPU, env);
    d.link_ofs = (intptr_t)offsetof(X86CPU, parent_obj.tb_link_page[d.slot]) -
                 (intptr_t)offsetof(X86CPU, env);
    tcg_ctx->nb_ahead = 0;
    return tcg_direct_gen(tcg_ctx, &d);
}

static bool direct_wanted(void)
{
#ifdef _WIN32
    /* getenv() does not see what the program has set after its start. */
    wchar_t v[8];

    return GetEnvironmentVariableW(L"UWP_DIRECT", v, ARRAY_SIZE(v)) != 1 || v[0] != L'0';
#else
    const char *v = getenv("UWP_DIRECT");

    return !v || strcmp(v, "0");
#endif
}
#endif

''' + old)
old = """void tcg_x86_init(void)
{
"""
assert s.count(old) == 1
s = s.replace(old, """#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
static int x86_direct_code(CPUState *cpu, TranslationBlock *tb, vaddr pc,
                           void *host_pc, int max_insns);
static bool direct_wanted(void);
#endif

void tcg_x86_init(void)
{
""")
i = s.index("void tcg_x86_init(void)\n{\n")
j = s.index("\n}\n", i)
s = s[:j] + """
#if defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)
    if (direct_wanted()) {
        tcg_direct_code = x86_direct_code;
    }
    fprintf(stderr, "direct translation: %s\\n", tcg_direct_code ? "on" : "off");
#endif""" + s[j:]
open(ROOT + "target/i386/tcg/translate.c", "w").write(s)
print("direct: target/i386/tcg/translate.c OK")
