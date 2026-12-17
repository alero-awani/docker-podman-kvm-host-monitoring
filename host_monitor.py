#!/usr/bin/env python3
"""
host_monitor.py - measure the PHYSICAL HOST while the VM runs the experiment.

The fields come from the professor's own cmbench_v2.metrics module, so every
column here has the same name, unit and arithmetic as the bare-metal results.
Nothing in cmbench_v2 is modified; it is only imported.

Extra columns, which have no bare-metal equivalent because there is no VM
there, describe what the VM itself costs the host:

    vm_cpu_s         total CPU seconds used by the whole VM (all QEMU threads)
    vm_vcpu_cpu_s    the part spent running guest instructions
    vm_emulator_cpu_s the part spent in QEMU device emulation (pure overhead)
    vm_memory_bytes  memory charged to the VM on the host

All counters are cumulative, so a window's usage is the difference between
its first and last sample. Sampling rate therefore affects resolution, not
accuracy.

Usage:
    ./host_monitor.py --out vm-results/e1/host_monitor-<stamp>.csv
    ./host_monitor.py --out ... --domain cm-project3 --interval 0.1

Stop it with SIGTERM or Ctrl+C; the CSV is flushed line by line, so an
interrupted run loses nothing.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import signal
import sys
import time
from pathlib import Path

STOP = False


def _stop(_signum, _frame) -> None:
    global STOP
    STOP = True


def load_metrics(project_root: Path):
    """Import the professor's measuring code without changing it."""
    sys.path.insert(0, str(project_root))
    try:
        from cmbench_v2 import metrics  # noqa: PLC0415
        from cmbench_v2 import VERSION  # noqa: PLC0415
    except ImportError as exc:
        raise SystemExit(
            f"cannot import cmbench_v2 from {project_root}: {exc}\n"
            "Run this from the project folder, or pass --project-root."
        ) from exc
    return metrics, VERSION


def find_domain_cgroup(domain: str) -> Path | None:
    """libvirt puts each running domain in its own scope under machine.slice."""
    base = Path("/sys/fs/cgroup/machine.slice")
    if not base.is_dir():
        return None
    for entry in sorted(base.iterdir()):
        if entry.is_dir() and domain in entry.name and entry.name.endswith(".scope"):
            return entry
    return None


def vm_paths(scope: Path | None) -> dict[str, list[Path]]:
    """Group the VM's cgroups into total, vCPU threads and emulator threads."""
    if scope is None:
        return {}
    groups: dict[str, list[Path]] = {"vm_cpu_s": [scope]}
    libvirt = scope / "libvirt"
    vcpus = sorted(libvirt.glob("vcpu*")) if libvirt.is_dir() else []
    emulator = libvirt / "emulator"
    if vcpus:
        groups["vm_vcpu_cpu_s"] = vcpus
    if emulator.is_dir():
        groups["vm_emulator_cpu_s"] = [emulator]
    return groups


def read_cpu_seconds(paths: list[Path]) -> float | None:
    total = 0.0
    for path in paths:
        stat = path / "cpu.stat"
        try:
            for line in stat.read_text(encoding="utf-8").splitlines():
                key, _, value = line.partition(" ")
                if key == "usage_usec":
                    total += int(value) / 1e6
                    break
        except OSError:
            return None
    return total


def read_memory_bytes(scope: Path | None) -> int | None:
    if scope is None:
        return None
    try:
        return int((scope / "memory.current").read_text(encoding="utf-8"))
    except OSError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="CSV file to append samples to")
    parser.add_argument("--project-root", default=".", help="folder containing cmbench_v2")
    parser.add_argument("--domain", default="cm-project3", help="libvirt domain name")
    parser.add_argument("--interval", type=float, default=0.1, help="seconds between samples")
    parser.add_argument("--label", default="", help="free-text label stored in the sidecar")
    args = parser.parse_args()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    project_root = Path(args.project_root).resolve()
    metrics, version = load_metrics(project_root)

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    sidecar = out.with_suffix(".meta.json")

    scope = find_domain_cgroup(args.domain)
    groups = vm_paths(scope)
    if scope is None:
        print(f"note: no cgroup found for domain '{args.domain}'. "
              "Host fields are still recorded; VM fields will be empty.", flush=True)
    else:
        print(f"VM cgroup: {scope}", flush=True)
        print(f"VM groups: {', '.join(groups)}", flush=True)

    def sample() -> dict:
        row = metrics.host_snapshot()
        row.pop("scopes", None)
        row["wall_ns"] = time.time_ns()
        for name, paths in groups.items():
            row[name] = read_cpu_seconds(paths)
        row["vm_memory_bytes"] = read_memory_bytes(scope)
        return row

    first = sample()
    fields = list(first.keys())

    metrics_file = project_root / "cmbench_v2" / "metrics.py"
    json.dump(
        {
            "label": args.label,
            "domain": args.domain,
            "cgroup": str(scope) if scope else None,
            "vm_groups": {k: [str(p) for p in v] for k, v in groups.items()},
            "interval_s": args.interval,
            "cmbench_version": version,
            "metrics_sha256": hashlib.sha256(metrics_file.read_bytes()).hexdigest(),
            "host": {
                "hostname": platform.node(),
                "kernel": platform.release(),
                "logical_cpus": os.cpu_count(),
            },
            "started_wall_ns": first["wall_ns"],
            "fields": fields,
        },
        sidecar.open("w", encoding="utf-8"),
        indent=2,
    )

    written = 0
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerow(first)
        handle.flush()
        written += 1

        started = time.perf_counter()
        index = 1
        while not STOP:
            # Fixed schedule, so slow samples do not make the interval drift.
            target = started + index * args.interval
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            index += 1
            try:
                writer.writerow(sample())
            except Exception as exc:  # keep measuring; one bad sample is not fatal
                print(f"sample error: {exc}", file=sys.stderr, flush=True)
                continue
            written += 1
            if written % 50 == 0:
                handle.flush()
        handle.flush()

    meta = json.load(sidecar.open(encoding="utf-8"))
    meta["stopped_wall_ns"] = time.time_ns()
    meta["samples"] = written
    json.dump(meta, sidecar.open("w", encoding="utf-8"), indent=2)
    print(f"\n{written} samples written to {out}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
