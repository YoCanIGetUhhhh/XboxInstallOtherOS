/*
 * direct.c.inc - simple code of a x86 guest (64 or 32 bits) goes straight to code of the host
 *
 * The way through the operations of TCG takes some ten thousand cycles for a block, and every address, flag and
 * constant of an instruction becomes an operation of its own.  But the guest and the host have the same instructions:
 * what programs do most of the time (moves, additions, comparisons, jumps, calls) can be copied, with other registers
 * and with checks for the addresses.  That is what happens here, in one pass over the instructions of the block.
 *
 * A block ends in front of the first instruction that is not known here; if that is one of the first, TCG translates
 * the whole block.  Checks of addresses, slow paths, links between blocks and the data for exceptions are the same as
 * in blocks of TCG, so nothing else has to know which way a block was made.
 *
 * Flags: an instruction of the host leaves the same flags as that of the guest.  They stay in the host's register for
 * as long as they are needed and nothing changes them.  If they are needed after an address check (which changes them)
 * or by an unknown block, the comparison is repeated, or they are stored as TCG would do it.
 *
 * SPDX-License-Identifier: LGPL-2.1-or-later
 */

/* The most instructions in one block */
#define D_MAX_INSNS     96
/* If TCG has to go on within so many instructions, it can do all of them. */
#define D_MIN_INSNS     3
/* Address checks that are used for more than one access, see tcg_group_guest_mem() */
#define D_MAX_GROUPS    3
#define D_MAX_SPAN      512

enum {
    D_NOP,
    D_MOV,          /* dst = src: registers, memory, constants */
    D_MOVX,         /* MOVZX, MOVSX, MOVSXD */
    D_LEA,
    D_ALU,          /* op: ARITH_xxx */
    D_TEST,
    D_UNARY,        /* op: EXT3_NOT, EXT3_NEG */
    D_INCDEC,       /* op: 0 INC, 1 DEC */
    D_SHIFT,        /* op: SHIFT_xxx, by a constant */
    D_SHIFTCL,
    D_IMUL,
    D_MULDIV,       /* op: 4 MUL, 5 IMUL, 6 DIV, 7 IDIV with RAX and RDX */
    D_CMOV,         /* op: condition */
    D_SETCC,
    D_PUSH,
    D_POP,
    D_LEAVE,
    D_CDQ,
    D_CWDE,
    D_XCHG,
    D_BSWAP,
    D_BT,           /* op: OPC_GRPBT_xx */
    D_BITS,         /* op: the last byte of the operation code */
    D_XADD,         /* these two only with memory */
    D_CMPXCHG,
    D_XLD,          /* vector registers: load, store, copy */
    D_XST,
    D_XMOV,
    D_XLOW,
    D_XXOR,
    D_X2G,
    D_G2X,
    /* The end of a block */
    D_JCC,
    D_JMP,
    D_CALL,
    D_RET,
    D_JMP_IND,
    D_CALL_IND,
};

enum {
    DF_C = 1,
    DF_O = 2,
    DF_Z = 4,       /* ZF, SF, PF */
    DF_A = 8,
    DF_ALL = 15,
};

/* The flags that a condition needs, by bits 1 to 3 of the opcode */
static const uint8_t d_cond[8] = {
    DF_O, DF_C, DF_Z, DF_C | DF_Z, DF_Z, DF_Z, DF_O | DF_Z, DF_O | DF_Z
};

#define D_NONE      (-1)
#define D_RIP       (-2)        /* DInsn.base */
#define D_AH        16          /* registers: AH, CH, DH, BH */
#define D_HOST      32          /* DCtx.ra, rb: a register of the host that is kept for the flags */
#define D_RSP       4
#define D_RBP       5

typedef struct DAcc {
    uint32_t sym;               /* what the address is made from, 0: cannot be in a group */
    int32_t ofs;
    uint8_t size;
    bool wr;
} DAcc;

typedef struct DInsn {
    uint8_t kind, op;
    uint8_t ot;                 /* size of the operation */
    uint8_t ot2;                /* D_MOVX: size and sign of the source */
    uint8_t len;
    int8_t dreg, sreg;          /* registers or D_NONE */
    bool mem, mem_dst;          /* one operand is in memory; it is the destination */
    bool has_imm;
    bool aligned;
    bool lock;
    int8_t base, index;
    uint8_t scale, seg;         /* seg: 1 FS, 2 GS */
    uint8_t fr, fw;             /* flags: read, written */
    uint8_t live, need;         /* flags that are needed before and after it */
    uint8_t nb_acc;
    uint16_t ofs;               /* in the page */
    uint16_t wmask;             /* registers that it changes */
    int32_t disp;
    int64_t imm;
    DAcc acc[2];
} DInsn;

typedef struct DGroup {
    uint32_t sym;
    int32_t ofs0;               /* @reg is the place of sym + ofs0 in the host */
    int32_t lo, hi;             /* first and last byte that has been checked */
    bool wr;
    TCGReg reg;
    int last;                   /* the last access, instruction * 2 + number */
} DGroup;

typedef struct DCtx {
    TCGContext *s;
    const TCGDirect *d;
    const TCGDirectEnv *e;
    DInsn *insn;
    int nb, cur;
    bool fail;
    bool touched;               /* something of this instruction has happened */
    bool no_hold;               /* store the flags at once instead of keeping values for them: the second try */
    bool short_of;              /* it failed because there was no register left */
    /* temporary registers: bits.  @held: values that are needed for the flags */
    uint32_t busy, lock, held;
    int8_t holds[16];           /* register of the guest, or D_NONE */
    int8_t where[16];           /* for R8 to R15: register of the host, or D_NONE */
    uint16_t dirty;             /* the memory is older */
    DGroup group[D_MAX_GROUPS];
    int nb_groups;
    /* RSP of the guest is its register + @rsp, see d_add_rsp() */
    int32_t rsp;
    /* flags */
    uint8_t live;               /* needed from here on */
    uint8_t hv, ev;             /* they are in the register of the host; in memory */
    uint8_t ek, eot;            /* how they are in memory: DK_xxx, or 0: from the block before */
    uint8_t rk, rot, rv;        /* how they can be made again: DK_xxx, size, and which */
    bool cheap;                 /* ... and stored without the register of the host */
    int8_t ra, rb;
    int64_t rimm;
    /* the end */
    bool dead_to, dead_next;
    uint64_t next_pc;
} DCtx;

enum {
    DK_NONE, DK_EFLAGS, DK_CMP, DK_SUB, DK_ADD, DK_LOGIC, DK_TEST, DK_RESULT, DK_BT,
    DK_SHL, DK_SAR, DK_MUL, DK_INC, DK_DEC      /* @ra: the result, @rb: see CC_OP_xxx */
};

#define D_TEMPS     (1u << TCG_REG_RAX | 1u << TCG_REG_RCX | 1u << TCG_REG_RDX | \
                     1u << TCG_REG_R10 | 1u << TCG_REG_R11)
#define D_LOW       (1u << TCG_REG_RAX | 1u << TCG_REG_RCX | 1u << TCG_REG_RDX)
#define D_HIGH      (1u << TCG_REG_R10 | 1u << TCG_REG_R11)

/* RAX, RCX, RDX, RBX, RSP, RBP, RSI, RDI of the guest, see tcg_target_pin_regs */
static const uint8_t d_pin[8] = {
    TCG_REG_RSI, TCG_REG_R12, TCG_REG_R14, TCG_REG_R13,
    TCG_REG_RBX, TCG_REG_R9, TCG_REG_R15, TCG_REG_RDI
};

/* ------------------------------------------------------------------------------------------------------------------- */
/* Decoder                                                                                                             */
/* ------------------------------------------------------------------------------------------------------------------- */

typedef struct DCode {
    const uint8_t *p;
    int pos, avail;
    int rex;                    /* or 0 */
    bool code32;
    bool bad;
} DCode;

static inline uint8_t d_u8(DCode *c)
{
    if (c->pos >= c->avail) {
        c->bad = true;
        return 0;
    }
    return c->p[c->pos++];
}

static int64_t d_simm(DCode *c, int size)
{
    int64_t v;

    if (c->pos + size > c->avail) {
        c->bad = true;
        return 0;
    }
    switch (size) {
    case 1:
        v = (int8_t)c->p[c->pos];
        break;
    case 2:
        v = (int16_t)lduw_le_p(c->p + c->pos);
        break;
    case 4:
        v = (int32_t)ldl_le_p(c->p + c->pos);
        break;
    default:
        v = ldq_le_p(c->p + c->pos);
        break;
    }
    c->pos += size;
    return v;
}

/* Registers of 8 bits: without a REX prefix, 4 to 7 are AH to BH. */
static int8_t d_reg(DCode *c, int r, int ot)
{
    return ot == MO_8 && !c->rex && r >= 4 ? D_AH + r - 4 : r;
}

/* ModRM: returns the register field; the other operand is @i->sreg (for now), or in memory */
static int d_modrm(DCode *c, DInsn *i, int *rm_out)
{
    int m = d_u8(c), mod = m >> 6, rm = m & 7, reg = ((m >> 3) & 7) | (c->rex & 4) << 1;

    if (mod == 3) {
        *rm_out = rm | (c->rex & 1) << 3;
        i->mem = false;
        return reg;
    }
    *rm_out = -1;
    i->mem = true;
    i->index = D_NONE;
    i->scale = 0;
    i->disp = 0;
    if (rm == 4) {
        int sib = d_u8(c), x = ((sib >> 3) & 7) | (c->rex & 2) << 2;

        i->scale = sib >> 6;
        i->index = x == 4 ? D_NONE : x;
        if ((sib & 7) == 5 && mod == 0) {
            i->base = D_NONE;
            i->disp = d_simm(c, 4);
        } else {
            i->base = (sib & 7) | (c->rex & 1) << 3;
        }
    } else if (rm == 5 && mod == 0) {
        i->base = c->code32 ? D_NONE : D_RIP;
        i->disp = d_simm(c, 4);
    } else {
        i->base = rm | (c->rex & 1) << 3;
    }
    if (mod == 1) {
        i->disp = d_simm(c, 1);
    } else if (mod == 2) {
        i->disp = d_simm(c, 4);
    }
    return reg;
}

/* An instruction with ModRM: @store: the register is the source */
static void d_operands(DCode *c, DInsn *i, bool store, int ot_reg, int ot_rm)
{
    int rm, reg = d_modrm(c, i, &rm);

    reg = d_reg(c, reg, ot_reg);
    if (rm >= 0) {
        rm = d_reg(c, rm, ot_rm);
    }
    if (store) {
        i->sreg = reg;
        i->dreg = rm;
        i->mem_dst = i->mem;
    } else {
        i->dreg = reg;
        i->sreg = rm;
    }
}

/*
 * One instruction, @page_ofs bytes behind the start of the page.  Returns its
 * length, or 0 if it is not known here.
 */
