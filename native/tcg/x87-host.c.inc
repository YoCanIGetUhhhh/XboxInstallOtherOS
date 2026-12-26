/*
 * x87 and MMX instructions which the host CPU executes itself.
 *
 * While generated code runs, the x87/MMX registers, status and control word of the host CPU can be those of the guest
 * (env->x87_host).  Then the guest's instructions are used as they are, only with another address for operands in
 * memory.  The first of them in a block brings the state into the CPU if necessary; everything that works on the copy
 * in CPUX86State (instructions that are not here, any C code that could use these registers) takes it out before.
 *
 * All exceptions are masked in the host.  If the guest wants x87 exceptions (HF_X87_EMUL_MASK) nothing here is used.
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#if defined(__x86_64__) && defined(TARGET_X86_64)

static bool fpu_host_ok(DisasContext *s)
{
    return tcg_x86_simd_ok && !(s->flags & HF_X87_EMUL_MASK);
}

/* The next instruction runs on the host's x87 unit. */
static void gen_fpu_host(DisasContext *s)
{
    if (s->fpu_state != 1) {
        tcg_gen_x86_fpu_host(offsetof(CPUX86State, x87_host));
        s->fpu_state = 1;
    }
}

/*
 * FNSTENV has to find the last x87 instruction.  One store for all of them in a block is enough: its value changes
 * when the next one comes.
 */
static void gen_fpu_fip(DisasContext *s)
{
    if (!(tb_cflags(s->base.tb) & CF_PCREL)) {
        tcg_gen_st_tl(eip_cur_tl(s), tcg_env, offsetof(CPUX86State, fpip));
    } else if (s->fpu_fip_op) {
        TCGv n = tcg_constant_tl(s->base.pc_next - s->fpu_fip_base);

        s->fpu_fip_op->args[2] = tcgv_i64_arg(n);
    } else {
        TCGv t = tcg_temp_new(), eip = cpu_eip;

        s->fpu_fip_base = s->pc_save;
        if (s->eip_page_only) {
            /* see gen_pcrel_tl() */
            tcg_gen_andi_tl(t, eip, TARGET_PAGE_MASK);
            s->fpu_fip_base &= TARGET_PAGE_MASK;
            eip = t;
        }
        tcg_gen_add_tl(t, eip, tcg_constant_tl(s->base.pc_next - s->fpu_fip_base));
        s->fpu_fip_op = tcg_last_op();
        tcg_gen_st_tl(t, tcg_env, offsetof(CPUX86State, fpip));
    }
}

/* The next instruction works on CPUX86State. */
static void gen_fpu_env(DisasContext *s)
{
    s->fpu_fip_op = NULL;
    if (s->fpu_state != 2 && !(s->flags & HF_X87_EMUL_MASK)) {
        tcg_gen_x86_fpu_env(offsetof(CPUX86State, x87_host));
        s->fpu_state = 2;
    }
}

static void gen_x87_raw(uint8_t a, uint8_t b)
{
    tcg_gen_x86_fpu_insn(2ull << 56 | b << 8 | a);
}

