"""Check rustc AT&T and linked objdump classification on equivalent fragments."""
from contextlib import redirect_stdout
import csv
from io import StringIO
from types import SimpleNamespace
import unittest

import inspect_linux
import inspect_native


# Rust v0 names from evidence/initial/linux-assembly.csv. Instructions are synthetic.
PUSH = "_RNvMs1_NtCs3ezNVPCntJj_6unslow9schedulerNtB5_4Lane4push"
DROP_GLUE = ("_RINvNtCs4NRVxsYgnAr_4core3ptr9drop_glueNCNvMs2_"
             "NtCs3ezNVPCntJj_6unslow9schedulerNtBJ_4Core3new0EBL_")
RUN = ("_RNvXsa_NtCs2I5E2UWEzzn_6unslow4taskINtB5_4TaskNCNCNCNvNtCshFKB10Rmksa_"
       "7compare5local5chain000ENtB5_8Runnable3runBS_")


def assembly(text):
    source = SimpleNamespace(name="example.s", read_text=lambda: text)
    with redirect_stdout(StringIO()) as output:
        inspect_linux.assembly(SimpleNamespace(files=[source]))
    return list(csv.DictReader(output.getvalue().splitlines()))


class TestAssembly(unittest.TestCase):
    def test_nested_method_name_in_closure_drop_glue(self):
        rows = assembly(f"{DROP_GLUE}:\n  lock incq (%rbx)\n.Lfunc_end0:\n"
                        f"{PUSH}:\n  retq\n.Lfunc_end1:\n")
        self.assertEqual([row["method"] for row in rows], ["Lane::push"])

    def test_shared_instruction_categories(self):
        ops = ["lock cmpxchgl %ecx,56(%rdi)", "xchgl %eax,(%rbx)", "xchg %ax,%ax",
               "divq %rdi", "idivl %ecx", "callq *%rax", "jmpq *%rbx"]
        push, run = assembly(f"{PUSH}:\n" + "\n".join(ops) + "\n.Lfunc_end1:\n"
                             f"{RUN}:\n  lock decq (%rax)\n.Lfunc_end2:\n")
        self.assertEqual((push["method"], run["method"]), ("Lane::push", "Runnable::run"))
        self.assertEqual((push["calls"], run["calls"]), ("1", "0"))
        lines = ["100 <<unslow::scheduler::Lane>::push>:"]
        lines.extend(f"{256 + i:x}: {op}" for i, op in enumerate(ops))
        linked, = inspect_native.read(lines)
        for field, count in (("lock", 1), ("mem_xchg", 1), ("div", 2)):
            with self.subTest(field=field):
                self.assertEqual(int(push[field]), count)
                self.assertEqual(linked[field], count)

    def test_unrelated_input_rejected(self):
        with self.assertRaises(ValueError):
            assembly("_example:\n  retq\n.Lfunc_end0:\n")


if __name__ == "__main__":
    unittest.main()
