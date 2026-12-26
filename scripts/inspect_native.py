#!/usr/bin/env python3
"""Summarize linked GNU/LLVM objdump -d --demangle --no-show-raw-insn output.

Each row covers one named function, including slow paths and cleanup. Counts
are static sites. lock, mem_xchg (implicit only), lse and exclusive count
instructions. Each exclusive load or store counts separately. Ordinary
acquire/release accesses are not exclusive.

outlined_atomics and clock_calls count direct named branches (including
tail jumps). *_other_refs count other named references (e.g. address loads
or indirect call annotations). These counts cannot reveal how many operations
execute or which inline atomics manipulate Arc reference counts.
Unresolved indirect targets and inlined functions may have no visible name.
"""
import csv
import re
import sys

LABEL = re.compile(r"^\s*[0-9a-fA-F]+ <(.+)>:\s*$")
OP = re.compile(r"^\s*[0-9a-fA-F]+:\s+(\S+)(.*)")
METHOD = re.compile(
    r"(<)?unslow::scheduler::(Lane|Core|Queue|Balancer)(?(1)>)::([a-z_][a-z_0-9]*)(?:::<.+>)?"
)
RUN = re.compile(r"<unslow::task::Task<.+> as unslow::task::Runnable>::run")
LSE = re.compile(
    r"(?:cas|swp|ld(?:add|clr|eor|set|[su]m(?:ax|in)))a?l?[bh]?"
    r"|st(?:add|clr|eor|set|[su]m(?:ax|in))l?[bh]?|caspa?l?"
)
EXCLUSIVE = re.compile(r"(?:lda?x|stl?x)(?:r[bh]?|p)")
OUTLINED = re.compile(
    r"_{2,3}aarch64_(?:cas16|(?:cas|swp|ldadd|ldclr|ldeor|ldset)[1248])"
    r"_(?:relax|acq|rel|acq_rel|sync)"
)
CLOCK = re.compile(r"(?:std::time::Instant|<std::time::Instant>)::now")
DIRECT = re.compile(r"(?:0x)?[0-9a-fA-F]+\s+<")
COUNTERS = ("instructions", "lock", "mem_xchg", "lse", "exclusive", "outlined_atomics",
            "div", "clock_calls", "outlined_other_refs", "clock_other_refs")


def normalize(symbol):
    # LLVM may leave legacy Rust escapes in a partially demangled Mach-O name.
    if "$LT$" in symbol:
        symbol = (symbol.lstrip("_").replace("..", "::").replace("$GT$", ">")
                  .replace("$LT$", "<").replace("$u20$", " "))
    symbol = re.sub(r"\b(unslow|std)\[[0-9a-f]+\]", r"\1", symbol)
    symbol = re.sub(r"\.llvm\.\d+$", "", symbol)
    return re.sub(r"::h[0-9a-f]{16}$", "", symbol)


def name(symbol):
    symbol = normalize(symbol)
    if RUN.fullmatch(symbol):
        return "Runnable::run"
    if found := METHOD.fullmatch(symbol):
        return f"{found[2]}::{found[3]}"
    return None


def reference(row, op, args):
    if "<" not in args:
        return
    direct = op in ("bl", "b", "call", "callq", "jmp", "jmpq") and DIRECT.match(args)
    # An annotation on an indirect call or address load isn't a resolved branch.
    symbol = args.split("<", 1)[1].rsplit(">", 1)[0]
    symbol = normalize(re.sub(r"@plt$", "", symbol))
    if OUTLINED.fullmatch(symbol):
        row["outlined_atomics" if direct else "outlined_other_refs"] += 1
    elif CLOCK.fullmatch(symbol):
        row["clock_calls" if direct else "clock_other_refs"] += 1


def read(stream):
    current = None
    pending_lock = False
    for line in stream:
        if label := LABEL.match(line):
            if current:
                yield current
            symbol = label[1]
            method = name(symbol)
            current = None
            pending_lock = False
            if method:
                current = dict(method=method, **dict.fromkeys(COUNTERS, 0), symbol=symbol)
            continue
        if not current or not (insn := OP.match(line)):
            continue
        op, args = insn[1].lower(), insn[2].strip()
        if op != "dc" and re.fullmatch(r"[0-9a-f]{2}|[0-9a-f]{8}", op):
            raise ValueError("pass --no-show-raw-insn to objdump")
        # Some LLVM dumps put the x86 lock prefix on a line of its own.
        if op == "lock" and not args:
            pending_lock = True
            continue
        current["instructions"] += 1
        operands = re.split(r"[#;]", args, maxsplit=1)[0]
        explicit_lock = op == "lock" or (op in ("xacquire", "xrelease") and re.match(r"lock\b", args))
        if pending_lock or explicit_lock:
            current["lock"] += 1
        elif re.fullmatch(r"xchg[bwlq]?", op) and ("(" in operands or "[" in operands):
            current["mem_xchg"] += 1
        pending_lock = False
        current["lse"] += bool(LSE.fullmatch(op))
        current["exclusive"] += bool(EXCLUSIVE.fullmatch(op))
        current["div"] += bool(re.fullmatch(r"(?:i?div[bwlq]?|[us]div)", op))
        reference(current, op, args)
    if current:
        yield current


def main():
    rows = list(read(sys.stdin))
    if not rows:
        raise ValueError("no named Unslow scheduler or task functions found; pass --demangle")
    writer = csv.DictWriter(sys.stdout, fieldnames=rows[0].keys(), lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)


if __name__ == "__main__":
    main()
