from __future__ import annotations

import csv
import hashlib
import json
import math
import os
import statistics
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

from . import VERSION


E1_OPERATIONS = (
    "image_load", "create", "start", "stop", "container_remove", "image_remove"
)
E2_OPERATIONS = ("create", "start", "stop", "container_remove")
E3_OPERATIONS = ("start", "stop")
E4_VARIANTS = (
    {"name": "tiny", "target_size_mib": None, "payload_layers": 0},
    {"name": "medium_l1", "target_size_mib": 200, "payload_layers": 1},
    {"name": "medium_l5", "target_size_mib": 200, "payload_layers": 5},
    {"name": "medium_l20", "target_size_mib": 200, "payload_layers": 20},
)

# The canonical/tiny image remains an E4 build prerequisite and provenance anchor,
# but it is not re-measured in E4 because E1 already provides the N=1 idle baseline.
E4_MEASURED_VARIANTS = tuple(v for v in E4_VARIANTS if v["name"] != "tiny")


@dataclass(frozen=True)
class Config:
    experiment: str
    engine: str
    operation: str
    n_containers: int
    mode: str
    workload: str
    image_variant: str = "canonical"

    @property
    def id(self) -> str:
        return "|".join(
            (
                self.experiment,
                self.engine,
                self.image_variant,
                f"N{self.n_containers}",
                self.mode,
                self.operation,
                self.workload,
            )
        )

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["config_id"] = self.id
        return value


def matrix(experiment: str) -> list[Config]:
    experiment = experiment.upper()
    result: list[Config] = []
    if experiment == "E1":
        for engine in ("docker", "podman"):
            for operation in E1_OPERATIONS:
                result.append(Config("E1", engine, operation, 1, "single", "idle"))
    elif experiment == "E2":
        # E1 is the N=1 idle baseline. E2 measures scaling only where
        # sequential versus concurrent execution is meaningful.
        for engine in ("docker", "podman"):
            for n in (2, 4, 8):
                for mode in ("sequential", "concurrent"):
                    for operation in E2_OPERATIONS:
                        result.append(Config("E2", engine, operation, n, mode, "idle"))
    elif experiment == "E3":
        # For one container, sequential and concurrent are operationally
        # equivalent. Keep one N=1 reference, then both modes for N>=2.
        for engine in ("docker", "podman"):
            for n in (1, 2, 4, 8):
                modes = ("sequential",) if n == 1 else ("sequential", "concurrent")
                for mode in modes:
                    for operation in E3_OPERATIONS:
                        result.append(Config("E3", engine, operation, n, mode, "active"))
    elif experiment == "E4":
        for variant in E4_MEASURED_VARIANTS:
            for engine in ("docker", "podman"):
                for operation in E1_OPERATIONS:
                    result.append(
                        Config("E4", engine, operation, 1, "single", "idle", variant["name"])
                    )
    else:
        raise ValueError(f"Unknown experiment: {experiment}")
    return result


