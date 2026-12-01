"""
全量回归与反例验收测试套件（覆盖 QA 首轮 + 第二轮 20:20 独立验收全部条目）
"""
from __future__ import annotations

import copy
import io
import math
import os
import sys
import tempfile
from dataclasses import replace
from itertools import combinations
import highspy
import openpyxl
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.build_demo_datasets import build_all_datasets, build_lightweight_demo_workbooks
from src.data_loader import (
    SOURCE_CALIBRATION,
    BlendRequest,
    apply_spec_defaults,
    assemble_web_request,
    evaluate_micro_status,
    load_excel_input,
    load_inventory_pool,
    parse_inventory_dataframe,
    parse_sub_bags,
)
from src.demo_examples import DEMO_BATCH, DEMO_EXAMPLES, demo_order
from src.excel_io import export_multi_plan_excel, export_result_excel, write_input_excel
from src.milp_engine import _HighsBuilder, run_optimization_pipeline


def verify_physical_conservation(sol, req, strict_check: bool = True) -> None:
    assert sol.total_kg == sum(it.used_kg for it in sol.items), "总重汇总不一致"
    assert req.target_weight_kg <= sol.total_kg <= req.target_weight_kg + req.weight_overflow_kg, "总重超区间"
    for it in sol.items:
        bag_sum = sum(it.whole_bags_picked) + it.split_taken_kg
        assert it.used_kg == bag_sum, f"{it.batch_id}: 领用量 != 整袋+拆袋"
        assert it.used_kg + it.remaining_stock_kg == it.stock_kg, f"{it.batch_id}: 扣减库存不守恒"
        assert sum(it.remaining_bags_after) == it.remaining_stock_kg, f"{it.batch_id}: 剩余子袋和 != 结余"
        if it.split_taken_kg > 0:
            assert it.split_taken_kg >= req.min_split_kg
            assert it.split_leftover_kg >= req.min_split_kg
            assert it.split_taken_kg + it.split_leftover_kg == it.split_bag_orig_kg
        if strict_check and not req.allow_tail_full_clear:
            assert it.used_kg >= req.min_use_kg

    if strict_check:
        assert req.bloom_min - 1e-3 <= sol.effective_bloom <= req.bloom_max + 1e-3
        assert req.visc_min - 1e-4 <= sol.effective_visc <= req.visc_max + 1e-4
        assert sol.bloom_spread <= req.bloom_spread_max + 1e-3
        assert sol.batch_count <= req.max_batches
        assert sol.split_bag_count <= req.max_split_bags


def test_qa01_redlines_and_issuance(pool1, req1) -> None:
    print("\n--- [QA-01 首轮+二轮] 测试微生物可解析性、法定红线防突破、锁批反例与签发门禁 ---")
    # 首轮 + 二轮新增反例：'待检' / 自由文本 / 超高检出限绝不能返回 PASS！
    assert evaluate_micro_status(None, None, None, None) == "UNMEASURED"
    assert evaluate_micro_status("待检", "待检", "未检出", "未检出") == "UNMEASURED", "'待检' 严禁判 PASS"
    assert evaluate_micro_status("未检", "<10", "未检出", "未检出") == "UNMEASURED"
    assert evaluate_micro_status("abc", "<10", "未检出", "未检出") == "UNMEASURED"
    assert evaluate_micro_status("<10", "<500", "未检出", "未检出") == "UNMEASURED", "检出限 <500 高于霉菌限值 100 不可判 PASS"
    assert evaluate_micro_status("<10", "500", "未检出", "未检出") == "FAIL"
    assert evaluate_micro_status("1500", "<10", "未检出", "未检出") == "FAIL"
    assert evaluate_micro_status("<10", "<10", "检出", "未检出") == "FAIL"
    assert evaluate_micro_status("<10", "<10", "未检出", "△") == "WARN_PENDING"
    assert evaluate_micro_status("<10", "<10", "未检出", "未检出") == "PASS"
    assert evaluate_micro_status("20", "<10 酵母20", "未检出", "未检出") == "PASS"

    # 二轮新增反例：其余检验完整的 300kg 批次，将 chromium_max 改为 5，铬为 3 的批次严禁通过或签发！
    df_cr3 = pd.DataFrame([
        (300, "CR3_BATCH", "酸法牛皮", "300", "2026-11-08", 300, 3.5, 236, 2.80, 2.0, 11.0, 5.8, 40, 5.8, 0, 3, 3.0, 90, 98, "<10", "<10", "未检出", "未检出", "3黑2纤")
    ], columns=[
        "结余数量", "批号", "皮种", "分别数量", "检验日期", "重量kg", "色泽", "冻力Bloom g", "勃氏粘度 mPa.s",
        "粘度下降 %", "水份 %", "PH", "电导率", "等电点", "过氧化物", "二氧化硫", "铬", "透光率450nm", "透光率620nm",
        "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "杂质"
    ])
    pool_cr3 = parse_inventory_dataframe(df_cr3)
    req_cr5 = copy.deepcopy(req1)
    req_cr5.target_weight_kg = 300
    req_cr5.min_use_kg = 100
    req_cr5.chromium_max = 5.0
    rep_cr5 = run_optimization_pipeline(pool_cr3, req_cr5)
    assert rep_cr5.pipeline_status == "INVALID_INPUT" and not rep_cr5.is_strictly_feasible, "突破法定铬红线 2.0 必须拦截！"
    # 即便订单设合法上限 2.0，铬=3.0 的批次也必须被 L0 拦截
    req_cr2 = copy.deepcopy(req_cr5)
    req_cr2.chromium_max = 2.0
    rep_cr2 = run_optimization_pipeline(pool_cr3, req_cr2)
    assert rep_cr2.pipeline_status == "HARD_BLOCKED" and rep_cr2.filtered_reasons["单批铬超标"] == 1

    # 锁批反例回归
    p_bad = copy.deepcopy(pool1)
    p_bad[0].micro_status = "FAIL"
    r_lock_fail = copy.deepcopy(req1)
    r_lock_fail.locked_batches = [p_bad[0].batch_id]
    assert run_optimization_pipeline(p_bad, r_lock_fail).pipeline_status == "HARD_BLOCKED"

    r_lock_miss = copy.deepcopy(req1)
    r_lock_miss.locked_batches = ["BATCH_NOT_FOUND_999"]
    assert run_optimization_pipeline(pool1, r_lock_miss).pipeline_status == "HARD_BLOCKED"

    r_conflict = copy.deepcopy(req1)
    r_conflict.locked_batches = ["26086320B6"]
    r_conflict.excluded_batches = ["26086320B6"]
    assert run_optimization_pipeline(pool1, r_conflict).pipeline_status == "HARD_BLOCKED"

    p_cr = copy.deepcopy(pool1)
    p_cr[0].chromium = 2.0
    p_cr[1].chromium = 2.2
    r_cr = copy.deepcopy(req1)
    r_cr.locked_batches = [p_cr[1].batch_id]
    rep_cr_lock = run_optimization_pipeline(p_cr, r_cr)
    assert rep_cr_lock.pipeline_status == "HARD_BLOCKED" and any("单批铬超标" in e for e in rep_cr_lock.blocking_errors)

    # 全项完整实测批次可正式签发验证
    p_full = copy.deepcopy(pool1)
    for b in p_full:
        b.chromium = 0.25 if b.chromium is None else b.chromium
        b.so2 = 3.0 if b.so2 is None else b.so2
        b.peroxide = 0.0 if b.peroxide is None else b.peroxide
        b.missing_safety_fields = []
        b.imputed_fields = []
        if b.micro_status != "PASS":
            b.micro_status = "PASS"
            b.salmonella_str = "未检出"
    rep_full = run_optimization_pipeline(p_full, req1)
    assert rep_full.is_strictly_feasible and rep_full.solutions[0].can_issue_order is True
    wb_full = openpyxl.load_workbook(io.BytesIO(export_result_excel(req1, p_full, rep_full, 0)), data_only=False)
    assert "3_生产指令打印单" in wb_full.sheetnames
    print("  [PASS] QA-01 微生物严判、法定红线防放宽、锁批反例与签发门禁全部通过！")


