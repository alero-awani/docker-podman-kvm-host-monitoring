#!/usr/bin/env python3
"""
join_host_windows.py - turn host samples into results per guest repetition.

The guest writes one record per repetition into raw.jsonl, each with the
engine, the operation and the time it started (to the nearest second). This
script cuts the host's samples into those same windows and reports what the
PHYSICAL MACHINE did during each one.

The per-window arithmetic comes from the professor's own
cmbench_v2.metrics.host_delta, so the columns carry the same names and units
as the bare-metal results. Extra vm_* columns describe what the VM itself
cost the host; they have no bare-metal equivalent.

Usage:
    ./join_host_windows.py --experiment e1

Outputs, in vm-results/<exp>/:
    host_windows_per_run.csv      one row per guest repetition
    host_windows_per_config.csv   mean, SD, CV and 95% t CI per configuration
"""
from __future__ import annotations

import argparse
import calendar
import csv
import json
import math
import statistics
import sys
import time
from pathlib import Path

VM_FIELDS = ("vm_cpu_s", "vm_vcpu_cpu_s", "vm_emulator_cpu_s")


def load_metrics(project_root: Path):
    sys.path.insert(0, str(project_root))
    try:
        from cmbench_v2 import metrics  # noqa: PLC0415
    except ImportError as exc:
        raise SystemExit(f"cannot import cmbench_v2 from {project_root}: {exc}") from exc
    return metrics