static int d_decode(const TCGDirect *d, int page_ofs, const uint8_t *p, int avail, DInsn *i)
{
    DCode c = { .p = p, .avail = MIN(avail, 15), .code32 = d->code32 };
    /* The size of addresses, and of the values on the stack */
    const int word = d->code32 ? MO_32 : MO_64;
    int b, ot, rm, reg, prefix = 0;
    bool data16 = false;

    *i = (DInsn) { .dreg = D_NONE, .sreg = D_NONE, .base = D_NONE, .index = D_NONE };

    for (;;) {
        b = d_u8(&c);
        if (b == 0x66) {
            data16 = true;
        } else if (b == 0xf2 || b == 0xf3) {
            prefix = b;
        } else if (b == 0xf0) {
            i->lock = true;
        } else if (b == 0x64 || b == 0x65) {
            i->seg = b - 0x63;
        } else if (b == 0x2e || b == 0x3e || b == 0x26 || b == 0x36) {
            /* no meaning */
        } else {
            break;
        }
        if (c.bad) {
            return 0;
        }
    }
    if ((b & 0xf0) == 0x40 && !c.code32) {
        c.rex = b;
        b = d_u8(&c);
    }
    ot = c.rex & 8 ? MO_64 : data16 ? MO_16 : MO_32;

    if (prefix && b != 0x0f && !(prefix == 0xf3 && b == 0xc3) &&
        !(prefix == 0xf2 && (b == 0xc3 || b == 0xe8 || b == 0xe9 || b == 0xff || (b & 0xf0) == 0x70))) {
        /* REP, XACQUIRE, PAUSE.  But BND in front of a jump is possible. */
        return 0;
    }

    switch (b) {
    case 0x00 ... 0x0e:
    case 0x10 ... 0x3f:
        i->op = b >> 3;
        if ((b & 7) > 5) {
            return 0;
        }
        i->kind = D_ALU;
        i->ot = b & 1 ? ot : MO_8;
        i->fw = DF_ALL;
        i->fr = i->op == ARITH_ADC || i->op == ARITH_SBB ? DF_C : 0;
        if ((b & 7) < 4) {
            d_operands(&c, i, !(b & 2), i->ot, i->ot);
        } else {
            i->dreg = 0;
            i->has_imm = true;
            i->imm = d_simm(&c, i->ot == MO_8 ? 1 : i->ot == MO_16 ? 2 : 4);
        }
        break;

    case 0x40 ... 0x4f:
        if (!c.code32) {
            return 0;
        }
        i->kind = D_INCDEC;
        i->op = (b >> 3) & 1;
        i->ot = ot;
        i->dreg = b & 7;
        i->fw = DF_O | DF_Z | DF_A;
        break;

    case 0x50 ... 0x57:
        if (data16) {
            return 0;
        }
        i->kind = D_PUSH;
        i->ot = word;
        i->sreg = (b & 7) | (c.rex & 1) << 3;
        break;
    case 0x58 ... 0x5f:
        if (data16) {
            return 0;
        }
        i->kind = D_POP;
        i->ot = word;
        i->dreg = (b & 7) | (c.rex & 1) << 3;
        break;
    case 0x68:
    case 0x6a:
        if (data16) {
            return 0;
        }
        i->kind = D_PUSH;
        i->ot = word;
        i->has_imm = true;
        i->imm = d_simm(&c, b == 0x68 ? 4 : 1);
        break;

    case 0x63:
        if (c.code32) {
            return 0;           /* ARPL */
        }
        i->kind = D_MOVX;
        i->ot = ot;
        i->ot2 = MO_SL;
        d_operands(&c, i, false, ot, MO_32);
        if (ot == MO_16) {
            return 0;
        }
        if (ot == MO_32) {
            i->kind = D_MOV;
        }
        break;

    case 0x69:
    case 0x6b:
        i->kind = D_IMUL;
        i->ot = ot;
        d_operands(&c, i, false, ot, ot);
        i->has_imm = true;
        i->imm = d_simm(&c, b == 0x6b ? 1 : ot == MO_16 ? 2 : 4);
        i->fw = DF_ALL;
        break;

    case 0x70 ... 0x7f:
        i->kind = D_JCC;
        i->op = b & 15;
        i->fr = d_cond[i->op >> 1];
        i->imm = d_simm(&c, 1);
        break;

    case 0x80:
    case 0x81:
    case 0x83:
        i->kind = D_ALU;
        i->ot = b == 0x80 ? MO_8 : ot;
        reg = d_modrm(&c, i, &rm);
        i->op = reg & 7;
        i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, i->ot);
        i->mem_dst = i->mem;
        i->has_imm = true;
        i->imm = d_simm(&c, b != 0x81 ? 1 : ot == MO_16 ? 2 : 4);
        i->fw = DF_ALL;
        i->fr = i->op == ARITH_ADC || i->op == ARITH_SBB ? DF_C : 0;
        break;

    case 0x84:
    case 0x85:
        i->kind = D_TEST;
        i->ot = b & 1 ? ot : MO_8;
        d_operands(&c, i, true, i->ot, i->ot);
        i->fw = DF_ALL;
        break;

    case 0x86:
    case 0x87:
        i->kind = D_XCHG;
        i->ot = b & 1 ? ot : MO_8;
        d_operands(&c, i, true, i->ot, i->ot);
        if (i->mem ? i->sreg >= D_AH || d->no_group : i->ot < MO_32) {
            return 0;
        }
        break;
    case 0x90 ... 0x97:
        i->sreg = 0;
        i->dreg = (b & 7) | (c.rex & 1) << 3;
        i->kind = i->dreg ? D_XCHG : D_NOP;
        i->ot = ot;
        if (i->dreg && ot == MO_16) {
            return 0;
        }
        break;

    case 0x88 ... 0x8b:
        i->kind = D_MOV;
        i->ot = b & 1 ? ot : MO_8;
        d_operands(&c, i, !(b & 2), i->ot, i->ot);
        break;
    case 0x8d:
        i->kind = D_LEA;
        i->ot = ot;
        d_operands(&c, i, false, ot, ot);
        if (!i->mem || ot == MO_16) {
            return 0;
        }
        i->mem = false;         /* only the address */
        break;

    case 0x98:
        i->kind = D_CWDE;
        i->ot = ot;
        i->dreg = i->sreg = 0;
        break;
    case 0x99:
        i->kind = D_CDQ;
        i->ot = ot;
        if (ot == MO_16) {
            return 0;
        }
        break;

    case 0xa0 ... 0xa3:
        if (!c.code32) {
            return 0;
        }
        i->kind = D_MOV;
        i->ot = b & 1 ? ot : MO_8;
        i->mem = true;
        i->mem_dst = b & 2;
        *(b & 2 ? &i->sreg : &i->dreg) = 0;
        i->disp = d_simm(&c, 4);
        break;

    case 0xa8:
    case 0xa9:
        i->kind = D_TEST;
        i->ot = b & 1 ? ot : MO_8;
        i->dreg = 0;
        i->has_imm = true;
        i->imm = d_simm(&c, i->ot == MO_8 ? 1 : i->ot == MO_16 ? 2 : 4);
        i->fw = DF_ALL;
        break;

    case 0xb0 ... 0xb7:
        i->kind = D_MOV;
        i->ot = MO_8;
        i->dreg = d_reg(&c, (b & 7) | (c.rex & 1) << 3, MO_8);
        i->has_imm = true;
        i->imm = d_simm(&c, 1);
        break;
    case 0xb8 ... 0xbf:
        i->kind = D_MOV;
        i->ot = ot;
        i->dreg = (b & 7) | (c.rex & 1) << 3;
        i->has_imm = true;
        i->imm = d_simm(&c, ot == MO_64 ? 8 : ot == MO_16 ? 2 : 4);
        break;

    case 0xc0:
    case 0xc1:
    case 0xd0 ... 0xd3:
        reg = d_modrm(&c, i, &rm);
        i->op = reg & 7;
        i->ot = b & 1 ? ot : MO_8;
        i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, i->ot);
        i->mem_dst = i->mem;
        if (i->op == 2 || i->op == 3 || i->op == 6) {
            return 0;           /* RCL, RCR */
        }
        if (b >= 0xd2) {
            i->kind = D_SHIFTCL;
            if (i->mem) {
                return 0;
            }
            break;
        }
        i->kind = D_SHIFT;
        i->has_imm = true;
        i->imm = (b < 0xd0 ? d_simm(&c, 1) : 1) & (ot == MO_64 && i->ot != MO_8 ? 63 : 31);
        if (!i->imm || (i->ot < MO_32 && i->imm >= (8 << i->ot))) {
            return 0;
        }
        i->fw = i->op < 2 ? DF_C | DF_O : DF_ALL;
        break;

    case 0xc2:
    case 0xc3:
        if (data16) {
            return 0;
        }
        i->kind = D_RET;
        i->ot = word;
        i->imm = b == 0xc2 ? (uint16_t)d_simm(&c, 2) : 0;
        break;

    case 0xc6:
    case 0xc7:
        i->kind = D_MOV;
        i->ot = b & 1 ? ot : MO_8;
        reg = d_modrm(&c, i, &rm);
        if (reg & 7) {
            return 0;
        }
        i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, i->ot);
        i->mem_dst = i->mem;
        i->has_imm = true;
        i->imm = d_simm(&c, i->ot == MO_8 ? 1 : i->ot == MO_16 ? 2 : 4);
        break;

    case 0xc9:
        if (data16) {
            return 0;
        }
        i->kind = D_LEAVE;
        i->ot = word;
        break;

    case 0xe8:
    case 0xe9:
    case 0xeb:
        if (data16) {
            return 0;
        }
        i->kind = b == 0xe8 ? D_CALL : D_JMP;
        i->ot = word;
        i->imm = d_simm(&c, b == 0xeb ? 1 : 4);
        break;

    case 0x8f:
        reg = d_modrm(&c, i, &rm);
        if (data16 || reg & 7) {
            return 0;           /* XOP */
        }
        i->kind = D_POP;
        i->ot = word;
        i->dreg = rm;
        i->mem_dst = i->mem;
        if (i->base == D_RSP) {
            i->disp += 1 << word;       /* the address is that with the new RSP */
        }
        break;

    case 0xf6:
    case 0xf7:
        i->ot = b & 1 ? ot : MO_8;
        reg = d_modrm(&c, i, &rm);
        i->op = reg & 7;
        i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, i->ot);
        i->mem_dst = i->mem;
        switch (i->op) {
        case 0:
        case 1:
            i->kind = D_TEST;
            i->has_imm = true;
            i->imm = d_simm(&c, i->ot == MO_8 ? 1 : i->ot == MO_16 ? 2 : 4);
            i->fw = DF_ALL;
            break;
        case EXT3_NOT:
            i->kind = D_UNARY;
            break;
        case EXT3_NEG:
            i->kind = D_UNARY;
            i->fw = DF_ALL;
            break;
        default:
            if (i->ot < MO_32) {
                return 0;
            }
            i->kind = D_MULDIV;
            i->sreg = rm;
            i->dreg = D_NONE;
            i->mem_dst = false;
            i->fw = i->op < 6 ? DF_ALL : 0;     /* DIV: undefined, so they stay */
            break;
        }
        break;

    case 0xfe:
    case 0xff:
        reg = d_modrm(&c, i, &rm);
        i->op = reg & 7;
        i->ot = b & 1 ? ot : MO_8;
        switch (i->op) {
        case 0:
        case 1:
            i->kind = D_INCDEC;
            i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, i->ot);
            i->mem_dst = i->mem;
            i->fw = DF_O | DF_Z | DF_A;
            break;
        case 2:
        case 4:
        case 6:
            if (b == 0xfe || data16) {
                return 0;
            }
            i->kind = i->op == 2 ? D_CALL_IND : i->op == 4 ? D_JMP_IND : D_PUSH;
            i->ot = word;
            i->sreg = rm;
            break;
        default:
            return 0;
        }
        if (prefix && i->kind != D_CALL_IND && i->kind != D_JMP_IND) {
            return 0;
        }
        break;

    case 0x0f:
        b = d_u8(&c);
        if (prefix == 0xf2 && (b & 0xf0) == 0x80) {
            prefix = 0;         /* BND JCC */
        }
        switch (b) {
        case 0x10:
        case 0x11:
        case 0x28:
        case 0x29:
        case 0x6f:
        case 0x7f:
        case 0x7e:
        case 0xd6:
            {
                bool store = b != 0x10 && b != 0x28 && b != 0x6f && b != 0x7e;
                int size = MO_128;

                if (data16 && prefix) {
                    return 0;
                }
                if (b < 0x12) {
                    size = prefix == 0xf3 ? MO_32 : prefix == 0xf2 ? MO_64 : MO_128;
                } else if (b < 0x30) {
                    if (prefix) {
                        return 0;
                    }
                    i->aligned = true;
                } else if (b == 0x7e) {
                    if (data16) {
                        /* a general register or memory = the lowest part */
                        i->kind = D_X2G;
                        i->ot = c.rex & 8 ? MO_64 : MO_32;
                        d_operands(&c, i, true, MO_128, i->ot);
                        break;
                    }
                    if (prefix != 0xf3) {
                        return 0;
                    }
                    size = MO_64;
                } else if (b == 0xd6) {
                    if (!data16) {
                        return 0;
                    }
                    size = MO_64;
                } else {
                    if (!data16 && prefix != 0xf3) {
                        return 0;
                    }
                    i->aligned = data16;
                }
                i->ot = size;
                d_operands(&c, i, store, MO_128, MO_128);
                if (i->mem) {
                    i->kind = store ? D_XST : D_XLD;
                } else {
                    i->aligned = false;
                    i->kind = size == MO_128 ? D_XMOV : b < 0x12 ? D_XLOW : D_XLD;
                }
            }
            break;
        case 0x6e:
            if (!data16 || prefix) {
                return 0;
            }
            i->kind = D_G2X;
            i->ot = c.rex & 8 ? MO_64 : MO_32;
            d_operands(&c, i, false, MO_128, i->ot);
            break;
        case 0x57:
        case 0xef:
            if (prefix || (b == 0xef && !data16)) {
                return 0;
            }
            i->kind = D_XXOR;
            i->ot = MO_128;
            d_operands(&c, i, false, MO_128, MO_128);
            if (i->mem) {
                return 0;
            }
            break;

        case 0x0d:
        case 0x18 ... 0x1f:
            /* PREFETCH, ENDBR64, NOP with an address */
            d_modrm(&c, i, &rm);
            *i = (DInsn) { .kind = D_NOP, .dreg = D_NONE, .sreg = D_NONE, .base = D_NONE, .index = D_NONE };
            break;

        case 0x40 ... 0x4f:
            i->kind = D_CMOV;
            i->ot = ot;
            i->op = b & 15;
            i->fr = d_cond[i->op >> 1];
            d_operands(&c, i, false, ot, ot);
            break;
        case 0x80 ... 0x8f:
            if (data16) {
                return 0;
            }
            i->kind = D_JCC;
            i->op = b & 15;
            i->fr = d_cond[i->op >> 1];
            i->imm = d_simm(&c, 4);
            break;
        case 0x90 ... 0x9f:
            i->kind = D_SETCC;
            i->ot = MO_8;
            i->op = b & 15;
            i->fr = d_cond[i->op >> 1];
            d_modrm(&c, i, &rm);
            i->dreg = rm < 0 ? D_NONE : d_reg(&c, rm, MO_8);
            i->mem_dst = i->mem;
            break;

        case 0xa3:
        case 0xab:
        case 0xb3:
        case 0xbb:
            i->kind = D_BT;
            i->ot = ot;
            i->op = (b >> 3) & 7;
            d_operands(&c, i, true, ot, ot);
            if (i->mem) {
                return 0;       /* can be anywhere in memory */
            }
            i->fw = DF_C;
            break;
        case 0xba:
            i->kind = D_BT;
            i->ot = ot;
            reg = d_modrm(&c, i, &rm);
            i->op = reg & 7;
            i->dreg = rm;
            i->mem_dst = i->mem;
            i->has_imm = true;
            i->imm = d_simm(&c, 1) & ((8 << ot) - 1);
            if (i->op < 4 || (i->mem && d->no_group && i->op != OPC_GRPBT_BT)) {
                return 0;
            }
            i->fw = DF_C;
            break;

        case 0xb0:
        case 0xb1:
        case 0xc0:
        case 0xc1:
            i->kind = b < 0xc0 ? D_CMPXCHG : D_XADD;
            i->ot = b & 1 ? ot : MO_8;
            d_operands(&c, i, true, i->ot, i->ot);
            if (!i->mem || i->sreg >= D_AH || d->no_group) {
                return 0;
            }
            i->fw = DF_ALL;
            break;

        case 0xaf:
            i->kind = D_IMUL;
            i->ot = ot;
            d_operands(&c, i, false, ot, ot);
            i->fw = DF_ALL;
            break;

        case 0xb6:
        case 0xb7:
        case 0xbe:
        case 0xbf:
            i->kind = D_MOVX;
            i->ot = ot;
            i->ot2 = (b & 1) | (b & 8 ? MO_SIGN : 0);
            d_operands(&c, i, false, ot, b & 1);
            break;

        case 0xb8:
        case 0xbc:
        case 0xbd:
            if (prefix == 0xf2 || (b == 0xb8 && !prefix) ||
                (prefix && !(b == 0xb8 ? d->popcnt : b == 0xbc ? d->bmi1 : d->lzcnt))) {
                return 0;
            }
            i->kind = D_BITS;
            i->ot = ot;
            i->op = b;
            i->has_imm = false;
            i->imm = prefix != 0;
            d_operands(&c, i, false, ot, ot);
            i->fw = DF_ALL;
            break;

        case 0xc8 ... 0xcf:
            if (ot == MO_16) {
                return 0;
            }
            i->kind = D_BSWAP;
            i->ot = ot;
            i->dreg = (b & 7) | (c.rex & 1) << 3;
            break;

        default:
            return 0;
        }
        /* The others would be another instruction. */
        if (prefix && i->kind != D_NOP && i->kind != D_BITS && (i->kind < D_XLD || i->kind > D_G2X)) {
            return 0;
        }
        break;

    default:
        return 0;
    }

    if (c.bad || (d->no_sse && i->kind >= D_XLD && i->kind <= D_G2X)) {
        return 0;
    }
    if (i->lock &&
        (!i->mem_dst || d->no_group ||
         !(i->kind == D_XADD || i->kind == D_CMPXCHG || i->kind == D_XCHG || i->kind == D_INCDEC || i->kind == D_UNARY ||
           (i->kind == D_BT && i->op != OPC_GRPBT_BT) ||
           (i->kind == D_ALU && i->op != ARITH_CMP && i->op != ARITH_ADC && i->op != ARITH_SBB)))) {
        /* not possible, or a second try: TCG does it with a function */
        return 0;
    }
    i->len = c.pos;
    if (i->base == D_RIP) {
        int64_t v = (int64_t)page_ofs + i->len + i->disp;

        if (v != (int32_t)v) {
            return 0;
        }
        i->disp = v;            /* from the start of the page */
    }
    return i->len;
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* What the instructions of a block need from each other                                                               */
/* ------------------------------------------------------------------------------------------------------------------- */

static inline int d_full(int r)
{
    return r >= D_AH ? r - D_AH : r;
}