/* Returns false if the instruction has to be translated in another way. */
static bool gen_x87_host(DisasContext *s, X86DecodedInsn *decode)
{
    int b = decode->b;
    int modrm = s->modrm;
    int rm = modrm & 7;
    int reg = (modrm >> 3) & 7;
    int op = ((b & 7) << 3) | reg;
    bool fip = true;

    if (!fpu_host_ok(s)) {
        return false;
    }

    if ((modrm >> 6) != 3) {
        static const MemOp size[4] = { MO_LEUL, MO_LEUL, MO_LEUQ, MO_LEUW };
        MemOp mop = size[op >> 4];
        bool st = false;
        TCGv ea;

        switch (op) {
        case 0x00 ... 0x07: case 0x10 ... 0x17:             /* arithmetic */
        case 0x20 ... 0x27: case 0x30 ... 0x37:
        case 0x08: case 0x18: case 0x28: case 0x38:         /* fld, fild */
            break;
        case 0x3d:                                          /* fild m64 */
            mop = MO_LEUQ;
            break;
        case 0x0a: case 0x0b:                               /* fst, fstp */
        case 0x19: case 0x1a: case 0x1b:                    /* fisttp, fist, fistp */
        case 0x29: case 0x2a: case 0x2b:
        case 0x39: case 0x3a: case 0x3b:
            st = true;
            break;
        case 0x3f:                                          /* fistp m64 */
            mop = MO_LEUQ;
            st = true;
            break;
        case 0x0f:                                          /* fnstcw */
        case 0x2f:                                          /* fnstsw */
            mop = MO_LEUW;
            st = true;
            fip = false;
            break;
        case 0x0d:                                          /* fldcw */
            mop = MO_LEUW;
            fip = false;
            break;
        case 0x1d: case 0x1f:                               /* fld, fstp m80 */
            break;
        default:
            return false;
        }

        ea = gen_lea_modrm_1(s, decode->mem, false);
        gen_lea_v_seg(s, ea, decode->mem.def_seg, s->override);
        gen_fpu_host(s);

        if (op == 0x0d) {
            TCGv t = tcg_temp_new();

            tcg_gen_qemu_ld_tl(t, s->A0, s->mem_index, mop);
            tcg_gen_x86_fpu_ldcw(t, offsetof(CPUX86State, fpuc));
        } else if (op == 0x1d || op == 0x1f) {
            const uint32_t fld = 0xdb | FPM_REG(5), fstp = 0xdb | FPM_REG(7);
            int ofs = offsetof(CPUX86State, ft0);
            TCGv_i64 lo = tcg_temp_new_i64(), hi = tcg_temp_new_i64();
            TCGv a = tcg_temp_new();

            tcg_gen_mov_tl(a, s->A0);
            if (op == 0x1d) {
                tcg_gen_qemu_ld_i64(lo, a, s->mem_index, MO_LEUQ);
                tcg_gen_addi_tl(a, a, 8);
                if (!CODE64(s)) {
                    tcg_gen_ext32u_tl(a, a);
                }
                tcg_gen_qemu_ld_i64(hi, a, s->mem_index, MO_LEUW);
                tcg_gen_st_i64(lo, tcg_env, ofs + offsetof(floatx80, low));
                tcg_gen_st16_i64(hi, tcg_env, ofs + offsetof(floatx80, high));
                tcg_gen_x86_fpu_insn_env(fld, ofs);
            } else {
                /* Do not remove the value before both stores are done. */
                tcg_gen_x86_fpu_insn_env(fstp | FPM_STORE, ofs);
                tcg_gen_x86_fpu_insn_env(fld, ofs);
                tcg_gen_ld_i64(lo, tcg_env, ofs + offsetof(floatx80, low));
                tcg_gen_ld16u_i64(hi, tcg_env, ofs + offsetof(floatx80, high));
                tcg_gen_qemu_st_i64(lo, a, s->mem_index, MO_LEUQ);
                tcg_gen_addi_tl(a, a, 8);
                if (!CODE64(s)) {
                    tcg_gen_ext32u_tl(a, a);
                }
                tcg_gen_qemu_st_i64(hi, a, s->mem_index, MO_LEUW);
                gen_x87_raw(0xdd, 0xd8);                    /* fstp st(0) */
            }
        } else {
            tcg_gen_x86_guest_fpm(s->A0, s->mem_index, mop,
                                  b | FPM_REG(reg) | (st ? FPM_STORE : 0));
        }
    } else {
        TCGv t;

        switch (op) {
        case 0x00 ... 0x07:                                 /* fxxx st, sti */
        case 0x20: case 0x21: case 0x24 ... 0x27:           /* fxxx sti, st */
        case 0x30: case 0x31: case 0x34 ... 0x37:           /* fxxxp sti, st */
        case 0x08: case 0x09:                               /* fld, fxch */
        case 0x0e: case 0x0f:                               /* transcendental... */
        case 0x28: case 0x2a: case 0x2b: case 0x2c: case 0x2d: /* ffree fst fstp fucom fucomp */
        case 0x38:                                          /* ffreep */
            break;
        case 0x0a:
            if (rm != 0) {
                return false;
            }
            return true;                                    /* fnop */
        case 0x0c:                                          /* fchs fabs ftst fxam */
            if (rm != 0 && rm != 1 && rm != 4 && rm != 5) {
                return false;
            }
            break;
        case 0x0d:                                          /* constants */
            if (rm == 7) {
                return false;
            }
            break;
        case 0x22:                                          /* fcom2 */
            b = 0xd8, modrm = 0xd0 | rm;
            break;
        case 0x23: case 0x32:                               /* fcomp3, fcomp5 */
            b = 0xd8, modrm = 0xd8 | rm;
            break;
        case 0x29: case 0x39:                               /* fxch4, fxch7 */
            b = 0xd9, modrm = 0xc8 | rm;
            break;
        case 0x0b: case 0x3a: case 0x3b:                    /* fstp1, fstp8, fstp9 */
            b = 0xdd, modrm = 0xd8 | rm;
            break;
        case 0x15:                                          /* fucompp */
        case 0x33:                                          /* fcompp */
            if (rm != 1) {
                return false;
            }
            break;
        case 0x1c:
            if (rm != 2 && rm != 3) {
                return false;
            }
            gen_fpu_host(s);
            gen_x87_raw(b, modrm);                          /* fnclex, fninit */
            if (rm == 3) {
                tcg_gen_st16_i32(tcg_constant_i32(0x37f), tcg_env,
                                 offsetof(CPUX86State, fpuc));
            }
            return true;
        case 0x1d: case 0x1e: case 0x3d: case 0x3e:         /* f(u)comi(p) */
            if (!(s->cpuid_features & CPUID_CMOV)) {
                return false;
            }
            gen_fpu_host(s);
            decode->cc_src = tcg_temp_new();
            tcg_gen_x86_fpu_insn_ax(decode->cc_src,
                                    FPU_AX_FLAGS | 2ull << 56 | modrm << 8 | b);
            decode->cc_op = CC_OP_EFLAGS;
            goto done;
        case 0x3c:
            if (rm != 0) {
                return false;
            }
            gen_fpu_host(s);                                /* fnstsw ax */
            t = tcg_temp_new();
            tcg_gen_x86_fpu_insn_ax(t, 2ull << 56 | modrm << 8 | b);
            gen_op_mov_reg_v(s, MO_16, R_EAX, t);
            return true;
        case 0x10 ... 0x13:                                 /* fcmovcc */
        case 0x18 ... 0x1b:
            {
                static const uint8_t cc[4] = { JCC_B, JCC_Z, JCC_BE, JCC_P };

                if (!(s->cpuid_features & CPUID_CMOV)) {
                    return false;
                }
                t = tcg_temp_new();
                gen_setcc(s, cc[op & 3] << 1 | ((op >> 3) & 1), t);
                gen_fpu_host(s);
                tcg_gen_x86_fpu_cmov(t, rm);
            }
            goto done;
        default:
            return false;
        }
        gen_fpu_host(s);
        gen_x87_raw(b, modrm);
    }

 done:
    if (fip) {
        gen_fpu_fip(s);
    }
    return true;
}

#else
static void gen_fpu_env(DisasContext *s) { }
static bool gen_x87_host(DisasContext *s, X86DecodedInsn *decode) { return false; }
static bool fpu_host_ok(DisasContext *s) { return false; }
#endif
