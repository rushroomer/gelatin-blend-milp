"""
Excel 标准输入/输出模块（已按 QA-01 / QA-04 / QA-05 审计加固）
-------------------------------------------------------------------------
关键审计保障：
1. [QA-01] 严格管控正式生产指令签发：当方案不满足正式签发条件（`!sol.can_issue_order`，例如弹性降级诊断候选、
   含 `△` 待复检批次、含未检安全项或历史演示重建库存）时，第 3 个工作表**绝不生成正式《生产指令单 NO:RSOP-MD-014A2》**，
   而是输出红框警示的《3_诊断预览_禁止签发》，列明阻断签发的具体原因与原值→建议值修订表。
2. [QA-01] 原始缺测项（如未逐批检测的铬/灰分/微生物）在导出表中显式保留 `"未检/待确认"`，绝不伪造实测合格值。
3. [QA-05] 当开启皮种经验校准系数 (`use_calibration=True`) 时，Sheet 2 同步写入校准系数列与校准加权公式，保证
   求解器、QA 体检表与 Excel 公式三处口径 100% 一致。
"""
from __future__ import annotations

import io
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .data_loader import apply_spec_defaults, SOURCE_CALIBRATION, VALID_STRATEGIES, BatchItem, BlendRequest
from .milp_engine import OptimizationReport, RecipeSolution, resolve_selected_solution


THIN_SIDE = Side(border_style="thin", color="333333")
BOX_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

FILL_HEADER_BLUE = PatternFill("solid", fgColor="1F4E78")
FILL_SUB_BLUE = PatternFill("solid", fgColor="D9E1F2")
FILL_CYAN = PatternFill("solid", fgColor="00B0F0")
FILL_GOLD = PatternFill("solid", fgColor="FFC000")
FILL_PINK = PatternFill("solid", fgColor="FF66FF")
FILL_GREEN = PatternFill("solid", fgColor="E2EFDA")
FILL_YELLOW = PatternFill("solid", fgColor="FFF2CC")
FILL_RED = PatternFill("solid", fgColor="FCE4D6")
FILL_DARK_RED = PatternFill("solid", fgColor="C00000")
FILL_GRAY = PatternFill("solid", fgColor="F2F2F2")

FONT_WHITE_B = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
FONT_TITLE = Font(name="SimSun", size=15, bold=True)
FONT_SUBTITLE = Font(name="SimSun", size=13, bold=True)
FONT_B = Font(name="Microsoft YaHei", size=10, bold=True)
FONT_REG = Font(name="Microsoft YaHei", size=10)
FONT_PRINT = Font(name="SimSun", size=10)
FONT_PRINT_B = Font(name="SimSun", size=10, bold=True)


def _auto_fit_columns(ws, min_w: int = 9, max_w: int = 36) -> None:
    for col in ws.columns:
        col_letter = get_column_letter(col[0].column)
        best = min_w
        for cell in col[:60]:
            val = str(cell.value or "")
            if val.startswith("="):
                continue
            cn_chars = sum(1 for ch in val if ord(ch) > 127)
            est = len(val) + int(cn_chars * 0.85) + 2
            if est > best:
                best = min(max_w, est)
        ws.column_dimensions[col_letter].width = best


PARAM_ROWS_META = [
    ("基础订单", "batch_no", "成品拌粉批号", "如 2611060"),
    ("基础订单", "product_name", "产品名称", "食品添加剂 明胶 / 胶囊用明胶 / 药用明胶"),
    ("基础订单", "spec", "产品规格模板", "如 220BL / 240BL / 180BL / 200胶囊 / 100PS"),
    ("基础订单", "prod_date", "计划生产日期", "YYYY-MM-DD"),
    ("基础订单", "pack_spec", "包装规格", "默认 25kg/袋"),
    ("基础订单", "target_weight_kg", "目标投料总重 (kg)", "正整数，如 10000"),
    ("基础订单", "weight_overflow_kg", "允许投料正偏差上限 (kg)", "非负整数，如 50（允许 10000~10050kg）"),
    ("基础订单", "mesh_size", "颗粒目数", "8目 / 20目 / 30目 / 40目 / 50目 / 60目"),
    ("基础订单", "bag_type", "包装外袋类型", "常规外袋 / 白纸袋 / 英文袋 / 常规吨袋 / 仙乐专用袋"),
    ("基础订单", "mix_hours", "混拌时长 (小时)", "默认 1.0 小时"),
    ("基础订单", "order_note", "生产指令备注", "打印在指令单底部的操作备注"),
    ("L1 成品核心规格", "bloom_target", "目标冻力 Bloom (g)", "成品加权冻力中心目标值"),
    ("L1 成品核心规格", "bloom_min", "成品冻力硬下限 (g)", "成品加权冻力最低允许值"),
    ("L1 成品核心规格", "bloom_max", "成品冻力硬上限 (g)", "成品加权冻力最高允许值"),
    ("L1 成品核心规格", "visc_target", "目标勃氏粘度 (mPa·s)", "成品加权粘度中心目标值"),
    ("L1 成品核心规格", "visc_min", "成品勃氏粘度硬下限 (mPa·s)", "成品加权勃氏粘度最低允许值"),
    ("L1 成品核心规格", "visc_max", "成品勃氏粘度硬上限 (mPa·s)", "成品加权勃氏粘度最高允许值"),
    ("L3 批次跨度", "bloom_spread_max", "半成品冻力最大极差 (g)", "入选最高与最低冻力半成品极差上限（如 150g）"),
    ("L2 成品理化规格", "color_max", "成品加权色泽上限", "如 4.5"),
    ("L2 成品理化规格", "moisture_max", "成品加权水份上限 (%)", "如 12.5"),
    ("L2 成品理化规格", "visc_drop_max", "成品加权粘度下降上限 (%)", "如 5.0"),
    ("L2 成品理化规格", "ph_min", "成品加权 pH 下限", "如 5.4"),
    ("L2 成品理化规格", "ph_max", "成品加权 pH 上限", "如 6.2"),
    ("L2 成品理化规格", "cond_max", "成品加权电导率上限", "如 90"),
    ("L2 成品理化规格", "trans_450_min", "成品透光率 450nm 下限 (%)", "如 85"),
    ("L2 成品理化规格", "trans_620_min", "成品透光率 620nm 下限 (%)", "如 96"),
    ("L2 成品理化规格", "black_max", "成品物理杂质·黑点上限", "如 5.5"),
    ("L2 成品理化规格", "fiber_max", "成品物理杂质·纤维上限", "如 5.5"),
    ("L0 安全红线(不可放宽)", "allowed_sources", "允许参与混配的皮种", "逗号分隔，如：酸法牛皮"),
    ("L0 安全红线(不可放宽)", "peroxide_max", "单批过氧化物上限", "国标 = 0（不得显蓝色）"),
    ("L0 安全红线(不可放宽)", "batch_so2_max", "单批二氧化硫准入上限 (ppm)", "单批初筛红线，如 30"),
    ("L0 安全红线(不可放宽)", "so2_max", "成品加权二氧化硫上限 (ppm)", "成品红线，如 15~20"),
    ("L0 安全红线(不可放宽)", "chromium_max", "单批及成品铬上限 (ppm)", "国标红线 ≤ 2.0 ppm"),
    ("L0 安全红线(不可放宽)", "batch_moisture_max", "单批水份初筛上限 (%)", "半成品逐批初筛上限，如 14.0"),
    ("L0 安全红线(不可放宽)", "batch_trans_450_min", "单批450nm透光率初筛下限 (%)", "半成品逐批初筛下限，如 70.0"),
    ("L0 缺测与待检管控", "allow_pending_micro", "允许含△待复检批次参与测算", "是/否（参与测算但阻断正式签发，待复检确认）"),
    ("L0 缺测与待检管控", "allow_unmeasured_safety", "允许常规未逐批检铬项参与测算", "是/否（保留‘未检/待确认’，人工核准前阻断自动签发）"),
    ("L3 配料约束", "min_batches", "至少使用批数", "按实际投料大于零的批次计数"),
    ("L3 配料约束", "max_weight_spread_kg", "批间投料量差上限 (kg)", "入选批次最大投料量减最小投料量；留空时不限"),
    ("L3 配料约束", "demo_share_max", "演示批次合计占比上限 (%)", "按库存演示标记合计；0 排除，100 不限"),
    ("L3 车间拆包策略", "max_batches", "最大混用半成品批数", "如 6~8 批"),
    ("L3 车间拆包策略", "min_use_kg", "单批最小起配量 (kg)", "严格执行，如 500 / 700 / 2000"),
    ("L3 车间拆包策略", "allow_tail_full_clear", "允许低于起配量尾料整批清仓豁免", "是/否（默认否，开启时显式记录豁免批次）"),
    ("L3 车间拆包策略", "max_split_bags", "最多允许拆零吨袋数", "如 1（0 表示强制 100% 整吨袋领用）"),
    ("L3 车间拆包策略", "min_split_kg", "单袋最小拆取与余料下限 (kg)", "严格执行，默认 20 kg（称量精度 1 kg）"),
    ("质量要求", "disabled_quality", "停用的可选质量项", "逗号分隔质量指标编码，留空时全部生效"),
    ("求解策略", "preferred_strategy", "默认求解策略", " / ".join(VALID_STRATEGIES)),
    ("求解策略", "preferred_strategies", "按顺序独立求解的策略列表", "逗号分隔策略编码，如 min_sources,min_overweight"),
    ("L3 锁批与排批", "locked_batches", "人工锁定必选批号", "必须在满足 L0 安全红线的合规池内固定"),
    ("L3 锁批与排批", "excluded_batches", "人工排除禁用批号", "逗号分隔批号"),
    ("L3 二期校准接口", "use_calibration", "启用皮种非线性校准系数", "是/否（开启时求解、体检与Excel公式同步使用校准值）"),
]


