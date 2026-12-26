/*
 * Look at the code where a block goes on: are the arithmetic flags overwritten there before anything reads them?
 * This is so after nearly every comparison and jump.  Then the block does not have to store them.
 *
 * It is a very small decoder: whatever it does not know counts as "reads the flags".
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */
#if (defined(TARGET_X86_64) && !defined(CONFIG_USER_ONLY)) || defined(FLAGS_AHEAD_TEST)

enum {
    FA_C = 1,               /* CF */
    FA_O = 2,               /* OF */
    FA_Z = 4,               /* ZF, SF, PF, AF */
    FA_ALL = 7,
    FA_JUMP = 0x100,
    FA_READ_SHIFT = 3,      /* what is read before */
};

#define FA_READS(x) ((x) << FA_READ_SHIFT)

/* The flags that a condition needs, by bits 1 to 3 of the opcode */
static const uint8_t fa_cond[8] = {
    FA_O, FA_C, FA_Z, FA_C | FA_Z, FA_Z, FA_Z, FA_O | FA_Z, FA_O | FA_Z
};

/*
 * One instruction at @p: returns its length and sets *@peffect.  FA_JUMP: the code goes on at @p + *@jump.
 * Returns -1 for everything that is not known here.
 */
static int fa_insn(const uint8_t *p, int avail, bool code64, int *peffect, int64_t *jump)
{
    int i = 0, imm = 0, effect = 0, map = 0, op, modrm = -1;
    bool data16 = false, rep = false, rex_w = false, has_modrm = false, vex = false;

#define FA_NEXT(v) do { if (i >= avail) { return -1; } (v) = p[i++]; } while (0)

    for (;;) {
        FA_NEXT(op);
        if (op == 0x66) {
            data16 = true;
        } else if (op == 0xf2 || op == 0xf3) {
            rep = true;
        } else if (op == 0x2e || op == 0x3e || op == 0x26 || op == 0x36 || op == 0x64 || op == 0x65 || op == 0xf0) {
            /* nothing */
        } else if (code64 && (op & 0xf0) == 0x40) {
            rex_w = op & 8;
            FA_NEXT(op);
            break;
        } else {
            break;
        }
    }
    if (op == 0x0f) {
        map = 1;
        FA_NEXT(op);
        if (op == 0x38 || op == 0x3a) {
            map = op == 0x38 ? 2 : 3;
            FA_NEXT(op);
        }
    } else if (code64 && (op == 0xc4 || op == 0xc5)) {
        int b;

        vex = true;
        FA_NEXT(b);
        map = op == 0xc5 ? 1 : b & 31;
        if (op == 0xc4) {
            FA_NEXT(b);
        }
        data16 = (b & 3) == 1;
        rep = (b & 3) >= 2;
        FA_NEXT(op);
        if (map < 1 || map > 3) {
            return -1;
        }
    }

    switch (map) {
    case 0:
        switch (op) {
        case 0x00 ... 0x3f:
            if ((op & 7) > 5) {
                return -1;
            }
            has_modrm = (op & 7) < 4;
            imm = (op & 7) == 4 ? 1 : (op & 7) == 5 ? 4 : 0;
            effect = FA_ALL | ((op >> 3) == 2 || (op >> 3) == 3 ? FA_READS(FA_C) : 0);
            break;
        case 0x40 ... 0x4f:                                     /* 32-bit code: inc, dec */
            if (code64) {
                return -1;
            }
            effect = FA_O | FA_Z;
            break;
        case 0x50 ... 0x5f: case 0x90 ... 0x99: case 0xc9:      /* push pop xchg cwde cdq leave */
            break;
        case 0x9b: case 0xfc: case 0xfd:                        /* fwait cld std */
            break;
        case 0x63:                                              /* movsxd */
            if (!code64) {
                return -1;
            }
            has_modrm = true;
            break;
        case 0x68:
            imm = 4;
            break;
        case 0x6a:
            imm = 1;
            break;
        case 0x69: case 0x6b:                                   /* imul */
            has_modrm = true;
            imm = op == 0x69 ? 4 : 1;
            effect = FA_ALL;
            break;
        case 0x80: case 0x81: case 0x83:
            has_modrm = true;
            imm = op == 0x81 ? 4 : 1;
            if (i >= avail) {
                return -1;
            }
            modrm = (p[i] >> 3) & 7;
            effect = FA_ALL | (modrm == 2 || modrm == 3 ? FA_READS(FA_C) : 0);
            break;
        case 0x84: case 0x85:                                   /* test */
            has_modrm = true;
            effect = FA_ALL;
            break;
        case 0x86 ... 0x8d: case 0x8f:                          /* xchg mov lea pop */
            has_modrm = true;
            break;
        case 0xa4: case 0xa5: case 0xaa ... 0xad:               /* movs stos lods */
            break;
        case 0xa8: case 0xa9:                                   /* test */
            imm = op == 0xa8 ? 1 : 4;
            effect = FA_ALL;
            break;
        case 0xb0 ... 0xb7:
            imm = 1;
            break;
        case 0xb8 ... 0xbf:
            imm = rex_w ? 8 : 4;
            break;
        case 0xc0: case 0xc1: case 0xd0: case 0xd1:             /* shifts */
            has_modrm = true;
            imm = op < 0xd0;
            if (i >= avail) {
                return -1;
            }
            modrm = (p[i] >> 3) & 7;
            if (modrm >= 4) {
                /* The immediate is checked below. */
                effect = FA_ALL;
            } else if (modrm >= 2) {
                return -1;
            }
            break;
        case 0xc6: case 0xc7:
            has_modrm = true;
            imm = op == 0xc6 ? 1 : 4;
            if (i >= avail || ((p[i] >> 3) & 7)) {
                return -1;
            }
            break;
        case 0xd8 ... 0xdf:                                     /* x87 */
            has_modrm = true;
            if (i >= avail) {
                return -1;
            }
            if (p[i] >= 0xc0) {
                if ((op == 0xda || op == 0xdb) && p[i] < 0xe0) {
                    return -1;                               /* fcmov */
                }
                if ((op == 0xdb || op == 0xdf) && p[i] >= 0xe8 && p[i] < 0xf8) {
                    effect = FA_ALL;                            /* fcomi */
                }
            }
            break;
        case 0xe8: case 0xe9: case 0xeb:                        /* call jmp */
            {
                int32_t diff;

                if (data16 || avail - i < (op == 0xeb ? 1 : 4)) {
                    return -1;
                }
                if (op == 0xeb) {
                    diff = (int8_t)p[i++];
                } else {
                    diff = ldl_le_p(p + i);
                    i += 4;
                }
                *jump = i + diff;
                *peffect = FA_JUMP;
                return i;
            }
        case 0xf5:                                              /* cmc */
            effect = FA_C | FA_READS(FA_C);
            break;
        case 0xf8: case 0xf9:                                   /* clc stc */
            effect = FA_C;
            break;
        case 0xf6: case 0xf7:
            has_modrm = true;
            if (i >= avail) {
                return -1;
            }
            modrm = (p[i] >> 3) & 7;
            if (modrm < 2) {
                imm = op == 0xf6 ? 1 : 4;
                effect = FA_ALL;
            } else if (modrm >= 3 && modrm <= 5) {
                effect = FA_ALL;                                /* neg mul imul */
            } else if (modrm > 5) {
                return -1;
            }
            break;
        case 0xfe: case 0xff:
            has_modrm = true;
            if (i >= avail) {
                return -1;
            }
            modrm = (p[i] >> 3) & 7;
            if (modrm < 2) {
                effect = FA_O | FA_Z;                           /* inc dec */
            } else if (modrm != 6 || op == 0xfe) {
                return -1;
            }
            break;
        default:
            return -1;
        }
        break;

    case 1:
        has_modrm = true;
        switch (op) {
        case 0x0d: case 0x10 ... 0x17: case 0x18 ... 0x1f: case 0x28 ... 0x2d: case 0x50 ... 0x6f: case 0x74 ... 0x76:
        case 0x7c ... 0x7f: case 0xae: case 0xb6: case 0xb7: case 0xbe: case 0xbf: case 0xc3:
        case 0xd0 ... 0xfe:
            break;
        case 0x2e: case 0x2f:                                   /* comis */
            effect = FA_ALL;
            break;
        case 0x40 ... 0x4f:                                     /* cmov */
            if (vex) {
                return -1;
            }
            effect = FA_READS(fa_cond[(op >> 1) & 7]);
            break;
        case 0x70 ... 0x73: case 0xc2: case 0xc4 ... 0xc6:
            imm = 1;
            break;
        case 0x77:                                              /* emms vzeroupper */
            has_modrm = false;
            break;
        case 0x90 ... 0x9f:                                     /* setcc */
            if (vex) {
                return -1;
            }
            effect = FA_READS(fa_cond[(op >> 1) & 7]);
            break;
        case 0xa3: case 0xab: case 0xb3: case 0xbb:             /* bt */
            effect = FA_C;
            break;
        case 0xba:
            effect = FA_C;
            imm = 1;
            break;
        case 0xa4: case 0xac:                                   /* shld shrd */
            imm = 1;
            effect = FA_ALL;
            break;
        case 0xaf: case 0xb0: case 0xb1: case 0xc0: case 0xc1:  /* imul cmpxchg xadd */
        case 0xbc: case 0xbd:                                   /* bsf bsr tzcnt lzcnt */
            effect = FA_ALL;
            break;
        case 0xb8:                                              /* popcnt */
            if (!rep) {
                return -1;
            }
            effect = FA_ALL;
            break;
        case 0xc8 ... 0xcf:                                     /* bswap */
            has_modrm = false;
            break;
        default:
            return -1;
        }
        break;

    case 2:
        has_modrm = true;
        if (op == 0x17) {                                       /* ptest */
            effect = FA_ALL;
        } else if (op >= 0xf2) {
            return -1;                                       /* BMI, ADCX */
        }
        break;

    case 3:
        has_modrm = true;
        imm = 1;
        if (op >= 0x60 && op <= 0x63) {                         /* pcmpistri */
            effect = FA_ALL;
        }
        break;
    }

    if (has_modrm) {
        int m, rm;

        FA_NEXT(m);
        rm = m & 7;
        if ((m >> 6) != 3) {
            if (rm == 4) {
                int sib;

                FA_NEXT(sib);
                rm = sib & 7;
            }
            i += (m >> 6) == 1 ? 1 : (m >> 6) == 2 || rm == 5 ? 4 : 0;
        }
    }
    if (imm == 1) {
        int b;

        FA_NEXT(b);
        if (effect == FA_ALL && ((map == 0 && (op == 0xc0 || op == 0xc1)) || (map == 1 && (op == 0xa4 || op == 0xac)))
            && !(b & 31)) {
            return -1;                                       /* a shift by 0 (or 32) */
        }
    } else if (imm == 4) {
        i += data16 ? 2 : 4;
    } else {
        i += imm;
    }
    if (i > avail) {
        return -1;
    }

    *peffect = effect;
    return i;
}
#undef FA_NEXT

