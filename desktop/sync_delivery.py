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
    publish_file(
        root / "AGENT_INTERFACE.md", materials / "接口示例" / "前后驱调用约定.md"
    )
    import sys
    if str(root) not in sys.path:
        sys.path.insert(0,str(root))
    from web.build import build
    page = materials / "本地配方试算.html"
    build(page)
    contents = {
        "01 本地配方试算.html": page,
        "02 明胶配方演示.exe": root / "配方智能体demo" / "明胶配方演示.exe",
        "03 配方操作指南.html": materials / "明胶配方新手教程.html",
    }
    for name in ("01 从订单到配方.png", "02 配方单示例.png", "03 入选批次与目标.png", "04 模拟生产单.png"):
        contents["04 流程与效果图/" + name] = materials / "流程与效果图" / name
    version = (root / "VERSION").read_text("ascii").strip()
    for name in ("MILP智能体接口文档.docx", "明胶配料方法与验证.pptx"):
        contents["04 流程与效果图/" + name] = root / "docs" / name
    contents["04 流程与效果图/README.md"] = root / "README_演示指南.md"
    for rel, source in contents.items():
        if source.suffix in {".docx", ".pptx"}:
            with ZipFile(source) as office:
                if not any(("v" + version).encode() in office.read(n) for n in office.namelist() if n.endswith(".xml")):
                    raise ValueError(f"文档版本不符 {rel}")
    for source in contents.values():
        if not source.is_file():
            raise FileNotFoundError(source)
    folder = root / "项目方演示包"
    archive = root / "项目方演示包.zip"
    with NamedTemporaryFile(dir=root, suffix=".zip", delete=False) as scratch:
        temp = Path(scratch.name)
    try:
        with ZipFile(temp, "w", ZIP_DEFLATED) as z:
            z.comment = ("v" + version).encode("ascii")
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
