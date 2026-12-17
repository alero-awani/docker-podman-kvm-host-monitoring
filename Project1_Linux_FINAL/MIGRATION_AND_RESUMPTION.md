# Migration and resumption

## Automatically recognized sources

For each experiment, the program searches for the original CSV at:

```text
data/e1/e1_raw.csv
data/e2/e2_raw.csv
data/e3/e3_raw.csv
data/e4/e4_raw.csv
```

It also searches for corrected campaigns under:

```text
data/fix/**/metadata.json
data/fix/**/raw.jsonl
```

A `fix` campaign is accepted only when machine and group identifiers match. The
archive SHA-256 is retained as provenance but does not block reuse. When several
compatible campaigns exist, one session is selected per configuration: first
the session with the most valid repetitions and, in a tie, the most recent.
Different sessions are never combined blindly.

## Per-configuration decision

1. The complete experiment matrix is calculated.
2. P2/P4/P5 defects are identified per configuration.
3. For an affected E1–E3 configuration, original rows do not count; valid rows
   from a compatible `fix` campaign do count.
4. For an unaffected configuration, valid original rows count when
   `MACHINE_ID` and `GROUP_ID` match. An archive hash difference is only recorded.
5. Invalid rows and warm-ups never count toward the quota of 30.
6. The program executes exactly the number required to reach 30 valid repetitions.

The criteria are:

- P2: every original Podman configuration;
- P4: every original E3/start configuration;
- P5-stop: every original `stop` configuration;
- P5-window: any configuration with at least one valid row whose `sample_count`
  is missing or less than or equal to one.

Overlapping criteria do not duplicate a configuration.

## E4

E4 includes `image_variant` in the configuration key. Selection is performed
configuration by configuration: an `archive_sha256` difference does not
invalidate the entire variant. Both old and current hashes remain in
`migration_report.json`, documenting the difference without repeating
unaffected configurations.

## Checkpoints

An attempt is committed in this order:

1. append one complete object to `raw.jsonl`;
2. call `flush` and `fsync`;
3. atomically replace `raw.csv`, `analysis_ready.csv`, and `summary.csv`;
4. atomically replace `status.json`.

An incomplete final `raw.jsonl` line, which can result from power loss, is
ignored. Any earlier corruption stops resumption to prevent silent data loss.

## Diagnostics

Inspect these files first:

```bash
python3 -m json.tool data/v2/e2/status.json
python3 -m json.tool data/v2/e2/migration_report.json | less
```

A resumed execution prints `Resuming`. Completed configurations print
`complete; skipped`.


## v2.3 matrix reduction and backward compatibility

Versions 2.2/2.3 remove only redundant conditions from the active matrix. Existing
`data/v2/*/raw.jsonl` files are append-only and are never pruned. Therefore a
project that already measured E2 N=1 or E4 `tiny` can be upgraded safely: those
rows remain available in `raw.jsonl`/`raw.csv`, while the active analysis and
completion criteria use the v2.3 matrix. `status.json` records the number of
saved rows whose `config_id` is outside the active matrix.

The v2.3 runner recognizes the known E2 64->48, E3 32->28, and E4 48->36
reductions as non-destructive transitions and records them in `metadata.json`. Existing
raw rows are preserved. For a process that is currently executing under v2.1/v2.2, the
safest operational procedure is still to let that process finish before replacing scripts;
then install v2.3 over the project root without deleting `data/` or `artifacts/` and resume
with the same identifiers.
