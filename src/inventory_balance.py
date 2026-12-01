"""Export a selected strict recipe against the exact uploaded inventory snapshot."""

import csv
import io
import posixpath
from pathlib import Path
from xml.dom import minidom
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .data_loader import (
    compute_inventory_snapshot_hash,
    inventory_columns,
    load_inventory_pool,
    load_inventory_table,
)


def csv_text(data):
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    raise ValueError("CSV 需要使用 UTF-8 或 GB18030 编码。")


def read_inventory(data, filename, checks=None):
    if Path(filename).suffix.lower() == ".csv":
        raw, _ = csv_text(data)
        table = pd.read_csv(io.StringIO(raw), dtype=object, skip_blank_lines=False)
        return load_inventory_table(table, checks if checks is not None else [])
    return load_inventory_pool(io.BytesIO(data), checks=checks)


def balance_rows(solution):
    return [
        {
            "批号": i.batch_id,
            "库位 / 原表行": i.storage_unit_id or f"第 {i.source_row} 行",
            "原库存 (kg)": i.stock_kg,
            "本次投料 (kg)": i.used_kg,
            "剩余 (kg)": i.remaining_stock_kg,
        }
        for i in solution.items
    ]


def export_balance(data, filename, snapshot, solution):
    pool = read_inventory(data, filename)
    if compute_inventory_snapshot_hash(pool) != snapshot or not solution.is_feasible_strict:
        raise ValueError("请基于当前库存重新求解后再导出余库。")
    by_row = {b.source_row: b for b in pool}
    changes = {}
    for item in solution.items:
        before = by_row.get(item.source_row)
        left = item.remaining_stock_kg
        if (
            before is None
            or item.source_row in changes
            or before.batch_id != item.batch_id
            or before.storage_unit_id != item.storage_unit_id
            or before.stock_kg != item.stock_kg
            or item.used_kg <= 0
            or left < 0
            or left != before.stock_kg - item.used_kg
            or any(w <= 0 for w in item.remaining_bags_after)
            or sum(item.remaining_bags_after) != left
        ):
            raise ValueError("投料、库位与原表结余核对失败。")
        changes[item.source_row] = (left, "+".join(map(str, item.remaining_bags_after)))
    if not changes or sum(i.used_kg for i in solution.items) != solution.total_kg:
        raise ValueError("本单投料合计核对失败。")
    if Path(filename).suffix.lower() == ".csv":
        raw, encoding = csv_text(data)
        rows = list(csv.reader(io.StringIO(raw, newline="")))
        heads = inventory_columns(rows[0])
        indices = [rows[0].index(heads[n]) for n in ("结余数量", "分别数量")]
        for row, (stock, bags) in changes.items():
            rows[row - 1][indices[0]], rows[row - 1][indices[1]] = str(stock), bags
        out = io.StringIO(newline="")
        csv.writer(out).writerows(rows)
        return out.getvalue().encode(encoding)

    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        ws = wb.worksheets[0]
        title = ws.title
        headers = list(next(ws.values))
        heads = inventory_columns(headers)
        cols = [get_column_letter(headers.index(heads[n]) + 1) for n in ("结余数量", "分别数量")]
    finally:
        wb.close()
    # Keep the original worksheet parts and request recalculation of dependent Excel totals.
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    output = io.BytesIO()
    with ZipFile(io.BytesIO(data)) as src, ZipFile(output, "w") as dst:
        sheet_tag = next(
            s
            for s in ET.fromstring(src.read("xl/workbook.xml")).iter(f"{{{main_ns}}}sheet")
            if s.get("name") == title
        )
        rid = sheet_tag.get(f"{{{rel_ns}}}id")
        target = next(
            r.get("Target")
            for r in ET.fromstring(src.read("xl/_rels/workbook.xml.rels"))
            if r.get("Id") == rid
        )
        path = (
            target.lstrip("/")
            if target.startswith("/")
            else posixpath.normpath(posixpath.join("xl", target))
        )
        xml = minidom.parseString(src.read(path))
        pending = {f"{col}{r}": value for r, vals in changes.items() for col, value in zip(cols, vals)}
        for cell in xml.getElementsByTagNameNS(main_ns, "c"):
            ref = cell.getAttribute("r")
            if ref not in pending:
                continue
            value = pending.pop(ref)
            for child in list(cell.childNodes):
                if child.nodeType == child.ELEMENT_NODE and child.localName in ("f", "v", "is"):
                    cell.removeChild(child)
            cell.setAttribute("t", "n" if isinstance(value, int) else "str")
            node = xml.createElementNS(main_ns, (cell.prefix + ":" if cell.prefix else "") + "v")
            node.appendChild(xml.createTextNode(str(value)))
            cell.insertBefore(node, cell.firstChild)
        # Empty bag-detail cells from incomplete rows are ineligible for solving.
        if pending:
            raise ValueError("原工作表中缺少需扣减的物理库存单元格。")
        workbook = minidom.parseString(src.read("xl/workbook.xml"))
        parent = workbook.documentElement
        calc = next(iter(parent.getElementsByTagNameNS(main_ns, "calcPr")), None)
        if calc is None:
            calc = workbook.createElementNS(
                main_ns, (parent.prefix + ":" if parent.prefix else "") + "calcPr"
            )
            following = {
                "oleSize",
                "customWorkbookViews",
                "pivotCaches",
                "smartTagPr",
                "smartTagTypes",
                "webPublishing",
                "fileRecoveryPr",
                "webPublishObjects",
                "extLst",
            }
            anchor = next(
                (n for n in parent.childNodes if n.nodeType == n.ELEMENT_NODE and n.localName in following),
                None,
            )
            parent.insertBefore(calc, anchor)
        for key, val in (("calcMode", "auto"), ("fullCalcOnLoad", "1"), ("forceFullCalc", "1")):
            calc.setAttribute(key, val)
        replacements = {
            path: xml.toxml(encoding="UTF-8"),
            "xl/workbook.xml": workbook.toxml(encoding="UTF-8"),
        }
        for entry in src.infolist():
            dst.writestr(
                entry, replacements[entry.filename] if entry.filename in replacements else src.read(entry)
            )
        workbook.unlink()
        xml.unlink()
    return output.getvalue()
