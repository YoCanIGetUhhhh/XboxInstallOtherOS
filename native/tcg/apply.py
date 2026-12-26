"""CPU speed work on QEMU 10.0's code generator (x86-64 guest on x86-64 host). Applies the steps below in order.

  pcid      The guest may switch between programs without losing its translated addresses and block lookups (PCID).
  jc        Finding the next translated block happens inside the generated code, with two levels of tables.
  layout    The code that runs is packed tightly; headers, slow paths and exits live in a separate area.
  compact   Shorter instructions for the CPU fields that are used most; conditional jumps go straight to the next block.
  tune1     Cheaper second-level lookups; protecting a code page no longer searches whole tables.
  thunks    Slow paths of memory accesses keep all registers.
  strings   REP MOVS and REP STOS copy or fill whole pages at once.
  simd      SSE/AVX/FMA instructions run directly on the host CPU.
  pin       RAX, RCX, RDX, RBX, RSP, RBP, RSI and RDI stay in host registers while generated code runs.
  group     Memory accesses close to each other share one address check.
  x87       x87 and MMX instructions (all games up to about 2005) run directly on the host CPU.
  jc2       The second-level lookup of the next block needs no function call, and its table is four times as large.
  lazy      Flags and XMM/YMM registers stay in host registers across memory accesses; also fixes flags that were lost
            when the store of a SETcc instruction had a page fault.
  ahead     Flags are not stored if the next block overwrites them before anything reads them.
  fixes     Errors of QEMU 10.0 itself that a program in the guest can run into.
  sha       SHA-1 and SHA-256 instructions run directly on the host CPU; string compares keep the other XMM registers.
  ras       Guest calls and returns use the host's return prediction: a return goes to the next block without a lookup.
  xlink     Direct jumps and calls to other guest pages are linked directly, with one compare to check the page.
  fold      Address offsets go into the host's instruction, PUSH and POP are shorter, CMP + jump is one comparison.
  loop      Blocks with code in two pages, STI and STAC/CLAC no longer return to the main loop.
  tlbfast   The usual walk of the guest's page tables is one short function that remembers the last level of tables.
  tbindex   A table instead of a search tree finds the block for an address in the generated code.
  tiny      Translated blocks take a third less memory, and their code does not depend on where the program is loaded.
  evict     When the memory for translated code is full, only its oldest part is thrown away, not everything.
  store     Translated code is saved in a file and used again after the next start.
  fpflags   Calculations of QEMU itself do not leave flags in the guest's MXCSR.
  pause     Virtual CPUs that wait for each other (PAUSE) and page faults do not take QEMU's big lock any more.
  tsc       The guest knows that it can use the time stamp counter as its clock, so reading the time is not a system call.
  hpet      A HPET timer that Linux has switched off does not wake QEMU 250 to 1000 times per second.
  kern      System calls, returns from interrupts and switches between programs do not return to the main loop.
  stack     The guest's stack page is remembered: its address check needs half as many instructions.
  lean      Flags that nothing reads are not computed for conditional jumps.
  dense     Blocks follow each other without gaps, and a jump to the block that follows in memory is not taken.
  near      The CPU fields that generated code uses most are reached with short offsets.
  tags      A shorter address check: one constant less.
  bail      Only the first access of a group is checked; if that fails, the instruction starts again without groups.
  invert    Loops need one jump less for each round.
  peep      R8 to R15 are loaded directly to where they are needed; shifts do not mask their count twice.
  gap       Behind each page of the guest's memory are 4 KB that cannot be accessed: the host CPU finds accesses over the
            end of a page.
  flat      One table with an entry for each page of an address space takes the place of the TLB in generated code: an
            address check has 7 instructions in place of 10, and reads 2 values in place of 4.
  base      The address of this table stays in a register: 5 or 6 instructions, and one value.
  bigtlb    The TLB behind it can be four times as large, because its size does not slow down generated code any more.
  protect   Closes a gap of QEMU itself: code that one virtual CPU changed just while another one translated it could stay
            in its old form (rare crashes of the guest's kernel).
  store2    Finds more of the saved code: thousands of functions begin with the same bytes, which were not told apart.
  ccguess   A block that begins with the flags of the block before it is made for the kind of flags that is there, instead of
            asking a function each time.
  signedcc  DEC, INC and ADD with a jump for signed numbers (the usual end of a loop) need one comparison and no function.
  nonop     No empty instructions in front of the jumps between blocks.
  envcmp    The check for interrupts in loops and jumps that depend on R8 to R15 are one instruction shorter.
  atomic    LOCK instructions and XCHG run directly on the host CPU, without a function call; a page fault in one of the rare
            ones no longer loses the guest's flags.
  wake      A virtual CPU that has nothing to do looks for work for a moment before its thread sleeps, so programs that
            wait for each other (a browser and its processes) go on sooner.
  diet      Smaller tables, and no end of the program when there is no memory for a larger one.
  ident     Linux does not need its protection against guessed jumps, which made each switch between programs slower.
  rcl       A rare error of QEMU itself: RCL and RCR behind a shift took more than one bit as the carry.
  direct    Simple instructions (19 of 20 blocks consist only of them) are translated straight to instructions of the host,
            five times as fast as by TCG and to fewer instructions.
  times     Three lines per minute in the log: how busy the virtual CPUs and the main thread are, with what, and who had
            the lock of all devices.
  mwait     CPUs of the guest without work wait with MWAIT: another CPU wakes them by a write to memory, without an
            interrupt.  Programs that talk to each other wait a third to a half less for an answer.
  lock      A thread that needs the lock of all devices looks for it for a moment before it sleeps: to wake it took longer
            than the lock was held.
  nong      When Linux switches between programs, only the few pages of the kernel that belong to one program are forgotten,
            not all of the kernel's: a third fewer page table lookups on a desktop.
  keep      When Linux asks to forget the addresses of a program, they are compared with its page tables instead, and
            only those that have changed are forgotten.  Sixteen programs are remembered instead of eight.
  slim      Less memory for the engine's tables: the parts that are not in use are given back.
  memory    Two more lines per minute in the log: what the engine needs memory for.
  short     A single access to memory needs three instructions for its check in place of four: the host adds the distance.
  kpage     When Linux forgets one page of its own, only the tables that have it are looked at.
  names     Three more lines per minute in the log: which programs use the virtual CPUs, and what the longest single pieces
            of work of the main thread and of the thread of the graphics card were.
  waits     When the app starts a frozen desktop again, the log first says what the programs wait for: their system calls,
            and for Windows programs the functions of all their threads.
  writers   When a page with new code is protected, only the tables that allow writes to it are searched, not those of all
            sixteen programs.
  sweep     A thread makes space for translated code before it is needed.  Up to now all virtual CPUs stopped for this and
            forgot where all other blocks were.  Also a rare error of QEMU itself: a jump to a block that was gone.
  flags     Leaves out compiler flags that only slow the helpers down.

Usage: apply.py <folder of the QEMU source> [step ...]     (default: all steps that are present)"""
import builtins, os, runpy, sys

