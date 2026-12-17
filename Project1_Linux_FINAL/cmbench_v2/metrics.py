from __future__ import annotations

import concurrent.futures
import os
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore
except ModuleNotFoundError:
    psutil = None  # type: ignore


CGROUP_ROOT = Path("/sys/fs/cgroup")
CLK_TCK = os.sysconf("SC_CLK_TCK")


def require_psutil() -> Any:
    if psutil is None:
        raise RuntimeError(
            "Python package psutil is required. Install it with: sudo apt install python3-psutil"
        )
    return psutil


def command(argv: list[str], timeout: float = 180, check: bool = True) -> str:
    result = subprocess.run(argv, text=True, capture_output=True, timeout=timeout)
    if check and result.returncode:
        raise RuntimeError(f"{argv!r}: exit {result.returncode}: {result.stderr[-2000:]}")
    return result.stdout.strip()


def counted(argv: list[str], timeout: float = 180) -> dict[str, Any]:
    """Capture CPU of a terminated CLI and waited descendants with wait4."""
    with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
        done = threading.Event()
        timed_out = threading.Event()
        started = time.perf_counter_ns()
        process = subprocess.Popen(
            argv,
            stdout=stdout_file,
            stderr=stderr_file,
            start_new_session=True,
        )

        def watchdog() -> None:
            if not done.wait(timeout):
                timed_out.set()
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        thread = threading.Thread(target=watchdog, daemon=True)
        thread.start()
        try:
            _, status, usage = os.wait4(process.pid, 0)
            ended = time.perf_counter_ns()
            process.returncode = os.waitstatus_to_exitcode(status)
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                _, status, _ = os.wait4(process.pid, 0)
                process.returncode = os.waitstatus_to_exitcode(status)
            except ChildProcessError:
                pass
            raise
        finally:
            done.set()
            thread.join()
        stdout_file.seek(0)
        stderr_file.seek(0)
        return {
            "argv": argv,
            "elapsed_s": (ended - started) / 1e9,
            "returncode": process.returncode,
            "timeout": timed_out.is_set(),
            "cli_wait4_user_s": usage.ru_utime,
            "cli_wait4_system_s": usage.ru_stime,
            "cli_wait4_cpu_s": usage.ru_utime + usage.ru_stime,
            "cli_wait4_inblock": usage.ru_inblock,
            "cli_wait4_oublock": usage.ru_oublock,
            "cli_wait4_minflt": usage.ru_minflt,
            "cli_wait4_majflt": usage.ru_majflt,
            "cli_wait4_nvcsw": usage.ru_nvcsw,
            "cli_wait4_nivcsw": usage.ru_nivcsw,
            "stdout": stdout_file.read().decode(errors="replace")[-2000:],
            "stderr": stderr_file.read().decode(errors="replace")[-2000:],
        }


def batch(commands: list[list[str]], mode: str, timeout: float) -> list[dict[str, Any]]:
    if mode in {"single", "sequential"}:
        return [counted(argv, timeout) for argv in commands]
    if mode != "concurrent":
        raise ValueError(f"Unknown execution mode: {mode}")
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(commands)) as pool:
        return list(pool.map(lambda argv: counted(argv, timeout), commands))


