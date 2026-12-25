"""Test settings. Exit before any database or file use when pointed at development."""

import os
import sys
import tempfile
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _abort(message: str) -> None:
    print(message, file=sys.stderr)
    raise SystemExit(1)


if os.environ.get("APP_ENV") != "test":
    _abort("config.settings_test refuses to start unless APP_ENV=test")

if os.environ.get("POSTGRES_DB") != "law_eval":
    _abort("config.settings_test refuses POSTGRES_DB other than law_eval")

if os.environ.get("DB_PORT") != "55433":
    _abort("config.settings_test refuses DB_PORT other than 55433")

# Windows may reserve the default port for a virtual network. Never inherit a development port.
_test_port = os.environ.get("LAW_TEST_PORT", "55433")
if _test_port not in {"55433", "45433"}:
    _abort("config.settings_test refuses unexpected LAW_TEST_PORT")

if os.environ.get("DB_HOST") not in {"127.0.0.1", "localhost"}:
    _abort("config.settings_test refuses a non-local DB_HOST")

media_raw = os.environ.get("PRIVATE_MEDIA_ROOT", "").strip()
if not media_raw:
    _abort("config.settings_test requires PRIVATE_MEDIA_ROOT")

configured_media = Path(media_raw)
if not configured_media.is_absolute():
    configured_media = (BASE_DIR / configured_media).resolve()
else:
    configured_media = configured_media.resolve()

dev_media = (BASE_DIR / "var" / "private").resolve()
shares_dev_media = (
    configured_media == dev_media
    or dev_media in configured_media.parents
    or configured_media in dev_media.parents
)
if shares_dev_media:
    _abort("config.settings_test refuses a media path that overlaps var/private")

from config.settings import *  # noqa: E402,F403

DATABASES = {**DATABASES, "default": {**DATABASES["default"], "PORT": _test_port}}

_test_media = tempfile.TemporaryDirectory(prefix="law-test-media-")
PRIVATE_MEDIA_ROOT = Path(_test_media.name)
_test_backups = tempfile.TemporaryDirectory(prefix="law-test-backups-")
BACKUP_ROOT = Path(_test_backups.name)
