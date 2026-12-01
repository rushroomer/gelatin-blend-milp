"""Publish matching local review folders and project ZIP from the current build."""

from hashlib import file_digest
from pathlib import Path
from shutil import copyfile
from tempfile import NamedTemporaryFile
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").digest()


def publish_file(source, target):
    if target.is_file() and digest(source) == digest(target):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as scratch:
        temp = Path(scratch.name)
    try:
        copyfile(source, temp)
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


def sync_delivery(root):
    materials = root / "演示交付"
    if not materials.is_dir():
        return
    import sys
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from src.print_forms import alignment_page
    forms = materials / "产品需求核对"
    forms.mkdir(exist_ok=True)
    for use in ("胶囊", "糖果"):
        (forms / f"{use}产品需求核对单.html").write_bytes(alignment_page(
            {"spec":"客户自定", "product_brief":{"use":use}}, []))
    publish_file(
        root / "AGENT_INTERFACE.md", materials / "接口示例" / "前后驱调用约定.md"
    )
    contents = {
        f.relative_to(materials).as_posix(): f
        for f in materials.rglob("*")
        if f.is_file()
    }
    for name in ("明胶配方演示.exe", "演示用半成品库存表.xlsx"):
        contents["桌面演示/" + name] = root / "配方智能体demo" / name
    folder = root / "项目方演示包"
    archive = root / "项目方演示包.zip"
    with NamedTemporaryFile(dir=root, suffix=".zip", delete=False) as scratch:
        temp = Path(scratch.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED) as z:
            for rel, source in sorted(contents.items()):
                stored = source.suffix.lower() in {
                    ".exe",
                    ".mp4",
                    ".xlsx",
                    ".pptx",
                    ".docx",
                }
                z.write(
                    source, rel, compress_type=ZIP_STORED if stored else ZIP_DEFLATED
                )
        with ZipFile(temp) as z:
            for rel, source in contents.items():
                target = folder / rel
                publish_file(source, target)
                with z.open(rel) as stream:
                    if file_digest(stream, "sha256").digest() != digest(target):
                        raise ValueError(f"交付文件校验失败 {rel}")
        temp.replace(archive)
    finally:
        temp.unlink(missing_ok=True)
    print(
        f"已同步并逐文件校验 {len(contents)} 项：{folder.name}、{archive.name}",
        flush=True,
    )


if __name__ == "__main__":
    sync_delivery(Path(__file__).resolve().parents[1])
