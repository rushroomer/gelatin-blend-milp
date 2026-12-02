"""Keep the desktop UI responsive to a wall-clock limit even during a native solve."""
import os
import pickle
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def _save(path, value):
    staging = path.with_suffix(".tmp")
    with staging.open("wb") as stream:
        pickle.dump(value, stream, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(staging, path)


def _worker(folder):
    from .agent_tools import solve_call

    with (folder / "input").open("rb") as stream:
        pool, call, deadline = pickle.load(stream)
    args = call["arguments"]
    args["solve_budget_seconds"] = min(args["solve_budget_seconds"], max(0, deadline-time.monotonic()-2))
    try:
        report = solve_call(pool, call, checkpoint=lambda report: _save(folder / "verified", report))
        _save(folder / "final", report)
    except Exception as exc:
        (folder / "error").write_text(str(exc), encoding="utf8")
        raise


def solve_desktop_order(pool, call, *, wall_seconds=60):
    start = time.monotonic()
    # Leave time for Streamlit's result-page rerun, workbook and browser rendering.
    deadline = start + min(53, wall_seconds)
    with TemporaryDirectory(prefix="blend-job-", ignore_cleanup_errors=True) as directory:
        folder = Path(directory)
        _save(folder / "input", (pool, call, deadline))
        command = [sys.executable, "-m", "src.desktop_deadline", directory]
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            try:
                process.wait(timeout=max(0, deadline-time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        finally:
            if process.poll() is None:
                process.kill()
                try:
                    process.wait(timeout=0.5)
                except subprocess.TimeoutExpired:
                    pass
        result = folder / "final"
        saved = folder / "verified"
        report = None
        if result.exists():
            with result.open("rb") as stream:
                report = pickle.load(stream)
        if saved.exists() and (report is None or report.pipeline_status == "TIMEOUT_UNKNOWN"):
            with saved.open("rb") as stream:
                report = pickle.load(stream)
            report.search_completeness = "PARTIAL_TIME_LIMITED"
            report.search_completeness_desc = "本次搜索已结束，返回已核验的配方。"
        if report is not None:
            report.total_elapsed_ms = round((time.monotonic()-start)*1000, 1)
            return report
        if (folder / "error").exists():
            raise RuntimeError((folder / "error").read_text(encoding="utf8"))
        if time.monotonic() < deadline:
            raise RuntimeError("求解进程提前退出，请重新生成配方单。")
        raise RuntimeError("本次限时内未找到已核验的配方，可按原条件重试。")


if __name__ == "__main__":
    _worker(Path(sys.argv[1]))
