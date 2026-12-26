#!/usr/bin/env python3
"""pin.py <qemu-src> (after simd.py): the eight classic guest registers live in host registers while generated code runs.

The stock translator keeps guest registers in memory: every block loads what it needs and stores what it changed, and
each changed register is also stored before every memory access (in case it faults). Here RAX, RCX, RDX, RBX, RSP, RBP,
RSI and RDI each have a host register of their own for the whole time, across jumps between blocks. They are written to
memory only when C code needs them: when leaving generated code, before most helper calls, and in the slow path of a
memory access.
"""
import sys

ROOT = sys.argv[1].rstrip("/") + "/"


def sub(path, pairs):
    s = open(ROOT + path).read()
    for old, new in pairs:
        n = s.count(old)
        if n != 1:
            sys.exit("pin.py: %s: expected 1 match, found %d for:\n%s" % (path, n, old))
        s = s.replace(old, new)
    open(ROOT + path, "w").write(s)
    print("pin: %s OK" % path)


sub("include/tcg/tcg.h", [
("""    unsigned int temp_allocated:1;
    unsigned int temp_subindex:2;
""",
"""    unsigned int temp_allocated:1;
    unsigned int temp_subindex:2;
    /* A global that is in @pin_reg all the time, see tcg_pin_global() */
    unsigned int pinned:1;
    TCGReg pin_reg:8;
"""),
("""    TCGRegSet reserved_regs;
    intptr_t current_frame_offset;
""",
"""    TCGRegSet reserved_regs;
    /*
     * Registers which hold a global: all of them, those that differ from
     * the copy in CPUArchState, and (liveness analysis only) those which
     * another temporary may use until it is moved to the global.
     */
    TCGRegSet pin_regs;
    TCGRegSet pin_dirty;
    TCGRegSet pin_claims;
    uint16_t pin_temp[TCG_TARGET_NB_REGS];
    uint16_t pin_claim_temp[TCG_TARGET_NB_REGS];
    intptr_t current_frame_offset;
"""),
("""extern __thread TCGContext *tcg_ctx;
""",
"""extern __thread TCGContext *tcg_ctx;

/*
 * Keep a global in the @n-th of the host registers that the backend has for
 * this.  Its offset from CPUArchState has to be tcg_pin_env_ofs[@n], which
 * the target defines for the code that enters and leaves generated code.
 */
#define TCG_MAX_PINS 8
extern const int tcg_pin_env_ofs[TCG_MAX_PINS];
void tcg_pin_global(TCGTemp *ts, int n);
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# Register allocator
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/tcg.c", [
("""static TCGTemp *tcg_global_mem_new_internal(TCGv_ptr base, intptr_t offset,
""",
"""void tcg_pin_global(TCGTemp *ts, int n)
{
#if TCG_TARGET_REG_BITS == 64 && defined(__x86_64__)
    TCGContext *s = tcg_ctx;
    TCGReg reg = tcg_target_pin_regs[n];

    assert(ts->kind == TEMP_GLOBAL && !ts->indirect_reg);
    assert(ts->mem_offset == tcg_pin_env_ofs[n]);
    ts->pinned = 1;
    ts->pin_reg = reg;
    s->pin_temp[reg] = temp_idx(ts);
    tcg_regset_set_reg(s->pin_regs, reg);
    tcg_regset_set_reg(s->reserved_regs, reg);
#endif
}

static inline TCGTemp *pin_owner(TCGContext *s, TCGReg reg)
{
    return &s->temps[s->pin_temp[reg]];
}

static TCGTemp *tcg_global_mem_new_internal(TCGv_ptr base, intptr_t offset,
"""),
# start of a block
("""        case TEMP_GLOBAL:
            break;
        case TEMP_EBB:
            val = TEMP_VAL_DEAD;
            /* fall through */
""",
"""        case TEMP_GLOBAL:
            if (ts->pinned) {
                val = TEMP_VAL_REG;
                ts->reg = ts->pin_reg;
                ts->mem_coherent = 0;
            }
            break;
        case TEMP_EBB:
            val = TEMP_VAL_DEAD;
            /* fall through */
"""),
("""    memset(s->reg_to_temp, 0, sizeof(s->reg_to_temp));
}
""",
"""    memset(s->reg_to_temp, 0, sizeof(s->reg_to_temp));
    for (TCGRegSet r = s->pin_regs; r; r &= r - 1) {
        s->reg_to_temp[ctz64(r)] = pin_owner(s, ctz64(r));
    }
    s->pin_dirty = s->pin_regs;
}
"""),
# liveness
("""/* liveness analysis: end of function: all temps are dead, and globals
   should be in memory. */
""",
"""/*
 * @ts would like to be in the register of a pinned global, because it will be
 * moved there.  That is possible while the value of the global is not needed.
 */
static TCGRegSet la_claim_pin(TCGContext *s, TCGTemp *ts, TCGRegSet set)
{
    TCGReg reg = ctz64(set);
    TCGRegSet all = tcg_target_available_regs[ts->type] & ~s->pin_regs;

    if (pin_owner(s, reg)->state != TS_DEAD) {
        return all;
    }
    if (tcg_regset_test_reg(s->pin_claims, reg)) {
        TCGTemp *other = &s->temps[s->pin_claim_temp[reg]];

        if (other != ts && other->state != TS_DEAD &&
            *la_temp_pref(other) == set) {
            return all;
        }
    }
    tcg_regset_set_reg(s->pin_claims, reg);
    s->pin_claim_temp[reg] = temp_idx(ts);
    return set;
}

static inline bool la_is_pin(TCGContext *s, TCGRegSet set)
{
    return (set & s->pin_regs) && is_power_of_2(set);
}

static void la_check_claims(TCGContext *s)
{
    for (TCGRegSet r = s->pin_claims; r; r &= r - 1) {
        TCGReg reg = ctz64(r);

        if (pin_owner(s, reg)->state != TS_DEAD) {
            TCGTemp *ts = &s->temps[s->pin_claim_temp[reg]];

            if (*la_temp_pref(ts) == ((TCGRegSet)1 << reg)) {
                *la_temp_pref(ts) = tcg_target_available_regs[ts->type] &
                                    ~s->pin_regs;
            }
            tcg_regset_reset_reg(s->pin_claims, reg);
        }
    }
}

/* Is the value of an input not needed any more? */
static inline bool la_input_dies(TCGTemp *ts)
{
    /* The home of a pinned global is its register. */
    return ts->pinned ? ts->state == TS_DEAD : ts->state & TS_DEAD;
}

/* liveness analysis: end of function: all temps are dead, and globals
   should be in memory. */
"""),
("""    /* ??? Should be redundant with the exit_tb that ends the TB.  */
    la_func_end(s, nb_globals, nb_temps);
""",
"""    /* ??? Should be redundant with the exit_tb that ends the TB.  */
    la_func_end(s, nb_globals, nb_temps);
    s->pin_claims = 0;
"""),
("""                for (i = 0; i < nb_oargs; i++) {
                    ts = arg_temp(op->args[i]);
                    if (ts->state & TS_DEAD) {
                        arg_life |= DEAD_ARG << i;
                    }
                    if (ts->state & TS_MEM) {
                        arg_life |= SYNC_ARG << i;
                    }
                    ts->state = TS_DEAD;
                    la_reset_pref(ts);
                }

                /* Not used -- it will be tcg_target_call_oarg_reg().  */
                memset(op->output_pref, 0, sizeof(op->output_pref));
""",
"""                for (i = 0; i < nb_oargs; i++) {
                    ts = arg_temp(op->args[i]);
                    if (la_input_dies(ts)) {
                        arg_life |= DEAD_ARG << i;
                    }
                    if ((ts->state & TS_MEM) && !ts->pinned) {
                        arg_life |= SYNC_ARG << i;
                    }
                    ts->state = TS_DEAD;
                    la_reset_pref(ts);
                }

                /* Not used -- it will be tcg_target_call_oarg_reg().  */
                memset(op->output_pref, 0, sizeof(op->output_pref));
                /* Instead: which pinned globals have a use after the call */
                for (TCGRegSet r = s->pin_regs; r; r &= r - 1) {
                    if (pin_owner(s, ctz64(r))->state != TS_DEAD) {
                        op->output_pref[0] |= r & -r;
                    }
                }
"""),
("""                /* Record arguments that die in this helper.  */
                for (i = nb_oargs; i < nb_iargs + nb_oargs; i++) {
                    ts = arg_temp(op->args[i]);
                    if (ts->state & TS_DEAD) {
""",
"""                /* Record arguments that die in this helper.  */
                for (i = nb_oargs; i < nb_iargs + nb_oargs; i++) {
                    ts = arg_temp(op->args[i]);
                    if (la_input_dies(ts)) {
"""),
("""                /* Output args are dead.  */
                if (ts->state & TS_DEAD) {
                    arg_life |= DEAD_ARG << i;
                }
                if (ts->state & TS_MEM) {
                    arg_life |= SYNC_ARG << i;
                }
""",
"""                /* Output args are dead.  */
                if (la_input_dies(ts)) {
                    arg_life |= DEAD_ARG << i;
                }
                if ((ts->state & TS_MEM) && !ts->pinned) {
                    arg_life |= SYNC_ARG << i;
                }
"""),
("""            /* Record arguments that die in this opcode.  */
            for (i = nb_oargs; i < nb_oargs + nb_iargs; i++) {
                ts = arg_temp(op->args[i]);
                if (ts->state & TS_DEAD) {
""",
"""            /* Record arguments that die in this opcode.  */
            for (i = nb_oargs; i < nb_oargs + nb_iargs; i++) {
                ts = arg_temp(op->args[i]);
                if (la_input_dies(ts)) {
"""),
("""                if (IS_DEAD_ARG(1)) {
                    *la_temp_pref(arg_temp(op->args[0]))
                        = *la_temp_pref(arg_temp(op->args[1]));
                }
                break;
""",
"""                if (IS_DEAD_ARG(1)) {
                    TCGTemp *ots = arg_temp(op->args[0]);
                    TCGRegSet set = output_pref(op, 0);

                    ts = arg_temp(op->args[1]);
                    if (ots->pinned) {
                        set = (TCGRegSet)1 << ots->pin_reg;
                    }
                    if (!ts->pinned && set) {
                        if (la_is_pin(s, set)) {
                            set = la_claim_pin(s, ts, set);
                        }
                        *la_temp_pref(ts) = set;
                    }
                }
                break;
"""),
("""                    /* If the combination is not possible, restart.  */
                    if (set == 0) {
                        set = ct->regs;
                    }
                    *pset = set;
                }
                break;
            }
            break;
        }
        op->life = arg_life;
""",
"""                    /* If the combination is not possible, restart.  */
                    if (set == 0) {
                        set = ct->regs;
                    }
                    if (la_is_pin(s, set)) {
                        /*
                         * Either it goes on in the same register, or that
                         * register will have the output.
                         */
                        if (set == *pset || IS_DEAD_ARG(i)) {
                            set = la_claim_pin(s, ts, set);
                        } else {
                            set = tcg_target_available_regs[ts->type] &
                                  ~s->pin_regs;
                        }
                    }
                    *pset = set;
                }
                break;
            }
            break;
        }
        op->life = arg_life;
        if (s->pin_claims) {
            la_check_claims(s);
        }
"""),
("""                    if (ct->ialias) {
                        set &= output_pref(op, ct->alias_index);
                    }
""",
"""                    if (ct->ialias) {
                        TCGTemp *ots = arg_temp(op->args[ct->alias_index]);

                        set &= ots->pinned ? (TCGRegSet)1 << ots->pin_reg
                               : output_pref(op, ct->alias_index);
                    }
"""),
("""                        if (arg_slot_reg_p(loc->arg_slot)) {
                            tcg_regset_set_reg(*la_temp_pref(ts),
                                tcg_target_call_iarg_regs[loc->arg_slot]);
                        }
                        break;
""",
"""                        if (arg_slot_reg_p(loc->arg_slot)) {
                            tcg_regset_set_reg(*la_temp_pref(ts),
                                tcg_target_call_iarg_regs[loc->arg_slot]);
                            *la_temp_pref(ts) &= ~s->pin_regs;
                        }
                        break;
"""),
("""                if (i < ARRAY_SIZE(op->output_pref)) {
                    op->output_pref[i] = *la_temp_pref(ts);
                }
""",
"""                if (i < ARRAY_SIZE(op->output_pref)) {
                    TCGRegSet set = *la_temp_pref(ts);

                    if (la_is_pin(s, set) &&
                        (!tcg_regset_test_reg(s->pin_claims, ctz64(set)) ||
                         s->pin_claim_temp[ctz64(set)] != temp_idx(ts))) {
                        set = tcg_target_available_regs[ts->type] &
                              ~s->pin_regs;
                    }
                    op->output_pref[i] = set;
                }
"""),
# register state
("""    case TEMP_FIXED:
        return;
    case TEMP_GLOBAL:
    case TEMP_TB:
        new_type = TEMP_VAL_MEM;
        break;
    case TEMP_EBB:
        new_type = free_or_dead < 0 ? TEMP_VAL_MEM : TEMP_VAL_DEAD;
        break;
""",
"""    case TEMP_FIXED:
        return;
    case TEMP_GLOBAL:
        if (ts->pinned && free_or_dead > 0) {
            new_type = TEMP_VAL_DEAD;
            break;
        }
        /* fall through */
    case TEMP_TB:
        new_type = TEMP_VAL_MEM;
        break;
    case TEMP_EBB:
        new_type = free_or_dead < 0 ? TEMP_VAL_MEM : TEMP_VAL_DEAD;
        break;
"""),
("""static void temp_save(TCGContext *s, TCGTemp *ts, TCGRegSet allocated_regs)
{
""",
"""static void temp_save(TCGContext *s, TCGTemp *ts, TCGRegSet allocated_regs)
{
    if (ts->pinned) {
        tcg_debug_assert(ts->val_type == TEMP_VAL_REG &&
                         ts->reg == ts->pin_reg);
        return;
    }
"""),
("""        TCGTemp *ts = &s->temps[i];
        tcg_debug_assert(ts->val_type != TEMP_VAL_REG
                         || ts->kind == TEMP_FIXED
                         || ts->mem_coherent);
""",
"""        TCGTemp *ts = &s->temps[i];
        tcg_debug_assert(ts->pinned
                         ? ts->val_type == TEMP_VAL_REG &&
                           ts->reg == ts->pin_reg
                         : ts->val_type != TEMP_VAL_REG
                           || ts->kind == TEMP_FIXED
                           || ts->mem_coherent);
"""),
("""static void tcg_reg_alloc_do_movi(TCGContext *s, TCGTemp *ots,
                                  tcg_target_ulong val, TCGLifeData arg_life,
                                  TCGRegSet preferred_regs)
{
    /* ENV should not be modified.  */
    tcg_debug_assert(!temp_readonly(ots));

""",
"""/* The register in which a pinned global belongs has its value now. */
static void pin_is_set(TCGContext *s, TCGTemp *ts)
{
    set_temp_val_reg(s, ts, ts->pin_reg);
    ts->mem_coherent = 0;
    tcg_regset_set_reg(s->pin_dirty, ts->pin_reg);
}

/* Bring a new value of a pinned global into its register. */
static void pin_settle(TCGContext *s, TCGTemp *ts)
{
    tcg_debug_assert(ts->val_type == TEMP_VAL_REG);
    if (ts->reg != ts->pin_reg) {
        tcg_debug_assert(s->reg_to_temp[ts->pin_reg] == NULL);
        tcg_out_mov(s, ts->type, ts->pin_reg, ts->reg);
    }
    pin_is_set(s, ts);
}

/* Update the copy in CPUArchState. */
static void pin_store(TCGContext *s, TCGTemp *ts)
{
    if (tcg_regset_test_reg(s->pin_dirty, ts->pin_reg)) {
        tcg_out_st(s, ts->type, ts->pin_reg, ts->mem_base->reg,
                   ts->mem_offset);
        tcg_regset_reset_reg(s->pin_dirty, ts->pin_reg);
    }
}

/*
 * The pinned register in which output @i of @op is best computed: its own
 * or the one of the global to which it will be moved.
 */
static int pin_for_output(TCGContext *s, const TCGOp *op, int i)
{
    TCGTemp *ts = arg_temp(op->args[i]);

    if (ts->pinned) {
        return op->life & (DEAD_ARG << i) ? -1 : ts->pin_reg;
    }
    if (i < ARRAY_SIZE(op->output_pref) &&
        la_is_pin(s, op->output_pref[i])) {
        return ctz64(op->output_pref[i]);
    }
    return -1;
}

/*
 * Can output @ts of the current operation be in the pinned register @pin?
 * If that is on the way to another global (see la_claim_pin), the old value
 * of the global is not needed after the operation.
 */
static bool pin_take(TCGContext *s, int pin, TCGTemp *ts)
{
    TCGTemp *cur = s->reg_to_temp[pin];

    if (cur && cur != ts) {
        if (!cur->pinned || ts->pinned) {
            return false;
        }
        temp_dead(s, cur);
    }
    return true;
}

static void tcg_reg_alloc_do_movi(TCGContext *s, TCGTemp *ots,
                                  tcg_target_ulong val, TCGLifeData arg_life,
                                  TCGRegSet preferred_regs)
{
    /* ENV should not be modified.  */
    tcg_debug_assert(!temp_readonly(ots));

    if (ots->pinned) {
        if (IS_DEAD_ARG(0)) {
            temp_dead(s, ots);
        } else {
            tcg_debug_assert(s->reg_to_temp[ots->pin_reg] == NULL ||
                             s->reg_to_temp[ots->pin_reg] == ots);
            tcg_out_movi(s, ots->type, ots->pin_reg, val);
            pin_is_set(s, ots);
        }
        return;
    }

"""),
("""    tcg_debug_assert(ts->val_type == TEMP_VAL_REG);
    ireg = ts->reg;

    if (IS_DEAD_ARG(0)) {
""",
"""    tcg_debug_assert(ts->val_type == TEMP_VAL_REG);
    ireg = ts->reg;

    if (ots->pinned && !IS_DEAD_ARG(0)) {
        oreg = ots->pin_reg;
        if (ireg == oreg && ots != ts) {
            /* The value has been computed in the right place. */
            if (IS_DEAD_ARG(1)) {
                temp_dead(s, ts);
            } else {
                TCGReg nr = tcg_reg_alloc(s, tcg_target_available_regs[itype],
                                          allocated_regs, 0, false);
                tcg_out_mov(s, itype, nr, ireg);
                set_temp_val_reg(s, ts, nr);
            }
        } else if (ireg != oreg) {
            tcg_debug_assert(s->reg_to_temp[oreg] == NULL ||
                             s->reg_to_temp[oreg] == ots);
            tcg_out_mov(s, otype, oreg, ireg);
            if (IS_DEAD_ARG(1)) {
                temp_dead(s, ts);
            }
        }
        pin_is_set(s, ots);
        return;
    }

    if (IS_DEAD_ARG(0)) {
"""),
("""    if (IS_DEAD_ARG(1) && ts->kind != TEMP_FIXED) {
        /*
         * The mov can be suppressed.  Kill input first, so that it
""",
"""    if (IS_DEAD_ARG(1) && ts->kind != TEMP_FIXED &&
        (!tcg_regset_test_reg(s->pin_regs, ireg) ||
         pin_for_output(s, op, 0) == ireg)) {
        /*
         * The mov can be suppressed.  Kill input first, so that it
"""),
("""        if (ots->val_type == TEMP_VAL_REG) {
            oreg = ots->reg;
        } else {
            /* Make sure to not spill the input register during allocation. */
""",
"""        if (ots->val_type == TEMP_VAL_REG) {
            oreg = ots->reg;
        } else if (pin_for_output(s, op, 0) >= 0 &&
                   pin_for_output(s, op, 0) != ireg &&
                   pin_take(s, pin_for_output(s, op, 0), ots)) {
            oreg = pin_for_output(s, op, 0);
        } else {
            /* Make sure to not spill the input register during allocation. */
"""),
("""    set_temp_val_reg(s, ots, oreg);
    ots->mem_coherent = 0;

    if (NEED_SYNC_ARG(0)) {
        temp_sync(s, ots, allocated_regs, 0, 0);
    }
}
""",
"""    if (IS_DEAD_ARG(1) && ts->val_type == TEMP_VAL_REG &&
        ts->kind != TEMP_FIXED) {
        /* A pinned register that could not be taken over */
        temp_dead(s, ts);
    }
    set_temp_val_reg(s, ots, oreg);
    ots->mem_coherent = 0;

    if (NEED_SYNC_ARG(0)) {
        temp_sync(s, ots, allocated_regs, 0, 0);
    }
}
"""),
# operations
("""    TCGArg new_args[TCG_MAX_OP_ARGS];
    int const_args[TCG_MAX_OP_ARGS];
    TCGCond op_cond;

    nb_oargs = def->nb_oargs;
""",
"""    TCGArg new_args[TCG_MAX_OP_ARGS];
    int const_args[TCG_MAX_OP_ARGS];
    TCGCond op_cond;
    TCGRegSet i_pins = 0;
    int pin;

    nb_oargs = def->nb_oargs;
"""),
("""                } else if (ts->val_type == TEMP_VAL_REG) {
                    /*
                     * Check if the current register has already been
                     * allocated for another input.
                     */
                    allocate_new_reg =
                        tcg_regset_test_reg(i_allocated_regs, reg);
                }
""",
"""                } else if (ts->val_type == TEMP_VAL_REG &&
                           tcg_regset_test_reg(s->pin_regs, reg)) {
                    /*
                     * This is only for a value which will be in the same
                     * global, or on the way there.
                     */
                    allocate_new_reg =
                        tcg_regset_test_reg(i_pins, reg) ||
                        pin_for_output(s, op, arg_ct->alias_index) != reg;
                } else if (ts->val_type == TEMP_VAL_REG) {
                    /*
                     * Check if the current register has already been
                     * allocated for another input.
                     */
                    allocate_new_reg =
                        tcg_regset_test_reg(i_allocated_regs, reg);
                }
"""),
("""                temp_load(s, ts, tcg_target_available_regs[ts->type],
                          i_allocated_regs, 0);
                reg = tcg_reg_alloc(s, i_required_regs, i_allocated_regs,
                                    i_preferred_regs, ts->indirect_base);
                copyto_new_reg = true;
            }
            break;
""",
"""                temp_load(s, ts, tcg_target_available_regs[ts->type],
                          i_allocated_regs, 0);
                pin = -1;
                if (arg_ct->ialias && s->pin_regs) {
                    /* Build a new value of a pinned global in its register,
                       if the old one is not an input as well. */
                    pin = pin_for_output(s, op, arg_ct->alias_index);
                    if (pin >= 0) {
                        TCGTemp *ots = arg_temp(op->args[arg_ct->alias_index]);

                        if (!tcg_regset_test_reg(i_required_regs, pin)) {
                            pin = -1;
                        }
                        for (int j = nb_oargs;
                             pin >= 0 && j < nb_oargs + nb_iargs; j++) {
                            TCGTemp *its = arg_temp(op->args[j]);

                            if (its == ots ||
                                (its->val_type == TEMP_VAL_REG &&
                                 its->reg == pin)) {
                                pin = -1;
                            }
                        }
                        if (pin >= 0 && !pin_take(s, pin, ots)) {
                            pin = -1;
                        }
                    }
                }
                if (pin >= 0) {
                    reg = pin;
                } else {
                    reg = tcg_reg_alloc(s, i_required_regs, i_allocated_regs,
                                        i_preferred_regs, ts->indirect_base);
                }
                copyto_new_reg = true;
            }
            break;
"""),
("""        new_args[i] = reg;
        const_args[i] = 0;
        tcg_regset_set_reg(i_allocated_regs, reg);
    }
""",
"""        new_args[i] = reg;
        const_args[i] = 0;
        i_pins |= s->pin_regs & ((TCGRegSet)1 << reg);
        tcg_regset_set_reg(i_allocated_regs, reg);
    }
"""),
("""                if (arg_ct->oalias && !const_args[arg_ct->alias_index]) {
                    reg = new_args[arg_ct->alias_index];
                } else if (arg_ct->newreg) {
                    reg = tcg_reg_alloc(s, arg_ct->regs,
""",
"""                pin = s->pin_regs ? pin_for_output(s, op, i) : -1;
                if (arg_ct->oalias && !const_args[arg_ct->alias_index]) {
                    reg = new_args[arg_ct->alias_index];
                } else if (pin >= 0 &&
                           tcg_regset_test_reg(arg_ct->regs, pin) &&
                           !(arg_ct->newreg &&
                             tcg_regset_test_reg(i_pins, pin)) &&
                           pin_take(s, pin, ts)) {
                    reg = pin;
                } else if (arg_ct->newreg) {
                    reg = tcg_reg_alloc(s, arg_ct->regs,
"""),
("""        /* ENV should not be modified.  */
        tcg_debug_assert(!temp_readonly(ts));

        if (NEED_SYNC_ARG(i)) {
            temp_sync(s, ts, o_allocated_regs, 0, IS_DEAD_ARG(i));
        } else if (IS_DEAD_ARG(i)) {
            temp_dead(s, ts);
        }
    }
}
""",
"""        /* ENV should not be modified.  */
        tcg_debug_assert(!temp_readonly(ts));

        if (NEED_SYNC_ARG(i)) {
            temp_sync(s, ts, o_allocated_regs, 0, IS_DEAD_ARG(i));
        } else if (IS_DEAD_ARG(i)) {
            temp_dead(s, ts);
        } else if (ts->pinned) {
            pin_settle(s, ts);
        }
    }
}
"""),
# calls
("""    TCGRegSet allocated_regs = s->reserved_regs;
    int i;

    /*
     * Move inputs into place in reverse order,
     * so that we place stacked arguments first.
     */
""",
"""    TCGRegSet allocated_regs = s->reserved_regs;
    TCGRegSet pin_clobbered = s->pin_regs & tcg_target_call_clobber_regs;
    TCGRegSet pin_reload = 0;
    int i;

    /*
     * Pinned globals: update the copies in memory which the helper can see,
     * and of those that will be overwritten.
     */
    for (TCGRegSet r = s->pin_regs; r; r &= r - 1) {
        TCGReg reg = ctz64(r);
        TCGTemp *ts = pin_owner(s, reg);

        if (ts->val_type != TEMP_VAL_REG) {
            continue;
        }
        if (!(info->flags & TCG_CALL_NO_READ_GLOBALS) ||
            tcg_regset_test_reg(pin_clobbered, reg)) {
            pin_store(s, ts);
        }
        if (tcg_regset_test_reg(pin_clobbered, reg)) {
            set_temp_val_nonreg(s, ts, TEMP_VAL_MEM);
            ts->mem_coherent = 1;
            tcg_regset_set_reg(pin_reload, reg);
        } else if (!(info->flags & (TCG_CALL_NO_READ_GLOBALS |
                                    TCG_CALL_NO_WRITE_GLOBALS))) {
            tcg_regset_set_reg(pin_reload, reg);
        }
    }
    allocated_regs &= ~pin_clobbered;

    /*
     * Move inputs into place in reverse order,
     * so that we place stacked arguments first.
     */
"""),
("""    } else if (info->flags & TCG_CALL_NO_WRITE_GLOBALS) {
        sync_globals(s, allocated_regs);
    } else {
        save_globals(s, allocated_regs);
    }

    /*
     * If the ABI passes a pointer to the returned struct as the first
""",
"""    } else if (!s->pin_regs) {
        if (info->flags & TCG_CALL_NO_WRITE_GLOBALS) {
            sync_globals(s, allocated_regs);
        } else {
            save_globals(s, allocated_regs);
        }
    }

    /*
     * If the ABI passes a pointer to the returned struct as the first
"""),
("""    tcg_out_call(s, tcg_call_func(op), info);

""",
"""    tcg_out_call(s, tcg_call_func(op), info);

    for (TCGRegSet r = pin_reload; r; r &= r - 1) {
        TCGReg reg = ctz64(r);
        TCGTemp *ts = pin_owner(s, reg);

        if (ts->val_type == TEMP_VAL_DEAD) {
            continue;
        }
        if (!tcg_regset_test_reg(op->output_pref[0], reg)) {
            /* It has a new value before the next use. */
            temp_dead(s, ts);
            continue;
        }
        tcg_out_ld(s, ts->type, reg, ts->mem_base->reg, ts->mem_offset);
        set_temp_val_reg(s, ts, reg);
        ts->mem_coherent = 0;
        tcg_regset_reset_reg(s->pin_dirty, reg);
    }

"""),
("""    case TCG_CALL_RET_BY_REF:
        /* The callee has performed a write through the reference. */
        for (i = 0; i < nb_oargs; i++) {
            TCGTemp *ts = arg_temp(op->args[i]);
""",
"""    case TCG_CALL_RET_BY_REF:
        /* The callee has performed a write through the reference. */
        for (i = 0; i < nb_oargs; i++) {
            TCGTemp *ts = arg_temp(op->args[i]);
            assert(!ts->pinned);
"""),
("""        TCGTemp *ts = arg_temp(op->args[i]);
        if (NEED_SYNC_ARG(i)) {
            temp_sync(s, ts, s->reserved_regs, 0, IS_DEAD_ARG(i));
        } else if (IS_DEAD_ARG(i)) {
            temp_dead(s, ts);
        }
    }
}
""",
"""        TCGTemp *ts = arg_temp(op->args[i]);
        if (NEED_SYNC_ARG(i)) {
            temp_sync(s, ts, s->reserved_regs, 0, IS_DEAD_ARG(i));
        } else if (IS_DEAD_ARG(i)) {
            temp_dead(s, ts);
        } else if (ts->pinned) {
            pin_settle(s, ts);
        }
    }
}
"""),
("""            tcg_reg_alloc_bb_end(s, s->reserved_regs);
            tcg_out_label(s, arg_label(op->args[0]));
            break;
