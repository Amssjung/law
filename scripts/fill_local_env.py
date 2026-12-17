"""Fill empty local secrets. Prints only key names, never the values."""

import secrets
import sys
from pathlib import Path

SECRET_KEYS = {"DJANGO_SECRET_KEY", "POSTGRES_PASSWORD"}


def fill(path: Path) -> None:
    if not path.exists():
        print(f"{path} missing", file=sys.stderr)
        raise SystemExit(1)
    lines = path.read_text(encoding="utf-8").splitlines()
    updated = []
    for line in lines:
        if "=" not in line or line.startswith("#"):
            updated.append(line)
            continue
        key, value = line.split("=", 1)
        if key in SECRET_KEYS and value.strip() == "":
            updated.append(f"{key}={secrets.token_urlsafe(48)}")
            print(f"{path.name} {key} filled")
        else:
            updated.append(line)
            print(f"{path.name} {key} kept")
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")


def mirror_test_password(path: Path) -> None:
    """Keep the compose-only test password equal to POSTGRES_PASSWORD."""
    lines = path.read_text(encoding="utf-8").splitlines()
    values = {}
    for line in lines:
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value
    password = values.get("POSTGRES_PASSWORD", "")
    if not password:
        print(f"{path.name} LAW_TEST_POSTGRES_PASSWORD skipped")
        return
    if values.get("LAW_TEST_POSTGRES_PASSWORD") == password:
        print(f"{path.name} LAW_TEST_POSTGRES_PASSWORD kept")
        return
    updated = []
    replaced = False
    for line in lines:
        if line.startswith("LAW_TEST_POSTGRES_PASSWORD="):
            updated.append(f"LAW_TEST_POSTGRES_PASSWORD={password}")
            replaced = True
        else:
            updated.append(line)
    if not replaced:
        updated.append(f"LAW_TEST_POSTGRES_PASSWORD={password}")
    path.write_text("\n".join(updated) + "\n", encoding="utf-8")
    print(f"{path.name} LAW_TEST_POSTGRES_PASSWORD filled")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    fill(root / ".env")
    fill(root / ".env.test")
    mirror_test_password(root / ".env.test")
