# Release notes — v2.2

Protocol identifier: `cmbench-linux-e0-e4-2.2`.

## Experimental-matrix optimization

- E2 no longer repeats N=1; E1 is the N=1 idle baseline.
- E3 keeps one N=1 active reference (`sequential`) and both modes at N=2/4/8.
- E4 no longer re-measures the canonical/`tiny` image; E1 supplies that baseline.
- E4 still prepares/validates the canonical artifact because the medium variants
  are derived from it and provenance must remain explicit.

The active configuration count changes from 156 to 124: E1=12, E2=48, E3=28,
and E4=36, a 20.5% reduction in required configurations. With 30 measured
repetitions plus one warm-up per configuration, this avoids 992 experiment runs.

## Backward compatibility

Existing `raw.jsonl` data is never deleted. Rows belonging to retired conditions
remain available in `raw.jsonl` and `raw.csv`; they are simply excluded from the
active v2.2 completion target and analysis exports. `status.json` now exposes
`saved_records_outside_active_matrix` for auditability.

For an in-progress v2.1 test campaign, let the currently running E2 process finish,
then replace the scripts with v2.2 while retaining `data/` and `artifacts/`. E3 and
E4 can then start directly with the optimized matrix.