def write_inventory_excel(filepath: str, pool: List[BatchItem]) -> None:
    wb = openpyxl.Workbook()
    wb.active.title = "半成品库存"
    _write_inventory_rows(wb.active, pool)
    wb.save(filepath)


def _write_inventory_rows(ws_inv, pool: List[BatchItem]) -> None:
    inv_headers = [
        "结余数量", "批  号", "皮种", "分别数量", "检验日期", "重量kg", "演示重建标记",
        "色泽", "冻力Bloom g", "加权冻力占位", "勃氏粘度 mPa.s", "加权粘度占位",
        "粘度下降 %", "透明度 mm", "水份 %", "PH", "电导率", "等电点",
        "过氧化物（不得显蓝色）", "二氧化硫 ＜1ml", "灰分 ≤2.0%", "铬 ≤2ppm",
        "透光率450nm", "透光率620nm", "细菌总数个/g", "霉菌", "大肠杆菌", "沙门氏菌",
        "杂菌", "高温", "孢子", "杂质", "备注"
    ]
    raw_headers = {b.so2_source_header for b in pool if b.so2 is None and b.so2_source_value}
    keep_original_so2_column = len(raw_headers) == 1 and all(b.so2 is None for b in pool)
    inv_headers[19] = next(iter(raw_headers)) if keep_original_so2_column else "二氧化硫 (ppm)"
    keep_raw_sidecar = bool(raw_headers) and not keep_original_so2_column
    if keep_raw_sidecar:
        inv_headers.extend(["原始检验列名", "原始检验值（单位待核）"])
    has_locations = any(b.storage_unit_id for b in pool)
    if has_locations:
        inv_headers.append("库位编码")
    has_prices = any(b.unit_cost_per_kg is not None for b in pool)
    if has_prices:
        inv_headers.append("单价（元/kg）")
    ws_inv.append(inv_headers)
    for col_i in range(1, len(inv_headers) + 1):
        c = ws_inv.cell(1, col_i)
        c.fill = FILL_HEADER_BLUE
        c.font = FONT_WHITE_B
        c.border = BOX_BORDER

    for b in pool:
        # 严格保留 None 空值（不把未检铬/过氧化物/微生物写成合格值！）
        ws_inv.append([
            b.stock_kg, b.batch_id, b.source, b.bags_raw, b.test_date, b.orig_weight_kg,
            "历史重建" if b.is_reconstructed_demo else "",
            None if "color" in b.imputed_fields else b.color,
            b.bloom, 0, b.viscosity, 0,
            None if "viscosity_drop" in b.imputed_fields else b.viscosity_drop,
            None,
            None if "moisture" in b.imputed_fields else b.moisture,
            None if "ph" in b.imputed_fields else b.ph,
            None if "conductivity" in b.imputed_fields else b.conductivity,
            None if "iph" in b.imputed_fields else b.iph,
            b.unresolved_safety_readings.get("peroxide", b.peroxide),
            (b.so2_source_value or None) if keep_original_so2_column else b.unresolved_safety_readings.get("so2", b.so2),
            b.ash, b.unresolved_safety_readings.get("chromium", b.chromium),
            None if "trans_450" in b.imputed_fields else b.trans_450,
            None if "trans_620" in b.imputed_fields else b.trans_620,
            None if b.bacteria_str == "未检/待确认" else b.bacteria_str,
            None if b.mold_str == "未检/待确认" else b.mold_str,
            None if b.ecoli_str == "未检/待确认" else b.ecoli_str,
            None if b.salmonella_str == "未检/待确认" else b.salmonella_str,
            "△" if b.micro_status == "WARN_PENDING" else "",
            None, None,
            None if b.impurity_raw == "未检/待确认" else b.impurity_raw,
            b.remark,
            *([b.so2_source_header, b.so2_source_value] if keep_raw_sidecar else []),
            *([b.storage_unit_id] if has_locations else []),
            *([b.unit_cost_per_kg] if has_prices else []),
        ])
        r_idx = ws_inv.max_row
        for col_i in range(1, len(inv_headers) + 1):
            ws_inv.cell(r_idx, col_i).font = FONT_REG
            ws_inv.cell(r_idx, col_i).border = BOX_BORDER

    _auto_fit_columns(ws_inv)