/* Which registers change, and which addresses differ only by a constant? */
static void d_analyze(DInsn *insn, int nb, int word)
{
    uint32_t sym[16], next = 32;
    int32_t ofs[16];
    const int size = 1 << word;

    for (int r = 0; r < 16; r++) {
        sym[r] = r + 1;
        ofs[r] = 0;
    }
    for (int k = 0; k < nb; k++) {
        DInsn *i = &insn[k];
        int n = 0, dst = i->dreg >= 0 && !i->mem_dst ? d_full(i->dreg) : -1;
        int64_t to = 0;
        uint32_t to_sym = 0;
        bool stack = false;

        if (i->mem) {
            DAcc *a = &i->acc[n++];

            a->size = 1 << (i->kind == D_MOVX ? i->ot2 & MO_SIZE : i->ot);
            a->wr = i->mem_dst && i->kind != D_TEST && !(i->kind == D_ALU && i->op == ARITH_CMP) &&
                    !(i->kind == D_BT && i->op == OPC_GRPBT_BT);
            if (i->base >= 0 && i->index < 0 && !i->seg && !i->aligned) {
                int64_t v = (int64_t)ofs[i->base] + i->disp;

                if (v == (int32_t)v) {
                    a->sym = sym[i->base];
                    a->ofs = v;
                }
            } else if ((i->base == D_RIP || (word == MO_32 && i->base < 0 && i->index < 0)) && !i->seg && !i->aligned) {
                a->sym = 31;
                a->ofs = i->disp;
            }
        }

        switch (i->kind) {
        case D_PUSH:
        case D_CALL:
        case D_CALL_IND:
            i->acc[n].sym = sym[D_RSP];
            i->acc[n].ofs = ofs[D_RSP] - size;
            i->acc[n].size = size;
            i->acc[n++].wr = true;
            ofs[D_RSP] -= size;
            i->wmask = 1 << D_RSP;
            stack = true;
            break;
        case D_POP:
        case D_RET:
            if (n) {
                i->acc[1] = i->acc[0];          /* POP [mem]: first the stack */
                i->acc[0] = (DAcc) { 0 };
            }
            i->acc[0].sym = sym[D_RSP];
            i->acc[0].ofs = ofs[D_RSP];
            i->acc[0].size = size;
            n++;
            ofs[D_RSP] += size + (i->kind == D_RET ? i->imm : 0);
            i->wmask = 1 << D_RSP;
            break;
        case D_LEAVE:
            i->acc[n].sym = sym[D_RBP];
            i->acc[n].ofs = ofs[D_RBP];
            i->acc[n++].size = size;
            sym[D_RSP] = sym[D_RBP];
            ofs[D_RSP] = ofs[D_RBP] + size;
            sym[D_RBP] = next++;
            ofs[D_RBP] = 0;
            i->wmask = 1 << D_RSP | 1 << D_RBP;
            break;
        case D_CDQ:
            i->wmask = 1 << 2;
            sym[2] = next++;
            ofs[2] = 0;
            break;
        case D_MULDIV:
            i->wmask = 1 << 0 | 1 << 2;
            sym[0] = next++;
            ofs[0] = 0;
            sym[2] = next++;
            ofs[2] = 0;
            break;
        case D_XCHG:
        case D_XADD:
            i->wmask = (i->mem ? 0 : 1 << i->dreg) | 1 << i->sreg;
            sym[i->sreg] = next++;
            ofs[i->sreg] = 0;
            break;
        case D_CMPXCHG:
            i->wmask = 1 << 0;
            sym[0] = next++;
            ofs[0] = 0;
            break;
        case D_MOV:
            if (i->ot == word && i->sreg >= 0) {
                to_sym = sym[i->sreg];
                to = ofs[i->sreg];
            }
            break;
        case D_LEA:
            if (i->ot == word && i->index < 0 && i->base >= 0) {
                to_sym = sym[i->base];
                to = (int64_t)ofs[i->base] + i->disp;
            }
            break;
        case D_ALU:
            if (i->op == ARITH_CMP) {
                dst = -1;
            } else if (i->ot == word && dst >= 0 && i->has_imm && (i->op == ARITH_ADD || i->op == ARITH_SUB)) {
                to_sym = sym[dst];
                to = ofs[dst] + (i->op == ARITH_ADD ? i->imm : -i->imm);
            }
            break;
        case D_TEST:
            dst = -1;
            break;
        case D_BT:
            if (i->op == OPC_GRPBT_BT) {
                dst = -1;
            }
            break;
        case D_XLD:
        case D_XMOV:
        case D_XLOW:
        case D_XXOR:
        case D_G2X:
            dst = -1;           /* a vector register */
            break;
        case D_XST:
            dst = -1;
            break;
        default:
            break;
        }
        (void)stack;
        i->nb_acc = n;
        if (dst >= 0) {
            i->wmask |= 1 << dst;
            if (to_sym && to == (int32_t)to) {
                sym[dst] = to_sym;
                ofs[dst] = to;
            } else {
                sym[dst] = next++;
                ofs[dst] = 0;
            }
        }
        /* Offsets of the stack pointer cannot overflow in a block, but others could. */
        if (abs(ofs[D_RSP]) > (1 << 30)) {
            sym[D_RSP] = next++;
            ofs[D_RSP] = 0;
        }
    }
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* Registers                                                                                                           */
/* ------------------------------------------------------------------------------------------------------------------- */

static inline intptr_t d_env(DCtx *c, int g)
{
    return c->e->regs + g * 8;
}

/* The size of addresses, and of the values on the stack; 32 bit programs have only 8 registers. */
static inline MemOp d_word(DCtx *c)
{
    return c->d->code32 ? MO_32 : MO_64;
}

/* LEA for an address of the guest */
static inline int d_opc_lea(DCtx *c)
{
    return OPC_LEA + (c->d->code32 ? 0 : P_REXW);
}

static inline int d_rexw(int ot)
{
    return ot == MO_64 ? P_REXW : 0;
}

/* Prefixes for the usual operations with a ModRM byte (the lowest bit of the operation code: not 8 bits) */
static inline int d_size(int ot)
{
    return ot == MO_64 ? P_REXW | 1 : ot == MO_16 ? P_DATA16 | 1 : ot == MO_32 ? 1 : 0;
}

static void d_store_reg(DCtx *c, int g)
{
    tcg_out_st(c->s, TCG_TYPE_I64, c->where[g], TCG_AREG0, d_env(c, g));
    c->dirty &= ~(1 << g);
}

/* The register for RSP gets its value; keeps the flags. */
static void d_sync_rsp(DCtx *c)
{
    if (c->rsp) {
        tcg_out_modrm_offset(c->s, d_opc_lea(c), d_pin[D_RSP], d_pin[D_RSP], c->rsp);
        c->rsp = 0;
    }
}

/* R8 to R15 have to be in memory, and RSP in its register. */
static void d_flush(DCtx *c)
{
    d_sync_rsp(c);
    while (c->dirty) {
        d_store_reg(c, ctz32(c->dirty));
    }
}

static void d_drop(DCtx *c, int g)
{
    int t = c->where[g];

    if (t >= 0) {
        c->busy &= ~(1u << t);
        c->holds[t] = D_NONE;
        c->where[g] = D_NONE;
        c->dirty &= ~(1 << g);
    }
}

static void d_drop_group(DCtx *c, int n)
{
    c->busy &= ~(1u << c->group[n].reg);
    c->group[n] = c->group[--c->nb_groups];
}

/* Does this instruction read the general register @g (R8 to R15)? */
static bool d_reads(const DInsn *i, int g)
{
    if (i->base == g || i->index == g) {
        return true;
    }
    if (i->sreg == g && (i->kind < D_XLD || i->kind > D_X2G)) {
        return true;
    }
    if (i->dreg != g) {
        return false;
    }
    switch (i->kind) {
    case D_MOV:
    case D_MOVX:
    case D_LEA:
        return i->ot < MO_32;
    case D_IMUL:
        return i->ot < MO_32 || !i->has_imm;
    case D_POP:
        return false;
    case D_XLD ... D_G2X:
        return false;
    default:
        return true;
    }
}

/* Which instruction reads this register again?  INT_MAX: none in this block */
static int d_next_use(DCtx *c, int g)
{
    for (int k = c->cur + 1; k < c->nb; k++) {
        if (d_reads(&c->insn[k], g)) {
            return k;
        }
        if (c->insn[k].wmask & (1 << g)) {
            break;
        }
    }
    return INT_MAX;
}

/* A temporary register for this instruction, if possible one of @prefer */
static TCGReg d_temp(DCtx *c, uint32_t prefer)
{
    uint32_t free = D_TEMPS & ~c->busy & ~c->lock;
    int best = -1, best_use = -1;

    if (!free) {
        for (int t = 0; t < 12; t++) {
            int g = c->holds[t], use;

            if (!(D_TEMPS >> t & 1) || (c->lock >> t & 1) || g < 0) {
                continue;
            }
            use = d_next_use(c, g);
            if (use == INT_MAX && !(c->dirty >> g & 1)) {
                use--;
            }
            if (use > best_use) {
                best = t;
                best_use = use;
            }
        }
        if (best >= 0) {
            int g = c->holds[best];

            if (c->dirty >> g & 1) {
                d_store_reg(c, g);
            }
            d_drop(c, g);
        } else {
            for (int n = c->nb_groups - 1; n >= 0; n--) {
                if (!(c->lock >> c->group[n].reg & 1)) {
                    d_drop_group(c, n);
                    break;
                }
            }
        }
        free = D_TEMPS & ~c->busy & ~c->lock;
        if (!free) {
            c->fail = true;
            c->short_of = true;
            return TCG_REG_RAX;
        }
    }
    if (free & prefer) {
        free &= prefer;
    }
    c->lock |= free & -free;
    return ctz32(free);
}

/* @t (RCX, RAX) for this instruction: nothing else can be in it. */
static void d_take(DCtx *c, TCGReg t)
{
    if (c->busy >> t & 1) {
        int g = c->holds[t];

        if (c->held >> t & 1) {
            TCGReg n = d_temp(c, D_LOW);

            tcg_out_mov(c->s, TCG_TYPE_I64, n, t);
            c->held ^= 1u << t | 1u << n;
            c->busy ^= 1u << t | 1u << n;
            c->ra = c->ra == (D_HOST | t) ? D_HOST | n : c->ra;
            c->rb = c->rb == (D_HOST | t) ? D_HOST | n : c->rb;
        } else if (g >= 0) {
            if (c->dirty >> g & 1) {
                d_store_reg(c, g);
            }
            d_drop(c, g);
        } else {
            for (int n = 0; n < c->nb_groups; n++) {
                if (c->group[n].reg == t) {
                    d_drop_group(c, n);
                    break;
                }
            }
        }
    }
    c->lock |= 1u << t;
}

/* The register of the host that has the value of @g */
static TCGReg d_use(DCtx *c, int g)
{
    TCGReg t;

    if (g < 8) {
        return d_pin[g];
    }
    g_assert(g < 16);
    if (c->where[g] >= 0) {
        c->lock |= 1u << c->where[g];
        return c->where[g];
    }
    t = d_temp(c, D_LOW);
    tcg_out_ld(c->s, TCG_TYPE_I64, t, TCG_AREG0, d_env(c, g));
    c->where[g] = t;
    c->holds[t] = g;
    c->busy |= 1u << t;
    return t;
}

/* The register of the host for a new value of @g */
static TCGReg d_def(DCtx *c, int g)
{
    TCGReg t;

    if (g < 8) {
        return d_pin[g];
    }
    if (c->where[g] >= 0) {
        c->lock |= 1u << c->where[g];
        return c->where[g];
    }
    t = d_temp(c, D_LOW);
    c->where[g] = t;
    c->holds[t] = g;
    c->busy |= 1u << t;
    return t;
}

/* How the flags have been made is not known any more. */
static void d_forget_flags(DCtx *c)
{
    /* Registers that are kept for the next flags stay. */
    uint32_t held = (c->ra >= D_HOST ? 1u << (c->ra - D_HOST) : 0) | (c->rb >= D_HOST ? 1u << (c->rb - D_HOST) : 0);

    c->rk = DK_NONE;
    c->rv = 0;
    c->cheap = false;
    c->ra = c->rb = D_NONE;
    c->busy &= ~held;
    c->held &= ~held;
}

/* The comparison that has set the flags cannot be repeated any more if it was with @g. */
static void d_changed(DCtx *c, int g)
{
    if (c->rk && (g == c->ra || g == c->rb)) {
        d_forget_flags(c);
    }
}

/* Keep a temporary register: a value for DCtx.ra or rb */
static int d_hold(DCtx *c, TCGReg t)
{
    /* d_temp() has none left: the same register as before, and the block is given up at the end of the instruction */
    tcg_debug_assert(c->fail || !(c->busy >> t & 1));
    c->held |= 1u << t;
    c->busy |= 1u << t;
    return D_HOST | t;
}

/* How many temporary registers can be used without giving up something? */
static int d_spare(DCtx *c)
{
    return ctpop32(D_TEMPS & ~c->busy & ~c->lock);
}

/* @r = a constant, without a change of flags that are needed */
static void d_movi(DCtx *c, TCGReg r, int64_t v)
{
    if (v == 0 && (c->hv & c->live)) {
        /* XOR would change them. */
        tcg_out_opc(c->s, OPC_MOVL_Iv + LOWREGMASK(r), 0, r, 0);
        tcg_out32(c->s, 0);
    } else {
        tcg_out_movi(c->s, TCG_TYPE_I64, r, v);
    }
}

/* @g has a new value. */
static void d_set(DCtx *c, int g)
{
    if (g >= 8) {
        c->dirty |= 1 << g;
    }
    d_changed(c, g);
}

/* An operand of 8 bits: a register whose lowest byte has it */
static TCGReg d_use8(DCtx *c, int g)
{
    TCGReg t;

    if (g < D_AH) {
        return d_use(c, g);
    }
    t = d_temp(c, D_LOW);
    /* rorx: does not change the flags */
    tcg_out_vex_modrm(c->s, OPC_RORX, t, 0, d_pin[g - D_AH]);
    tcg_out8(c->s, 8);
    return t;
}

static TCGReg d_use_ot(DCtx *c, int g, int ot)
{
    return ot == MO_8 ? d_use8(c, g) : d_use(c, g);
}

/* AH to BH = the lowest byte of @t, which changes */
static void d_set_high(DCtx *c, int g, TCGReg t)
{
    TCGReg r = d_pin[g - D_AH], u = d_temp(c, D_LOW);

    tcg_out_vex_modrm(c->s, OPC_RORX + P_REXW, u, 0, r);
    tcg_out8(c->s, 8);
    tcg_out_modrm(c->s, OPC_MOVB_EvGv | P_REXB_R | P_REXB_RM, t, u);
    tcg_out_vex_modrm(c->s, OPC_RORX + P_REXW, r, 0, u);
    tcg_out8(c->s, 56);
    d_set(c, g - D_AH);
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* Flags                                                                                                               */
/* ------------------------------------------------------------------------------------------------------------------- */

static void d_imm(TCGContext *s, int64_t v, int ot)
{
    if (ot == MO_8) {
        tcg_out8(s, v);
    } else if (ot == MO_16) {
        tcg_out16(s, v);
    } else {
        tcg_out32(s, v);
    }
}

static void d_cc_op(DCtx *c, int op)
{
    tcg_out_sti(c->s, TCG_TYPE_I32, op, TCG_AREG0, c->e->cc_op);
}

/* An operand of what has made the flags: DCtx.ra or rb */
static inline TCGReg d_operand(DCtx *c, int r)
{
    return r >= D_HOST ? r - D_HOST : d_use(c, r);
}

/* From the flags register of the host to memory (slow: see d_flags_stay()).  It is lost. */
static void d_store_eflags(DCtx *c)
{
    TCGContext *s = c->s;
    TCGReg t = d_temp(c, D_LOW);

    tcg_out8(s, 0x9c);                              /* pushfq */
    tcg_out_pop(s, t);
    tgen_arithi(s, ARITH_AND, t, 0x8d5, 0);         /* O S Z A P C */
    tcg_out_st(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_src);
    d_cc_op(c, c->e->cc_eflags);
    c->ev = c->hv;
    c->ek = DK_EFLAGS;
    c->hv = 0;
}

/* Store the operands of the last comparison or addition, as TCG does. */
static void d_store_cheap(DCtx *c)
{
    TCGContext *s = c->s;
    int ext = d_size(c->rot) & ~1, op, k = c->rk;
    TCGReg a = d_operand(c, c->ra), b = c->rb >= 0 ? d_operand(c, c->rb) : a, t;

    switch (k) {
    case DK_CMP:
    case DK_TEST:
        t = a;
        if (c->ra < D_HOST) {
            t = d_temp(c, D_LOW);
            tcg_out_mov(s, c->rot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, t, a);
        }
        if (c->rb >= 0) {
            tgen_arithr(s, (k == DK_CMP ? ARITH_SUB : ARITH_AND) + (ext & P_REXW), t, b);
        } else {
            tgen_arithi(s, (k == DK_CMP ? ARITH_SUB : ARITH_AND) + (ext & P_REXW), t, c->rimm, 1);
        }
        a = t;
        c->hv = 0;
        if (k == DK_CMP) {
            k = DK_SUB;
            op = c->e->cc_subb;
        } else {
            k = DK_LOGIC;
            op = c->e->cc_logicb;
        }
        if (c->ra >= D_HOST) {
            /* It has changed. */
            c->rk = DK_NONE;
        }
        break;
    case DK_SUB:
        op = c->e->cc_subb;
        break;
    case DK_ADD:
        op = c->e->cc_addb;
        break;
    case DK_SHL:
        op = c->e->cc_shlb;
        break;
    case DK_SAR:
        op = c->e->cc_sarb;
        break;
    case DK_MUL:
        op = c->e->cc_mulb;
        break;
    case DK_INC:
        op = c->e->cc_incb;
        break;
    case DK_DEC:
        op = c->e->cc_decb;
        break;
    default:
        op = c->e->cc_logicb;
        break;
    }
    tcg_out_st(s, TCG_TYPE_I64, a, TCG_AREG0, c->e->cc_dst);
    if (k != DK_LOGIC) {
        if (c->rb < 0) {
            tcg_out_sti(s, TCG_TYPE_I64, c->rimm, TCG_AREG0, c->e->cc_src);
        } else {
            if (c->rot < MO_32) {
                /* TCG extends them. */
                t = d_temp(c, D_LOW);
                if (c->rot == MO_8) {
                    tcg_out_ext8u(s, t, b);
                } else {
                    tcg_out_ext16u(s, t, b);
                }
                b = t;
            }
            tcg_out_st(s, TCG_TYPE_I64, b, TCG_AREG0, c->e->cc_src);
        }
    }
    d_cc_op(c, op + c->rot);
    c->ev = DF_ALL;
    c->ek = k;
    c->eot = c->rot;
    if (!c->rk) {
        d_forget_flags(c);
    }
}

/* Do again what has set the flags, with these registers (@b: or in memory, if it is negative). */
static void d_repeat(DCtx *c, TCGReg a, int b)
{
    TCGContext *s = c->s;
    int ext = d_size(c->rot) & ~1, b8 = c->rot == MO_8 ? P_REXB_R | P_REXB_RM : 0;

    switch (c->rk) {
    case DK_CMP:
        if (c->rb >= 0) {
            int opc = (c->rot == MO_8 ? 0x3a : 0x3b) + ext;

            if (b >= 0) {
                tcg_out_modrm(s, opc + b8, a, b);
            } else {
                tcg_out_modrm_offset(s, opc + (b8 & P_REXB_R), a, TCG_AREG0, d_env(c, c->rb));
            }
        } else if (c->rot != MO_8 && c->rimm == (int8_t)c->rimm) {
            tcg_out_modrm(s, OPC_ARITH_EvIb + ext, ARITH_CMP, a);
            tcg_out8(s, c->rimm);
        } else {
            tcg_out_modrm(s, (c->rot == MO_8 ? OPC_ARITH_EbIb : OPC_ARITH_EvIz) + ext + (b8 & P_REXB_RM), ARITH_CMP, a);
            d_imm(s, c->rimm, c->rot);
        }
        break;
    case DK_TEST:
        if (c->rb >= 0) {
            int opc = (c->rot == MO_8 ? OPC_TESTB : OPC_TESTL) + ext;

            if (b >= 0) {
                tcg_out_modrm(s, opc + b8, a, b);
            } else {
                tcg_out_modrm_offset(s, opc + (b8 & P_REXB_R), a, TCG_AREG0, d_env(c, c->rb));
            }
        } else {
            tcg_out_modrm(s, (c->rot == MO_8 ? OPC_GRP3_Eb : OPC_GRP3_Ev) + ext + (b8 & P_REXB_RM), EXT3_TESTi, a);
            d_imm(s, c->rimm, c->rot);
        }
        break;
    case DK_BT:
        if (c->rb < 0) {
            tcg_out_modrm(s, OPC_GRPBT + ext, OPC_GRPBT_BT, a);
            tcg_out8(s, c->rimm);
        } else if (b >= 0) {
            tcg_out_modrm(s, (0xa3 | P_EXT) + ext, b, a);
        } else {
            c->fail = true;
        }
        break;
    default:
        /* The result is enough for some of them. */
        tcg_out_modrm(s, (c->rot == MO_8 ? OPC_TESTB : OPC_TESTL) + ext + b8, a, a);
        break;
    }
}

static void d_remake(DCtx *c)
{
    TCGReg a = d_operand(c, c->ra);

    d_repeat(c, a, c->rb >= 0 ? d_operand(c, c->rb) : 0);
    c->hv = c->rv;
}

/* From memory, where this block or the one before (see d_guess_flags()) has put them.  @m: which are needed */
static void d_load_flags(DCtx *c, uint8_t m)
{
    TCGContext *s = c->s;
    int ext = d_size(c->eot) & ~1, b = c->eot == MO_8 ? P_REXB_R : 0, w = c->eot != MO_8;
    TCGReg t;

    if (!(m & ~DF_C) && (c->ek == DK_EFLAGS || c->ek == DK_INC || c->ek == DK_DEC || c->ek == DK_SAR ||
                         c->ek == DK_SHL)) {
        /* One bit is CF. */
        int bit = c->ek == DK_SHL ? (8 << c->eot) - 1 : 0;

        tcg_out_modrm_offset(s, OPC_GRPBT + (bit > 31 ? P_REXW : 0), OPC_GRPBT_BT, TCG_AREG0, c->e->cc_src);
        tcg_out8(s, bit);
        c->hv = DF_C;
        return;
    }
    switch (c->ek) {
    case DK_EFLAGS:
        tcg_out_modrm_offset(s, OPC_GRP5, 6 /* push */, TCG_AREG0, c->e->cc_src);
        tcg_out8(s, 0x9d);                          /* popfq */
        break;
    case DK_SUB:
        t = d_temp(c, D_LOW);
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_dst);
        tcg_out_modrm_offset(s, (0x02 | w) + ext + b, t, TCG_AREG0, c->e->cc_src);
        tcg_out_modrm_offset(s, (0x3a | w) + ext + b, t, TCG_AREG0, c->e->cc_src);
        break;
    case DK_ADD:
        t = d_temp(c, D_LOW);
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_dst);
        tcg_out_modrm_offset(s, (0x2a | w) + ext + b, t, TCG_AREG0, c->e->cc_src);
        tcg_out_modrm_offset(s, (0x02 | w) + ext + b, t, TCG_AREG0, c->e->cc_src);
        break;
    case DK_LOGIC:
        t = d_temp(c, D_LOW);
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_dst);
        tcg_out_modrm(s, (OPC_TESTB | w) + ext + (b ? P_REXB_R | P_REXB_RM : 0), t, t);
        break;
    case DK_INC:
    case DK_DEC:
    case DK_SHL:
    case DK_SAR:
        if (!(m & ~DF_Z)) {
            /* The result is enough. */
            t = d_temp(c, D_LOW);
            tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_dst);
            tcg_out_modrm(s, (OPC_TESTB | w) + ext + (b ? P_REXB_R | P_REXB_RM : 0), t, t);
            c->hv = DF_Z;
            return;
        }
        /* fall through */
    default:
        c->fail = true;
        break;
    }
    c->hv = c->ev;
}

