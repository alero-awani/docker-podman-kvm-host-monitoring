# Release 2.1

This release is a drop-in replacement for the previous Linux E0--E4 scripts.
Existing `data/`, `data/fix/`, and `artifacts/` directories are preserved and
valid checkpoints are resumed automatically.

Changes:

- a complete first-run launcher (`start-from-zero.sh`) now prepares a Debian 13
  or Ubuntu host, creates missing artifacts/results, and starts E0--E4;
- `install-dependencies-debian.sh` installs the required host packages, while
  `START_HERE.md` gives students the minimal procedure;
- package verification asserts that all canonical build inputs and first-run
  files are present;
- all runtime messages are in English;
- terminal progress identifies experiment, engine, image, operation, container
  count, execution mode, workload, and valid repetition count;
- E0 prints a concise status line by default (`--verbose` prints the complete
  JSON, which is always saved to disk);
- blank lines and comments are accepted in `SHA256SUMS.txt`;
- stale `cmfix-*` and `cmv2-*` containers, or containers carrying benchmark
  ownership labels, are removed automatically when they block an image test;
- unrelated containers are never removed;
- invalid warm-ups and transient invalid measurements are retried automatically
  up to `--max-invalid`;
- completed experiments return before requesting sudo authentication;
- uncaught host-level failures are reported without a Python traceback, while
  explaining that checkpoints remain safe.

Run the complete resumable campaign with:

```bash
GROUP_ID=G1 MACHINE_ID=M01 ./fix.sh
```

Do not run two benchmark campaigns simultaneously on the same container engine.