def write_input_excel(
    filepath: str,
    req: BlendRequest,
    pool: List[BatchItem],
    benchmark_rows: Optional[List[Dict[str, Any]]] = None,
) -> None:
    wb = openpyxl.Workbook()
    ws_p = wb.active
    ws_p.title = "1_订单与约束参数"

    headers_p = ["所属层级与模块", "参数键 (请勿修改)", "参数中文名称", "设定值 (用户填写区)", "填写说明与模型映射"]
    ws_p.append(headers_p)
    for col_i in range(1, 6):
        c = ws_p.cell(1, col_i)
        c.fill = FILL_HEADER_BLUE
        c.font = FONT_WHITE_B
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = BOX_BORDER

    req_dict = req.to_dict()
    for mod, key, cn_name, desc in PARAM_ROWS_META:
        raw_v = req_dict.get(key, "")
        if isinstance(raw_v, list):
            disp_v = ", ".join(str(x) for x in raw_v)
        elif isinstance(raw_v, bool):
            disp_v = "是" if raw_v else "否"
        else:
            disp_v = raw_v
        ws_p.append([mod, key, cn_name, disp_v, desc])
        r_idx = ws_p.max_row
        for col_i in range(1, 6):
            cell = ws_p.cell(r_idx, col_i)
            cell.font = FONT_B if col_i == 4 else FONT_REG
            cell.border = BOX_BORDER
            if col_i == 4:
                cell.fill = FILL_YELLOW

    _auto_fit_columns(ws_p)

    _write_inventory_rows(wb.create_sheet("2_半成品库存池"), pool)

    if benchmark_rows:
        ws_bm = wb.create_sheet("3_人工基准方案")
        ws_bm.append(["半成品批号", "人工领用量kg", "领用件数", "冻力g", "粘度mPa.s", "人工拆包备注"])
        for col_i in range(1, 7):
            c = ws_bm.cell(1, col_i)
            c.fill = FILL_HEADER_BLUE
            c.font = FONT_WHITE_B
            c.border = BOX_BORDER
        for r in benchmark_rows:
            ws_bm.append([r["batch_id"], r["used_kg"], r["pieces"], r["bloom"], r["viscosity"], r["remark"]])
        _auto_fit_columns(ws_bm)

    wb.save(filepath)