def test_qa02_solver_states_gap_and_nan(pool1, req1) -> None:
    print("\n--- [QA-02 首轮+二轮] 测试底层真实 MIP Gap 保留、容差状态消歧与全字段 NaN 校验 ---")
    # 1. 无界模型
    mb_unb = _HighsBuilder(time_limit=1.0)
    v0 = mb_unb.add_var(0.0, highspy.kHighsInf, cost=-1.0, vtype="C")
    mb_unb.add_constr({v0: 1.0}, lb=1.0)
    assert mb_unb.solve().status == "UNBOUNDED_ERROR"

    # 2. 二轮新增：小型整数问题在较大容差下 kOptimal 停机但真实 mip_gap > 0 时，绝不把 mip_gap 抹成 0！
    mb_tol = _HighsBuilder(time_limit=2.0, mip_rel_gap=0.25, mip_abs_gap=5.0)
    z_vars = [mb_tol.add_var(0.0, 1.0, cost=float(10 + idx), vtype="B") for idx in range(12)]
    # 背包要求选至少 3.2 个 -> 整数至少选 4 个 (最优=10+11+12+13=46，LP松弛=10+11+12+0.2*13=35.6，Gap>0)
    mb_tol.add_constr({z_vars[idx]: 1.0 for idx in range(12)}, lb=3.2)
    out_tol = mb_tol.solve()
    assert out_tol.status in ("OPTIMAL_EXACT", "OPTIMAL_TOLERANCE")
    if out_tol.primal_bound > out_tol.dual_bound + 1e-5:
        assert out_tol.status == "OPTIMAL_TOLERANCE" and out_tol.mip_gap > 0.0, (
            f"真实间隙非零时严禁报 Gap=0: status={out_tol.status}, gap={out_tol.mip_gap}"
        )

    # 3. 二轮新增：包含 batch_moisture_max、batch_trans_450_min、mix_hours 在内的全数值字段 NaN/Inf 校验
    for nan_field in [
        "batch_moisture_max", "batch_trans_450_min", "mix_hours",
        "bloom_target", "visc_max", "target_weight_kg", "min_split_kg"
    ]:
        req_nan = apply_spec_defaults({"spec": "220BL", nan_field: float("nan")})
        rep_nan = run_optimization_pipeline(pool1, req_nan)
        assert rep_nan.pipeline_status == "INVALID_INPUT", f"{nan_field}=NaN 未被拦截: {rep_nan.pipeline_status}"

    # 4. 单批唯一可行解去重
    df_single = pd.DataFrame([
        (10000, "26099910A1", "酸法牛皮", "5000+5000", "2026-11-08", 10000, 3.5, 236, 2.80, 2.0, 11.0, 5.8, 40, 5.8, 0, 3, 0.2, 90, 98, "<10", "<10", "未检出", "未检出", "3黑2纤")
    ], columns=[
        "结余数量", "批号", "皮种", "分别数量", "检验日期", "重量kg", "色泽", "冻力Bloom g", "勃氏粘度 mPa.s",
        "粘度下降 %", "水份 %", "PH", "电导率", "等电点", "过氧化物", "二氧化硫", "铬", "透光率450nm", "透光率620nm",
        "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "杂质"
    ])
    rep_single = run_optimization_pipeline(parse_inventory_dataframe(df_single), req1)
    assert rep_single.is_strictly_feasible and len(rep_single.solutions) == 1
    print("  [PASS] QA-02 真实 MIP Gap 保留、OPTIMAL_TOLERANCE 消歧与全字段 NaN 拦截全部通过！")