/* Does this instruction change the flags of the host although it does not set those of the guest? */
static inline bool d_breaks_flags(const DInsn *i)
{
    return i->nb_acc || i->kind == D_CDQ || i->kind == D_MULDIV || (i->base == D_RIP && !have_bmi2);
}

/*
 * Are flags (@left) needed after something has changed those of the host (from
 * instruction @k on), or by the next block?  @reads: does this block still read them?
 */
static bool d_flags_stay(DCtx *c, int k, uint8_t left, bool *reads)
{
    bool r = false, broken = false;

    for (; k < c->nb && left; k++) {
        const DInsn *o = &c->insn[k];

        broken |= d_breaks_flags(o);
        if (o->fr & left) {
            r = true;
            if (broken) {
                break;
            }
        }
        left &= ~o->fw;
    }
    if (reads) {
        *reads = r;
    }
    return left != 0;
}

/* The flags of instruction @i, which is the current one: is it worth to keep its operands? */
static inline bool d_keep(DCtx *c, const DInsn *i)
{
    return d_flags_stay(c, c->cur + 1, i->need & i->fw, NULL);
}

/*
 * Something will change the flags of the host now.  Those that are still
 * needed have to be somewhere else: in memory, or it must be possible to make
 * them again at the time.
 */
static void d_clobber(DCtx *c)
{
    uint8_t m = c->live & ~c->ev;

    if (m) {
        bool again = !(m & ~c->rv);
        uint32_t regs = (c->ra >= 0 && c->ra < 16 ? 1u << c->ra : 0) | (c->rb >= 0 && c->rb < 16 ? 1u << c->rb : 0);
        bool changed = false;
        uint8_t left = m;

        /* Are its operands there for as long as the flags are needed? */
        for (int k = c->cur; k < c->nb && left; k++) {
            if ((c->insn[k].fr & left) && changed) {
                again = false;
                break;
            }
            left &= ~c->insn[k].fw;
            if (c->insn[k].wmask & regs) {
                changed = true;
            }
        }
        if (left && changed) {
            again = false;
        }
        if (!again) {
            if (c->live & c->ev & ~c->hv) {
                c->fail = true;     /* some are here, and others there */
            }
            if (c->cheap) {
                d_store_cheap(c);
            } else if (!(m & ~c->hv)) {
                d_store_eflags(c);
            } else {
                c->fail = true;
            }
        }
    }
    c->hv = 0;
}

/* This instruction reads flags. */
static void d_need_flags(DCtx *c, uint8_t m)
{
    if (!(m & ~c->hv)) {
        return;
    }
    if (!(m & ~c->rv)) {
        d_remake(c);
    } else if (!(m & ~c->ev) && c->ek) {
        d_load_flags(c, m);
    } else {
        c->fail = true;
    }
}

/* The next block needs the flags. */
static void d_exit_flags(DCtx *c)
{
    if (c->ev == DF_ALL) {
        return;
    }
    if (c->cheap) {
        d_store_cheap(c);
        return;
    }
    if (c->hv != DF_ALL && c->rv == DF_ALL) {
        d_remake(c);
    }
    if (c->hv != DF_ALL) {
        c->fail = true;
        return;
    }
    d_store_eflags(c);
}

/*
 * The instruction changes a register that the flags depend on.  If they are
 * needed later, keep the old value.
 */
static void d_rescue_flags(DCtx *c, const DInsn *i)
{
    uint8_t m = i->need & ~i->fw & ~c->ev;
    int8_t *op[2] = { &c->ra, &c->rb };
    bool reads, stay;

    if (!c->rk || !m || !((c->ra >= 0 && c->ra < 16 && (i->wmask >> c->ra & 1)) ||
                          (c->rb >= 0 && c->rb < 16 && (i->wmask >> c->rb & 1)))) {
        return;
    }
    stay = d_flags_stay(c, c->cur, m, &reads);
    if (!stay) {
        return;                 /* the register of the host is enough */
    }
    if (!reads) {
        /* Only another block may need them. */
        if (c->cheap && !(c->live & c->ev)) {
            d_store_cheap(c);
        }
        return;
    }
    for (int n = 0; n < 2; n++) {
        int g = *op[n];

        if (g >= 0 && g < 16 && (i->wmask >> g & 1)) {
            TCGReg r, t;

            if (d_spare(c) < 4) {
                return;
            }
            r = d_use(c, g);
            t = d_temp(c, D_LOW);
            tcg_out_mov(c->s, TCG_TYPE_I64, t, r);
            g = d_hold(c, t);
            if (c->ra == *op[n] && n == 0 && c->rb == c->ra) {
                c->rb = g;
            }
            *op[n] = g;
        }
    }
}

/*
 * The instruction has set flags: @k says how to do that again with @a and @b
 * (registers of the guest, or D_HOST: see d_hold()) or @imm.
 */
static void d_new_flags(DCtx *c, const DInsn *i, int k, int a, int b, int64_t imm)
{
    uint32_t held = (a >= D_HOST ? 1u << (a - D_HOST) : 0) | (b >= D_HOST ? 1u << (b - D_HOST) : 0);

    c->live = i->need;
    c->ev &= ~i->fw;
    if (!(i->need & i->fw)) {
        c->hv &= ~i->fw;
        c->rv &= ~i->fw;
        c->cheap = false;
        c->busy &= ~held;
        c->held &= ~held;
        return;
    }
    c->hv |= i->fw;
    c->rk = DK_NONE;
    c->rv = 0;
    c->cheap = false;
    c->busy &= ~(c->held & ~held);
    c->held = held;
    if (k == DK_NONE || (a >= D_AH && a < D_HOST) || (b >= D_AH && b < D_HOST)) {
        c->busy &= ~held;
        c->held = 0;
        return;
    }
    c->rk = k;
    c->rot = i->ot;
    c->ra = a;
    c->rb = b;
    c->rimm = imm;
    switch (k) {
    case DK_CMP:
    case DK_TEST:
    case DK_LOGIC:
        c->rv = DF_ALL;
        c->cheap = true;
        break;
    case DK_SUB:
    case DK_ADD:
    case DK_INC:
    case DK_DEC:
        c->rv = DF_Z;
        c->cheap = true;
        break;
    case DK_SHL:
    case DK_SAR:
        /* AF has no defined value after a shift. */
        c->rv = DF_Z | DF_A;
        c->cheap = true;
        break;
    case DK_MUL:
        c->cheap = true;
        break;
    case DK_BT:
        c->rv = DF_C;
        break;
    default:
        c->rv = i->kind == D_SHIFT ? DF_Z | DF_A : DF_Z;
        break;
    }
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* Memory                                                                                                              */
/* ------------------------------------------------------------------------------------------------------------------- */

typedef struct DAddr {
    TCGReg reg;
    int32_t disp;
} DAddr;

typedef struct DHost {
    TCGReg reg;
    int index;                  /* a register to be added, or -1 */
    int ofs;
    TCGLabelQemuLdst *l;        /* the slow path, or NULL */
} DHost;

/*
 * The access may cause a page fault, or the instruction starts again in a
 * block of TCG.  Then the flags that are needed have to be in memory: the slow
 * path makes and stores them first.  @t can be changed there.
 */
static void d_slow_flags(DCtx *c, TCGLabelQemuLdst *l, TCGReg t)
{
    TCGContext *s = c->s;
    tcg_insn_unit *from = s->code_ptr;
    int v[2], op[2] = { c->ra, c->rb };

    if (!(c->live & ~c->ev)) {
        return;
    }
    if ((c->live & c->ev) || (c->live & ~c->rv)) {
        c->fail = true;
        return;
    }
    for (int n = 0; n < 2; n++) {
        v[n] = op[n] < 0 ? -1 : op[n] >= D_HOST ? op[n] - D_HOST : op[n] < 8 ? d_pin[op[n]] : c->where[op[n]];
    }
    if (v[0] < 0) {
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, d_env(c, op[0]));
        v[0] = t;
    }
    d_repeat(c, v[0], v[1]);
    tcg_out8(s, 0x9c);                              /* pushfq */
    tcg_out_pop(s, t);
    tgen_arithi(s, ARITH_AND, t, 0x8d5, 0);
    tcg_out_st(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->cc_src);
    d_cc_op(c, c->e->cc_eflags);

    if (s->code_ptr - from > sizeof(l->pre)) {
        c->fail = true;
    } else {
        l->nb_pre = s->code_ptr - from;
        memcpy(l->pre, from, l->nb_pre);
    }
    s->code_ptr = from;
}

/* @t = the start of the page of this block; keeps the flags if the host has BMI2 */
static void d_page_to(DCtx *c, TCGReg t)
{
    TCGContext *s = c->s;

    if (have_bmi2) {
        /* TCG_REG_FLAT is also the number of bits for the page, see tcg_out_flat_check(). */
        tcg_out_vex_modrm_offset(s, OPC_SHRX + P_REXW, t, TCG_REG_FLAT, TCG_AREG0, c->e->eip);
        tcg_out_vex_modrm(s, OPC_SHLX + P_REXW, t, TCG_REG_FLAT, t);
    } else {
        d_clobber(c);
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, c->e->eip);
        tgen_arithi(s, ARITH_AND + P_REXW, t, s->page_mask, 0);
    }
}

static TCGReg d_page(DCtx *c)
{
    TCGReg t = d_temp(c, D_HIGH);

    d_page_to(c, t);
    return t;
}

/* Has the address of this access been checked together with an earlier one? */
static DGroup *d_find_group(DCtx *c, const DAcc *acc)
{
    if (acc->sym) {
        for (int m = 0; m < c->nb_groups; m++) {
            DGroup *q = &c->group[m];

            if (q->sym == acc->sym && acc->ofs >= q->lo && acc->ofs + acc->size - 1 <= q->hi &&
                (q->wr || !acc->wr)) {
                c->lock |= 1u << q->reg;
                return q;
            }
        }
    }
    return NULL;
}

/* Before d_def(): the flags may need the old value of the register. */
static void d_ready(DCtx *c, const DInsn *i, int n)
{
    if (!d_find_group(c, &i->acc[n])) {
        d_clobber(c);
    }
}

/* @t = @b + @v with 32 bits */
static void d_lea32(DCtx *c, TCGReg t, TCGReg b, int32_t v)
{
    if (v) {
        tcg_out_modrm_offset(c->s, OPC_LEA, t, b, v);
    } else {
        tcg_out_modrm(c->s, OPC_MOVL_GvEv, t, b);
    }
}

/*
 * The same for 32 bit programs.  The sum has only 32 bits, and the upper halves
 * of the registers may contain something: the address always gets a register.
 */
static DAddr d_address32(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int32_t v = (uint32_t)i->disp + (i->base == D_RSP ? c->rsp : 0);
    int b = i->base >= 0 ? d_use(c, i->base) : -1, x = i->index >= 0 ? d_use(c, i->index) : -1;
    DAddr a = { .reg = d_temp(c, D_HIGH) };

    if (i->seg) {
        TCGReg u = d_temp(c, D_LOW);

        tcg_out_ld(s, TCG_TYPE_I32, u, TCG_AREG0, i->seg == 1 ? c->e->fs_base : c->e->gs_base);
        if (b < 0 && x < 0) {
            d_lea32(c, a.reg, u, v);
            return a;
        }
        if (x >= 0) {
            tcg_out_modrm_sib_offset(s, OPC_LEA, a.reg, b, x, i->scale, v);
            b = a.reg;
            v = 0;
        }
        tcg_out_modrm_sib_offset(s, OPC_LEA, a.reg, u, b, 0, v);
    } else if (x >= 0) {
        tcg_out_modrm_sib_offset(s, OPC_LEA, a.reg, b, x, i->scale, v);
    } else if (b >= 0) {
        d_lea32(c, a.reg, b, v);
    } else {
        d_movi(c, a.reg, (uint32_t)v);
    }
    return a;
}

/* The address of the operand in memory, for d_access() */
static DAddr d_address(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    DAddr a = { .disp = i->disp };
    TCGReg t;
    int b, x;

    if (d_find_group(c, &i->acc[i->kind == D_POP])) {
        return a;               /* not needed */
    }
    if (c->d->code32) {
        return d_address32(c, i);
    }
    if (i->base == D_RIP) {
        a.reg = d_page(c);
        if (i->seg) {
            /* The kernel has its data for each CPU there. */
            t = d_temp(c, D_LOW);
            tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, i->seg == 1 ? c->e->fs_base : c->e->gs_base);
            tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, a.reg, a.reg, t, 0, i->disp);
            a.disp = 0;
        }
        return a;
    }
    if (i->base == D_RSP) {
        int64_t v = (int64_t)i->disp + c->rsp;

        a.disp = v;
        c->fail |= a.disp != v;
    }
    if (i->base >= 0 && i->index < 0 && !i->seg) {
        a.reg = d_use(c, i->base);
        return a;
    }
    if (i->index >= 0) {
        x = d_use(c, i->index);
        b = i->base >= 0 ? d_use(c, i->base) : -1;
        t = d_temp(c, D_HIGH);
        tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, t, b, x, i->scale, a.disp);
        a.disp = 0;
    } else if (i->seg) {
        b = i->base >= 0 ? d_use(c, i->base) : -1;
        t = d_temp(c, D_HIGH);
        tcg_out_ld(s, TCG_TYPE_I64, t, TCG_AREG0, i->seg == 1 ? c->e->fs_base : c->e->gs_base);
        if (b >= 0) {
            tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, t, t, b, 0, 0);
        }
        a.reg = t;
        return a;
    } else {
        t = d_temp(c, D_HIGH);
        d_movi(c, t, i->disp);
        a.disp = 0;
    }
    if (i->seg) {
        TCGReg u = d_temp(c, D_LOW);

        tcg_out_ld(s, TCG_TYPE_I64, u, TCG_AREG0, i->seg == 1 ? c->e->fs_base : c->e->gs_base);
        tcg_out_modrm_sib_offset(s, OPC_LEA + P_REXW, t, t, u, 0, 0);
    }
    a.reg = t;
    return a;
}

/*
 * The next instruction in the output accesses the memory of the guest: check
 * the address.  @n: which access of the instruction; @data: the register for
 * the slow path, or -1 if this is the temporary register of the address.
 */
static DHost d_access(DCtx *c, const DInsn *i, int n, DAddr a, MemOp mop, TCGType type, bool rd, bool wr, int data)
{
    TCGContext *s = c->s;
    const DAcc *acc = &i->acc[n];
    MemOpIdx oi = make_memop_idx(mop, c->d->mmu_idx);
    int size = memop_size(mop), k = tcg_flat_table(s, oi), last = -1;
    int32_t lo = 0, hi = size - 1;
    bool more = false, all_wr = wr;
    TCGLabelQemuLdst *l;
    TCGReg g, t = TCG_REG_RAX;
    DGroup *q = d_find_group(c, acc);
    DHost h;

    tcg_debug_assert(size == acc->size && (acc->wr || !wr));
    if (q) {
        h.reg = q->reg;
        h.index = -1;
        h.ofs = acc->ofs - q->ofs0;
        h.l = NULL;
        return h;
    }

    d_clobber(c);
    if (a.reg == d_pin[D_RSP] && !c->d->code32) {
        a.disp -= c->rsp;       /* will be in the register */
    }
    d_flush(c);

    /* Others that are close to it? */
    if (acc->sym && !c->touched && !c->d->no_group) {
        for (int j = c->cur, m = n + 1; j < c->nb; j++, m = 0) {
            const DInsn *o = &c->insn[j];

            for (; m < o->nb_acc; m++) {
                const DAcc *b = &o->acc[m];
                int64_t dist = (int64_t)b->ofs - acc->ofs;
                int64_t lo2 = MIN(lo, dist), hi2 = MAX(hi, dist + b->size - 1);

                if (b->sym == acc->sym && hi2 - lo2 < D_MAX_SPAN) {
                    more = true;
                    lo = lo2;
                    hi = hi2;
                    all_wr |= b->wr;
                    last = j * 2 + m;
                }
            }
        }
        if (more && c->nb_groups == D_MAX_GROUPS) {
            d_drop_group(c, 0);
        }
    }

    g = d_temp(c, more ? D_HIGH : D_TEMPS);
    if (all_wr || more || s->range_checks || i->aligned) {
        t = d_temp(c, D_LOW);
    }
    l = tcg_out_x86_ldst(s, data < 0 ? g : data, a.reg, g, oi, type, !wr);
    l->disp = a.disp;
    d_slow_flags(c, l, g);
    /* If it is not possible, the instruction starts again in a block of TCG. */
    l->group = more || (rd && wr);
    l->check = tcg_splitwx_to_rx(s->code_ptr);
    l->bail_pc = s->bail_pc;
    l->bail_cc = s->bail_cc;
    l->own_check = lo != 0 || hi != size - 1 || all_wr != wr;
    h.index = tcg_out_flat_check(s, l, k, a.reg, g, t, a.disp, oi, all_wr, lo, hi, !more) ? a.reg : -1;
    if (more) {
        q = &c->group[c->nb_groups++];
        q->sym = acc->sym;
        q->ofs0 = acc->ofs - a.disp;
        q->lo = acc->ofs + lo;
        q->hi = acc->ofs + hi;
        q->wr = all_wr;
        q->reg = g;
        q->last = last;
        c->busy |= 1u << g;
    }
    h.reg = g;
    h.ofs = a.disp;
    h.l = l;
    return h;
}

