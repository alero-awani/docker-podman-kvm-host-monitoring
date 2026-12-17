# Release notes — v2.3

Protocol identifier: `cmbench-linux-e0-e4-2.3`.

## Host/container/runtime resource decomposition

Each new measured repetition now records an explicit host-side accounting view in addition to the existing container cgroup and runtime measurements.

New or expanded fields include:

- aggregate host CPU consumption in CPU-seconds (`host_cpu_s`), derived from `/proc/stat`;
- container-scope CPU-seconds from retained cgroup v2 slices;
- CLI CPU-seconds from `wait4` and Docker daemon CPU-seconds when applicable;
- accounted CPU and signed/clamped host-unattributed CPU residuals;
- `host_unattributed_cpu_ratio`, intended as an interference/covariate indicator rather than exact background-process CPU;
- host context switches, interrupts, soft interrupts, page faults and major page faults;
- disk operation counts and disk busy time when exposed by the kernel/psutil;
- host-minus-container disk read/write residuals, explicitly labelled as non-container host I/O rather than exact unrelated-process I/O;
- CLI block-I/O counters, page faults and voluntary/involuntary context switches from `wait4`;
- endpoint diagnostic top-process deltas (CPU and process I/O) for processes present at both endpoints;
- additional baseline rates for context switches, page faults, major faults and disk busy time.

No elapsed-time observation is mathematically "corrected" for host noise. Host activity is retained as a covariate for stratification and sensitivity analysis.

## Backward-compatible matrix transitions

Known non-destructive matrix reductions are now explicitly accepted during resumption:

- E2: 64 -> 48 configurations;
- E3: 32 -> 28 configurations;
- E4: 48 -> 36 configurations.

Existing `raw.jsonl` rows are never deleted. Retired configurations remain available in `raw.jsonl`/`raw.csv`, while the active matrix drives completion, `analysis_ready.csv`, and `summary.csv`. A recognized transition is recorded in `metadata.json` under `matrix_transition_events`.

For a campaign that is currently executing under v2.1/v2.2, the safest procedure remains to let the current process finish before replacing scripts. After replacement, use the same machine/group identifiers and resume normally.

## Validation

The local unit suite contains 22 tests, including host-counter deltas, diagnostic process deltas, retained-record behavior, and a non-destructive v2.2 -> v2.3 matrix transition contract. `verify-package.sh` runs syntax checks, Python compilation, canonical SHA-256 verification, all tests, and matrix rendering.
