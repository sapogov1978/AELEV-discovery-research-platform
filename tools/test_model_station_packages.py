"""Source kit integrity must reject tampering, traversal and private files."""

import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path

from package_model_stations import archive_files, digest, public_path, verify


def archive(entries: list[tuple[str, bytes]]) -> io.BytesIO:
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w") as stream:
        for name, content in entries:
            member = tarfile.TarInfo(name)
            member.size = len(content)
            stream.addfile(member, io.BytesIO(content))
    result.seek(0)
    return result


class StationPackageTest(unittest.TestCase):
    def test_private_material_and_nonportable_names_are_rejected(self) -> None:
        for name in (
            "../file",
            "/file",
            "a/../file",
            "a\\file",
            "C:/escape",
            "source.py:stream",
            ".env",
            ".env.backup",
            "compute.env",
            "secrets/client.crt",
            "a/client.key",
            "model.gguf",
        ):
            with self.subTest(name=name):
                self.assertFalse(public_path(name))
        self.assertTrue(public_path("compute.env.example"))
        self.assertTrue(public_path("secrets/README.md"))

    def test_duplicate_and_traversal_members_are_rejected(self) -> None:
        for entries in ([("../escape", b"")], [("a", b"1"), ("a", b"2")]):
            with self.assertRaises(ValueError):
                archive_files(archive(entries))

    def test_archive_symlinks_are_rejected(self) -> None:
        content = io.BytesIO()
        with tarfile.open(fileobj=content, mode="w") as stream:
            link = tarfile.TarInfo("source.py")
            link.type = tarfile.SYMTYPE
            link.linkname = "/private/source.py"
            stream.addfile(link)
        content.seek(0)
        with self.assertRaises(ValueError):
            archive_files(content)

    def test_tampering_and_extra_files_cannot_pass_verification(self) -> None:
        manifest = {
            "schema_version": 1,
            "kind": "MODEL_STATION_SOURCE_KIT",
            "owner": "translator",
            "runtime_admission": "NOT_EVALUATED",
            "files": {"source.py": digest(b"original")},
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "kit.tar"
            for entries in (
                [("source.py", b"changed")],
                [("source.py", b"original"), ("extra", b"")],
            ):
                path.write_bytes(
                    archive(
                        [*entries, ("PACKAGE.json", json.dumps(manifest).encode())]
                    ).getvalue()
                )
                with self.assertRaises(ValueError):
                    verify(path)
            path.write_bytes(
                archive(
                    [
                        ("source.py", b"original"),
                        ("PACKAGE.json", json.dumps(manifest).encode()),
                    ]
                ).getvalue()
            )
            self.assertEqual(verify(path)["runtime_admission"], "NOT_EVALUATED")


if __name__ == "__main__":
    unittest.main()
