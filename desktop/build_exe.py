"""Build the single-file Windows demo from the project's Python environment."""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

from openpyxl import load_workbook

if __package__:
    from .sync_delivery import sync_delivery
else:
    from sync_delivery import sync_delivery

PROJECT = Path(__file__).resolve().parents[1]
DESKTOP = PROJECT / "desktop"
BASE_PYTHON = Path(sys.base_prefix)
SAVED = PROJECT / "配方智能体demo"
ARCHIVED_REPLAY = PROJECT / "演示交付" / "求解过程交互回放.html"
TRIAL_DIR = PROJECT / "演示交付" / "历史订单试算"
TUTORIAL = PROJECT / "演示交付" / "明胶配方新手教程.html"
FREE_SEARCH_REPORT = TRIAL_DIR / "五张订单_MILP自由配料对照.xlsx"
TRIAL_FILES = [TRIAL_DIR / ("历史订单2204116_" + name) for name in
               ("候选库存.xlsx","工具调用.json","试算摘要.json","七批替换配方.csv")]
STDLIB_DLLS = (
    "python.exe", "pythonw.exe", "python313.dll", "python3.dll", "vcruntime140.dll",
    "vcruntime140_1.dll", "msvcp140.dll", "concrt140.dll", "LICENSE_PYTHON.txt",
)
BASE_DEPENDENCIES = (
    "libssl-3-x64.dll", "libcrypto-3-x64.dll", "liblzma.dll", "libbz2.dll",
    "libmpdec-4.dll", "libexpat.dll", "expat.dll", "sqlite3.dll", "ffi.dll",
    "ffi-8.dll", "ffi-7.dll", "zlib.dll", "libzstd.dll", "zstd.dll",
)
BASE_SKIP = {"site-packages", "test", "tests", "tkinter", "idlelib", "turtledemo", "ensurepip", "__pycache__"}
PACKAGES_SKIP = {"scipy", "scipy.libs", "pip", "tests", "__pycache__"}


def add_tree(bundle: ZipFile, source: Path, target: str, excluded: set[str]) -> None:
    for folder, dirs, files in os.walk(source):
        dirs[:] = sorted(d for d in dirs if d not in excluded and not d.startswith(("scipy-", "pip-")))
        for name in sorted(files):
            if name.endswith((".pyc", ".pdb")):
                continue
            item = Path(folder, name)
            bundle.write(item, f"{target}/{item.relative_to(source).as_posix()}")


def write_source_archive(destination: Path, inventory_sample: Path) -> None:
    # Explicit release inputs keep local outputs, customer documents and caches out.
    files = [PROJECT / name for name in (
        "VERSION", "一键启动Demo.bat", "README_演示指南.md", "app.py", "run_excel_demo.py", "historical_order_trial.py", "historical_free_search.py",
        "blend_tool.py", "history_windows.py", "learn_history.py", "historical_response_study.py", "src/product_history.json", "src/history_profiles.json", "src/example_inventory.csv", "src/example_order.json", "README.md", "requirements.txt",
        "AGENT_INTERFACE.md", "PRESSURE_RESULTS.md", "src/solver_replay.html", "src/production_form.xlsx", "src/paper_zip.js", "src/paper_zip_LICENSE.txt", "src/paper_tools.html", "src/paper_editor.js", "src/original_orders.json",
        "演示用半成品库存表.xlsx", ".streamlit/config.toml",
    )]
    for folder, pattern in ((".", "tests_*.py"), ("src", "*.py"), ("desktop", "*.py"), ("desktop", "*.cs"),
                            ("demo_data", "*.xlsx"), ("solver_wheels", "*.whl")):
        files.extend(sorted((PROJECT / folder).glob(pattern)))
    files.extend([PROJECT / "docs" / n for n in ("MILP智能体接口文档.docx", "明胶配料方法与验证.pptx")])
    files.extend((PROJECT / "docs" / "console").glob("*.png"))
    files.extend([DESKTOP / "record_tutorial.cjs", DESKTOP / "tutorial.html"])
    files.extend(sorted(p for p in (PROJECT / "web").glob("*") if p.is_file()))
    files.extend(sorted((PROJECT / "演示交付" / "流程与效果图").glob("*.png")))
    if TUTORIAL.is_file():
        files.append(TUTORIAL)
    if ARCHIVED_REPLAY.is_file():
        files.append(ARCHIVED_REPLAY)
    if all(p.is_file() for p in TRIAL_FILES):
        files.extend(TRIAL_FILES)
    if FREE_SEARCH_REPORT.is_file():
        files.append(FREE_SEARCH_REPORT)
    with ZipFile(destination, "w", ZIP_DEFLATED) as archive:
        for path in files:
            method = ZIP_STORED if path.suffix in {".whl", ".xlsx"} else ZIP_DEFLATED
            archive.write(path, path.relative_to(PROJECT), compress_type=method)
        archive.write(inventory_sample, "配方智能体demo/" + inventory_sample.name, compress_type=ZIP_STORED)


