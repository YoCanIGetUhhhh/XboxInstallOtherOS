#!/usr/bin/env python3
"""base.py <qemu-src> (after flat.py): the address of the table for reads stays in a register, R8.

The check for a read has 5 instructions then: SHRX, a read from the table, ADD, JL, and LEA if there is an offset.  The
lower 6 bits of the register are 12, the number of bits that the address has to be shifted by.  R8 is loaded each time C
code returns to generated code; C code keeps CPUNegativeOffsetState.flat_cur up to date.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("base.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("base: %s OK" % path)


sub("include/hw/core/cpu.h", [
("""    uint32_t host_fpcsr_live;   /* the host uses host_fpcsr */
    uint32_t unused[3];
} CPUNegativeOffsetState;
""", """    uint32_t host_fpcsr_live;   /* the host uses host_fpcsr */
    uint32_t unused;
    /* The table for reads in the current mode + FLAT_BASE_BIAS, see cpu_flat_mode() */
    uintptr_t flat_cur;
} CPUNegativeOffsetState;
"""),
("""struct KVMState;
struct kvm_run;
""", """/* The lower bits are the number that addresses have to be shifted by. */
#define FLAT_BASE_BIAS  12

struct KVMState;
struct kvm_run;
"""),
])
s = open(ROOT + "include/hw/core/cpu.h").read()
a = "/* The x87 unit may hold the guest's state while generated code runs. */\n"
if s.count(a) != 1:
    sys.exit("base.py: cpu.h")
# after struct CPUState is complete
b = "\nextern CPUTailQ cpus_queue;\n"
if s.count(b) != 1:
    b = "\n#define cpu_env("
    if s.count(b) != 1:
        sys.exit("base.py: cpu.h: no place for cpu_flat_mode")
s = s.replace(b, """
/* The CPU runs a user program, or the kernel: also see tcg_flat_table(). */
static inline void cpu_flat_mode(CPUState *cpu, bool user)
{
    cpu->neg.flat_cur = (uintptr_t)cpu->neg.flat[user][0] + FLAT_BASE_BIAS;
}
""" + b, 1)
open(ROOT + "include/hw/core/cpu.h", "w").write(s)

sub("target/i386/cpu.h", [("""            env->hflags = (env->hflags & ~HF_CPL_MASK) | cpl;
""", """            env->hflags = (env->hflags & ~HF_CPL_MASK) | cpl;
            cpu_flat_mode((CPUState *)(void *)env - 1 /* env_cpu() */, cpl == 3);
""")])

sub("accel/tcg/cpu-exec.c", [("""    qemu_thread_jit_execute();
    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
""", """    qemu_thread_jit_execute();
    cpu_flat_mode(cpu, (itb->flags & 3) == 3);
    ret = tcg_qemu_tb_exec(cpu_env(cpu), tb_ptr);
""")])

s = open(ROOT + "accel/tcg/cputlb.c").read()
a = """            if (i == 2 && tcg_flat) {
                cpu->neg.flat[1][0] = next->d[i].flat[0];
                cpu->neg.flat[1][1] = next->d[i].flat[1];
            }
"""
if s.count(a) != 1:
    sys.exit("base.py: cputlb.c")
s = s.replace(a, """            if (i == 2 && tcg_flat) {
                bool user = cpu->neg.flat_cur ==
                            (uintptr_t)cpu->neg.flat[1][0] + FLAT_BASE_BIAS;

                cpu->neg.flat[1][0] = next->d[i].flat[0];
                cpu->neg.flat[1][1] = next->d[i].flat[1];
                cpu_flat_mode(cpu, user);
            }
""")
open(ROOT + "accel/tcg/cputlb.c", "w").write(s)
print("base: accel/tcg/cputlb.c OK")

sub("accel/tcg/flat.c.inc", [
("""        /* The table has no place for this address. */
        jump = flat_find_jump(p + 4);
    } else {
""", """        /* The table has no place for this address. */
        jump = flat_find_jump(p + 4);
    } else if ((p[0] & 0xf8) == 0x48 && p[1] == 0x8b && (p[2] & 0xc7) == 0x44 && p[3] >> 6 == 3 &&
               p[4] == (uint8_t)-FLAT_BASE_BIAS) {
        jump = flat_find_jump(p + 5);
    } else {
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# Generated code
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/tcg.c", [
("""    allocated_regs &= ~pin_clobbered;

    tcg_out_call_begin(s);
""", """    allocated_regs &= ~pin_clobbered;
    if (tcg_flat) {
        /* It is loaded again after the call. */
        tcg_regset_reset_reg(allocated_regs, TCG_REG_FLAT);
    }

    tcg_out_call_begin(s);
"""),
("""    /* Do not reuse any EBB that may be allocated within the TB. */
    tcg_temp_ebb_reset_freed(s);
""", """    if (tcg_flat) {
        tcg_regset_set_reg(s->reserved_regs, TCG_REG_FLAT);
    }

    /* Do not reuse any EBB that may be allocated within the TB. */
    tcg_temp_ebb_reset_freed(s);
"""),
])

