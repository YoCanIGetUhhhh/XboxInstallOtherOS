#!/usr/bin/env python3
"""Compiler flags: QEMU clears registers and stack variables as protection against hostile guests; that costs speed in every helper call."""
import sys
T=sys.argv[1]
p=T+"/meson.build"; s=open(p).read()
for a in ("    '-ftrivial-auto-var-init=zero',\n","    hardening_flags += '-fzero-call-used-regs=used-gpr'\n"):
    assert s.count(a)==1,a
    s=s.replace(a,"" if "trivial" in a else "    # (not used here)\n")
open(p,"w").write(s)
