import os

from django.test import SimpleTestCase

from config.env import env_bool, require_env


class EnvParsingTests(SimpleTestCase):
    def setUp(self):
        self.previous = os.environ.get("SAMPLE_FLAG")

    def tearDown(self):
        if self.previous is None:
            os.environ.pop("SAMPLE_FLAG", None)
        else:
            os.environ["SAMPLE_FLAG"] = self.previous

    def test_zero_string_is_false(self):
        os.environ["SAMPLE_FLAG"] = "0"
        self.assertFalse(env_bool("SAMPLE_FLAG"))

    def test_one_string_is_true(self):
        os.environ["SAMPLE_FLAG"] = "1"
        self.assertTrue(env_bool("SAMPLE_FLAG"))

    def test_missing_required_value_is_rejected(self):
        os.environ.pop("SAMPLE_FLAG", None)
        with self.assertRaises(Exception):
            require_env("SAMPLE_FLAG")
