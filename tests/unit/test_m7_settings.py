import os
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase

ROOT = Path(__file__).resolve().parents[2]


def _production_env(**overrides):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", ""),
        "APP_ENV": "production",
        "DJANGO_DEBUG": "0",
        "DJANGO_SECRET_KEY": "production-test-secret-key-not-for-deploy",
        "DJANGO_ALLOWED_HOSTS": "law.example.internal",
        "POSTGRES_DB": "law_prod",
        "POSTGRES_USER": "law_prod",
        "POSTGRES_PASSWORD": "production-test-db-not-for-deploy",
        "DB_HOST": "127.0.0.1",
        "DB_PORT": "5432",
        "PRIVATE_MEDIA_ROOT": str(ROOT / "var" / "prod-private-check"),
        "MODEL_BACKEND": "off",
        "ALLOW_EXTERNAL_TRANSFER": "0",
        "DEMO_USER_PASSWORD": "",
        "DJANGO_SETTINGS_MODULE": "config.settings",
    }
    env.update(overrides)
    return env


class ProductionSettingsTests(SimpleTestCase):
    def _load(self, **overrides):
        return subprocess.run(
            [sys.executable, "-c", "import django; django.setup()"],
            cwd=ROOT,
            env=_production_env(**overrides),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_production_loads_when_debug_and_fixture_are_off(self):
        result = self._load()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_refuses_debug(self):
        result = self._load(DJANGO_DEBUG="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("production refuses DJANGO_DEBUG", result.stderr)

    def test_production_refuses_fixture_backend(self):
        result = self._load(MODEL_BACKEND="fixture")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("production refuses MODEL_BACKEND=fixture", result.stderr)

    def test_production_refuses_demo_password(self):
        result = self._load(DEMO_USER_PASSWORD="should-not-be-used")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("production refuses DEMO_USER_PASSWORD", result.stderr)
