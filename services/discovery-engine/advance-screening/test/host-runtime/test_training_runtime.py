"""No downloads, model weights, GPU, service changes or real operator labels."""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

SERVICE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(SERVICE / "host-runtime"))
sys.path.insert(0, str(SERVICE / "training-runtime"))

import asc_host_artifacts as artifacts  # noqa: E402
import asc_host_install as installer  # noqa: E402
import asc_host_training as training  # noqa: E402
from asc_mlx_contract import PROFILE, read_request, tokenize_target  # noqa: E402


def capsule() -> dict:
    records = []
    for index, (split, label) in enumerate(
        [
            ("TRAIN", "SUBJECT_MATCH"),
            ("TRAIN", "SUBJECT_MISMATCH"),
            ("VALIDATION", "SUBJECT_MATCH"),
            ("VALIDATION", "SUBJECT_MISMATCH"),
        ]
    ):
        records.append(
            {
                "label_owner": "advance-screening",
                "decision_id": f"fixture-{index}",
                "split": split,
                "label": label,
                "site_id": hashlib.sha256(f"site-{index}".encode()).hexdigest(),
                "source_family_id": hashlib.sha256(
                    f"family-{index}".encode()
                ).hexdigest(),
                "messages": [
                    {"role": "system", "content": "Synthetic instruction"},
                    {"role": "user", "content": "Synthetic material"},
                ],
            }
        )
    return {
        "owner": "advance-screening",
        "schema_version": 1,
        "profile": PROFILE,
        "quality_admitted": False,
        "records": records,
    }


def validate(value: dict) -> dict:
    payload = json.dumps(value).encode()
    return read_request(payload, hashlib.sha256(payload).hexdigest())


class RequestTest(unittest.TestCase):
    def test_valid_request_is_not_admitted(self) -> None:
        self.assertFalse(validate(capsule())["quality_admitted"])

    def test_digest_and_size_checked_before_json(self) -> None:
        with self.assertRaisesRegex(ValueError, "DIGEST_OR_SIZE"):
            read_request(b"not JSON", "0" * 64)
        with self.assertRaisesRegex(ValueError, "DIGEST_OR_SIZE"):
            read_request(b"x" * (32 * 1024**2 + 1), "0" * 64)

    def test_foreign_owner_or_model_labels_fail(self) -> None:
        for name, value in (
            ("label_owner", "base-screening"),
            ("label", "MODEL_ACCEPT"),
            ("label", "TECHNICAL_ERROR"),
        ):
            request = capsule()
            request["records"][0][name] = value
            with self.assertRaises(ValueError):
                validate(request)

    def test_holdout_never_reaches_optimizer(self) -> None:
        request = capsule()
        request["records"][0]["split"] = "HOLDOUT"
        with self.assertRaisesRegex(ValueError, "HOLDOUT"):
            validate(request)

    def test_site_and_family_leaks_both_fail(self) -> None:
        for key in ("site_id", "source_family_id"):
            request = capsule()
            request["records"][2][key] = request["records"][0][key]
            with self.assertRaisesRegex(ValueError, "LEAK"):
                validate(request)

    def test_duplicate_decision_and_missing_class_fail(self) -> None:
        request = capsule()
        request["records"][0]["decision_id"] = request["records"][1]["decision_id"]
        with self.assertRaises(ValueError):
            validate(request)
        request = capsule()
        request["records"][0]["label"] = "SUBJECT_MISMATCH"
        with self.assertRaisesRegex(ValueError, "INDEPENDENT_CLASSES"):
            validate(request)

    def test_foreign_messages_and_admission_fail(self) -> None:
        request = capsule()
        request["records"][0]["messages"][0]["role"] = "assistant"
        with self.assertRaisesRegex(ValueError, "MESSAGES"):
            validate(request)
        request = capsule()
        request["quality_admitted"] = True
        with self.assertRaisesRegex(ValueError, "REQUEST_INVALID"):
            validate(request)

    def test_profile_is_fixed_not_arbitrary_host_configuration(self) -> None:
        request = copy.deepcopy(capsule())
        request["profile"]["rank"] = 1024
        with self.assertRaisesRegex(ValueError, "REQUEST_INVALID"):
            validate(request)

    def test_boolean_target_has_no_score_or_eos(self) -> None:
        class Tokenizer:
            def apply_chat_template(self, messages, **kwargs):
                self.kwargs = kwargs
                return "prompt"

            def encode(self, text, **kwargs):
                for literal, code in (("true", 1000), ("false", 1001)):
                    if text.endswith(literal):
                        return list(text[: -len(literal)].encode()) + [code]
                return list(text.encode())

        tokenizer = Tokenizer()
        for row, expected in zip(capsule()["records"][:2], (1000, 1001), strict=True):
            tokens, start = tokenize_target(tokenizer, row)
            self.assertEqual(tokens[start:], [expected])
        self.assertFalse(tokenizer.kwargs["enable_thinking"])

    def test_smoothing_preserves_binary_labels_and_is_not_a_score(self) -> None:
        request = capsule()
        self.assertEqual(PROFILE["selected_class_target"], 0.9)
        self.assertEqual(PROFILE["opposite_class_target"], 0.1)
        self.assertEqual(
            PROFILE["selected_class_target"] + PROFILE["opposite_class_target"], 1
        )
        self.assertEqual(validate(request)["records"][0]["label"], "SUBJECT_MATCH")


