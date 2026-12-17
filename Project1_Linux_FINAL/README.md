# Project 1 — Corrected and resumable Linux E0–E4

Version `cmbench-linux-e0-e4-2.3` for the student Docker and Podman experiments.
This release preserves **30 valid repetitions**, one warm-up for each new
configuration, and a maximum of **8 containers**, while removing conditions that
are experimentally redundant. E1 supplies the N=1 idle baseline; E2 starts at
N=2; E3 uses one N=1 reference and both execution modes for N>=2; E4 reuses the
E1 canonical baseline instead of re-measuring the identical `tiny` condition.

## First execution with no previous data

The package contains the benchmark code, `Dockerfile`, `worker.py`, integrity
manifests, and every E0–E4 script. On Debian 13 or Ubuntu, extract the ZIP and run:

```bash
chmod +x *.sh
GROUP_ID=G1 MACHINE_ID=M01 ./start-from-zero.sh
```

This launcher checks the host and installs missing dependencies when necessary.
It builds `cmbench:1.0`, creates `artifacts/cmbench-native.tar`, creates the
result directories, and runs the complete campaign. If data already exists, the
same command reuses it and resumes only pending work. See `START_HERE.md`.

A genuinely new installation requires Internet access to download system
packages and the `python:3.12-slim` base image. Docker, Podman, the kernel, and
systemd cannot be bundled portably inside the ZIP.

This release incorporates the `fix.sh` corrections:

- terminated CLI CPU captured with `wait4`;
- `dockerd` CPU separated from CLI CPU;
- persistent systemd slices for CPU/I/O readings after `stop`;
- missing `io.stat` recorded as unavailable, with `/proc/<pid>/io` fallback;
- E3/start memory recorded immediately and after an operational plateau;
- at least both endpoints of every resource window are observed;
- `sudo` authenticated once and non-interactive during cleanup;
- `fsync` checkpoints, atomic CSVs, and automatic resumption;
- no `samples.json` or `samples.jsonl` generation;
- all runtime messages and configuration descriptions in English;
- automatic removal only of residual benchmark containers recognized by name
  (`cmfix-*`, `cmv2-*`) or ownership labels;
- automatic retry of technically invalid attempts up to the safety limit;
- explicit host/container/runtime CPU decomposition in CPU-seconds;
- host residual CPU and non-container disk-I/O covariates without artificial time correction;
- host context switches, interrupts, page faults, disk operation counts/busy time, and CLI `wait4` pressure counters;
- endpoint top-process diagnostics to help identify concurrent host activity.

Containers unrelated to the benchmark are never removed. An unrecoverable
external condition, such as insufficient disk space, daemon failure, or a
personal container using the benchmark image, produces a short error without a
traceback, preserves checkpoints, and allows resumption with the same command.

## Installing over an existing project

1. **Do not delete** `data/`, `artifacts/`, or `data/fix/`.
2. Extract this package directly into the old project root containing those
   directories. Use `unzip -o` to replace files with the corrected versions.
3. Confirm the dependencies:

```bash
bash check-environment.sh
```

4. Use the same identifiers as the previous executions:

```bash
GROUP_ID=G1 MACHINE_ID=M01 bash fix.sh
```

`fix.sh` invokes E0, E1, E2, E3, and E4. It does **not automatically repeat
everything**: it imports acceptable original rows, imports valid rows from a
compatible `data/fix/<session>/` campaign, and executes only what is missing.

If this package is stored separately, specify the old project root:

```bash
PROJECT_ROOT=/home/david/Bureau/projeto1 \
GROUP_ID=G1 MACHINE_ID=M01 \
bash fix.sh
```

## Running experiments separately

```bash
bash project1-e0-linux.sh
bash project1-e1-linux.sh
bash project1-e2-linux.sh
bash project1-e3-linux.sh
bash project1-e4-linux.sh
```

To display only the logical matrix without Docker, Podman, or result writes:

```bash
bash project1-e2-linux.sh --show-matrix
```

To calculate migration and display the plan without running repetitions:

