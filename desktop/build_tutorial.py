"""Build the offline guide and export the matching web media index."""

import argparse
import base64
import json
import os
import subprocess
import tempfile
from pathlib import Path

CHAPTER_IDS = ("01", "02", "03", "04", "05", "06")
INPUTS = ("教程库存-A.csv", "教程库存-B.csv", "教学配料订单.json")
OUTPUTS = ("教学模拟生产单.xlsx", "教学模拟生产单.pdf", "教学余库.csv")


def encoded(data):
    return base64.b64encode(data).decode("ascii")


def build(folder, output, ffmpeg):
    chapters, media = [], []
    for key in CHAPTER_IDS:
        meta = json.loads((folder / f"{key}.json").read_text(encoding="utf-8"))
        movie = folder / f"{key}.mp4"
        cues = [cue["time"] for cue in meta["cues"]]
        duration = meta["duration"]
        poster_time = meta["posterTime"]
        if (
            meta["id"] != key
            or not movie.is_file()
            or duration <= 0
            or not 0 <= poster_time < duration
            or not cues
            or cues != sorted(cues)
            or min(cues) < 0
            or max(cues) >= duration
        ):
            raise ValueError(f"第 {key} 章的录屏、字幕或预览时间不完整")
        subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", str(movie), "-f", "null", "-"], check=True)
        frame = subprocess.check_output(
            [
                ffmpeg,
                "-v",
                "error",
                "-ss",
                str(poster_time),
                "-i",
                str(movie),
                "-frames:v",
                "1",
                "-vf",
                "scale=1100:-2",
                "-vcodec",
                "mjpeg",
                "-f",
                "image2pipe",
                "-",
            ]
        )
        if not frame.startswith(b"\xff\xd8"):
            raise ValueError(f"第 {key} 章未能取得预览帧")
        poster = folder / f"{key}.jpg"
        poster.write_bytes(frame)
        media.append(dict(meta, video=movie.name, poster=poster.name))
        chapters.append(
            dict(meta, poster="data:image/jpeg;base64," + encoded(frame), video=encoded(movie.read_bytes()))
        )
    files = {name: encoded((folder / name).read_bytes()) for name in INPUTS + OUTPUTS}
    groups = {"inputs": INPUTS, "outputs": OUTPUTS}
    index = {"chapters": media, "files": groups}
    (folder / "chapters.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    html = Path(__file__).with_name("tutorial.html").read_text(encoding="utf-8")
    version = (Path(__file__).resolve().parents[1] / "VERSION").read_text(encoding="ascii").strip()
    html = html.replace("{{VERSION}}", version)
    for i in range(1,4):
        shot=Path(__file__).resolve().parents[1]/"docs"/"console"/f"console-{i}.png"
        html=html.replace("{{CONSOLE_"+str(i)+"}}",encoded(shot.read_bytes()))
    payload = json.dumps(
        {"chapters": chapters, "files": files, "groups": groups}, ensure_ascii=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    if html.count("<!--LESSON-DATA-->") != 1:
        raise ValueError("找不到教程内容的位置")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as draft:
        draft_path = Path(draft.name)
    try:
        draft_path.write_text(html.replace("<!--LESSON-DATA-->", payload), encoding="utf-8")
        os.replace(draft_path, output)
    finally:
        draft_path.unlink(missing_ok=True)
    duration = sum(chapter["duration"] for chapter in chapters)
    print(f"{output} | {len(chapters)} chapters | {duration:.1f} seconds | {output.stat().st_size} bytes")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("recordings", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("ffmpeg")
    args = cli.parse_args()
    build(args.recordings, args.output, args.ffmpeg)
