#!/usr/bin/env python3
"""Verify service-owned contract checksums and every file pinned by a manifest."""

from __future__ import annotations

import hashlib
import json
import posixpath
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit


def _references(
    value: Any, location: str = "", *, namespace: bool = False
) -> list[tuple[str, str, str]]:
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if (
                not namespace
                and key in {"$ref", "$id", "$dynamicRef"}
                and isinstance(item, str)
            ):
                found.append((key, item, location))
            if namespace or key not in {
                "const",
                "enum",
                "default",
                "example",
                "examples",
            }:
                named_children = not namespace and key in {
                    "$defs",
                    "definitions",
                    "properties",
                    "patternProperties",
                    "dependentSchemas",
                    "dependencies",
                    "schemas",
                    "messages",
                    "channels",
                    "operations",
                    "servers",
                    "parameters",
                    "replies",
                    "securitySchemes",
                    "correlationIds",
                    "serverBindings",
                    "channelBindings",
                    "operationBindings",
                    "messageBindings",
                }
                found.extend(
                    _references(item, location + "/" + key, namespace=named_children)
                )
    elif isinstance(value, list):
        for index, item in enumerate(value):
            found.extend(_references(item, location + "/" + str(index)))
    return found


def _pointer(document: Any, fragment: str) -> None:
    if re.search(r"%(?![a-fA-F0-9]{2})", fragment):
        raise ValueError("invalid URI fragment escape")
    pointer = unquote(fragment, errors="strict")
    if not pointer:
        return
    if not pointer.startswith("/"):
        raise ValueError("unsupported non-pointer fragment")
    for encoded in pointer[1:].split("/"):
        if re.search(r"~(?![01])", encoded):
            raise ValueError("invalid JSON Pointer escape")
        token = encoded.replace("~1", "/").replace("~0", "~")
        if isinstance(document, dict) and token in document:
            document = document[token]
        elif (
            isinstance(document, list)
            and re.fullmatch(r"0|[1-9][0-9]*", token)
            and int(token) < len(document)
        ):
            document = document[int(token)]
        else:
            raise ValueError("missing JSON Pointer target")


def reference_errors(documents: dict[str, Any]) -> list[str]:
    """Check one published local-file bundle; never fetch or merge owner scopes.

    Root IDs retain their published identities and must be unique in this bundle.
    Nested bases, dynamic/remote references and anchors require a future explicit
    resolver contract; this checker does not claim general Draft resolution.
    """
    errors: list[str] = []
    identities: dict[str, str] = {}
    for name, document in documents.items():
        identity = document.get("$id") if isinstance(document, dict) else None
        if isinstance(identity, str):
            uri = urlsplit(identity)
            if not uri.scheme or uri.fragment:
                errors.append(f"unsupported root schema $id: {name}")
            normalized = urlunsplit(
                (
                    uri.scheme.lower(),
                    uri.netloc.lower(),
                    posixpath.normpath(uri.path) if uri.path else "",
                    uri.query,
                    "",
                )
            )
            if normalized in identities:
                errors.append(
                    f"duplicate schema $id: {name} and {identities[normalized]}"
                )
            identities[normalized] = name
        for kind, reference, location in _references(document):
            if kind == "$id":
                if location:
                    errors.append(f"unsupported nested schema $id: {name}{location}")
                continue
            try:
                uri = urlsplit(reference)
                if kind != "$ref" or uri.scheme or uri.netloc or uri.query:
                    raise ValueError("unsupported non-local reference")
                if re.search(r"%(?![a-fA-F0-9]{2})", uri.path):
                    raise ValueError("invalid reference path escape")
                path = unquote(uri.path, errors="strict")
                if "\\" in path or path.startswith("/"):
                    raise ValueError("reference escapes bundle")
                target = (
                    posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
                    if path
                    else name
                )
                if target == ".." or target.startswith("../"):
                    raise ValueError("reference escapes bundle")
                if target not in documents:
                    raise ValueError("missing local reference file")
                _pointer(documents[target], uri.fragment)
            except (ValueError, UnicodeError) as error:
                errors.append(
                    f"contract reference {name}{location}: {reference}: {error}"
                )
    return errors


def artifact_reference_errors(documents: dict[str, Any]) -> list[str]:
    """Examples and manifest metadata are data, not arbitrary schema resources."""
    schemas = {
        name: value
        for name, value in documents.items()
        if name.endswith(".schema.json")
        or Path(name).name == "asyncapi.json"
        or isinstance(value, dict)
        and "$schema" in value
    }
    errors = reference_errors(schemas)
    # The named schemas in the published PMS wrapper are independent inlined
    # schema resources. Their current definitions have no external references.
    for name, value in documents.items():
        if (
            name in schemas
            or len(Path(name).parts) != 1
            or not isinstance(value, dict)
            or set(value)
            != {"artifact_version", "canonical_source", "schemas", "source_digest"}
            or any(
                not isinstance(value[key], str) or not value[key]
                for key in ["artifact_version", "canonical_source", "source_digest"]
            )
        ):
            continue
        embedded = value.get("schemas")
        if isinstance(embedded, dict):
            for key, schema in embedded.items():
                if isinstance(schema, dict):
                    errors.extend(reference_errors({f"{name}/{key}": schema}))
    return errors


def main() -> int:
    root = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    errors = []
    checked = 0
    for checksum in sorted((root / "services").rglob("*.sha256")):
        if "contracts" not in checksum.parts:
            continue
        artifact = checksum.with_suffix(".json")
        expected = checksum.read_text(encoding="utf-8").strip()
        if not artifact.is_file() or re.fullmatch(r"[0-9a-f]{64}", expected) is None:
            errors.append(f"invalid contract checksum: {checksum.relative_to(root)}")
            continue
        checked += 1
        if hashlib.sha256(artifact.read_bytes()).hexdigest() != expected:
            errors.append(f"contract digest mismatch: {artifact.relative_to(root)}")
        if artifact.name != "manifest.json":
            errors.extend(
                f"{artifact.relative_to(root)}: {error}"
                for error in artifact_reference_errors(
                    {artifact.name: json.loads(artifact.read_bytes())}
                )
            )
            continue
        manifest = json.loads(artifact.read_text(encoding="utf-8"))
        documents: dict[str, Any] = {}
        for relative, expected_file in manifest.get("files", {}).items():
            path = (artifact.parent / relative).resolve()
            if not path.is_relative_to(artifact.parent) or not path.is_file():
                errors.append(f"invalid contract manifest file: {relative}")
                continue
            checked += 1
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected_file:
                errors.append(
                    f"contract file digest mismatch: {path.relative_to(root)}"
                )
            if path.suffix == ".json":
                documents[relative] = json.loads(path.read_bytes())
        errors.extend(
            f"{artifact.relative_to(root)}: {error}"
            for error in artifact_reference_errors(documents)
        )
    if checked == 0:
        errors.append("no service-owned contract checksums found")
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"Contract digest validation passed: {checked} pinned artifacts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
