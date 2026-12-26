/*
 * SSE and AVX instructions which the host CPU executes itself (x86-64 hosts with AVX2, FMA and F16C).
 *
 * The decoder has already checked the instruction and computed the address in s->A0.  Every guest register is
 * read from and written to CPUX86State; the optimizer finds the values that are still in a host register.
 * Instructions encoded with VEX work on 256 bits and clear what they do not write, others leave the upper half.
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#if defined(__x86_64__) && defined(TARGET_X86_64)

enum {
    SF_NONE,
    SF_VHW,         /* V = op(H, W) */
    SF_VHWI,        /* V = op(H, W, imm) */
    SF_VW,          /* V = op(W) */
    SF_VWI,         /* V = op(W, imm), W is operand 1 */
    SF_FMA,         /* V = op(V, H, W) */
    SF_BLEND0,      /* V = blend(V, W, XMM0) */
    SF_BLENDV,      /* V = blend(H, W, register in imm) */
    SF_SHI,         /* H = shift(U, imm) */
    SF_GU,          /* G = op(U) */
    SF_GUI,         /* G = op(U, imm), U is operand 1 */
    SF_EVI,         /* E = extract(V, imm), V is operand 1 */
    SF_GW,          /* G = convert(W), scalar */
    SF_VHE,         /* V = op(H, E) */
    SF_VHEI,        /* V = insert(H, E, imm) */
    SF_FLAGS,       /* EFLAGS = compare(V, W) */
};

/* By opcode map, prefix (none, 66, F3, F2) and opcode.  Moves are not here, see simd_host_move(). */
static const uint8_t simd_forms[3][4][256] = {
    {
        {
            [0x14 ... 0x15] = SF_VHW,
            [0x2e ... 0x2f] = SF_FLAGS,
            [0x50] = SF_GU,
            [0x51 ... 0x53] = SF_VW,
            [0x54 ... 0x59] = SF_VHW,
            [0x5a ... 0x5b] = SF_VW,
            [0x5c ... 0x5f] = SF_VHW,
            [0xc2] = SF_VHWI,
            [0xc6] = SF_VHWI,
        }, {
            [0x14 ... 0x15] = SF_VHW,
            [0x2e ... 0x2f] = SF_FLAGS,
            [0x50] = SF_GU,
            [0x51] = SF_VW,
            [0x54 ... 0x59] = SF_VHW,
            [0x5a ... 0x5b] = SF_VW,
            [0x5c ... 0x5f] = SF_VHW,
            [0x60 ... 0x6d] = SF_VHW,
            [0x70] = SF_VWI,
            [0x71 ... 0x73] = SF_SHI,
            [0x74 ... 0x76] = SF_VHW,
            [0x7c ... 0x7d] = SF_VHW,
            [0xc2] = SF_VHWI,
            [0xc4] = SF_VHEI,
            [0xc5] = SF_GUI,
            [0xc6] = SF_VHWI,
            [0xd0 ... 0xd5] = SF_VHW,
            [0xd7] = SF_GU,
            [0xd8 ... 0xe5] = SF_VHW,
            [0xe6] = SF_VW,
            [0xe8 ... 0xef] = SF_VHW,
            [0xf1 ... 0xf6] = SF_VHW,
            [0xf8 ... 0xfe] = SF_VHW,
        }, {
            [0x12] = SF_VW,
            [0x16] = SF_VW,
            [0x2a] = SF_VHE,
            [0x2c ... 0x2d] = SF_GW,
            [0x51 ... 0x53] = SF_VHW,
            [0x58 ... 0x5a] = SF_VHW,
            [0x5b] = SF_VW,
            [0x5c ... 0x5f] = SF_VHW,
            [0x70] = SF_VWI,
            [0xc2] = SF_VHWI,
            [0xe6] = SF_VW,
        }, {
            [0x12] = SF_VW,
            [0x2a] = SF_VHE,
            [0x2c ... 0x2d] = SF_GW,
            [0x51] = SF_VHW,
            [0x58 ... 0x5a] = SF_VHW,
            [0x5c ... 0x5f] = SF_VHW,
            [0x70] = SF_VWI,
            [0x7c ... 0x7d] = SF_VHW,
            [0xc2] = SF_VHWI,
            [0xd0] = SF_VHW,
            [0xe6] = SF_VW,
        },
    }, {
        { }, {
            [0x00 ... 0x0d] = SF_VHW,
            [0x0e ... 0x0f] = SF_FLAGS,
            [0x10] = SF_BLEND0,
            [0x13] = SF_VW,
            [0x14 ... 0x15] = SF_BLEND0,
            [0x16] = SF_VHW,
            [0x17] = SF_FLAGS,
            [0x18 ... 0x19] = SF_VW,
            [0x1c ... 0x1e] = SF_VW,
            [0x20 ... 0x25] = SF_VW,
            [0x28 ... 0x29] = SF_VHW,
            [0x2b] = SF_VHW,
            [0x30 ... 0x35] = SF_VW,
            [0x36 ... 0x40] = SF_VHW,
            [0x41] = SF_VW,
            [0x45 ... 0x47] = SF_VHW,
            [0x58 ... 0x59] = SF_VW,
            [0x78 ... 0x79] = SF_VW,
            [0x96 ... 0x9f] = SF_FMA,
            [0xa6 ... 0xaf] = SF_FMA,
            [0xb6 ... 0xbf] = SF_FMA,
            [0xdb] = SF_VW,
            [0xdc ... 0xdf] = SF_VHW,
        }, { }, { },
    }, {
        { }, {
            [0x00 ... 0x01] = SF_VWI,
            [0x02] = SF_VHWI,
            [0x04 ... 0x05] = SF_VWI,
            [0x06] = SF_VHWI,
            [0x08 ... 0x09] = SF_VWI,
            [0x0a ... 0x0f] = SF_VHWI,
            [0x14 ... 0x17] = SF_EVI,
            [0x20] = SF_VHEI,
            [0x21] = SF_VHWI,
            [0x22] = SF_VHEI,
            [0x40 ... 0x42] = SF_VHWI,
            [0x44] = SF_VHWI,
            [0x46] = SF_VHWI,
            [0x4a ... 0x4c] = SF_BLENDV,
            [0xdf] = SF_VWI,
        }, { }, { },
    },
};