""",
"""            tcg_reg_alloc_bb_end(s, s->reserved_regs);
            tcg_out_label(s, arg_label(op->args[0]));
            s->pin_dirty = s->pin_regs;
            break;
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# x86-64 backend
# ---------------------------------------------------------------------------------------------------------------------
sub("tcg/i386/tcg-target.c.inc", [
("""# ifdef _WIN64
#  define TCG_REG_L0 TCG_REG_RDI
#  define TCG_REG_L1 TCG_REG_RSI
# else
#  define TCG_REG_L0 TCG_REG_R11
#  define TCG_REG_L1 TCG_REG_R10
# endif
""",
"""# define TCG_REG_L0 TCG_REG_R11
# define TCG_REG_L1 TCG_REG_R10

/*
 * Registers for tcg_pin_global().  On Windows only R9 does not survive a
 * function call.  RAX, RCX, RDX and R8 remain for everything else.
 */
static const TCGReg tcg_target_pin_regs[TCG_MAX_PINS] = {
    TCG_REG_RBX, TCG_REG_RSI, TCG_REG_RDI, TCG_REG_R12,
    TCG_REG_R14, TCG_REG_R15, TCG_REG_R13, TCG_REG_R9,
};
"""),
("""static const tcg_insn_unit *tcg_out_ldst_thunk(TCGContext *s, const void *func,
                                               bool is_st, bool is_vec)
{
""",
"""static void tcg_out_pins(TCGContext *s, bool is_ld, TCGRegSet which)
{
    for (int i = 0; i < TCG_MAX_PINS; i++) {
        if (tcg_regset_test_reg(which, tcg_target_pin_regs[i])) {
            (is_ld ? tcg_out_ld : tcg_out_st)(s, TCG_TYPE_I64,
                                              tcg_target_pin_regs[i],
                                              TCG_AREG0, tcg_pin_env_ofs[i]);
        }
    }
}

static const tcg_insn_unit *tcg_out_ldst_thunk(TCGContext *s, const void *func,
                                               bool is_st, bool is_vec)
{
"""),
("""    for (int r = 0; r < 16; r++) {
        if (tcg_regset_test_reg(save, r)) {
            tcg_out_push(s, r);
            n++;
        }
    }
""",
"""    /* For an exception */
    tcg_out_pins(s, false, ALL_GENERAL_REGS);

    for (int r = 0; r < 16; r++) {
        if (tcg_regset_test_reg(save, r)) {
            tcg_out_push(s, r);
            n++;
        }
    }
"""),
("""        /* jmp *tb.  */
        tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, tcg_target_call_iarg_regs[1]);
""",
"""        tcg_out_mov(s, TCG_TYPE_PTR, TCG_REG_EAX, tcg_target_call_iarg_regs[1]);
        tcg_out_pins(s, true, ALL_GENERAL_REGS);
        /* jmp *tb.  */
        tcg_out_modrm(s, OPC_GRP5, EXT5_JMPN_Ev, TCG_REG_EAX);
"""),
("""    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    if (have_avx2) {
""",
"""    tb_ret_addr = tcg_splitwx_to_rx(s->code_ptr);

    tcg_out_pins(s, false, ALL_GENERAL_REGS);
    if (have_avx2) {
"""),
("""    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
""",
"""    tcg_goto_pc_miss = tcg_splitwx_to_rx(s->code_ptr);
    tcg_out_pins(s, false, ALL_GENERAL_REGS);
    tcg_out_mov(s, TCG_TYPE_PTR, tcg_target_call_iarg_regs[0], TCG_AREG0);
    tcg_out_branch(s, 1, (const tcg_insn_unit *)helper_lookup_tb_ptr);
    tcg_out_pins(s, true, tcg_target_call_clobber_regs);
"""),
])