/* An instruction with this operand in memory, the other one is @r */
static void d_mem(DCtx *c, int opc, int r, const DHost *h)
{
    tcg_out_modrm_sib_offset(c->s, opc, r, h->reg, h->index, 0, h->ofs);
}

/* Load or store @r. */
static void d_value(DCtx *c, TCGReg r, const DHost *h, bool aligned, MemOp mop, TCGType type, bool is_ld)
{
    tcg_out_x86_access_at(c->s, r, h->ofs, h->reg, h->index, aligned, make_memop_idx(mop, c->d->mmu_idx), type, is_ld, 0);
}

/* The access is done. */
static inline void d_done(DCtx *c, DHost *h)
{
    if (h->l) {
        h->l->raddr = tcg_splitwx_to_rx(c->s->code_ptr);
    }
    c->touched = true;
}

/* The code from @from on is only for the slow path: after the load, or before the store. */
static void d_only_slow(DCtx *c, DHost *h, tcg_insn_unit *from)
{
    size_t n = c->s->code_ptr - from;

    if (n > sizeof(h->l->extra)) {
        c->fail = true;
    } else {
        memcpy(h->l->extra, from, n);
        h->l->nb_extra = n;
    }
    c->s->code_ptr = from;
}

/* @r (of the host) = memory, extended */
static void d_load(DCtx *c, const DInsn *i, int n, DAddr a, MemOp mop, TCGReg r)
{
    DHost h = d_access(c, i, n, a, mop, TCG_TYPE_I64, true, false, r);

    d_value(c, r, &h, false, mop, TCG_TYPE_I64, true);
    d_done(c, &h);
}

static void d_store(DCtx *c, const DInsn *i, int n, DAddr a, MemOp mop, TCGReg r)
{
    DHost h = d_access(c, i, n, a, mop, TCG_TYPE_I64, false, true, r);

    d_value(c, r, &h, false, mop, TCG_TYPE_I64, false);
    d_done(c, &h);
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* Instructions                                                                                                        */
/* ------------------------------------------------------------------------------------------------------------------- */

/*
 * RSP changes: a function saves its registers with many PUSH, and it is enough
 * to change the register of the host once behind all of them.
 */
static void d_add_rsp(DCtx *c, int32_t v)
{
    if (llabs((int64_t)c->rsp + v) > (1 << 29)) {
        d_sync_rsp(c);
    }
    c->rsp += v;
    d_set(c, D_RSP);
}

/* The constant of an instruction as an operand of 32 bits (or fewer) with sign extension */
static inline bool d_simm8(const DInsn *i)
{
    return i->ot != MO_8 && i->imm == (int8_t)i->imm;
}

/*
 * Operation @i->op with @dst (a register of the host) and the source, which is
 * not in memory of the guest; @src: its register, or -1
 */
static void d_alu_op(DCtx *c, const DInsn *i, TCGReg dst, int src)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot), opc = i->op << 3;

    if (i->has_imm) {
        if (i->ot == MO_8) {
            tcg_out_modrm(s, OPC_ARITH_EbIb | P_REXB_RM, i->op, dst);
            tcg_out8(s, i->imm);
        } else if (d_simm8(i)) {
            tcg_out_modrm(s, OPC_ARITH_EvIb + (ext & ~1), i->op, dst);
            tcg_out8(s, i->imm);
        } else {
            tcg_out_modrm(s, OPC_ARITH_EvIz + (ext & ~1), i->op, dst);
            d_imm(s, i->imm, i->ot);
        }
        return;
    }
    if (src < 0) {
        tcg_out_modrm_offset(s, (opc | 2) + ext + (i->ot == MO_8 ? P_REXB_R : 0), dst, TCG_AREG0, d_env(c, i->sreg));
        return;
    }
    tcg_out_modrm(s, (opc | 2) + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), dst, src);
}

/* The register with the source of @i, or -1 if it is only in memory (not of the guest) */
static int d_alu_src(DCtx *c, const DInsn *i)
{
    if (i->has_imm || (i->sreg >= 8 && i->sreg < 16 && c->where[i->sreg] < 0)) {
        return -1;
    }
    return d_use_ot(c, i->sreg, i->ot);
}

/*
 * What the flags of this operation mean, for d_new_flags().  @a, @b: where its
 * operands (CMP) or the result and the source (others) are; D_NONE: a constant
 */
static void d_alu_flags(DCtx *c, const DInsn *i, int a, int b)
{
    switch (i->op) {
    case ARITH_CMP:
        d_new_flags(c, i, DK_CMP, a, b, i->imm);
        break;
    case ARITH_AND:
    case ARITH_OR:
    case ARITH_XOR:
        d_new_flags(c, i, DK_LOGIC, a, D_NONE, 0);
        break;
    case ARITH_SUB:
        if (a == b) {
            d_new_flags(c, i, DK_LOGIC, a, D_NONE, 0);
            break;
        }
        /* fall through */
    case ARITH_ADD:
        if (a != b && (b < D_AH || b >= D_HOST)) {
            d_new_flags(c, i, i->op == ARITH_SUB ? DK_SUB : DK_ADD, a, b, i->imm);
            break;
        }
        /* fall through */
    default:
        d_new_flags(c, i, DK_RESULT, a, D_NONE, 0);
        break;
    }
}

/* Can d_store_cheap() store the flags of this operation if its operands are there? */
static inline bool d_is_simple(const DInsn *i)
{
    return i->op != ARITH_ADC && i->op != ARITH_SBB;
}

/* The next instruction in the output is atomic if that of the guest is. */
static inline void d_lock(DCtx *c, const DInsn *i)
{
    if (i->lock) {
        tcg_out8(c->s, 0xf0);
    }
}

static void d_alu(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot), opc = i->op << 3, src, fa = i->dreg, fb = i->has_imm ? D_NONE : i->sreg;
    bool cmp = i->op == ARITH_CMP, keep = d_is_simple(i) && d_keep(c, i);
    TCGReg r;

    if (i->mem_dst) {
        bool split;
        DAddr a;
        DHost h;

        if (i->fr) {
            c->fail = true;
            return;
        }
        src = i->has_imm ? 0 : d_use_ot(c, i->sreg, i->ot);
        a = d_address(c, i);
        split = c->d->no_group && !cmp;
        if (split || (keep && !i->lock)) {
            /* The flags are needed later, so keep the value.  Or there are two checks. */
            keep |= split && (i->need & i->fw);
            r = d_temp(c, D_LOW);
            if (cmp || split) {
                d_load(c, i, 0, a, i->ot, r);
                d_alu_op(c, i, r, src);
            } else {
                h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, true, true, -1);
                d_value(c, r, &h, false, i->ot, TCG_TYPE_I64, true);
                d_alu_op(c, i, r, src);
                d_value(c, r, &h, false, i->ot, TCG_TYPE_I64, false);
                d_done(c, &h);
            }
            if (keep) {
                if (fb >= D_AH) {
                    fb = d_hold(c, src);
                }
                d_alu_flags(c, i, d_hold(c, r), fb);
            } else {
                d_new_flags(c, i, DK_NONE, 0, 0, 0);
            }
            if (split) {
                d_store(c, i, 0, d_address(c, i), i->ot, r);
            }
            return;
        }
        h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, true, !cmp, -1);
        d_lock(c, i);
        if (i->has_imm) {
            if (i->ot == MO_8) {
                d_mem(c, OPC_ARITH_EbIb, i->op, &h);
                tcg_out8(s, i->imm);
            } else if (d_simm8(i)) {
                d_mem(c, OPC_ARITH_EvIb + (ext & ~1), i->op, &h);
                tcg_out8(s, i->imm);
            } else {
                d_mem(c, OPC_ARITH_EvIz + (ext & ~1), i->op, &h);
                d_imm(s, i->imm, i->ot);
            }
        } else {
            d_mem(c, opc + ext + (i->ot == MO_8 ? P_REXB_R : 0), src, &h);
        }
        d_done(c, &h);
        if (h.l && cmp && !h.l->group) {
            tcg_insn_unit *p = s->code_ptr;

            d_alu_op(c, i, h.reg, src);
            d_only_slow(c, &h, p);
        }
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
        return;
    }

    if (i->mem) {
        DAddr a = d_address(c, i);
        TCGReg dst = i->dreg >= D_AH ? d_use8(c, i->dreg) : d_use(c, i->dreg);
        DHost h;

        fb = D_AH;              /* nothing */
        if (i->fr || (keep && (i->op == ARITH_ADD || i->op == ARITH_SUB || cmp))) {
            /* The flags are only there after the check; or the value is needed for them later. */
            TCGReg v = d_temp(c, D_LOW);

            d_load(c, i, 0, a, i->ot, v);
            d_need_flags(c, i->fr);
            tcg_out_modrm(s, (opc | 2) + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), dst, v);
            if (keep) {
                fb = d_hold(c, v);
            }
        } else {
            h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, true, false, -1);
            d_mem(c, (opc | 2) + ext + (i->ot == MO_8 ? P_REXB_R : 0), dst, &h);
            d_done(c, &h);
            if (h.l && !h.l->group) {
                tcg_insn_unit *p = s->code_ptr;

                tcg_out_modrm(s, (opc | 2) + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), dst, h.reg);
                d_only_slow(c, &h, p);
            }
        }
        if (!cmp) {
            if (i->dreg >= D_AH) {
                d_set_high(c, i->dreg, dst);
            } else {
                d_set(c, i->dreg);
            }
        }
        if (fa >= D_AH && keep) {
            fa = d_hold(c, dst);
        }
        d_alu_flags(c, i, fa, fb);
        return;
    }

    /* Registers and constants only */
    d_need_flags(c, i->fr);
    if (cmp) {
        if (i->dreg >= 8 && i->dreg < 16 && c->where[i->dreg] < 0 && i->ot >= MO_32 && !keep &&
            (i->has_imm || i->sreg < 8 || c->where[i->sreg] >= 0)) {
            /* with the register in memory */
            if (!i->has_imm) {
                tcg_out_modrm_offset(s, (0x39) + (ext & ~1), d_use(c, i->sreg), TCG_AREG0, d_env(c, i->dreg));
            } else if (d_simm8(i)) {
                tcg_out_modrm_offset(s, OPC_ARITH_EvIb + (ext & ~1), ARITH_CMP, TCG_AREG0, d_env(c, i->dreg));
                tcg_out8(s, i->imm);
            } else {
                tcg_out_modrm_offset(s, OPC_ARITH_EvIz + (ext & ~1), ARITH_CMP, TCG_AREG0, d_env(c, i->dreg));
                tcg_out32(s, i->imm);
            }
        } else {
            r = d_use_ot(c, i->dreg, i->ot);
            src = d_alu_src(c, i);
            d_alu_op(c, i, r, src);
            if (keep) {
                fa = fa >= D_AH ? d_hold(c, r) : fa;
                fb = fb >= D_AH ? d_hold(c, src) : fb;
            }
        }
        d_alu_flags(c, i, fa, fb);
        return;
    }
    if (i->dreg >= D_AH) {
        r = d_use8(c, i->dreg);
        src = d_alu_src(c, i);
        d_alu_op(c, i, r, src);
        d_set_high(c, i->dreg, r);
        if (keep && i->sreg != i->dreg) {
            fa = d_hold(c, r);
            fb = fb >= D_AH ? d_hold(c, src) : fb;
        }
        d_alu_flags(c, i, fa, fb);
        return;
    }
    if (i->op == ARITH_XOR && i->dreg == i->sreg && i->ot >= MO_32) {
        /* The old value does not matter. */
        r = d_def(c, i->dreg);
        tcg_out_modrm(s, 0x33, r, r);
    } else if (i->dreg >= 8 && c->where[i->dreg] < 0 && i->ot == MO_64 && !keep && d_next_use(c, i->dreg) == INT_MAX &&
               (i->has_imm || i->sreg < 8 || c->where[i->sreg] >= 0)) {
        /* It is not needed soon: change it in memory. */
        if (!i->has_imm) {
            tcg_out_modrm_offset(s, opc + ext, d_use(c, i->sreg), TCG_AREG0, d_env(c, i->dreg));
        } else if (d_simm8(i)) {
            tcg_out_modrm_offset(s, OPC_ARITH_EvIb + (ext & ~1), i->op, TCG_AREG0, d_env(c, i->dreg));
            tcg_out8(s, i->imm);
        } else {
            tcg_out_modrm_offset(s, OPC_ARITH_EvIz + (ext & ~1), i->op, TCG_AREG0, d_env(c, i->dreg));
            tcg_out32(s, i->imm);
        }
        d_changed(c, i->dreg);
        d_alu_flags(c, i, fa, fb);
        return;
    } else {
        r = d_use(c, i->dreg);
        if (keep && i->op == ARITH_ADD && i->sreg == i->dreg) {
            /* Its old value is the source. */
            TCGReg v = d_temp(c, D_LOW);

            tcg_out_mov(s, TCG_TYPE_I64, v, r);
            fb = d_hold(c, v);
            src = v;
        } else {
            src = d_alu_src(c, i);
        }
        d_alu_op(c, i, r, src);
        if (fb >= D_AH && fb < D_HOST && keep) {
            fb = d_hold(c, src);
        }
    }
    d_set(c, i->dreg);
    d_alu_flags(c, i, fa, fb);
}

static void d_test(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot), fa = i->dreg, fb = i->has_imm ? D_NONE : i->sreg;
    bool keep = d_keep(c, i);
    TCGReg src = 0, r;

    if (i->mem) {
        DAddr a;
        DHost h;

        if (!i->has_imm) {
            src = d_use_ot(c, i->sreg, i->ot);
        }
        a = d_address(c, i);
        if (keep) {
            /* The flags are needed later, so keep the value. */
            r = d_temp(c, D_LOW);
            d_load(c, i, 0, a, i->ot, r);
            fa = d_hold(c, r);
        } else {
            h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, true, false, -1);
            if (i->has_imm) {
                d_mem(c, OPC_GRP3_Eb + ext, EXT3_TESTi, &h);
                d_imm(s, i->imm, i->ot);
            } else {
                d_mem(c, OPC_TESTB + ext + (i->ot == MO_8 ? P_REXB_R : 0), src, &h);
            }
            d_done(c, &h);
            if (h.l && !h.l->group) {
                tcg_insn_unit *p = s->code_ptr;

                if (i->has_imm) {
                    tcg_out_modrm(s, OPC_GRP3_Eb + ext + (i->ot == MO_8 ? P_REXB_RM : 0), EXT3_TESTi, h.reg);
                    d_imm(s, i->imm, i->ot);
                } else {
                    tcg_out_modrm(s, OPC_TESTB + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), src, h.reg);
                }
                d_only_slow(c, &h, p);
            }
            d_new_flags(c, i, DK_NONE, 0, 0, 0);
            return;
        }
    } else {
        r = d_use_ot(c, i->dreg, i->ot);
        if (!i->has_imm) {
            src = i->sreg == i->dreg ? r : d_use_ot(c, i->sreg, i->ot);
        }
        if (fa >= D_AH && keep) {
            fa = d_hold(c, r);
        }
    }
    if (i->has_imm) {
        tcg_out_modrm(s, OPC_GRP3_Eb + ext + (i->ot == MO_8 ? P_REXB_RM : 0), EXT3_TESTi, r);
        d_imm(s, i->imm, i->ot);
    } else {
        tcg_out_modrm(s, OPC_TESTB + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), src, r);
        if (src == r) {
            d_new_flags(c, i, DK_LOGIC, fa, D_NONE, 0);
            return;
        }
        if (fb >= D_AH && keep) {
            fb = d_hold(c, src);
        }
    }
    d_new_flags(c, i, DK_TEST, fa, fb, i->imm);
}

