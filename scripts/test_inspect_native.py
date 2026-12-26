"""Offline objdump parser checks. The instruction fragments are static fixtures."""
from io import StringIO
import unittest

from inspect_native import name, read


APPLE_RUN = ("_$LT$unslow..task..Task$LT$F$GT$$u20$as$u20$unslow..task..Runnable$GT$"
             "::run::h4c368884331f9e35")
GNU_RUN = ("<unslow::task::Task<compare::local::chain::{closure#0}::{closure#0}>"
           " as unslow::task::Runnable>::run")
LANE = "<unslow::scheduler::Lane>::push"


def parse(*instructions):
    lines = [f"00000100 <{LANE}>:"]
    lines.extend(f"  {256 + 4 * i:x}:  {op}" for i, op in enumerate(instructions))
    row, = read(lines)
    return row


class TestNames(unittest.TestCase):
    def test_apple_and_gnu(self):
        for symbol in (APPLE_RUN, GNU_RUN, GNU_RUN.replace("unslow", "unslow[1abc]")):
            with self.subTest(symbol=symbol):
                self.assertEqual(name(symbol), "Runnable::run")
        self.assertEqual(name("unslow::scheduler::Lane::push::h975fb19dc2eff41b"), "Lane::push")
        self.assertEqual(name("<unslow::scheduler::Balancer>::send"), "Balancer::send")
        self.assertEqual(name("<unslow::scheduler::Core>::submit::<compare::F>"), "Core::submit")

    def test_do_not_attribute_nested_or_unrelated_symbols(self):
        for symbol in (f"core::ptr::drop_glue<{GNU_RUN}>", GNU_RUN + "::{closure#0}",
                       GNU_RUN + "_other", LANE + "+0x14", "mycrate::" + LANE,
                       "core::ptr::drop_glue<unslow::scheduler::Core::new::{closure#0}>",
                       "__aarch64_ldadd8_relax"):
            with self.subTest(symbol=symbol):
                self.assertIsNone(name(symbol))

    def test_boundaries_and_distinct_monomorphizations(self):
        rows = list(read(StringIO(f"""00000100 <{APPLE_RUN}>:
100:  casalb w8, w10, [x9]
104:  b.ne 0x100 <{APPLE_RUN}+0xc0>
00000108 <ignored>:
108:  ldadd x8, x8, [x19]
0000010c <{GNU_RUN}>:
10c:  ret""")))
        self.assertEqual([r["symbol"] for r in rows], [APPLE_RUN, GNU_RUN])
        self.assertEqual([r["instructions"] for r in rows], [2, 1])
        self.assertEqual([r["lse"] for r in rows], [1, 0])


class TestInstructions(unittest.TestCase):
    def test_arm_lse_and_store_aliases(self):
        for op in ("casalb", "caspal", "swplh", "ldadd", "ldaddl", "ldsetalb",
                   "ldclra", "ldeoral", "ldsmaxal", "lduminh", "staddl", "stclrlb",
                   "stset", "steorh", "stsminl", "stumax"):
            with self.subTest(op=op):
                self.assertEqual(parse(op)["lse"], 1)
        for op in ("casual", "ldaddr", "staddal", "casph", "swppp"):
            with self.subTest(op=op):
                self.assertEqual(parse(op)["lse"], 0)

    def test_arm_exclusives_are_individual_instructions(self):
        row = parse("ldaxrb", "stlxrb", "ldxr", "stxr", "ldaxp", "stlxp", "ldxp", "stxp")
        self.assertEqual(row["exclusive"], 8)
        row = parse("ldar", "ldarb", "stlr", "stlrh", "ldapur", "ldapr", "dmb ish", "clrex")
        self.assertEqual((row["exclusive"], row["lse"]), (0, 0))

    def test_x86_explicit_and_implicit_locks(self):
        row = parse("lock cmpxchg %ecx,0x38(%rdi)", "xchgl %eax,(%rbx)",
                    "xchg DWORD PTR [rbx],eax", "xchg %ax,%ax # padding (nop)",
                    "lock xchg %eax,(%rbx)", "lock", "decq (%rax)")
        self.assertEqual((row["instructions"], row["lock"], row["mem_xchg"]), (6, 3, 2))

    def test_integer_division(self):
        row = parse("divq", "idivl", "div", "sdiv", "udiv", "divsd", "fdiv")
        self.assertEqual(row["div"], 5)

    def test_reject_raw_disassembly(self):
        for op in ("f0 48 ff 08 lock decq (%rax)", "c3 retq", "d65f03c0 ret"):
            with self.subTest(op=op), self.assertRaisesRegex(ValueError, "no-show-raw-insn"):
                parse(op)


class TestReferences(unittest.TestCase):
    def test_named_branches_and_other_references(self):
        row = parse("bl 104 <__aarch64_cas1_acq_rel>",
                    "b 0x200 <___aarch64_swp4_rel@plt>",
                    "bl 134 <__aarch64_cas16_sync>",
                    "adrp x0, 110 <__aarch64_ldadd8_relax>",
                    "blr x9 // 114 <__aarch64_ldeor2_acq>",
                    "bl 120 <__aarch64_have_lse_atomics>",
                    "bl 124 <__aarch64_ldadd8_relax+0x8>",
                    "bl 128 <__aarch64_ldset16_relax>")
        self.assertEqual((row["outlined_atomics"], row["outlined_other_refs"]), (3, 2))
        self.assertEqual((row["lse"], row["exclusive"]), (0, 0))

    def test_clock_target_must_be_resolved(self):
        row = parse("bl 0x10004f9a0 <std::time::Instant::now::ha8e55b6bbe00a092>",
                    "jmpq 200 <<std::time::Instant>::now>",
                    "call *0x30(%rip) # 204 <std::time::Instant::now>",
                    "mov 0x48(%rip),%rax # 210 <std::time::Instant::now>",
                    "callq *%rax", "b 0x214 <unrelated::Instant::now_or_never>")
        self.assertEqual((row["clock_calls"], row["clock_other_refs"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