sub("tcg/i386/tcg-target.c.inc", [
("""# define TCG_REG_L0 TCG_REG_R11
""", """# define TCG_REG_L0 TCG_REG_R11
/* CPUNegativeOffsetState.flat_cur, if there is a table: see tcg_out_flat_check() */
# define TCG_REG_FLAT TCG_REG_R8
"""),
("""/* C code needs its own stack, see tb_ras_init(). */
static void tcg_out_call_begin(TCGContext *s)
""", """/* Back from C code: registers with a fixed use */
static void tcg_out_from_c(TCGContext *s)
{
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_FLAT, TCG_AREG0, NEG_OFS(flat_cur));
}

/* C code needs its own stack, see tb_ras_init(). */
static void tcg_out_call_begin(TCGContext *s)
"""),
("""    tcg_out_branch(s, 1, dest);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));

#ifndef _WIN32
""", """    tcg_out_branch(s, 1, dest);
    if (tcg_flat) {
        tcg_out_from_c(s);
    } else {
        tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    }

#ifndef _WIN32
"""),
# the way out of tcg_out_goto_pc_miss()
("""    tcg_out_opc(s, OPC_JCC_short + JCC_JNE, 0, 0, 0);
    undo = s->code_ptr++;
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, code);
""", """    tcg_out_opc(s, OPC_JCC_short + JCC_JNE, 0, 0, 0);
    undo = s->code_ptr++;
    QEMU_BUILD_BUG_ON(TCG_REG_FLAT != TCG_REG_R8);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_FLAT, TCG_AREG0, NEG_OFS(flat_cur));
    tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, code);
"""),
("""    tcg_out_branch(s, 1, (const tcg_insn_unit *)func);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
""", """    tcg_out_branch(s, 1, (const tcg_insn_unit *)func);
    tcg_out_from_c(s);
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
"""),
("""        tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
        tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
        /* jmp *tb.  */
""", """        tcg_out_st(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(c_sp));
        tcg_out_from_c(s);
        /* jmp *tb.  */
"""),
("""    tcg_out_branch(s, 1, (const tcg_insn_unit *)tb_link_miss);
    tcg_out_ld(s, TCG_TYPE_PTR, TCG_REG_ESP, TCG_AREG0, NEG_OFS(ras_sp));
""", """    tcg_out_branch(s, 1, (const tcg_insn_unit *)tb_link_miss);
    tcg_out_from_c(s);
"""),
# the check itself
("""    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int size = memop_size(get_memop(oi)), last;

    if (disp + lo) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, addr, disp + lo);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, g, addr);
    }
    tcg_out_shifti(s, (k ? SHIFT_SHR : SHIFT_SAR) + P_REXW, g, s->page_bits);
    tcg_out_ld(s, TCG_TYPE_PTR, t, TCG_AREG0, NEG_OFS(flat[k][wr]));
    tcg_out_modrm_sib_offset(s, OPC_MOVL_GvEv + P_REXW, g, t, g, 3, 0);
    tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);
""", """    unsigned a_mask = x86_align_mask(s, get_memop(oi));
    int size = memop_size(get_memop(oi)), last;
    TCGReg from = addr;

    tcg_debug_assert(s->page_bits == FLAT_BASE_BIAS);
    if (disp + lo) {
        tcg_out_modrm_offset(s, OPC_LEA + P_REXW, g, addr, disp + lo);
        from = g;
    }
    if (have_bmi2) {
        tcg_out_vex_modrm(s, (k ? OPC_SHRX : OPC_SARX) + P_REXW, g, TCG_REG_FLAT, from);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, g, from);
        tcg_out_shifti(s, (k ? SHIFT_SHR : SHIFT_SAR) + P_REXW, g, s->page_bits);
    }
    if (wr) {
        tcg_out_ld(s, TCG_TYPE_PTR, t, TCG_AREG0, NEG_OFS(flat[k][1]));
        tcg_out_modrm_sib_offset(s, OPC_MOVL_GvEv + P_REXW, g, t, g, 3, 0);
    } else {
        /* A block has one mode only: it is always this table. */
        tcg_out_modrm_sib_offset(s, OPC_MOVL_GvEv + P_REXW, g, TCG_REG_FLAT, g, 3, -FLAT_BASE_BIAS);
    }
    tgen_arithr(s, ARITH_ADD + P_REXW, g, addr);
"""),
])
