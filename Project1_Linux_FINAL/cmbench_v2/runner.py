from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import signal
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from . import VERSION
from .artifacts import Artifact, ArtifactManager, engine_profile, image_exists, load_image, run_preflight
from .metrics import (
    Monitor,
    Scope,
    SudoSession,
    background_baseline,
    batch,
    cgroup_read,
    command,
    dockerd_snapshot,
    host_delta,
    inspect_containers,
    process_activity_delta,
    process_activity_snapshot,
    process_cpu,
    running_cgroup_paths,
    scope_io_delta,
    stable_memory,
)
from .model import Config, Journal, atomic_json, export, initialize_migration, matrix, sha256_file


OPERATION_LABELS = {
    "image_load": "load image",
    "image_remove": "remove image",
    "create": "create",
    "start": "start",
    "stop": "stop",
    "container_remove": "remove container",
}


def _config_label(cfg: Config) -> str:
    return (
        f"experiment={cfg.experiment} | engine={cfg.engine} | image={cfg.image_variant} | "
        f"operation={OPERATION_LABELS.get(cfg.operation, cfg.operation)} | "
        f"containers={cfg.n_containers} | mode={cfg.mode or 'not-applicable'} | "
        f"workload={cfg.workload or 'not-applicable'}"
    )


def _print_attempt(
    cfg: Config,
    record: dict[str, Any],
    warmup: bool,
    run_attempt: int,
    valid_before: int,
    repetitions: int,
) -> None:
    if warmup:
        progress = "warm-up"
    elif record["valid"]:
        progress = f"valid repetition={valid_before + 1}/{repetitions}"
    else:
        progress = (
            f"attempt={run_attempt} | valid repetitions={valid_before}/{repetitions}"
        )
    if record["valid"]:
        outcome = "result=OK"
    else:
        error = record.get("cleanup_error") or record.get("error") or "unknown error"
        outcome = f"result=FAILED | reason={error}"
    print(f"{_config_label(cfg)} | {progress} | {outcome}", flush=True)


