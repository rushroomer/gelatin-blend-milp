"""Printable sheets for product review and PDFs from the shop-floor Excel template."""

from html import escape
from io import BytesIO
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .product_requirements import finished_check_text
from .style_profile import METRIC_LABELS, OBJECTIVES

CSS = """@page{size:A4 portrait;margin:10mm}*{box-sizing:border-box}body{font:11pt 'Microsoft YaHei','SimSun',sans-serif;color:#152523;margin:auto;max-width:190mm}table{width:100%;border-collapse:collapse;table-layout:fixed}td,th{padding:3pt;border:1px solid #586664;overflow-wrap:anywhere;white-space:pre-wrap}tr{break-inside:avoid}thead{display:table-header-group}h1{font-size:20pt}small{color:#51635e}"""


def page(title, html):
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>'
        + escape(title)
        + "</title><style>"
        + CSS
        + "</style></head><body>"
        + html
        + "</body></html>"
    ).encode("utf-8")


def alignment_page(order, patches, confirmed=False):
    brief = order.get("product_brief", {})
    rows = []

    def add(key, value):
        rows.append(
            "<tr><th>"
            + escape(key)
            + "</th><td>"
            + escape(str(value) if value not in (None, "") else "待填写")
            + "</td></tr>"
        )

    add("用途与产品", " · ".join(filter(None, (brief.get("use"), brief.get("variant")))))
    add("规格 / 确认记录", brief.get("reference"))
    add("状态", "产品方已确认" if confirmed and brief.get("reference") else "待产品方核对")
    add("规格", order.get("spec"))
    for metric, label in METRIC_LABELS.items():
        unit = "g" if metric == "bloom" else "mPa·s"
        fields = [order.get(metric + "_" + s) for s in ("min", "target", "max")]
        add(
            label + " (" + unit + ")",
            "下限 {}，目标 {}，上限 {}".format(*["待填写" if v is None else v for v in fields]),
        )
    add("检测方法 / 条件", brief.get("method"))
    if brief.get("source_family"):
        add("动物来源限制", brief["source_family"])
    add("允许的原料来源", "、".join(order.get("allowed_sources", [])) or "订单未限定")
    add("单次投料量 (kg)", order.get("target_weight_kg"))
    for key, label in (
        ("min_use_kg", "每批起配量 (kg)"),
        ("min_batches", "最少使用批数"),
        ("max_batches", "最多使用批数"),
        ("max_weight_spread_kg", "批间最大投料差 (kg)"),
    ):
        if key in order:
            add(label, order[key])
    profile = order.get("style_profile", {})
    if profile.get("objectives"):
        add("配方偏好", " → ".join(OBJECTIVES[k] for k in profile["objectives"]))
    for key, title in (("headroom", "高于下限"), ("safety_margin", "上下限各留余量")):
        for m, v in profile.get(key, {}).items():
            add(title + " · " + METRIC_LABELS[m], v)
    for a, b in profile.get("incompatible_sources", []):
        add("不可同配", a + " 与 " + b)
    if patches:
        add("补充要求", "，".join(p["text"] for p in patches))
    if brief.get("finished_check"):
        add("成品实测验收项", finished_check_text(brief))
    elif brief.get("use") in ("胶囊", "糖果"):
        add(
            "产品方确认是否适用",
            "胶囊崩解时间（min）及试验方法"
            if brief["use"] == "胶囊"
            else "糖果成品质构硬度、单位及试验方法",
        )
    add("成品 / 工艺验收", brief.get("acceptance"))
    add("生产备注", order.get("order_note"))
    add("产品方确认人 / 日期", "____________________")
    return page(
        "明胶产品需求核对单",
        "<h1>明胶产品需求核对单</h1><p>请核对验收范围、指标单位、检测方法和来源限制。签定规格后可按同一份需求试算不同库存。</p><table><colgroup><col style='width:32%'><col></colgroup>"
        + "".join(rows)
        + "</table>",
    )


def production_html(workbook, snapshot, solution_id):
    wb = load_workbook(BytesIO(workbook))
    try:
        sheet = wb.active
        covered, merged = set(), {}
        for rect in sheet.merged_cells.ranges:
            merged[rect.min_row, rect.min_col] = (
                rect.max_row - rect.min_row + 1,
                rect.max_col - rect.min_col + 1,
            )
            covered.update((r, c) for r, c in rect.cells if (r, c) != (rect.min_row, rect.min_col))
        widths = [sheet.column_dimensions[get_column_letter(i)].width or 12 for i in range(1, 7)]
        html = [
            "<table><colgroup>",
            *[f'<col style="width:{w / sum(widths):.3%}">' for w in widths],
            "</colgroup><thead>",
        ]
        for r in range(1, sheet.max_row + 1):
            if r == 10:
                html.append("</thead><tbody>")
            html.append(f'<tr style="height:{(sheet.row_dimensions[r].height or 18) * 0.84:.2f}pt">')
            for c in range(1, 7):
                if (r, c) in covered:
                    continue
                cell = sheet.cell(r, c)
                rowspan, colspan = merged.get((r, c), (1, 1))
                align = cell.alignment.horizontal or (
                    "right" if isinstance(cell.value, (int, float)) else "center"
                )
                if align not in ("left", "right", "center"):
                    align = "left"
                value = cell.value if cell.value is not None else ""
                if isinstance(value, float):
                    value = f"{value:.6g}"
                html.append(
                    f'<td rowspan="{rowspan}" colspan="{colspan}" style="text-align:{align};font-size:{(cell.font.sz or 10) * 0.9:.2f}pt;font-weight:{700 if cell.font.bold else 400}">{escape(str(value))}</td>'
                )
            html.append("</tr>")
        html.extend(
            [
                "</tbody></table><p><small>库存快照 ",
                escape(snapshot),
                "　·　方案 ",
                escape(solution_id),
                "</small></p>",
            ]
        )
        return page("模拟生产单", "".join(html))
    finally:
        wb.close()


def production_pdf(html):
    paths = [shutil.which(n) for n in ("msedge", "chrome", "chromium", "google-chrome")]
    for env in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        for name in ("Microsoft/Edge/Application/msedge.exe", "Google/Chrome/Application/chrome.exe"):
            if os.environ.get(env):
                paths.append(str(Path(os.environ[env]) / name))
    browser = next((p for p in paths if p and Path(p).is_file()), None)
    if not browser:
        raise ValueError("本机未检测到 Edge 或 Chrome，可下载打印稿后在浏览器中保存为 PDF。")
    with TemporaryDirectory(prefix="gelatin_form_", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        source, dest = root / "form.html", root / "form.pdf"
        source.write_bytes(html)
        try:
            proc = subprocess.run(
                [
                    browser,
                    "--headless",
                    "--disable-gpu",
                    "--no-first-run",
                    "--disable-extensions",
                    "--disable-background-networking",
                    "--no-pdf-header-footer",
                    "--run-all-compositor-stages-before-draw",
                    "--user-data-dir=" + str(root / "profile"),
                    "--print-to-pdf=" + str(dest),
                    source.as_uri(),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=35,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError("浏览器生成 PDF 未完成，可下载打印稿后另存为 PDF。") from exc
        if proc.returncode or not dest.is_file() or not dest.read_bytes().startswith(b"%PDF-"):
            raise ValueError("PDF 生成失败，可下载打印稿后在浏览器中保存为 PDF。")
        return dest.read_bytes()
