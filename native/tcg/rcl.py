#!/usr/bin/env python3
"""A bug of QEMU 10.0.0: RCL and RCR behind a 32 bit SHL took more than one bit as the carry when SHL moved more than
one bit out (its last value is a 64 bit shift, so there is something above bit 31)."""
import sys
p = sys.argv[1] + '/target/i386/tcg/emit.c.inc'
s = open(p).read()
old = "            tcg_gen_shri_tl(decode->cc_dst, cpu_cc_src, (8 << size) - 1);\n            got_cf = true;"
new = "            tcg_gen_extract_tl(decode->cc_dst, cpu_cc_src, (8 << size) - 1, 1);\n            got_cf = true;"
assert s.count(old) == 1
open(p, 'w').write(s.replace(old, new))
print('rcl: the carry of SHL is one bit')
