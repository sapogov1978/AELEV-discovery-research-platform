"""Owned immutable normalized-revision artifact stores."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import boto3
from botocore.exceptions import ClientError

if TYPE_CHECKING:
    from mypy_boto3_s3 import S3Client
    from mypy_boto3_s3.type_defs import ObjectIdentifierTypeDef


class LocalArtifactStore:
    def __init__(self, root: Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)

    def put(self, source: Path, key: str, expected_digest: str) -> str:
        target = self._target(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if _digest(target) != expected_digest:
                raise ValueError("immutable artifact key has different content")
            return key
        temporary = target.with_suffix(target.suffix + ".tmp")
        shutil.copyfile(source, temporary)
        if _digest(temporary) != expected_digest:
            temporary.unlink(missing_ok=True)
            raise ValueError("artifact digest mismatch")
        temporary.replace(target)
        return key

    def materialize(self, key: str, destination: Path) -> Path:
        source = self._target(key)
        if not source.is_file():
            raise FileNotFoundError(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return destination

    def digest(self, key: str) -> str:
        source = self._target(key)
        if not source.is_file():
            raise FileNotFoundError(key)
        return _digest(source)

    def delete(self, key: str) -> None:
        self._target(key).unlink(missing_ok=True)

    def _target(self, key: str) -> Path:
        target = (self._root / key).resolve()
        if self._root.resolve() not in target.parents:
            raise ValueError("artifact key escapes owned root")
        return target


class S3ArtifactStore:
    def __init__(
        self,
        *,
        endpoint_url: str,
        bucket: str,
        access_key: str,
        secret_key: str,
    ) -> None:
        self._bucket = bucket
        self._client: S3Client = (
            boto3.client(  # pyright: ignore[reportUnknownMemberType]
                "s3",
                endpoint_url=endpoint_url,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
            )
        )

    def put(self, source: Path, key: str, expected_digest: str) -> str:
        if _digest(source) != expected_digest:
            raise ValueError("artifact digest mismatch")
        try:
            existing = self._client.head_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
            if status != 404:
                raise
        else:
            if existing.get("Metadata", {}).get("sha256") != expected_digest[7:]:
                raise ValueError("immutable artifact key has different content")
            return key
        self._client.upload_file(
            str(source),
            self._bucket,
            key,
            ExtraArgs={"Metadata": {"sha256": expected_digest[7:]}},
        )
        return key

    def materialize(self, key: str, destination: Path) -> Path:
        destination.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self._bucket, key, str(destination))
        return destination

    def digest(self, key: str) -> str:
        response = self._client.get_object(Bucket=self._bucket, Key=key)
        body = response["Body"]
        value = hashlib.sha256()
        try:
            for chunk in body.iter_chunks(chunk_size=1024 * 1024):
                value.update(chunk)
        finally:
            body.close()
        return f"sha256:{value.hexdigest()}"

    def delete(self, key: str) -> None:
        versioned_objects: list[ObjectIdentifierTypeDef] = []
        paginator = self._client.get_paginator("list_object_versions")
        for page in paginator.paginate(Bucket=self._bucket, Prefix=key):
            for field in ("Versions", "DeleteMarkers"):
                for item in page.get(field, []):
                    if item.get("Key") == key and item.get("VersionId"):
                        versioned_objects.append(
                            {"Key": key, "VersionId": str(item["VersionId"])}
                        )
        if versioned_objects:
            for offset in range(0, len(versioned_objects), 1000):
                response = self._client.delete_objects(
                    Bucket=self._bucket,
                    Delete={
                        "Objects": versioned_objects[offset : offset + 1000],
                        "Quiet": True,
                    },
                )
                if response.get("Errors"):
                    raise PermissionError("S3 rejected versioned artifact deletion")
        else:
            self._client.delete_object(Bucket=self._bucket, Key=key)


def _digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            value.update(chunk)
    return f"sha256:{value.hexdigest()}"
