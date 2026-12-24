"""在本地冻结工作树源码，包含未提交开发文件，不复制运行目录或本机配置。"""
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[2]
FOLDERS = {"apps", "config", "contracts", "deploy", "desktop", "fixtures", "scripts", "static", "templates", "tests"}
TOP = {"README.md", ".dockerignore", ".env.example", ".env.test.example", ".gitignore", ".python-version",
       "manage.py", "pyproject.toml", "uv.lock", "compose.yaml", "compose.test.yaml"}
EXT = set(".md .py .json .js .css .html .toml .ts .tsx .rs .lock .yaml .ps1 .example .txt .svg .png .ico .icns .sh .conf".split())


def selected(path):
    parts = path.parts
    if len(parts) == 1:
        return path.name in TOP or (path.name.startswith("law-firm-agent-") and path.suffix == ".md")
    if path.as_posix() in {"desktop/.gitignore", "desktop/src-tauri/.gitignore"}:
        return True
    return (parts[0] in FOLDERS and not any(part.startswith(".") for part in parts)
            and not set(parts).intersection({"node_modules", "target", "certs", "dist", "offline", "backups"})
            and (path.suffix in EXT or path.as_posix() == "deploy/Dockerfile"))


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT).decode("utf-8")


def freeze(folder):
    folder.mkdir(parents=True, exist_ok=False)
    paths = sorted(set(git("ls-files", "-co", "--exclude-standard", "-z").strip("\0").split("\0")))
    files = {}
    with ZipFile(folder / "source.zip", "x", compression=ZIP_DEFLATED) as archive:
        for name in paths:
            path = Path(name)
            if not selected(path):
                continue
            source = ROOT / path
            if path.is_absolute() or ".." in path.parts or source.resolve() != source:
                raise ValueError("不接受链接或异常路径")
            data = source.read_bytes()
            archive.writestr(name, data)
            files[name] = hashlib.sha256(data).hexdigest()
    for name in ("manage.py", "uv.lock", "desktop/package-lock.json", "desktop/src-tauri/Cargo.lock",
                 "apps/practice/followups.py", "apps/practice/migrations/0025_ai11_draft_review.py",
                 "apps/practice/migrations/0026_r3_model_routes.py", "apps/practice/migrations/0027_r5_review.py",
                 "apps/practice/amount_mentions.py", "tests/integration/test_r7_reliability.py",
                 "apps/practice/payment_terms.py", "tests/integration/test_r8_terms.py",
                 "apps/practice/migrations/0028_r9_relations.py", "apps/practice/relations.py",
                 "desktop/src/MatterRelations.tsx", "tests/integration/test_r9_relations.py"):
        if name not in files:
            raise ValueError(name)
    manifest = {"base": git("rev-parse", "HEAD").strip(), "files": files,
                "archive": hashlib.sha256((folder / "source.zip").read_bytes()).hexdigest()}
    (folder / "source.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    with ZipFile(folder / "source.zip") as archive:
        for name, digest in files.items():
            data = archive.read(name)
            if hashlib.sha256(data).hexdigest() != digest:
                raise ValueError(name)
            target = folder / "src" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as output:
                output.write(data)
    print("source_files", len(files), "archive_sha256", manifest["archive"])


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1].isascii() or not sys.argv[1].isalnum():
        raise SystemExit("请使用英文字母或数字指定全新的本地快照目录")
    freeze(ROOT / "logs" / "ai" / "ai-14" / sys.argv[1])
