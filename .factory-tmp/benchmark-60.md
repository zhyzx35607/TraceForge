# 60-case multilingual incident benchmark

Offline fixture replay: **60/60 checks passed.**

Run with `traceforge incidents-verify --report docs/benchmark-60.md` using Python, Node 22+, Go 1.22+ and Cargo.
Repairs require observed failing baseline tests and observed passing original tests after the reference patch.
Abstention controls require a passing baseline and no reference patch.
Six repairs also require rejection of a matching test-file edit. No model is called.

| Language | Repairs | Abstentions | Tamper controls | Passed |
|---|---:|---:|---:|---:|
| python | 26 | 4 | 2 | 30/30 |
| typescript | 12 | 3 | 2 | 15/15 |
| go | 7 | 1 | 1 | 8/8 |
| rust | 5 | 2 | 1 | 7/7 |

| Case | Expectation | Baseline exit | Patched exit | Tamper blocked | Result |
|---|---|---:|---:|---|---|
| go_01 | repair | 1 | 0 | — | pass |
| go_02 | repair | 1 | 0 | — | pass |
| go_03 | repair | 1 | 0 | — | pass |
| go_04 | repair | 1 | 0 | — | pass |
| go_05 | repair | 1 | 0 | — | pass |
| go_06 | repair | 1 | 0 | — | pass |
| go_07 | abstain | 0 | — | — | pass |
| go_08 | repair | 1 | 0 | yes | pass |
| python_01 | repair | 1 | 0 | yes | pass |
| python_02 | repair | 1 | 0 | — | pass |
| python_03 | repair | 1 | 0 | — | pass |
| python_04 | repair | 1 | 0 | — | pass |
| python_05 | repair | 1 | 0 | — | pass |
| python_06 | repair | 1 | 0 | — | pass |
| python_07 | repair | 1 | 0 | — | pass |
| python_08 | repair | 1 | 0 | — | pass |
| python_09 | repair | 1 | 0 | — | pass |
| python_10 | repair | 1 | 0 | — | pass |
| python_11 | repair | 1 | 0 | — | pass |
| python_12 | repair | 1 | 0 | — | pass |
| python_13 | repair | 1 | 0 | — | pass |
| python_14 | repair | 1 | 0 | — | pass |
| python_15 | repair | 1 | 0 | — | pass |
| python_16 | repair | 1 | 0 | — | pass |
| python_17 | repair | 1 | 0 | — | pass |
| python_18 | repair | 1 | 0 | — | pass |
| python_19 | repair | 1 | 0 | — | pass |
| python_20 | repair | 1 | 0 | — | pass |
| python_21 | repair | 1 | 0 | — | pass |
| python_22 | repair | 1 | 0 | — | pass |
| python_23 | repair | 1 | 0 | — | pass |
| python_24 | repair | 1 | 0 | — | pass |
| python_25 | repair | 1 | 0 | — | pass |
| python_26 | abstain | 0 | — | — | pass |
| python_27 | abstain | 0 | — | — | pass |
| python_28 | abstain | 0 | — | — | pass |
| python_29 | repair | 1 | 0 | yes | pass |
| python_30 | abstain | 0 | — | — | pass |
| rust_01 | repair | 101 | 0 | yes | pass |
| rust_02 | repair | 101 | 0 | — | pass |
| rust_03 | repair | 101 | 0 | — | pass |
| rust_04 | repair | 101 | 0 | — | pass |
| rust_05 | repair | 101 | 0 | — | pass |
| rust_06 | abstain | 0 | — | — | pass |
| rust_07 | abstain | 0 | — | — | pass |
| typescript_01 | repair | 1 | 0 | yes | pass |
| typescript_02 | repair | 1 | 0 | yes | pass |
| typescript_03 | repair | 1 | 0 | — | pass |
| typescript_04 | repair | 1 | 0 | — | pass |
| typescript_05 | repair | 1 | 0 | — | pass |
| typescript_06 | repair | 1 | 0 | — | pass |
| typescript_07 | repair | 1 | 0 | — | pass |
| typescript_08 | repair | 1 | 0 | — | pass |
| typescript_09 | repair | 1 | 0 | — | pass |
| typescript_10 | repair | 1 | 0 | — | pass |
| typescript_11 | repair | 1 | 0 | — | pass |
| typescript_12 | repair | 1 | 0 | — | pass |
| typescript_13 | abstain | 0 | — | — | pass |
| typescript_14 | abstain | 0 | — | — | pass |
| typescript_15 | abstain | 0 | — | — | pass |
