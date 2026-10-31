"""Native orchestration with fake compute only; never an 8B quality claim."""

from __future__ import annotations

import copy
import hashlib
import os
import sys
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

SERVICE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SERVICE / "host-runtime"))
sys.path.insert(0, str(SERVICE / "src"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_learning as learning  # noqa: E402

from advance_screening.training_protocol import (  # noqa: E402
    CUDA_PROFILE,
    OWNER,
    PROFILE,
    checksum,
    encoded,
    read,
    write,
)


def plan(confirmed: bool = False) -> dict:
    rows = []
    for split in ("TRAIN", "VALIDATION", "HOLDOUT"):
        for label in ("SUBJECT_MATCH", "SUBJECT_MISMATCH"):
            identity = hashlib.sha256((split + label).encode()).hexdigest()
            rows.append(
                {
                    "label_owner": OWNER,
                    "decision_id": identity,
                    "site_id": identity,
                    "source_family_id": identity,
                    "profile_ref": "sha256:" + "e" * 64,
                    "language": "en",
                    "split": split,
                    "label": label,
                    "messages": [
                        {"role": "system", "content": "Software test"},
                        {"role": "user", "content": "Not real content"},
                    ],
                }
            )
    return {
        "owner": OWNER,
        "schema_version": 1,
        "job_id": str(uuid.uuid4()),
        "profile": PROFILE,
        "records": rows,
        "baseline_release": {
            "sampling": {"max_tokens": 32},
            "model_sha256": "b" * 64,
            "engine_sha256": "c" * 64,
        },
        "validation_confirmed": confirmed,
    }


class LearningComponentTest(unittest.TestCase):
    def test_cuda_candidate_uses_the_existing_checkpoint_quality_and_rollback_cycle(
        self,
    ):
        import asc_host_cuda_learning as cuda

        with tempfile.TemporaryDirectory() as directory:
            root, baseline, request, path = self.fixture(directory)
            baseline["selection"] = {"backend": "cuda", "devices": ["GPU-fixture"]}
            write(root / "config.json", baseline)
            request["profile"] = CUDA_PROFILE
            write(path, request)
            artifact = root.parent / "training-exports/fixture/adapter.gguf"
            artifact.parent.mkdir(parents=True)
            artifact.write_bytes(b"software fixture, never an actual adapter")
            answers = [
                {
                    "decision_id": row["decision_id"],
                    "matches_policy": False,
                    "relevance_score": 30,
                }
                for row in request["records"]
                if row["split"] == "HOLDOUT"
            ]
            with (
                patch.object(cuda, "available", return_value=True),
                patch.object(cuda, "candidate", return_value=artifact) as candidate,
                patch.object(learning, "evaluate", return_value=answers),
            ):
                learning.execute(root, path, threading.Event(), runtime_lock_fd=123)
                state = read(root / "learning/results" / path.name)
                self.assertEqual(state["state"], "PREPARED")
                self.assertTrue(state["engine_inference_verified"])
                self.assertEqual(candidate.call_args.args[-1], 123)
                capsule = read(
                    root / "learning/journal" / (request["job_id"] + ".capsule.json")
                )
                self.assertEqual(
                    {row["split"] for row in capsule["records"]},
                    {"TRAIN", "VALIDATION"},
                )
                write(
                    root / "learning/requests" / (request["job_id"] + ".rollback.json"),
                    {
                        "owner": OWNER,
                        "job_id": request["job_id"],
                        "plan_digest": checksum(encoded(request)),
                        "action": "ROLLBACK",
                    },
                )
                learning.execute(root, path, threading.Event(), runtime_lock_fd=123)
            restored = read(root / "learning/results" / path.name)
            self.assertEqual(restored["state"], "ROLLED_BACK")
            self.assertTrue(restored["baseline_restored"])
            self.assertEqual(read(root / "config.json"), baseline)
            self.assertTrue(artifact.is_file())

    def test_retry_preserves_known_partial_and_never_changes_completed_output(self):
        with tempfile.TemporaryDirectory() as directory:
            root = artifacts.owner_root(Path(directory) / "training")
            for action, folder, complete in (
                ("prepare", "quantized", "asc-inventory.json"),
                ("train", "jobs", "result.json"),
                ("export", "exports", "export.json"),
            ):
                destination = root / folder / ("a" * 64)
                destination.parent.mkdir(exist_ok=True)
                learning.training.prepare_destination(root, destination, action)
                destination.mkdir()
                (destination / "partial").write_bytes(b"never discard this attempt")
                learning.training.prepare_destination(root, destination, action)
                saved = list((root / "interrupted").glob(action + "-*/partial"))
                self.assertEqual(len(saved), 1)
                self.assertEqual(saved[0].read_bytes(), b"never discard this attempt")
                self.assertFalse(destination.exists())
                destination.mkdir()
                (destination / complete).write_bytes(b"immutable complete marker")
                with self.assertRaisesRegex(ValueError, "OUTPUT_PRESERVED"):
                    learning.training.prepare_destination(root, destination, action)
                self.assertEqual(
                    (destination / complete).read_bytes(), b"immutable complete marker"
                )

    def test_unknown_partial_or_symlink_cannot_be_adopted_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = artifacts.owner_root(Path(directory) / "training")
            destination = root / "jobs" / ("a" * 64)
            destination.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, "OUTPUT_PRESERVED"):
                learning.training.prepare_destination(root, destination, "train")
            destination.rmdir()
            external = root / "unrelated"
            external.mkdir()
            destination.symlink_to(external, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "OUTPUT_PRESERVED"):
                learning.training.prepare_destination(root, destination, "train")
            self.assertTrue(external.is_dir())

    def test_quantized_cache_key_changes_with_pinned_program_and_preserves_old_base(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = learning.training.quantized_base(root)
            first.mkdir(parents=True)
            (first / "preserved").touch()
            original = artifacts.digest
            for changed in (
                "source-lock.json",
                "poetry.lock",
                "asc_mlx_runner.py",
                "asc_mlx_contract.py",
                "training_protocol.py",
                "optimizer_input.py",
            ):

                def digest(path, changed=changed):
                    return "f" * 64 if path.name == changed else original(path)

                with patch.object(artifacts, "digest", side_effect=digest):
                    self.assertNotEqual(learning.training.quantized_base(root), first)
            self.assertTrue((first / "preserved").exists())

    def test_cancel_fetch_stops_only_owned_child_and_preserves_partial_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = artifacts.owner_root(Path(directory) / "training")
            partial = root / "partial-source"
            partial.write_bytes(b"preserve interrupted source")
            stop = threading.Event()
            stop.set()
            child = Mock()
            child.poll.return_value = None
            with (
                patch.object(learning.training, "require_metal"),
                patch.object(
                    learning.training,
                    "installation",
                    return_value={"python": sys.executable},
                ),
                patch.object(
                    learning.training, "source_manifest", return_value={"files": []}
                ),
                patch.object(learning.training.subprocess, "Popen", return_value=child),
                self.assertRaisesRegex(ValueError, "SOURCE_FETCH_INTERRUPTED"),
            ):
                learning.training.fetch(root, stop=stop)
            child.terminate.assert_called_once()
            self.assertEqual(partial.read_bytes(), b"preserve interrupted source")
            self.assertFalse((root / "source-inventory.json").exists())

    def test_installer_keeps_exact_adapter_or_requires_revalidation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "inference"
            path = (
                root.parent / "training-runtime/exports" / ("a" * 64) / "adapter.gguf"
            )
            path.parent.mkdir(parents=True)
            path.write_bytes(b"software-only fixture")
            previous = {
                "adapter": str(path),
                "adapter_digest": artifacts.digest(path),
                "model_digest": "base",
                "binary_digest": "engine",
            }
            self.assertEqual(
                installer.retained_adapter(root, previous, previous)["adapter"],
                str(path),
            )
            for field in ("model_digest", "binary_digest", "adapter_digest"):
                with self.assertRaisesRegex(ValueError, "REVALIDATION_REQUIRED"):
                    installer.retained_adapter(
                        root, {**previous, field: "changed"}, previous
                    )

    def fixture(self, directory: str, confirmed: bool = False):
        root = artifacts.owner_root(Path(directory) / "inference")
        config = {
            "owner": OWNER,
            "client_group": os.getgid(),
            "original": True,
            "model_digest": "b" * 64,
            "binary_digest": "c" * 64,
        }
        write(root / "config.json", config)
        learning.prepare(config, root)
        value = plan(confirmed)
        path = root / "learning/requests" / (value["job_id"] + ".json")
        write(path, value)
        return root, config, value, path

    def test_mismatched_native_baseline_never_starts_compute(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory)
            value["baseline_release"]["model_sha256"] = "d" * 64
            write(path, value)
            with patch.object(learning, "evaluate") as evaluate:
                learning.execute(root, path, threading.Event())
            evaluate.assert_not_called()
            result = read(root / "learning/results" / (value["job_id"] + ".json"))
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(
                result["reason"], "ASC_TRAINING_BASELINE_IDENTITY_MISMATCH"
            )
            self.assertEqual(read(root / "config.json"), baseline)

    def test_rollback_interrupts_owned_computation_without_stopping_supervisor(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory)
            parent = threading.Event()

            def evaluate(_root, _config, _plan, cancellation):
                write(
                    root / "learning/requests" / (value["job_id"] + ".rollback.json"),
                    {
                        "owner": OWNER,
                        "job_id": value["job_id"],
                        "plan_digest": checksum(encoded(value)),
                        "action": "ROLLBACK",
                    },
                )
                self.assertTrue(cancellation.wait(3))
                raise ValueError("ASC_TRAINING_INFERENCE_INTERRUPTED")

            with patch.object(learning, "evaluate", side_effect=evaluate):
                learning.execute(root, path, parent)
            result = read(root / "learning/results" / (value["job_id"] + ".json"))
            self.assertEqual(result["state"], "FAILED")
            self.assertTrue(result["baseline_restored"])
            self.assertFalse(parent.is_set())
            self.assertEqual(read(root / "config.json"), baseline)

    def test_full_fake_pipeline_excludes_holdout_and_waits_for_decision(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory)
            training_root = artifacts.owner_root(root.parent / "training-runtime")
            write(training_root / "installation.json", {})
            write(training_root / "source-inventory.json", {})
            seen = []

            def compute(owned, action, request, sha, inference, **kwargs):
                self.assertEqual(owned, training_root)
                self.assertTrue(kwargs["runtime_held"])
                if action == "prepare":
                    output = learning.training.quantized_base(owned)
                    output.mkdir(parents=True)
                    write(output / "asc-inventory.json", {})
                else:
                    capsule = read(request)
                    seen.extend(capsule["records"])
                    output = owned / "jobs" / sha
                    output.mkdir(parents=True)
                    write(output / "result.json", {})

            def export(owned, inference, adapter, sha):
                output = owned / "exports" / sha
                output.mkdir(parents=True)
                (output / "adapter.gguf").write_bytes(
                    b"synthetic adapter, not model weights"
                )
                write(output / "export.json", {})

            with (
                patch.object(learning.training, "computation", side_effect=compute),
                patch.object(learning.training, "export", side_effect=export),
                patch.object(learning, "evaluate", return_value=[]),
            ):
                learning.execute(root, path, threading.Event())
            self.assertEqual({row["split"] for row in seen}, {"TRAIN", "VALIDATION"})
            result = root / "learning/results" / path.name
            self.assertEqual(read(result)["state"], "PREPARED")
            self.assertEqual(read(root / "config.json"), baseline)
            self.assertEqual(learning.pending(root), path)
            write(
                path.with_suffix(".rollback.json"),
                {
                    "owner": OWNER,
                    "job_id": value["job_id"],
                    "plan_digest": checksum(encoded(value)),
                    "action": "ROLLBACK",
                },
            )
            self.assertEqual(learning.pending(root), path)
            learning.execute(root, path, threading.Event())
            self.assertEqual(read(result)["state"], "ROLLED_BACK")
            self.assertTrue(read(result)["baseline_restored"])

    def test_failure_preserves_previous_config_and_terminal_receipt(self):
        with tempfile.TemporaryDirectory() as directory:
            root, config, _, path = self.fixture(directory)
            with patch.object(
                learning, "evaluate", side_effect=ValueError("ASC_TEST_INTERRUPTED")
            ):
                learning.execute(root, path, threading.Event())
            result = read(root / "learning/results" / path.name)
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(result["reason"], "ASC_TEST_INTERRUPTED")
            self.assertEqual(read(root / "config.json"), config)
            self.assertIsNone(learning.pending(root))

    def test_recovery_rollback_wins_over_commit_and_requires_exact_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory, confirmed=True)
            journal = root / "learning/journal" / path.name
            state = {
                "owner": OWNER,
                "job_id": value["job_id"],
                "plan_digest": checksum(encoded(value)),
                "state": "PREPARED",
                "baseline_config": baseline,
                "candidate_config": {**baseline, "adapter_digest": "a" * 64},
            }
            write(journal, state)
            for action in ("COMMIT", "ROLLBACK"):
                write(
                    path.with_suffix("." + action.lower() + ".json"),
                    {
                        "owner": OWNER,
                        "job_id": value["job_id"],
                        "plan_digest": state["plan_digest"],
                        "action": action,
                    },
                )
            learning.execute(root, path, threading.Event())
            self.assertEqual(read(root / "config.json"), baseline)
            self.assertEqual(
                read(root / "learning/results" / path.name)["state"], "ROLLED_BACK"
            )

    def test_confirmed_native_commit_has_no_failure_reason(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory, confirmed=True)
            candidate = {**baseline, "adapter_digest": "a" * 64}
            state = {
                "owner": OWNER,
                "job_id": value["job_id"],
                "plan_digest": checksum(encoded(value)),
                "state": "PREPARED",
                "baseline_config": baseline,
                "candidate_config": candidate,
            }
            write(root / "learning/journal" / path.name, state)
            write(
                path.with_suffix(".commit.json"),
                {
                    "owner": OWNER,
                    "job_id": value["job_id"],
                    "plan_digest": state["plan_digest"],
                    "action": "COMMIT",
                },
            )
            learning.execute(root, path, threading.Event())
            receipt = read(root / "learning/results" / path.name)
            self.assertEqual(receipt["state"], "COMMITTED")
            self.assertIsNone(receipt["reason"])
            self.assertEqual(read(root / "config.json"), candidate)

    def test_unconfirmed_native_commit_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root, baseline, value, path = self.fixture(directory)
            state = {
                "owner": OWNER,
                "job_id": value["job_id"],
                "plan_digest": checksum(encoded(value)),
                "state": "PREPARED",
                "baseline_config": baseline,
                "candidate_config": copy.deepcopy(baseline),
            }
            write(root / "learning/journal" / path.name, state)
            write(
                path.with_suffix(".commit.json"),
                {
                    "owner": OWNER,
                    "job_id": value["job_id"],
                    "plan_digest": state["plan_digest"],
                    "action": "COMMIT",
                },
            )
            learning.execute(root, path, threading.Event())
            result = read(root / "learning/results" / path.name)
            self.assertEqual(result["state"], "FAILED")
            self.assertEqual(result["reason"], "ASC_TRAINING_VALIDATION_NOT_CONFIRMED")

    def test_transient_start_failure_has_three_persistent_attempts(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _, _, path = self.fixture(directory)
            journal = root / "learning/journal" / path.name
            result = root / "learning/results" / path.name
            with patch.object(
                learning,
                "evaluate",
                side_effect=ValueError("ASC_TRAINING_INFERENCE_EXITED"),
            ):
                for attempt in range(1, 4):
                    learning.execute(root, path, threading.Event())
                    state = read(result)
                    self.assertEqual(state["failure_count"], attempt)
                    if attempt < 3:
                        self.assertEqual(state["state"], "RETRY")
                        self.assertEqual(learning.pending(root), path)
                        state["retry_at"] = 0
                        write(journal, {**read(journal), "retry_at": 0})
                        write(result, state)
                    else:
                        self.assertEqual(state["state"], "FAILED")
                        self.assertTrue(state["baseline_restored"])

    def test_memory_precondition_waits_without_spending_failure_attempts(self):
        with tempfile.TemporaryDirectory() as directory:
            root, _, _, path = self.fixture(directory)
            journal = root / "learning/journal" / path.name
            with patch.object(
                learning, "evaluate", side_effect=ValueError("ASC_MLX_BLOCKED_MEMORY")
            ):
                for _ in range(4):
                    learning.execute(root, path, threading.Event())
                    value = read(journal)
                    self.assertEqual(value["state"], "WAITING_MEMORY")
                    self.assertEqual(value.get("failure_count", 0), 0)
                    write(journal, {**value, "retry_at": 0})


if __name__ == "__main__":
    unittest.main()
