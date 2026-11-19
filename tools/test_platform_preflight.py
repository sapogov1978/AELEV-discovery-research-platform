"""Protect the preflight boundary against drift and ambiguous release bindings."""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import platform_preflight as subject


class PlatformPreflightTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.lock = subject.load_lock(subject.ROOT / "dependencies/platform.lock.json")

    def load_changed(self, value: dict) -> dict:
        path = self.root / "lock.json"
        path.write_text(json.dumps(value))
        return subject.load_lock(path)

    def test_all_five_repositories_are_fixed(self) -> None:
        repositories = {
            row["repository"] for row in self.lock["sources"] + self.lock["images"]
        }
        self.assertEqual(len(repositories), 5)
        self.assertEqual(len(self.lock["images"]), 4)

    def test_duplicate_json_keys_are_rejected(self) -> None:
        path = self.root / "duplicate.json"
        path.write_text('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_DUPLICATE_JSON_KEY"
        ):
            subject.read(path)

    def test_unpublished_candidate_requires_explicit_null_url_and_candidate_status(
        self,
    ) -> None:
        for status, url in [
            ("SOURCE_RELEASE_CANDIDATE", None),
            ("SOURCE_RELEASE_CANDIDATE", "https://untrusted.invalid/source.zip"),
            ("RELEASE_ADMITTED", None),
        ]:
            value = copy.deepcopy(self.lock)
            value["sources"][0].update(admission_status=status, archive_url=url)
            with self.subTest(status=status, url=url):
                if status == "SOURCE_RELEASE_CANDIDATE" and url is None:
                    self.assertEqual(
                        self.load_changed(value)["sources"][0]["archive_url"], None
                    )
                else:
                    with self.assertRaisesRegex(
                        subject.PreflightError, "PLATFORM_RELEASE_URL_INVALID"
                    ):
                        self.load_changed(value)
        value = copy.deepcopy(self.lock)
        value["sources"][0]["admission_status"] = "SOURCE_RELEASE_CANDIDATE"
        del value["sources"][0]["archive_url"]
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_RELEASE_URL_INVALID"
        ):
            self.load_changed(value)

    def test_unknown_or_duplicate_repository_is_rejected(self) -> None:
        for change in ("missing", "duplicate", "different"):
            value = copy.deepcopy(self.lock)
            if change == "missing":
                value["images"].pop()
            elif change == "duplicate":
                value["images"][1] = value["images"][0]
            else:
                value["images"][0]["repository"] = "different/project"
            with self.subTest(change=change), self.assertRaises(subject.PreflightError):
                self.load_changed(value)

    def test_mutable_image_and_wrong_workflow_identity_are_rejected(self) -> None:
        for key, text in (
            ("image", "ghcr.io/sapogov1978/aelev-translation-provider:latest"),
            (
                "signature_identity",
                "https://github.com/sapogov1978/AELEV-translation-provider/.github/workflows/release.yml@refs/heads/main",
            ),
        ):
            value = copy.deepcopy(self.lock)
            value["images"][0][key] = text
            with self.subTest(key=key), self.assertRaises(subject.PreflightError):
                self.load_changed(value)

    def fencer_admission(self, lock: dict) -> dict:
        pin = next(row for row in lock["images"] if row["id"] == "postgresql-fencer")
        return {
            "ssh_fencer_image_admission": {
                "status": "COMPONENT_IMAGE_ADMITTED",
                "image": pin["image"],
                "source_commit": pin["source_commit"],
            }
        }

    def test_fencer_admission_can_bind_a_separate_component_source(self) -> None:
        value = copy.deepcopy(self.lock)
        value["images"][-1]["source_commit"] = "a" * 40
        lock = self.load_changed(value)
        subject.check_fencer_admission(lock, self.fencer_admission(lock))

    def test_fencer_requires_matching_component_admission(self) -> None:
        for change in ("missing", "status", "image", "source_commit"):
            admission = self.fencer_admission(self.lock)
            if change == "missing":
                admission.clear()
            else:
                admission["ssh_fencer_image_admission"][change] = "different"
            with (
                self.subTest(change=change),
                self.assertRaisesRegex(
                    subject.PreflightError, "PLATFORM_FENCER_ADMISSION_MISMATCH"
                ),
            ):
                subject.check_fencer_admission(self.lock, admission)

    def test_preflight_rejects_wrong_component_admission_before_placement(self) -> None:
        sources = self.root / "sources.json"
        sources.write_text(
            json.dumps({name: {} for name in subject.SOURCE_REPOSITORIES})
        )
        inventory = self.root / "inventory.json"
        inventory.write_text('{"instances":[]}')
        admission = self.fencer_admission(self.lock)
        admission["ssh_fencer_image_admission"]["source_commit"] = "a" * 40
        with (
            mock.patch.object(
                subject, "verify_source", return_value=(self.root, admission)
            ),
            mock.patch.object(subject.subprocess, "run") as run,
            self.assertRaisesRegex(
                subject.PreflightError, "PLATFORM_FENCER_ADMISSION_MISMATCH"
            ),
        ):
            subject.preflight(
                subject.ROOT / "dependencies/platform.lock.json",
                sources,
                inventory,
                Path(__file__),
            )
        run.assert_not_called()

    def test_provider_cannot_be_rebound_to_another_role(self) -> None:
        value = copy.deepcopy(self.lock)
        value["images"][0]["role"] = "platform-infrastructure/postgresql-1"
        with self.assertRaises(subject.PreflightError):
            self.load_changed(value)

    def test_each_replica_must_use_the_pinned_image(self) -> None:
        inventory = {
            "instances": [
                {"role": row["role"], "image": row["image"]}
                for row in self.lock["images"]
            ]
        }
        subject.check_image_bindings(self.lock, inventory)
        replica = copy.deepcopy(inventory["instances"][1])
        replica["image"] = (
            "ghcr.io/sapogov1978/aelev-advance-screening-provider@sha256:" + "a" * 64
        )
        inventory["instances"].append(replica)
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_IMAGE_BINDING_MISMATCH"
        ):
            subject.check_image_bindings(self.lock, inventory)

    def test_provider_source_build_is_rejected(self) -> None:
        inventory = {
            "instances": [
                {"role": row["role"], "image": row["image"]}
                for row in self.lock["images"]
            ]
        }
        inventory["instances"][0]["build"] = {"recipe": "untrusted"}
        with self.assertRaises(subject.PreflightError):
            subject.check_image_bindings(self.lock, inventory)

    def source(
        self, name: str = "entry.py", *, candidate: bool = False
    ) -> tuple[dict, dict]:
        data = b"pass\n"
        archive = self.root / "source.zip"
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_STORED) as output:
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            output.writestr(entry, data)
        pin = copy.deepcopy(self.lock["sources"][0])
        if candidate:
            pin.update(archive_url=None, admission_status="SOURCE_RELEASE_CANDIDATE")
        pin["archive_sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        manifest = {
            key: pin[key]
            for key in ("repository", "version", "source_commit", "archive_sha256")
        }
        manifest.update(
            {
                "schema_version": 2,
                "excluded_roots": [".codex", "graphify-out"],
                "files": {
                    name: {"sha256": hashlib.sha256(data).hexdigest(), "text": True}
                },
            }
        )
        manifest_path = self.root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest))
        admission_path = self.root / "admission.json"
        admission_path.write_text(
            json.dumps(
                {
                    "status": pin["admission_status"],
                    "source_commit": pin["source_commit"],
                    "version": pin["version"],
                    "source_archive_sha256": pin["archive_sha256"],
                }
            )
        )
        pin["manifest_sha256"] = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
        pin["admission_sha256"] = hashlib.sha256(
            admission_path.read_bytes()
        ).hexdigest()
        tree = self.root / "source"
        tree.mkdir()
        if name == "entry.py":
            (tree / name).write_bytes(data)
            (tree / name).chmod(0o644)
        return pin, {
            "manifest": str(manifest_path),
            "archive": str(archive),
            "admission": str(admission_path),
            "root": str(tree),
        }

    def test_verified_source_then_changed_content_is_rejected(self) -> None:
        pin, source = self.source()
        subject.verify_source(pin, source)
        (Path(source["root"]) / "entry.py").write_text("raise RuntimeError\n")
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_TREE_CHANGED"
        ):
            subject.verify_source(pin, source)

    def test_unpublished_candidate_still_verifies_actual_artifacts_and_tree(
        self,
    ) -> None:
        pin, source = self.source(candidate=True)
        value = copy.deepcopy(self.lock)
        value["sources"][0] = pin
        verified = self.load_changed(value)
        subject.verify_source(verified["sources"][0], source)
        (Path(source["root"]) / "entry.py").write_text("changed candidate\n")
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_TREE_CHANGED"
        ):
            subject.verify_source(verified["sources"][0], source)

    def test_untracked_code_is_rejected(self) -> None:
        pin, source = self.source()
        (Path(source["root"]) / "injected.py").write_text("pass\n")
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_TREE_CHANGED"
        ):
            subject.verify_source(pin, source)

    def test_traversal_is_rejected_before_reading_outside_source(self) -> None:
        pin, source = self.source("../outside.py")
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_MEMBER_INVALID"
        ):
            subject.verify_source(pin, source)

    def test_changed_archive_and_materialized_mode_are_rejected(self) -> None:
        pin, source = self.source()
        path = Path(source["archive"])
        path.write_bytes(path.read_bytes() + b"extra")
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_ARTIFACT_CHANGED"
        ):
            subject.verify_source(pin, source)
        path.write_bytes(path.read_bytes()[:-5])
        (Path(source["root"]) / "entry.py").chmod(0o600)
        with self.assertRaisesRegex(
            subject.PreflightError, "PLATFORM_SOURCE_TREE_CHANGED"
        ):
            subject.verify_source(pin, source)

    def test_signature_failure_does_not_export_private_diagnostics(self) -> None:
        with mock.patch.object(
            subject.subprocess,
            "run",
            side_effect=[
                mock.Mock(
                    returncode=0,
                    stdout='{"gitVersion":"v3.1.4","gitTreeState":"clean"}',
                ),
                mock.Mock(returncode=1, stderr="private test diagnostic"),
            ],
        ) as run:
            with self.assertRaises(subject.PreflightError) as error:
                subject.verify_signatures(self.lock["images"], Path(__file__))
        self.assertEqual(str(error.exception), "PLATFORM_IMAGE_SIGNATURE_INVALID")
        args = run.call_args.args[0]
        self.assertIn("--certificate-github-workflow-sha", args)
        self.assertIn(self.lock["images"][0]["source_commit"], args)

    def test_successful_exit_with_no_signature_payload_is_rejected(self) -> None:
        with mock.patch.object(
            subject.subprocess,
            "run",
            side_effect=[
                mock.Mock(
                    returncode=0,
                    stdout='{"gitVersion":"v3.1.4","gitTreeState":"clean"}',
                ),
                mock.Mock(returncode=0, stdout="[]"),
            ],
        ):
            with self.assertRaisesRegex(
                subject.PreflightError, "PLATFORM_IMAGE_SIGNATURE_INVALID"
            ):
                subject.verify_signatures(self.lock["images"], Path(__file__))

    def test_other_cosign_version_is_rejected(self) -> None:
        with mock.patch.object(
            subject.subprocess,
            "run",
            return_value=mock.Mock(
                returncode=0, stdout='{"gitVersion":"v2.0.0","gitTreeState":"clean"}'
            ),
        ):
            with self.assertRaisesRegex(
                subject.PreflightError, "PLATFORM_COSIGN_VERSION_INVALID"
            ):
                subject.verify_signatures(self.lock["images"], Path(__file__))

    def test_validator_receives_the_checked_snapshot_when_input_changes(self) -> None:
        inventory = {
            "instances": [
                {"role": row["role"], "image": row["image"]}
                for row in self.lock["images"]
            ]
        }
        inventory_path = self.root / "inventory.json"
        inventory_path.write_text(json.dumps(inventory))
        sources_path = self.root / "sources.json"
        sources_path.write_text(
            json.dumps({name: {} for name in subject.SOURCE_REPOSITORIES})
        )
        roots = {}
        for name in subject.SOURCE_REPOSITORIES:
            root = self.root / name
            root.mkdir()
            product = (
                "platform-infrastructure"
                if name == "infrastructure"
                else "discovery-research-platform"
            )
            roles = [
                {"id": value.split("/")[1], "opaque": True}
                for key, value in subject.IMAGE_ROLES.items()
                if key != "postgresql-fencer" and value.startswith(product + "/")
            ]
            (root / "deployment-catalog.json").write_text(
                json.dumps({"product": product, "roles": roles})
            )
            roots[name] = root

        def validator(command, **kwargs):
            inventory_path.write_text('{"instances":[]}')
            snapshot = Path(command[command.index("--inventory") + 1])
            self.assertNotEqual(snapshot, inventory_path)
            self.assertEqual(json.loads(snapshot.read_text()), inventory)
            self.assertEqual(snapshot.stat().st_mode & 0o777, 0o600)
            return mock.Mock(
                returncode=0,
                stdout='{"status":"VALIDATED_INVENTORY","ready_to_start":false}',
            )

        with (
            mock.patch.object(
                subject,
                "verify_source",
                side_effect=lambda pin, _: (
                    roots[pin["id"]],
                    self.fencer_admission(self.lock),
                ),
            ),
            mock.patch.object(subject, "verify_signatures"),
            mock.patch.object(subject.subprocess, "run", side_effect=validator),
        ):
            result = subject.preflight(
                subject.ROOT / "dependencies/platform.lock.json",
                sources_path,
                inventory_path,
                Path(__file__),
            )
        self.assertEqual(
            result["inventory_sha256"],
            hashlib.sha256(subject.canonical(inventory)).hexdigest(),
        )
        self.assertEqual(result["source_artifacts_verified"], 2)
        self.assertEqual(result["source_releases_verified"], 2)
        self.assertEqual(result["unpublished_candidate_sources"], [])
        local_lock = copy.deepcopy(self.lock)
        local_lock["sources"][0].update(
            archive_url=None, admission_status="SOURCE_RELEASE_CANDIDATE"
        )
        lock_path = self.root / "candidate-lock.json"
        lock_path.write_text(json.dumps(local_lock))
        inventory_path.write_text(json.dumps(inventory))
        with (
            mock.patch.object(
                subject,
                "verify_source",
                side_effect=lambda pin, _: (
                    roots[pin["id"]],
                    self.fencer_admission(local_lock),
                ),
            ),
            mock.patch.object(subject, "verify_signatures") as signatures,
            mock.patch.object(subject.subprocess, "run", side_effect=validator),
        ):
            candidate = subject.preflight(
                lock_path, sources_path, inventory_path, Path(__file__)
            )
        signatures.assert_called_once_with(local_lock["images"], Path(__file__))
        self.assertEqual(candidate["source_artifacts_verified"], 2)
        self.assertEqual(candidate["source_releases_verified"], 1)
        self.assertEqual(candidate["unpublished_candidate_sources"], ["infrastructure"])


if __name__ == "__main__":
    unittest.main()