def _utc() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _plan_hash(configs: list[Config], repetitions: int, artifacts: dict[str, Artifact]) -> str:
    payload = {
        "configs": [cfg.to_dict() for cfg in configs],
        "repetitions": repetitions,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()


def _metadata_path(output: Path) -> Path:
    return output / "metadata.json"


def initialize_or_resume(
    output: Path,
    project_root: Path,
    experiment: str,
    configs: list[Config],
    artifacts: dict[str, Artifact],
    repetitions: int,
    machine_id: str,
    group_id: str,
    args: argparse.Namespace,
) -> tuple[Journal, dict[str, Any], bool]:
    output.mkdir(parents=True, exist_ok=True)
    plan_hash = _plan_hash(configs, repetitions, artifacts)
    metadata_file = _metadata_path(output)
    resuming = metadata_file.is_file()
    if resuming:
        metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        old_args = metadata.get("args") or {}
        old_count = int(metadata.get("configurations") or 0)
        known_matrix_reduction = (old_count, len(configs)) in {
            (64, 48),  # E2: retire redundant N=1 scaling rows
            (32, 28),  # E3: retain only one N=1 mode
            (48, 36),  # E4: reuse canonical E1 baseline instead of tiny
        }
        plan_matches = metadata.get("plan_sha256") == plan_hash
        checks = {
            "version_family": str(metadata.get("version", "")).startswith("cmbench-linux-e0-e4-2."),
            "experiment": metadata.get("experiment") == experiment,
            "machine_id": metadata.get("machine_id") == machine_id,
            "group_id": metadata.get("group_id") == group_id,
            "repetitions": metadata.get("valid_repetitions_per_configuration") == repetitions,
            "plan_hash": plan_matches or known_matrix_reduction,
            "baseline": old_args.get("baseline") == args.baseline,
            "interval": old_args.get("interval") == args.interval,
            "stable_timeout": old_args.get("stable_timeout") == args.stable_timeout,
            "command_timeout": old_args.get("command_timeout") == args.command_timeout,
            "max_invalid": old_args.get("max_invalid") == args.max_invalid,
        }
        if not all(checks.values()):
            failed = ", ".join(name for name, value in checks.items() if not value)
            raise RuntimeError(
                f"Existing v2 output is incompatible ({failed}): {output}. "
                "Keep it and use --new-session for an independent campaign."
            )
        if not plan_matches and known_matrix_reduction:
            metadata.setdefault("matrix_transition_events", []).append(
                {
                    "utc": _utc(),
                    "from_plan_sha256": metadata.get("plan_sha256"),
                    "to_plan_sha256": plan_hash,
                    "from_configurations": old_count,
                    "to_configurations": len(configs),
                    "reason": "recognized non-destructive removal of redundant configurations",
                }
            )
            metadata["plan_sha256"] = plan_hash
            metadata["configurations"] = len(configs)
            metadata["expected_measured_runs"] = len(configs) * repetitions
        metadata.setdefault("resume_events", []).append({"utc": _utc()})
        metadata["updated_utc"] = _utc()
        atomic_json(metadata_file, metadata)
    else:
        session = uuid.uuid4().hex[:12]
        metadata = {
            "version": VERSION,
            "session": session,
            "experiment": experiment,
            "machine_id": machine_id,
            "group_id": group_id,
            "start_utc": _utc(),
            "updated_utc": _utc(),
            "platform": platform.platform(),
            "python": sys.version,
            "logical_cpus": os.cpu_count(),
            "valid_repetitions_per_configuration": repetitions,
            "configurations": len(configs),
            "expected_measured_runs": len(configs) * repetitions,
            "protocol": (
                "wait4 CLI CPU; dockerd separated; retained systemd slices; post-stop cgroup read; "
                "explicit io.stat availability and /proc PID I/O fallback; active-memory plateau; "
                "endpoint host samples; two baselines; host/container/runtime CPU decomposition; "
                "host residual CPU/I/O covariates; process diagnostics; durable JSONL; no raw sample series"
            ),
            "plan_sha256": plan_hash,
            "artifacts": {name: artifact.to_dict() for name, artifact in artifacts.items()},
            "args": {
                "baseline": args.baseline,
                "interval": args.interval,
                "stable_timeout": args.stable_timeout,
                "command_timeout": args.command_timeout,
                "max_invalid": args.max_invalid,
            },
            "migration_complete": False,
            "raw_samples_saved": False,
            "software_sha256": {
                name: sha256_file(Path(__file__).with_name(name))
                for name in ("runner.py", "model.py", "metrics.py", "artifacts.py")
            },
        }
        atomic_json(metadata_file, metadata)
    journal = Journal(output, configs, repetitions)
    if not metadata.get("migration_complete"):
        initialize_migration(
            journal,
            project_root,
            experiment,
            {name: artifact.sha256 for name, artifact in artifacts.items()},
            machine_id,
            group_id,
        )
        metadata["migration_complete"] = True
        metadata["updated_utc"] = _utc()
        atomic_json(metadata_file, metadata)
    export(journal)
    journal.write_status(interrupted=False)
    return journal, metadata, resuming


def _owned_containers(engine: str, session: str) -> list[str]:
    return command(
        [
            engine,
            "ps",
            "-a",
            "--filter",
            f"label=cmbench.v2.session={session}",
            "--format",
            "{{.Names}}",
        ],
        check=False,
    ).splitlines()


def _cleanup_owned(engine: str, session: str, names: list[str] | None = None) -> None:
    owned = set(_owned_containers(engine, session))
    targets = sorted(owned & set(names)) if names is not None else sorted(owned)
    if targets:
        command([engine, "rm", "-f"] + targets)


def _normalized_image_reference(value: Any) -> str:
    reference = str(value or "").strip()
    return reference.removeprefix("sha256:")


def _benchmark_owned_container(obj: dict[str, Any]) -> bool:
    config = obj.get("Config") or {}
    labels = config.get("Labels") or {}
    name = str(obj.get("Name") or obj.get("Id") or obj.get("ID") or "").lstrip("/")
    return (
        name.startswith(("cmv2-", "cmfix-"))
        or "cmbench.v2.session" in labels
        or "cmfix.session" in labels
    )


def _image_users(engine: str, image: str) -> list[dict[str, Any]]:
    container_ids = command(
        [engine, "ps", "-a", "--format", "{{.ID}}"], check=False
    ).splitlines()
    if not container_ids:
        return []
    target_id = _normalized_image_reference(
        command(
            [engine, "image", "inspect", "-f", "{{.Id}}", image], check=False
        )
    )
    result: list[dict[str, Any]] = []
    for obj in inspect_containers(engine, container_ids):
        config = obj.get("Config") or {}
        references = {
            str(config.get("Image") or "").strip(),
            str(obj.get("ImageName") or "").strip(),
            _normalized_image_reference(obj.get("Image")),
        }
        if image in references or (target_id and target_id in references):
            result.append(obj)
    return result


def _ensure_no_external_users(engine: str, image: str, session: str) -> None:
    """Remove benchmark residues using image; never touch unrelated containers."""
    users = _image_users(engine, image)
    benchmark_names = sorted(
        str(obj.get("Name") or obj.get("Id") or obj.get("ID")).lstrip("/")
        for obj in users
        if _benchmark_owned_container(obj)
    )
    if benchmark_names:
        print(
            f"Automatic cleanup: removing {len(benchmark_names)} residual benchmark "
            f"container(s) from {engine} before testing {image}."
        )
        command([engine, "rm", "-f"] + benchmark_names)

    unrelated = [
        str(obj.get("Name") or obj.get("Id") or obj.get("ID")).lstrip("/")
        for obj in _image_users(engine, image)
        if not _benchmark_owned_container(obj)
    ]
    if unrelated:
        raise RuntimeError(
            f"Safety stop: unrelated containers use benchmark image {image}: "
            f"{sorted(unrelated)}. They were preserved."
        )


def _create_commands(
    cfg: Config,
    names: list[str],
    scopes: list[Scope],
    artifact: Artifact,
    session: str,
) -> list[list[str]]:
    workload = ["active", "96"] if cfg.workload == "active" else ["idle"]
    commands: list[list[str]] = []
    for name, scope in zip(names, scopes):
        commands.append(
            [
                cfg.engine,
                "create",
                "--name",
                name,
                "--label",
                f"cmbench.v2.session={session}",
                "--cgroup-parent",
                scope.slice,
                artifact.image,
                *workload,
            ]
        )
    return commands


def _prepare(
    cfg: Config,
    names: list[str],
    scopes: list[Scope],
    artifact: Artifact,
    session: str,
    command_timeout: float,
    stable_timeout: float,
) -> dict[str, Any]:
    if cfg.operation in {"image_load", "image_remove"}:
        _cleanup_owned(cfg.engine, session)
    else:
        _cleanup_owned(cfg.engine, session, names)
    archive = Path(artifact.archive)
    if not image_exists(cfg.engine, artifact.image):
        load_image(cfg.engine, artifact.image, archive, command_timeout)
    if cfg.operation in {"image_load", "image_remove"}:
        _ensure_no_external_users(cfg.engine, artifact.image, session)
    if cfg.operation == "image_load":
        load_image(cfg.engine, artifact.image, archive, command_timeout)
        command([cfg.engine, "image", "rm", artifact.image], timeout=command_timeout)
        return {}
    if cfg.operation == "image_remove":
        load_image(cfg.engine, artifact.image, archive, command_timeout)
        return {}
    creates = _create_commands(cfg, names, scopes, artifact, session)
    if cfg.operation != "create":
        results = batch(creates, cfg.mode, command_timeout)
        if any(result["returncode"] or result["timeout"] for result in results):
            raise RuntimeError("container preparation create failed")
    if cfg.operation == "stop":
        results = batch([[cfg.engine, "start", name] for name in names], cfg.mode, command_timeout)
        if any(result["returncode"] or result["timeout"] for result in results):
            raise RuntimeError("container preparation start failed")
        paths = running_cgroup_paths(cfg.engine, names, scopes)
        plateau = stable_memory(paths, cfg.workload == "active", stable_timeout)
        if not plateau["observed"]:
            raise RuntimeError("pre-stop memory plateau was not reached")
        return {"memory_before_stop": plateau}
    return {}


def _measured_commands(
    cfg: Config, names: list[str], scopes: list[Scope], artifact: Artifact, session: str
) -> list[list[str]]:
    if cfg.operation == "image_load":
        return [[cfg.engine, "load", "-i", artifact.archive]]
    if cfg.operation == "image_remove":
        return [[cfg.engine, "image", "rm", artifact.image]]
    if cfg.operation == "create":
        return _create_commands(cfg, names, scopes, artifact, session)
    command_name = "rm" if cfg.operation == "container_remove" else cfg.operation
    return [[cfg.engine, command_name, name] for name in names]


def _validate(cfg: Config, names: list[str], artifact: Artifact, session: str) -> None:
    if cfg.operation == "image_load":
        command([cfg.engine, "image", "inspect", artifact.image])
    elif cfg.operation == "image_remove":
        if image_exists(cfg.engine, artifact.image):
            raise RuntimeError("image remains after image_remove")
    elif cfg.operation == "create":
        objects = inspect_containers(cfg.engine, names)
        if len(objects) != cfg.n_containers or any(obj["State"].get("Running") for obj in objects):
            raise RuntimeError("create did not leave the expected stopped containers")
    elif cfg.operation == "start":
        objects = inspect_containers(cfg.engine, names)
        if any(not obj["State"].get("Running") or obj["State"].get("OOMKilled") for obj in objects):
            raise RuntimeError("start did not leave every container running without OOM")
    elif cfg.operation == "stop":
        objects = inspect_containers(cfg.engine, names)
        if any(obj["State"].get("Running") or obj["State"].get("OOMKilled") for obj in objects):
            raise RuntimeError("stop left a running or OOM-killed container")
    elif cfg.operation == "container_remove":
        remaining = set(_owned_containers(cfg.engine, session))
        if remaining & set(names):
            raise RuntimeError("container remains after container_remove")


def _cleanup_after(
    cfg: Config,
    names: list[str],
    artifact: Artifact,
    session: str,
    command_timeout: float,
) -> None:
    if cfg.operation not in {"image_load", "image_remove"}:
        _cleanup_owned(cfg.engine, session, names)
    if cfg.operation in {"image_load", "image_remove"}:
        load_image(cfg.engine, artifact.image, Path(artifact.archive), command_timeout)


def execute_one(
    cfg: Config,
    artifact: Artifact,
    scopes: list[Scope],
    session: str,
    attempt: int,
    warmup: bool,
    baseline_seconds: float,
    interval: float,
    stable_timeout: float,
    command_timeout: float,
    repair_reasons: list[str],
) -> dict[str, Any]:
    token = hashlib.sha256(cfg.id.encode("utf-8")).hexdigest()[:8]
    names = [f"cmv2-{session[:8]}-{token}-{attempt}-{index}" for index in range(cfg.n_containers)]
    selected_scopes = scopes[: cfg.n_containers]
    run_id = f"{cfg.experiment}-{cfg.engine}-{token}-{'w' if warmup else attempt}-{uuid.uuid4().hex[:6]}"
    record: dict[str, Any] = {
        "run_id": run_id,
        "config_id": cfg.id,
        **cfg.to_dict(),
        "source_kind": "new_v2",
        "source_protocol": VERSION,
        "origin_id": f"new:{run_id}",
        "attempt": 0 if warmup else attempt,
        "warmup": warmup,
        "valid": False,
        "repair_reasons": repair_reasons,
        "artifact_sha256": artifact.sha256,
        "artifact": artifact.to_dict(),
        "utc": _utc(),
    }
    try:
        record["external_baseline"] = background_baseline(baseline_seconds)
        record.update(
            _prepare(
                cfg,
                names,
                selected_scopes,
                artifact,
                session,
                command_timeout,
                stable_timeout,
            )
        )
        record["pre_operation_baseline"] = background_baseline(baseline_seconds)
        commands = _measured_commands(cfg, names, selected_scopes, artifact, session)
        tracked_scopes = (
            selected_scopes
            if cfg.operation in {"create", "start", "stop", "container_remove"}
            else []
        )
        keeper_before = [process_cpu(scope.pid) for scope in tracked_scopes]
        daemon_before = dockerd_snapshot() if cfg.engine == "docker" else {}
        processes_before = process_activity_snapshot()
        monitor = Monitor([scope.path for scope in tracked_scopes if scope.path is not None], interval)
        monitor.start()
        started = time.perf_counter_ns()
        try:
            results = batch(commands, cfg.mode, command_timeout)
        finally:
            ended = time.perf_counter_ns()
            monitor.stop()
        keeper_after = [process_cpu(scope.pid) for scope in tracked_scopes]
        daemon_after = dockerd_snapshot() if cfg.engine == "docker" else {}
        processes_after = process_activity_snapshot()
        if any(result["returncode"] or result["timeout"] for result in results):
            raise RuntimeError(f"measured command failed: {results}")
        elapsed = (ended - started) / 1e9
        host_windows = [
            host_delta(before, after)
            for before, after in zip(monitor.rows, monitor.rows[1:])
        ]
        host_cpu_samples = [
            value["host_cpu_percent"]
            for value in host_windows
            if value.get("host_cpu_percent") is not None
        ]
        record.update(
            {
                "elapsed_s": elapsed,
                "throughput_containers_per_s": cfg.n_containers / elapsed if elapsed > 0 else None,
                "commands": results,
                "cli_wait4_cpu_s": sum(result["cli_wait4_cpu_s"] for result in results),
                "cli_wait4_inblock": sum(result.get("cli_wait4_inblock", 0) for result in results),
                "cli_wait4_oublock": sum(result.get("cli_wait4_oublock", 0) for result in results),
                "cli_wait4_minflt": sum(result.get("cli_wait4_minflt", 0) for result in results),
                "cli_wait4_majflt": sum(result.get("cli_wait4_majflt", 0) for result in results),
                "cli_wait4_nvcsw": sum(result.get("cli_wait4_nvcsw", 0) for result in results),
                "cli_wait4_nivcsw": sum(result.get("cli_wait4_nivcsw", 0) for result in results),
                "cli_cpu_scope": "CLI plus descendants accounted by wait4; independent daemons excluded",
                "dockerd_cpu_s": (
                    sum(daemon_after[key] - daemon_before[key] for key in daemon_before)
                    if daemon_before and daemon_before.keys() == daemon_after.keys()
                    else None
                ),
                "dockerd_scope": "all visible local dockerd processes; independent window",
                "host": host_delta(monitor.rows[0], monitor.rows[-1]),
                "host_cpu_percent_mean": (
                    sum(host_cpu_samples) / len(host_cpu_samples) if host_cpu_samples else None
                ),
                "host_cpu_percent_max": max(host_cpu_samples) if host_cpu_samples else None,
                "sample_count": len(monitor.rows),
                "short_resource_window": elapsed < 0.1,
                "host_memory_sampled_mean_bytes": sum(
                    row["memory_used_bytes"] for row in monitor.rows
                )
                / len(monitor.rows),
                "host_memory_sampled_max_bytes": max(
                    row["memory_used_bytes"] for row in monitor.rows
                ),
                "operation_top_processes": process_activity_delta(
                    processes_before, processes_after, limit=10
                ),
                "operation_process_attribution_note": (
                    "Endpoint process deltas include only processes present at both endpoints; "
                    "they are diagnostic and are not used as exhaustive attribution."
                ),
            }
        )
        record["scopes"] = []
        for index, scope in enumerate(tracked_scopes):
            before = monitor.rows[0]["scopes"][index]
            after = monitor.rows[-1]["scopes"][index]
            if keeper_before[index]["identity"] != keeper_after[index]["identity"]:
                raise RuntimeError("scope keeper process changed")
            keeper_cpu = keeper_after[index]["cpu_s"] - keeper_before[index]["cpu_s"]
            io_delta = scope_io_delta(monitor.rows, index, keeper_before[index]["identity"])
            record["scopes"].append(
                {
                    "container": names[index],
                    "cpu_s": after["cpu_s"] - before["cpu_s"],
                    "read_bytes": io_delta["read_bytes"],
                    "write_bytes": io_delta["write_bytes"],
                    "io_available": io_delta["io_available"],
                    "io_basis": io_delta["io_basis"],
                    "keeper_cpu_s": keeper_cpu,
                    "scope": "retained systemd slice including dormant keeper",
                    "memory_sampled_max_including_keeper_bytes": max(
                        row["scopes"][index]["memory_bytes"] for row in monitor.rows
                    ),
                }
            )
            if keeper_cpu > 0:
                raise RuntimeError("scope keeper consumed CPU during the resource window")

        host = record.get("host") or {}
        host_cpu_s = host.get("host_cpu_s")
        container_cpu_s = sum(
            float(item.get("cpu_s") or 0.0) for item in record.get("scopes") or []
        ) if record.get("scopes") else 0.0
        cli_cpu_s = float(record.get("cli_wait4_cpu_s") or 0.0)
        dockerd_cpu_s = float(record.get("dockerd_cpu_s") or 0.0)
        accounted_cpu_s = container_cpu_s + cli_cpu_s + dockerd_cpu_s
        signed_unattributed = (
            float(host_cpu_s) - accounted_cpu_s if host_cpu_s is not None else None
        )
        unattributed = max(0.0, signed_unattributed) if signed_unattributed is not None else None
        unattributed_ratio = (
            unattributed / float(host_cpu_s)
            if unattributed is not None and host_cpu_s is not None and float(host_cpu_s) > 0
            else None
        )
        scope_read = [item.get("read_bytes") for item in record.get("scopes") or []]
        scope_write = [item.get("write_bytes") for item in record.get("scopes") or []]
        container_read = (
            sum(int(value) for value in scope_read)
            if scope_read and all(value is not None for value in scope_read)
            else None
        )
        container_write = (
            sum(int(value) for value in scope_write)
            if scope_write and all(value is not None for value in scope_write)
            else None
        )
        host_read = host.get("disk_read_bytes")
        host_write = host.get("disk_write_bytes")
        record["resource_decomposition"] = {
            "host_cpu_s": host_cpu_s,
            "container_scope_cpu_s": container_cpu_s if record.get("scopes") else None,
            "cli_wait4_cpu_s": cli_cpu_s,
            "dockerd_cpu_s": dockerd_cpu_s if cfg.engine == "docker" else None,
            "accounted_cpu_s": accounted_cpu_s,
            "host_unattributed_cpu_s_signed": signed_unattributed,
            "host_unattributed_cpu_s": unattributed,
            "host_unattributed_cpu_ratio": unattributed_ratio,
            "host_unattributed_cpu_interpretation": (
                "Residual host CPU is an interference/covariate indicator, not exact background-process CPU; "
                "it can include kernel work caused by the experiment and endpoint accounting mismatch."
            ),
            "container_scope_read_bytes": container_read,
            "container_scope_write_bytes": container_write,
            "host_noncontainer_disk_read_bytes": (
                max(0, int(host_read) - container_read)
                if host_read is not None and container_read is not None else None
            ),
            "host_noncontainer_disk_write_bytes": (
                max(0, int(host_write) - container_write)
                if host_write is not None and container_write is not None else None
            ),
            "disk_residual_interpretation": (
                "Host minus container-scope disk I/O includes runtime, filesystem/kernel and unrelated host activity; "
                "use as a covariate, not as exact background I/O."
            ),
        }
        _validate(cfg, names, artifact, session)
        if cfg.operation == "start":
            paths = running_cgroup_paths(cfg.engine, names, selected_scopes)
            record["memory_post_start_bytes"] = [cgroup_read(path)["memory_bytes"] for path in paths]
            record["memory_post_start_delay_s"] = (time.perf_counter_ns() - ended) / 1e9
            record["memory_plateau"] = stable_memory(
                paths, cfg.workload == "active", stable_timeout
            )
            if cfg.experiment == "E3" and not record["memory_plateau"]["observed"]:
                raise RuntimeError("active-memory plateau was not reached")
        record["valid"] = True
    except Exception as exc:
        record["error"] = str(exc)
    finally:
        try:
            _cleanup_after(cfg, names, artifact, session, command_timeout)
        except Exception as exc:
            record["valid"] = False
            record["cleanup_error"] = str(exc)
    return record


def run_experiment(args: argparse.Namespace) -> int:
    project_root = Path(args.project_root).resolve()
    experiment = args.experiment.upper()
    configs = matrix(experiment)
    if args.show_matrix:
        print(json.dumps([cfg.to_dict() for cfg in configs], indent=2, ensure_ascii=False))
        return 0
    preflight = run_preflight(
        project_root,
        args.machine_id,
        args.group_id,
        force=args.force_preflight,
        timeout=args.command_timeout,
    )
    if args.interval is None:
        args.interval = preflight["recommended_sampling_interval_ms"] / 1000
    if experiment in {"E2", "E3"} and not preflight.get("n8_feasible"):
        raise RuntimeError(
            f"{experiment} includes N=8, but E0 did not certify eight running containers"
        )
    manager = ArtifactManager(project_root, args.command_timeout)
    artifacts = manager.all_for_experiment(experiment)
    if experiment == "E4" and "tiny" in artifacts:
        artifacts["canonical"] = artifacts["tiny"]
    output = Path(args.output).resolve() if args.output else project_root / "data" / "v2" / experiment.lower()
    if args.new_session:
        output = output / "sessions" / uuid.uuid4().hex[:12]
    output.mkdir(parents=True, exist_ok=True)
    lock_stream = (output / "campaign.lock").open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        lock_stream.close()
        raise RuntimeError(f"Another process is already using {output}") from exc
    journal, metadata, resuming = initialize_or_resume(
        output,
        project_root,
        experiment,
        configs,
        artifacts,
        args.repetitions,
        args.machine_id,
        args.group_id,
        args,
    )
    migration = json.loads((output / "migration_report.json").read_text(encoding="utf-8"))
    print(f"{'Resuming' if resuming else 'Starting'} {experiment}: {output}")
    print(
        f"Recovered: legacy={migration['totals']['legacy_rows_reused']}, "
        f"fix={migration['totals']['fix_rows_reused']}; "
        f"pending={sum(max(0, args.repetitions - journal.progress(cfg)['valid_measured']) for cfg in configs)}"
    )
    if args.plan_only:
        print(json.dumps(migration, indent=2, ensure_ascii=False))
        lock_stream.close()
        return 0
    pending = [cfg for cfg in configs if journal.progress(cfg)["valid_measured"] < args.repetitions]
    if not pending:
        lock_stream.close()
        print(f"{experiment}: all configurations are complete; no measurement was executed")
        return 0
    profiles = {engine: engine_profile(engine) for engine in ("docker", "podman")}
    for engine, profile in profiles.items():
        if profile["cgroup_driver"] != "systemd":
            raise RuntimeError(f"{engine} must use systemd cgroups")
        atomic_json(output / f"{engine}_info.json", profile["raw"])
        if engine == "docker":
            atomic_json(output / "docker_context.json", profile["context"])

    reason_by_id = {
        entry["config_id"]: entry["repair_reasons"]
        for entry in migration["configurations"]
    }
    session = str(metadata["session"])
    active_scopes: list[Scope] = []
    active_engine: str | None = None
    sudo_session = SudoSession(
        any(cfg.engine == "docker" for cfg in pending)
        or any(not profiles[cfg.engine]["rootless"] and os.geteuid() != 0 for cfg in pending)
        or resuming
    )
    sudo_session.start()
    if resuming:
        for engine in ("docker", "podman"):
            sudo_session.check()
            Scope.cleanup_existing(engine, session, 8, bool(profiles[engine]["rootless"]))
            _cleanup_owned(engine, session)
    def interrupt(_signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt()

    signal.signal(signal.SIGTERM, interrupt)
    try:
        for engine in ("docker", "podman"):
            engine_pending = [cfg for cfg in pending if cfg.engine == engine]
            if not engine_pending:
                continue
            active_engine = engine
            rootless = bool(profiles[engine]["rootless"])
            sudo_session.check()
            Scope.cleanup_existing(engine, session, 8, rootless)
            _cleanup_owned(engine, session)
            scope_count = max(
                [cfg.n_containers for cfg in engine_pending if cfg.operation not in {"image_load", "image_remove"}]
                or [0]
            )
            active_scopes = [Scope(engine, session, index, rootless) for index in range(scope_count)]
            for cfg in [candidate for candidate in configs if candidate.engine == engine]:
                progress = journal.progress(cfg)
                if progress["valid_measured"] >= args.repetitions:
                    print(f"{_config_label(cfg)} | status=complete | action=skipped")
                    continue
                artifact = artifacts[cfg.image_variant]
                load_image(engine, artifact.image, Path(artifact.archive), args.command_timeout)
                if cfg.operation in {"image_load", "image_remove"}:
                    _ensure_no_external_users(engine, artifact.image, session)
                need_warmup = not progress["valid_warmup"]
                valid_count = progress["valid_measured"]
                attempt = progress["next_attempt"]
                failed_attempts = 0
                print(
                    f"{_config_label(cfg)} | starting progress="
                    f"{valid_count}/{args.repetitions}"
                )
                while need_warmup or valid_count < args.repetitions:
                    warmup = need_warmup
                    run_attempt = 0 if warmup else attempt
                    if not warmup and run_attempt > args.repetitions + args.max_invalid:
                        raise RuntimeError(f"Too many invalid attempts for {cfg.id}")
                    record = execute_one(
                        cfg,
                        artifact,
                        active_scopes,
                        session,
                        run_attempt,
                        warmup,
                        args.baseline,
                        args.interval,
                        args.stable_timeout,
                        args.command_timeout,
                        reason_by_id.get(cfg.id, []),
                    )
                    journal.append(record)
                    export(journal)
                    journal.write_status(current=cfg, interrupted=not record["valid"])
                    _print_attempt(
                        cfg,
                        record,
                        warmup,
                        run_attempt,
                        valid_count,
                        args.repetitions,
                    )
                    if not record["valid"]:
                        failed_attempts += 1
                        if failed_attempts > args.max_invalid:
                            raise RuntimeError(
                                f"Automatic retry limit reached for {_config_label(cfg)}. "
                                "All completed attempts remain checkpointed."
                            )
                        print(
                            f"Automatic recovery: retrying the same configuration "
                            f"({failed_attempts}/{args.max_invalid})."
                        )
                    if warmup:
                        if record["valid"]:
                            need_warmup = False
                    else:
                        if record["valid"]:
                            valid_count += 1
                        attempt += 1
                export(journal)
                journal.write_status(current=cfg)
                print(
                    f"{_config_label(cfg)} | status=complete | "
                    f"valid repetitions={valid_count}/{args.repetitions}"
                )
            for scope in active_scopes:
                scope.close()
            active_scopes = []
            _cleanup_owned(engine, session)
    except KeyboardInterrupt:
        print("Interrupted: all completed attempts remain saved", file=sys.stderr)
        return_code = 130
    finally:
        if active_engine:
            _cleanup_owned(active_engine, session)
        for scope in active_scopes:
            scope.close()
        sudo_session.close()
        export(journal)
        complete = all(
            journal.progress(cfg)["valid_measured"] >= args.repetitions for cfg in configs
        )
        journal.write_status(interrupted=not complete)
    if not complete:
        lock_stream.close()
        return return_code if "return_code" in locals() else 1
    print(f"{experiment} complete: {output}")
    lock_stream.close()
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="Corrected, resumable Linux E0--E4 container experiments",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    result.add_argument("experiment", choices=("E0", "E1", "E2", "E3", "E4"))
    result.add_argument("--project-root", default=".")
    result.add_argument("--output")
    result.add_argument("--machine-id", default=os.getenv("MACHINE_ID", "M01"))
    result.add_argument("--group-id", default=os.getenv("GROUP_ID", "G1"))
    result.add_argument("--repetitions", type=int, default=30)
    result.add_argument("--baseline", type=float, default=3.0)
    result.add_argument(
        "--interval",
        type=float,
        default=0.02,
        help="Corrected resource-window sampling interval in seconds",
    )
    result.add_argument("--stable-timeout", type=float, default=30.0)
    result.add_argument("--command-timeout", type=float, default=300.0)
    result.add_argument("--max-invalid", type=int, default=5)
    result.add_argument("--new-session", action="store_true")
    result.add_argument("--plan-only", action="store_true")
    result.add_argument("--show-matrix", action="store_true")
    result.add_argument("--force-preflight", action="store_true")
    result.add_argument(
        "--verbose",
        action="store_true",
        help="print complete JSON diagnostics in addition to concise progress messages",
    )
    return result


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 10):
        raise SystemExit("Python 3.10 or newer is required")
    args = parser().parse_args(argv)
    if args.repetitions < 2:
        raise SystemExit("--repetitions must be at least 2")
    if args.baseline <= 0 or args.stable_timeout <= 0 or args.command_timeout <= 0:
        raise SystemExit("time parameters must be positive")
    project_root = Path(args.project_root).resolve()
    if args.experiment == "E0":
        result = run_preflight(
            project_root,
            args.machine_id,
            args.group_id,
            force=args.force_preflight,
            timeout=args.command_timeout,
        )
        if args.verbose:
            print(json.dumps(result, indent=2, ensure_ascii=False))
        else:
            print(
                "E0 preflight complete | "
                f"decision={result['decision']} | "
                f"machine={result['machine_id']} | group={result['group_id']} | "
                f"Docker cgroup={result['engine_profiles']['docker']['cgroup_driver']} | "
                f"Podman cgroup={result['engine_profiles']['podman']['cgroup_driver']} | "
                f"N=8 feasible={str(result['n8_feasible']).lower()} | "
                f"details={project_root / 'data' / 'v2' / 'e0' / 'preflight.json'}"
            )
        return 0
    return run_experiment(args)


if __name__ == "__main__":
    raise SystemExit(main())
