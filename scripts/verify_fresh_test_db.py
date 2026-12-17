"""Initialize a separate test database volume and remove only that volume.

The historical law-test volume is not stopped or deleted. A hostile shell
POSTGRES_USER and POSTGRES_PASSWORD are set on purpose. Passwords are not printed.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "law-test-fresh"
MARKER = "shell-password-must-not-be-used"
OVERLAY = ROOT / "var" / "fresh-test-compose.yaml"
LOG = ROOT / "logs" / "m0" / "042-fresh-test-db.txt"


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key] = value
    return values


def run(command: list[str], env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=check)


def compose(env: dict[str, str], *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    command = [
        "docker",
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        ".env.test",
        "-f",
        "compose.test.yaml",
        "-f",
        str(OVERLAY),
        *args,
    ]
    return run(command, env, check=check)


def main() -> int:
    LOG.parent.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    env_file = read_env(ROOT / ".env.test")
    password = env_file.get("LAW_TEST_POSTGRES_PASSWORD", "")
    if not password or password != env_file.get("POSTGRES_PASSWORD", ""):
        notes.append("LAW_TEST_POSTGRES_PASSWORD must match POSTGRES_PASSWORD")
        LOG.write_text("\n".join(notes) + "\n", encoding="utf-8")
        print(notes[-1], file=sys.stderr)
        return 1

    OVERLAY.parent.mkdir(parents=True, exist_ok=True)
    OVERLAY.write_text(
        "services:\n  db:\n    ports: !override\n      - 127.0.0.1:55434:5432\n",
        encoding="utf-8",
    )
    child_env = os.environ.copy()
    child_env["POSTGRES_USER"] = "law_dev"
    child_env["POSTGRES_DB"] = "law_dev"
    child_env["POSTGRES_PASSWORD"] = MARKER
    child_env["LAW_TEST_POSTGRES_PASSWORD"] = password

    try:
        configured = compose(child_env, "config")
        if configured.returncode != 0:
            notes.append("compose config failed")
            notes.append(configured.stderr.strip())
            return 1
        rendered = configured.stdout
        if "POSTGRES_USER: law_eval" not in rendered or "POSTGRES_DB: law_eval" not in rendered:
            notes.append("fresh config did not pin law_eval")
            return 1
        if MARKER in rendered or "law_dev" in rendered:
            notes.append("shell development variables leaked into the fresh config")
            return 1
        if password not in rendered:
            notes.append("test password was not passed to the fresh database")
            return 1
        if "55433" in rendered or "55434" not in rendered:
            notes.append("fresh config did not replace the existing test port")
            return 1
        notes.append("config pins law_eval and ignores shell POSTGRES_*")

        started = compose(child_env, "up", "-d", "--wait", "--pull", "never")
        if started.returncode != 0:
            notes.append("fresh database failed to start")
            notes.append(started.stderr.strip())
            return 1
        identity = run(
            [
                "docker",
                "exec",
                "-e",
                f"PGPASSWORD={password}",
                f"{PROJECT}-db-1",
                "psql",
                "-U",
                "law_eval",
                "-d",
                "law_eval",
                "-tAc",
                "SELECT current_user || ' ' || current_database()",
            ],
            child_env,
            check=False,
        )
        identity_text = identity.stdout.strip()
        notes.append(f"psql_identity={identity_text or 'unavailable'}")
        if identity.returncode != 0 or identity_text != "law_eval law_eval":
            notes.append("fresh database did not log in as law_eval")
            return 1
        legacy = run(
            [
                "docker",
                "exec",
                "-e",
                f"PGPASSWORD={password}",
                f"{PROJECT}-db-1",
                "psql",
                "-U",
                "law_eval",
                "-d",
                "law_eval",
                "-tAc",
                "SELECT count(*) FROM pg_roles WHERE rolname = 'law_dev'",
            ],
            child_env,
            check=False,
        )
        notes.append(f"law_dev_roles={legacy.stdout.strip() or 'unavailable'}")
        if legacy.returncode != 0 or legacy.stdout.strip() != "0":
            notes.append("fresh database still contains the development role")
            return 1
        notes.append("fresh initialization succeeded without ensure_test_role.py")
        return 0
    finally:
        compose(child_env, "down", "-v", check=False)
        OVERLAY.unlink(missing_ok=True)
        LOG.write_text("\n".join(notes) + "\n", encoding="utf-8")
        print("\n".join(notes))


if __name__ == "__main__":
    raise SystemExit(main())