# ---------------------------------------------------------------------------------------------------------------------
# The guest
# ---------------------------------------------------------------------------------------------------------------------
sub("target/i386/tcg/translate.c", [
("""void tcg_x86_init(void)
{
""",
"""/* The most frequent first. */
static const uint8_t pinned_regs[TCG_MAX_PINS] = {
    R_ESP, R_EAX, R_EDI, R_ECX, R_EDX, R_ESI, R_EBX, R_EBP
};

const int tcg_pin_env_ofs[TCG_MAX_PINS] = {
    offsetof(CPUX86State, regs[R_ESP]), offsetof(CPUX86State, regs[R_EAX]),
    offsetof(CPUX86State, regs[R_EDI]), offsetof(CPUX86State, regs[R_ECX]),
    offsetof(CPUX86State, regs[R_EDX]), offsetof(CPUX86State, regs[R_ESI]),
    offsetof(CPUX86State, regs[R_EBX]), offsetof(CPUX86State, regs[R_EBP]),
};

void tcg_x86_init(void)
{
"""),
("""                                         offsetof(CPUX86State, regs[i]),
                                         reg_names[i]);
    }
""",
"""                                         offsetof(CPUX86State, regs[i]),
                                         reg_names[i]);
    }
    for (i = 0; i < TCG_MAX_PINS; ++i) {
        tcg_pin_global(tcgv_tl_temp(cpu_regs[pinned_regs[i]]), i);
    }
"""),
])