/* Code at @pc in host memory, or NULL.  *@avail: the bytes up to the end of the page. */
static const uint8_t *fa_code(DisasContext *s, vaddr pc, int *avail)
{
    DisasContextBase *db = &s->base;

    *avail = -(pc | TARGET_PAGE_MASK);
    if (((pc ^ db->pc_first) & TARGET_PAGE_MASK) == 0) {
        return db->host_addr[0] ? (uint8_t *)db->host_addr[0] + (pc - db->pc_first) : NULL;
    }
    if (tcg_ctx->cpu) {
        CPUState *cs = tcg_ctx->cpu;

        return tlb_vaddr_to_host(cpu_env(cs), pc, MMU_INST_FETCH, cpu_mmu_index(cs, true));
    }
    return NULL;
}

static bool flags_dead_at(DisasContext *s, target_ulong pc)
{
    int need = FA_ALL, avail;
    const uint8_t *p;

    if (!CODE32(s) || !s->jmp_opt || !PE(s) || VM86(s)) {
        return false;
    }
    if (!CODE64(s)) {
        pc = (uint32_t)pc;
    }
    p = fa_code(s, pc, &avail);

    for (int n = 0; n < 16 && p; n++) {
        int64_t jump;
        int effect;
        int len = fa_insn(p, avail, CODE64(s), &effect, &jump);

        if (len < 0) {
            return false;
        }
        if (effect == FA_JUMP) {
            pc += jump;
            if (!CODE64(s)) {
                pc = (uint32_t)pc;
            }
            p = fa_code(s, pc, &avail);
            continue;
        }
        if ((effect >> FA_READ_SHIFT) & need) {
            return false;
        }
        need &= ~effect;
        if (!(need & FA_ALL)) {
            return true;
        }
        pc += len;
        p += len;
        avail -= len;
        if (avail <= 0) {
            p = fa_code(s, pc, &avail);
        }
    }
    return false;
}

#else
static bool flags_dead_at(DisasContext *s, target_ulong pc)
{
    return false;
}
#endif

/* Nothing needs the flags any more. */
static void gen_discard_cc(DisasContext *s)
{
    tcg_gen_discard_tl(cpu_cc_dst);
    tcg_gen_discard_tl(cpu_cc_src);
    tcg_gen_discard_tl(cpu_cc_src2);
    s->cc_op = CC_OP_DYNAMIC;
    s->cc_op_dirty = false;
}

/* The block goes on at @pc: update cc_op unless the flags are not needed there. */
static void gen_end_cc(DisasContext *s, target_ulong pc)
{
    if (flags_dead_at(s, pc)) {
        gen_discard_cc(s);
    } else {
        gen_update_cc_op(s);
    }
}