def main() -> None:
    if sys.version_info[:2] != (3, 13) or sys.maxsize <= 2**32:
        raise RuntimeError("Build with the Windows x64 Python 3.13 project environment.")
    framework = Path(os.environ["WINDIR"], "Microsoft.NET", "Framework64", "v4.0.30319")
    SAVED.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="factory_exe_build_", dir=PROJECT, ignore_cleanup_errors=True) as scratch:
        temp = Path(scratch)
        payload = temp / "factory-demo.zip"
        with ZipFile(payload, "w", ZIP_DEFLATED, compresslevel=5) as bundle:
            for name in STDLIB_DLLS:
                bundle.write(BASE_PYTHON / name, "python/" + name)
            for name in BASE_DEPENDENCIES:
                path = BASE_PYTHON / "Library" / "bin" / name
                if path.exists():
                    bundle.write(path, "python/" + name)
            add_tree(bundle, BASE_PYTHON / "Lib", "python/Lib", BASE_SKIP)
            add_tree(bundle, BASE_PYTHON / "DLLs", "python/DLLs", {"__pycache__"})
            add_tree(bundle, Path(sys.prefix, "Lib", "site-packages"), "python/Lib/site-packages", PACKAGES_SKIP)
            bundle.write(PROJECT / "VERSION", "VERSION")
            bundle.write(PROJECT / "app.py", "app.py")
            if TUTORIAL.is_file():
                bundle.write(TUTORIAL, TUTORIAL.relative_to(PROJECT))
            if ARCHIVED_REPLAY.is_file():
                bundle.write(ARCHIVED_REPLAY, ARCHIVED_REPLAY.relative_to(PROJECT))
            if all(p.is_file() for p in TRIAL_FILES):
                for path in TRIAL_FILES:
                    bundle.write(path, path.relative_to(PROJECT))
            if FREE_SEARCH_REPORT.is_file():
                bundle.write(FREE_SEARCH_REPORT, FREE_SEARCH_REPORT.relative_to(PROJECT))
            bundle.write(PROJECT / "演示用半成品库存表.xlsx", "演示用半成品库存表.xlsx")
            for name in ("example_inventory.csv", "example_order.json", "paper_zip.js", "paper_zip_LICENSE.txt", "paper_tools.html", "paper_editor.js", "original_orders.json"):
                bundle.write(PROJECT / "src" / name, "src/" + name)
            bundle.write(PROJECT / "src" / "product_history.json", "src/product_history.json")
            bundle.write(PROJECT / "src" / "history_profiles.json", "src/history_profiles.json")
            bundle.write(PROJECT / "src" / "solver_replay.html", "src/solver_replay.html")
            bundle.write(PROJECT / "src" / "production_form.xlsx", "src/production_form.xlsx")
            for path in sorted((PROJECT / "src").glob("*.py")):
                bundle.write(path, f"src/{path.name}")
            bundle.write(PROJECT / ".streamlit" / "config.toml", ".streamlit/config.toml")
            bundle.write(DESKTOP / "launch_demo.py", "launch_demo.py")
        with payload.open("rb") as source:
            build_id = hashlib.file_digest(source, "sha256").hexdigest()[:20]
        version = temp / "BuildVersion.cs"
        release = (PROJECT / "VERSION").read_text(encoding="ascii").strip()
        parts = [int(piece) for piece in release.split(".")]
        if not 3 <= len(parts) <= 4 or any(n < 0 or n > 65534 for n in parts):
            raise ValueError("VERSION should contain three or four numeric Windows version components")
        numeric = ".".join(map(str, parts + [0] * (4 - len(parts))))
        version.write_text(
            f'[assembly: System.Reflection.AssemblyFileVersion("{numeric}")]\n'
            f'[assembly: System.Reflection.AssemblyInformationalVersion("{release}")]\n'
            f'internal static class BuildVersion {{ internal const string Id = "{build_id}"; }}',
            encoding="ascii",
        )
        exe = temp / "明胶配方演示.exe"
        subprocess.run([
            str(framework / "csc.exe"), "/nologo", "/target:winexe", "/platform:x64",
            "/optimize+", "/codepage:65001", "/r:System.Windows.Forms.dll",
            "/r:System.IO.Compression.dll", "/r:System.IO.Compression.FileSystem.dll",
            f"/out:{exe}", f"/resource:{payload},factory-demo.zip", str(DESKTOP / "Launcher.cs"), str(version),
        ], check=True)
        if "--exe-only" in sys.argv:
            target = PROJECT.parent / "交付文件" / "现场配料工作台.exe"
            shutil.copyfile(exe,target.with_suffix(".tmp"))
            target.with_suffix(".tmp").replace(target)
            return
        workbook_path = PROJECT / "演示用半成品库存表.xlsx"
        workbook = load_workbook(workbook_path, read_only=True)
        try:
            if len(workbook.worksheets) != 1:
                raise ValueError("发布样表应只包含第一张半成品库存工作表")
        finally:
            workbook.close()
        sample = temp / workbook_path.name
        shutil.copyfile(workbook_path, sample)
        exe_archive = temp / "配方智能体demo.zip"
        source_archive = temp / "工厂配方验收包.zip"
        with ZipFile(exe_archive, "w", ZIP_STORED) as output:
            output.write(exe, exe.name)
            output.write(sample, sample.name)
        write_source_archive(source_archive, sample)
        for bundle in (exe_archive, source_archive):
            with ZipFile(bundle) as archive:
                damaged = archive.testzip()
                if damaged is not None:
                    raise RuntimeError(f"Archive verification failed: {damaged}")
        for artifact, folder in ((exe, SAVED), (sample, SAVED), (source_archive, PROJECT), (exe_archive, PROJECT)):
            artifact.replace(folder / artifact.name)
        sync_delivery(PROJECT)
        print(f"{exe.name}: {(SAVED / exe.name).stat().st_size:,} bytes; build {build_id}", flush=True)


if __name__ == "__main__":
    main()
