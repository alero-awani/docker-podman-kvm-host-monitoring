# Corrected data methodology

## Experimental unit

The experimental unit is one repetition of a configuration defined by
experiment, engine, operation, container count, execution mode, workload, and,
for E4, image variant. Each configuration requires 30 valid observations. The
warm-up is excluded from statistics.

## Reuse without concealing protocol changes

`analysis_ready.csv` may contain three provenance types:

- `legacy_original`: an original configuration accepted for reuse;
- `fix_campaign`: a corrected repetition from the earlier `fix.sh` campaign;
- `new_v2`: a repetition produced by this package.

The `source_kind`, `source_protocol`, `origin_id`, `artifact_sha256`, and
`repair_reasons` fields make provenance explicit. The old aggregate Docker stack
CPU is retained as `legacy_engine_stack_cpu_s`; it is neither converted nor
added to the new primary metric.

## Management metrics

- `cli_wait4_cpu_s`: CPU used by the completed CLI process and descendants
  collected by the kernel;
- `dockerd_cpu_s`: difference between counters of visible `dockerd` processes;
- `management_cpu_primary_s`: `dockerd_cpu_s` for Docker and `cli_wait4_cpu_s`
  for Podman;
- `legacy_engine_stack_cpu_s`: the historical metric with a different scope,
  retained separately.

These metrics do not automatically represent all runtime CPU. Independent or
detached processes may fall outside their scope.

## Container CPU, I/O, and memory

Each container is assigned to a persistent systemd slice containing an idle
`sleep infinity` keeper process. The slice remains readable after the container
stops. Keeper consumption is checked; any CPU increment invalidates the attempt.

I/O uses `io.stat` first. If that file does not exist, as may occur with rootless
Podman, the largest observed `/proc/<pid>/io` counter is used. The
`container_scope_io_basis` field identifies the source. A missing observation
produces a missing value, never an artificial zero.

For `start`, the following values are stored:

- `memory_post_start_sum_mib`: reading immediately after the command;
- `memory_plateau_sum_mib`: reading after the operational plateau.

For `stop`, `memory_before_stop_sum_mib` is used. In E3/start, failure to reach
the plateau invalidates the repetition. The plateau is approximately two
seconds with per-container variation no greater than `max(1 MiB, 2%)` and a
96 MiB floor for the active workload. This is an operational criterion, not an
application-readiness signal.

## Background load

The student's computer is not assumed to be idle. One baseline is recorded
before preparation and another immediately before the operation. CPU, memory,
load average, swap, disk, network, process count, and the busiest processes are
covariates. Background load does not automatically invalidate a repetition.

The short operation window uses a nominal 20 ms interval and always records both
endpoints, even when the command finishes before the first interval.

## Host/container/runtime decomposition (v2.3)

New repetitions retain the observed elapsed time unchanged and decompose resource
activity separately. Aggregate host CPU is derived from `/proc/stat` as CPU-seconds.
Container CPU comes from the retained cgroup v2 slices. CLI CPU is collected with
`wait4`; visible `dockerd` CPU is measured independently for Docker. These are combined
into `accounted_cpu_s`.

`host_unattributed_cpu_s_signed` is host CPU minus the directly accounted scopes. The
clamped non-negative value is exported as `host_unattributed_cpu_s`, and division by
host CPU yields `host_unattributed_cpu_ratio`. **This residual is not interpreted as an
exact measurement of unrelated applications.** It may contain kernel work caused by the
benchmark, runtime work outside the explicitly measured processes, short-window endpoint
mismatch, and genuinely unrelated host activity. It is therefore a covariate and a basis
for sensitivity analysis, not a correction factor.

The same principle applies to `host_noncontainer_disk_read_bytes` and
`host_noncontainer_disk_write_bytes`: they subtract container-scope cgroup I/O from host
disk counters, but the remainder can include runtime/filesystem/kernel activity as well
as unrelated programs.

The operation window additionally records host context switches, interrupts, soft
interrupts, page faults, major page faults, disk operation counts, and disk busy time
when available. CLI `wait4` records block-I/O events, page faults, and voluntary and
involuntary context switches. `operation_top_processes` is a diagnostic endpoint delta
for the busiest processes that exist at both endpoints; it is deliberately not treated as
complete process attribution because short-lived processes can appear and disappear
inside the window.

Baseline measurements now also report host CPU-seconds and rates for context switches,
page faults, major faults, and disk busy time. These fields enable analyses that retain all
valid observations while controlling or stratifying for host interference, plus a
low-interference sensitivity analysis if desired.

**Never derive a corrected elapsed time by subtracting or scaling with the interference
metrics.** Scheduler, cache, memory, I/O, and frequency effects are not linearly
separable.

## Statistics

`summary.csv` reports the mean, sample standard deviation, coefficient of
variation, and Student's t 95% confidence interval for each configuration and
metric. Always consult `n_available`: campaign completion does not imply that
every optional metric is available. Missing values are not replaced with zero.

For final inference, preserve provenance as a factor/block or perform
sensitivity analyses by `source_protocol`. Do not combine
`legacy_engine_stack_cpu_s` with `management_cpu_primary_s`.


## Active matrix in protocol v2.3

E1 provides the single-container idle baseline. E2 evaluates scaling at N=2, 4,
and 8 under sequential and concurrent management. E3 changes the workload to
active; at N=1 only the sequential label is retained because there is no
container-level concurrency with one container, while N=2, 4, and 8 retain both
modes. E4 evaluates image structure using the three 200 MiB variants with 1, 5,
and 20 payload layers. The canonical image (`tiny` in the E4 artifact set) is not
re-measured because the equivalent N=1 idle lifecycle baseline is already E1.
