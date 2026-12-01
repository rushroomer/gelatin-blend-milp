"""Fill the six-column RSOP-MD-014A2 layout transcribed from the 2026 shop-floor form."""
from collections import Counter
from copy import copy
from io import BytesIO
from math import fsum
from pathlib import Path
import re

from openpyxl import load_workbook
from openpyxl.worksheet.page import PageMargins

from .milp_engine import _effective_bv


def _extend_form(sheet, extra):
    """Move the complete footer, including its merged cells and row heights."""
    if not extra:
        return
    footer = [copy(area) for area in sheet.merged_cells.ranges if area.min_row >= 16]
    for area in footer:
        sheet.unmerge_cells(str(area))
    heights = {row: sheet.row_dimensions[row].height for row in range(16, 23)}
    sheet.insert_rows(16, extra)
    for row, height in heights.items():
        sheet.row_dimensions[row + extra].height = height
    for row in range(16, 16 + extra):
        sheet.row_dimensions[row].height = sheet.row_dimensions[15].height
        for col in range(1, 7):
            sheet.cell(row, col)._style = copy(sheet.cell(15, col)._style)
    for area in footer:
        area.shift(row_shift=extra)
        sheet.merge_cells(str(area))


def _choices(options, selected, suffix):
    values = [("☑" if value == selected else "□") + value for value in options]
    values.append("☑" + selected if selected and selected not in options else "□　　　" + suffix)
    return "，".join(values)


def export_simulated_production_form(req, sol):
    if not sol.is_feasible_strict or not sol.items or sol.total_kg <= 0:
        raise ValueError("模拟生产单需要一套满足订单条件的配方。")
    book = load_workbook(Path(__file__).with_name("production_form.xlsx"))
    sheet = book.active
    extra = max(0, len(sol.items) - 6)
    _extend_form(sheet, extra)

    def explicit(field):
        return getattr(req, field) if req.effective_field_sources.get(field) == "USER_EXPLICIT" else None

    def put(address, value):
        if value is not None:
            cell = sheet[address]
            cell.value = value
            if isinstance(value, str):
                cell.data_type = "s"

    put("B4", req.product_name)
    put("B5", req.spec)
    put("D5", explicit("batch_no"))
    put("F5", explicit("prod_date"))
    pack = explicit("pack_spec")
    put("B6", pack)
    quantity = f"共{req.target_weight_kg}Kg"
    bag = re.fullmatch(r"\s*([1-9]\d*)\s*(?:kg|公斤|千克)\s*/\s*袋\s*", pack or "", re.I)
    if bag and req.target_weight_kg % int(bag[1]) == 0:
        quantity = f"{req.target_weight_kg // int(bag[1])}袋；" + quantity
    put("D6", quantity)
    repeated = Counter(it.batch_id for it in sol.items)
    blooms, viscosities = [], []
    for row, it in enumerate(sol.items, 10):
        bloom, visc = _effective_bv(it, req.use_calibration)
        blooms.append(it.used_kg * bloom)
        viscosities.append(it.used_kg * visc)
        note = it.order_remark if it.split_taken_kg else ""
        if repeated[it.batch_id] > 1:
            note = " · ".join(filter(None, (it.storage_unit_id or f"原表第 {it.source_row} 行", note)))
        values = (it.batch_id, it.qty_display if "/" in it.qty_display else it.used_kg,
                  it.pieces_count, bloom if "bloom" not in req.disabled_quality else None,
                  visc if "visc" not in req.disabled_quality else None, note or None)
        for col, value in zip("ABCDEF", values):
            put(f"{col}{row}", value)
        if len(note) > 17:
            sheet.row_dimensions[row].height = max(30, 18 * ((len(note) + 14) // 15))
    total = 17 + extra
    put(f"B{total}", sol.total_kg)
    if "bloom" not in req.disabled_quality:
        put(f"D{total}", fsum(blooms) / sol.total_kg)
    if "visc" not in req.disabled_quality:
        put(f"E{total}", fsum(viscosities) / sol.total_kg)
    put(f"B{19+extra}", _choices(("8目","20目","30目","40目","50目","60目"), explicit("mesh_size"), "目"))
    put(f"B{20+extra}", _choices(("常规外袋","白纸袋","英文袋","常规吨袋","空白吨袋","益心专用袋","仙乐专用袋"), explicit("bag_type"), "袋"))
    from .product_requirements import finished_check_text
    brief = req.product_brief
    product_note = " · ".join(filter(None, (brief.get("use"), brief.get("variant"), brief.get("reference"),
                                            brief.get("source_family"), brief.get("method"), finished_check_text(brief), brief.get("acceptance"))))
    note = "　".join(filter(None, ("模拟单，仅供演示", explicit("order_note"), product_note)))
    put(f"B{21+extra}", note)
    if product_note:
        sheet.row_dimensions[21 + extra].height = max(35, 17 * ((len(note) + 39) // 40))
    end = 22 + extra
    sheet.print_area = f"A1:F{end}"
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "portrait"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 1 if extra <= 6 else 0
    if extra > 6:
        sheet.print_title_rows = "1:9"
    sheet.page_margins = PageMargins(left=.25, right=.25, top=.35, bottom=.35, header=.15, footer=.15)
    sheet.print_options.horizontalCentered = True
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()
