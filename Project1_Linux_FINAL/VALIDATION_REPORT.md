# Local validation report

## Result

Nineteen automated tests passed. They cover:

1. matrix sizes and uniqueness: E1=12, E2=48, E3=28, and E4=36;
2. union of P2/P4/P5 criteria without duplication;
3. reuse of unaffected legacy configurations;
4. complete rejection of affected legacy configurations;
5. priority and partial resumption of a compatible `fix` session;
6. preservation of unaffected E4 configurations when the archive changes;
7. preservation of earlier checkpoints when the final line is truncated;
8. export without `samples.json` or `samples.jsonl`;
9. CPU measurement of a terminated process through `wait4`;
10. explicit absence of `io.stat`, without conversion to zero;
11. I/O fallback using the `/proc/<pid>/io` high-water value;
12. non-interactive systemd cleanup with `--no-block`;
13. recognition of a compatible v2 session;
14. canonical manifest acceptance of blank lines and comments;
15. benchmark-residue recognition by name and label;
16. autonomous residue removal without deleting unrelated containers;
17. readable English configuration output in the terminal.

The following also passed: compilation of all Python modules, `bash -n` for all
shell scripts, canonical Dockerfile/worker hashes, and generation of all four
matrices through `--show-matrix`.

## Trial using the supplied data

A migration-only trial used the four original CSV files and the supplied `fix`
session, which contained 714 checkpoints. The result was:

| Experiment | Reused original | Reused fix | Still pending |
|---|---:|---:|---:|
| E1 | 90 | 90 | 180 |
| E2 | 600 | 360 | 960 |
| E3 | 0 | 240 | 720 |

These figures describe only the `fix` snapshot received for the audit. If the
local campaign progressed afterward, the program reads the newer `raw.jsonl`
and reports fewer pending measurements.

For E4, 13 legacy configurations contain at least one single-sample window.
Applying the per-configuration union of P2/P5 leaves 7 unaffected configurations
that provide 210 reusable legacy rows; 41 configurations require 1,230 corrected
measurements. A difference between the old hash and the rebuilt archive is
documented but does not force repetition of unaffected configurations.

## Validation limitation

The validation environment does not provide Docker, Podman, or a suitable
systemd session for real container execution. Integration with both engines
must therefore be confirmed on the target Linux host. The cgroup core derives
directly from the `fix` implementation that completed the Docker block before
the original failure. Specific tests cover both original causes: repeated
`sudo` prompts during cleanup and missing `io.stat` under rootless Podman.


## v2.2 optimization validation

The v2.2 test suite additionally verifies that E2 contains no N=1 configuration,
E3 contains exactly one execution mode at N=1 and both modes at N=2/4/8, E4 does
not measure `tiny`, and records from retired configurations remain durable while
being excluded from active analysis.

## v2.3 host-interference instrumentation validation

Protocol v2.3 extends the resource window without changing the measured elapsed-time definition. Unit coverage now verifies host CPU-seconds and kernel pressure counter deltas, diagnostic process delta ordering, and non-destructive recognition of the known matrix reductions when resuming older v2 output.

`verify-package.sh` passes with 22 tests. The package also compiles all Python modules, validates every shell script with `bash -n`, checks the canonical source manifest, and renders E1–E4 matrices without invoking Docker/Podman measurements.

The host residual fields are intentionally labelled as covariates. They are not used to modify elapsed time and are not claimed to be exact unrelated-process attribution.
