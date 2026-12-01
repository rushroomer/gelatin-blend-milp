"""Make a self-contained offline tutorial from successful real-browser recordings."""

import argparse
import base64
import json
import subprocess
from pathlib import Path


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def build(folder, output, ffmpeg):
    chapters = []
    for i in range(1, 10):
        key = f"{i:02d}"
        meta = json.loads((folder / (key + ".json")).read_text(encoding="utf-8"))
        movie = folder / (key + ".mp4")
        if meta["duration"] <= 0 or not meta["cues"] or not movie.is_file():
            raise ValueError(f"第 {key} 章录制不完整")
        # Read every encoded frame before delivering a chapter.
        subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", str(movie), "-f", "null", "-"], check=True)
        frame = subprocess.check_output(
            [
                ffmpeg,
                "-v",
                "error",
                "-ss",
                str(meta["duration"] * 0.58),
                "-i",
                str(movie),
                "-frames:v",
                "1",
                "-vf",
                "scale=950:-2",
                "-vcodec",
                "mjpeg",
                "-f",
                "image2pipe",
                "-",
            ]
        )
        chapters.append(
            dict(meta, poster="data:image/jpeg;base64," + encoded(frame), video=encoded(movie.read_bytes()))
        )
    files = {}
    for name in (
        "教程库存-A.csv",
        "教程库存-B.csv",
        "教学产品需求单.json",
        "教学产品核对单.html",
        "教学模拟生产单.xlsx",
        "教学模拟生产单.pdf",
        "教学余库.csv",
    ):
        files[name] = encoded((folder / name).read_bytes())
    html = Path(__file__).with_name("tutorial.html").read_text(encoding="utf-8")
    payload = json.dumps(
        {"chapters": chapters, "files": files}, ensure_ascii=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    content = html.replace("<!--LESSON-DATA-->", payload)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(content, encoding="utf-8")
    print(
        f"{output} | {len(chapters)} chapters | {sum(c['duration'] for c in chapters):.1f} seconds | {output.stat().st_size} bytes"
    )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("recordings", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("ffmpeg")
    args = cli.parse_args()
    build(args.recordings, args.output, args.ffmpeg)
