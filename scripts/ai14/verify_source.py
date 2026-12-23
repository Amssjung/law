"""从包外提供的清单摘要开始，核对本地源码包和解压后、构建前的目录。"""
import argparse
import hashlib
import json
from pathlib import Path
from zipfile import ZipFile


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(folder, trusted_sha256):
    manifest = folder / "source.json"
    if digest(manifest) != trusted_sha256.lower():
        raise ValueError("清单摘要不一致")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    package = folder / "source.zip"
    if digest(package) != data["archive"]:
        raise ValueError("源码包摘要不一致")
    files = data["files"]
    root = folder / "src"
    if not files or root.is_symlink() or root.resolve() != folder.resolve() / "src":
        raise ValueError("需提供解压后的独立源码目录")
    disk = set()
    for path in root.rglob("*"):
        if path.is_symlink() or path.resolve() != root.resolve() / path.relative_to(root):
            raise ValueError("源码中发现链接")
        if path.is_file():
            disk.add(path.relative_to(root).as_posix())
    if disk != set(files) or len({name.casefold() for name in files}) != len(files):
        raise ValueError("文件缺失、重名或有额外文件")
    with ZipFile(package) as archive:
        if sorted(archive.namelist()) != sorted(files):
            raise ValueError("源码包条目不符")
        for name, expected in files.items():
            if digest(root / name) != expected or hashlib.sha256(archive.read(name)).hexdigest() != expected:
                raise ValueError("文件内容不符 " + name)
    print("verified_files", len(files), "base", data["base"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    verify(args.folder.resolve(), args.sha256)