def parse_utc(text: str) -> float:
    """The guest stores '2026-09-23T10:15:04Z'. Return seconds since the epoch."""
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def number(value):
    # A monitor stopped mid-write leaves a short final row, which DictReader
    # fills with None. Treat that the same as an empty field.
    if value is None or value == "":
        return None
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def load_samples(out_dir: Path) -> list[dict]:
    samples: list[dict] = []
    files = sorted(out_dir.glob("host_monitor-*.csv"))
    if not files:
        raise SystemExit(f"no host_monitor-*.csv found in {out_dir}")
    truncated = 0
    for seg, path in enumerate(files):
        with path.open(encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                sample = {k: number(v) for k, v in row.items() if k is not None}
                # A row without a usable timestamp cannot be placed in time.
                if not isinstance(sample.get("wall_ns"), int):
                    truncated += 1
                    continue
                sample["_segment"] = seg
                samples.append(sample)
    if not samples:
        raise SystemExit(f"no usable samples in {out_dir}; every row was incomplete")
    samples.sort(key=lambda r: r["wall_ns"])
    print(f"  {len(samples)} host samples from {len(files)} file(s)"
          + (f", {truncated} incomplete row(s) skipped" if truncated else ""))
    return samples


def load_offset(out_dir: Path) -> float:
    """Average of the clock differences measured before and after the run."""
    files = sorted(out_dir.glob("clock-*.json"))
    if not files:
        print("  WARN  no clock record found; assuming the clocks agree")
        return 0.0
    values = []
    for path in files:
        record = json.load(path.open(encoding="utf-8"))
        for side in ("before", "after"):
            if side in record:
                values.append(record[side]["guest_minus_host_s"])
    offset = statistics.fmean(values) if values else 0.0
    print(f"  guest clock is {offset:+.3f}s from the host; windows corrected by this")
    return offset


def find_sample(samples: list[dict], host_epoch: float) -> dict | None:
    """Nearest sample to a moment in host time, within one second."""
    target = int(host_epoch * 1e9)
    low, high = 0, len(samples) - 1
    while low < high:
        mid = (low + high) // 2
        if samples[mid]["wall_ns"] < target:
            low = mid + 1
        else:
            high = mid
    best = min(
        (s for s in samples[max(0, low - 1): low + 2]),
        key=lambda s: abs(s["wall_ns"] - target),
        default=None,
    )
    if best is None or abs(best["wall_ns"] - target) > 1e9:
        return None
    return best


def confidence_interval(values: list[float]) -> tuple[float | None, float | None]:
    n = len(values)
    if n < 2:
        return (None, None)
    mean = statistics.fmean(values)
    sd = statistics.stdev(values)
    try:
        from scipy import stats  # noqa: PLC0415
        critical = stats.t.ppf(0.975, n - 1)
    except ImportError:
        critical = 1.96
    half = critical * sd / math.sqrt(n)
    return (mean - half, mean + half)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--experiment", required=True, help="e0, e1, e2, e3 or e4")
    parser.add_argument("--project-root", default=".")
    parser.add_argument("--results", default=None,
                        help="defaults to ~/Downloads/final-vm-results/<experiment>")
    args = parser.parse_args()

    project_root = Path(args.project_root).resolve()
    metrics = load_metrics(project_root)
    out_dir = (Path(args.results) if args.results
               else Path.home() / "Downloads" / "final-vm-results" / args.experiment)
    raw = out_dir / "guest" / "raw.jsonl"
    if not raw.is_file():
        raise SystemExit(f"guest records not found: {raw}")

    print("Loading")
    samples = load_samples(out_dir)
    offset = load_offset(out_dir)

    records = [json.loads(line) for line in raw.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = [r for r in records if r.get("source_kind") == "new_v2"]
    records.sort(key=lambda r: (parse_utc(r["utc"]), r.get("run_id", "")))
    print(f"  {len(records)} guest repetitions")

    # The guest stores start times to the nearest second. Repetitions that
    # start within the same second cannot be separated, so they share one
    # window and the row says how many they are. A window runs from its start
    # to the next distinct start; the last one ends at the final host sample.
    groups_by_start: list[tuple[float, list[dict]]] = []
    for record in records:
        start = parse_utc(record["utc"])
        if groups_by_start and groups_by_start[-1][0] == start:
            groups_by_start[-1][1].append(record)
        else:
            groups_by_start.append((start, [record]))

    last_wall = samples[-1]["wall_ns"] / 1e9
    rows: list[dict] = []
    skipped = 0

    for index, (start_guest, members) in enumerate(groups_by_start):
        record = members[0]
        end_guest = groups_by_start[index + 1][0] if index + 1 < len(groups_by_start) else None
        start_host = start_guest - offset
        end_host = (end_guest - offset) if end_guest is not None else last_wall
        if end_host <= start_host:
            skipped += len(members)
            continue

        before = find_sample(samples, start_host)
        after = find_sample(samples, end_host)
        if before is None or after is None or after["wall_ns"] <= before["wall_ns"]:
            skipped += len(members)
            continue
        # Counters restart with each monitor run, so a window that spans two
        # files would produce negative deltas. Those windows are unusable.
        if before.get("_segment") != after.get("_segment"):
            skipped += len(members)
            continue

        row = {
            "experiment": record.get("experiment"),
            "config_id": record.get("config_id"),
            "engine": record.get("engine"),
            "operation": record.get("operation"),
            "containers": record.get("n_containers", record.get("containers")),
            # E4 varies the image itself, so the variant is part of the identity.
            "image_variant": record.get("image_variant"),
            "mode": record.get("mode"),
            "workload": record.get("workload"),
            "run_id": record.get("run_id"),
            "attempt": record.get("attempt"),
            "warmup": any(m.get("warmup") for m in members),
            "valid": all(m.get("valid") for m in members),
            "repetitions_in_window": len(members),
            "guest_elapsed_s": record.get("elapsed_s"),
            "window_start_utc": record["utc"],
            "measured_on": "physical_host",
        }
        # Same arithmetic and field names as the bare-metal results.
        delta = metrics.host_delta(before, after)
        if any(isinstance(x, (int, float)) and x < 0
               for k, x in delta.items() if k in ("host_window_s", "host_cpu_s")):
            skipped += len(members)
            continue
        row.update(delta)
        for field in VM_FIELDS:
            a, b = after.get(field), before.get(field)
            row[field] = (a - b) if (a is not None and b is not None) else None
        row["vm_memory_bytes"] = after.get("vm_memory_bytes")
        if row.get("vm_cpu_s") and row.get("vm_emulator_cpu_s") is not None:
            row["vm_emulator_share"] = row["vm_emulator_cpu_s"] / row["vm_cpu_s"]
        rows.append(row)

    if not rows:
        raise SystemExit("no windows could be matched; check the clock record")
    if skipped:
        print(f"  {skipped} repetitions skipped: no host samples cover them")

    per_run = out_dir / "host_windows_per_run.csv"
    fields = list(rows[0].keys())
    with per_run.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nWrote {per_run} ({len(rows)} rows)")

    # ---- per configuration: mean, SD, CV, 95% t CI (guide section 22) ----
    measures = [f for f in fields
                if f.startswith(("host_", "vm_", "memory_", "swap_", "disk_", "net_",
                                 "context_", "interrupts", "soft_", "page_", "major_"))]
    groups: dict[tuple, list[dict]] = {}
    for row in rows:
        if row.get("warmup") or not row.get("valid"):
            continue
        key = (row["engine"], row["operation"], row["containers"], row["mode"],
               row["workload"], row["image_variant"])
        groups.setdefault(key, []).append(row)

    summary: list[dict] = []
    for key, group in sorted(groups.items(), key=lambda item: [str(x) for x in item[0]]):
        engine, operation, containers, mode, workload, image_variant = key
        for measure in measures:
            values = [r[measure] for r in group
                      if isinstance(r.get(measure), (int, float))]
            if not values:
                continue
            mean = statistics.fmean(values)
            sd = statistics.stdev(values) if len(values) > 1 else 0.0
            low, high = confidence_interval(values)
            summary.append({
                "experiment": args.experiment, "engine": engine, "operation": operation,
                "containers": containers, "mode": mode, "workload": workload,
                "image_variant": image_variant,
                "measure": measure, "n": len(values), "mean": mean, "sd": sd,
                "cv_percent": (sd / abs(mean) * 100) if mean else None,
                "ci95_low": low, "ci95_high": high, "measured_on": "physical_host",
            })

    per_config = out_dir / "host_windows_per_config.csv"
    with per_config.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(summary[0].keys()))
        writer.writeheader()
        writer.writerows(summary)
    print(f"Wrote {per_config} ({len(summary)} rows)")

    print("\nHost CPU seconds per repetition, by configuration:")
    print(f"  {'engine':8} {'operation':17} {'variant':12} {'n':>3} "
          f"{'host_cpu_s':>11} {'vm_cpu_s':>10} {'emulator':>9}")
    for key, group in sorted(groups.items(), key=lambda item: [str(x) for x in item[0]]):
        def avg(name: str):
            values = [r[name] for r in group if isinstance(r.get(name), (int, float))]
            return statistics.fmean(values) if values else float("nan")
        print(f"  {str(key[0]):8} {str(key[1]):17} {str(key[5] or '-'):12} {len(group):3} "
              f"{avg('host_cpu_s'):11.3f} {avg('vm_cpu_s'):10.3f} {avg('vm_emulator_cpu_s'):9.3f}")
    print("\nWindows cover a whole repetition, including its quiet periods.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
