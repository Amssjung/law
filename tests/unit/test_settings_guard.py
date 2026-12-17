import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]


def _import_settings_test(overrides: dict[str, str]) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "APP_ENV": "test",
        "DJANGO_SECRET_KEY": "test-only-secret",
        "DJANGO_DEBUG": "0",
        "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost",
        "POSTGRES_DB": "law_eval",
        "POSTGRES_USER": "law_eval",
        "POSTGRES_PASSWORD": "test-only-password",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": "55433",
        "PRIVATE_MEDIA_ROOT": str(ROOT / "var" / "test-private"),
    }
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", "import config.settings_test"],
        cwd=ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )


class SettingsGuardTests(SimpleTestCase):
    def test_development_environment_is_refused(self):
        result = _import_settings_test({"APP_ENV": "development", "POSTGRES_DB": "law_dev", "DB_PORT": "55432"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("APP_ENV=test", result.stderr)

    def test_development_database_name_is_refused(self):
        result = _import_settings_test({"POSTGRES_DB": "law_dev"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("law_eval", result.stderr)

    def test_development_media_path_is_refused(self):
        result = _import_settings_test({"PRIVATE_MEDIA_ROOT": str(ROOT / "var" / "private")})
        self.assertEqual(result.returncode, 1)
        self.assertIn("var/private", result.stderr)