static TCGv_vec simd_temp(DisasContext *s, TCGType t)
{
    int k = t == TCG_TYPE_V256;
    TCGv_vec *v = &s->simd_ring[k][s->simd_next[k]++ % SIMD_RING];

    if (!*v) {
        *v = tcg_temp_new_vec(t);
    }
    return *v;
}

static TCGv_vec simd_get(DisasContext *s, int reg, TCGType t)
{
    TCGv_vec v = simd_temp(s, t);

    tcg_gen_ld_vec(v, tcg_env, ZMM_OFFSET(reg));
    return v;
}

static void simd_put(DisasContext *s, int reg, TCGv_vec v)
{
    tcg_gen_st_vec(v, tcg_env, ZMM_OFFSET(reg));
}

static MemOp simd_memop(DisasContext *s, X86DecodedInsn *decode, MemOp ot)
{
    MemOp mop = ot | MO_LE;

    if (ot == MO_128) {
        mop |= s->cpuid_ext_features & CPUID_EXT_AVX ? MO_ATOM_IFALIGN : MO_ATOM_IFALIGN_PAIR;
        mop |= sse_needs_alignment(s, decode, ot) ? MO_ALIGN_16 : 0;
    } else if (ot == MO_256) {
        mop |= MO_ATOM_IFALIGN_PAIR;
        mop |= sse_needs_alignment(s, decode, ot) ? MO_ALIGN_32 : 0;
    }
    return mop;
}

