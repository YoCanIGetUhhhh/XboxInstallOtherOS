/*
 * MMX instructions which the host CPU executes itself, see x87-host.c.inc.  This is included after simd-host.c.inc.
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#if defined(__x86_64__) && defined(TARGET_X86_64)

/* Between MMX and XMM registers */
static bool mmx_sse_host_insn(DisasContext *s, X86DecodedInsn *decode)
{
    X86DecodedOp *op = decode->op;
    int b = decode->b;
    int pp = s->prefix & PREFIX_REPNZ ? 3 : s->prefix & PREFIX_REPZ ? 2 : s->prefix & PREFIX_DATA ? 1 : 0;
    int reg = (s->modrm >> 3) & 7, rm = s->modrm & 7;
    bool mem = (s->modrm >> 6) != 3;
    TCGv_vec v, r;

    if (b == 0xd6 ? pp < 2 : pp > 1) {
        return false;
    }
    if (b == 0x2a || (b == 0xd6 && pp == 2)) {
        /* cvtpi2ps, cvtpi2pd, movq2dq: the rest of the XMM register can stay */
        int ofs = -1;

        if (mem) {
            TCGv_i64 t = tcg_temp_new_i64();

            gen_lea_modrm(s, decode);
            tcg_gen_qemu_ld_i64(t, s->A0, s->mem_index, MO_LEUQ);
            ofs = offsetof(CPUX86State, mmx_t0);
            tcg_gen_st_i64(t, tcg_env, ofs);
        }
        if (!mem || pp == 0) {
            gen_fpu_host(s);
        }
        v = simd_get(s, op[0].n, TCG_TYPE_V128);
        r = simd_temp(s, TCG_TYPE_V128);
        tcg_gen_x86_fpu_to_vec(r, v, b | pp << 8 | rm << 10, ofs);
        simd_put(s, op[0].n, r);
        return true;
    }
    /* cvtps2pi, cvttps2pi, cvtpd2pi, cvttpd2pi, movdq2q */
    if (mem) {
        gen_lea_modrm(s, decode);
        v = simd_load(s, decode, pp ? MO_128 : MO_64, TCG_TYPE_V128);
    } else {
        v = simd_get(s, op[2].n, TCG_TYPE_V128);
    }
    gen_fpu_host(s);
    tcg_gen_x86_fpu_from_vec(v, b | pp << 8 | reg << 10);
    return true;
}