def process_cpu(pid: int) -> dict[str, Any]:
    fields = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
    return {
        "identity": (pid, int(fields[19])),
        "cpu_s": (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"),
    }


def dockerd_snapshot() -> dict[str, float]:
    result: dict[str, float] = {}
    for process_dir in Path("/proc").iterdir():
        if not process_dir.name.isdigit():
            continue
        try:
            if (process_dir / "comm").read_text(encoding="utf-8").strip() == "dockerd":
                value = process_cpu(int(process_dir.name))
                result[str(value["identity"])] = value["cpu_s"]
        except (FileNotFoundError, ProcessLookupError, PermissionError, IndexError, ValueError):
            continue
    return result


def key_values(path: os.PathLike[str] | str) -> dict[str, int]:
    return {
        key: int(value)
        for key, value in (line.split() for line in Path(path).read_text(encoding="utf-8").splitlines())
    }


def process_io_snapshot(cgroup_path: Path) -> dict[str, dict[str, int]]:
    result: dict[str, dict[str, int]] = {}
    try:
        process_files = list(cgroup_path.rglob("cgroup.procs"))
    except (FileNotFoundError, PermissionError):
        return result
    for process_file in process_files:
        try:
            pids = {int(value) for value in process_file.read_text(encoding="utf-8").split()}
        except (FileNotFoundError, PermissionError, ValueError):
            continue
        for pid in pids:
            try:
                proc = Path("/proc") / str(pid)
                fields = (proc / "stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()
                identity = f"{pid}:{int(fields[19])}"
                values: dict[str, int] = {}
                for line in (proc / "io").read_text(encoding="utf-8").splitlines():
                    key, _, value = line.partition(":")
                    if key in {"read_bytes", "write_bytes"}:
                        values[key] = int(value.strip())
                if {"read_bytes", "write_bytes"} <= values.keys():
                    result[identity] = values
            except (FileNotFoundError, ProcessLookupError, PermissionError, ValueError, IndexError):
                continue
    return result


def cgroup_read(path: os.PathLike[str] | str, include_process_io: bool = False) -> dict[str, Any]:
    cgroup = Path(path)
    cpu = key_values(cgroup / "cpu.stat")["usage_usec"] / 1e6
    memory = int((cgroup / "memory.current").read_text(encoding="utf-8"))
    io_path = cgroup / "io.stat"
    if io_path.is_file():
        io = {"rbytes": 0, "wbytes": 0}
        for line in io_path.read_text(encoding="utf-8").splitlines():
            for token in line.split()[1:]:
                key, _, value = token.partition("=")
                if key in io:
                    io[key] += int(value)
        return {
            "cpu_s": cpu,
            "memory_bytes": memory,
            **io,
            "io_available": True,
            "io_basis": "cgroup_v2_io.stat",
            "proc_io": None,
        }
    return {
        "cpu_s": cpu,
        "memory_bytes": memory,
        "rbytes": None,
        "wbytes": None,
        "io_available": False,
        "io_basis": "proc_pid_io_fallback" if include_process_io else None,
        "proc_io": process_io_snapshot(cgroup) if include_process_io else None,
    }


def scope_io_delta(
    monitor_rows: list[dict[str, Any]], index: int, keeper_identity: tuple[int, int]
) -> dict[str, Any]:
    samples = [row["scopes"][index] for row in monitor_rows]
    if all(sample.get("io_available") for sample in samples):
        return {
            "read_bytes": samples[-1]["rbytes"] - samples[0]["rbytes"],
            "write_bytes": samples[-1]["wbytes"] - samples[0]["wbytes"],
            "io_available": True,
            "io_basis": "cgroup_v2_io.stat",
        }
    keeper_key = f"{keeper_identity[0]}:{keeper_identity[1]}"
    histories: dict[str, list[dict[str, int]]] = {}
    for sample in samples:
        for identity, values in (sample.get("proc_io") or {}).items():
            if identity != keeper_key:
                histories.setdefault(identity, []).append(values)
    if not histories:
        return {
            "read_bytes": None,
            "write_bytes": None,
            "io_available": False,
            "io_basis": "unavailable: no io.stat and no container PID observed",
        }
    totals = {"read_bytes": 0, "write_bytes": 0}
    first_sample = samples[0].get("proc_io") or {}
    for identity, values in histories.items():
        for metric in totals:
            initial = first_sample.get(identity, {}).get(metric, 0)
            totals[metric] += max(value[metric] for value in values) - initial
    return {
        **totals,
        "io_available": True,
        "io_basis": "proc_pid_io high-water fallback; may miss sub-interval processes",
    }


def _counter(counter: Any, field: str) -> int | None:
    return int(getattr(counter, field)) if counter is not None else None


def host_snapshot(scope_paths: list[Path] | None = None) -> dict[str, Any]:
    require_psutil()
    cpu_fields = list(
        map(int, Path("/proc/stat").read_text(encoding="utf-8").splitlines()[0].split()[1:])
    )
    total = sum(cpu_fields[:8])
    idle = cpu_fields[3] + cpu_fields[4]
    memory = {
        key: int(value.split()[0]) * 1024
        for key, value in (
            line.split(":", 1)
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines()
        )
    }
    vmstat = key_values("/proc/vmstat")
    page = os.sysconf("SC_PAGE_SIZE")
    stat_lines = Path("/proc/stat").read_text(encoding="utf-8").splitlines()
    stat_counters: dict[str, int] = {}
    for line in stat_lines[1:]:
        parts = line.split()
        if parts and parts[0] in {"ctxt", "intr", "softirq"}:
            stat_counters[parts[0]] = int(parts[1])
    disk = psutil.disk_io_counters()
    network = psutil.net_io_counters()
    result = {
        "time_ns": time.perf_counter_ns(),
        "cpu_total_ticks": total,
        "cpu_idle_ticks": idle,
        "memory_used_bytes": memory["MemTotal"] - memory["MemAvailable"],
        "memory_available_bytes": memory["MemAvailable"],
        "swap_used_bytes": memory["SwapTotal"] - memory["SwapFree"],
        "swap_in_bytes": vmstat["pswpin"] * page,
        "swap_out_bytes": vmstat["pswpout"] * page,
        "load1": os.getloadavg()[0],
        "disk_read_bytes": _counter(disk, "read_bytes"),
        "disk_write_bytes": _counter(disk, "write_bytes"),
        "net_sent_bytes": _counter(network, "bytes_sent"),
        "net_recv_bytes": _counter(network, "bytes_recv"),
        "disk_read_count": _counter(disk, "read_count"),
        "disk_write_count": _counter(disk, "write_count"),
        "disk_busy_time_ms": _counter(disk, "busy_time"),
        "context_switches": stat_counters.get("ctxt"),
        "interrupts": stat_counters.get("intr"),
        "soft_interrupts": stat_counters.get("softirq"),
        "page_faults": vmstat.get("pgfault"),
        "major_page_faults": vmstat.get("pgmajfault"),
    }
    result["scopes"] = [cgroup_read(path, include_process_io=True) for path in scope_paths or []]
    return result


def _delta(after: int | None, before: int | None) -> int | None:
    return after - before if after is not None and before is not None else None


def host_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    ticks = after["cpu_total_ticks"] - before["cpu_total_ticks"]
    idle = after["cpu_idle_ticks"] - before["cpu_idle_ticks"]
    window = (after["time_ns"] - before["time_ns"]) / 1e9
    busy_ticks = max(0, ticks - idle)
    return {
        "host_cpu_percent": 100 * (1 - idle / ticks) if ticks > 0 else None,
        "host_cpu_ticks": ticks,
        "host_busy_cpu_ticks": busy_ticks,
        "host_cpu_s": busy_ticks / CLK_TCK,
        "host_window_s": window,
        "memory_used_delta_bytes": after["memory_used_bytes"] - before["memory_used_bytes"],
        "swap_in_bytes": after["swap_in_bytes"] - before["swap_in_bytes"],
        "swap_out_bytes": after["swap_out_bytes"] - before["swap_out_bytes"],
        "swap_used_delta_bytes": after["swap_used_bytes"] - before["swap_used_bytes"],
        "disk_read_bytes": _delta(after.get("disk_read_bytes"), before.get("disk_read_bytes")),
        "disk_write_bytes": _delta(after.get("disk_write_bytes"), before.get("disk_write_bytes")),
        "net_sent_bytes": _delta(after.get("net_sent_bytes"), before.get("net_sent_bytes")),
        "net_recv_bytes": _delta(after.get("net_recv_bytes"), before.get("net_recv_bytes")),
        "disk_read_count": _delta(after.get("disk_read_count"), before.get("disk_read_count")),
        "disk_write_count": _delta(after.get("disk_write_count"), before.get("disk_write_count")),
        "disk_busy_time_ms": _delta(after.get("disk_busy_time_ms"), before.get("disk_busy_time_ms")),
        "context_switches": _delta(after.get("context_switches"), before.get("context_switches")),
        "interrupts": _delta(after.get("interrupts"), before.get("interrupts")),
        "soft_interrupts": _delta(after.get("soft_interrupts"), before.get("soft_interrupts")),
        "page_faults": _delta(after.get("page_faults"), before.get("page_faults")),
        "major_page_faults": _delta(after.get("major_page_faults"), before.get("major_page_faults")),
    }


def _process_cpu_snapshot() -> dict[int, tuple[str, float]]:
    require_psutil()
    result: dict[int, tuple[str, float]] = {}
    for process in psutil.process_iter(["pid", "name", "cpu_times"]):
        try:
            times = process.info.get("cpu_times")
            if times is not None:
                result[int(process.info["pid"])] = (
                    process.info.get("name") or "?",
                    float(times.user) + float(times.system),
                )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return result


def process_activity_snapshot() -> dict[str, dict[str, Any]]:
    """Endpoint snapshot for diagnosing host-side concurrent activity.

    Only processes present at both endpoints can contribute a reliable delta.
    This is diagnostic context, not an exhaustive attribution mechanism.
    """
    require_psutil()
    result: dict[str, dict[str, Any]] = {}
    for process in psutil.process_iter(["pid", "name", "create_time", "cpu_times", "io_counters"]):
        try:
            times = process.info.get("cpu_times")
            if times is None:
                continue
            identity = f"{int(process.info['pid'])}:{float(process.info.get('create_time') or 0):.6f}"
            io = process.info.get("io_counters")
            result[identity] = {
                "pid": int(process.info["pid"]),
                "name": process.info.get("name") or "?",
                "cpu_s": float(times.user) + float(times.system),
                "read_bytes": int(getattr(io, "read_bytes", 0)) if io is not None else None,
                "write_bytes": int(getattr(io, "write_bytes", 0)) if io is not None else None,
            }
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
            continue
    return result


def process_activity_delta(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]], limit: int = 10
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for identity, current in after.items():
        previous = before.get(identity)
        if previous is None:
            continue
        cpu_s = max(0.0, float(current["cpu_s"]) - float(previous["cpu_s"]))
        read_bytes = (
            max(0, int(current["read_bytes"]) - int(previous["read_bytes"]))
            if current.get("read_bytes") is not None and previous.get("read_bytes") is not None
            else None
        )
        write_bytes = (
            max(0, int(current["write_bytes"]) - int(previous["write_bytes"]))
            if current.get("write_bytes") is not None and previous.get("write_bytes") is not None
            else None
        )
        if cpu_s > 0 or (read_bytes or 0) > 0 or (write_bytes or 0) > 0:
            rows.append({
                "pid": current["pid"],
                "name": current["name"],
                "cpu_s": cpu_s,
                "read_bytes": read_bytes,
                "write_bytes": write_bytes,
            })
    rows.sort(key=lambda row: (row["cpu_s"], row.get("read_bytes") or 0, row.get("write_bytes") or 0), reverse=True)
    return rows[: max(1, int(limit))]


def background_baseline(duration: float = 3.0) -> dict[str, Any]:
    require_psutil()
    duration = max(1.0, float(duration))
    process_before = _process_cpu_snapshot()
    process_count_before = len(psutil.pids())
    before = host_snapshot()
    cpu_values: list[float] = []
    memory_values: list[int] = []
    psutil.cpu_percent(interval=None)
    deadline = time.monotonic() + duration
    while time.monotonic() < deadline:
        time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
        cpu_values.append(psutil.cpu_percent(interval=None))
        memory_values.append(psutil.virtual_memory().used)
    after = host_snapshot()
    process_after = _process_cpu_snapshot()
    process_count_after = len(psutil.pids())
    elapsed = max(1e-9, (after["time_ns"] - before["time_ns"]) / 1e9)
    delta = host_delta(before, after)
    cpu_mean = statistics.mean(cpu_values) if cpu_values else delta["host_cpu_percent"]
    memory_mean = statistics.mean(memory_values) / 1024**2 if memory_values else None
    load_ratio = after["load1"] / max(1, psutil.cpu_count(logical=True) or 1)
    if cpu_mean is None:
        host_state = "unknown"
    elif cpu_mean >= 60 or load_ratio >= 1:
        host_state = "high"
    elif cpu_mean >= 25 or load_ratio >= 0.5:
        host_state = "medium"
    else:
        host_state = "low"
    top: list[tuple[float, str, int]] = []
    for pid, (name, current) in process_after.items():
        previous = process_before.get(pid)
        if previous is None:
            continue
        cpu_delta = max(0.0, current - previous[1])
        if cpu_delta:
            top.append((100 * cpu_delta / elapsed, name, pid))
    top.sort(reverse=True)
    return {
        "baseline_duration_s": elapsed,
        "baseline_cpu_percent": cpu_mean,
        "baseline_memory_used_mb": memory_mean,
        "baseline_load1": after["load1"],
        "baseline_load_ratio": load_ratio,
        "baseline_swap_used_mb": after["swap_used_bytes"] / 1024**2,
        "baseline_swap_sin_delta_bytes": delta["swap_in_bytes"],
        "baseline_swap_sout_delta_bytes": delta["swap_out_bytes"],
        "baseline_disk_read_bytes_per_s": delta["disk_read_bytes"] / elapsed if delta["disk_read_bytes"] is not None else None,
        "baseline_disk_write_bytes_per_s": delta["disk_write_bytes"] / elapsed if delta["disk_write_bytes"] is not None else None,
        "baseline_net_sent_bytes_per_s": delta["net_sent_bytes"] / elapsed if delta["net_sent_bytes"] is not None else None,
        "baseline_net_recv_bytes_per_s": delta["net_recv_bytes"] / elapsed if delta["net_recv_bytes"] is not None else None,
        "baseline_host_cpu_s": delta.get("host_cpu_s"),
        "baseline_context_switches_per_s": delta["context_switches"] / elapsed if delta.get("context_switches") is not None else None,
        "baseline_page_faults_per_s": delta["page_faults"] / elapsed if delta.get("page_faults") is not None else None,
        "baseline_major_page_faults_per_s": delta["major_page_faults"] / elapsed if delta.get("major_page_faults") is not None else None,
        "baseline_disk_busy_time_ms_per_s": delta["disk_busy_time_ms"] / elapsed if delta.get("disk_busy_time_ms") is not None else None,
        "baseline_process_count": round((process_count_before + process_count_after) / 2),
        "baseline_top_processes": ";".join(
            f"{name}[{pid}]={percent:.1f}%" for percent, name, pid in top[:5]
        ),
        "host_state": host_state,
    }


class Monitor:
    def __init__(self, scope_paths: list[Path], interval: float):
        self.scope_paths = scope_paths
        self.interval = interval
        self.rows: list[dict[str, Any]] = []
        self.done = threading.Event()
        self.errors: list[str] = []
        self.thread: threading.Thread | None = None

    def sample(self) -> None:
        self.rows.append(host_snapshot(self.scope_paths))

    def _loop(self) -> None:
        while not self.done.wait(self.interval):
            try:
                self.sample()
            except Exception as exc:  # recorded and raised by stop
                self.errors.append(str(exc))
                return

    def start(self) -> None:
        self.sample()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.done.set()
        if self.thread is not None:
            self.thread.join()
        self.sample()
        if self.errors:
            raise RuntimeError("monitor: " + "; ".join(self.errors))


class SudoSession:
    """Authenticate once; all later privileged calls are noninteractive."""

    def __init__(self, needed: bool):
        self.needed = needed and os.geteuid() != 0
        self.done = threading.Event()
        self.failed = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        if not self.needed or self.thread is not None:
            return
        subprocess.run(
            ["sudo", "-p", "[sudo] Password required once: ", "-v"],
            check=True,
        )

        def keepalive() -> None:
            while not self.done.wait(60):
                try:
                    result = subprocess.run(["sudo", "-n", "-v"], capture_output=True, timeout=5)
                    if result.returncode:
                        self.failed.set()
                        return
                except Exception:
                    self.failed.set()
                    return

        self.thread = threading.Thread(target=keepalive, daemon=True)
        self.thread.start()

    def check(self) -> None:
        if not self.needed:
            return
        if self.failed.is_set():
            raise RuntimeError("sudo expired; run the same script again to resume")
        result = subprocess.run(["sudo", "-n", "-v"], capture_output=True, timeout=5)
        if result.returncode:
            raise RuntimeError("sudo is unavailable; run the same script again to resume")

    def close(self) -> None:
        self.done.set()
        if self.thread is not None:
            self.thread.join(timeout=6)


class Scope:
    """Retained systemd slice used to read CPU/I/O after container stop."""

    def __init__(self, engine: str, session: str, index: int, rootless: bool):
        self.engine = engine
        self.rootless = rootless
        compact = "".join(ch for ch in session if ch.isalnum())[:12]
        self.slice = f"cmv2{compact}{engine}{index}.slice"
        self.unit = f"cmv2{compact}{engine}{index}.service"
        self.prefix = [] if rootless or os.geteuid() == 0 else ["sudo", "-n"]
        self.control = self.prefix + ["systemctl"] + (["--user"] if rootless else [])
        runner = self.prefix + ["systemd-run"] + (["--user"] if rootless else [])
        self.path: Path | None = None
        self.pid = 0
        try:
            command(
                runner
                + [
                    "--quiet",
                    "--unit",
                    self.unit,
                    "--slice",
                    self.slice,
                    "--property=CPUAccounting=yes",
                    "--property=MemoryAccounting=yes",
                    "--property=IOAccounting=yes",
                    "/usr/bin/sleep",
                    "infinity",
                ]
            )
            relative = command(
                self.control + ["show", self.slice, "--property=ControlGroup", "--value"]
            ).lstrip("/")
            self.path = CGROUP_ROOT / relative
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    self.pid = int(
                        command(self.control + ["show", self.unit, "--property=MainPID", "--value"])
                    )
                    cgroup_read(self.path)
                    if self.pid > 0:
                        break
                except (FileNotFoundError, ValueError):
                    pass
                time.sleep(0.1)
            if self.pid <= 0 or self.path is None:
                raise RuntimeError("systemd scope keeper did not start")
            cgroup_read(self.path)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        control = getattr(self, "control", None)
        if not control:
            return
        try:
            subprocess.run(
                control + ["kill", "--kill-whom=all", "--signal=KILL", self.unit],
                capture_output=True,
                timeout=5,
            )
        except Exception as exc:
            print(f"Cleanup warning {self.unit}: {exc}", file=sys.stderr)
        for name in (self.unit, self.slice):
            try:
                subprocess.run(
                    control + ["stop", "--no-block", name],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
            except Exception as exc:
                print(f"Cleanup warning {name}: {exc}", file=sys.stderr)

    @classmethod
    def cleanup_existing(
        cls, engine: str, session: str, count: int, rootless: bool
    ) -> None:
        for index in range(count):
            instance = cls.__new__(cls)
            instance.engine = engine
            instance.rootless = rootless
            compact = "".join(ch for ch in session if ch.isalnum())[:12]
            instance.slice = f"cmv2{compact}{engine}{index}.slice"
            instance.unit = f"cmv2{compact}{engine}{index}.service"
            prefix = [] if rootless or os.geteuid() == 0 else ["sudo", "-n"]
            instance.control = prefix + ["systemctl"] + (["--user"] if rootless else [])
            instance.close()


def inspect_containers(engine: str, names: list[str]) -> list[dict[str, Any]]:
    if not names:
        return []
    import json

    return json.loads(command([engine, "inspect"] + names))


def running_cgroup_paths(
    engine: str, names: list[str], scopes: list[Scope]
) -> list[Path]:
    objects = inspect_containers(engine, names)
    paths: list[Path] = []
    for obj, scope in zip(objects, scopes):
        state = obj["State"]
        if not state.get("Running"):
            raise RuntimeError(f"container is not running: {obj.get('Name', '')}")
        cgroup_lines = Path(f"/proc/{int(state['Pid'])}/cgroup").read_text(encoding="utf-8").splitlines()
        relative = next(line.split(":", 2)[2] for line in cgroup_lines if line.startswith("0::"))
        path = (CGROUP_ROOT / relative.lstrip("/")).resolve()
        if scope.path is None or scope.path.resolve() not in path.parents:
            raise RuntimeError("container is outside its retained slice")
        cgroup_read(path)
        paths.append(path)
    return paths


def stable_memory(
    paths: list[Path], active: bool, timeout: float, interval: float = 0.1
) -> dict[str, Any]:
    """Operational plateau. It is explicitly not an application READY signal."""
    started = time.monotonic()
    window: list[tuple[float, list[int]]] = []
    while time.monotonic() - started < timeout:
        values = [cgroup_read(path)["memory_bytes"] for path in paths]
        now = time.monotonic()
        window.append((now, values))
        while window and now - window[0][0] > 2.2:
            window.pop(0)
        enough = not active or all(value >= 96 * 1024**2 for value in values)
        if enough and window[-1][0] - window[0][0] >= 2:
            stable = all(
                max(sample[index] for _, sample in window)
                - min(sample[index] for _, sample in window)
                <= max(1024**2, 0.02 * values[index])
                for index in range(len(values))
            )
            if stable:
                return {
                    "observed": True,
                    "wait_s": now - started,
                    "per_container_bytes": values,
                    "definition": "2 s plateau; range <= max(1 MiB,2%); active floor 96 MiB; NOT READY",
                }
        time.sleep(interval)
    return {
        "observed": False,
        "wait_s": time.monotonic() - started,
        "per_container_bytes": None,
        "definition": "plateau not reached; no substituted value",
    }