here = os.path.dirname(os.path.abspath(__file__))
root = sys.argv[1].rstrip("/\\")
steps = sys.argv[2:] or [s for s in ("pcid", "jc", "layout", "compact", "tune1", "thunks", "strings", "simd", "pin", "group", "x87", "jc2", "lazy", "ahead", "fixes", "sha", "ras", "xlink", "fold", "loop", "tlbfast", "tbindex", "tiny", "evict", "store", "fpflags", "pause", "tsc", "hpet", "kern", "stack", "lean", "dense", "near", "tags", "bail", "invert", "peep", "gap", "flat", "base", "bigtlb", "protect", "store2", "ccguess", "signedcc", "nonop", "envcmp", "atomic", "wake", "diet", "ident", "rcl", "direct", "times", "mwait", "lock", "nong", "keep", "slim", "memory", "short", "kpage", "names", "waits", "writers", "sweep", "flags") if os.path.exists(os.path.join(here, s + ".py"))]
if not open(os.path.join(root, "VERSION")).read().strip().startswith("10.0."):
    sys.exit("these patches are only for QEMU 10.0")

real_open = builtins.open
def text_open(f, mode="r", *a, **k):
    if "b" not in mode:                      # same bytes on Windows as on Linux
        k.setdefault("encoding", "utf-8")
        if "w" in mode:
            k.setdefault("newline", "\n")
    return real_open(f, mode, *a, **k)
builtins.open = text_open

for s in steps:
    sys.argv = [s + ".py", root]
    try:
        runpy.run_path(os.path.join(here, s + ".py"), run_name="__main__")
    except AssertionError as e:
        sys.exit("PATCH FAILED in step %s: %s" % (s, e))
    print("step %-8s applied" % s)
