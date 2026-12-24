import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

from scripts.ai14.snapshot import selected
from scripts.ai14.verify_source import digest, verify


class SourceCheck(unittest.TestCase):
    def test_local_settings_and_runtime_files_excluded(self):
        for name in (".env", ".env.test", "deploy/.env.prod", "deploy/certs/site.key", "logs/review.txt",
                     "var/private/case.pdf", "desktop/node_modules/data.json", "desktop/src-tauri/target/temp.rs"):
            self.assertFalse(selected(Path(name)), name)
        for name in ("README.md", ".env.test.example", "desktop/.gitignore", "deploy/Dockerfile", "apps/practice/access.py"):
            self.assertTrue(selected(Path(name)), name)

    def test_missing_extra_changed_and_duplicate_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            archive = folder / "source.zip"
            manifest = folder / "source.json"
            with ZipFile(archive, "w") as output:
                output.writestr("test.py", b"a")
            data = {"base": "fixture", "files": {"test.py": hashlib.sha256(b"a").hexdigest()}, "archive": digest(archive)}
            manifest.write_text(json.dumps(data), encoding="utf-8")
            key = digest(manifest)
            root = folder / "src"
            root.mkdir()
            with self.assertRaises(ValueError):
                verify(folder, key)
            (root / "test.py").write_bytes(b"a")
            verify(folder, key)
            with self.assertRaises(ValueError):
                verify(folder, "0" * 64)
            (root / "test.py").write_bytes(b"b")
            with self.assertRaises(ValueError):
                verify(folder, key)
            (root / "test.py").write_bytes(b"a")
            (root / "extra").write_bytes(b"x")
            with self.assertRaises(ValueError):
                verify(folder, key)
            data["files"]["TEST.py"] = data["files"]["test.py"]
            manifest.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                verify(folder, digest(manifest))