/* 1, 2, 4, 8, 16 or 32 bytes at A0, zero extended */
static TCGv_vec simd_load(DisasContext *s, X86DecodedInsn *decode, MemOp ot, TCGType t)
{
    TCGv_vec v = simd_temp(s, t);

    if (ot <= MO_16) {
        gen_op_ld_v(s, ot, s->T1, s->A0);
        tcg_gen_x86_simd_xr(v, s->T1, XS_MAP(1) | XS_PP(1) | 0x6e);     /* movd */
    } else {
        tcg_gen_x86_guest_ld_vec(v, s->A0, s->mem_index, simd_memop(s, decode, ot));
    }
    return v;
}

/* The low 4, 8, 16 or 32 bytes of v */
static void simd_store(DisasContext *s, X86DecodedInsn *decode, TCGv_vec v, MemOp ot)
{
    tcg_gen_x86_guest_st_vec(v, s->A0, s->mem_index, simd_memop(s, decode, ot));
}

static TCGv_vec simd_op1(DisasContext *s, TCGv_vec a, uint32_t enc, TCGType t)
{
    TCGv_vec r = simd_temp(s, t);

    tcg_gen_x86_simd1(r, a, enc);
    return r;
}

static TCGv_vec simd_op2(DisasContext *s, TCGv_vec a, TCGv_vec b, uint32_t enc, TCGType t)
{
    TCGv_vec r = simd_temp(s, t);

    tcg_gen_x86_simd2(r, a, b, enc);
    return r;
}

/* Bits 128 to 255 become zero. */
static TCGv_vec simd_low128(DisasContext *s, TCGv_vec a, TCGType t)
{
    return simd_op1(s, a, XS_MAP(1) | XS_PP(1) | 0x6f, t);              /* movdqa */
}