static void d_mov(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot);
    TCGReg r, src;

    if (i->mem_dst) {
        if (i->has_imm) {
            DAddr a = d_address(c, i);
            DHost h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, false, true, -1);

            d_mem(c, OPC_MOVB_EvIz + ext, 0, &h);
            d_imm(s, i->imm, i->ot);
            d_done(c, &h);
            if (h.l && !h.l->group) {
                tcg_insn_unit *p = s->code_ptr;

                tcg_out_movi(s, TCG_TYPE_I64, h.reg, i->imm);
                d_only_slow(c, &h, p);
            }
        } else {
            DAddr a;

            src = d_use_ot(c, i->sreg, i->ot);
            a = d_address(c, i);
            d_store(c, i, 0, a, i->ot, src);
        }
        return;
    }

    if (i->mem) {
        DAddr a = d_address(c, i);

        if (i->ot >= MO_32) {
            d_ready(c, i, 0);
            r = d_def(c, i->dreg);
            d_load(c, i, 0, a, i->ot, r);
            d_set(c, i->dreg);
        } else {
            /* Only the lower part of the register changes. */
            r = d_temp(c, D_LOW);
            d_load(c, i, 0, a, i->ot, r);
            if (i->dreg >= D_AH) {
                d_set_high(c, i->dreg, r);
            } else {
                tcg_out_modrm(s, OPC_MOVB_EvGv + ext + (i->ot == MO_8 ? P_REXB_R | P_REXB_RM : 0), r,
                              d_use(c, i->dreg));
                d_set(c, i->dreg);
            }
        }
        return;
    }

    if (i->has_imm) {
        if (i->dreg >= D_AH) {
            r = d_temp(c, D_LOW);
            d_movi(c, r, (uint8_t)i->imm);
            d_set_high(c, i->dreg, r);
        } else if (i->ot < MO_32) {
            r = d_use(c, i->dreg);
            if (i->ot == MO_8) {
                tcg_out_opc(s, OPC_MOVB_Ib + LOWREGMASK(r) + P_REXB_RM, 0, r, 0);
            } else {
                tcg_out_opc(s, OPC_MOVL_Iv + LOWREGMASK(r) + P_DATA16, 0, r, 0);
            }
            d_imm(s, i->imm, i->ot);
            d_set(c, i->dreg);
        } else {
            int64_t v = i->ot == MO_32 ? (uint32_t)i->imm : i->imm;

            if (i->dreg >= 8 && v == (int32_t)v && c->where[i->dreg] < 0 && d_next_use(c, i->dreg) == INT_MAX) {
                tcg_out_sti(s, TCG_TYPE_I64, v, TCG_AREG0, d_env(c, i->dreg));
                d_changed(c, i->dreg);
                return;
            }
            r = d_def(c, i->dreg);
            d_movi(c, r, v);
            d_set(c, i->dreg);
        }
        return;
    }

    if (i->ot == MO_8) {
        src = d_use8(c, i->sreg);
        if (i->dreg >= D_AH) {
            if (src != TCG_REG_RAX && src != TCG_REG_RCX && src != TCG_REG_RDX) {
                r = d_temp(c, D_LOW);
                tcg_out_mov(s, TCG_TYPE_I32, r, src);
                src = r;
            }
            d_set_high(c, i->dreg, src);
        } else {
            r = d_use(c, i->dreg);
            tcg_out_modrm(s, OPC_MOVB_EvGv | P_REXB_R | P_REXB_RM, src, r);
            d_set(c, i->dreg);
        }
        return;
    }
    if (i->ot == MO_16) {
        src = d_use(c, i->sreg);
        r = d_use(c, i->dreg);
        tcg_out_modrm(s, OPC_MOVL_EvGv | P_DATA16, src, r);
        d_set(c, i->dreg);
        return;
    }
    if (i->dreg == i->sreg) {
        if (i->ot == MO_32 && !c->d->code32) {
            r = d_use(c, i->dreg);
            tcg_out_modrm(s, OPC_MOVL_GvEv, r, r);
            d_set(c, i->dreg);
        }
        return;
    }
    if (i->dreg >= 8 && i->ot == MO_64 && c->where[i->dreg] < 0 && (i->sreg < 8 || c->where[i->sreg] >= 0) &&
        d_next_use(c, i->dreg) == INT_MAX) {
        tcg_out_st(s, TCG_TYPE_I64, d_use(c, i->sreg), TCG_AREG0, d_env(c, i->dreg));
        d_changed(c, i->dreg);
        return;
    }
    if (i->sreg >= 8 && c->where[i->sreg] < 0) {
        /* straight from memory, which has 64 bits of it */
        r = d_def(c, i->dreg);
        tcg_out_ld(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, r, TCG_AREG0, d_env(c, i->sreg));
    } else {
        src = d_use(c, i->sreg);
        r = d_def(c, i->dreg);
        tcg_out_mov(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, r, src);
    }
    d_set(c, i->dreg);
}

/* MOVZX, MOVSX: @r = the lower part of @src, for a result of @ot */
static void d_extend(DCtx *c, int ot, int ot2, TCGReg r, TCGReg src)
{
    TCGContext *s = c->s;
    int rexw = d_rexw(ot);

    switch (ot2) {
    case MO_UB:
        tcg_out_ext8u(s, r, src);
        break;
    case MO_SB:
        tcg_out_modrm(s, OPC_MOVSBL + P_REXB_RM + rexw, r, src);
        break;
    case MO_UW:
        tcg_out_ext16u(s, r, src);
        break;
    case MO_SW:
        tcg_out_modrm(s, OPC_MOVSWL + rexw, r, src);
        break;
    default:
        tcg_out_ext32s(s, r, src);
        break;
    }
}

static void d_movx(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg r, src;

    if (i->mem) {
        DAddr a = d_address(c, i);

        if (i->ot == MO_16) {
            r = d_temp(c, D_LOW);
            d_load(c, i, 0, a, i->ot2 & MO_SIZE, r);
            d_extend(c, MO_32, i->ot2, r, r);
            tcg_out_modrm(s, OPC_MOVL_EvGv | P_DATA16, r, d_use(c, i->dreg));
        } else {
            TCGType type = i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32;
            DHost h;

            d_ready(c, i, 0);
            r = d_def(c, i->dreg);
            h = d_access(c, i, 0, a, i->ot2, type, true, false, r);
            d_value(c, r, &h, false, i->ot2, type, true);
            d_done(c, &h);
        }
        d_set(c, i->dreg);
        return;
    }
    if (i->sreg >= 8 && i->sreg < 16 && c->where[i->sreg] < 0 && i->ot != MO_16) {
        static const int opc[] = { OPC_MOVZBL, OPC_MOVZWL, OPC_MOVL_GvEv };
        static const int sopc[] = { OPC_MOVSBL, OPC_MOVSWL, OPC_MOVSLQ & ~P_REXW };
        int o = i->ot2 & MO_SIGN ? sopc[i->ot2 & MO_SIZE] + d_rexw(i->ot) : opc[i->ot2 & MO_SIZE];

        r = d_def(c, i->dreg);
        tcg_out_modrm_offset(s, o, r, TCG_AREG0, d_env(c, i->sreg));
        d_set(c, i->dreg);
        return;
    }
    src = d_use_ot(c, i->sreg, i->ot2 & MO_SIZE);
    if (i->ot == MO_16) {
        r = d_temp(c, D_LOW);
        d_extend(c, MO_32, i->ot2, r, src);
        tcg_out_modrm(s, OPC_MOVL_EvGv | P_DATA16, r, d_use(c, i->dreg));
    } else {
        r = d_def(c, i->dreg);
        d_extend(c, i->ot, i->ot2, r, src);
    }
    d_set(c, i->dreg);
}

static void d_lea(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int opc = OPC_LEA + d_rexw(i->ot), b, x;
    TCGReg r;

    if (i->base == D_RIP) {
        r = d_def(c, i->dreg);
        d_page_to(c, r);
        tcg_out_modrm_offset(s, opc, r, r, i->disp);
    } else if (i->base < 0 && i->index < 0) {
        int64_t v = i->ot == MO_64 ? (int64_t)i->disp : (uint32_t)i->disp;

        r = d_def(c, i->dreg);
        d_movi(c, r, v);
    } else {
        int64_t v = (int64_t)i->disp + (i->base == D_RSP ? c->rsp : 0);

        if (v != (int32_t)v && !c->d->code32) {
            c->fail = true;
            return;
        }
        v = (int32_t)v;
        x = i->index >= 0 ? d_use(c, i->index) : -1;
        b = i->base >= 0 ? d_use(c, i->base) : -1;
        r = d_def(c, i->dreg);
        if (x < 0 && v == 0) {
            if (r != b || i->ot == MO_32) {
                tcg_out_modrm(s, OPC_MOVL_GvEv + d_rexw(i->ot), r, b);
            }
        } else {
            tcg_out_modrm_sib_offset(s, opc, r, b, x, i->scale, v);
        }
    }
    d_set(c, i->dreg);
}

/* Flags that this instruction does not change have to be in the register of the host if they are needed later. */
static void d_keep_flags(DCtx *c, const DInsn *i)
{
    uint8_t m = i->need & ~i->fw;

    if ((m & ~c->hv) && (i->need & i->fw)) {
        d_need_flags(c, m);
    }
}

/*
 * LOCK INC and LOCK DEC of memory if CF, which they do not change, may be
 * needed later: there is no place for its load between the check of the
 * address and the access, so it goes to a register before.
 */
static void d_lock_incdec(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int fb;
    TCGReg v, r;
    DHost h;

    d_need_flags(c, DF_C);
    v = d_temp(c, D_LOW);
    tcg_out_modrm(s, OPC_SETCC | JCC_JB, 0, v);
    tcg_out_ext8u(s, v, v);
    fb = d_hold(c, v);
    r = d_temp(c, D_LOW);
    d_movi(c, r, i->op ? -1 : 1);
    h = d_access(c, i, 0, d_address(c, i), i->ot, TCG_TYPE_I64, true, true, -1);
    d_lock(c, i);
    d_mem(c, (0xc0 | P_EXT) + d_size(i->ot) + (i->ot == MO_8 ? P_REXB_R : 0), r, &h);
    d_done(c, &h);
    tcg_out_modrm(s, 0xfe + d_size(i->ot) + (i->ot == MO_8 ? P_REXB_RM : 0), i->op, r);
    c->hv = 0;                  /* CF of the host is the one of XADD */
    d_new_flags(c, i, i->op ? DK_DEC : DK_INC, d_hold(c, r), fb, 0);
}

/* Instructions with one operand that is read and written: @opc / @sub, a constant of 8 bits if @imm >= 0 */
static void d_one(DCtx *c, const DInsn *i, int opc, int sub, int imm)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot), b8 = i->ot == MO_8 ? P_REXB_RM : 0, k = DK_RESULT, fa = i->dreg, fb = D_NONE;
    bool keep = i->fw && d_keep(c, i), split = i->mem && c->d->no_group;
    DHost h = { .reg = 0, .index = -1 };
    TCGReg r, v;

    if (i->lock && i->kind == D_INCDEC && (i->need & DF_C) && (i->need & i->fw)) {
        d_lock_incdec(c, i);
        return;
    }
    if (split) {
        /* Two checks: the flags have to survive the second one. */
        keep = i->need & i->fw;
        r = d_temp(c, D_LOW);
        d_load(c, i, 0, d_address(c, i), i->ot, r);
    } else if (i->mem) {
        DAddr a = d_address(c, i);

        r = d_temp(c, D_LOW);
        h = d_access(c, i, 0, a, i->ot, TCG_TYPE_I64, true, true, -1);
        if (!keep || i->lock) {
            if (i->need & ~i->fw & ~c->hv & ((i->need & i->fw) ? DF_ALL : ~c->ev)) {
                c->fail = true;         /* flags of before, which are only in memory now */
            }
            d_lock(c, i);
            d_mem(c, opc + ext, sub, &h);
            if (imm >= 0) {
                tcg_out8(s, imm);
            }
            d_done(c, &h);
            if (i->fw) {
                d_new_flags(c, i, DK_NONE, 0, 0, 0);
            }
            return;
        }
        /* The flags are needed later, so keep the value. */
        d_value(c, r, &h, false, i->ot, TCG_TYPE_I64, true);
    } else {
        r = i->dreg >= D_AH ? d_use8(c, i->dreg) : d_use(c, i->dreg);
    }
    if (keep) {
        if (i->kind == D_SHIFT && i->op >= 4) {
            /* CF is the last bit that goes out. */
            v = d_temp(c, D_LOW);
            tcg_out_mov(s, TCG_TYPE_I64, v, r);
            if (i->imm > 1) {
                tcg_out_modrm(s, 0xc0 + ext + b8, i->op, v);
                tcg_out8(s, i->imm - 1);
            }
            fb = d_hold(c, v);
            k = i->op == SHIFT_SHR || i->op == SHIFT_SAR ? DK_SAR : DK_SHL;
        } else if (i->kind == D_UNARY) {
            v = d_temp(c, D_LOW);
            tcg_out_mov(s, TCG_TYPE_I64, v, r);
            fb = d_hold(c, v);
            k = DK_SUB;
        }
    }
    d_keep_flags(c, i);
    tcg_out_modrm(s, opc + ext + b8, sub, r);
    if (imm >= 0) {
        tcg_out8(s, imm);
    }
    if (keep && i->kind == D_INCDEC) {
        k = i->op ? DK_DEC : DK_INC;
        if (i->need & DF_C) {
            v = d_temp(c, D_LOW);
            tcg_out_modrm(s, OPC_SETCC | JCC_JB, 0, v);
            tcg_out_ext8u(s, v, v);
            fb = d_hold(c, v);
        }
    }
    if (split) {
        fa = keep ? d_hold(c, r) : D_NONE;
    } else if (i->mem) {
        d_value(c, r, &h, false, i->ot, TCG_TYPE_I64, false);
        d_done(c, &h);
        fa = d_hold(c, r);
    } else if (i->dreg >= D_AH) {
        d_set_high(c, i->dreg, r);
        fa = keep ? d_hold(c, r) : fa;
    } else {
        d_set(c, i->dreg);
    }
    if (i->fw) {
        d_new_flags(c, i, i->kind == D_SHIFT && i->op < 4 ? DK_NONE : k, fa, fb, 0);
    }
    if (split) {
        d_store(c, i, 0, d_address(c, i), i->ot, r);
    }
}

static void d_shift(DCtx *c, const DInsn *i)
{
    if (i->imm == 1) {
        d_one(c, i, 0xd0, i->op, -1);
    } else {
        d_one(c, i, 0xc0, i->op, i->imm);
    }
}

static void d_shiftcl(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg r;

    if (i->need) {
        /* They stay as they are if the number is 0. */
        c->fail = true;
        return;
    }
    if (i->op >= 4 && i->ot >= MO_32 && have_bmi2) {
        static const int opc[4] = { OPC_SHLX, OPC_SHRX, 0, OPC_SARX };
        TCGReg n = d_use(c, 1);

        r = d_use(c, i->dreg);
        tcg_out_vex_modrm(s, opc[i->op - 4] + d_rexw(i->ot), r, n, r);
        d_set(c, i->dreg);
        return;
    }
    d_take(c, TCG_REG_RCX);
    r = i->dreg >= D_AH ? d_use8(c, i->dreg) : d_use(c, i->dreg);
    tcg_out_mov(s, TCG_TYPE_I32, TCG_REG_RCX, d_pin[1]);
    tcg_out_modrm(s, 0xd2 + d_size(i->ot) + (i->ot == MO_8 ? P_REXB_RM : 0), i->op, r);
    if (i->dreg >= D_AH) {
        d_set_high(c, i->dreg, r);
    } else {
        d_set(c, i->dreg);
    }
}

static void d_imul(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot) & ~1;
    TCGReg r, v;

    if (i->mem) {
        DAddr a = d_address(c, i);

        v = d_temp(c, D_LOW);
        d_load(c, i, 0, a, i->ot, v);
    } else {
        v = d_use(c, i->sreg);
    }
    if (i->has_imm) {
        r = i->ot == MO_16 ? d_use(c, i->dreg) : d_def(c, i->dreg);
        if (d_simm8(i)) {
            tcg_out_modrm(s, OPC_IMUL_GvEvIb + ext, r, v);
            tcg_out8(s, i->imm);
        } else {
            tcg_out_modrm(s, OPC_IMUL_GvEvIz + ext, r, v);
            d_imm(s, i->imm, i->ot);
        }
    } else {
        r = d_use(c, i->dreg);
        tcg_out_modrm(s, OPC_IMUL_GvEv + ext, r, v);
    }
    d_set(c, i->dreg);
    if (d_keep(c, i)) {
        v = d_temp(c, D_LOW);
        tcg_out_modrm(s, OPC_SETCC | JCC_JO, 0, v);
        tcg_out_ext8u(s, v, v);
        d_new_flags(c, i, DK_MUL, i->dreg, d_hold(c, v), 0);
    } else {
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
    }
}

/* This cannot go on here: the instruction starts again in a block of TCG.  R8 to R15, RSP and flags are in place. */
static void d_bail(DCtx *c, int cond)
{
    TCGContext *s = c->s;
    tcg_insn_unit *miss;

    tcg_out_opc(s, OPC_JCC_long + cond, 0, 0, 0);
    miss = s->code_ptr;
    s->code_ptr += 4;
    tcg_out_section(s, true);
    tcg_patch32(miss, s->code_ptr - miss - 4);
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_ECX, s->bail_pc);
    tcg_out_movi(s, TCG_TYPE_I32, TCG_REG_EAX, s->bail_slot);
    tcg_out_jmp(s, tcg_bail);
    tcg_out_section(s, false);
}