def test_qa03_faithful_ledger_and_min_use(pool1, req1) -> None:
    print("\n--- [QA-03 首轮+二轮] 测试《牛皮》表忠实结余读取、子袋真值与严格起配量 ---")
    bags_res, mismatch, _ = parse_sub_bags("800+700", 1200, allow_reconstruct=False)
    assert mismatch is True and 500 not in bags_res

    # 二轮新增：构造含 `牛皮` 表名的真实工作簿（含已领完结余=0 行与在库结余=1500 行），验证普通入口忠实读结余！
    tmp_xlsx = os.path.join(ROOT_DIR, "outputs", "_tmp_cow_ledger_test.xlsx")
    try:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "牛皮"
        ws.append(["汇总行占位"] * 25)
        ws.append([
            "结余数量", "批  号", "皮种", "分别数量", "检验日期", "重量kg", "",
            "色泽", "冻力Bloom g", "", "勃氏粘度 mPa.s", "", "粘度下降 %", "", "水份 %",
            "PH", "电导率", "等电点", "过氧化物", "二氧化硫", "灰分", "铬", "透光率", "透光率620",
            "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "杂菌", "高温", "孢子", "杂质", "备注"
        ])
        # 已用完历史行：结余=0，原重=2500 -> 普通导入绝不能复活为 2500！
        ws.append([0, "USED_OUT_01", "酸法牛皮", "1250+1250", "2026-11-01", 2500, None, 4.0, 240, 0, 2.85, 0, 2.0, None, 11.0, 5.8, 40, 5.8, 0, 3, 0.8, 0.2, 88, 97, "<10", "<10", "未检出", "未检出", "", 0, "<10", "3黑3纤", ""])
        # 真实在库行：结余=1500（原3袋 750+750+700 中已领走 700，剩 750+750=1500）
        ws.append([1500, "ACTIVE_02", "酸法牛皮", "750+750+700", "2026-11-05", 2200, None, 4.0, 240, 0, 2.85, 0, 2.0, None, 11.0, 5.8, 40, 5.8, 0, 3, 0.8, 0.2, 88, 97, "<10", "<10", "未检出", "未检出", "", 0, "<10", "3黑3纤", ""])
        wb.save(tmp_xlsx)

        _, loaded_pool, _ = load_excel_input(tmp_xlsx)
        assert len(loaded_pool) == 1 and loaded_pool[0].batch_id == "ACTIVE_02" and loaded_pool[0].stock_kg == 1500
        assert loaded_pool[0].is_reconstructed_demo is False
    finally:
        if os.path.exists(tmp_xlsx):
            os.remove(tmp_xlsx)
    print("  [PASS] QA-03 原厂《牛皮》表忠实结余读取（零结余不复活、不截断）验证通过！")


def test_qa05_missing_lock_web_cli_parity(pool1, req1) -> None:
    print("\n--- [QA-05 二轮] 测试文件上传 MISSING_QA_LOCK 在 CLI 与 Web 的阻断一致性及未知规格校验 ---")
    tmp_lock_xlsx = os.path.join(ROOT_DIR, "outputs", "_tmp_missing_lock_test.xlsx")
    try:
        r_with_missing_lock = copy.deepcopy(req1)
        r_with_missing_lock.locked_batches = ["MISSING_QA_LOCK"]
        write_input_excel(tmp_lock_xlsx, r_with_missing_lock, pool1)

        # 1. CLI 路径
        cli_req, cli_pool, _ = load_excel_input(tmp_lock_xlsx)
        cli_rep = run_optimization_pipeline(cli_pool, cli_req)
        assert cli_rep.pipeline_status == "HARD_BLOCKED" and "MISSING_QA_LOCK" in cli_req.locked_batches

        # 2. Web 上传路径模拟（对应 app.py 的 lock_options 保留逻辑 + assemble_web_request）
        all_ids = [b.batch_id for b in cli_pool]
        raw_cfg_locks = [str(x) for x in cli_req.to_dict().get("locked_batches", []) if str(x).strip()]
        lock_options = sorted(set(all_ids) | set(raw_cfg_locks))
        ui_selected_locks = [x for x in raw_cfg_locks if x in lock_options]  # Streamlit multiselect 保留全部项
        web_req = assemble_web_request(cli_req.to_dict(), {"locked_batches": ui_selected_locks})
        web_rep = run_optimization_pipeline(cli_pool, web_req)
        assert web_rep.pipeline_status == "HARD_BLOCKED" and "MISSING_QA_LOCK" in web_req.locked_batches
        assert cli_req.to_dict() == web_req.to_dict(), "CLI 与 Web 上传生效参数必须 100% 一致"
    finally:
        if os.path.exists(tmp_lock_xlsx):
            os.remove(tmp_lock_xlsx)

    # 3. 未知规格缺失核心区间必须拦截（不冒用 220BL 默认值）
    unk_req = apply_spec_defaults({"spec": "UNKNOWN_SPEC_999"})
    unk_rep = run_optimization_pipeline(pool1, unk_req)
    assert unk_rep.pipeline_status == "INVALID_INPUT" and any("未知产品规格" in e for e in unk_rep.blocking_errors)
    print("  [PASS] QA-05 MISSING_QA_LOCK 在 CLI/Web 双端一致阻断及未知规格防冒用测试通过！")