def export_result_excel(
    req: BlendRequest,
    pool: List[BatchItem],
    report: OptimizationReport,
    selected_idx: Optional[int] = 0,
    benchmark: Optional[Dict[str, Any]] = None,
    output_path: Optional[str] = None,
    selected_solution_id: Optional[str] = None,
    expected_snapshot_hash: Optional[str] = None,
    expected_request_id: Optional[str] = None,
) -> bytes:
    sol_main: Optional[RecipeSolution] = resolve_selected_solution(
        report,
        selected_idx=selected_idx,
        selected_solution_id=selected_solution_id,
        expected_snapshot_hash=expected_snapshot_hash,
        expected_request_id=expected_request_id,
    )
    if report.effective_request.get("recipe_only"):
        from dataclasses import replace
        chosen = replace(report, solutions=[sol_main] if sol_main else [])
        return export_multi_plan_excel(req, pool, chosen, output_path, max_sheets=1)
    wb = openpyxl.Workbook()

    # ------------------------------------------------------------------------
    # Sheet 1: 多方案对比、求解状态与 QA 体检 / 冲突诊断
    # ------------------------------------------------------------------------
    ws1 = wb.active
    ws1.title = "1_多方案对比与体检"
    ws1.append([f"福宁浦明胶智能混配推荐报告 — 成品批号 {req.batch_no} ({req.spec}) | 请求ID: {report.request_id} | 库存快照: {report.inventory_snapshot_hash}"])
    ws1.merge_cells("A1:M1")
    ws1["A1"].font = Font(name="Microsoft YaHei", size=12, bold=True, color="1F4E78")

    status_banner = (
        f"[{report.pipeline_status} · {report.reason_code}] "
        + (
            f"✅ 严格可行（合规入围 {report.eligible_pool_count}/{report.total_pool_count} 批，"
            f"{report.search_completeness_desc} 耗时 {report.total_elapsed_ms:.0f} ms）"
            if report.is_strictly_feasible
            else f"⚠️ 未得严格可行解 | 责任角色：{report.responsible_role} | 下一步：{report.next_action_guide}（耗时 {report.total_elapsed_ms:.0f} ms）"
        )
    )
    ws1.append([status_banner])
    ws1.merge_cells("A2:M2")
    ws1["A2"].font = FONT_B
    ws1["A2"].fill = FILL_GREEN if report.is_strictly_feasible else FILL_RED

    ws1.append([])
    ws1.append(["一、推荐方案组合与人工基准同台对比"])
    ws1.cell(ws1.max_row, 1).font = FONT_B

    cmp_headers = [
        "方案名称", "求解状态 (Gap)", "签发许可状态", "总投料量(kg)",
        "生效冻力(g)", "冻力偏差", "生效粘度(mPa·s)", "粘度偏差",
        "选用批数", "总件数", "拆零袋数", "半成品极差(g)", "约束/整数最大残差"
    ]
    ws1.append(cmp_headers)
    hdr_r = ws1.max_row
    for ci in range(1, len(cmp_headers) + 1):
        c = ws1.cell(hdr_r, ci)
        c.fill = FILL_HEADER_BLUE
        c.font = FONT_WHITE_B
        c.alignment = Alignment(horizontal="center")
        c.border = BOX_BORDER

    for idx_s, s in enumerate(report.solutions):
        is_chosen = (sol_main is not None and s.solution_id == sol_main.solution_id)
        issue_tag = f"{'★当前选中 · ' if is_chosen else ''}{s.disposition_label} [{s.solution_id}]"
        st_str = f"{s.solve_status} ({s.mip_gap_pct:.2f}%)"
        ws1.append([
            s.strategy_name, st_str, issue_tag, s.total_kg,
            s.effective_bloom, f"{s.bloom_dev:+.2f}",
            round(s.effective_visc, 3), f"{s.visc_dev:+.3f}",
            s.batch_count, s.total_pieces, s.split_bag_count, s.bloom_spread,
            f"{max(s.max_constr_residual, s.max_int_residual):.1e}"
        ])
        rr = ws1.max_row
        for ci in range(1, len(cmp_headers) + 1):
            cell = ws1.cell(rr, ci)
            cell.font = FONT_B if is_chosen else FONT_REG
            cell.border = BOX_BORDER
            if is_chosen:
                cell.fill = FILL_GREEN if s.can_issue_order else FILL_YELLOW

    if benchmark:
        ws1.append([
            benchmark["name"], "人工对照基准", "历史已签发实操", benchmark["total_kg"],
            benchmark["weighted_bloom"], f"{benchmark['weighted_bloom'] - req.bloom_target:+.2f}",
            round(benchmark["weighted_visc"], 3), f"{benchmark['weighted_visc'] - req.visc_target:+.3f}",
            benchmark["batch_count"], sum(row["pieces"] for row in benchmark["items"]), benchmark["split_bags"], benchmark["bloom_spread"], "-"
        ])
        rr = ws1.max_row
        for ci in range(1, len(cmp_headers) + 1):
            c = ws1.cell(rr, ci)
            c.font = FONT_REG
            c.fill = FILL_SUB_BLUE
            c.border = BOX_BORDER

    if report.conflict_summary or (sol_main and sol_main.issuance_block_reasons):
        ws1.append([])
        ws1.append(["二、冲突诊断 / 签发管控核验说明"])
        ws1.cell(ws1.max_row, 1).font = FONT_B
        for msg in report.conflict_summary:
            ws1.append([f"• [约束冲突] {msg}"])
            ws1.cell(ws1.max_row, 1).fill = FILL_RED
        if sol_main:
            for br in sol_main.issuance_block_reasons:
                ws1.append([f"• [签发管控] {br}"])
                ws1.cell(ws1.max_row, 1).fill = FILL_YELLOW
            for ex in sol_main.applied_exceptions:
                ws1.append([f"• [授权例外] {ex}"])

    if sol_main is not None:
        ws1.append([])
        ws1.append([f"三、选定方案【{sol_main.strategy_name}】全指标 QA 品控体检表"])
        ws1.cell(ws1.max_row, 1).font = FONT_B
        qa_headers = ["检测指标", "预测结果", "单位", "目标与红线标准", "合规状态灯", "安全裕度说明"]
        ws1.append(qa_headers)
        qr = ws1.max_row
        for ci in range(1, 7):
            c = ws1.cell(qr, ci)
            c.fill = FILL_HEADER_BLUE
            c.font = FONT_WHITE_B
            c.border = BOX_BORDER
        for qc in sol_main.qa_checks:
            lamp = "🟢 绿灯达标" if qc.status == "GREEN" else ("🟡 黄灯临界" if qc.status == "YELLOW" else "🔴 红灯超界")
            ws1.append([qc.metric_name, qc.predicted_value, qc.unit, qc.rule_desc, lamp, qc.margin_desc])
            rr = ws1.max_row
            row_fill = FILL_GREEN if qc.status == "GREEN" else (FILL_YELLOW if qc.status == "YELLOW" else FILL_RED)
            for ci in range(1, 7):
                cell = ws1.cell(rr, ci)
                cell.font = FONT_REG
                cell.border = BOX_BORDER
                if ci == 5:
                    cell.fill = row_fill
                    cell.font = FONT_B

    _auto_fit_columns(ws1)

    # ------------------------------------------------------------------------
    # Sheet 2: 拌粉过程测算表（内置原生动态公式，校准启用时公式同步乘校准系数！QA-05）
    # ------------------------------------------------------------------------
    ws2 = wb.create_sheet("2_拌粉过程测算表")
    proc_headers = [
        "生效加权粘度", "加权粘度积", "生效加权冻力", "加权冻力积", "用量", "批  号", "皮种", "分别数量",
        "检验日期", "重量kg", "领用核对", "色泽", "冻力Bloom g", "粘度下降 %",
        "勃氏粘度 mPa.s", "水份 %", "PH", "电导率", "等电点IPH",
        "过氧化物(实测)", "二氧化硫(实测)", "铬(实测)", "透光率450", "透光率620",
        "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "备注(杂质)",
        "冻力校准系数", "粘度校准系数", "拆包执行指引"
    ]
    ws2.append(proc_headers)
    for ci in range(1, len(proc_headers) + 1):
        c = ws2.cell(1, ci)
        c.font = FONT_B
        c.border = BOX_BORDER
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        if ci == 1:
            c.fill = FILL_CYAN
        elif ci in (3, 13, 15, 17, 20):
            c.fill = FILL_GOLD
        else:
            c.fill = FILL_GRAY

    if sol_main is not None and sol_main.items:
        ws2.cell(2, 1, req.batch_no).fill = FILL_PINK
        ws2.cell(2, 1).font = FONT_B
        ws2.cell(2, 3, f"{req.spec} ({'校准口径' if req.use_calibration else '标准线性加权'})").font = FONT_B

        start_r = 4
        end_r = start_r + len(sol_main.items) - 1

        ws2.cell(3, 1, f"=B3/E3").number_format = "0.000000"
        ws2.cell(3, 2, f"=SUM(B{start_r}:B{end_r})").number_format = "0.00"
        ws2.cell(3, 3, f"=D3/E3").number_format = "0.0000"
        ws2.cell(3, 4, f"=SUM(D{start_r}:D{end_r})").number_format = "0.00"
        ws2.cell(3, 5, f"=SUM(E{start_r}:E{end_r})").number_format = "0"
        for ci in range(1, 6):
            ws2.cell(3, ci).font = FONT_B
            ws2.cell(3, ci).fill = FILL_YELLOW
            ws2.cell(3, ci).border = BOX_BORDER

        for idx_i, d in enumerate(sol_main.items):
            r = start_r + idx_i
            kb, kv = SOURCE_CALIBRATION.get(d.source, (1.0, 1.0)) if req.use_calibration else (1.0, 1.0)
            # B列=E*O*AE (用量*勃氏粘度*粘度校准系数)，D列=E*M*AD (用量*冻力*冻力校准系数)，与求解器完全一致！
            visc_fml = f"=E{r}*O{r}*AE{r}" if req.use_calibration else f"=E{r}*O{r}"
            bloom_fml = f"=E{r}*M{r}*AD{r}" if req.use_calibration else f"=E{r}*M{r}"
            row_vals = [
                None,
                visc_fml,
                None,
                bloom_fml,
                d.used_kg,
                d.batch_id,
                d.source,
                d.bags_raw,
                d.test_date,
                d.orig_weight_kg,
                d.used_kg,
                f"{d.color}(预估)" if "color" in d.imputed_fields else d.color,
                d.bloom,
                f"{d.viscosity_drop}(预估)" if "viscosity_drop" in d.imputed_fields else d.viscosity_drop,
                d.viscosity,
                f"{d.moisture}(预估)" if "moisture" in d.imputed_fields else d.moisture,
                f"{d.ph}(预估)" if "ph" in d.imputed_fields else d.ph,
                f"{d.conductivity}(预估)" if "conductivity" in d.imputed_fields else d.conductivity,
                f"{d.iph}(预估)" if "iph" in d.imputed_fields else d.iph,
                "未检/待确认" if d.peroxide is None else d.peroxide,
                "未检/待确认" if d.so2 is None else d.so2,
                "未检/待确认" if d.chromium is None else d.chromium,
                d.trans_450,
                d.trans_620,
                d.bacteria_str,
                d.mold_str,
                d.ecoli_str,
                d.salmonella_str,
                d.impurity_raw,
                kb,
                kv,
                d.warehouse_guide,
            ]
            for ci, val in enumerate(row_vals, start=1):
                cell = ws2.cell(r, ci, val)
                cell.font = FONT_B if ci in (5, 6) else FONT_REG
                cell.border = BOX_BORDER
                if d.split_taken_kg > 0 and ci in (5, 6, 32):
                    cell.fill = FILL_YELLOW

    _auto_fit_columns(ws2)

    # ------------------------------------------------------------------------
    # Sheet 3: 严格区分【正式生产指令单】与【不可签发诊断/复核预览表】(QA-01 核心要求！)
    # ------------------------------------------------------------------------
    if sol_main is not None and report.is_strictly_feasible and sol_main.can_issue_order:
        ws3 = wb.create_sheet("3_生产指令打印单")
        ws3.page_setup.paperSize = ws3.PAPERSIZE_A4

        ws3.merge_cells("A1:F1")
        ws3["A1"] = "福建省福宁浦生物科技有限公司"
        ws3["A1"].font = FONT_SUBTITLE
        ws3["A1"].alignment = Alignment(horizontal="center", vertical="center")

        ws3.merge_cells("A2:F2")
        ws3["A2"] = "明胶批包装（配制、混合）生产指令"
        ws3["A2"].font = FONT_TITLE
        ws3["A2"].alignment = Alignment(horizontal="center", vertical="center")
        ws3.row_dimensions[2].height = 26

        ws3.merge_cells("D3:F3")
        ws3["D3"] = "NO:RSOP-MD-014A2"
        ws3["D3"].font = FONT_PRINT_B
        ws3["D3"].alignment = Alignment(horizontal="center", vertical="center")

        ws3["A4"] = "产品名称"
        ws3.merge_cells("B4:F4")
        ws3["B4"] = req.product_name

        ws3["A5"] = "产品规格"
        ws3["B5"] = req.spec
        ws3["C5"] = "批  号"
        ws3["D5"] = req.batch_no
        ws3["E5"] = "生产日期"
        ws3["F5"] = req.prod_date

        ws3["A6"] = "包装规格"
        ws3["B6"] = req.pack_spec
        ws3["C6"] = "批  量"
        ws3.merge_cells("D6:F6")
        ws3["D6"] = f"目标 {req.target_weight_kg:,} kg；实投 {sol_main.total_kg:,} kg"

        ws3["A7"] = "编制人/日期"
        ws3.merge_cells("B7:C7")
        ws3["B7"] = f"AI智能推荐 / {req.prod_date}"
        ws3["D7"] = "审核人/日期"
        ws3.merge_cells("E7:F7")
        ws3["E7"] = ""

        ws3.merge_cells("A8:F8")
        ws3["A8"] = "配料计算量"
        ws3["A8"].alignment = Alignment(horizontal="center", vertical="center")
        ws3["A8"].font = FONT_PRINT_B

        tbl_cols = ["半成品批号", "数量/kg", "领用数/件", "冻力/g", "粘度/(mPa·s)", "备注"]
        for ci, cname in enumerate(tbl_cols, start=1):
            c = ws3.cell(9, ci, cname)
            c.font = FONT_PRINT_B
            c.alignment = Alignment(horizontal="center", vertical="center")

        min_item_rows = max(8, len(sol_main.items) + 1)
        for idx_r in range(min_item_rows):
            rr = 10 + idx_r
            ws3.row_dimensions[rr].height = 21
            if idx_r < len(sol_main.items):
                it = sol_main.items[idx_r]
                ws3.cell(rr, 1, it.batch_id)
                ws3.cell(rr, 2, it.qty_display)
                ws3.cell(rr, 3, it.pieces_count)
                ws3.cell(rr, 4, int(round(it.bloom)))
                ws3.cell(rr, 5, round(it.viscosity, 2))
                ws3.cell(rr, 6, " · ".join(filter(None, [it.storage_unit_id, it.order_remark])))

        sum_row = 10 + min_item_rows
        ws3.row_dimensions[sum_row].height = 22
        ws3.cell(sum_row, 1, "合计 / 加权")
        ws3.cell(sum_row, 2, sol_main.total_kg)
        ws3.cell(sum_row, 3, sol_main.total_pieces)
        ws3.cell(sum_row, 4, int(round(sol_main.effective_bloom)))
        ws3.cell(sum_row, 5, f"{sol_main.effective_visc:.2f}")

        op_row = sum_row + 1
        ws3.cell(op_row, 1, "操作要点")
        ws3.merge_cells(start_row=op_row, start_column=2, end_row=op_row, end_column=6)
        ws3.cell(op_row, 2, (
            "1、配制、混合，物料领用应依据半成品检验结果，按成品质量要求选择相适应的半成品配制混合。\n"
            "2、配制混合前设备、容器应彻底清洁消毒，防止污染或交叉污染。\n"
            "3、包装材料要现领现用防止污染。\n"
            "4、生产结束做好清场清洁工作，待下次使用。"
        ))
        ws3.row_dimensions[op_row].height = 64

        mesh_row = op_row + 1
        mesh_opts = ["8目", "20目", "30目", "40目", "50目", "60目"]
        ws3.cell(mesh_row, 1, "颗粒目数")
        ws3.merge_cells(start_row=mesh_row, start_column=2, end_row=mesh_row, end_column=6)
        ws3.cell(mesh_row, 2, "，".join([f"{'☑' if m == req.mesh_size else '□'}{m}" for m in mesh_opts]) + "，□____目")
        ws3.row_dimensions[mesh_row].height = 24

        bag_row = mesh_row + 1
        bag_opts = ["常规外袋", "白纸袋", "英文袋", "常规吨袋", "空白吨袋", "益心专用袋", "仙乐专用袋"]
        ws3.cell(bag_row, 1, "包装袋")
        ws3.merge_cells(start_row=bag_row, start_column=2, end_row=bag_row, end_column=6)
        ws3.cell(bag_row, 2, "，".join([f"{'☑' if b0 == req.bag_type else '□'}{b0}" for b0 in bag_opts]) + "，□________袋")
        ws3.row_dimensions[bag_row].height = 30

        note_row = bag_row + 1
        ws3.cell(note_row, 1, "备注：")
        ws3.merge_cells(start_row=note_row, start_column=2, end_row=note_row, end_column=6)
        ws3.cell(note_row, 2, req.order_note)
        ws3.row_dimensions[note_row].height = 24

        sign_row = note_row + 1
        ws3.merge_cells(start_row=sign_row, start_column=1, end_row=sign_row, end_column=2)
        ws3.cell(sign_row, 1, "出库核对/日期：")
        ws3.merge_cells(start_row=sign_row, start_column=3, end_row=sign_row, end_column=4)
        ws3.cell(sign_row, 3, "混拌确认/日期：")
        ws3.merge_cells(start_row=sign_row, start_column=5, end_row=sign_row, end_column=6)
        ws3.cell(sign_row, 5, "磨粉确认/日期：")
        ws3.row_dimensions[sign_row].height = 26

        for r in range(4, sign_row + 1):
            for c in range(1, 7):
                cell = ws3.cell(r, c)
                cell.border = BOX_BORDER
                if r not in (8, 9):
                    cell.font = FONT_PRINT_B if c in (1, 3, 5) and r <= 7 else FONT_PRINT
                cell.alignment = Alignment(
                    horizontal="center" if r in (8, 9) else "left",
                    vertical="center",
                    wrap_text=True,
                )
        for ci, w_val in {1: 18, 2: 16, 3: 13, 4: 15, 5: 15, 6: 26}.items():
            ws3.column_dimensions[get_column_letter(ci)].width = w_val
    else:
        # 阻断正式生产指令单生成！输出清晰的诊断/待复核拦截页
        ws3 = wb.create_sheet("3_诊断预览_禁止签发")
        ws3.merge_cells("A1:F1")
        ws3["A1"] = "🚫 诊断/待人工核准预览单 — 严禁作为正式车间生产指令单签发领料"
        ws3["A1"].fill = FILL_DARK_RED
        ws3["A1"].font = Font(name="Microsoft YaHei", size=12, bold=True, color="FFFFFF")
        ws3["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws3.row_dimensions[1].height = 30

        ws3.append(["订单批号", req.batch_no, "规格", req.spec, "流程状态", report.pipeline_status])
        ws3.append([])
        ws3.append(["一、阻断自动签发《生产指令单 (NO:RSOP-MD-014A2)》的原因清单："])
        ws3.cell(ws3.max_row, 1).font = FONT_B

        all_blocks = [*report.blocking_errors, *report.conflict_summary]
        if sol_main:
            all_blocks.extend(sol_main.issuance_block_reasons)
        for idx_b, b_msg in enumerate(dict.fromkeys(all_blocks), start=1):
            ws3.append([f"{idx_b}. {b_msg}"])
            ws3.cell(ws3.max_row, 1).fill = FILL_RED
            ws3.cell(ws3.max_row, 1).font = FONT_REG

        if report.relax_suggestions:
            ws3.append([])
            ws3.append(["二、词典序分层放宽建议参数对照表（须经质量负责人确认修改参数重算达标后，方可生成正式指令单）"])
            ws3.cell(ws3.max_row, 1).font = FONT_B
            ws3.append(["约束层级", "参数名称", "原设定值", "建议调整值", "候选违约幅度", "层聚合状态与真实Gap"])
            hr = ws3.max_row
            for ci in range(1, 7):
                ws3.cell(hr, ci).fill = FILL_HEADER_BLUE
                ws3.cell(hr, ci).font = FONT_WHITE_B
                ws3.cell(hr, ci).border = BOX_BORDER
            for ch in report.relax_suggestions[0].param_changes:
                ws3.append([
                    ch.layer, ch.cn_label, f"{ch.old_value}{ch.unit}", f"{ch.suggested_value}{ch.unit}",
                    f"{ch.violation_amount:.2f}{ch.unit}", f"{ch.layer_status} (Gap {ch.layer_mip_gap_pct:.3f}%)"
                ])
                rr = ws3.max_row
                for ci in range(1, 7):
                    ws3.cell(rr, ci).border = BOX_BORDER

        _auto_fit_columns(ws3)

    # ------------------------------------------------------------------------
    # Sheet 4: 库存预扣与溯源（仅在可正式签发时标记“可预扣”，否则标记“模拟测算不扣库”）
    # ------------------------------------------------------------------------
    ws4 = wb.create_sheet("4_库存预扣与溯源")
    can_deduct = bool(sol_main and report.is_strictly_feasible and sol_main.can_issue_order)
    ws4.append([
        "半成品批号", "皮种", "原结余数量(kg)", "原吨袋结构(分别数量)",
        "测算领用(kg)", "拆包方式", "模拟后结余(kg)", "模拟后剩余子袋",
        "台账状态", "回写拌粉批号", "库位编码"
    ])
    for ci in range(1, 11):
        c = ws4.cell(1, ci)
        c.fill = FILL_HEADER_BLUE
        c.font = FONT_WHITE_B
        c.border = BOX_BORDER

    used_map = {(it.batch_id, it.storage_unit_id): it for it in (sol_main.items if sol_main else [])}
    for b in pool:
        it = used_map.get((b.batch_id, b.storage_unit_id))
        if it:
            rem_bags_str = "+".join(str(x) for x in it.remaining_bags_after) if it.remaining_bags_after else "0 (已清批)"
            ledger_st = "待签发核销" if can_deduct else "诊断/待复核模拟(禁止扣库)"
            ws4.append([
                b.batch_id, b.source, b.stock_kg, b.bags_raw,
                it.used_kg, it.warehouse_guide, it.remaining_stock_kg, rem_bags_str,
                ledger_st, req.batch_no if can_deduct else "禁止回写", b.storage_unit_id
            ])
            rr = ws4.max_row
            for ci in range(1, 11):
                cell = ws4.cell(rr, ci)
                cell.font = FONT_B if ci in (1, 5, 7) else FONT_REG
                cell.fill = FILL_GREEN if can_deduct else FILL_YELLOW
                cell.border = BOX_BORDER
        else:
            ws4.append([
                b.batch_id, b.source, b.stock_kg, b.bags_raw,
                0, "未动用", b.stock_kg, b.bags_raw, "在库", "", b.storage_unit_id
            ])
            rr = ws4.max_row
            for ci in range(1, 11):
                ws4.cell(rr, ci).font = FONT_REG
                ws4.cell(rr, ci).border = BOX_BORDER

    _auto_fit_columns(ws4)

    buf = io.BytesIO()
    wb.save(buf)
    data_bytes = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data_bytes)
    return data_bytes


