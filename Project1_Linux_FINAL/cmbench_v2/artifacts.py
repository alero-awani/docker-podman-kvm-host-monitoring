from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import shutil
import statistics
import tarfile
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore
except ModuleNotFoundError:
    psutil = None  # type: ignore

from . import VERSION
from .metrics import command
from .model import E4_VARIANTS, atomic_csv, atomic_json, sha256_file


CANONICAL_FOLDER = "Canonical_Shared_Container_Projects_1_2_3_Final"
CANONICAL_IMAGE = "cmbench:1.0"


@dataclass(frozen=True)
class Artifact:
    variant: str
    image: str
    archive: str
    sha256: str
    target_size_mib: int | None
    payload_layers: int
    actual_size_bytes: int | None
    total_layers: int | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def verify_canonical_source(canonical: Path) -> dict[str, str]:
    required = ("Dockerfile", "worker.py", "SHA256SUMS.txt", "README.md", "CONTAINER_SPEC.md")
    missing = [name for name in required if not (canonical / name).is_file()]
    if missing:
        raise RuntimeError(f"Missing canonical source files in {canonical}: {', '.join(missing)}")
    manifest = canonical / "SHA256SUMS.txt"
    expected: dict[str, str] = {}
    for line_number, raw_line in enumerate(
        manifest.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            raise RuntimeError(
                f"Malformed line {line_number} in {manifest}: {raw_line!r}"
            )
        digest, name = parts
        digest = digest.lower()
        name = name.lstrip("*").strip()
        if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
            raise RuntimeError(
                f"Invalid SHA-256 on line {line_number} in {manifest}: {digest!r}"
            )
        if not name:
            raise RuntimeError(f"Missing filename on line {line_number} in {manifest}")
        previous = expected.get(name)
        if previous is not None and previous != digest:
            raise RuntimeError(f"Conflicting SHA-256 entries for {name!r} in {manifest}")
        expected[name] = digest
    for name in ("Dockerfile", "worker.py"):
        if name not in expected:
            raise RuntimeError(f"Missing SHA-256 entry for {name} in {manifest}")
        if expected[name] != sha256_file(canonical / name).lower():
            raise RuntimeError(f"Canonical source hash mismatch: {canonical / name}")
    return expected


def archive_has_tag(archive: Path, image: str) -> bool:
    try:
        with tarfile.open(archive) as bundle:
            member = bundle.extractfile("manifest.json")
            if member is None:
                return False
            manifest = json.load(member)
    except (OSError, tarfile.TarError, KeyError, json.JSONDecodeError):
        return False
    return any(image in (entry.get("RepoTags") or []) for entry in manifest)


def _write_sha_sidecar(archive: Path, digest: str) -> None:
    sidecar = archive.with_name(archive.name + ".sha256")
    temporary = sidecar.with_name(sidecar.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(f"{digest}  {archive.name}\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(sidecar)


def image_exists(engine: str, image: str) -> bool:
    import subprocess

    return subprocess.run(
        [engine, "image", "inspect", image], capture_output=True, text=True
    ).returncode == 0


def remove_image(engine: str, image: str) -> None:
    import subprocess

    subprocess.run([engine, "image", "rm", "-f", image], capture_output=True, text=True)


def load_image(engine: str, image: str, archive: Path, timeout: float = 300) -> None:
    command([engine, "load", "-i", str(archive)], timeout=timeout)
    command([engine, "image", "inspect", image], timeout=timeout)


def docker_image_properties(image: str) -> tuple[int | None, int | None]:
    size_text = command(["docker", "image", "inspect", "-f", "{{.Size}}", image])
    layers_text = command(
        ["docker", "image", "inspect", "-f", "{{len .RootFS.Layers}}", image],
        check=False,
    )
    try:
        size = int(size_text)
    except ValueError:
        size = None
    try:
        layers = int(layers_text)
    except ValueError:
        layers = None
    return size, layers


class ArtifactManager:
    def __init__(self, project_root: Path, timeout: float = 300):
        self.project_root = project_root
        self.canonical = project_root / CANONICAL_FOLDER
        self.artifacts = project_root / "artifacts"
        self.archive = self.artifacts / "cmbench-native.tar"
        self.timeout = timeout
        self.artifacts.mkdir(parents=True, exist_ok=True)
        verify_canonical_source(self.canonical)

    def ensure_canonical(self, load_engines: bool = True) -> Artifact:
        if self.archive.is_file():
            digest = sha256_file(self.archive)
            sidecar = self.archive.with_name(self.archive.name + ".sha256")
            if sidecar.is_file():
                fields = sidecar.read_text(encoding="utf-8").split()
                if not fields:
                    raise RuntimeError(f"Empty archive checksum file: {sidecar}")
                expected = fields[0]
                if expected != digest:
                    raise RuntimeError(
                        f"Archive checksum mismatch: {self.archive}. It was not overwritten."
                    )
            if not archive_has_tag(self.archive, CANONICAL_IMAGE):
                raise RuntimeError(
                    f"Existing archive does not contain {CANONICAL_IMAGE}: {self.archive}"
                )
            _write_sha_sidecar(self.archive, digest)
        else:
            if shutil.which("docker") is None:
                raise RuntimeError("Docker is required to build the canonical archive")
            command(
                ["docker", "build", "-t", CANONICAL_IMAGE, str(self.canonical)],
                timeout=self.timeout,
            )
            partial = self.archive.with_name(self.archive.name + f".partial-{os.getpid()}")
            try:
                command(
                    ["docker", "save", "-o", str(partial), CANONICAL_IMAGE],
                    timeout=self.timeout,
                )
                with partial.open("rb") as stream:
                    os.fsync(stream.fileno())
                partial.replace(self.archive)
            finally:
                if partial.exists():
                    partial.unlink()
            digest = sha256_file(self.archive)
            _write_sha_sidecar(self.archive, digest)
        if load_engines:
            for engine in ("docker", "podman"):
                if shutil.which(engine) is None:
                    raise RuntimeError(f"Required engine not found: {engine}")
                load_image(engine, CANONICAL_IMAGE, self.archive, self.timeout)
        size = layers = None
        if shutil.which("docker") and image_exists("docker", CANONICAL_IMAGE):
            size, layers = docker_image_properties(CANONICAL_IMAGE)
        return Artifact(
            "canonical",
            CANONICAL_IMAGE,
            str(self.archive.resolve()),
            digest,
            None,
            0,
            size,
            layers,
        )

    @staticmethod
    def _split_kib(total_kib: int, layers: int) -> list[int]:
        base, remainder = divmod(total_kib, layers)
        return [base + (1 if index < remainder else 0) for index in range(layers)]

    def ensure_e4_variant(self, variant: dict[str, Any], canonical: Artifact) -> Artifact:
        name = str(variant["name"])
        if name == "tiny":
            return Artifact(
                "tiny",
                canonical.image,
                canonical.archive,
                canonical.sha256,
                None,
                0,
                canonical.actual_size_bytes,
                canonical.total_layers,
            )
        output = self.artifacts / "e4"
        output.mkdir(parents=True, exist_ok=True)
        archive = output / f"{name}.tar"
        image = f"cmbench:e4-{name}"
        if archive.is_file() and archive.stat().st_size > 0:
            digest = sha256_file(archive)
            sidecar = archive.with_name(archive.name + ".sha256")
            if sidecar.is_file():
                fields = sidecar.read_text(encoding="utf-8").split()
                if not fields:
                    raise RuntimeError(f"Empty E4 archive checksum file: {sidecar}")
                if fields[0] != digest:
                    raise RuntimeError(f"E4 archive checksum mismatch: {archive}")
            load_image("docker", image, archive, self.timeout)
        else:
            load_image("docker", canonical.image, Path(canonical.archive), self.timeout)
            base_size, _ = docker_image_properties(canonical.image)
            if base_size is None:
                raise RuntimeError("Docker did not report the canonical image size")
            target_bytes = int(variant["target_size_mib"]) * 1024**2
            layers = int(variant["payload_layers"])
            extra_bytes = max(0, target_bytes - base_size)
            chunks = self._split_kib(max(layers, math.ceil(extra_bytes / 1024)), layers)
            with tempfile.TemporaryDirectory(prefix=f"cmbench-e4-{name}-") as directory:
                dockerfile = Path(directory) / "Dockerfile"
                lines = [f"FROM {canonical.image}", "RUN mkdir -p /opt/cmbench-padding"]
                for index, kib in enumerate(chunks, 1):
                    lines.append(
                        "RUN dd if=/dev/zero "
                        f"of=/opt/cmbench-padding/payload_{index:02d}.bin "
                        f"bs=1024 count={kib} status=none && sync"
                    )
                dockerfile.write_text("\n".join(lines) + "\n", encoding="utf-8")
                command(
                    ["docker", "build", "--no-cache", "-t", image, directory],
                    timeout=self.timeout,
                )
            partial = archive.with_name(archive.name + f".partial-{os.getpid()}")
            try:
                command(["docker", "save", "-o", str(partial), image], timeout=self.timeout)
                with partial.open("rb") as stream:
                    os.fsync(stream.fileno())
                partial.replace(archive)
            finally:
                if partial.exists():
                    partial.unlink()
        digest = sha256_file(archive)
        _write_sha_sidecar(archive, digest)
        size, total_layers = docker_image_properties(image)
        for engine in ("docker", "podman"):
            load_image(engine, image, archive, self.timeout)
        return Artifact(
            name,
            image,
            str(archive.resolve()),
            digest,
            int(variant["target_size_mib"]),
            int(variant["payload_layers"]),
            size,
            total_layers,
        )

    def all_for_experiment(self, experiment: str) -> dict[str, Artifact]:
        canonical = self.ensure_canonical(load_engines=True)
        if experiment != "E4":
            return {"canonical": canonical}
        result: dict[str, Artifact] = {}
        for variant in E4_VARIANTS:
            artifact = self.ensure_e4_variant(variant, canonical)
            result[artifact.variant] = artifact
        return result


def engine_profile(engine: str, timeout: float = 60) -> dict[str, Any]:
    raw = command([engine, "info", "--format", "{{json .}}"], timeout=timeout)
    parsed = json.loads(raw)
    if engine == "docker":
        rootless = any("rootless" in str(item).lower() for item in parsed.get("SecurityOptions", []))
        driver = parsed.get("CgroupDriver")
        if rootless:
            raise RuntimeError("Rootless Docker is not supported by this corrected protocol")
        context_raw = command(["docker", "context", "inspect"], timeout=timeout)
        context = json.loads(context_raw)[0]
        endpoint = context["Endpoints"]["docker"]["Host"]
        if os.getenv("DOCKER_HOST") and not os.getenv("DOCKER_HOST", "").startswith("unix://"):
            raise RuntimeError("Remote Docker is not supported")
        if not endpoint.startswith("unix://"):
            raise RuntimeError("Remote Docker context is not supported")
        return {
            "engine": engine,
            "rootless": False,
            "cgroup_driver": driver,
            "raw": parsed,
            "context": context,
        }
    host = parsed.get("host", {})
    if host.get("serviceIsRemote"):
        raise RuntimeError("Remote Podman is not supported")
    return {
        "engine": engine,
        "rootless": bool(host.get("security", {}).get("rootless", False)),
        "cgroup_driver": host.get("cgroupManager"),
        "raw": parsed,
    }


def _cleanup_labeled(engine: str, label: str) -> None:
    ids = command(
        [engine, "ps", "-a", "--filter", f"label={label}", "--format", "{{.ID}}"],
        check=False,
    ).splitlines()
    if ids:
        command([engine, "rm", "-f"] + ids, check=False)


def smoke_test(engine: str, image: str, session: str, n: int = 8) -> dict[str, Any]:
    label = f"cmbench.e0={session}"
    names: list[str] = []
    try:
        for workload in (("idle",), ("active", "96")):
            name = f"cmbench-e0-{engine}-{workload[0]}-{session}"
            names.append(name)
            command([engine, "run", "-d", "--name", name, "--label", label, image, *workload])
            state = command([engine, "inspect", "-f", "{{.State.Running}}", name])
            if state.lower() != "true":
                raise RuntimeError(f"{engine} smoke container did not reach running state")
            command([engine, "rm", "-f", name])
            names.remove(name)
        for index in range(n):
            name = f"cmbench-e0-{engine}-n{n}-{session}-{index}"
            names.append(name)
            command([engine, "run", "-d", "--name", name, "--label", label, image, "idle"])
        running = command(
            [engine, "ps", "--filter", f"label={label}", "--format", "{{.ID}}"]
        ).splitlines()
        return {"ok": len(running) == n, "n_requested": n, "n_running": len(running)}
    finally:
        _cleanup_labeled(engine, label)


def _find_reusable_preflight(
    project_root: Path, archive_sha: str, machine_id: str, group_id: str
) -> tuple[Path | None, dict[str, Any] | None]:
    candidates = (
        project_root / "data" / "v2" / "e0" / "preflight.json",
        project_root / "data" / "e0" / "e0_validation.json",
        project_root / "data" / "e2" / "e2_preflight.json",
        project_root / "data" / "e3" / "e3_preflight.json",
        project_root / "data" / "e1" / "e1_preflight.json",
        project_root / "data" / "e4" / "e4_preflight.json",
    )
    for path in candidates:
        if not path.is_file():
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if (
            value.get("archive_sha256") == archive_sha
            and value.get("machine_id", machine_id) == machine_id
            and value.get("group_id", group_id) == group_id
            and value.get("context", "linux") == "linux"
        ):
            return path, value
    return None, None


def run_preflight(
    project_root: Path,
    machine_id: str,
    group_id: str,
    force: bool = False,
    timeout: float = 300,
) -> dict[str, Any]:
    if psutil is None:
        raise RuntimeError(
            "Python package psutil is required. Install it with: sudo apt install python3-psutil"
        )
    if platform.system() != "Linux":
        raise RuntimeError("These scripts require a native Linux host")
    if not Path("/sys/fs/cgroup/cgroup.controllers").is_file():
        raise RuntimeError("cgroup v2 is required")
    for executable in ("python3", "docker", "podman", "systemctl", "systemd-run", "sudo"):
        if shutil.which(executable) is None:
            raise RuntimeError(f"Required executable not found: {executable}")
    profiles = {engine: engine_profile(engine) for engine in ("docker", "podman")}
    for engine, profile in profiles.items():
        if profile["cgroup_driver"] != "systemd":
            raise RuntimeError(
                f"{engine} must use the systemd cgroup manager; found {profile['cgroup_driver']!r}"
            )
    manager = ArtifactManager(project_root, timeout)
    canonical = manager.ensure_canonical(load_engines=True)
    old_path, old = _find_reusable_preflight(
        project_root, canonical.sha256, machine_id, group_id
    )
    session = uuid.uuid4().hex[:8]
    if old is not None and not force:
        old_observer = old.get("observer") if isinstance(old.get("observer"), dict) else {}
        observer = {
            "mean_seconds": old_observer.get(
                "mean_seconds", old.get("psutil_probe_mean_seconds")
            ),
            "p95_seconds": old_observer.get(
                "p95_seconds", old.get("psutil_probe_p95_seconds")
            ),
            "ratio_vs_100ms": old_observer.get(
                "ratio_vs_100ms", old.get("psutil_overhead_ratio_vs_100ms")
            ),
            "recommended_sampling_interval_ms": old_observer.get(
                "recommended_sampling_interval_ms",
                old.get("recommended_sampling_interval_ms", 100),
            ),
            "reused": True,
            "source": str(old_path),
        }
        old_smoke = old.get("smoke") if isinstance(old.get("smoke"), dict) else None
        old_n8 = (
            old_smoke.get("n8_feasible")
            if old_smoke is not None
            else old.get("n8_feasible", old.get("n8_active_feasible"))
        )
        if old_n8 is None:
            smoke = {
                engine: smoke_test(engine, canonical.image, session, 8)
                for engine in ("docker", "podman")
            }
            smoke["n8_feasible"] = all(value["ok"] for value in smoke.values())
            smoke["reused"] = False
        else:
            smoke = old_smoke or {"reused": True, "n8_feasible": bool(old_n8)}
    else:
        durations: list[float] = []
        for _ in range(100):
            started = time.perf_counter()
            psutil.cpu_percent(interval=None)
            psutil.virtual_memory()
            psutil.disk_io_counters()
            psutil.net_io_counters()
            durations.append(time.perf_counter() - started)
            time.sleep(0.1)
        mean = statistics.mean(durations)
        p95 = sorted(durations)[int(0.95 * (len(durations) - 1))]
        ratio = mean / 0.1
        observer = {
            "mean_seconds": mean,
            "p95_seconds": p95,
            "ratio_vs_100ms": ratio,
            "recommended_sampling_interval_ms": 250 if ratio >= 0.10 else 100,
            "reused": False,
        }
        smoke = {
            engine: smoke_test(engine, canonical.image, session, 8)
            for engine in ("docker", "podman")
        }
        smoke["n8_feasible"] = all(value["ok"] for value in smoke.values())
    result = {
        "version": VERSION,
        "ok": True,
        "decision": "eligible_for_campaign",
        "machine_id": machine_id,
        "group_id": group_id,
        "context": "linux",
        "platform": platform.platform(),
        "kernel": platform.release(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "logical_cpus": psutil.cpu_count(logical=True),
        "physical_cpus": psutil.cpu_count(logical=False),
        "ram_total_bytes": psutil.virtual_memory().total,
        "disk_free_bytes": psutil.disk_usage(str(project_root)).free,
        "archive_sha256": canonical.sha256,
        "canonical_artifact": canonical.to_dict(),
        "observer": observer,
        "recommended_sampling_interval_ms": observer["recommended_sampling_interval_ms"],
        "smoke": smoke,
        "n8_feasible": bool(smoke.get("n8_feasible")),
        "engine_profiles": {
            engine: {
                "rootless": profile["rootless"],
                "cgroup_driver": profile["cgroup_driver"],
            }
            for engine, profile in profiles.items()
        },
        "updated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    output = project_root / "data" / "v2" / "e0"
    output.mkdir(parents=True, exist_ok=True)
    atomic_json(output / "preflight.json", result)
    atomic_json(output / "docker_info.json", profiles["docker"]["raw"])
    atomic_json(output / "docker_context.json", profiles["docker"]["context"])
    atomic_json(output / "podman_info.json", profiles["podman"]["raw"])
    atomic_json(output / "status.json", {"complete": True, "ok": True, "version": VERSION})
    host_fields = [
        "machine_id",
        "group_id",
        "context",
        "platform",
        "kernel",
        "architecture",
        "python",
        "logical_cpus",
        "physical_cpus",
        "ram_total_bytes",
        "disk_free_bytes",
        "archive_sha256",
        "n8_feasible",
        "recommended_sampling_interval_ms",
    ]
    atomic_csv(output / "host_environment.csv", [result], host_fields)
    return result
