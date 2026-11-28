"""Reference closure must be checked even when every artifact digest matches."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import check_contract_digests as gate


class ContractReferenceTests(unittest.TestCase):
    def test_repair_changes_only_exact_canonical_types_not_legacy_wire(self) -> None:
        root = Path(__file__).resolve().parents[1]
        expected_types = {
            "UuidV7": "cd7f78bbd629521987bb93b6280be9ae5f81e9a08dd9583ec0c7b637ef0cd9a2",
            "UuidV7Urn": "6f7d96eb9f8704573cc6da1e0c049715184ab66717794190735d5251f244dcfd",
            "Probability": "9ec61191bcefa4cbe12c424820c0e877eabad18bdf6c2fa46bf6b4d661201c16",
        }
        for owner, version, events, asyncapi in [
            (
                "advance-screening",
                "1.1.2",
                "c2c253173f56339de3678cf89591475275b676d172f630094da9862bf864a71b",
                "6c8794712bc912180bda1890f6316f09b6f1986227138bd955a124f62ecec5a4",
            ),
            (
                "zone-ingestion",
                "1.0.1",
                "be8c542f0eac05cc705dfa5f920d35ba3cd7e0732783ccbe50745c4852673724",
                "9502855cd5c7809bde6a1ae909c34e588e0d5bcf410d4892bd77d685d09e7f7f",
            ),
        ]:
            with self.subTest(owner=owner):
                bundle = root / "services/discovery-engine" / owner / "contracts"
                common = json.loads(
                    (bundle / "schemas/common.schema.json").read_bytes()
                )
                for name, expected in expected_types.items():
                    value = common["$defs"].pop(name)
                    self.assertEqual(
                        hashlib.sha256(
                            json.dumps(
                                value, sort_keys=True, separators=(",", ":")
                            ).encode()
                        ).hexdigest(),
                        expected,
                    )
                self.assertEqual(
                    hashlib.sha256(
                        json.dumps(
                            common, sort_keys=True, separators=(",", ":")
                        ).encode()
                    ).hexdigest(),
                    "42dfee15c02a919b85da769b12611d478e843b4c4667fb78f832a19bc7ed34f4",
                )
                for relative, expected in [
                    ("schemas/events.schema.json", events),
                    ("asyncapi.json", asyncapi),
                ]:
                    self.assertEqual(
                        hashlib.sha256((bundle / relative).read_bytes()).hexdigest(),
                        expected,
                    )
                manifest = json.loads((bundle / "manifest.json").read_bytes())
                self.assertEqual(manifest["artifact_version"], version)
                self.assertEqual(
                    manifest["restored_common_definitions_provenance"],
                    {
                        "repository": "https://github.com/sapogov1978/AELEV",
                        "source_commit": "24937b4071e1710e263516979e45172bbac75bb8",
                        "source_path": "shared/contracts/schemas/common.schema.json",
                        "source_file_sha256": "08eb8291728109e2b18a08f9153b851ba811d9037fc7dbfa760f2dd8d7e140b9",
                        "definitions": ["UuidV7", "UuidV7Urn", "Probability"],
                    },
                )

    def test_actual_retained_bundles_are_reference_closed(self) -> None:
        root = Path(__file__).resolve().parents[1]
        for owner in ["advance-screening", "zone-ingestion"]:
            with self.subTest(owner=owner):
                bundle = root / "services/discovery-engine" / owner / "contracts"
                manifest = json.loads((bundle / "manifest.json").read_bytes())
                documents = {
                    name: json.loads((bundle / name).read_bytes())
                    for name in manifest["files"]
                    if name.endswith(".json")
                }
                self.assertEqual(gate.artifact_reference_errors(documents), [])

    def bundle(self, root: Path, documents: dict, owner: str = "owner") -> Path:
        bundle = root / "services" / owner / "contracts"
        files = {}
        for name, value in documents.items():
            path = bundle / name
            path.parent.mkdir(parents=True, exist_ok=True)
            raw = (json.dumps(value) + "\n").encode()
            path.write_bytes(raw)
            files[name] = hashlib.sha256(raw).hexdigest()
        raw = (json.dumps({"files": files}) + "\n").encode()
        (bundle / "manifest.json").write_bytes(raw)
        (bundle / "manifest.sha256").write_text(hashlib.sha256(raw).hexdigest() + "\n")
        return bundle

    def check(self, root: Path) -> tuple[int, str]:
        errors = io.StringIO()
        with (
            patch("sys.argv", ["check_contract_digests", str(root)]),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(errors),
        ):
            code = gate.main()
        return code, errors.getvalue()

    def test_dangling_fragment_rejected_with_valid_file_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.bundle(
                root,
                {
                    "schemas/common.schema.json": {"$defs": {"Present": {}}},
                    "schemas/use.schema.json": {
                        "$ref": "common.schema.json#/$defs/Missing"
                    },
                },
            )
            code, error = self.check(root)
            self.assertNotEqual(code, 0)
            self.assertIn("Missing", error)

    def test_duplicate_root_schema_ids_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.bundle(
                root,
                {
                    "schemas/one.schema.json": {
                        "$id": "https://schemas.example/one",
                        "type": "string",
                    },
                    "schemas/two.schema.json": {
                        "$id": "https://schemas.example/one",
                        "type": "number",
                    },
                },
            )
            self.assertNotEqual(self.check(root)[0], 0)

    def test_root_id_aliases_cannot_create_two_resource_owners(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.bundle(
                root,
                {
                    "schemas/one.schema.json": {
                        "$id": "https://SCHEMAS.example/a/../same"
                    },
                    "schemas/two.schema.json": {"$id": "https://schemas.example/same"},
                },
            )
            self.assertNotEqual(self.check(root)[0], 0)

    def test_separate_owner_bundles_do_not_share_a_global_resolver(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for owner, kind in [("first", "string"), ("second", "number")]:
                self.bundle(
                    root,
                    {
                        "schemas/common.schema.json": {
                            "$id": "https://schemas.example/common",
                            "type": kind,
                        }
                    },
                    owner,
                )
            self.assertEqual(self.check(root)[0], 0)

    def test_missing_local_file_rejected_in_asyncapi(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.bundle(
                root,
                {
                    "asyncapi.json": {
                        "components": {
                            "messages": {
                                "Input": {
                                    "payload": {
                                        "$ref": "schemas/missing.schema.json#/$defs/Input"
                                    }
                                }
                            }
                        }
                    }
                },
            )
            self.assertNotEqual(self.check(root)[0], 0)

    def test_pointer_escaping_arrays_and_example_data(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.bundle(
                root,
                {
                    "schemas/use.schema.json": {
                        "$defs": {"a/b~c": {}},
                        "allOf": [{"$ref": "#/$defs/a~1b~0c"}, {"$ref": "#/allOf/0"}],
                    },
                    "examples/input.json": {"$ref": "user-content-not-a-schema"},
                },
            )
            self.assertEqual(self.check(root)[0], 0)

    def test_user_data_is_not_a_named_schema_wrapper(self) -> None:
        payload = {"schemas": {"user": {"$ref": "literal-user-value"}}}
        disguised = {
            **payload,
            "artifact_version": "example",
            "canonical_source": "example",
            "source_digest": "a" * 64,
        }
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            bundle = self.bundle(
                root,
                {
                    "schemas/real.schema.json": {"type": "object"},
                    "examples/plain.json": payload,
                    "examples/disguised.json": disguised,
                    "unknown-wrapper.json": payload,
                },
            )
            before = {
                p.relative_to(root): p.read_bytes()
                for p in root.rglob("*")
                if p.is_file()
            }
            self.assertEqual(self.check(root)[0], 0)
            self.assertEqual(
                before,
                {
                    p.relative_to(root): p.read_bytes()
                    for p in root.rglob("*")
                    if p.is_file()
                },
            )
            self.assertTrue(bundle.is_dir())

    def test_named_properties_and_definitions_are_not_annotations(self) -> None:
        for namespace in ["properties", "$defs", "patternProperties"]:
            for name in ["examples", "example", "default", "enum", "const"]:
                with self.subTest(namespace=namespace, name=name):
                    schema = {namespace: {name: {"$ref": "#/$defs/Missing"}}}
                    self.assertTrue(
                        gate.artifact_reference_errors({"schema.schema.json": schema})
                    )
        schema = {
            "examples": [{"$ref": "literal-data"}],
            "default": {"$ref": "literal-data"},
        }
        self.assertEqual(
            gate.artifact_reference_errors({"schema.schema.json": schema}), []
        )

    def test_unsupported_nested_base_or_remote_reference_rejected(self) -> None:
        for schema in [
            {"$defs": {"Scoped": {"$id": "new-base", "type": "string"}}},
            {"$ref": "https://remote.invalid/schema#/$defs/Value"},
        ]:
            with self.subTest(
                schema=schema
            ), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.bundle(root, {"schemas/use.schema.json": schema})
                self.assertNotEqual(self.check(root)[0], 0)

    def test_invalid_pointer_and_owner_escape_rejected(self) -> None:
        for reference in [
            "#/$defs/a~2b",
            "#/allOf/01",
            "../../../other/contracts/schema.json#",
            "#anchor",
        ]:
            with self.subTest(
                reference=reference
            ), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.bundle(
                    root,
                    {
                        "schemas/use.schema.json": {
                            "$defs": {"a~2b": {}},
                            "allOf": [{}],
                            "$ref": reference,
                        }
                    },
                )
                self.assertNotEqual(self.check(root)[0], 0)


if __name__ == "__main__":
    unittest.main()
