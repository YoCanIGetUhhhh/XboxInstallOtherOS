#!/usr/bin/env python3
"""ccguess.py <qemu-src> (after store2.py): a block that begins with the flags of the block before it.

    cmp eax, edx
    ja  ...
    jb  ...         <- here begins a new block, and the flags are from another one

QEMU stores the operands of the last calculation, and which kind it was.  In a new block the kind was not known, so a
function computed all flags for each such jump.  But it is nearly always the same kind.  So the block is made for the kind
that is there when it is translated, and compares it first.  If it is not the same, the instruction starts again in the
version of the block that asks the function (bail.py); that takes about as long as before.  If this happens often, the
block is made again for the kind that is there then.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("ccguess.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("ccguess: %s OK" % path)


sub("include/tcg/tcg.h", [
("""void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
""", """/* In the record for tcg_x86_slow_access(), instead of a MemOpIdx: a block had another tb->cc_guess */
#define X86_SLOW_CC_GUESS   0xffff
void tcg_x86_slow_access(CPUArchState *env, const uint8_t *rec, uint64_t *regs,
"""),
("extern const intptr_t tcg_guest_cc_ofs;\n", "extern const intptr_t tcg_guest_cc_ofs, tcg_guest_cc_missed_ofs;\n"),
])
sub("include/exec/translation-block.h", [("""    uint8_t store_state;
""", """    uint8_t store_state;
    /* The kind of flags (cc_op) that this block was made for, if it reads the flags of the one before */
#define TB_NO_CC_GUESS      0xff
    uint8_t cc_guess;
""")])
sub("target/i386/cpu.h", [("""    /* Fields up to this point are cleared by a CPU reset */
""", """    int8_t cc_missed;           /* counts down, see tb_cc_guess_missed() */

    /* Fields up to this point are cleared by a CPU reset */
""")])
sub("tcg/i386/tcg-target-opc.h.inc", [("""DEF(x86_page2_check, 0, 0, 5, TCG_OPF_SIDE_EFFECTS | TCG_OPF_NOT_PRESENT)
""", """DEF(x86_page2_check, 0, 0, 5, TCG_OPF_SIDE_EFFECTS | TCG_OPF_NOT_PRESENT)
/* See tcg_gen_cc_guess() */
DEF(x86_cc_guess, 0, 0, 2, TCG_OPF_SIDE_EFFECTS | TCG_OPF_NOT_PRESENT)
""")])
sub("include/tcg/tcg-op-common.h", [("""void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
""", """/* At the start of a block: it goes on only if env->cc_op is @cc_op.  @pc is for tcg_bail. */
void tcg_gen_cc_guess(uint32_t cc_op, uint64_t pc);
void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
""")])
sub("tcg/tcg-op.c", [("""void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
""", """void tcg_gen_cc_guess(uint32_t cc_op, uint64_t pc)
{
    TCGOp *op = tcg_emit_op(INDEX_op_x86_cc_guess, 2);

    op->args[0] = cc_op;
    op->args[1] = pc;
}

void tcg_gen_page2_check(uint32_t id, intptr_t link_ofs, intptr_t pc_ofs,
""")])

sub("tcg/i386/tcg-target.c.inc", [
("""    case INDEX_op_x86_page2_check:
""", """    case INDEX_op_x86_cc_guess:
        tcg_out_x86_cc_guess(s, args);
        break;
    case INDEX_op_x86_page2_check:
"""),
("""/* This is always the first operation: only guest registers are in use. */
static void tcg_out_page2_check(TCGContext *s, const TCGArg *args)
""", """/* Only at the start of a block: nothing has to be stored. */
static void tcg_out_x86_cc_guess(TCGContext *s, const TCGArg *args)
{
    tcg_insn_unit *check = s->code_ptr, *miss;
    uint8_t *skip;

    tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0, tcg_guest_cc_ofs);
    tcg_out8(s, args[0]);
    tcg_out_opc(s, OPC_JCC_long + JCC_JNE, 0, 0, 0);
    miss = s->code_ptr;
    s->code_ptr += 4;

    tcg_out_section(s, true);
    tcg_patch32(miss, s->code_ptr - miss - 4);
    /* dec byte [env + cc_missed]: tb_cc_guess_missed() only sees every 16th of them. */
    tcg_out_modrm_offset(s, 0xfe, EXT5_DEC_Ev, TCG_AREG0, tcg_guest_cc_missed_ofs);
    tcg_out8(s, OPC_JCC_short + JCC_JNS);
    skip = s->code_ptr++;
    /* As in tcg_out_x86_slow_rec(): it returns to a jump, and behind that is the record. */
    tcg_out_branch(s, 1, x86_slow_stub);
    tcg_out8(s, OPC_JMP_long);
    tcg_out32(s, 6);
    tcg_out16(s, X86_SLOW_CC_GUESS);
    tcg_out32(s, check - s->code_ptr);
    *skip = s->code_ptr - skip - 1;
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_ECX, args[1]);
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_EAX, s->bail_slot);
    tcg_out_jmp(s, tcg_bail);
    tcg_out_section(s, false);
}