static void d_muldiv(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGType type = i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32;
    int ext = d_rexw(i->ot);
    TCGReg v = TCG_REG_RCX;

    if (i->mem) {
        v = d_temp(c, 1u << TCG_REG_RCX | D_HIGH);
        d_load(c, i, 0, d_address(c, i), i->ot, v);
        c->lock = 1u << v;
        if (v == TCG_REG_RAX || v == TCG_REG_RDX) {
            c->fail = true;
            return;
        }
    }
    /* The host uses these two as well. */
    d_take(c, TCG_REG_RAX);
    d_take(c, TCG_REG_RDX);
    if (!i->mem) {
        v = d_use(c, i->sreg);
    }

    if (i->op >= 6) {
        /* A division that causes an exception is not for the host. */
        if (s->bail_slot < 0 || (c->live & ~c->ev)) {
            c->fail = true;
            return;
        }
        d_flush(c);
        c->hv = 0;
        if (i->op == 6) {
            tcg_out_modrm(s, OPC_CMP_GvEv + ext, d_pin[2], v);
            d_bail(c, JCC_JAE);
        } else {
            /* 0 and -1 */
            tcg_out_modrm_offset(s, OPC_LEA + ext, TCG_REG_RAX, v, 1);
            tgen_arithi(s, ARITH_CMP + ext, TCG_REG_RAX, 1, 0);
            d_bail(c, JCC_JBE);
            /* Is it a number that fits in half of the bits? */
            tcg_out_mov(s, type, TCG_REG_RDX, d_pin[0]);
            tcg_out_shifti(s, SHIFT_SAR + ext, TCG_REG_RDX, i->ot == MO_64 ? 63 : 31);
            tcg_out_modrm(s, OPC_CMP_GvEv + ext, TCG_REG_RDX, d_pin[2]);
            d_bail(c, JCC_JNE);
        }
        tcg_out_mov(s, type, TCG_REG_RDX, d_pin[2]);
    }
    tcg_out_mov(s, type, TCG_REG_RAX, d_pin[0]);
    tcg_out_modrm(s, OPC_GRP3_Ev + ext, i->op, v);
    tcg_out_mov(s, type, d_pin[0], TCG_REG_RAX);
    tcg_out_mov(s, type, d_pin[2], TCG_REG_RDX);
    d_set(c, 0);
    d_set(c, 2);
    if (i->op == 4) {
        /* CF and OF: is there something in RDX? */
        d_new_flags(c, i, DK_MUL, 0, 2, 0);
    } else if (i->op == 5) {
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
    }
}

static void d_cmov(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int opc = (OPC_CMOVCC | i->op) + (d_size(i->ot) & ~1);
    TCGReg r, v;

    if (i->mem) {
        DAddr a = d_address(c, i);

        v = d_temp(c, D_LOW);
        d_load(c, i, 0, a, i->ot, v);
        r = d_use(c, i->dreg);
        d_need_flags(c, i->fr);
        tcg_out_modrm(s, opc, r, v);
    } else if (i->sreg >= 8 && c->where[i->sreg] < 0) {
        r = d_use(c, i->dreg);
        d_need_flags(c, i->fr);
        tcg_out_modrm_offset(s, opc, r, TCG_AREG0, d_env(c, i->sreg));
    } else {
        v = d_use(c, i->sreg);
        r = d_use(c, i->dreg);
        d_need_flags(c, i->fr);
        tcg_out_modrm(s, opc, r, v);
    }
    d_set(c, i->dreg);
}

static void d_setcc(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg r;

    if (i->mem || i->dreg >= D_AH) {
        r = d_temp(c, D_LOW);
        d_need_flags(c, i->fr);
        tcg_out_modrm(s, OPC_SETCC | i->op, 0, r);
        if (i->mem) {
            DAddr a = d_address(c, i);

            d_store(c, i, 0, a, MO_8, r);
        } else {
            d_set_high(c, i->dreg, r);
        }
        return;
    }
    r = d_use(c, i->dreg);
    d_need_flags(c, i->fr);
    tcg_out_modrm(s, OPC_SETCC | i->op, 0, r);
    d_set(c, i->dreg);
}

/* The address @g + @v for access @n of the instruction; @g: RSP or RBP */
static DAddr d_stack(DCtx *c, const DInsn *i, int n, int g, int v)
{
    DAddr a = { .reg = d_pin[g], .disp = (g == D_RSP ? c->rsp : 0) + v };

    if (c->d->code32 && !d_find_group(c, &i->acc[n])) {
        a.reg = d_temp(c, D_HIGH);
        d_lea32(c, a.reg, d_pin[g], a.disp);
        a.disp = 0;
    }
    return a;
}

static void d_push(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    MemOp word = d_word(c);
    int size = 1 << word;

    if (i->mem) {
        TCGReg v = d_temp(c, D_LOW);

        d_load(c, i, 0, d_address(c, i), word, v);
        d_store(c, i, 1, d_stack(c, i, 1, D_RSP, -size), word, v);
    } else if (i->has_imm) {
        DHost h = d_access(c, i, 0, d_stack(c, i, 0, D_RSP, -size), word, TCG_TYPE_I64, false, true, -1);

        d_mem(c, OPC_MOVL_EvIz + d_rexw(word), 0, &h);
        tcg_out32(s, i->imm);
        d_done(c, &h);
        if (h.l && !h.l->group) {
            tcg_insn_unit *p = s->code_ptr;

            tcg_out_movi(s, TCG_TYPE_I64, h.reg, i->imm);
            d_only_slow(c, &h, p);
        }
    } else {
        TCGReg r = d_use(c, i->sreg);

        d_store(c, i, 0, d_stack(c, i, 0, D_RSP, -size), word, r);
    }
    d_add_rsp(c, -size);
}

static void d_pop(DCtx *c, const DInsn *i)
{
    TCGReg r;

    if (i->mem) {
        r = d_temp(c, D_LOW);
        d_load(c, i, 0, d_stack(c, i, 0, D_RSP, 0), d_word(c), r);
        d_store(c, i, 1, d_address(c, i), d_word(c), r);
        d_add_rsp(c, 1 << d_word(c));
        return;
    }
    if (i->dreg == D_RSP) {
        r = d_temp(c, D_LOW);
        d_load(c, i, 0, d_stack(c, i, 0, D_RSP, 0), d_word(c), r);
        c->rsp = 0;             /* has a new value */
        tcg_out_mov(c->s, TCG_TYPE_I64, d_pin[D_RSP], r);
        d_set(c, D_RSP);
        return;
    }
    d_ready(c, i, 0);
    r = d_def(c, i->dreg);
    d_load(c, i, 0, d_stack(c, i, 0, D_RSP, 0), d_word(c), r);
    d_add_rsp(c, 1 << d_word(c));
    d_set(c, i->dreg);
}

static void d_leave(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg v = d_temp(c, D_LOW);

    d_load(c, i, 0, d_stack(c, i, 0, D_RBP, 0), d_word(c), v);
    c->rsp = 0;                 /* has a new value */
    tcg_out_modrm_offset(s, d_opc_lea(c), d_pin[D_RSP], d_pin[D_RBP], 1 << d_word(c));
    tcg_out_mov(s, TCG_TYPE_I64, d_pin[D_RBP], v);
    d_set(c, D_RSP);
    d_set(c, D_RBP);
}

/* XCHG and XADD with memory: @opc: without the lowest bit, which stands for the size */
static void d_xchg_mem(DCtx *c, const DInsn *i, int opc)
{
    TCGReg r = d_use(c, i->sreg);
    DHost h = d_access(c, i, 0, d_address(c, i), i->ot, TCG_TYPE_I64, true, true, -1);

    d_lock(c, i);
    d_mem(c, opc + d_size(i->ot) + (i->ot == MO_8 ? P_REXB_R : 0), r, &h);
    d_done(c, &h);
    d_set(c, i->sreg);
}

static void d_cmpxchg(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg r;
    DHost h;

    d_take(c, TCG_REG_RAX);
    r = d_use(c, i->sreg);
    tcg_out_mov(s, TCG_TYPE_I64, TCG_REG_RAX, d_pin[0]);
    h = d_access(c, i, 0, d_address(c, i), i->ot, TCG_TYPE_I64, true, true, -1);
    d_lock(c, i);
    d_mem(c, (0xb0 | P_EXT) + d_size(i->ot) + (i->ot == MO_8 ? P_REXB_R : 0), r, &h);
    d_done(c, &h);
    if (i->ot == MO_32) {
        /* The upper half only changes with the lower one. */
        tcg_out_modrm(s, OPC_CMOVCC | JCC_JNE | P_REXW, d_pin[0], TCG_REG_RAX);
    } else {
        tcg_out_mov(s, TCG_TYPE_I64, d_pin[0], TCG_REG_RAX);
    }
    d_set(c, 0);
    d_new_flags(c, i, DK_NONE, 0, 0, 0);
}

static void d_xchg(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg x, y;

    if (i->mem) {
        d_xchg_mem(c, i, 0x86);
        return;
    }
    x = d_use(c, i->dreg);
    y = d_use(c, i->sreg);

    tcg_out_modrm(s, OPC_XCHG_EvGv + d_rexw(i->ot), y, x);
    d_set(c, i->dreg);
    d_set(c, i->sreg);
}

static void d_bt(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    int ext = d_size(i->ot) & ~1;
    TCGReg r;

    if (i->mem && i->op != OPC_GRPBT_BT) {
        DHost h = d_access(c, i, 0, d_address(c, i), i->ot, TCG_TYPE_I64, true, true, -1);

        if ((i->need & i->fw) && (i->need & ~i->fw & ~c->hv)) {
            c->fail = true;             /* flags of before, which are only in memory now */
        }
        d_lock(c, i);
        d_mem(c, OPC_GRPBT + ext, i->op, &h);
        tcg_out8(s, i->imm);
        d_done(c, &h);
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
        return;
    }
    if (i->mem) {
        r = d_temp(c, D_LOW);
        d_load(c, i, 0, d_address(c, i), i->ot, r);
    } else {
        r = d_use(c, i->dreg);
    }
    d_keep_flags(c, i);
    if (i->has_imm) {
        tcg_out_modrm(s, OPC_GRPBT + ext, i->op, r);
        tcg_out8(s, i->imm);
    } else {
        tcg_out_modrm(s, (0x83 | i->op << 3 | P_EXT) + ext, d_use(c, i->sreg), r);
    }
    if (i->op != OPC_GRPBT_BT) {
        d_set(c, i->dreg);
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
    } else {
        d_new_flags(c, i, DK_BT, !i->mem ? i->dreg : d_keep(c, i) ? d_hold(c, r) : D_AH,
                    i->has_imm ? D_NONE : i->sreg, i->imm);
    }
}

/* BSF, BSR, TZCNT, LZCNT, POPCNT */
static void d_bits(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    TCGReg r, v;

    if (i->mem) {
        DAddr a = d_address(c, i);

        v = d_temp(c, D_LOW);
        d_load(c, i, 0, a, i->ot, v);
    } else {
        v = d_use(c, i->sreg);
    }
    r = d_use(c, i->dreg);
    tcg_out_modrm(s, (i->op | P_EXT) + (d_size(i->ot) & ~1) + (i->imm ? P_SIMDF3 : 0), r, v);
    d_set(c, i->dreg);
    d_new_flags(c, i, DK_NONE, 0, 0, 0);
}

static inline intptr_t d_xmm(DCtx *c, int x)
{
    return c->e->xmm + x * c->e->xmm_size;
}

static void d_vector(DCtx *c, const DInsn *i)
{
    static const int ld[] = { OPC_MOVD_VyEy, OPC_MOVQ_VqWq, OPC_MOVDQU_VxWx };
    static const int st[] = { OPC_MOVD_EyVy, OPC_MOVQ_WqVq, OPC_MOVDQU_WxVx };
    const TCGReg x = TCG_REG_XMM0;
    TCGContext *s = c->s;
    MemOp mop = i->ot | (i->aligned ? MO_ALIGN : 0);
    DAddr a;
    DHost h;
    TCGReg r;

    switch (i->kind) {
    case D_XLD:
        if (i->mem) {
            a = d_address(c, i);
            h = d_access(c, i, 0, a, mop, TCG_TYPE_V128, true, false, x);
            d_value(c, x, &h, true, mop, TCG_TYPE_V128, true);
            d_done(c, &h);
        } else {
            tcg_out_vex_modrm_offset(s, ld[i->ot - MO_32], x, 0, TCG_AREG0, d_xmm(c, i->sreg));
        }
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx, x, 0, TCG_AREG0, d_xmm(c, i->dreg));
        break;
    case D_XST:
        a = d_address(c, i);
        if (i->ot < MO_128) {
            r = d_temp(c, D_LOW);
            tcg_out_ld(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, r, TCG_AREG0, d_xmm(c, i->sreg));
            d_store(c, i, 0, a, i->ot, r);
            break;
        }
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx, x, 0, TCG_AREG0, d_xmm(c, i->sreg));
        h = d_access(c, i, 0, a, mop, TCG_TYPE_V128, false, true, x);
        d_value(c, x, &h, true, mop, TCG_TYPE_V128, false);
        d_done(c, &h);
        break;
    case D_XMOV:
        if (i->sreg != i->dreg) {
            tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx, x, 0, TCG_AREG0, d_xmm(c, i->sreg));
            tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx, x, 0, TCG_AREG0, d_xmm(c, i->dreg));
        }
        break;
    case D_XLOW:
        if (i->sreg != i->dreg) {
            tcg_out_vex_modrm_offset(s, ld[i->ot - MO_32], x, 0, TCG_AREG0, d_xmm(c, i->sreg));
            tcg_out_vex_modrm_offset(s, st[i->ot - MO_32], x, 0, TCG_AREG0, d_xmm(c, i->dreg));
        }
        break;
    case D_XXOR:
        if (i->sreg == i->dreg) {
            tcg_out_vex_modrm(s, OPC_PXOR, x, x, x);
        } else {
            tcg_out_vex_modrm_offset(s, OPC_MOVDQU_VxWx, x, 0, TCG_AREG0, d_xmm(c, i->sreg));
            tcg_out_vex_modrm_offset(s, OPC_PXOR, x, x, TCG_AREG0, d_xmm(c, i->dreg));
        }
        tcg_out_vex_modrm_offset(s, OPC_MOVDQU_WxVx, x, 0, TCG_AREG0, d_xmm(c, i->dreg));
        break;
    case D_X2G:
        if (i->mem) {
            a = d_address(c, i);
            r = d_temp(c, D_LOW);
            tcg_out_ld(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, r, TCG_AREG0, d_xmm(c, i->sreg));
            d_store(c, i, 0, a, i->ot, r);
        } else {
            r = d_def(c, i->dreg);
            tcg_out_ld(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, r, TCG_AREG0, d_xmm(c, i->sreg));
            d_set(c, i->dreg);
        }
        break;
    default: /* D_G2X */
        if (i->mem) {
            a = d_address(c, i);
            r = d_temp(c, D_LOW);
            d_load(c, i, 0, a, i->ot, r);
        } else {
            r = d_use(c, i->sreg);
        }
        if (i->ot == MO_32) {
            TCGReg t = d_temp(c, D_LOW);

            tcg_out_ext32u(s, t, r);
            r = t;
        }
        tcg_out_st(s, TCG_TYPE_I64, r, TCG_AREG0, d_xmm(c, i->dreg));
        tcg_out_sti(s, TCG_TYPE_I64, 0, TCG_AREG0, d_xmm(c, i->dreg) + 8);
        break;
    }
}

/* ------------------------------------------------------------------------------------------------------------------- */
/* The end of a block                                                                                                  */
/* ------------------------------------------------------------------------------------------------------------------- */

/* The address @pc + @ofs of the guest */
static inline uint64_t d_target(const TCGDirect *d, uint64_t pc, int64_t ofs)
{
    return d->code32 ? (uint32_t)(pc + ofs) : pc + ofs;
}

/* Is there a check for exit requests?  See gen_jmp_rel(). */
static inline bool d_is_back(DCtx *c, uint64_t to)
{
    return to <= c->insn[c->nb - 1].ofs + (c->d->pc & c->s->page_mask);
}

/* Go on at @to, by way of exit @n.  Ends in the first section. */
static void d_goto(DCtx *c, uint64_t to, int n)
{
    TCGContext *s = c->s;
    uint64_t mask = c->s->page_mask;
    int ofs = to & ~mask;

    if (!((to ^ c->d->pc) & mask)) {
        tcg_insn_unit *p = NULL;

        if (d_is_back(c, to)) {
            tcg_out_modrm_offset(s, OPC_ARITH_EvIb, ARITH_CMP, TCG_AREG0, NEG_OFS(icount_decr.u32));
            tcg_out8(s, 0);
            tcg_out_opc(s, OPC_JCC_long + JCC_JL, 0, 0, 0);
            p = s->code_ptr;
            s->code_ptr += 4;
        }
        tcg_out_goto_tb(s, n);
        if (p) {
            tcg_patch32(p, s->code_ptr - p - 4);
        }
        tcg_out_exit_page(s, ofs, n);
        tcg_out_section(s, false);
    } else {
        int64_t delta = (to & mask) - (c->d->pc & mask);
        TCGArg args[5] = { n | (c->d->code32 ? 0 : 2) | (delta < 0) << 2, c->d->link_ofs, c->e->eip, delta, ofs };

        if (c->d->code32) {
            args[3] = (int32_t)delta;
        } else if (delta != (int32_t)delta) {
            c->fail = true;
            return;
        }
        tcg_out_goto_page(s, args);
    }
}

/* A conditional jump straight to the block at @to in the same page */
static void d_jcc_goto(DCtx *c, int cond, uint64_t to, int n)
{
    TCGContext *s = c->s;

    for (int i = tcg_jmp_patch_gap(s->code_ptr + 2); i > 0; i--) {
        tcg_out8(s, 0x2e);                          /* a prefix without effect */
    }
    tcg_out_opc(s, OPC_JCC_long + cond, 0, 0, 0);
    set_jmp_insn_offset(s, n);
    tcg_out32(s, 0);
    tcg_out_section(s, true);
    set_jmp_reset_offset(s, n);
    tcg_out_exit_page(s, to & ~s->page_mask, n);
    tcg_out_section(s, false);
}