class InstallationTest(unittest.TestCase):
    def test_manifest_derives_from_selected_base(self) -> None:
        manifest = training.source_manifest()
        self.assertEqual(manifest["repository"], "Qwen/Qwen3-8B")
        self.assertEqual(len(manifest["files"]), 12)

    def test_invalid_filename_hash_and_duplicate_fail(self) -> None:
        original = training.source_manifest()
        for key, value in (
            ("file", "../elsewhere"),
            ("file", ".."),
            ("sha256", "z" * 64),
        ):
            changed = copy.deepcopy(original)
            changed["files"][0][key] = value
            with tempfile.TemporaryDirectory() as temporary:
                directory = Path(temporary)
                (directory / "source-lock.json").write_text(json.dumps(changed))
                with (
                    patch.object(training, "MANIFEST", directory),
                    self.assertRaisesRegex(ValueError, "FILE_INVALID"),
                ):
                    training.source_manifest()

    def test_root_symlink_rejected_before_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            target = directory / "actual"
            artifacts.owner_root(target)
            link = directory / "link"
            link.symlink_to(target, target_is_directory=True)
            with self.assertRaisesRegex(ValueError, "UNSAFE_INSTALL_ROOT"):
                artifacts.owner_root(link)


class ExportBoundaryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = artifacts.owner_root(Path(self.temporary.name) / "training")
        self.inference = artifacts.owner_root(Path(self.temporary.name) / "inference")
        self.bundle = self.inference / "bundles" / ("a" * 64)
        self.bundle.mkdir(parents=True)
        (self.bundle / "model-lock.json").write_bytes(training.BASE_LOCK.read_bytes())
        (self.bundle / "source-lock.json").write_bytes(
            (training.HERE / "source-lock.json").read_bytes()
        )
        artifacts.save(
            self.inference / "config.json",
            {"owner": "advance-screening", "bundle": str(self.bundle)},
        )
        base = training.quantized_base(self.root)
        base.mkdir(parents=True)
        (base / "asc-inventory.json").write_text("synthetic base inventory")
        self.adapter = self.root / "jobs" / ("b" * 64)
        self.adapter.mkdir(parents=True)
        (self.adapter / "result.json").write_text(
            json.dumps(
                {
                    "request_sha256": self.adapter.name,
                    "base_inventory_sha256": artifacts.digest(
                        base / "asc-inventory.json"
                    ),
                }
            )
        )
        self.sha = artifacts.digest(self.adapter / "result.json")
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(
            patch.object(
                training, "installation", return_value={"python": sys.executable}
            )
        )
        self.stack.enter_context(
            patch.object(installer, "verify_bundle", return_value=self.bundle.name)
        )
        self.stack.enter_context(patch.object(artifacts, "verify_model"))
        self.child = self.stack.enter_context(patch.object(training.subprocess, "run"))

    def test_export_uses_verified_own_library_without_stopping_inference(self) -> None:
        with artifacts.instance_lock(self.inference, "runtime.lock"):
            training.export(self.root, self.inference, self.adapter, self.sha)
        self.child.assert_called_once()
        args = self.child.call_args.args[0]
        self.assertIn(str(self.bundle / "engine/gguf-py"), args)
        self.assertIn(str(self.root / "exports" / self.sha), args)
        self.assertEqual(self.child.call_args.kwargs["timeout"], 120)
        self.assertNotIn("--request", args)
        self.assertNotIn("HF_TOKEN", self.child.call_args.kwargs["env"])

    def test_foreign_adapter_and_altered_result_never_start_a_child(self) -> None:
        for adapter, sha in (
            (self.root / "elsewhere" / self.adapter.name, self.sha),
            (self.adapter, "c" * 64),
        ):
            with self.assertRaisesRegex(ValueError, "OWN_CANDIDATE"):
                training.export(self.root, self.inference, adapter, sha)
        self.child.assert_not_called()

    def test_modified_engine_and_existing_export_fail_closed(self) -> None:
        with (
            patch.object(installer, "verify_bundle", return_value="wrong"),
            self.assertRaisesRegex(ValueError, "ENGINE_PROVENANCE"),
        ):
            training.export(self.root, self.inference, self.adapter, self.sha)
        output = self.root / "exports" / self.sha
        output.mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "OUTPUT_PRESERVED"):
            training.export(self.root, self.inference, self.adapter, self.sha)
        self.child.assert_not_called()


if __name__ == "__main__":
    unittest.main()