def sha256_file(path: os.PathLike[str] | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False, sort_keys=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def append_jsonl(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    """Load durable records and ignore only a torn final line."""
    if not path.is_file():
        return []
    result: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as stream:
        while True:
            line = stream.readline()
            if not line:
                break
            try:
                value = json.loads(line)
            except json.JSONDecodeError as exc:
                if not line.endswith("\n") and not stream.read(1):
                    break
                raise RuntimeError(f"Corrupt JSONL at {path}:{len(result) + 1}") from exc
            if not isinstance(value, dict):
                raise RuntimeError(f"Non-object JSONL record at {path}:{len(result) + 1}")
            result.append(value)
    return result


def truth(value: Any, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def number(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def integer(value: Any, default: int = 0) -> int:
    parsed = number(value)
    return int(parsed) if parsed is not None else default


def config_from_legacy(row: dict[str, Any], experiment: str) -> Config | None:
    experiment = experiment.upper()
    try:
        engine = str(row["engine"]).lower()
        operation = str(row["operation"])
        n = integer(row.get("n_containers"), 1)
        mode = "single" if experiment in {"E1", "E4"} else str(
            row.get("execution_mode") or row.get("mode") or row.get("request_mode")
        )
        workload = "active" if experiment == "E3" else "idle"
        variant = str(row.get("image_variant") or "canonical")
        candidate = Config(experiment, engine, operation, n, mode, workload, variant)
    except (KeyError, TypeError, ValueError):
        return None
    return candidate if candidate in matrix(experiment) else None


def legacy_csv_path(project_root: Path, experiment: str) -> Path | None:
    lower = experiment.lower()
    candidates = (
        project_root / "data" / lower / f"{lower}_raw.csv",
        project_root / "data" / lower / "raw.csv",
        project_root / f"{lower}_raw.csv",
    )
    return next((path for path in candidates if path.is_file()), None)


def read_legacy(project_root: Path, experiment: str) -> tuple[Path | None, list[dict[str, Any]]]:
    path = legacy_csv_path(project_root, experiment)
    if path is None:
        return None, []
    with path.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        required = {"engine", "operation", "n_containers", "valid", "attempt"}
        if not required.issubset(reader.fieldnames or []):
            raise RuntimeError(f"Legacy CSV has an incompatible schema: {path}")
        return path, list(reader)


def short_window_configs(rows: Iterable[dict[str, Any]], experiment: str) -> set[str]:
    result: set[str] = set()
    for row in rows:
        cfg = config_from_legacy(row, experiment)
        if cfg is None or truth(row.get("warmup")) or not truth(row.get("valid"), True):
            continue
        samples = number(row.get("sample_count"))
        if samples is None or samples <= 1:
            result.add(cfg.id)
    return result


def repair_reasons(cfg: Config, short_ids: set[str]) -> list[str]:
    reasons: list[str] = []
    if cfg.engine == "podman":
        reasons.append("P2: CPU of the terminated Podman CLI was not captured")
    if cfg.experiment == "E3" and cfg.operation == "start":
        reasons.append("P4: active memory was observed at non-equivalent stages")
    if cfg.operation == "stop":
        reasons.append("P5: container CPU/I/O disappeared after stop")
    if cfg.id in short_ids:
        reasons.append("P5: host resource window contained at most one sample")
    return reasons


def _fix_config(record: dict[str, Any]) -> Config | None:
    try:
        experiment = str(record["experiment"]).upper()
        return Config(
            experiment=experiment,
            engine=str(record["engine"]).lower(),
            operation=str(record["operation"]),
            n_containers=integer(record["n_containers"], 1),
            mode=str(record.get("mode") or ("single" if experiment == "E1" else "")),
            workload=str(record.get("workload") or ("active" if experiment == "E3" else "idle")),
        )
    except (KeyError, TypeError, ValueError):
        return None


def compatible_fix_sessions(
    project_root: Path,
    archive_sha256: str,
    machine_id: str,
    group_id: str,
) -> list[dict[str, Any]]:
    sessions: list[dict[str, Any]] = []
    fix_root = project_root / "data" / "fix"
    if not fix_root.is_dir():
        return sessions
    metadata_paths = sorted(fix_root.glob("**/metadata.json"))
    for metadata_path in metadata_paths:
        raw_path = metadata_path.parent / "raw.jsonl"
        if not raw_path.is_file():
            continue
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if metadata.get("machine_id", "M01") != machine_id:
            continue
        if metadata.get("group_id", "G1") != group_id:
            continue
        records = load_jsonl(raw_path)
        sessions.append(
            {
                "path": metadata_path.parent,
                "metadata": metadata,
                "records": records,
                "sha256": sha256_file(raw_path),
                "mtime": raw_path.stat().st_mtime,
            }
        )
    return sessions


def choose_fix_records(
    sessions: list[dict[str, Any]], cfg: Config, repetitions: int
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    candidates: list[tuple[int, float, dict[str, Any], list[dict[str, Any]]]] = []
    for session in sessions:
        selected = []
        for record in session["records"]:
            candidate = _fix_config(record)
            if candidate == cfg and truth(record.get("valid")):
                selected.append(record)
        if not selected:
            continue
        measured = [record for record in selected if not truth(record.get("warmup"))]
        candidates.append((min(len(measured), repetitions), session["mtime"], session, selected))
    if not candidates:
        return None, []
    _, _, session, selected = max(candidates, key=lambda item: (item[0], item[1]))
    warmups = [record for record in selected if truth(record.get("warmup"))][:1]
    measured = [record for record in selected if not truth(record.get("warmup"))][:repetitions]
    return session, warmups + measured


def _legacy_origin(path: Path, index: int, row: dict[str, Any]) -> str:
    payload = json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")
    suffix = hashlib.sha256(payload).hexdigest()[:16]
    return f"legacy:{sha256_file(path)[:16]}:{index}:{suffix}"


def normalize_legacy(
    path: Path, index: int, row: dict[str, Any], cfg: Config, reasons: list[str]
) -> dict[str, Any]:
    return {
        "run_id": f"legacy-{cfg.experiment.lower()}-{index:05d}",
        "config_id": cfg.id,
        **cfg.to_dict(),
        "source_kind": "legacy_original",
        "source_protocol": "cmbench-original-v1",
        "origin_id": _legacy_origin(path, index, row),
        "attempt": integer(row.get("attempt")),
        "warmup": truth(row.get("warmup")),
        "valid": truth(row.get("valid"), True),
        "repair_reasons": reasons,
        "artifact_sha256": row.get("archive_sha256"),
        "legacy_payload": row,
    }


def normalize_fix(
    session: dict[str, Any], index: int, record: dict[str, Any], cfg: Config, reasons: list[str]
) -> dict[str, Any]:
    copied = dict(record)
    copied.update(
        {
            "config_id": cfg.id,
            **cfg.to_dict(),
            "source_kind": "fix_campaign",
            "source_protocol": session["metadata"].get("version", "cmfix-unknown"),
            "origin_id": f"fix:{session['sha256'][:16]}:{index}:{record.get('run_id', '')}",
            "repair_reasons": reasons,
            "artifact_sha256": session["metadata"].get("source_archive_sha256"),
        }
    )
    return copied


class Journal:
    def __init__(self, output: Path, configs: list[Config], repetitions: int):
        self.output = output
        self.configs = configs
        self.repetitions = repetitions
        self.raw_jsonl = output / "raw.jsonl"
        self.records = load_jsonl(self.raw_jsonl)
        self.origin_ids = {str(row.get("origin_id")) for row in self.records if row.get("origin_id")}
        self.by_config: dict[str, list[dict[str, Any]]] = {}
        for row in self.records:
            self.by_config.setdefault(str(row.get("config_id")), []).append(row)

    def append(self, record: dict[str, Any]) -> bool:
        origin = record.get("origin_id")
        if origin and str(origin) in self.origin_ids:
            return False
        append_jsonl(self.raw_jsonl, record)
        self.records.append(record)
        self.by_config.setdefault(str(record.get("config_id")), []).append(record)
        if origin:
            self.origin_ids.add(str(origin))
        return True

    def records_for(self, cfg: Config) -> list[dict[str, Any]]:
        return self.by_config.get(cfg.id, [])

    def progress(self, cfg: Config) -> dict[str, Any]:
        rows = self.records_for(cfg)
        measured = [row for row in rows if not truth(row.get("warmup"))]
        valid = [row for row in measured if truth(row.get("valid"))]
        attempts = [integer(row.get("attempt")) for row in measured]
        return {
            "valid_warmup": any(truth(row.get("warmup")) and truth(row.get("valid")) for row in rows),
            "valid_measured": min(len(valid), self.repetitions),
            "next_attempt": max(attempts or [0]) + 1,
            "saved_records": len(rows),
        }

    def analysis_rows(self) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        for cfg in self.configs:
            valid = [
                row
                for row in self.records_for(cfg)
                if truth(row.get("valid")) and not truth(row.get("warmup"))
            ]
            result.extend(valid[: self.repetitions])
        return result

    def write_status(self, current: Config | None = None, interrupted: bool = False) -> None:
        progress = [self.progress(cfg) for cfg in self.configs]
        complete_runs = sum(item["valid_measured"] for item in progress)
        expected = len(self.configs) * self.repetitions
        active_ids = {cfg.id for cfg in self.configs}
        saved_outside_active_matrix = sum(
            1 for row in self.records if str(row.get("config_id")) not in active_ids
        )
        atomic_json(
            self.output / "status.json",
            {
                "version": VERSION,
                "experiment": self.configs[0].experiment if self.configs else None,
                "completed_measured_runs": complete_runs,
                "expected_measured_runs": expected,
                "completed_configurations": sum(
                    item["valid_measured"] >= self.repetitions for item in progress
                ),
                "configurations": len(self.configs),
                "saved_records_outside_active_matrix": saved_outside_active_matrix,
                "complete": complete_runs == expected,
                "current_configuration": current.to_dict() if current else None,
                "interrupted": interrupted,
                "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            },
        )


def initialize_migration(
    journal: Journal,
    project_root: Path,
    experiment: str,
    artifact_hashes: dict[str, str],
    machine_id: str,
    group_id: str,
) -> dict[str, Any]:
    """Import only scientifically reusable old rows; never edit their source files."""
    legacy_path, legacy_rows = read_legacy(project_root, experiment)
    short_ids = short_window_configs(legacy_rows, experiment)
    legacy_by_id: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    for index, row in enumerate(legacy_rows, 1):
        cfg = config_from_legacy(row, experiment)
        if cfg is not None:
            legacy_by_id.setdefault(cfg.id, []).append((index, row))

    canonical_sha = artifact_hashes.get("canonical") or artifact_hashes.get("tiny") or ""
    fix_sessions = (
        compatible_fix_sessions(project_root, canonical_sha, machine_id, group_id)
        if experiment in {"E1", "E2", "E3"} and canonical_sha
        else []
    )
    report_configs: list[dict[str, Any]] = []
    totals = {
        "legacy_rows_reused": 0,
        "fix_rows_reused": 0,
        "legacy_rows_rejected": 0,
        "pending_new_measurements": 0,
    }

    for cfg in journal.configs:
        reasons = repair_reasons(cfg, short_ids)
        target_sha = artifact_hashes.get(cfg.image_variant)
        candidates = legacy_by_id.get(cfg.id, [])
        old_hashes = sorted(
            {str(row.get("archive_sha256")) for _, row in candidates if row.get("archive_sha256")}
        )
        reused_legacy = 0
        reused_fix = 0
        selected_fix: str | None = None
        fix_session = None
        fix_records: list[dict[str, Any]] = []
        if experiment in {"E1", "E2", "E3"}:
            fix_session, fix_records = choose_fix_records(fix_sessions, cfg, journal.repetitions)
            for record in fix_records:
                for reason in record.get("repair_reasons") or []:
                    if reason not in reasons:
                        reasons.append(str(reason))
        if fix_session is not None and fix_records:
            selected_fix = str(fix_session["path"])
            for index, record in enumerate(fix_records, 1):
                if journal.append(normalize_fix(fix_session, index, record, cfg, reasons)):
                    if not truth(record.get("warmup")):
                        reused_fix += 1
        elif not reasons and legacy_path is not None:
            for index, row in candidates:
                if reused_legacy >= journal.repetitions:
                    break
                if truth(row.get("warmup")) or not truth(row.get("valid"), True):
                    continue
                if row.get("machine_id", machine_id) != machine_id:
                    continue
                if row.get("group_id", group_id) != group_id:
                    continue
                if journal.append(normalize_legacy(legacy_path, index, row, cfg, reasons)):
                    reused_legacy += 1

        rejected = sum(
            1
            for _, row in candidates
            if not truth(row.get("warmup")) and truth(row.get("valid"), True)
        ) - reused_legacy
        completed = journal.progress(cfg)["valid_measured"]
        pending = max(0, journal.repetitions - completed)
        totals["legacy_rows_reused"] += reused_legacy
        totals["fix_rows_reused"] += reused_fix
        totals["legacy_rows_rejected"] += max(0, rejected)
        totals["pending_new_measurements"] += pending
        report_configs.append(
            {
                **cfg.to_dict(),
                "repair_reasons": reasons,
                "target_artifact_sha256": target_sha,
                "legacy_artifact_sha256": old_hashes,
                "legacy_valid_rows_seen": max(0, rejected + reused_legacy),
                "legacy_rows_reused": reused_legacy,
                "fix_rows_reused": reused_fix,
                "selected_fix_session": selected_fix,
                "pending_new_measurements": pending,
            }
        )

    report = {
        "version": VERSION,
        "experiment": experiment,
        "policy": (
            "P2/P4/P5 are configuration-level supersessions. FIX rows have priority for affected "
            "E1--E3 configurations. Unaffected legacy rows are reused for the same machine/group; "
            "archive hashes remain recorded as provenance but do not block reuse."
        ),
        "legacy_source": str(legacy_path) if legacy_path else None,
        "legacy_source_sha256": sha256_file(legacy_path) if legacy_path else None,
        "fix_sessions_considered": [str(session["path"]) for session in fix_sessions],
        "totals": totals,
        "configurations": report_configs,
    }
    atomic_json(journal.output / "migration_report.json", report)
    return report


def _payload(record: dict[str, Any]) -> dict[str, Any]:
    value = record.get("legacy_payload")
    return value if isinstance(value, dict) else record


def _first_number(*values: Any) -> float | None:
    for value in values:
        parsed = number(value)
        if parsed is not None:
            return parsed
    return None


def _scope_sum(record: dict[str, Any], field: str) -> float | None:
    scopes = record.get("scopes") or []
    values = [number(item.get(field)) for item in scopes]
    return sum(value for value in values if value is not None) if values and all(
        value is not None for value in values
    ) else None


def flat_record(record: dict[str, Any]) -> dict[str, Any]:
    payload = _payload(record)
    engine = str(record.get("engine") or payload.get("engine") or "")
    source = str(record.get("source_kind") or "new_v2")
    scopes = record.get("scopes") or []
    if source == "legacy_original":
        legacy_stack = number(payload.get("engine_management_cpu_seconds"))
        cli_cpu = None
        dockerd_cpu = None
        # The legacy aggregate included dockerd/containerd/shims/runc and is not
        # pooled with the corrected wait4/dockerd scopes.
        primary_cpu = None
        primary_basis = None
        scope_cpu = number(payload.get("container_cpu_seconds"))
        scope_read = number(payload.get("container_io_read_bytes"))
        scope_write = number(payload.get("container_io_write_bytes"))
        io_basis = payload.get("container_metrics_basis")
        io_available = scope_read is not None and scope_write is not None
        host_cpu = number(payload.get("cpu_percent_mean"))
        host_cpu_max = number(payload.get("cpu_percent_max"))
        host_samples = integer(payload.get("sample_count"))
        host_mem_mean = number(payload.get("memory_used_mb_mean"))
        host_mem_max = number(payload.get("memory_used_mb_max"))
        plateau = None
        before_stop = None
        post_start = number(payload.get("container_memory_current_sum_mb")) if record.get("operation") == "start" else None
        operation_disk_read = number(payload.get("disk_read_bytes_delta"))
        operation_disk_write = number(payload.get("disk_write_bytes_delta"))
        operation_net_sent = number(payload.get("net_sent_bytes_delta"))
        operation_net_recv = number(payload.get("net_recv_bytes_delta"))
        operation_swap_in = number(payload.get("swap_sin_delta_bytes"))
        operation_swap_out = number(payload.get("swap_sout_delta_bytes"))
        operation_swap_used = number(payload.get("swap_used_delta_mb"))
        operation_swap_used = operation_swap_used * 1024**2 if operation_swap_used is not None else None
        legacy_container_memory_max = number(payload.get("container_memory_current_max_mb"))
        scope_memory_max = None
        decomposition = {}
        operation_top_processes = None
    else:
        legacy_stack = None
        cli_cpu = number(record.get("cli_wait4_cpu_s"))
        dockerd_cpu = number(record.get("dockerd_cpu_s"))
        primary_cpu = dockerd_cpu if engine == "docker" else cli_cpu
        primary_basis = "dockerd CPU window" if engine == "docker" else "CLI wait4 CPU"
        scope_cpu = _scope_sum(record, "cpu_s")
        scope_read = _scope_sum(record, "read_bytes")
        scope_write = _scope_sum(record, "write_bytes")
        bases = sorted({str(item.get("io_basis")) for item in scopes if item.get("io_available")})
        io_basis = "; ".join(bases) if bases else None
        io_available = bool(scopes) and all(bool(item.get("io_available")) for item in scopes)
        host = record.get("host") or {}
        host_cpu = _first_number(record.get("host_cpu_percent_mean"), host.get("host_cpu_percent"))
        host_cpu_max = _first_number(record.get("host_cpu_percent_max"), host_cpu)
        host_samples = integer(record.get("sample_count"))
        host_mem_mean = number(record.get("host_memory_sampled_mean_bytes"))
        host_mem_mean = host_mem_mean / 1024**2 if host_mem_mean is not None else None
        host_mem_max = number(record.get("host_memory_sampled_max_bytes"))
        host_mem_max = host_mem_max / 1024**2 if host_mem_max is not None else None
        memory_plateau = record.get("memory_plateau") or {}
        plateau_values = memory_plateau.get("per_container_bytes") if memory_plateau.get("observed") else None
        plateau = sum(plateau_values) / 1024**2 if plateau_values else None
        memory_before = record.get("memory_before_stop") or {}
        before_values = memory_before.get("per_container_bytes") if memory_before.get("observed") else None
        before_stop = sum(before_values) / 1024**2 if before_values else None
        post_values = record.get("memory_post_start_bytes")
        post_start = sum(post_values) / 1024**2 if post_values else None
        operation_disk_read = number(host.get("disk_read_bytes"))
        operation_disk_write = number(host.get("disk_write_bytes"))
        operation_net_sent = number(host.get("net_sent_bytes"))
        operation_net_recv = number(host.get("net_recv_bytes"))
        operation_swap_in = number(host.get("swap_in_bytes"))
        operation_swap_out = number(host.get("swap_out_bytes"))
        operation_swap_used = number(host.get("swap_used_delta_bytes"))
        scope_max_values = [number(item.get("memory_sampled_max_including_keeper_bytes")) for item in scopes]
        scope_memory_max = (
            sum(value for value in scope_max_values if value is not None) / 1024**2
            if scope_max_values and all(value is not None for value in scope_max_values)
            else None
        )
        legacy_container_memory_max = None
        decomposition = record.get("resource_decomposition") or {}
        top_processes = record.get("operation_top_processes")
        operation_top_processes = (
            json.dumps(top_processes, ensure_ascii=False, separators=(",", ":"))
            if isinstance(top_processes, list) else None
        )

    baseline = record.get("pre_operation_baseline") or record.get("baseline") or payload
    external = record.get("external_baseline") or {}
    reasons = record.get("repair_reasons") or []
    error = record.get("error") or record.get("cleanup_error") or payload.get("stderr")
    return {
        "run_id": record.get("run_id"),
        "config_id": record.get("config_id"),
        "experiment": record.get("experiment"),
        "engine": engine,
        "image_variant": record.get("image_variant", "canonical"),
        "operation": record.get("operation"),
        "n_containers": record.get("n_containers"),
        "mode": record.get("mode"),
        "workload": record.get("workload"),
        "source_kind": source,
        "source_protocol": record.get("source_protocol", VERSION),
        "origin_id": record.get("origin_id"),
        "attempt": record.get("attempt"),
        "warmup": truth(record.get("warmup")),
        "valid": truth(record.get("valid")),
        "repair_reasons": " | ".join(map(str, reasons)),
        "artifact_sha256": record.get("artifact_sha256") or payload.get("archive_sha256"),
        "elapsed_s": _first_number(record.get("elapsed_s"), payload.get("elapsed_s")),
        "throughput_containers_per_s": _first_number(
            record.get("throughput_containers_per_s"),
            payload.get("throughput_containers_per_s"),
        ),
        "management_cpu_primary_s": primary_cpu,
        "management_cpu_basis": primary_basis,
        "cli_wait4_cpu_s": cli_cpu,
        "dockerd_cpu_s": dockerd_cpu,
        "legacy_engine_stack_cpu_s": legacy_stack,
        "host_sample_count": host_samples,
        "short_resource_window": truth(record.get("short_resource_window"), host_samples <= 1),
        "host_cpu_percent": host_cpu,
        "host_cpu_percent_max": host_cpu_max,
        "host_memory_mean_mib": host_mem_mean,
        "host_memory_max_mib": host_mem_max,
        "host_disk_read_bytes": operation_disk_read,
        "host_disk_write_bytes": operation_disk_write,
        "host_net_sent_bytes": operation_net_sent,
        "host_net_recv_bytes": operation_net_recv,
        "host_swap_in_bytes": operation_swap_in,
        "host_swap_out_bytes": operation_swap_out,
        "host_swap_used_delta_bytes": operation_swap_used,
        "host_cpu_s": number((record.get("host") or {}).get("host_cpu_s")),
        "host_disk_read_count": number((record.get("host") or {}).get("disk_read_count")),
        "host_disk_write_count": number((record.get("host") or {}).get("disk_write_count")),
        "host_disk_busy_time_ms": number((record.get("host") or {}).get("disk_busy_time_ms")),
        "host_context_switches": number((record.get("host") or {}).get("context_switches")),
        "host_interrupts": number((record.get("host") or {}).get("interrupts")),
        "host_soft_interrupts": number((record.get("host") or {}).get("soft_interrupts")),
        "host_page_faults": number((record.get("host") or {}).get("page_faults")),
        "host_major_page_faults": number((record.get("host") or {}).get("major_page_faults")),
        "baseline_cpu_percent": _first_number(
            baseline.get("baseline_cpu_percent"), baseline.get("host_cpu_percent")
        ),
        "baseline_memory_used_mib": number(baseline.get("baseline_memory_used_mb")),
        "baseline_load1": number(baseline.get("baseline_load1")),
        "baseline_load_ratio": number(baseline.get("baseline_load_ratio")),
        "baseline_swap_used_mib": number(baseline.get("baseline_swap_used_mb")),
        "baseline_swap_in_bytes": number(baseline.get("baseline_swap_sin_delta_bytes")),
        "baseline_swap_out_bytes": number(baseline.get("baseline_swap_sout_delta_bytes")),
        "baseline_disk_read_bytes_per_s": number(baseline.get("baseline_disk_read_bytes_per_s")),
        "baseline_disk_write_bytes_per_s": number(baseline.get("baseline_disk_write_bytes_per_s")),
        "baseline_net_sent_bytes_per_s": number(baseline.get("baseline_net_sent_bytes_per_s")),
        "baseline_net_recv_bytes_per_s": number(baseline.get("baseline_net_recv_bytes_per_s")),
        "baseline_host_cpu_s": number(baseline.get("baseline_host_cpu_s")),
        "baseline_context_switches_per_s": number(baseline.get("baseline_context_switches_per_s")),
        "baseline_page_faults_per_s": number(baseline.get("baseline_page_faults_per_s")),
        "baseline_major_page_faults_per_s": number(baseline.get("baseline_major_page_faults_per_s")),
        "baseline_disk_busy_time_ms_per_s": number(baseline.get("baseline_disk_busy_time_ms_per_s")),
        "baseline_process_count": number(baseline.get("baseline_process_count")),
        "baseline_top_processes": baseline.get("baseline_top_processes"),
        "host_state": baseline.get("host_state"),
        "external_baseline_host_cpu_percent": _first_number(
            external.get("baseline_cpu_percent"), external.get("host_cpu_percent")
        ),
        "container_scope_cpu_s": scope_cpu,
        "container_scope_read_bytes": scope_read,
        "container_scope_write_bytes": scope_write,
        "container_scope_io_basis": io_basis,
        "container_scope_io_available": io_available,
        "container_scope_memory_sampled_max_sum_mib": scope_memory_max,
        "accounted_cpu_s": number(decomposition.get("accounted_cpu_s")),
        "host_unattributed_cpu_s_signed": number(decomposition.get("host_unattributed_cpu_s_signed")),
        "host_unattributed_cpu_s": number(decomposition.get("host_unattributed_cpu_s")),
        "host_unattributed_cpu_ratio": number(decomposition.get("host_unattributed_cpu_ratio")),
        "host_noncontainer_disk_read_bytes": number(decomposition.get("host_noncontainer_disk_read_bytes")),
        "host_noncontainer_disk_write_bytes": number(decomposition.get("host_noncontainer_disk_write_bytes")),
        "operation_top_processes": operation_top_processes,
        "cli_wait4_inblock": number(record.get("cli_wait4_inblock")),
        "cli_wait4_oublock": number(record.get("cli_wait4_oublock")),
        "cli_wait4_minflt": number(record.get("cli_wait4_minflt")),
        "cli_wait4_majflt": number(record.get("cli_wait4_majflt")),
        "cli_wait4_nvcsw": number(record.get("cli_wait4_nvcsw")),
        "cli_wait4_nivcsw": number(record.get("cli_wait4_nivcsw")),
        "legacy_container_memory_current_max_mib": legacy_container_memory_max,
        "memory_post_start_sum_mib": post_start,
        "memory_plateau_sum_mib": plateau,
        "memory_before_stop_sum_mib": before_stop,
        "memory_post_start_delay_s": number(record.get("memory_post_start_delay_s")),
        "error": error,
    }


T_CRITICAL_95 = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
    7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179,
    13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101,
    19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064,
    25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045,
}


SUMMARY_METRICS = (
    "elapsed_s",
    "throughput_containers_per_s",
    "management_cpu_primary_s",
    "cli_wait4_cpu_s",
    "dockerd_cpu_s",
    "legacy_engine_stack_cpu_s",
    "host_cpu_percent",
    "host_cpu_percent_max",
    "host_memory_mean_mib",
    "host_memory_max_mib",
    "host_disk_read_bytes",
    "host_disk_write_bytes",
    "host_net_sent_bytes",
    "host_net_recv_bytes",
    "host_swap_in_bytes",
    "host_swap_out_bytes",
    "host_swap_used_delta_bytes",
    "host_cpu_s",
    "host_disk_read_count",
    "host_disk_write_count",
    "host_disk_busy_time_ms",
    "host_context_switches",
    "host_interrupts",
    "host_soft_interrupts",
    "host_page_faults",
    "host_major_page_faults",
    "container_scope_cpu_s",
    "container_scope_read_bytes",
    "container_scope_write_bytes",
    "container_scope_memory_sampled_max_sum_mib",
    "accounted_cpu_s",
    "host_unattributed_cpu_s",
    "host_unattributed_cpu_ratio",
    "host_noncontainer_disk_read_bytes",
    "host_noncontainer_disk_write_bytes",
    "cli_wait4_inblock",
    "cli_wait4_oublock",
    "cli_wait4_minflt",
    "cli_wait4_majflt",
    "cli_wait4_nvcsw",
    "cli_wait4_nivcsw",
    "legacy_container_memory_current_max_mib",
    "memory_post_start_sum_mib",
    "memory_plateau_sum_mib",
    "memory_before_stop_sum_mib",
)


def atomic_csv(path: Path, rows: list[dict[str, Any]], fields: list[str]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def export(journal: Journal) -> None:
    raw = [flat_record(record) for record in journal.records]
    analysis = [flat_record(record) for record in journal.analysis_rows()]
    fields = list(flat_record({}).keys())
    atomic_csv(journal.output / "raw.csv", raw, fields)
    atomic_csv(journal.output / "analysis_ready.csv", analysis, fields)

    summaries: list[dict[str, Any]] = []
    for cfg in journal.configs:
        rows = [row for row in analysis if row["config_id"] == cfg.id]
        source_counts: dict[str, int] = {}
        for row in rows:
            source_counts[row["source_kind"]] = source_counts.get(row["source_kind"], 0) + 1
        for metric in SUMMARY_METRICS:
            values = [number(row.get(metric)) for row in rows]
            values = [value for value in values if value is not None]
            n = len(values)
            mean = statistics.mean(values) if n else None
            sd = statistics.stdev(values) if n > 1 else None
            critical = T_CRITICAL_95.get(n - 1)
            half = critical * sd / math.sqrt(n) if critical is not None and sd is not None else None
            summaries.append(
                {
                    **cfg.to_dict(),
                    "metric": metric,
                    "n_selected_rows": len(rows),
                    "n_available": n,
                    "mean": mean,
                    "sample_sd": sd,
                    "cv_percent": 100 * sd / abs(mean) if mean not in (None, 0) and sd is not None else None,
                    "ci95_low": mean - half if mean is not None and half is not None else None,
                    "ci95_high": mean + half if mean is not None and half is not None else None,
                    "source_counts": json.dumps(source_counts, sort_keys=True),
                }
            )
    summary_fields = list(summaries[0].keys()) if summaries else []
    atomic_csv(journal.output / "summary.csv", summaries, summary_fields)
