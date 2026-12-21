"""Package prebuilt Linux images and verify the offline release before importing."""

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCUMENTS = (
    "README.md", "compatibility.md", "acceptance-checklist.md", "images.txt",
    "migrate.ps1", "nginx.conf", "env.prod.example", "offline.py",
)


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def image_id(ref):
    return subprocess.check_output(
        ["docker", "image", "inspect", "--format", "{{.Id}}", ref], text=True,
    ).strip()


def pack(folder):
    folder.mkdir(parents=True, exist_ok=False)
    deploy = folder / "deploy"
    deploy.mkdir()
    for filename in DOCUMENTS:
        shutil.copyfile(HERE / filename, deploy / filename)
    compose = (HERE / "compose.prod.yaml").read_text(encoding="utf-8")
    images = {}
    for line in (HERE / "images.txt").read_text(encoding="utf-8").splitlines():
        ref = line.strip()
        if not ref or ref.startswith("#") or ref not in compose:
            continue
        identifier = image_id(ref)
        tag = "law-offline:" + identifier.split(":")[1]
        subprocess.run(["docker", "image", "tag", ref, tag], check=True)
        compose = compose.replace("${LAW_APP_IMAGE:-" + ref + "}", tag).replace(ref, tag)
        images[tag] = identifier
    if len(images) != 3 or compose.count("image: law-offline:") != 4:
        raise SystemExit("镜像清单与 Compose 不匹配")
    (deploy / "compose.prod.yaml").write_text(compose, encoding="utf-8")
    subprocess.run(["docker", "image", "save", "-o", str(folder / "images.tar"), *images], check=True)
    files = {path.relative_to(folder).as_posix(): digest(path) for path in folder.rglob("*") if path.is_file()}
    manifest = folder / "manifest.json"
    manifest.write_text(json.dumps({"images": images, "files": files}, indent=2), encoding="utf-8")
    print("manifest SHA256", digest(manifest))


def load(folder, expected):
    manifest = folder / "manifest.json"
    if digest(manifest) != expected.lower():
        raise SystemExit("交付清单摘要不符")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    for name, value in data["files"].items():
        if digest(folder / name) != value:
            raise SystemExit(f"交付文件摘要不符 {name}")
    subprocess.run(["docker", "image", "load", "-i", str(folder / "images.tar")], check=True)
    for tag, identifier in data["images"].items():
        if image_id(tag) != identifier:
            raise SystemExit(f"镜像标识不符 {tag}")
    print("已核对离线交付文件和三个运行镜像")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True, dest="action")
    commands.add_parser("pack").add_argument("folder", type=Path)
    importer = commands.add_parser("load")
    importer.add_argument("folder", type=Path)
    importer.add_argument("--sha256", required=True)
    args = parser.parse_args()
    if args.action == "pack":
        pack(args.folder)
    else:
        load(args.folder, args.sha256)
