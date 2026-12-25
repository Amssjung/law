from pathlib import Path

from django.test import SimpleTestCase

COMPOSE = Path(__file__).resolve().parents[2] / "compose.test.yaml"


class TestComposeTests(SimpleTestCase):
    def test_fresh_volume_does_not_read_development_postgres_variables(self):
        text = COMPOSE.read_text(encoding="utf-8")
        self.assertIn("127.0.0.1:${LAW_TEST_PORT:-55433}:5432", text)
        self.assertIn("POSTGRES_DB: law_eval", text)
        self.assertIn("POSTGRES_USER: law_eval", text)
        self.assertNotIn("${POSTGRES_PASSWORD}", text)
        self.assertNotIn("${POSTGRES_USER}", text)
        self.assertNotIn("${POSTGRES_DB}", text)
        self.assertIn("LAW_TEST_POSTGRES_PASSWORD", text)