/* The same if the block at @to needs the flags: they are stored in the second section. */
static void d_jcc_goto_flags(DCtx *c, int cond, uint64_t to, int n)
{
    TCGContext *s = c->s;
    DCtx old = *c;
    tcg_insn_unit *p;

    tcg_out_opc(s, OPC_JCC_long + cond, 0, 0, 0);
    p = s->code_ptr;
    s->code_ptr += 4;
    tcg_out_section(s, true);
    tcg_patch32(p, s->code_ptr - p - 4);
    d_exit_flags(c);
    tcg_out_goto_tb(s, n);
    tcg_out_exit_page(s, to & ~s->page_mask, n);
    tcg_out_section(s, false);
    old.fail = c->fail;
    *c = old;
}

static void d_jcc(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;
    uint64_t mask = s->page_mask, to = d_target(c->d, c->next_pc, i->imm), next = d_target(c->d, c->next_pc, 0);
    bool to_here = !((to ^ c->d->pc) & mask), next_here = !((next ^ c->d->pc) & mask);
    int cond = i->op;

    d_flush(c);
    d_need_flags(c, i->fr);

    if (to_here && !d_is_back(c, to)) {
        if (c->dead_to) {
            d_jcc_goto(c, cond, to, 0);
        } else {
            d_jcc_goto_flags(c, cond, to, 0);
        }
        if (!c->dead_next) {
            d_exit_flags(c);
        }
        d_goto(c, next, 1);
    } else if (to_here && next_here) {
        /* A loop: first the way out */
        if (c->dead_next) {
            d_jcc_goto(c, cond ^ 1, next, 1);
        } else {
            d_jcc_goto_flags(c, cond ^ 1, next, 1);
        }
        if (!c->dead_to) {
            d_exit_flags(c);
        }
        d_goto(c, to, 0);
    } else {
        uint8_t *p;
        DCtx old;

        tcg_out8(s, OPC_JCC_short + cond);
        p = s->code_ptr++;
        old = *c;
        if (!c->dead_next) {
            d_exit_flags(c);
        }
        d_goto(c, next, 1);
        old.fail = c->fail;
        *c = old;
        if (s->code_ptr - p - 1 > 127) {
            c->fail = true;
        }
        *p = s->code_ptr - p - 1;
        if (!c->dead_to) {
            d_exit_flags(c);
        }
        d_goto(c, to, 0);
    }
}

/* Go on at the address in RCX. */
static void d_goto_rcx(DCtx *c, bool ret)
{
    TCGContext *s = c->s;
    TCGArg args[TCG_MAX_OP_ARGS] = { TCG_REG_RCX, c->d->jc_ofs, ret ? c->d->slot + 1 : 0 };
    int const_args[TCG_MAX_OP_ARGS] = { 0 };

    tcg_out_st(s, TCG_TYPE_I64, TCG_REG_RCX, TCG_AREG0, c->e->eip);
    tcg_out_op(s, INDEX_op_goto_pc, TCG_TYPE_I64, args, const_args);
}

static void d_ret(DCtx *c, const DInsn *i)
{
    d_exit_flags(c);            /* first, so that no register is kept for them */
    d_take(c, TCG_REG_RCX);
    d_load(c, i, 0, d_stack(c, i, 0, D_RSP, 0), d_word(c), TCG_REG_RCX);
    d_add_rsp(c, (1 << d_word(c)) + i->imm);
    d_flush(c);
    d_goto_rcx(c, true);
}

/* Put the address of the next instruction on the stack. */
static void d_push_next(DCtx *c, const DInsn *i, int n)
{
    TCGContext *s = c->s;
    TCGReg t;
    int ofs = c->next_pc - (c->d->pc & s->page_mask);

    /* What has to be stored for the flags comes before the call, and no register is kept for them. */
    if (i->kind == D_CALL_IND || !c->dead_to) {
        d_exit_flags(c);
    }
    t = d_page(c);

    tcg_out_modrm_offset(s, d_opc_lea(c), t, t, ofs);
    d_store(c, i, n, d_stack(c, i, n, D_RSP, -(1 << d_word(c))), d_word(c), t);
    d_add_rsp(c, -(1 << d_word(c)));
    d_flush(c);
    if (ofs <= ~s->page_mask) {
        /* It returns to this page: see gen_call_return() */
        tcg_out_ras_push(s, t, c->d->slot);
    }
}

static void d_call(DCtx *c, const DInsn *i)
{
    d_push_next(c, i, 0);
    d_goto(c, d_target(c->d, c->next_pc, i->imm), 0);
}

static void d_jump_ind(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;

    d_exit_flags(c);            /* first, so that no register is kept for them */
    if (i->mem) {
        DAddr a;

        d_take(c, TCG_REG_RCX);          /* it could have the group for this address */
        a = d_address(c, i);
        d_load(c, i, 0, a, d_word(c), TCG_REG_RCX);
        c->lock = 1u << TCG_REG_RCX;     /* the registers of the address are free again */
    } else {
        TCGReg r = d_use(c, i->sreg);

        if (r != TCG_REG_RCX) {
            d_take(c, TCG_REG_RCX);
            tcg_out_mov(s, c->d->code32 ? TCG_TYPE_I32 : TCG_TYPE_I64, TCG_REG_RCX, r);
        }
    }
    if (i->kind == D_CALL_IND) {
        d_push_next(c, i, i->mem);
    } else {
        d_flush(c);
    }
    d_goto_rcx(c, false);
}

/* ------------------------------------------------------------------------------------------------------------------- */

/* Instructions with RSP as an operand that need no code now: returns true if it is done. */
static bool d_rsp(DCtx *c, const DInsn *i)
{
    if (i->ot == d_word(c) && i->dreg == D_RSP && !i->mem) {
        if (i->kind == D_ALU && i->has_imm && (i->op == ARITH_ADD || i->op == ARITH_SUB) &&
            !(i->need & i->fw) && llabs(i->imm) < (1 << 29)) {
            d_add_rsp(c, i->op == ARITH_ADD ? i->imm : -i->imm);
            d_new_flags(c, i, DK_NONE, 0, 0, 0);
            return true;
        }
        if (i->kind == D_LEA && i->base == D_RSP && i->index < 0 && llabs((int64_t)i->disp) < (1 << 29)) {
            d_add_rsp(c, i->disp);
            return true;
        }
    }
    if (c->rsp && (i->dreg == D_RSP || i->sreg == D_RSP)) {
        if (i->kind == D_MOV && i->ot == d_word(c) && !i->mem && i->sreg == D_RSP && i->dreg < 8 && i->dreg != D_RSP) {
            tcg_out_modrm_offset(c->s, d_opc_lea(c), d_pin[i->dreg], d_pin[D_RSP], c->rsp);
            d_set(c, i->dreg);
            return true;
        }
        d_sync_rsp(c);
    }
    return false;
}

static void d_insn(DCtx *c, const DInsn *i)
{
    TCGContext *s = c->s;

    d_rescue_flags(c, i);
    if (d_rsp(c, i)) {
        return;
    }
    switch (i->kind) {
    case D_NOP:
        break;
    case D_MOV:
        d_mov(c, i);
        break;
    case D_MOVX:
        d_movx(c, i);
        break;
    case D_LEA:
        d_lea(c, i);
        break;
    case D_ALU:
        d_alu(c, i);
        break;
    case D_TEST:
        d_test(c, i);
        break;
    case D_UNARY:
        d_one(c, i, OPC_GRP3_Eb, i->op, -1);
        break;
    case D_INCDEC:
        d_one(c, i, 0xfe, i->op, -1);
        break;
    case D_SHIFT:
        d_shift(c, i);
        break;
    case D_SHIFTCL:
        d_shiftcl(c, i);
        break;
    case D_IMUL:
        d_imul(c, i);
        break;
    case D_MULDIV:
        d_muldiv(c, i);
        break;
    case D_CMOV:
        d_cmov(c, i);
        break;
    case D_SETCC:
        d_setcc(c, i);
        break;
    case D_PUSH:
        d_push(c, i);
        break;
    case D_POP:
        d_pop(c, i);
        break;
    case D_LEAVE:
        d_leave(c, i);
        break;
    case D_CDQ:
        d_clobber(c);
        tcg_out_mov(s, i->ot == MO_64 ? TCG_TYPE_I64 : TCG_TYPE_I32, d_pin[2], d_pin[0]);
        tcg_out_shifti(s, SHIFT_SAR + d_rexw(i->ot), d_pin[2], i->ot == MO_64 ? 63 : 31);
        d_set(c, 2);
        break;
    case D_CWDE:
        if (i->ot == MO_64) {
            tcg_out_ext32s(s, d_pin[0], d_pin[0]);
        } else if (i->ot == MO_32) {
            tcg_out_modrm(s, OPC_MOVSWL, d_pin[0], d_pin[0]);
        } else {
            tcg_out_modrm(s, OPC_MOVSBL | P_DATA16 | P_REXB_RM, d_pin[0], d_pin[0]);
        }
        d_set(c, 0);
        break;
    case D_XCHG:
        d_xchg(c, i);
        break;
    case D_BSWAP:
        {
            TCGReg r = d_use(c, i->dreg);

            tcg_out_opc(s, OPC_BSWAP + LOWREGMASK(r) + d_rexw(i->ot), 0, r, 0);
            d_set(c, i->dreg);
        }
        break;
    case D_BT:
        d_bt(c, i);
        break;
    case D_BITS:
        d_bits(c, i);
        break;
    case D_XADD:
        d_xchg_mem(c, i, 0xc0 | P_EXT);
        d_new_flags(c, i, DK_NONE, 0, 0, 0);
        break;
    case D_CMPXCHG:
        d_cmpxchg(c, i);
        break;
    case D_XLD ... D_G2X:
        d_vector(c, i);
        break;
    case D_JCC:
        d_jcc(c, i);
        break;
    case D_JMP:
        d_flush(c);
        if (!c->dead_to) {
            d_exit_flags(c);
        }
        d_goto(c, d_target(c->d, c->next_pc, i->imm), 0);
        break;
    case D_CALL:
        d_call(c, i);
        break;
    case D_RET:
        d_ret(c, i);
        break;
    default:
        d_jump_ind(c, i);
        break;
    }
}

/* The flags of the block before are in memory: @op is env->cc_op.  Is that a kind that d_load_flags() knows for @m? */
static bool d_guess_flags(DCtx *c, uint32_t op, uint8_t m)
{
    const TCGDirectEnv *e = c->e;
    const struct {
        int first, kind;
    } known[] = {
        { e->cc_subb, DK_SUB }, { e->cc_addb, DK_ADD }, { e->cc_logicb, DK_LOGIC }, { e->cc_shlb, DK_SHL },
        { e->cc_sarb, DK_SAR }, { e->cc_incb, DK_INC }, { e->cc_decb, DK_DEC },
    };

    for (int n = 0; n < ARRAY_SIZE(known); n++) {
        if (op - known[n].first < 4) {
            c->ek = known[n].kind;
            c->eot = op - known[n].first;
            return true;
        }
    }
    if (op == e->cc_eflags && m == DF_C) {
        c->ek = DK_EFLAGS;
        return true;
    }
    return false;
}

/*
 * Returns the size of the code, 0 if TCG has to do it, or the errors of
 * tcg_gen_code().
 */
int tcg_direct_gen(TCGContext *s, const TCGDirect *d)
{
    DInsn insn[D_MAX_INSNS];
    TranslationBlock *tb = s->gen_tb;
    uint64_t pc = d->pc, page = d->pc & s->page_mask;
    int avail = -(pc | s->page_mask), max = MIN(d->max_insns, D_MAX_INSNS), nb = 0, r;
    uint8_t need, made = 0, before = 0;
    bool ends = false, dead_next = false, dead_to = false, no_hold = false;
    const DInsn *last;
    DCtx ctx, *c = &ctx;

    while (nb < max && avail > 0) {
        DInsn *i = &insn[nb];
        int len = d_decode(d, pc - page, d->code + (pc - d->pc), avail, i);

        if (!len) {
            break;
        }
        i->ofs = pc - page;
        nb++;
        pc += len;
        avail -= len;
        if (i->kind >= D_JCC) {
            ends = true;
            break;
        }
    }
    if (!nb || (!ends && nb < D_MIN_INSNS && avail > 0) || (d->code32 && pc > UINT32_MAX)) {
        return 0;
    }

    /* Which flags does the next block need? */
    last = &insn[nb - 1];
    if (!ends) {
        dead_next = d->flags_dead(d, d_target(d, pc, 0));
        need = dead_next ? 0 : DF_ALL;
    } else if (last->kind == D_JCC) {
        dead_next = d->flags_dead(d, d_target(d, pc, 0));
        dead_to = d->flags_dead(d, d_target(d, pc, last->imm));
        need = dead_next && dead_to ? 0 : DF_ALL;
    } else if (last->kind == D_JMP || last->kind == D_CALL) {
        dead_to = d->flags_dead(d, d_target(d, pc, last->imm));
        need = dead_to ? 0 : DF_ALL;
    } else {
        need = DF_ALL;
    }
    for (int k = nb - 1; k >= 0; k--) {
        DInsn *i = &insn[k];

        i->need = need;
        need = (need & ~i->fw) | i->fr;
        i->live = need;
    }
    /*
     * Flags of the block before that are read here, or kept while others
     * change: the block is made for the kind of flags that is there now, see
     * tcg_out_x86_cc_guess().  Otherwise they can only go through.
     */
    for (int k = 0; k < nb; k++) {
        before |= insn[k].fr & ~made;
        made |= insn[k].fw;
    }
    if (made && insn[nb - 1].need) {
        before |= DF_ALL & ~made;
    }
    d_analyze(insn, nb, d->code32 ? MO_32 : MO_64);

 again:
    ctx = (DCtx) { .s = s, .d = d, .e = d->env, .insn = insn, .nb = nb, .next_pc = pc, .ev = DF_ALL,
                   .ra = D_NONE, .rb = D_NONE, .no_hold = no_hold, .dead_next = dead_next, .dead_to = dead_to };
    memset(ctx.holds, D_NONE, sizeof(ctx.holds));
    memset(ctx.where, D_NONE, sizeof(ctx.where));

    /* As in tcg_gen_code() */
    tb->size = pc - d->pc;
    tb->icount = nb;
    tb->jmp_reset_offset[0] = TB_JMP_OFFSET_INVALID;
    tb->jmp_reset_offset[1] = TB_JMP_OFFSET_INVALID;
    tb->jmp_insn_offset[0] = TB_JMP_OFFSET_INVALID;
    tb->jmp_insn_offset[1] = TB_JMP_OFFSET_INVALID;
    tb->page2_skip = 0;
    tb->page_exits = 0;
    tcg_pool_reset(s);
    s->nb_lazy_dirty = 0;
    s->code_buf = tcg_splitwx_to_rw(tb->tc.ptr);
    s->code_ptr = s->code_buf;
    s->other_ptr = s->cold_gen_ptr;
    s->in_cold = false;
    s->linked_goto_tb = 0;
    s->env_ld.end = NULL;
    s->data_gen_ptr = NULL;
    s->pool_labels = NULL;
    QSIMPLEQ_INIT(&s->ldst_labels);
    s->gen_insn_data = tcg_malloc(sizeof(uint64_t) * nb * s->insn_start_words);
    s->bail_slot = d->no_group ? -1 : d->slot;
    s->bail_cc = tcg_guest_cc_dynamic;

    if (before) {
        const TCGArg guess[2] = { d->cc_op, insn[0].ofs };

        if (s->bail_slot < 0 || !d_guess_flags(c, d->cc_op, before)) {
            return 0;
        }
        tcg_out_x86_cc_guess(s, guess);
    }

    for (int k = 0; k < nb; k++) {
        const DInsn *i = &insn[k];

        s->gen_insn_data[k * 2] = i->ofs;
        s->gen_insn_data[k * 2 + 1] = tcg_guest_cc_dynamic;
        s->bail_pc = i->ofs;
        c->cur = k;
        c->live = i->live;
        c->touched = false;
        d_insn(c, i);
        c->live = i->need;
        c->lock = 0;
        if (c->held && no_hold && (c->live & ~c->ev)) {
            if (!c->cheap || (c->live & c->ev)) {
                return 0;
            }
            d_store_cheap(c);
        }
        if (c->held && !(c->live & ~c->ev)) {
            d_forget_flags(c);
        }
        for (int n = c->nb_groups - 1; n >= 0; n--) {
            if (c->group[n].last <= k * 2 + 1) {
                d_drop_group(c, n);
            }
        }
        if (c->fail) {
            break;
        }
        s->gen_insn_end_off[k] = tcg_current_code_size(s);
        if (unlikely((void *)s->code_ptr > s->code_gen_highwater || (void *)s->other_ptr > s->cold_gen_highwater)) {
            return -1;
        }
    }
    if (!ends && !c->fail) {
        d_flush(c);
        if (!c->dead_next) {
            d_exit_flags(c);
        }
        d_goto(c, d_target(d, pc, 0), 0);
        s->gen_insn_end_off[nb - 1] = tcg_current_code_size(s);
    }
    if (c->fail) {
        if (!c->short_of || no_hold) {
            return 0;
        }
        /* Too many registers were kept for the flags. */
        no_hold = true;
        goto again;
    }
    r = tcg_current_code_size(s);
    if (r > UINT16_MAX) {
        return 0;
    }

    tcg_out_section(s, true);
    ends = tcg_out_ldst_finalize(s);
    if (ends) {
        return (void *)s->code_ptr > s->cold_gen_highwater ? -1 : 0;
    }
    flush_idcache_range((uintptr_t)tcg_splitwx_to_rx(s->code_buf), (uintptr_t)s->code_buf, r);
    if (before) {
        tb->cc_guess = d->cc_op;
    }
    return r;
}
