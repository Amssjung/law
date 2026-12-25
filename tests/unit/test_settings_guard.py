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
        [sys.executable, "-c", "from config.settings_test import DATABASES; print(DATABASES['default']['PORT'])"],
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

    def test_test_port_override_is_limited_to_the_loopback_test_database(self):
        for changes, port in (({}, "55433"), ({"LAW_TEST_PORT": "45433"}, "45433")):
            result = _import_settings_test(changes)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), port)
        for changes in ({"LAW_TEST_PORT": "5432"}, {"LAW_TEST_PORT": "45433", "DB_PORT": "55432"},
                        {"LAW_TEST_PORT": "45433", "DB_HOST": "db"},
                        {"LAW_TEST_PORT": "45433", "POSTGRES_DB": "law_dev"}):
            self.assertEqual(_import_settings_test(changes).returncode, 1)

    def test_development_media_path_is_refused(self):
        result = _import_settings_test({"PRIVATE_MEDIA_ROOT": str(ROOT / "var" / "private")})
        self.assertEqual(result.returncode, 1)
        self.assertIn("var/private", result.stderr)