def test_agent_production_readiness(pool1, req1) -> None:
    print("\n--- [Agent 生产验收] 测试物理死区零诊断、重复库存、越界索引、错拼白名单、偏好排序与 300kg/250-251kg 反例 ---")
    cols = [
        "结余数量", "批号", "皮种", "分别数量", "检验日期", "重量kg", "色泽", "冻力Bloom g", "勃氏粘度 mPa.s",
        "粘度下降 %", "水份 %", "PH", "电导率", "等电点", "过氧化物", "二氧化硫", "铬", "透光率450nm", "透光率620nm",
        "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "杂质"
    ]
    one_row = (300, "BAG_300", "酸法牛皮", "300", "2026-11-08", 300, 3.5, 236, 2.80, 2.0, 11.0, 5.8, 40, 5.8, 0, 3, 0.2, 90, 98, "<10", "<10", "未检出", "未检出", "3黑2纤")

    # 1. P0 反例：1 袋 300kg，要求精确 290kg，min_split_kg=20 -> 必须报 INFEASIBLE_HARD_PHYSICAL 且诊断说明非空！
    p_300 = parse_inventory_dataframe(pd.DataFrame([one_row], columns=cols))
    r_290 = copy.deepcopy(req1)
    r_290.target_weight_kg = 290
    r_290.weight_overflow_kg = 0
    r_290.min_use_kg = 100
    r_290.min_split_kg = 20
    rep_290 = run_optimization_pipeline(p_300, r_290)
    assert rep_290.pipeline_status == "INFEASIBLE_HARD_PHYSICAL"
    assert len(rep_290.conflict_summary) >= 2 and rep_290.next_action_guide != ""
    # 零候选导出审计 Excel 不报错
    wb_290 = openpyxl.load_workbook(io.BytesIO(export_result_excel(r_290, p_300, rep_290, selected_idx=0)), data_only=False)
    assert "3_诊断预览_禁止签发" in wb_290.sheetnames

    # 2. 生产阻塞反例：同一 300kg 记录重复两次 -> 必须报 DUPLICATE_INVENTORY_BATCH_ID 阻断 600kg 方案！
    p_dup = parse_inventory_dataframe(pd.DataFrame([one_row, one_row], columns=cols))
    r_600 = copy.deepcopy(req1)
    r_600.target_weight_kg = 600
    r_600.min_use_kg = 100
    rep_dup = run_optimization_pipeline(p_dup, r_600)
    assert rep_dup.pipeline_status == "HARD_BLOCKED" and rep_dup.reason_code == "DUPLICATE_INVENTORY_BATCH_ID"
    assert len(rep_dup.solutions) == 0

    # 3. 生产阻塞反例：越界索引 99、负索引 -1、错误 solution_id、过期库存快照哈希必须全部拒绝！
    rep_ok = run_optimization_pipeline(pool1, req1)
    assert len(rep_ok.solutions) >= 2
    for bad_idx in (99, -1, len(rep_ok.solutions)):
        try:
            export_result_excel(req1, pool1, rep_ok, selected_idx=bad_idx)
            raise AssertionError(f"越界索引 {bad_idx} 未被拒绝！")
        except ValueError:
            pass
    try:
        export_result_excel(req1, pool1, rep_ok, selected_solution_id="INVALID_SOL_ID")
        raise AssertionError("错误 solution_id 未被拒绝！")
    except ValueError:
        pass
    try:
        export_result_excel(req1, pool1, rep_ok, selected_idx=0, expected_snapshot_hash="STALE_HASH_000")
        raise AssertionError("过期快照哈希未被拒绝！")
    except ValueError:
        pass
    # 合法 solution_id 正常导出
    valid_sid = rep_ok.solutions[1].solution_id
    export_result_excel(req1, pool1, rep_ok, selected_idx=None, selected_solution_id=valid_sid, expected_snapshot_hash=rep_ok.inventory_snapshot_hash)

    # 4. 错拼请求字段白名单拦截：`max_spilt_bags=0` 绝不能静默忽略！
    req_typo = apply_spec_defaults({"spec": "220BL", "max_spilt_bags": 0})
    rep_typo = run_optimization_pipeline(pool1, req_typo)
    assert rep_typo.pipeline_status == "INVALID_INPUT" and any("max_spilt_bags" in e and "max_split_bags" in e for e in rep_typo.blocking_errors)

    # 5. 用户偏好排序 ("尽量别拆袋" -> preferred_strategy='min_split' 首位零拆袋；"禁止拆袋" -> max_split_bags=0 全部零拆袋)
    r_pref = copy.deepcopy(req1)
    r_pref.preferred_strategy = "min_split"
    rep_pref = run_optimization_pipeline(pool1, r_pref)
    assert rep_pref.solutions[0].split_bag_count == 0, "偏好尽量不拆袋时首位方案应为 0 拆袋！"

    r_forbid = copy.deepcopy(req1)
    r_forbid.max_split_bags = 0
    rep_forbid = run_optimization_pipeline(pool1, r_forbid)
    assert all(s.split_bag_count == 0 for s in rep_forbid.solutions), "禁止拆袋时全部候选必须为 0 拆袋！"

    # 6. 补充反例：1 袋 300kg，要求 250–251kg -> 拆 250kg 与 251kg 皆可行，绝不能声称全局唯一解！
    r_250 = copy.deepcopy(req1)
    r_250.target_weight_kg = 250
    r_250.weight_overflow_kg = 1
    r_250.min_use_kg = 100
    r_250.min_split_kg = 20
    rep_250 = run_optimization_pipeline(p_300, r_250)
    assert rep_250.is_strictly_feasible and len(rep_250.solutions) == 1
    assert rep_250.search_completeness != "PROVEN_UNIQUE" and "不代表全局可行域仅此解" in rep_250.search_completeness_desc
    print("  [PASS] Agent 生产验收全部 6 组反例（物理死区、重复库存、越界索引、错拼字段、偏好排序、250-251kg非唯一表述）通过！")