/* This is always the first operation: only guest registers are in use. */
static void tcg_out_page2_check(TCGContext *s, const TCGArg *args)
""")])

# ---------------------------------------------------------------------------------------------------------------------
sub("accel/tcg/cputlb.c", [("""    CPUState *cpu = env_cpu(env);
    uint64_t addr;
    MemOpIdx oi;

    if (!tcg_flat || !flat_mode(get_mmuidx(lduw_he_p(rec + 5)))) {
""", """    CPUState *cpu = env_cpu(env);
    uint64_t addr;
    MemOpIdx oi;

    if (lduw_he_p(rec + 5) == X86_SLOW_CC_GUESS) {
        env->cc_missed = 15;
        tb_cc_guess_missed((uintptr_t)rec + 7 + (int32_t)ldl_he_p(rec + 7));
        return;
    }
    if (!tcg_flat || !flat_mode(get_mmuidx(lduw_he_p(rec + 5)))) {
""")])
sub("accel/tcg/tb-internal.h", [("""void tb_note_crossing(uintptr_t ra, int check);
""", """void tb_note_crossing(uintptr_t ra, int check);
/* The block with the generated code at @ra began with other flags than tb->cc_guess. */
void tb_cc_guess_missed(uintptr_t ra);
""")])
sub("accel/tcg/translate-all.c", [
("""static TranslationBlock *tb_from_store(CPUState *cpu, vaddr pc, uint64_t cs_base,
""", """/*
 * How often a block has been made again because of the flags at its start, by a
 * hash of its place.  Those that begin with different flags stay as they are
 * after some times.
 */
#define TB_CC_GUESS_AGAIN   3
static uint8_t tb_cc_guesses[1 << 14];

static uint8_t *tb_cc_guessed(tb_page_addr_t phys_pc)
{
    return &tb_cc_guesses[phys_pc * 0x9e3779b97f4a7c15ull >> 50];
}

void tb_cc_guess_missed(uintptr_t ra)
{
    static struct {
        uint32_t ra, n;
    } seen[1024];
    unsigned i = ra * 0x9e3779b97f4a7c15ull >> 54;
    TranslationBlock *tb;
    uint8_t *times;

    if (qatomic_read(&seen[i].ra) != (uint32_t)ra) {
        qatomic_set(&seen[i].ra, (uint32_t)ra);
        qatomic_set(&seen[i].n, 0);
    }
    qatomic_set(&seen[i].n, qatomic_read(&seen[i].n) + 1);
    if (qatomic_read(&seen[i].n) != 3) {
        return;
    }
    tb = tcg_tb_lookup(ra);
    if (!tb || tb_page_addr0(tb) == -1 || tb->superseded) {
        return;
    }
    times = tb_cc_guessed(tb_page_addr0(tb));
    if (qatomic_read(times) < TB_CC_GUESS_AGAIN) {
        qatomic_set(times, qatomic_read(times) + 1);
        tb_supersede(tb);
    }
}

static TranslationBlock *tb_from_store(CPUState *cpu, vaddr pc, uint64_t cs_base,
"""),
("""        /* One with more checks was made because it needs them. */
        if (!best || tb->range_checks > best->range_checks) {
            best = tb;
        }
""", """        /*
         * One with more checks was made because it needs them.
         * The first time, a block for other flags is better than none: a loop
         * begins with those of the code in front of it.
         */
        score = tb->range_checks + 1;
        if (tb->cc_guess == TB_NO_CC_GUESS || tb->cc_guess == cpu_env(cpu)->cc_op) {
            score += 16;
        } else if (qatomic_read(tb_cc_guessed(phys_pc))) {
            continue;
        }
        if (score > best_score) {
            best = tb;
            best_score = score;
        }
"""),
(""" again:
    tcg_store_walk(""", """    int score, best_score;

 again:
    best_score = 0;
    tcg_store_walk("""),
("""    tb->range_checks = tb_crossing_checks(phys_pc);
""", """    tb->range_checks = tb_crossing_checks(phys_pc);
    tb->cc_guess = TB_NO_CC_GUESS;
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
s = open(ROOT + "target/i386/tcg/flags-ahead.c.inc").read()
a = "/* Is there a complete NOP at this address, in the same page? */\nstatic bool fa_nop(const FAContext *c, vaddr pc)\n"
if s.count(a) != 1:
    sys.exit("ccguess.py: flags-ahead.c.inc")
s = s.replace(a, """/* Does the code at @p read flags that it has not set, before the first jump that is not conditional? */
static bool fa_reads_flags(const uint8_t *p, int avail, bool code64)
{
    int need = FA_ALL;
    bool incdec = false;        /* INC and DEC keep CF: they need it if something else can read it later. */

    for (int n = 0; n < 48 && avail > 0; n++) {
        int64_t jump;
        int effect, len;

        /* fa_insn() does not know conditional jumps. */
        if ((p[0] & 0xf0) == 0x70 || (avail > 1 && p[0] == 0x0f && (p[1] & 0xf0) == 0x80)) {
            return (fa_cond[(p[p[0] == 0x0f] >> 1) & 7] & need) || (incdec && need & FA_C);
        }
        len = fa_insn(p, avail, code64, &effect, &jump);
        if (len <= 0 || effect == FA_JUMP) {
            break;
        }
        if ((effect >> FA_READ_SHIFT) & need) {
            return true;
        }
        incdec |= effect == (FA_O | FA_Z);
        need &= ~effect;
        if (!(need & FA_ALL)) {
            return false;
        }
        p += len;
        avail -= len;
    }
    return incdec && need & FA_C;
}

""" + a)
open(ROOT + "target/i386/tcg/flags-ahead.c.inc", "w").write(s)
sub("target/i386/tcg/translate.c", [
("""        tcg_ctx->bail_slot = gen_goto_eip_slot(dc);
    }
""", """        tcg_ctx->bail_slot = gen_goto_eip_slot(dc);
    }

    /* The flags of the block before: probably they are always of the same kind. */
    if (tcg_ctx->bail_slot >= 0 && dc->jmp_opt && CODE32(dc) && PE(dc) && !VM86(dc) && db->host_addr[0] &&
        fa_reads_flags(db->host_addr[0], -(db->pc_first | TARGET_PAGE_MASK), CODE64(dc))) {
        CCOp op = cpu_env(cpu)->cc_op;

        if (op < CC_OP_DYNAMIC) {
            tcg_gen_cc_guess(op, db->pc_first & ~TARGET_PAGE_MASK);
            db->tb->cc_guess = op;
            dc->cc_op = op;
            if (op >= CC_OP_SUBB && op <= CC_OP_SUBQ) {
                tcg_gen_add_tl(dc->cc_srcT, cpu_cc_dst, cpu_cc_src);
            }
        }
    }
"""),
("const intptr_t tcg_guest_cc_ofs = offsetof(CPUX86State, cc_op);\n",
 "const intptr_t tcg_guest_cc_ofs = offsetof(CPUX86State, cc_op);\n"
 "const intptr_t tcg_guest_cc_missed_ofs = offsetof(CPUX86State, cc_missed);\n"),
])
