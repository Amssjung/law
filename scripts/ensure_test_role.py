"""Repair the historical test volume. Do not use this for a new volume.

The first law-test volume was initialized while the shell still held the
development POSTGRES_USER. A new volume created from compose.test.yaml
initializes law_eval directly and does not need this script.
"""

import subprocess
import sys
from pathlib import Path


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value
    return values


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    env = read_env(root / ".env.test")
    password = env.get("POSTGRES_PASSWORD", "")
    if not password:
        print(".env.test POSTGRES_PASSWORD is empty", file=sys.stderr)
        return 1
    quoted = password.replace("'", "''")
    sql = f"""
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'law_eval') THEN
    CREATE ROLE law_eval LOGIN PASSWORD '{quoted}' SUPERUSER;
  ELSE
    ALTER ROLE law_eval WITH LOGIN PASSWORD '{quoted}' SUPERUSER;
  END IF;
END
$$;
SELECT datname FROM pg_database WHERE datname = 'law_eval';
"""
    created = subprocess.run(
        ["docker", "exec", "-i", "law-test-db-1", "psql", "-U", "law_dev", "-d", "law_dev", "-v", "ON_ERROR_STOP=1"],
        input=sql,
        text=True,
        capture_output=True,
        check=False,
    )
    if created.returncode != 0:
        print("psql failed", file=sys.stderr)
        return created.returncode
    exists = subprocess.run(
        [
            "docker",
            "exec",
            "-i",
            "law-test-db-1",
            "psql",
            "-U",
            "law_dev",
            "-d",
            "law_dev",
            "-tAc",
            "SELECT 1 FROM pg_database WHERE datname = 'law_eval'",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if exists.stdout.strip() != "1":
        made = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "law-test-db-1",
                "psql",
                "-U",
                "law_dev",
                "-d",
                "law_dev",
                "-v",
                "ON_ERROR_STOP=1",
                "-c",
                "CREATE DATABASE law_eval OWNER law_eval",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if made.returncode != 0:
            print("create database failed", file=sys.stderr)
            return made.returncode
    print("law_eval role ready")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