def test_demo_multiplan_excel_and_gating() -> None:
    print("\n--- [Demo 轻量库存与 5-Sheet 多方案导出验收] 测试源质检保真、签发门禁、诊断隔离与校准公式 ---")
    demo_in = os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx")
    if not os.path.exists(demo_in):
        build_lightweight_demo_workbooks()
    assert os.path.getsize(demo_in) < 100 * 1024, "默认演示库存表必须轻量化 (<100KB)"

    req_d, pool_d, _ = load_excel_input(demo_in)
    by_id = {b.batch_id: b for b in pool_d}
    # 1. 忠实保留真实批号源检验记录（绝不篡改真实批号的铬缺测与 △）
    assert by_id["26086320B6"].chromium is None and by_id["26086320B6"].is_reconstructed_demo is False
    assert by_id["26086530A3"].micro_status == "WARN_PENDING" and by_id["26086530A3"].is_reconstructed_demo is False
    # 2. 合成扩展批号必须使用独立批号并显式标为演示样本
    synth_batches = [b for b in pool_d if b.batch_id.startswith("DM2611")]
    assert len(synth_batches) == 6 and all(b.is_reconstructed_demo for b in synth_batches)

    # 3. 验证 1/2/3/5 套方案精确导出对应 Sheet 数量，传 6 仍截断为 5
    rep_5 = run_optimization_pipeline(pool_d, req_d, max_solutions=5)
    assert rep_5.is_strictly_feasible and len(rep_5.solutions) == 5
    wb_cap = openpyxl.load_workbook(io.BytesIO(export_multi_plan_excel(req_d, pool_d, rep_5, max_sheets=6)), data_only=False)
    assert len(wb_cap.sheetnames) == 5

    for k_req in (1, 2, 3):
        rep_k = run_optimization_pipeline(pool_d, req_d, max_solutions=k_req)
        wb_k = openpyxl.load_workbook(io.BytesIO(export_multi_plan_excel(req_d, pool_d, rep_k, max_sheets=5)), data_only=False)
        assert len(wb_k.sheetnames) == len(rep_k.solutions)

    # 4. 不可签发方案严禁出现正式生产指令单号或将 YELLOW 改写为达标
    for idx_s, s in enumerate(rep_5.solutions):
        ws = wb_cap[wb_cap.sheetnames[idx_s]]
        all_txt = "\n".join(str(cell.value or "") for row in ws.iter_rows() for cell in row)
        assert s.solution_id in all_txt, f"Sheet {idx_s+1} 缺少方案唯一 ID"
        if not s.can_issue_order:
            assert "NO:RSOP-MD-014A2" not in all_txt, "不可签发预览方案严禁输出正式指令单号！"
            assert "标准车间生产指令单摘要" not in all_txt
            assert "配方预览" in all_txt
            if any(qc.status == "YELLOW" for qc in s.qa_checks):
                assert "需核验/缺测项" in all_txt, "YELLOW 质检项不得改写为达标！"

    # 5. 过约束弹性诊断样例 (Case 3) 严禁伪装成方案页或出具生产指令单！
    c3_in = os.path.join(ROOT_DIR, "demo_data", "case3_过约束冲突弹性诊断测试.xlsx")
    req3, pool3, _ = load_excel_input(c3_in)
    rep3 = run_optimization_pipeline(pool3, req3, max_solutions=5)
    assert rep3.pipeline_status == "INFEASIBLE_ELASTIC"
    wb_c3 = openpyxl.load_workbook(io.BytesIO(export_multi_plan_excel(req3, pool3, rep3, max_sheets=5)), data_only=False)
    assert wb_c3.sheetnames == ["约束诊断_无可行方案"]
    c3_txt = "\n".join(str(cell.value or "") for row in wb_c3.active.iter_rows() for cell in row)
    assert "NO:RSOP-MD-014A2" not in c3_txt and "标准车间生产指令单摘要" not in c3_txt

    # 6. 开启校准口径 (use_calibration=True) 时输出包含校准列与动态公式
    req_cal = copy.deepcopy(req_d)
    req_cal.use_calibration = True
    rep_cal = run_optimization_pipeline(pool_d, req_cal, max_solutions=2)
    wb_cal = openpyxl.load_workbook(io.BytesIO(export_multi_plan_excel(req_cal, pool_d, rep_cal, max_sheets=2)), data_only=False)
    cal_txt = "\n".join(str(cell.value or "") for row in wb_cal.active.iter_rows() for cell in row)
    assert "冻力校准值(g)" in cal_txt and "粘度校准值" in cal_txt and "SUMPRODUCT" in cal_txt

    # 7. 全项完整实测批次可正式签发时，允许出具 NO:RSOP-MD-014A2 摘要
    p_iss = copy.deepcopy([b for b in pool_d if not b.is_reconstructed_demo])
    for b in p_iss:
        b.chromium = 0.25 if b.chromium is None else b.chromium
        b.so2 = 3.0 if b.so2 is None else b.so2
        b.peroxide = 0.0 if b.peroxide is None else b.peroxide
        b.missing_safety_fields = []
        b.imputed_fields = []
        b.micro_status = "PASS"
        b.salmonella_str = "未检出"
    rep_iss = run_optimization_pipeline(p_iss, req_d, max_solutions=2)
    assert rep_iss.is_strictly_feasible and rep_iss.solutions[0].can_issue_order is True
    wb_iss = openpyxl.load_workbook(io.BytesIO(export_multi_plan_excel(req_d, p_iss, rep_iss, max_sheets=2)), data_only=False)
    iss_txt = "\n".join(str(cell.value or "") for row in wb_iss.active.iter_rows() for cell in row)
    assert "NO:RSOP-MD-014A2" in iss_txt
    print("  [PASS] 轻量演示库存保真、多方案 Sheet 计数、签发门禁、诊断隔离与校准公式全部通过！")


