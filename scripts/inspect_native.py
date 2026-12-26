#!/usr/bin/env python3
"""Count static instruction sites in linked, demangled GNU/LLVM objdump output.

Pass -d --demangle --no-show-raw-insn to objdump. Pipe its output here.
Each row describes one named function, including exception and slow paths.
An absent function may have been inlined. These are not execution counts.
"""
import csv
import re
import sys

LABEL = re.compile(r"^([0-9a-fA-F]+) <(.+)>:$")
OP = re.compile(r"^\s*[0-9a-fA-F]+:\s+(\S+)(.*)")
METHOD = re.compile(r"^<?unslow::scheduler::(Lane|Core|Queue|Balancer)>?::([a-z_]+)(?:::h[0-9a-f]+)?$")
ATOMIC = re.compile(r"^(cas|swp|ldadd|stadd|ldset|stset|ldclr|stclr|ldeor|steor|ldumax|ldumin)[albph]*$")
EXCLUSIVE = re.compile(r"^(ldax?r|ldxr|stlx?r|stxr)[bh]?$")


def name(symbol):
    symbol = symbol.replace("..", "::").replace("$GT$", ">")
    if "unslow::task::Runnable>::run" in symbol:
        return "Runnable::run"
    found = METHOD.search(symbol)
    if found:
        return "::".join(found.groups())
    return None


def read(stream):
    current = None
    for line in stream:
        label = LABEL.match(line)
        if label:
            if current:
                yield current
            symbol = label.group(2)
            method = name(symbol)
            current = None
            if method:
                current = dict(method=method, instructions=0, lock=0, mem_xchg=0,
                               lse=0, exclusive=0, outlined_atomics=0, div=0,
                               clock_calls=0, symbol=symbol)
            continue
        if current and (insn := OP.match(line)):
            op, args = insn.groups()
            current["instructions"] += 1
            current["lock"] += op == "lock"
            current["mem_xchg"] += int(op.startswith("xchg") and "(" in args)
            current["lse"] += bool(ATOMIC.match(op))
            current["exclusive"] += bool(EXCLUSIVE.match(op))
            current["div"] += bool(re.fullmatch("[ius]?div[lq]?", op))
            if op in ("bl", "b", "call", "callq", "jmp", "jmpq"):
                current["outlined_atomics"] += "__aarch64_" in args
                current["clock_calls"] += "Instant" in args and "now" in args
    if current:
        yield current


def main():
    rows = list(read(sys.stdin))
    if not rows:
        raise ValueError("no named Unslow scheduler or task functions found")
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