/* MMX: called from decode-new.c.inc after all checks, before anything is loaded. */
static bool mmx_host_insn(DisasContext *s, X86DecodedInsn *decode)
{
    int b = decode->b, map = s->opmap;
    int modrm = s->modrm, reg = (modrm >> 3) & 7, rm = modrm & 7;
    bool mem = (modrm >> 6) != 3;
    bool imm = false, st = false;
    MemOp mop = MO_LEUQ;
    uint64_t insn;
    int n;

    if (!map || !fpu_host_ok(s) || (s->prefix & (PREFIX_VEX | PREFIX_LOCK))) {
        return false;
    }
    if (map == 1 && (b == 0x2a || b == 0x2c || b == 0x2d || b == 0xd6)) {
        return mmx_sse_host_insn(s, decode);
    }
    if (s->prefix & (PREFIX_REPZ | PREFIX_REPNZ | PREFIX_DATA)) {
        return false;
    }
    if (map == 1 && b == 0x77) {                            /* emms */
        gen_fpu_host(s);
        tcg_gen_x86_fpu_insn(2ull << 56 | 0x770f);
        return true;
    }
    if (decode->op[0].unit != X86_OP_MMX && decode->op[1].unit != X86_OP_MMX &&
        decode->op[2].unit != X86_OP_MMX) {
        return false;
    }

    switch (map) {
    case 1:
        switch (b) {
        case 0x60 ... 0x62:                                 /* punpckl: 32 bits */
            mop = MO_LEUL;
            break;
        case 0x63 ... 0x6b:
        case 0x6f:
        case 0x74 ... 0x76:
        case 0xd1 ... 0xd5: case 0xd8 ... 0xdf:
        case 0xe0 ... 0xe5: case 0xe8 ... 0xef:
        case 0xf1 ... 0xf6: case 0xf8 ... 0xfe:
            break;
        case 0x70:                                          /* pshufw */
            imm = true;
            break;
        case 0x71 ... 0x73:                                 /* shifts */
            imm = true;
            if (mem) {
                return false;
            }
            break;
        case 0x7f: case 0xe7:                               /* movq, movntq */
            st = true;
            break;
        case 0x6e:                                          /* movd, movq from E */
            if (mem) {
                if (decode->op[2].ot == MO_64) {
                    b = 0x6f;
                } else {
                    mop = MO_LEUL;
                }
                break;
            }
            gen_fpu_host(s);
            gen_load(s, decode, 2, s->T1);
            tcg_gen_x86_fpu_from_gpr(s->T1, b | FPM_REG(reg) | FPM_MAP(1) |
                                     (decode->op[2].ot == MO_64 ? FPM_W : 0));
            return true;
        case 0x7e:                                          /* movd, movq to E */
            if (mem) {
                st = true;
                if (decode->op[0].ot == MO_64) {
                    b = 0x7f;
                } else {
                    mop = MO_LEUL;
                }
                break;
            }
            gen_fpu_host(s);
            tcg_gen_x86_fpu_to_gpr(s->T0, b | FPM_REG(reg) | FPM_MAP(1) | FPM_STORE |
                                   (decode->op[0].ot == MO_64 ? FPM_W : 0));
            gen_writeback(s, decode, 0, s->T0);
            return true;
        case 0xc4:                                          /* pinsrw */
            if (mem) {
                mop = MO_LEUW;
                imm = true;
                break;
            }
            gen_fpu_host(s);
            gen_load(s, decode, 2, s->T1);
            tcg_gen_x86_fpu_from_gpr(s->T1, b | FPM_REG(reg) | FPM_MAP(1) |
                                     FPM_IMM(decode->immediate));
            return true;
        case 0xc5:                                          /* pextrw */
        case 0xd7:                                          /* pmovmskb */
            if (mem) {
                return false;
            }
            gen_fpu_host(s);
            tcg_gen_x86_fpu_to_gpr(s->T0, b | FPM_REG(rm) | FPM_MAP(1) |
                                   (b == 0xc5 ? FPM_IMM(decode->immediate) : 0));
            gen_writeback(s, decode, 0, s->T0);
            return true;
        default:
            return false;
        }
        break;
    case 2:
        if (!(b <= 0x0b || (b >= 0x1c && b <= 0x1e))) {
            return false;
        }
        break;
    case 3:
        if (b != 0x0f) {                                    /* palignr */
            return false;
        }
        imm = true;
        break;
    }

    if (mem) {
        gen_lea_modrm(s, decode);
        gen_fpu_host(s);
        tcg_gen_x86_guest_fpm(s->A0, s->mem_index, mop,
                              b | FPM_REG(reg) | FPM_MAP(map) | (st ? FPM_STORE : 0) |
                              (imm ? FPM_IMM(decode->immediate) : 0));
        return true;
    }

    gen_fpu_host(s);
    insn = 0x0f;
    n = 1;
    if (map > 1) {
        insn |= (map == 2 ? 0x38 : 0x3a) << (8 * n++);
    }
    insn |= (uint64_t)b << (8 * n++);
    insn |= (uint64_t)modrm << (8 * n++);
    if (imm) {
        insn |= (uint64_t)(decode->immediate & 0xff) << (8 * n++);
    }
    tcg_gen_x86_fpu_insn(insn | (uint64_t)n << 56);
    return true;
}

/* Does the instruction need the state in CPUX86State? */
static bool insn_uses_fpu_env(DisasContext *s, X86DecodedInsn *decode)
{
    return decode->op[0].unit == X86_OP_MMX || decode->op[1].unit == X86_OP_MMX ||
           decode->op[2].unit == X86_OP_MMX || (s->opmap == 1 && (decode->b == 0x77 || decode->b == 0x0e));
}

#else
static bool mmx_host_insn(DisasContext *s, X86DecodedInsn *decode) { return false; }
static bool insn_uses_fpu_env(DisasContext *s, X86DecodedInsn *decode) { return false; }
#endif