```bash
bash project1-e2-linux.sh --plan-only
```

`--plan-only` performs preflight and may prepare required artifacts. For E4,
this may build the image variants.

## Interruption and resumption

If the terminal closes, the machine restarts, or the process is interrupted,
run **the same command again**. `raw.jsonl` is the durable source. Complete
configurations are skipped and partial configurations continue at the next
attempt.

```bash
GROUP_ID=G1 MACHINE_ID=M01 bash fix.sh
```

Do not use `--new-session` to resume. That option deliberately creates an
independent campaign.

## Result locations

Old data is not edited. New data is stored under:

```text
data/v2/e0/
data/v2/e1/
data/v2/e2/
data/v2/e3/
data/v2/e4/
```

Each E1–E4 directory contains:

- `raw.jsonl`: durable checkpoint for every attempt;
- `raw.csv`: all imported and new rows, including invalid runs and warm-ups;
- `analysis_ready.csv`: at most 30 selected valid rows per configuration;
- `summary.csv`: statistics by configuration and metric, with `n_available`;
- `status.json`: exact progress and the `complete` indicator;
- `migration_report.json`: reused, rejected, and newly executed work;
- `metadata.json`: version, parameters, hashes, and provenance.

At the end of each experiment, `status.json` must contain `complete: true`.

| Experiment | Configurations | Expected valid rows |
|---|---:|---:|
| E1 | 12 | 360 |
| E2 | 48 | 1,440 |
| E3 | 28 | 840 |
| E4 | 36 | 1,080 |

## Optimized experimental matrix

The active v2.3 matrix is intentionally smaller without dropping a scientific
factor of interest:

- **E1:** N=1, single, idle lifecycle baseline.
- **E2:** N=2/4/8, sequential and concurrent, idle; N=1 comes from E1.
- **E3:** N=1 sequential active reference; N=2/4/8 sequential and concurrent active.
- **E4:** `medium_l1`, `medium_l5`, and `medium_l20`; the canonical/`tiny` baseline
  comes from E1 and remains an artifact prerequisite only.

When v2.3 is installed over an older campaign, records from configurations that
are no longer active are **not deleted**. They remain in `raw.jsonl` and `raw.csv`.
`status.json` reports them as `saved_records_outside_active_matrix`;
`analysis_ready.csv` and `summary.csv` use only the active v2.3 matrix.
Recognized matrix reductions from v2.1/v2.2 are recorded non-destructively in
`metadata.json` as `matrix_transition_events`.

## E4 reuse policy

The archive SHA-256 is recorded only as provenance. It does **not prevent** reuse
of an old configuration. For each variant, only configurations affected by
P2/P4/P5 are corrected. Valid unaffected legacy configurations still count
toward the 30 repetitions, even when the archive must be rebuilt for missing
repetitions.

New E4 archives remain in `artifacts/e4/` to support resumption.

## Dependencies and limits

- native Linux with cgroup v2 and systemd;
- Python 3.10 or later and `psutil`;
- rootful Docker available to the user with the `systemd` cgroup driver;
- local rootless or rootful Podman with the `systemd` cgroup manager;
- local Docker context using a Unix socket;
- no remote Docker or Podman connection.

Do not run the entire package with `sudo` when the previous Podman environment
was rootless. The program requests `sudo` only for Docker systemd slices. It
never runs a global `prune`, restarts a daemon, or performs global removal.

## Package verification

```bash
bash verify-package.sh
```

Local tests do not replace real Docker/Podman/systemd integration. They verify
the matrix, P2/P4/P5 policy, E4 migration without a hash reuse gate,
checkpoints, exports, `wait4`, missing `io.stat`, fallback behavior, and
non-interactive cleanup.

See also [MIGRATION_AND_RESUMPTION.md](MIGRATION_AND_RESUMPTION.md),
[DATA_METHODOLOGY.md](DATA_METHODOLOGY.md), and [RELEASE_NOTES_v2.3.md](RELEASE_NOTES_v2.3.md).