def test_demo_whole_bag_examples() -> None:
    with open(os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx"), "rb") as file:
        pool = load_inventory_pool(file)
    batch = next(row for row in pool if row.batch_id == DEMO_BATCH)
    assert sorted(batch.bags) == [768, 777]
    cases = [(w, extra) for _, _, w, extra, _ in DEMO_EXAMPLES]
    cases += [(777, 0), (1545, 0), (778, 0), (1544, 0)]
    for weight, overflow in cases:
        req = demo_order(weight, overflow)
        expected = {
            picked
            for count in range(1, len(batch.bags) + 1)
            for picked in combinations(sorted(batch.bags), count)
            if weight <= sum(picked) <= weight + overflow
        }
        report = run_optimization_pipeline(pool, req, max_solutions=5)
        actual = set()
        for solution in report.solutions:
            if not solution.is_feasible_strict:
                assert not solution.can_issue_order
                continue
            verify_physical_conservation(solution, req)
            [item] = solution.items
            assert item.batch_id == batch.batch_id
            actual.add(tuple(sorted(item.whole_bags_picked)))
        assert actual == expected, (weight, overflow, expected, actual)
        diagnostic = export_multi_plan_excel(req, pool, report, max_sheets=5)
        with io.BytesIO(diagnostic) as contents:
            workbook = openpyxl.load_workbook(contents, read_only=True)
            try:
                if expected:
                    assert report.is_strictly_feasible
                    assert len(workbook.sheetnames) == len(expected)
                    status = "PROVEN_UNIQUE" if len(expected) == 1 else "BAG_STRUCTURE_EXHAUSTED"
                    assert report.search_completeness == status
                else:
                    assert report.pipeline_status in ("INFEASIBLE_ELASTIC", "INFEASIBLE_HARD_PHYSICAL")
                    assert workbook.sheetnames == ["约束诊断_无可行方案"]
            finally:
                workbook.close()
        print(f"  [PASS] 投料 {weight} kg，允许多投 {overflow} kg：{len(expected)} 套严格可行配方")


def test_multi_strategy_source_minimization() -> None:
    pool = load_inventory_pool(os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx"))
    sample = next(batch for batch in pool if batch.batch_id == DEMO_BATCH)
    candidates = [
        replace(
            sample, batch_id=batch_id, source=source, bloom=bloom,
            bags=[600], bags_raw="600", stock_kg=600, orig_weight_kg=600,
            storage_unit_id=batch_id,
        )
        for batch_id, source, bloom in (
            ("A", "酸法牛皮", 224.0), ("B", "酸法牛皮", 225.0), ("C", "碱法牛皮", 248.0),
        )
    ]
    req = replace(
        demo_order(1200, 0), allowed_sources=["酸法牛皮", "碱法牛皮"],
        bloom_min=220.0, bloom_target=236.0, bloom_max=250.0,
        locked_batches=[], max_batches=2, min_use_kg=0,
        preferred_strategies=["balanced", "min_sources"],
    )
    report = run_optimization_pipeline(candidates, req, max_solutions=2)
    assert report.is_strictly_feasible
    balanced, minimum = report.solutions
    assert balanced.matched_strategies == ["balanced"]
    assert minimum.matched_strategies == ["min_sources"]
    assert {item.batch_id for item in balanced.items} == {"A", "C"}
    assert {item.batch_id for item in minimum.items} == {"A", "B"}
    for solution in report.solutions:
        verify_physical_conservation(solution, req)

    # A locked batch counts as used even when the minimum weight is zero.
    locked = run_optimization_pipeline(
        candidates, replace(req, locked_batches=["C"], preferred_strategies=["min_sources"]), max_solutions=1
    )
    assert locked.is_strictly_feasible and len({item.source for item in locked.solutions[0].items}) == 2
    assert "C" in {item.batch_id for item in locked.solutions[0].items}

    same = run_optimization_pipeline(pool, replace(demo_order(768, 0), preferred_strategies=req.preferred_strategies))
    assert same.search_completeness == "PROVEN_UNIQUE"
    assert len(same.solutions) == 1 and same.solutions[0].matched_strategies == req.preferred_strategies
    assert {run.solution_id for run in same.strategy_runs} == {same.solutions[0].solution_id}
    invalid = run_optimization_pipeline(candidates, replace(req, preferred_strategies=["unknown"]))
    assert invalid.pipeline_status == "INVALID_INPUT"
    print("  [PASS] 多策略独立求解、最少皮种、零起配锁批、同方案合并和未知策略校验")


def test_new_strategy_objectives() -> None:
    pool = load_inventory_pool(os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx"))
    sample = next(batch for batch in pool if batch.batch_id == DEMO_BATCH)
    candidates = [
        replace(
            sample, batch_id=name, storage_unit_id=name, bags=[weight], bags_raw=str(weight),
            stock_kg=weight, orig_weight_kg=weight, bloom=bloom, viscosity=visc,
        )
        for name, weight, bloom, visc in (("A", 600, 223.0, 2.78), ("B", 610, 236.0, 2.84), ("C", 620, 240.0, 2.80))
    ]
    objectives = {"min_overweight": "A", "min_bloom_error": "B", "min_visc_error": "C"}
    req = replace(
        demo_order(600, 20), bloom_max=245.0, bloom_target=236.0,
        locked_batches=[], preferred_strategies=list(objectives),
    )
    report = run_optimization_pipeline(candidates, req, max_solutions=3)
    solutions = {sol.solution_id: sol for sol in report.solutions}
    assert [run.strategy_code for run in report.strategy_runs] == list(objectives)
    for run in report.strategy_runs:
        assert run.solve_status == "OPTIMAL_EXACT"
        solution = solutions[run.solution_id]
        assert solution.objective_scope == "FULL_FEASIBLE_REGION"
        assert solution.items[0].batch_id == objectives[run.strategy_code]
        verify_physical_conservation(solution, req)

    split_candidates = [
        replace(batch, bags=[weight], bags_raw=str(weight), stock_kg=weight, orig_weight_kg=weight)
        for batch, weight in zip(candidates, [600, 700, 800])
    ]
    split_req = replace(
        req, target_weight_kg=1000, weight_overflow_kg=0, max_split_bags=1,
        max_batches=2, preferred_strategies=["min_split_weight"],
    )
    split_report = run_optimization_pipeline(split_candidates, split_req, max_solutions=1)
    solution = split_report.solutions[0]
    assert solution.solve_status == "OPTIMAL_EXACT" and solution.split_bag_count == 1
    assert sum(item.split_taken_kg for item in solution.items) == 200
    verify_physical_conservation(solution, split_req)
    print("  [PASS] 最少超投、最少拆零重量、冻力优先和粘度优先的手算验证")


def test_strategy_and_constraint_contract():
    from itertools import product
    from src.data_loader import STRATEGY_LABELS
    from src.milp_engine import STRATEGY_PROFILES, solve_strict_single
    pool = load_inventory_pool(os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx"))
    base = next(b for b in pool if b.batch_id == DEMO_BATCH)
    inventory = [
        replace(base, batch_id=str(i), storage_unit_id=str(i), bags=[w], stock_kg=w,
                orig_weight_kg=w, bloom=b, viscosity=v, source=source, age_days=age)
        for i, (w, b, v, source, age) in enumerate([
            (8, 222., 2.79, "酸法牛皮", 5), (9, 228., 2.81, "碱法牛皮", 90),
            (12, 231., 2.83, "酸法牛皮", 42)])
    ]
    req = replace(demo_order(13, 2), min_use_kg=1, min_split_kg=2, max_split_bags=1,
                  max_batches=3, locked_batches=[], bloom_max=240., bloom_target=226.,
                  allowed_sources=["酸法牛皮", "碱法牛皮"])
    choices = [[0, *range(2, b.stock_kg-1), b.stock_kg] for b in inventory]
    def objective(kg, mode):
        used = [(b, x) for b, x in zip(inventory, kg) if x]
        split = [x for b, x in used if x < b.stock_kg]
        db = abs(sum((b.bloom-req.bloom_target)*x for b,x in used))/(2*req.target_weight_kg)
        dv = abs(sum((b.viscosity-req.visc_target)*x for b,x in used))/(.05*req.target_weight_kg)
        simple = {"customer_priority":len(used), "compact_batch": len(used), "min_split": len(split),
                  "uniform_weights": max(x for _,x in used)-min(x for _,x in used), "feasible_only": 0, "min_partial_batches": len(split), "min_pieces": len(used), "min_overweight": sum(kg)-13, "min_sources": len({b.source for b,x in used}),
                  "min_split_weight": sum(split), "min_bloom_error": db, "min_visc_error": dv}
        if mode in simple:
            return simple[mode]
        w = STRATEGY_PROFILES[mode][2]
        cost = db*w["w_bloom"] + dv*w["w_visc"] + len(split)*w["w_split"] + len(used)*w["w_batch"]
        for b,x in used:
            age = 1-b.age_days/90
            tail = .65*b.bloom/231 + .35*b.stock_kg/3000
            cost += (age*w["w_fifo"] + tail*w["w_tail"] + .15)*x/13
        return cost
    feasible = [kg for kg in product(*choices) if 13 <= sum(kg) <= 15
                and sum(0 < x < b.stock_kg for x,b in zip(kg,inventory)) <= 1]
    for mode in (m for m in STRATEGY_LABELS if m != "historical_recipe"):
        status, solution, _, _ = solve_strict_single(inventory, req, strategy_code=mode)
        actual = {d.batch_id: d.used_kg for d in solution.items}
        allocation = tuple(actual.get(b.batch_id, 0) for b in inventory)
        assert allocation in feasible
        best = min(objective(kg, mode) for kg in feasible)
        assert math.isclose(objective(allocation, mode), best, abs_tol=1e-7), (mode, status, best, allocation)
    print(f"  [PASS] 独立枚举 {len(feasible)} 个物理配比，{len(STRATEGY_LABELS)-1} 种适用的求解目标与最优配比一致")

    # Same total weight, but A needs two physical bags, B leaves a residual batch.
    bags = [replace(inventory[0], stock_kg=10, orig_weight_kg=10, bags=[4,6]),
            replace(inventory[1], stock_kg=15, orig_weight_kg=15, bags=[10,5])]
    order = replace(req, target_weight_kg=10, weight_overflow_kg=0, max_split_bags=0)
    for mode, batch, count in (("min_pieces", "1", 1), ("min_partial_batches", "0", 2)):
        status, plan, _, _ = solve_strict_single(bags, order, strategy_code=mode)
        assert status == "OPTIMAL_EXACT" and [d.batch_id for d in plan.items] == [batch]
        assert plan.total_pieces == count

    # Both materials are interchangeable for quality, only A is a demo lot.
    pair = [replace(base, batch_id=key, storage_unit_id=key, bags=[100], stock_kg=100,
                    orig_weight_kg=100, is_reconstructed_demo=key == "A") for key in ("A", "B")]
    demand = replace(req, target_weight_kg=100, weight_overflow_kg=0, max_split_bags=2,
                     min_split_kg=1, min_batches=2, max_batches=2)
    status, plan, _, _ = solve_strict_single(pair, demand, strategy_code="uniform_weights")
    assert status == "OPTIMAL_EXACT" and sorted(d.used_kg for d in plan.items) == [50,50]
    limited = replace(demand, demo_share_max=20, max_weight_spread_kg=60)
    plan = solve_strict_single(pair, limited)[1]
    assert {d.batch_id:d.used_kg for d in plan.items} == {"A":20, "B":80}
    assert solve_strict_single(pair, replace(limited,max_weight_spread_kg=59))[0] == "INFEASIBLE_PROVEN"
    strict = replace(demand, min_batches=1, max_weight_spread_kg=0, demo_share_max=0)
    assert solve_strict_single(pair,strict)[1].items[0].batch_id == "B"
    # One batch, two 100 kg bags, 20 kg minimum taken and returned.
    # Two partial bags could make 45+45; the current one-split-per-batch rule forbids this.
    double = [replace(pair[0], bags=[100,100], stock_kg=200, orig_weight_kg=200)]
    physical = replace(demand,target_weight_kg=90,min_batches=1,min_split_kg=20)
    assert solve_strict_single(double,physical)[0] == "INFEASIBLE_PROVEN"
    print("  [PASS] 均匀 50/50、演示用量封顶 20/80、差值 59 kg 无解、零演示及单批拆袋边界")

    tight = {"bloom": {"bloom_min": 224.}, "visc": {"visc_max": 2.79},
             "color": {"color_max": 4.}, "moisture": {"moisture_max": 10.},
             "visc_drop": {"visc_drop_max": 4.}, "ph": {"ph_min": 5.9},
             "cond": {"cond_max": 30.}, "trans_450": {"trans_450_min": 88.},
             "trans_620": {"trans_620_min": 98.}, "black": {"black_max": 3.}, "fiber": {"fiber_max": 2.}}
    for key, change in tight.items():
        order = replace(demo_order(768, 0), **change)
        assert solve_strict_single([base], order)[0] == "INFEASIBLE_PROVEN", key
        assert solve_strict_single([base], replace(order, disabled_quality=[key]))[1] is not None, key
    spread = replace(req, locked_batches=["0","1"], bloom_spread_max=0.)
    assert solve_strict_single(inventory, spread)[0] == "INFEASIBLE_PROVEN"
    assert solve_strict_single(inventory, replace(spread, disabled_quality=["bloom_spread"]))[1] is not None
    print("  [PASS] 12 个质量指标逐项启用阻断、逐项停用恢复可行")


def main() -> None:
    c2_check = os.path.join(ROOT_DIR, "demo_data", "case2_2022_历史真实库存抽样池.xlsx")
    if not os.path.exists(c2_check):
        build_all_datasets()
    build_lightweight_demo_workbooks()
    out_dir = os.path.join(ROOT_DIR, "outputs")
    os.makedirs(out_dir, exist_ok=True)

    c1_in = os.path.join(ROOT_DIR, "demo_data", "case1_202611_现场实拍32批库存.xlsx")
    req1, pool1, bm1 = load_excel_input(c1_in)

    test_qa01_redlines_and_issuance(pool1, req1)
    test_qa02_solver_states_gap_and_nan(pool1, req1)
    test_qa03_faithful_ledger_and_min_use(pool1, req1)
    test_qa05_missing_lock_web_cli_parity(pool1, req1)
    test_agent_production_readiness(pool1, req1)
    test_demo_multiplan_excel_and_gating()
    test_demo_whole_bag_examples()
    test_multi_strategy_source_minimization()
    test_new_strategy_objectives()
    test_strategy_and_constraint_contract()

    print("\n================ 验收三套标准演示集导出与词典序状态 ================")
    rep1 = run_optimization_pipeline(pool1, req1)
    assert rep1.pipeline_status == "STRICT_FEASIBLE" and len(rep1.solutions) == 3
    for s in rep1.solutions:
        verify_physical_conservation(s, req1, strict_check=True)
        print(f"  [Case 1] {s.strategy_name} | {s.solve_status} (真实Gap={s.mip_gap_pct:.3f}%) | {s.solve_time_ms}ms")
    export_result_excel(req1, pool1, rep1, selected_idx=0, benchmark=bm1, output_path=os.path.join(out_dir, "输出示例1_2611060现场实拍推荐单.xlsx"))

    c2_in = os.path.join(ROOT_DIR, "demo_data", "case2_2022_历史真实库存抽样池.xlsx")
    req2, pool2, _ = load_excel_input(c2_in)
    rep2 = run_optimization_pipeline(pool2, req2)
    assert rep2.pipeline_status == "STRICT_FEASIBLE" and rep2.solutions[0].can_issue_order is False
    export_result_excel(req2, pool2, rep2, selected_idx=0, output_path=os.path.join(out_dir, "输出示例2_2022历史大库220BL推荐单.xlsx"))
    print(f"  [Case 2] 2022 历史大库 Top-{len(rep2.solutions)} 耗时={rep2.total_elapsed_ms:.1f}ms, can_issue_order=False")

    c3_in = os.path.join(ROOT_DIR, "demo_data", "case3_过约束冲突弹性诊断测试.xlsx")
    req3, pool3, _ = load_excel_input(c3_in)
    rep3 = run_optimization_pipeline(pool3, req3)
    assert rep3.pipeline_status == "INFEASIBLE_ELASTIC" and rep3.relax_suggestions[0].verified_strictly_feasible is True
    export_result_excel(req3, pool3, rep3, selected_idx=0, output_path=os.path.join(out_dir, "输出示例3_过约束冲突诊断报告.xlsx"))
    for ch in rep3.relax_suggestions[0].param_changes:
        print(f"  [Case 3 诊断] [{ch.layer}] {ch.cn_label}: {ch.old_value}->{ch.suggested_value} | 层状态={ch.layer_status} (Gap={ch.layer_mip_gap_pct:.4f}%)")

    print("\n🎉 QA 首轮 + 第二轮全部反例与回归验证 100% 通过！")


if __name__ == "__main__":
    if sys.argv[1:] == ["--demo-check"]:
        from pathlib import Path
        from unittest.mock import patch
        from desktop import launch_demo

        project = Path(ROOT_DIR)
        with tempfile.TemporaryDirectory() as output, patch.dict(os.environ, {"FACTORY_DEMO_OUTPUT_DIR": output}), patch.object(launch_demo, "ROOT", project):
            launch_demo.check_demo(project / "配方智能体demo" / "演示用半成品库存表.xlsx")
    else:
        main()
