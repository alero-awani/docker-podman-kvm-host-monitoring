#!/usr/bin/env python3
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from cmbench_v2.artifacts import Artifact, verify_canonical_source
from cmbench_v2.metrics import (
    Scope, cgroup_read, counted, host_delta, process_activity_delta, scope_io_delta
)
from cmbench_v2.model import (
    Config,
    Journal,
    append_jsonl,
    export,
    initialize_migration,
    load_jsonl,
    matrix,
    repair_reasons,
    sha256_file,
)
from cmbench_v2.runner import (
    _benchmark_owned_container,
    _config_label,
    _ensure_no_external_users,
    initialize_or_resume,
)


CANONICAL_SHA = "a" * 64


def write_csv(path: Path, rows: list[dict[str, object]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(rows[0])
    with path.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def legacy_row(cfg: Config, attempt: int, sample_count: int = 2, sha: str = CANONICAL_SHA) -> dict[str, object]:
    return {
        "machine_id": "M01",
        "group_id": "G1",
        "engine": cfg.engine,
        "experiment": cfg.experiment,
        "operation": cfg.operation,
        "n_containers": cfg.n_containers,
        "execution_mode": cfg.mode,
        "request_mode": cfg.mode,
        "workload_state": cfg.workload,
        "image_variant": cfg.image_variant,
        "warmup": "False",
        "attempt": attempt,
        "valid": "True",
        "sample_count": sample_count,
        "elapsed_s": 0.1 + attempt / 1000,
        "engine_management_cpu_seconds": 0.01,
        "archive_sha256": sha,
        "stderr": "",
    }


class MatrixTests(unittest.TestCase):
    def test_expected_unique_matrix_sizes(self) -> None:
        expected = {"E1": 12, "E2": 48, "E3": 28, "E4": 36}
        for experiment, size in expected.items():
            values = matrix(experiment)
            self.assertEqual(len(values), size)
            self.assertEqual(len({cfg.id for cfg in values}), size)

    def test_optimized_matrix_removes_only_redundant_conditions(self) -> None:
        e2 = matrix("E2")
        self.assertTrue(all(cfg.n_containers in {2, 4, 8} for cfg in e2))
        self.assertFalse(any(cfg.n_containers == 1 for cfg in e2))

        e3 = matrix("E3")
        n1 = [cfg for cfg in e3 if cfg.n_containers == 1]
        self.assertEqual(len(n1), 4)  # 2 engines x 2 operations
        self.assertTrue(all(cfg.mode == "sequential" for cfg in n1))
        self.assertTrue(
            all(
                {cfg.mode for cfg in e3 if cfg.engine == engine and cfg.n_containers == n}
                == {"sequential", "concurrent"}
                for engine in ("docker", "podman")
                for n in (2, 4, 8)
            )
        )

        e4 = matrix("E4")
        self.assertNotIn("tiny", {cfg.image_variant for cfg in e4})
        self.assertEqual(
            {cfg.image_variant for cfg in e4},
            {"medium_l1", "medium_l5", "medium_l20"},
        )

    def test_retired_records_are_preserved_but_not_selected_for_analysis(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            active = matrix("E2")
            journal = Journal(output, active, 30)
            retired = Config("E2", "docker", "start", 1, "sequential", "idle")
            journal.append({
                "config_id": retired.id,
                **retired.to_dict(),
                "attempt": 1,
                "warmup": False,
                "valid": True,
            })
            self.assertEqual(len(journal.records), 1)
            self.assertEqual(journal.analysis_rows(), [])
            journal.write_status()
            status = json.loads((output / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["saved_records_outside_active_matrix"], 1)

    def test_repair_policy(self) -> None:
        e1 = matrix("E1")
        short = {
            next(cfg.id for cfg in e1 if cfg.engine == "docker" and cfg.operation == "container_remove"),
            next(cfg.id for cfg in e1 if cfg.engine == "docker" and cfg.operation == "image_remove"),
        }
        affected = [cfg for cfg in e1 if repair_reasons(cfg, short)]
        self.assertEqual(len(affected), 9)
        self.assertFalse(
            repair_reasons(
                next(cfg for cfg in e1 if cfg.engine == "docker" and cfg.operation == "create"), short
            )
        )


class DurableDataTests(unittest.TestCase):
    def test_torn_final_checkpoint_keeps_earlier_rows(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "raw.jsonl"
            path.write_text('{"ok":true}\n{"torn":', encoding="utf-8")
            self.assertEqual(load_jsonl(path), [{"ok": True}])

    def test_export_never_creates_samples_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            cfg = matrix("E1")[0]
            journal = Journal(output, [cfg], 2)
            for attempt in (1, 2):
                journal.append(
                    {
                        "run_id": str(attempt),
                        "origin_id": f"new:{attempt}",
                        "config_id": cfg.id,
                        **cfg.to_dict(),
                        "source_kind": "new_v2",
                        "source_protocol": "test",
                        "attempt": attempt,
                        "warmup": False,
                        "valid": True,
                        "elapsed_s": attempt / 10,
                    }
                )
            export(journal)
            self.assertTrue((output / "raw.csv").is_file())
            self.assertTrue((output / "analysis_ready.csv").is_file())
            self.assertTrue((output / "summary.csv").is_file())
            self.assertFalse((output / "samples.json").exists())
            self.assertFalse((output / "samples.jsonl").exists())


class ArtifactTests(unittest.TestCase):
    def test_canonical_manifest_accepts_blank_lines_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            canonical = Path(directory)
            for name in ("Dockerfile", "worker.py", "README.md", "CONTAINER_SPEC.md"):
                (canonical / name).write_text(f"{name}\n", encoding="utf-8")
            docker_hash = sha256_file(canonical / "Dockerfile")
            worker_hash = sha256_file(canonical / "worker.py")
            (canonical / "SHA256SUMS.txt").write_text(
                f"\n# canonical files\n{docker_hash}  Dockerfile\n"
                f"{worker_hash} *worker.py\n\n",
                encoding="utf-8",
            )
            result = verify_canonical_source(canonical)
            self.assertEqual(result["Dockerfile"], docker_hash)
            self.assertEqual(result["worker.py"], worker_hash)


class AutonomousCleanupTests(unittest.TestCase):
    def test_benchmark_ownership_uses_names_and_labels(self) -> None:
        self.assertTrue(_benchmark_owned_container({"Name": "cmfix-old-container", "Config": {}}))
        self.assertTrue(
            _benchmark_owned_container(
                {"Name": "other", "Config": {"Labels": {"cmbench.v2.session": "abc"}}}
            )
        )
        self.assertFalse(_benchmark_owned_container({"Name": "student-container", "Config": {}}))

    def test_image_cleanup_removes_only_benchmark_residues(self) -> None:
        benchmark = {"Name": "cmfix-old", "Config": {"Image": "cmbench:1.0", "Labels": {}}}
        unrelated = {"Name": "student-container", "Config": {"Image": "cmbench:1.0", "Labels": {}}}
        with mock.patch("cmbench_v2.runner._image_users", side_effect=[[benchmark], []]), mock.patch(
            "cmbench_v2.runner.command", return_value=""
        ) as mocked_command:
            _ensure_no_external_users("podman", "cmbench:1.0", "current")
        mocked_command.assert_called_once_with(["podman", "rm", "-f", "cmfix-old"])

        with mock.patch("cmbench_v2.runner._image_users", return_value=[unrelated]), mock.patch(
            "cmbench_v2.runner.command", return_value=""
        ) as mocked_command:
            with self.assertRaisesRegex(RuntimeError, "Safety stop"):
                _ensure_no_external_users("podman", "cmbench:1.0", "current")
        mocked_command.assert_not_called()

    def test_human_readable_label_is_english(self) -> None:
        cfg = next(item for item in matrix("E3") if item.engine == "podman")
        label = _config_label(cfg)
        self.assertIn("experiment=E3", label)
        self.assertIn("engine=podman", label)
        self.assertIn("operation=", label)


class MigrationTests(unittest.TestCase):
    def test_original_good_configs_reused_and_defects_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rows = [legacy_row(cfg, attempt) for cfg in matrix("E1") for attempt in range(1, 31)]
            write_csv(root / "data/e1/e1_raw.csv", rows)
            journal = Journal(root / "out", matrix("E1"), 30)
            report = initialize_migration(
                journal, root, "E1", {"canonical": CANONICAL_SHA}, "M01", "G1"
            )
            self.assertEqual(report["totals"]["legacy_rows_reused"], 150)
            self.assertEqual(report["totals"]["legacy_rows_rejected"], 210)
            self.assertEqual(report["totals"]["pending_new_measurements"], 210)

    def test_short_window_adds_only_its_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configs = matrix("E2")
            rows = [legacy_row(cfg, attempt) for cfg in configs for attempt in range(1, 31)]
            target = next(
                cfg
                for cfg in configs
                if cfg.engine == "docker"
                and cfg.operation == "create"
                and cfg.n_containers == 8
                and cfg.mode == "concurrent"
            )
            for row in rows:
                if (
                    row["engine"] == target.engine
                    and row["operation"] == target.operation
                    and row["n_containers"] == target.n_containers
                    and row["execution_mode"] == target.mode
                ):
                    row["sample_count"] = 1
            write_csv(root / "data/e2/e2_raw.csv", rows)
            journal = Journal(root / "out", configs, 30)
            report = initialize_migration(
                journal, root, "E2", {"canonical": CANONICAL_SHA}, "M01", "G1"
            )
            # 24 Podman + 6 Docker stop + this one extra Docker configuration.
            self.assertEqual(report["totals"]["pending_new_measurements"], 31 * 30)

    def test_partial_fix_is_reused_before_new_measurements(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg = next(
                item for item in matrix("E1") if item.engine == "podman" and item.operation == "create"
            )
            rows = [legacy_row(item, attempt) for item in matrix("E1") for attempt in range(1, 31)]
            write_csv(root / "data/e1/e1_raw.csv", rows)
            session = root / "data/fix/session1"
            session.mkdir(parents=True)
            (session / "metadata.json").write_text(
                json.dumps(
                    {
                        "version": "cmfix-1.3-resumable",
                        "machine_id": "M01",
                        "group_id": "G1",
                        "source_archive_sha256": CANONICAL_SHA,
                    }
                ),
                encoding="utf-8",
            )
            append_jsonl(
                session / "raw.jsonl",
                {
                    "run_id": "warm",
                    "experiment": "E1",
                    "engine": "podman",
                    "operation": "create",
                    "n_containers": 1,
                    "mode": "single",
                    "workload": "idle",
                    "attempt": 0,
                    "warmup": True,
                    "valid": True,
                },
            )
            for attempt in range(1, 13):
                append_jsonl(
                    session / "raw.jsonl",
                    {
                        "run_id": f"m{attempt}",
                        "experiment": "E1",
                        "engine": "podman",
                        "operation": "create",
                        "n_containers": 1,
                        "mode": "single",
                        "workload": "idle",
                        "attempt": attempt,
                        "warmup": False,
                        "valid": True,
                        "elapsed_s": 0.1,
                        "cli_wait4_cpu_s": 0.02,
                    },
                )
            journal = Journal(root / "out", matrix("E1"), 30)
            report = initialize_migration(
                journal, root, "E1", {"canonical": CANONICAL_SHA}, "M01", "G1"
            )
            selected = next(item for item in report["configurations"] if item["config_id"] == cfg.id)
            self.assertEqual(selected["fix_rows_reused"], 12)
            self.assertEqual(selected["pending_new_measurements"], 18)
            self.assertTrue(journal.progress(cfg)["valid_warmup"])
            self.assertEqual(journal.progress(cfg)["next_attempt"], 13)

    def test_e4_hash_change_does_not_repeat_unaffected_configs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            configs = matrix("E4")
            rows = [legacy_row(cfg, attempt, sha="old") for cfg in configs for attempt in range(1, 31)]
            write_csv(root / "data/e4/e4_raw.csv", rows)
            hashes = {name: "old" for name in ("tiny", "medium_l1", "medium_l5", "medium_l20")}
            hashes["medium_l5"] = "new"
            journal = Journal(root / "out", configs, 30)
            report = initialize_migration(journal, root, "E4", hashes, "M01", "G1")
            medium = [
                item for item in report["configurations"] if item["image_variant"] == "medium_l5"
            ]
            # Six Podman configs plus Docker/stop are defective; five Docker
            # configurations remain reusable even if the reconstructed hash differs.
            self.assertEqual(sum(item["pending_new_measurements"] for item in medium), 7 * 30)
            self.assertTrue(all(not any(reason.startswith("A1:") for reason in item["repair_reasons"]) for item in medium))


class MetricTests(unittest.TestCase):
    def test_wait4_captures_exited_cli_cpu(self) -> None:
        program = [
            sys.executable,
            "-c",
            "import time; s=time.process_time();\nwhile time.process_time()-s<0.08: pass",
        ]
        result = counted(program, 5)
        self.assertEqual(result["returncode"], 0)
        self.assertGreaterEqual(result["cli_wait4_cpu_s"], 0.06)

    def test_missing_io_stat_is_not_zero(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "cpu.stat").write_text("usage_usec 125000\n", encoding="utf-8")
            (path / "memory.current").write_text("1024\n", encoding="utf-8")
            result = cgroup_read(path)
            self.assertIsNone(result["rbytes"])
            self.assertIsNone(result["wbytes"])
            self.assertFalse(result["io_available"])

    def test_process_io_fallback_retains_high_water_after_exit(self) -> None:
        rows = [
            {"scopes": [{"io_available": False, "proc_io": {"10:1": {"read_bytes": 1, "write_bytes": 1}, "20:2": {"read_bytes": 100, "write_bytes": 200}}}]},
            {"scopes": [{"io_available": False, "proc_io": {"10:1": {"read_bytes": 1, "write_bytes": 1}, "20:2": {"read_bytes": 130, "write_bytes": 260}}}]},
            {"scopes": [{"io_available": False, "proc_io": {"10:1": {"read_bytes": 1, "write_bytes": 1}}}]},
        ]
        result = scope_io_delta(rows, 0, (10, 1))
        self.assertEqual(result["read_bytes"], 30)
        self.assertEqual(result["write_bytes"], 60)

    def test_cleanup_is_noninteractive_and_nonblocking(self) -> None:
        calls: list[list[str]] = []

        def fake_run(argv: list[str], **_kwargs: object) -> SimpleNamespace:
            calls.append(argv)
            return SimpleNamespace(returncode=0)

        scope = Scope.__new__(Scope)
        scope.unit = "unit.service"
        scope.slice = "unit.slice"
        scope.control = ["sudo", "-n", "systemctl"]
        with mock.patch.object(subprocess, "run", fake_run):
            scope.close()
        self.assertTrue(all(call[:3] == ["sudo", "-n", "systemctl"] for call in calls))
        self.assertTrue(all("--no-block" in call for call in calls if "stop" in call))



    def test_host_delta_exposes_cpu_seconds_and_kernel_pressure_counters(self) -> None:
        before = {
            "time_ns": 0, "cpu_total_ticks": 1000, "cpu_idle_ticks": 600,
            "memory_used_bytes": 100, "swap_in_bytes": 0, "swap_out_bytes": 0,
            "swap_used_bytes": 0, "disk_read_bytes": 10, "disk_write_bytes": 20,
            "net_sent_bytes": 30, "net_recv_bytes": 40, "disk_read_count": 1,
            "disk_write_count": 2, "disk_busy_time_ms": 3, "context_switches": 100,
            "interrupts": 200, "soft_interrupts": 300, "page_faults": 400,
            "major_page_faults": 5,
        }
        after = dict(before)
        after.update({
            "time_ns": 1_000_000_000, "cpu_total_ticks": 1200, "cpu_idle_ticks": 700,
            "memory_used_bytes": 120, "disk_read_bytes": 110, "disk_write_bytes": 220,
            "context_switches": 130, "interrupts": 240, "soft_interrupts": 350,
            "page_faults": 460, "major_page_faults": 7,
        })
        result = host_delta(before, after)
        self.assertGreater(result["host_cpu_s"], 0)
        self.assertEqual(result["context_switches"], 30)
        self.assertEqual(result["page_faults"], 60)
        self.assertEqual(result["major_page_faults"], 2)

    def test_process_activity_delta_is_diagnostic_and_sorted(self) -> None:
        before = {
            "1:1": {"pid": 1, "name": "a", "cpu_s": 1.0, "read_bytes": 10, "write_bytes": 10},
            "2:2": {"pid": 2, "name": "b", "cpu_s": 2.0, "read_bytes": 20, "write_bytes": 20},
        }
        after = {
            "1:1": {"pid": 1, "name": "a", "cpu_s": 1.1, "read_bytes": 15, "write_bytes": 10},
            "2:2": {"pid": 2, "name": "b", "cpu_s": 2.8, "read_bytes": 20, "write_bytes": 30},
        }
        rows = process_activity_delta(before, after)
        self.assertEqual(rows[0]["name"], "b")
        self.assertAlmostEqual(rows[0]["cpu_s"], 0.8)

class ResumeContractTests(unittest.TestCase):
    def test_metadata_resume_accepts_same_plan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            cfg = matrix("E1")[:1]
            artifact = Artifact("canonical", "cmbench:1.0", "/tmp/a.tar", CANONICAL_SHA, None, 0, 1, 1)
            args = SimpleNamespace(
                baseline=3.0,
                interval=0.02,
                stable_timeout=30.0,
                command_timeout=300.0,
                max_invalid=5,
            )
            first = initialize_or_resume(
                output, root, "E1", cfg, {"canonical": artifact}, 30, "M01", "G1", args
            )
            second = initialize_or_resume(
                output, root, "E1", cfg, {"canonical": artifact}, 30, "M01", "G1", args
            )
            self.assertFalse(first[2])
            self.assertTrue(second[2])

    def test_known_matrix_reduction_resumes_non_destructively(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "out"
            output.mkdir()
            args = SimpleNamespace(
                baseline=3.0, interval=0.02, stable_timeout=30.0,
                command_timeout=300.0, max_invalid=5,
            )
            metadata = {
                "version": "cmbench-linux-e0-e4-2.2",
                "experiment": "E2", "machine_id": "M01", "group_id": "G1",
                "valid_repetitions_per_configuration": 30,
                "configurations": 64, "expected_measured_runs": 1920,
                "plan_sha256": "old-plan", "migration_complete": True,
                "args": {
                    "baseline": 3.0, "interval": 0.02, "stable_timeout": 30.0,
                    "command_timeout": 300.0, "max_invalid": 5,
                },
            }
            (output / "metadata.json").write_text(json.dumps(metadata), encoding="utf-8")
            artifact = Artifact("canonical", "cmbench:1.0", "/tmp/a.tar", CANONICAL_SHA, None, 0, 1, 1)
            _, updated, resumed = initialize_or_resume(
                output, root, "E2", matrix("E2"), {"canonical": artifact},
                30, "M01", "G1", args
            )
            self.assertTrue(resumed)
            self.assertEqual(updated["configurations"], 48)
            self.assertEqual(updated["expected_measured_runs"], 48 * 30)
            self.assertTrue(updated.get("matrix_transition_events"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
