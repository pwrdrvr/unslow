---
name: loc-accounting
description: Count and group Unslow SLOC with loccount, split embedded Rust tests from product code, and compare product size with local Rayon and Tokio checkouts. Use for LOC snapshots, test ratios and code size comparisons.
---

# Unslow LOC accounting

Run from the Unslow root. The script uses `uv` for pinned Rust parser dependencies and looks for Eric S. Raymond's `loccount` on PATH, in `~/.local/bin`, then in `.build/loc-accounting`. Pass `--loccount PATH` to select another binary. For a local build of the reference version, clone tag `2.29` of https://gitlab.com/esr/loccount into an unused build directory and run `uv run --with pyyaml make loccount` there with Go installed.

```sh
counter=.agents/skills/loc-accounting/scripts/count_loc.py
"$counter"                         # Unslow plus available ~/github/{rayon,tokio}
"$counter" --unslow-only
"$counter" --repo unslow=. --repo rayon=~/github/rayon --repo tokio=~/github/tokio --json
```

Report the local commits, dirty flags and scanner version. Counts use current contents of Git-tracked files. A dirty tree can include edits, and untracked files never enter the count. Leave the checkouts on their current revisions. Check stderr for absent peers. Inspect JSON `warnings`, `skipped` and `excluded` before drawing conclusions, especially for missing product sources. JSON includes each file's raw bucket, SLOC and test adjustment, plus language, crate and top-level module subtotals.

Lead comparisons with adjusted product SLOC, the signed difference and Unslow as a percentage of each peer. Include raw product, embedded tests and adjusted tests to explain the change. Size alone cannot establish feature parity or coverage. Unslow can forward APIs to Tokio, and dependencies contribute no lines to the consuming crate.

## Scope

- Product covers Rust under each library's `src/` and its `build.rs` across features. Compare Unslow against `rayon` plus `rayon-core`, and `tokio` plus `tokio-macros`, `tokio-stream` and `tokio-util`. Show crate subtotals when useful. `tokio-test` is separate test support.
- Tests include dedicated test files, compile-fail, fuzz, stress and integration suites, and tests of tooling. Use `rust_test_sloc` for the Rust-only subset. Keep Unslow compatibility work, experiments and regression benchmarks, Rayon's demo, examples, tooling, documentation, evidence and configuration outside product. Repository totals can be dominated by data files.
- One `loccount -k -i --no-duplicates` scan per repository supplies the raw rows. Shared files count once across crates. Exclude lockfiles, generated notices, symlinks, gitlinks and missing paths. An argument overflow uses a temporary tracked-file tree.
- The Rust parser follows test-only module declarations and identifies test attributes and gates that require testing or fuzzing. It retains mixed-use predicates and the public `test-util` feature. The runner masks test items in temporary copies and remeasures the surviving files without further deduplication. The adjusted totals already move this difference from product to tests. This is a source estimate. It handles common Tokio cfg wrappers but does not expand arbitrary macros, compile feature combinations or extract doctests from comments.