static bool simd_host_move(DisasContext *s, X86DecodedInsn *decode, TCGType t)
{
    X86GenFunc gen = decode->e.gen;
    X86DecodedOp *op = decode->op;
    bool vex = t == TCG_TYPE_V256;
    TCGv_vec v;

    if (gen == gen_MOVDQ) {
        if (op[2].has_ea) {
            simd_put(s, op[0].n, simd_load(s, decode, op[2].ot, t));
        } else if (op[0].has_ea) {
            simd_store(s, decode, simd_get(s, op[2].n, t), op[0].ot);
        } else {
            v = simd_get(s, op[2].n, t);
            simd_put(s, op[0].n, vex && !s->vex_l ? simd_low128(s, v, t) : v);
        }
        return true;
    }
    if (gen == gen_VMOVSS_ld) {
        simd_put(s, op[0].n, simd_load(s, decode, MO_32, t));
        return true;
    }
    if (gen == gen_VMOVSD_ld) {
        simd_put(s, op[0].n, simd_load(s, decode, MO_64, t));
        return true;
    }
    if (gen == gen_VMOVSS_st) {
        simd_store(s, decode, simd_get(s, op[2].n, t), MO_32);
        return true;
    }
    if (gen == gen_VMOVLPx_st) {
        simd_store(s, decode, simd_get(s, op[2].n, t), MO_64);
        return true;
    }
    if (gen == gen_VMOVHPx_st) {
        v = simd_get(s, op[2].n, t);
        v = simd_op2(s, v, v, XS_MAP(1) | XS_PP(1) | 0x15, t);          /* unpckhpd */
        simd_store(s, decode, v, MO_64);
        return true;
    }
    if (gen == gen_VMOVSS || gen == gen_VMOVLPx) {
        /* The low element of operand 2, the rest of operand 1 */
        TCGv_vec a = simd_get(s, op[1].n, t);

        v = simd_get(s, op[2].n, t);
        v = simd_op2(s, a, v, XS_MAP(1) | XS_PP(gen == gen_VMOVSS ? 2 : 3) | 0x10, t);
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_VMOVLPx_ld || gen == gen_VMOVHPx_ld) {
        TCGv_vec a = simd_get(s, op[1].n, t);

        v = simd_load(s, decode, MO_64, t);
        v = simd_op2(s, a, v, gen == gen_VMOVLPx_ld
                              ? XS_MAP(1) | XS_PP(3) | 0x10             /* movsd */
                              : XS_MAP(1) | 0x16, t);                   /* movlhps */
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_VMOVHLPS || gen == gen_VMOVLHPS) {
        TCGv_vec a = simd_get(s, op[1].n, t);

        v = simd_get(s, op[2].n, t);
        v = simd_op2(s, a, v, XS_MAP(1) | (gen == gen_VMOVHLPS ? 0x12 : 0x16), t);
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_MOVD_to) {
        if (op[2].has_ea) {
            v = simd_load(s, decode, op[2].ot, t);
        } else {
            gen_load(s, decode, 2, s->T1);
            v = simd_temp(s, t);
            tcg_gen_x86_simd_xr(v, s->T1, XS_MAP(1) | XS_PP(1) | 0x6e | (op[2].ot == MO_64 ? XS_W : 0));
        }
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_MOVD_from) {
        v = simd_get(s, op[2].n, t);
        if (op[0].has_ea) {
            simd_store(s, decode, v, op[2].ot);
        } else {
            tcg_gen_x86_simd_rx(s->T0, v, XS_MAP(1) | XS_PP(1) | 0x7e | XS_MR | (op[2].ot == MO_64 ? XS_W : 0));
            gen_writeback(s, decode, 0, s->T0);
        }
        return true;
    }
    if (gen == gen_MOVQ) {
        if (op[2].has_ea) {
            simd_put(s, op[0].n, simd_load(s, decode, MO_64, t));
        } else if (op[0].has_ea) {
            simd_store(s, decode, simd_get(s, op[2].n, t), MO_64);
        } else {
            v = simd_get(s, op[2].n, t);
            simd_put(s, op[0].n, simd_op1(s, v, XS_MAP(1) | XS_PP(2) | 0x7e, t));
        }
        return true;
    }
    if (gen == gen_VEXTRACTx128) {
        v = simd_get(s, op[1].n, t);
        if (decode->immediate & 1) {
            v = simd_op1(s, v, XS_MAP(3) | XS_PP(1) | 0x39 | XS_L | XS_MR | XS_IMM8(1), t);
        } else if (!op[0].has_ea) {
            v = simd_low128(s, v, t);
        }
        if (op[0].has_ea) {
            simd_store(s, decode, v, MO_128);
        } else {
            simd_put(s, op[0].n, v);
        }
        return true;
    }
    if (gen == gen_VINSERTx128) {
        TCGv_vec a = simd_get(s, op[1].n, t);

        v = op[2].has_ea ? simd_load(s, decode, MO_128, t) : simd_get(s, op[2].n, t);
        v = simd_op2(s, a, v, XS_MAP(3) | XS_PP(1) | 0x38 | XS_L | XS_IMM8(decode->immediate & 1), t);
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_VBROADCASTx128) {
        v = simd_load(s, decode, MO_128, t);
        v = simd_op2(s, v, v, XS_MAP(3) | XS_PP(1) | 0x38 | XS_L | XS_IMM8(1), t);
        simd_put(s, op[0].n, v);
        return true;
    }
    if (gen == gen_VCVTPS2PH) {
        v = simd_get(s, op[1].n, t);
        v = simd_op1(s, v, XS_MAP(3) | XS_PP(1) | 0x1d | XS_MR | (s->vex_l ? XS_L : 0) |
                           XS_IMM8(decode->immediate), t);
        if (op[0].has_ea) {
            simd_store(s, decode, v, s->vex_l ? MO_128 : MO_64);
        } else {
            simd_put(s, op[0].n, v);
        }
        return true;
    }
    return false;
}

