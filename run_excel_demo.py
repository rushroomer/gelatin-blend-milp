r"""
明胶混配智能推荐 — 纯 Excel / Agent JSON 命令行运行入口
用法示例：
  .\.venv\Scripts\python.exe run_excel_demo.py
  .\.venv\Scripts\python.exe run_excel_demo.py --order-workbook demo_data/case1_202611_现场实拍32批库存.xlsx --output outputs/output_2611060.xlsx --json-out outputs/report_2611060.json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.data_loader import apply_spec_defaults, load_excel_input, load_inventory_pool
from src.excel_io import export_multi_plan_excel, export_result_excel
from src.milp_engine import resolve_selected_solution, run_optimization_pipeline


def main() -> None:
    parser = argparse.ArgumentParser(description="福宁浦明胶混配 MILP 智能推荐引擎 (Excel + Agent JSON CLI)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--input",
        default=os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx"),
        help="输入半成品库存 Excel 文件路径（默认读取轻量化《演示用半成品库存表.xlsx》）",
    )
    parser.add_argument(
        "--output",
        help="指定输出路径。默认有解时输出产物搭配方案输出.xlsx，无方案时输出约束诊断报告.xlsx",
    )
    parser.add_argument("--max-solutions", type=int, default=5, help="最多输出方案数 (1~10，默认 5)")
    parser.add_argument("--audit-output", default="", help="可选：同时导出单方案 4-Sheet 详细审计报告 Excel")
    parser.add_argument("--json-out", default="", help="可选：输出结构化 Agent 响应 JSON 文件路径")
    parser.add_argument("--plan-index", type=int, default=0, help="审计单方案导出时选第几套方案 (严格校验索引边界)")
    parser.add_argument("--solution-id", default="", help="可选：按唯一 solution_id 指定导出方案")
    source.add_argument("--order-workbook", help="读取旧版审计模板（含订单参数、库存及人工基准）")
    args = parser.parse_args()

    t_io = time.time()
    print(f">>> 正在读取输入 Excel: {args.order_workbook or args.input}")
    if args.order_workbook:
        req, pool, benchmark = load_excel_input(args.order_workbook)
    else:
        req = apply_spec_defaults({"spec": "220BL"})
        pool = load_inventory_pool(args.input)
        benchmark = None
    io_load_ms = round((time.time() - t_io) * 1000.0, 1)

    report = run_optimization_pipeline(pool, req, max_solutions=max(1, min(10, args.max_solutions)))
    print(
        f">>> 求解完成 | 请求ID={report.request_id} | 快照={report.inventory_snapshot_hash} | "
        f"状态={report.pipeline_status} ({report.reason_code}) | IO耗时={io_load_ms}ms | 求解耗时={report.total_elapsed_ms}ms"
    )
    print(f"    搜索完备性: {report.search_completeness} — {report.search_completeness_desc}")

    for e in report.blocking_errors:
        print(f"    [阻断] {e}")
    if report.pipeline_status == "INFEASIBLE_ELASTIC":
        for c in report.conflict_summary:
            print(f"    [诊断] {c}")

    for idx, sol in enumerate(report.solutions):
        print(
            f"\n--- [{idx}] ID={sol.solution_id} | {sol.strategy_name} | {sol.disposition_label} ---\n"
            f"    求解={sol.solve_status} (真实Gap={sol.mip_gap_pct:.3f}%, {sol.solve_time_ms}ms) | {sol.comparison_vs_primary}\n"
            f"    总重={sol.total_kg}kg | 批数={sol.batch_count}批({sol.total_pieces}件) | 拆袋={sol.split_bag_count}袋 | "
            f"冻力={sol.effective_bloom:.2f}g ({sol.bloom_dev:+.2f}g) | 粘度={sol.effective_visc:.4f} ({sol.visc_dev:+.4f})"
        )

    has_plans = bool(report.is_strictly_feasible and report.solutions)
    output_path = args.output or os.path.join(
        ROOT_DIR, "产物搭配方案输出.xlsx" if has_plans else "约束诊断报告.xlsx",
    )
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    export_multi_plan_excel(
        req, pool, report,
        output_path=output_path,
        max_sheets=max(1, min(10, args.max_solutions)),
    )
    if has_plans:
        print(f"\n>>> 已导出产物搭配工作簿（{len(report.solutions)} 个方案 Sheet）: {output_path}")
    else:
        print(f"\n>>> 已导出诊断报告: {output_path}")

    if args.audit_output:
        os.makedirs(os.path.dirname(os.path.abspath(args.audit_output)), exist_ok=True)
        sel_id = args.solution_id.strip() or None
        sel_idx = None if sel_id else args.plan_index
        resolve_selected_solution(report, selected_idx=sel_idx, selected_solution_id=sel_id)
        export_result_excel(
            req, pool, report,
            selected_idx=sel_idx, selected_solution_id=sel_id,
            benchmark=benchmark, output_path=args.audit_output,
        )
        print(f">>> 已导出单方案 4-Sheet 详细审计报告: {args.audit_output}")

    if args.json_out:
        os.makedirs(os.path.dirname(os.path.abspath(args.json_out)), exist_ok=True)
        payload = report.to_agent_dict()
        payload["io_load_ms"] = io_load_ms
        with open(args.json_out, "w", encoding="utf-8") as jf:
            json.dump(payload, jf, ensure_ascii=False, allow_nan=False, indent=2)
        print(f">>> 已导出结构化 Agent 响应 JSON: {args.json_out}")


if __name__ == "__main__":
    main()
