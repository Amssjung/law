from django.test import SimpleTestCase

from config.version import MIN_CLIENT_VERSION, version_at_least


class VersionNegotiationTests(SimpleTestCase):
    def test_matching_client_is_accepted(self):
        self.assertTrue(version_at_least(MIN_CLIENT_VERSION, MIN_CLIENT_VERSION))

    def test_older_client_is_rejected(self):
        self.assertFalse(version_at_least("0.0.9", MIN_CLIENT_VERSION))

    def test_blank_client_is_rejected(self):
        self.assertFalse(version_at_least("", MIN_CLIENT_VERSION))

    def test_non_numeric_client_is_rejected(self):
        self.assertFalse(version_at_least("dev", MIN_CLIENT_VERSION))