/* Returns false if the instruction has to be translated in another way. */
static bool simd_host_insn(DisasContext *s, X86DecodedInsn *decode)
{
    X86DecodedOp *op = decode->op;
    bool vex = s->prefix & PREFIX_VEX;
    TCGType t = vex ? TCG_TYPE_V256 : TCG_TYPE_V128;
    uint8_t b = decode->b;
    int form, pp;
    uint32_t enc;
    MemOp ot;
    TCGv_vec v, a, w;

    if (!s->opmap || !tcg_x86_simd_ok ||
        op[0].unit == X86_OP_MMX || op[1].unit == X86_OP_MMX || op[2].unit == X86_OP_MMX) {
        return false;
    }
    if (op[0].unit != X86_OP_SSE && op[1].unit != X86_OP_SSE && op[2].unit != X86_OP_SSE) {
        return false;
    }
    if (simd_host_move(s, decode, t)) {
        return true;
    }

    if (s->prefix & PREFIX_REPNZ) {
        pp = 3;
    } else if (s->prefix & PREFIX_REPZ) {
        pp = 2;
    } else {
        pp = s->prefix & PREFIX_DATA ? 1 : 0;
    }
    form = simd_forms[s->opmap - 1][pp][b];
    if (form == SF_NONE) {
        return false;
    }
    enc = XS_MAP(s->opmap) | XS_PP(pp) | b;
    if (vex) {
        enc |= (s->vex_l ? XS_L : 0) | (s->vex_w ? XS_W : 0);
    }

    switch (form) {
    case SF_VHWI:
        if (s->opmap == 1 && b == 0xc2) {
            enc |= XS_IMM8(decode->immediate & (vex ? 31 : 7));
        } else if (s->opmap == 3 && b == 0x21 && op[2].has_ea) {
            enc |= XS_IMM8(decode->immediate & 0x3f);                   /* insertps from memory */
        } else {
            enc |= XS_IMM8(decode->immediate);
        }
        if (s->opmap == 3 && b == 0x44 && (s->vex_l || !(cpuinfo & CPUINFO_PCLMUL))) {
            return false;
        }
        /* fall through */
    case SF_VHW:
        if (s->opmap == 2 && b >= 0xdc && (s->vex_l || !(cpuinfo & CPUINFO_AES))) {
            return false;
        }
        if (!op[2].has_ea && op[1].n == op[2].n && s->opmap == 1 &&
            (b == 0x57 || b == 0xef)) {
            /* xor of a register with itself */
            simd_put(s, op[0].n, tcg_constant_vec(t, MO_64, 0));
            return true;
        }
        a = simd_get(s, op[1].n, t);
        if (op[2].has_ea) {
            ot = op[2].ot;
            if (s->opmap == 1 && ot == MO_256 &&
                ((b >= 0xd1 && b <= 0xd3) || b == 0xe1 || b == 0xe2 || (b >= 0xf1 && b <= 0xf3))) {
                ot = MO_128;                                            /* shift count */
            }
            w = simd_load(s, decode, ot, t);
        } else {
            w = simd_get(s, op[2].n, t);
        }
        simd_put(s, op[0].n, simd_op2(s, a, w, enc, t));
        return true;

    case SF_VWI:
        enc |= XS_IMM8(decode->immediate);
        if (s->opmap == 3 && b == 0xdf && !(cpuinfo & CPUINFO_AES)) {
            return false;
        }
        w = op[1].has_ea ? simd_load(s, decode, op[1].ot, t) : simd_get(s, op[1].n, t);
        simd_put(s, op[0].n, simd_op1(s, w, enc, t));
        return true;

    case SF_VW:
        if (s->opmap == 2 && b == 0xdb && !(cpuinfo & CPUINFO_AES)) {
            return false;
        }
        if (op[2].has_ea) {
            ot = op[2].ot;
            if (s->opmap == 1 && b == 0xe6 && pp == 2) {
                ot = s->vex_l ? MO_128 : MO_64;                         /* cvtdq2pd */
            }
            w = simd_load(s, decode, ot, t);
        } else {
            w = simd_get(s, op[2].n, t);
        }
        simd_put(s, op[0].n, simd_op1(s, w, enc, t));
        return true;

    case SF_FMA:
        ot = op[2].ot;
        if ((b & 0xf) >= 8 && (b & 1)) {
            /* scalar */
            ot = s->vex_w ? MO_64 : MO_32;
            enc &= ~XS_L;
        }
        v = simd_get(s, op[0].n, t);
        a = simd_get(s, op[1].n, t);
        w = op[2].has_ea ? simd_load(s, decode, ot, t) : simd_get(s, op[2].n, t);
        {
            TCGv_vec r = simd_temp(s, t);

            tcg_gen_x86_simd3(r, v, a, w, enc);
            simd_put(s, op[0].n, r);
        }
        return true;

    case SF_BLEND0:
    case SF_BLENDV:
        if (form == SF_BLEND0) {
            enc = XS_MAP(3) | XS_PP(1) | (b == 0x10 ? 0x4c : b == 0x14 ? 0x4a : 0x4b);
            a = simd_get(s, op[0].n, t);
        } else {
            a = simd_get(s, op[1].n, t);
        }
        w = op[2].has_ea ? simd_load(s, decode, op[2].ot, t) : simd_get(s, op[2].n, t);
        v = simd_get(s, form == SF_BLEND0 ? 0 : (decode->immediate >> 4) & 15, t);
        {
            TCGv_vec r = simd_temp(s, t);

            tcg_gen_x86_simd_is4(r, a, w, v, enc);
            simd_put(s, op[0].n, r);
        }
        return true;

    case SF_SHI:
        enc |= XS_EXT | XS_EXTNUM((s->modrm >> 3) & 7) | XS_IMM8(decode->immediate);
        w = simd_get(s, op[1].n, t);
        simd_put(s, op[0].n, simd_op1(s, w, enc, t));
        return true;

    case SF_GU:
    case SF_GUI:
        if (form == SF_GUI) {
            enc |= XS_IMM8(decode->immediate);
        }
        enc &= ~XS_W;
        w = simd_get(s, op[form == SF_GUI ? 1 : 2].n, t);
        tcg_gen_x86_simd_rx(s->T0, w, enc);
        gen_writeback(s, decode, 0, s->T0);
        return true;

    case SF_EVI:
        ot = op[0].ot;
        enc &= ~(XS_W | XS_L);
        enc |= XS_MR | XS_IMM8(decode->immediate) | (b == 0x16 && ot == MO_64 ? XS_W : 0);
        w = simd_get(s, op[1].n, t);
        tcg_gen_x86_simd_rx(s->T0, w, enc);
        gen_writeback(s, decode, 0, s->T0);
        return true;

    case SF_GW:
        enc &= ~(XS_W | XS_L);
        enc |= op[0].ot == MO_64 ? XS_W : 0;
        w = op[2].has_ea ? simd_load(s, decode, pp == 2 ? MO_32 : MO_64, t) : simd_get(s, op[2].n, t);
        tcg_gen_x86_simd_rx(s->T0, w, enc);
        gen_writeback(s, decode, 0, s->T0);
        return true;

    case SF_VHEI:
        enc |= XS_IMM8(decode->immediate);
        /* fall through */
    case SF_VHE:
        enc &= ~(XS_W | XS_L);
        enc |= op[2].ot == MO_64 && (form == SF_VHE || b == 0x22) ? XS_W : 0;
        gen_load(s, decode, 2, s->T1);
        a = simd_get(s, op[1].n, t);
        v = simd_temp(s, t);
        tcg_gen_x86_simd_vr(v, a, s->T1, enc);
        simd_put(s, op[0].n, v);
        return true;

    case SF_FLAGS:
        a = simd_get(s, op[1].n, t);
        w = op[2].has_ea ? simd_load(s, decode, op[2].ot, t) : simd_get(s, op[2].n, t);
        decode->cc_src = tcg_temp_new();
        tcg_gen_x86_simd_flags(decode->cc_src, a, w, enc);
        decode->cc_op = CC_OP_EFLAGS;
        return true;
    }
    g_assert_not_reached();
}

#else
static bool simd_host_insn(DisasContext *s, X86DecodedInsn *decode)
{
    return false;
}
#endif