def export_multi_plan_excel(
    req: BlendRequest,
    pool: List[BatchItem],
    report: OptimizationReport,
    output_path: Optional[str] = None,
    max_sheets: int = 5,
) -> bytes:
    """
    导出《产物搭配方案输出》工作簿：
    - 严格遵循“1 个 Sheet = 1 套真实严格可行方案，最多 5 个 Sheet”（不补空页、不伪造重复方案）；
    - 无法输出可行方案时，仅输出 1 个诊断 Sheet，标题区分无解、超时、校验阻断和求解异常；
    - 每套可行方案页完整保留 `solution_id`、真实 `disposition_status`、真实理化指标状态（GREEN/YELLOW/RED，不将 YELLOW 改写为达标）
      与动态加权/校准公式；仅当 `can_issue_order=True` 时出具 `NO:RSOP-MD-014A2` 指令摘要，否则展示“领料组成示例（配方预览 · 未生成正式生产指令）”。
    """
    if report.effective_request.get("recipe_only"):
        req = apply_spec_defaults(report.effective_request)
    wb = openpyxl.Workbook()
    feasible_sols = (
        list(report.solutions[: max(1, min(10, int(max_sheets)))])
        if (report.is_strictly_feasible and report.solutions)
        else []
    )

    if not feasible_sols:
        ws = wb.active
        title, headline = {
            "INFEASIBLE_ELASTIC": ("无可行方案", "当前条件下无可行配方"),
            "INFEASIBLE_HARD_PHYSICAL": ("无可行方案", "当前条件下无可行配方"),
            "TIMEOUT_UNKNOWN": ("限时未找到", "本次限时未找到配方（可行性未知）"),
            "HARD_BLOCKED": ("校验未通过", "订单参数或库存校验未通过"),
            "INVALID_INPUT": ("校验未通过", "订单参数或库存校验未通过"),
            "SOLVER_ERROR": ("求解未完成", "求解未完成，请检查系统状态后重试"),
        }.get(report.pipeline_status, ("无方案输出", "本次未返回配方"))
        ws.title = f"约束诊断_{title}"
        ws.append([f"福宁浦明胶混配诊断说明 — {headline}"])
        ws.merge_cells("A1:G1")
        ws["A1"].font = Font(name="Microsoft YaHei", size=14, bold=True, color="FFFFFF")
        ws["A1"].fill = FILL_DARK_RED
        ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
        ws.row_dimensions[1].height = 28

        ws.append([
            f"批号：{req.batch_no} ({req.spec}) ｜ 请求ID：{report.request_id} ｜ 快照：{report.inventory_snapshot_hash} ｜ "
            f"状态：{report.pipeline_status} ({report.reason_code}) ｜ 耗时：{report.total_elapsed_ms:.0f} ms"
        ])
        ws.merge_cells("A2:G2")
        ws["A2"].fill = FILL_YELLOW
        ws["A2"].font = FONT_B
        ws.append([])
        ws.append(["诊断原因与参数调整建议"])
        ws.cell(ws.max_row, 1).font = FONT_B
        for msg in dict.fromkeys([*report.blocking_errors, *report.conflict_summary]):
            ws.append([msg])
            ws.cell(ws.max_row, 1).fill = FILL_RED
        for sg in report.relax_suggestions:
            ws.append([f"【调整建议】{sg.title}：{sg.reason}"])
            ws.cell(ws.max_row, 1).font = FONT_B
            if sg.param_changes:
                ws.append(["约束层级", "参数项", "原设定值", "建议调整值", "诊断违约量", "层状态"])
                hr = ws.max_row
                for ci in range(1, 7):
                    c = ws.cell(hr, ci)
                    c.fill = FILL_SUB_BLUE
                    c.font = FONT_B
                    c.border = BOX_BORDER
                for ch in sg.param_changes:
                    ws.append([
                        ch.layer, ch.cn_label, f"{ch.old_value}{ch.unit}",
                        f"{ch.suggested_value}{ch.unit}", f"{ch.violation_amount:.2f}{ch.unit}",
                        f"{ch.layer_status} (Gap {ch.layer_mip_gap_pct:.2f}%)",
                    ])
                    rr = ws.max_row
                    for ci in range(1, 7):
                        ws.cell(rr, ci).border = BOX_BORDER
        _auto_fit_columns(ws, min_w=12, max_w=48)
    elif req.recipe_only:
        from .recipe_output import ingredient_rows, quality_rows_for_sheet
        for i, sol in enumerate(feasible_sols, 1):
            ws = wb.active if i == 1 else wb.create_sheet()
            ws.title = f"方案{i}"
            ws.append([f"方案 {i} · {sol.strategy_name}", sol.solution_id])
            ws.append(["目标投料 (kg)", req.target_weight_kg, "实际投料 (kg)", sol.total_kg,
                       "单批最低投料 (kg)", req.min_use_kg])
            ws.append([])
            rows = ingredient_rows(req, sol)
            ws.append(list(rows[0]))
            heading = ws.max_row
            for row in rows:
                ws.append(list(row.values()))
            last = ws.max_row
            ws.freeze_panes = "D5"
            ws.append([])
            if sol.qa_checks:
                summary = quality_rows_for_sheet(req, sol)
                columns = list(dict.fromkeys(key for row in summary for key in row))
                ws.append([*columns, "按明细复算"])
                for j, (check, record) in enumerate(zip(sol.qa_checks, summary), 6):
                    col = get_column_letter(j)
                    span = f"{col}{heading+1}:{col}{last}"
                    weights = f"D{heading+1}:D{last}"
                    formula = (f"=MAX({span})-MIN({span})" if check.metric_key == "bloom_spread"
                               else f"=SUMPRODUCT({weights},{span})/SUM({weights})")
                    ws.append([*(record.get(k) for k in columns), formula])
            if "customer_priority" in (req.preferred_strategies or [req.preferred_strategy]):
                if "material_cost" in sol.ranking_objectives:
                    ws.append(["预计原料总成本（元）", sol.ranking_objectives["material_cost"]])
                else:
                    ws.append(["原料成本", "可用库存单价未齐，跳过比较"])
            for cell in ws[heading]:
                cell.fill = FILL_HEADER_BLUE
                cell.font = FONT_WHITE_B
            _auto_fit_columns(ws, min_w=12, max_w=48)
    else:
        for idx_s, sol in enumerate(feasible_sols):
            short_strategy = sol.strategy_name.split("·")[-1].strip()
            short_strategy = short_strategy.split("（")[0].strip()[:12]
            sheet_title = f"方案{idx_s + 1}_{short_strategy}"[:31]
            ws = wb.active if idx_s == 0 else wb.create_sheet(sheet_title)
            ws.title = sheet_title

            mode_tag = "可签发方案" if sol.can_issue_order else "配方预览（未生成生产指令）"
            use_cal = bool(req.use_calibration)
            total_cols = 15 if use_cal else 13
            last_col_letter = get_column_letter(total_cols)

            # 1. 顶部标题横幅
            ws.append([f"福宁浦明胶混配产物搭配表 — 排序第 {idx_s + 1} 位【{sol.strategy_name}】｜ {mode_tag}"])
            ws.merge_cells(f"A1:{last_col_letter}1")
            ws["A1"].font = Font(name="Microsoft YaHei", size=13, bold=True, color="FFFFFF")
            ws["A1"].fill = FILL_HEADER_BLUE
            ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[1].height = 28

            # 2. 订单、方案唯一 ID、状态与核心 KPI 汇总行
            ws.append([
                "方案ID", sol.solution_id,
                "产品规格", f"{req.spec} ({req.batch_no})",
                "目标/实投(kg)", f"{req.target_weight_kg:,} / {sol.total_kg:,}",
                "生效冻力(g)", round(sol.effective_bloom, 2),
                "生效粘度", round(sol.effective_visc, 3),
                "批数/拆袋", f"{sol.batch_count}批 / {sol.split_bag_count}袋",
                mode_tag,
            ])
            ws.row_dimensions[2].height = 24
            for ci in range(1, 14):
                c = ws.cell(2, ci)
                c.border = BOX_BORDER
                c.alignment = Alignment(horizontal="center", vertical="center")
                if ci in (1, 3, 5, 7, 9, 11):
                    c.fill = FILL_SUB_BLUE
                    c.font = FONT_B
                elif ci == 13:
                    c.fill = FILL_GREEN if sol.can_issue_order else FILL_YELLOW
                    c.font = FONT_B
                else:
                    c.fill = FILL_GREEN if ci in (6, 8, 10, 12) else FILL_GRAY
                    c.font = FONT_B

            ws.append([
                "追溯标识",
                f"请求:{report.request_id} ｜ 快照:{report.inventory_snapshot_hash} ｜ 资格:{sol.disposition_status}",
                "", "", "", "",
                "450nm透光(%)", round(sol.weighted_trans_450, 1),
                "620nm透光(%)", round(sol.weighted_trans_620, 1),
                "平均库龄(天)", round(sol.avg_age_days, 1),
                f"校准:{'开启' if use_cal else '关闭'} | {sol.solve_time_ms:.0f}ms",
            ])
            ws.merge_cells("B3:F3")
            for ci in range(1, 14):
                c = ws.cell(3, ci)
                c.border = BOX_BORDER
                c.font = FONT_B if ci in (1, 7, 9, 11) else FONT_REG
                if ci in (1, 7, 9, 11):
                    c.fill = FILL_GRAY

            ws.append([])

            # 3. 半成品原料搭配明细表（内嵌 Excel 原生加权 / 校准公式）
            ws.append(["一、半成品原料搭配与子袋领料明细（含 Excel 动态加权公式）"])
            ws.cell(ws.max_row, 1).font = Font(name="Microsoft YaHei", size=11, bold=True, color="1F4E78")

            if use_cal:
                det_headers = [
                    "序号", "半成品批号", "皮种", "领用重量(kg)", "重量占比(%)",
                    "原始冻力(g)", "冻力校准值(g)", "原始粘度", "粘度校准值",
                    "450nm(%)", "620nm(%)", "色泽", "水份(%)",
                    "领用件数", "车间整拿与拆包指引（含领后结余）"
                ]
            else:
                det_headers = [
                    "序号", "半成品批号", "皮种", "领用重量(kg)", "重量占比(%)",
                    "冻力(g)", "勃氏粘度", "450nm(%)", "620nm(%)", "色泽", "水份(%)",
                    "领用件数", "车间整拿与拆包指引（含领后结余）"
                ]
            ws.append(det_headers)
            hdr_r = ws.max_row
            ws.row_dimensions[hdr_r].height = 24
            for ci in range(1, len(det_headers) + 1):
                c = ws.cell(hdr_r, ci)
                c.fill = FILL_HEADER_BLUE
                c.font = FONT_WHITE_B
                c.alignment = Alignment(horizontal="center", vertical="center")
                c.border = BOX_BORDER

            data_start = hdr_r + 1
            for row_i, it in enumerate(sol.items, 1):
                rem_txt = f"领后结余 {it.remaining_stock_kg:,} kg"
                if it.storage_unit_id:
                    rem_txt += f" · 库位 {it.storage_unit_id}"
                kb, kv = SOURCE_CALIBRATION.get(it.source, (1.0, 1.0))
                if use_cal:
                    ws.append([
                        row_i, it.batch_id, it.source, it.used_kg, None,
                        it.bloom, it.bloom * kb,
                        it.viscosity, it.viscosity * kv,
                        it.trans_450, it.trans_620, it.color, it.moisture,
                        it.pieces_count, f"{it.warehouse_guide}（{rem_txt}）",
                    ])
                else:
                    ws.append([
                        row_i, it.batch_id, it.source, it.used_kg, None,
                        it.bloom, it.viscosity, it.trans_450, it.trans_620, it.color, it.moisture,
                        it.pieces_count, f"{it.warehouse_guide}（{rem_txt}）",
                    ])
                rr = ws.max_row
                ws.row_dimensions[rr].height = 22
                for ci in range(1, total_cols + 1):
                    c = ws.cell(rr, ci)
                    c.font = FONT_B if ci in (2, 4) else FONT_REG
                    c.border = BOX_BORDER
                    if row_i % 2 == 0:
                        c.fill = FILL_GRAY
                    if ci != total_cols:
                        c.alignment = Alignment(horizontal="center", vertical="center")

            data_end = ws.max_row
            tot_r = data_end + 1

            for rr in range(data_start, data_end + 1):
                cell_pct = ws.cell(rr, 5)
                cell_pct.value = f"=D{rr}/$D${tot_r}"
                cell_pct.number_format = "0.0%"

            if use_cal:
                ws.append([
                    "合计", f"共 {sol.batch_count} 批", "-",
                    f"=SUM(D{data_start}:D{data_end})",
                    f"=SUM(E{data_start}:E{data_end})",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},F{data_start}:F{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},G{data_start}:G{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},H{data_start}:H{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},I{data_start}:I{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},J{data_start}:J{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},K{data_start}:K{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},L{data_start}:L{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},M{data_start}:M{data_end})/D{tot_r}",
                    f"=SUM(N{data_start}:N{data_end})",
                    f"共拆零 {sol.split_bag_count} 袋 ｜ 校准生效冻力 {sol.effective_bloom:.2f}g / 粘度 {sol.effective_visc:.3f}",
                ])
                ws.cell(tot_r, 5).number_format = "0.0%"
                ws.cell(tot_r, 6).number_format = "0.00"
                ws.cell(tot_r, 7).number_format = "0.00"
                ws.cell(tot_r, 8).number_format = "0.000"
                ws.cell(tot_r, 9).number_format = "0.000"
            else:
                ws.append([
                    "合计", f"共 {sol.batch_count} 批", "-",
                    f"=SUM(D{data_start}:D{data_end})",
                    f"=SUM(E{data_start}:E{data_end})",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},F{data_start}:F{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},G{data_start}:G{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},H{data_start}:H{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},I{data_start}:I{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},J{data_start}:J{data_end})/D{tot_r}",
                    f"=SUMPRODUCT(D{data_start}:D{data_end},K{data_start}:K{data_end})/D{tot_r}",
                    f"=SUM(L{data_start}:L{data_end})",
                    f"共拆零 {sol.split_bag_count} 袋 ｜ 冻力极差 {sol.bloom_spread:.0f}g",
                ])
                ws.cell(tot_r, 5).number_format = "0.0%"
                ws.cell(tot_r, 6).number_format = "0.00"
                ws.cell(tot_r, 7).number_format = "0.000"
                ws.cell(tot_r, 8).number_format = "0.0"
                ws.cell(tot_r, 9).number_format = "0.0"
                ws.cell(tot_r, 10).number_format = "0.00"
                ws.cell(tot_r, 11).number_format = "0.00"

            ws.row_dimensions[tot_r].height = 25
            for ci in range(1, total_cols + 1):
                c = ws.cell(tot_r, ci)
                c.font = FONT_B
                c.fill = FILL_GREEN
                c.border = BOX_BORDER
                c.alignment = Alignment(horizontal="center", vertical="center")

            ws.append([])

            # 4. 全项理化指标达标对照块（严格保留真实 GREEN/YELLOW/RED 状态与原说明）
            ws.append(["二、成品理化与质量指标核验（保留真实检验状态）"])
            ws.cell(ws.max_row, 1).font = Font(name="Microsoft YaHei", size=11, bold=True, color="1F4E78")
            qa_hdr = ["指标名称", "方案预测值", "单位", "订单工艺标准", "真实核验状态", "裕度/质检说明"]
            ws.append(qa_hdr)
            qhr = ws.max_row
            for ci in range(1, 7):
                c = ws.cell(qhr, ci)
                c.fill = FILL_SUB_BLUE
                c.font = FONT_B
                c.border = BOX_BORDER
                c.alignment = Alignment(horizontal="center")

            for qc in sol.qa_checks:
                if qc.status == "GREEN":
                    st_cn, st_fill = "达标", FILL_GREEN
                elif qc.status == "YELLOW":
                    st_cn, st_fill = "需核验/缺测项", FILL_YELLOW
                else:
                    st_cn, st_fill = "超限", FILL_RED
                ws.append([
                    qc.metric_name, qc.predicted_value, qc.unit,
                    qc.rule_desc, st_cn, qc.margin_desc,
                ])
                qrr = ws.max_row
                for ci in range(1, 7):
                    c = ws.cell(qrr, ci)
                    c.font = FONT_B if ci in (2, 5) else FONT_REG
                    c.border = BOX_BORDER
                    if ci == 5:
                        c.fill = st_fill
                        c.alignment = Alignment(horizontal="center")

            ws.append([])

            # 5. 严格按签发门禁区分：正式生产指令摘要 vs 领料组成示例（配方预览）
            if sol.can_issue_order:
                ws.append([f"三、标准车间生产指令单摘要 (NO:RSOP-MD-014A2 · 方案 {idx_s + 1} · {sol.solution_id})"])
            else:
                ws.append([f"三、领料组成示例（配方预览 · 未生成正式生产指令 · {sol.solution_id}）"])
            ws.cell(ws.max_row, 1).font = Font(name="Microsoft YaHei", size=11, bold=True, color="1F4E78")
            ws.append(["半成品批号", "领用数量 / Kg", "件数", "冻力 / g", "粘度 / mPa·s", "车间拆包指引", "库位 / 库存单元", "实际投料 (kg)"])
            phr = ws.max_row
            for ci in range(1, 9):
                c = ws.cell(phr, ci)
                c.fill = FILL_HEADER_BLUE if sol.can_issue_order else FILL_SUB_BLUE
                c.font = FONT_WHITE_B if sol.can_issue_order else FONT_B
                c.border = BOX_BORDER
                c.alignment = Alignment(horizontal="center")
            for it in sol.items:
                ws.append([it.batch_id, it.qty_display, it.pieces_count, int(round(it.bloom)), round(it.viscosity, 2), it.order_remark, it.storage_unit_id, it.used_kg])
                prr = ws.max_row
                for ci in range(1, 9):
                    c = ws.cell(prr, ci)
                    c.font = FONT_PRINT
                    c.border = BOX_BORDER
            ws.append([
                "合计 / 包装要求",
                f"实投 {sol.total_kg} kg",
                sol.total_pieces,
                round(sol.effective_bloom, 1),
                round(sol.effective_visc, 2),
                f"目数:{req.mesh_size} ｜ 外袋:{req.bag_type} ｜ {mode_tag}",
            ])
            pr_tot = ws.max_row
            for ci in range(1, 7):
                c = ws.cell(pr_tot, ci)
                c.font = FONT_PRINT_B
                c.fill = FILL_YELLOW
                c.border = BOX_BORDER

            if not sol.can_issue_order and sol.issuance_block_reasons:
                ws.append(["未生成正式指令说明：" + "；".join(sol.issuance_block_reasons)])
                ws.merge_cells(f"A{ws.max_row}:F{ws.max_row}")
                ws.cell(ws.max_row, 1).font = FONT_REG
                ws.cell(ws.max_row, 1).fill = FILL_YELLOW

            ws.append([])
            ws.append(["选材与排序复核", "批次数", "皮种数", "批间最大相差 (kg)", "差值上限 (kg)"])
            amounts = sol.lot_weights_kg.values()
            ws.append([sol.solution_id, sol.batch_count, len({it.source for it in sol.items}),
                       max(amounts) - min(amounts), req.max_weight_spread_kg])
            ws.append(["当前候选中的排序依据", report.ranking_policy])
            for strategy, score in sol.ranking_objectives.items():
                ws.append([strategy, score])
            _auto_fit_columns(ws, min_w=10, max_w=42)

    buf = io.BytesIO()
    wb.save(buf)
    data_bytes = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data_bytes)
    return data_bytes
