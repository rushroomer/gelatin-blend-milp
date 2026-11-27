r"""
福宁浦生物科技 — 明胶混配配方智能推荐系统 (工程演示版)
启动方式：
  .\.venv\Scripts\python.exe -m streamlit run app.py
"""
from __future__ import annotations

import json
import math
import os
import sys
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any, Dict, List, Optional, Tuple
from zipfile import BadZipFile

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from openpyxl.utils.exceptions import InvalidFileException

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.data_loader import (
    CORE_UNKNOWN_SPEC_REQUIRED,
    STATUTORY_SAFETY_CEILINGS,
    STRATEGY_LABELS,
    OPTIONAL_QUALITY,
    BatchItem,
    BlendRequest,
    apply_spec_defaults,
    assemble_web_request,
    compute_inventory_snapshot_hash,
    load_inventory_pool,
)
from src.agent_tools import SELECT, make_solve_call, solve_call
from src.capacity_view import capacity_input, render_capacity_limits, render_capacity_review, render_capacity_result
from src.replay_view import render_replay, run_with_live_progress
from src.excel_io import export_multi_plan_excel
from src.model_view import render_model
from src.recipe_charts import batch_comparison_html, quality_map
from src.demo_examples import DEMO_BATCH, DEMO_CASES, example_request, material_selection_order, narrow_capacity_order
from src.milp_engine import STRATEGY_PROFILES, OptimizationReport, RecipeSolution


st.set_page_config(
    page_title="明胶配方计算",
    page_icon="🧪",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ============================================================================
# 全局工程级样式（大字号、高对比、清晰卡片、动画进度条）
# ============================================================================
st.markdown(
    """
    <style>
    :root {
        --navy: #0f172a;
        --primary: #1d4ed8;
        --primary-soft: #eff6ff;
        --emerald: #059669;
        --emerald-soft: #ecfdf5;
        --amber: #d97706;
        --amber-soft: #fffbeb;
        --slate-border: #cbd5e1;
        --bg-canvas: #f8fafc;
    }
    html, body, [class*="css"] {
        font-family: "PingFang SC", "Microsoft YaHei", "Segoe UI", system-ui, sans-serif;
    }
    .stApp {
        background-color: #f8fafc;
    }
    .block-container {
        padding-bottom: 3rem;
        max-width: 100%;
    }
    p, li, label, .stMarkdown {
        font-size: 16px !important;
        line-height: 1.65;
    }
    /* 放大交互控件字号 */
    .stButton > button {
        font-size: 16px !important;
        font-weight: 600 !important;
        border-radius: 10px !important;
        padding: 0.6rem 1.1rem !important;
        transition: all 0.18s ease !important;
    }
    .stButton > button:hover {
        transform: translateY(-1px);
        box-shadow: 0 4px 12px rgba(29, 78, 216, 0.16);
    }
    .stButton > button[kind="primary"],
    .stDownloadButton > button[kind="primary"] {
        background-color: #1d4ed8 !important;
        border-color: #1d4ed8 !important;
        color: #ffffff !important;
    }
    .stButton > button[kind="primary"]:hover,
    .stDownloadButton > button[kind="primary"]:hover {
        background-color: #1e40af !important;
        border-color: #1e40af !important;
    }
    .stTabs [data-baseweb="tab-list"] {
        gap: 8px;
        background: #ffffff;
        padding: 6px;
        border-radius: 12px;
        border: 1px solid #e2e8f0;
    }
    .stTabs [data-baseweb="tab"] {
        font-size: 16px !important;
        font-weight: 700 !important;
        padding: 10px 20px !important;
        border-radius: 8px !important;
    }
    .stTabs [aria-selected="true"] {
        background-color: #eff6ff !important;
        color: #1d4ed8 !important;
    }
    div[data-testid="stMetricValue"] {
        font-size: 30px !important;
        font-weight: 800 !important;
        color: #0f172a;
    }
    div[data-testid="stMetricLabel"] {
        font-size: 15px !important;
        font-weight: 600 !important;
        color: #475569;
    }

    /* 方案排名卡片 */
    .rank-card {
        background: #ffffff;
        border: 1.5px solid #cbd5e1;
        border-radius: 14px;
        padding: 18px 20px;
        box-shadow: 0 3px 10px rgba(15, 23, 42, 0.05);
        margin-bottom: 10px;
        height: 100%;
    }
    .rank-card-top {
        background: linear-gradient(180deg, #eff6ff 0%, #ffffff 42%);
        border: 2.5px solid #2563eb;
        border-radius: 14px;
        padding: 18px 20px;
        box-shadow: 0 8px 22px rgba(37, 99, 235, 0.14);
        margin-bottom: 10px;
        height: 100%;
    }
    .rank-card-bm {
        background: #f8fafc;
        border: 1.5px dashed #64748b;
        border-radius: 14px;
        padding: 18px 20px;
        margin-bottom: 10px;
        height: 100%;
    }
    .rank-badge {
        display: inline-block;
        padding: 3px 10px;
        border-radius: 999px;
        font-size: 13px;
        font-weight: 800;
        margin-bottom: 8px;
    }
    .rank-badge-1 { background: #1d4ed8; color: #ffffff; }
    .rank-badge-2 { background: #0f766e; color: #ffffff; }
    .rank-badge-3 { background: #475569; color: #ffffff; }
    .rank-badge-bm { background: #e2e8f0; color: #334155; }

    /* KPI 卡片 */
    .kpi-card {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-top: 4px solid #2563eb;
        border-radius: 12px;
        padding: 16px 18px;
        box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
    }
    .kpi-label { font-size: 14px; font-weight: 700; color: #64748b; margin-bottom: 4px; }
    .kpi-value { font-size: 28px; font-weight: 800; color: #0f172a; line-height: 1.2; }
    .kpi-sub { font-size: 14px; font-weight: 600; color: #059669; margin-top: 4px; }

    /* 吨袋领料视觉标签 */
    .bag-row-card {
        background: #ffffff;
        border: 1px solid #e2e8f0;
        border-left: 5px solid #2563eb;
        border-radius: 12px;
        padding: 14px 18px;
        margin-bottom: 10px;
    }
    .bag-chip-whole {
        display: inline-block;
        background: #dcfce7;
        color: #166534;
        border: 1px solid #86efac;
        border-radius: 8px;
        padding: 4px 10px;
        font-size: 14px;
        font-weight: 700;
        margin: 3px 6px 3px 0;
    }
    .bag-chip-split {
        display: inline-block;
        background: #fef3c7;
        color: #92400e;
        border: 1.5px dashed #f59e0b;
        border-radius: 8px;
        padding: 4px 10px;
        font-size: 14px;
        font-weight: 700;
        margin: 3px 6px 3px 0;
    }
    .bag-chip-keep {
        display: inline-block;
        background: #f1f5f9;
        color: #64748b;
        border: 1px solid #cbd5e1;
        border-radius: 8px;
        padding: 4px 10px;
        font-size: 14px;
        font-weight: 600;
        margin: 3px 6px 3px 0;
    }

    /* 生产指令单打印框 */
    .rsop-box {
        border: 2px solid #0f172a;
        padding: 26px 30px;
        background: #ffffff;
        color: #111827;
        font-family: "SimSun", "Songti SC", "Microsoft YaHei", serif;
        border-radius: 6px;
        box-shadow: 0 4px 16px rgba(15, 23, 42, 0.08);
    }
    .rsop-table {
        width: 100%;
        border-collapse: collapse;
        margin-top: 12px;
        font-size: 16px;
    }
    .rsop-table th, .rsop-table td {
        border: 1.5px solid #1f2937;
        padding: 9px 12px;
        text-align: left;
    }
    .rsop-table th {
        background: #f1f5f9;
        text-align: center;
        font-weight: 800;
    }

    /* 总结意图条 */
    </style>
    """,
    unsafe_allow_html=True,
)


# ============================================================================
# 常量与五候选预设库（默认读取轻量化《演示用半成品库存表.xlsx》，不读取 18MB 历史大表）
# ============================================================================
MAX_DEMO_PLANS = 10
DEFAULT_DEMO_OUTPUT_EXCEL = os.path.join(os.environ.get("FACTORY_DEMO_OUTPUT_DIR", ROOT_DIR), "产物搭配方案输出.xlsx")
SOLVE_STATUS_LABELS = {
    "OPTIMAL_EXACT": "已证最优",
    "OPTIMAL_TOLERANCE": "容差内收敛",
    "FEASIBLE_TIME_LIMIT": "已找到方案，最优性未证实",
    "INFEASIBLE_PROVEN": "已证无解",
    "TIMEOUT_NO_SOLUTION": "限时未找到解",
    "NOT_RUN": "未执行",
    "SKIPPED_SOLUTION_LIMIT": "超出方案上限",
    "SOLVER_ERROR": "求解异常",
}


def _render_agent_result(report: OptimizationReport) -> None:
    payload = report.to_agent_dict()
    ranks = {sol.solution_id: rank for rank, sol in enumerate(report.solutions, 1)}
    if report.strategy_runs:
        with st.expander("按策略查看求解状态"):
            st.caption("Gap 为当前方案目标值与求解器已证明下界的相对差距。它衡量该策略还有多少优化空间尚未排除，单位是目标值的百分比。")
            st.dataframe(
                [{
                    "策略": STRATEGY_LABELS[run.strategy_code],
                    "状态": SOLVE_STATUS_LABELS.get(run.solve_status, run.solve_status),
                    "当前目标值": run.primal_bound, "已证明下界": run.dual_bound,
                    "目标差距 (Gap)": f"{run.mip_gap_pct:.3f}%" if run.mip_gap_pct is not None and math.isfinite(run.mip_gap_pct) else "—",
                    "对应方案": ranks.get(run.solution_id),
                    "最优性依据": ("严格方案达到全库存数学下界"
                               if run.optimality_proof == "STRICT_WITNESS_AT_GLOBAL_LOWER_BOUND" else "见求解状态与上下界"),
                } for run in report.strategy_runs],
                hide_index=True,
                width="stretch",
            )
    with st.expander("AI 结构化结果"):
        st.download_button(
            "下载结果 JSON",
            data=json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2),
            file_name=f"配方求解结果_{report.request_id}.json",
            mime="application/json",
            key="download_agent_result",
            on_click="ignore",
        )
        st.json(payload, expanded=False)
        if report.is_strictly_feasible:
            selected = st.session_state.get("selected_sol_id") or report.solutions[0].solution_id
            selection = {"name": SELECT, "arguments": {"request_id": report.request_id,
                         "inventory_snapshot_hash": report.inventory_snapshot_hash, "solution_id": selected}}
            st.download_button("下载当前候选的后驱调用 JSON", json.dumps(selection, ensure_ascii=False, indent=2),
                               "blend-selection.json", "application/json", on_click="ignore")

ORDER_MODE = "按订单重量配料"
CAPACITY_MODE = "测算库存可配量"
SELECTION_FIELDS = ("min_batches", "max_batches", "max_weight_spread_kg", "demo_share_max", "min_use_kg", "max_split_bags")
BAG_EXAMPLE_FIELDS = ("max_batches", "max_split_bags", "min_use_kg", "locked_batches")


def _apply_request_settings(req: BlendRequest, options=()) -> None:
    state = st.session_state
    state["base_req_dict"] = req.to_dict()
    for field, value in req.canonical_business_dict().items():
        state[f"cfg_{field}"] = value
    if req.max_weight_spread_kg is None:
        state["cfg_max_weight_spread_kg"] = 500
    state["cfg_preferred_strategies"] = req.preferred_strategies or [req.preferred_strategy]
    state["enabled_options"] = list(options) + [k for k in state["cfg_preferred_strategies"] if k != "feasible_only"]
    state["manual_lock_text"] = ""


def _apply_capacity_example():
    _apply_request_settings(narrow_capacity_order(), ("bloom", "visc", *SELECTION_FIELDS))
    st.session_state.update(cfg_target_weight_kg=None, cfg_preferred_strategies=[],
                            cfg_capacity_runs=None, cfg_capacity_min=1, cfg_capacity_max=1000)


def _show_relaxations(report):
    if not report.relax_suggestions:
        return
    st.markdown("#### 可选降级方案")
    st.caption("选择建议可预览调整后的订单。点击「开始计算」后，按新条件重新执行严格求解。")
    for index, suggestion in enumerate(report.relax_suggestions, 1):
        with st.container(border=True):
            st.markdown(f"**{index}. {suggestion.title}**")
            if suggestion.verified_strictly_feasible:
                st.success(suggestion.verified_preview_summary)
            else:
                st.info(suggestion.reason)
            if suggestion.param_changes:
                st.dataframe([{"参数": c.cn_label, "原值": f"{c.old_value:g}{c.unit}",
                    "建议值": f"{c.suggested_value:g}{c.unit}",
                    "变动": f"{c.suggested_value-c.old_value:+g}{c.unit}"} for c in suggestion.param_changes],
                    hide_index=True, width="stretch")
            if st.button(f"采用建议 {index} · 查看新条件", key=f"relax_{index}"):
                enabled = list(st.session_state["enabled_options"])
                for key, value in suggestion.patch_params.items():
                    option = key if key in GROUPS["批次与作业"] or key in GROUPS["投料与主指标"] else key.removesuffix("_min").removesuffix("_max")
                    if option not in enabled:
                        enabled.append(option)
                    st.session_state["cfg_" + key] = value
                st.session_state["enabled_options"] = enabled
                _go_to_step(3)


def _empty_order():
    _apply_request_settings(apply_spec_defaults({"spec": "220BL"}))
    st.session_state.update(enabled_options=[], cfg_target_weight_kg=None, task_mode=ORDER_MODE,
                            cfg_capacity_runs=None, cfg_capacity_min=1, cfg_capacity_max=None, capacity_result=None,
                            cfg_preferred_strategy="feasible_only", cfg_preferred_strategies=[])


def _ensure_initialized() -> None:
    if "inventory_file_name" not in st.session_state:
        _empty_order()
        st.session_state.update(
            pool=[], inventory_file_name=None, wizard_step=1,
            manual_lock_text="", last_report=None, selected_sol_id=None,
        )


def _read_uploaded_inventory() -> None:
    state = st.session_state
    upload = state.get("wiz_upload")
    _empty_order()
    state.update(
        pool=[], inventory_file_name=None, inventory_upload_error=None, upload_checks=[],
        wizard_step=1,
        last_report=None, last_req=None, last_req_sig=None, selected_sol_id=None,
        multi_plan_excel_bytes=None, demo_output_saved=False,
        cfg_locked_batches=[], cfg_excluded_batches=[], manual_lock_text="",
    )
    if upload is None:
        return
    try:
        upload.seek(0)
        pool = load_inventory_pool(upload, checks=state["upload_checks"])
    except (ValueError, OSError, BadZipFile, InvalidFileException, KeyError, SyntaxError) as exc:
        state["inventory_upload_error"] = str(exc) if isinstance(exc, ValueError) else "无法读取此 Excel，请确认文件可正常打开。"
        return
    state.update(
        pool=pool, inventory_file_name=upload.name,
        cfg_allowed_sources=[],
    )


def _render_upload(pool: List[BatchItem]) -> None:
    st.subheader("半成品库存")
    st.file_uploader(
        "上传半成品库存 Excel", type=["xlsx"], accept_multiple_files=False,
        key="wiz_upload", on_change=_read_uploaded_inventory,
        help="只读取第一张工作表，请将半成品库存放在最左侧。",
    )
    checks = st.session_state.get("upload_checks", [])
    error = st.session_state.get("inventory_upload_error")
    if checks or error:
        st.progress(len(checks) / 5, text=f"库存格式检查 · {len(checks)}/5 项已完成")
        with st.expander("查看格式检查详情", expanded=True):
            for detail in checks:
                st.write("✓ " + detail)
            if error:
                st.error(error)
    if not pool:
        st.info("首次演示可上传随包的《演示用半成品库存表.xlsx》，然后选择「套用选材对照订单」。")
        return
    name = st.session_state["inventory_file_name"]
    st.caption(f"数据来源 · {name}（第一张工作表）")
    demo_rows = [b for b in pool if b.is_reconstructed_demo]
    a, b_col, c = st.columns(3)
    a.metric("已读取库存", f"{len(pool)} 条")
    b_col.metric("库存结余", f"{sum(b.stock_kg for b in pool):,} kg")
    c.metric("其中标记为演示的库存", f"{sum(b.stock_kg for b in demo_rows):,} kg", help=f"{len(demo_rows)} 条记录带演示标记。")
    rows = []
    for b in pool:
        status = "不一致 / 缺失" if b.bag_mismatch else (b.bag_mismatch_note or "一致")
        rows.append({"批号": b.batch_id, "演示标记": "是" if b.is_reconstructed_demo else "否", "皮种": b.source, "结余 (kg)": b.stock_kg,
                     "原表袋重": b.bags_raw, "解析袋重 (kg)": " + ".join(map(str, b.bags)),
                     "冻力 (g)": b.bloom, "粘度 (mPa·s)": b.viscosity, "袋重核对": status})
    frame = pd.DataFrame(rows)
    def check_color(value):
        if value == "不一致 / 缺失":
            return "background-color: #ffdddd; color: #882222"
        if value in ("一致", "唯一剩余袋组合与结余一致"):
            return "background-color: #dcfce7; color: #14532d"
        return "background-color: #fff1c2; color: #724400"
    st.dataframe(frame.style.map(check_color, subset=["袋重核对"]), hide_index=True, width="stretch")
    st.caption("绿色表示已核对，黄色表示按演示记录重建，红色表示袋重缺失或与结余不符。")
    fig = go.Figure()
    for flag, label, color, symbol in (("否", "未标记为演示", "#2563eb", "circle"), ("是", "演示记录", "#b65a13", "diamond")):
        group = frame[frame["演示标记"] == flag]
        if not group.empty:
            fig.add_scatter(x=group["冻力 (g)"], y=group["粘度 (mPa·s)"], text=group["批号"],
                            name=label, mode="markers", marker=dict(size=10, color=color, symbol=symbol),
                            hovertemplate="%{text}<br>冻力 %{x} g<br>粘度 %{y} mPa·s<extra></extra>")
    fig.update_layout(title="库存冻力与粘度分布", xaxis_title="冻力 (g)", yaxis_title="勃氏粘度 (mPa·s)", height=330)
    st.plotly_chart(fig, width="stretch")


def _go_to_step(step: int) -> None:
    st.session_state["wizard_step"] = step
    st.rerun()


def _sync_number(field: str, widget_key: str) -> None:
    state = st.session_state
    key = f"cfg_{field}"
    value = state[widget_key]
    if value is None:
        if field == "target_weight_kg":
            state[key] = None
        return
    if field in ("bloom_target", "visc_target"):
        metric = field.removesuffix("_target")
        digits = 1 if metric == "bloom" else 2
        offset = value - state[key]
        for bound in ("min", "max"):
            bound_key = f"cfg_{metric}_{bound}"
            state[bound_key] = round(max(0.0, state[bound_key] + offset), digits)
    state[key] = value


def _number_and_slider(panel, label: str, field: str, low, slider_high, step, *, high=None) -> None:
    """Use one request value for keyboard entry and slider changes."""
    state = st.session_state
    current = state[f"cfg_{field}"]
    number_key = f"number_{field}"
    slider_key = f"slider_{field}"
    for key in (number_key, slider_key):
        if state.get(key) != current:
            state[key] = current
    kwargs = {"min_value": low, "step": step, "on_change": _sync_number}
    panel.number_input(label, max_value=high, key=number_key, value=None, args=(field, number_key), **kwargs)
    if current is None:
        return
    panel.slider(
        f"{label}滑条", max_value=max(slider_high, current), key=slider_key,
        args=(field, slider_key), label_visibility="collapsed", **kwargs,
    )


GROUPS = {
    "投料与主指标": {"weight_overflow_kg": "允许多投 (kg)", "bloom": "冻力 (g)", "visc": "勃氏粘度 (mPa·s)"},
    "质量指标": {"bloom_spread": "批间冻力极差", "trans_450": "450 nm 透光率下限 (%)", "trans_620": "620 nm 透光率下限 (%)", "color": "色泽上限", "moisture": "水分上限 (%)", "black": "黑点上限", "fiber": "纤维上限", "ph": "pH 范围", "cond": "电导率上限", "visc_drop": "粘度降上限 (%)"},
    "批次与作业": {"min_batches": "至少使用批次", "max_weight_spread_kg": "批间投料量差上限 (kg)", "demo_share_max": "演示批次合计占比上限 (%)", "max_batches": "最多使用批次", "max_split_bags": "最多拆袋数", "min_use_kg": "单批起配量 (kg)", "min_split_kg": "最小拆取和留存 (kg)", "locked_batches": "必选批次", "excluded_batches": "禁用批次", "allowed_sources": "允许皮种", "use_calibration": "启用皮种校准", "allow_tail_full_clear": "允许尾料整批清仓"},
    "优化策略": {k: v for k, v in STRATEGY_LABELS.items() if k != "feasible_only"},
}
NUMERIC_FIELDS = {
    "min_batches": ("min_batches", 1, 40, 1),
    "max_weight_spread_kg": ("max_weight_spread_kg", 0, 5000, 1),
    "demo_share_max": ("demo_share_max", 0., 100., 1.),
    "weight_overflow_kg": ("weight_overflow_kg", 0, 500, 1),
    "max_batches": ("max_batches", 1, 40, 1), "max_split_bags": ("max_split_bags", 0, 40, 1),
    "min_use_kg": ("min_use_kg", 0, 5000, 1), "min_split_kg": ("min_split_kg", 1, 200, 1),
    "bloom_spread": ("bloom_spread_max", 0., 350., .1), "cond": ("cond_max", 0., 200., 1.),
    **{k: (k+"_max", 0., 100., .1) for k in ("color","moisture","black","fiber","visc_drop")},
    **{k: (k+"_min", 0., 100., .1) for k in ("trans_450","trans_620")},
}


def _toggle_option(key):
    state = st.session_state
    enabled = list(state["enabled_options"])
    if key in enabled:
        enabled.remove(key)
        dependent = f"min_{key}_error"
        if dependent in enabled:
            enabled.remove(dependent)
    else:
        enabled.append(key)
        if key in ("min_bloom_error", "min_visc_error"):
            metric = key.split("_")[1]
            if metric not in enabled:
                enabled.append(metric)
    state["enabled_options"] = enabled
    modes = [option for option in enabled if option in STRATEGY_LABELS]
    state["cfg_preferred_strategies"] = modes
    state["cfg_preferred_strategy"] = modes[0] if modes else "feasible_only"


def _change_metric(metric, action):
    stt = st.session_state
    lo, target, hi = (stt[f"cfg_{metric}_{part}"] for part in ("min", "target", "max"))
    if action == "range":
        lo, hi = stt["range_" + metric]
        target = (lo + hi) / 2
    elif action == "target":
        new = stt["center_" + metric]
        lo, hi, target = max(0., lo + new - target), hi + new - target, new
    else:
        tol = stt["error_" + metric]
        if tol is None:
            return
        lo, hi = max(0., target - tol), target + tol
    for part, val in zip(("min", "target", "max"), (lo, target, hi)):
        stt[f"cfg_{metric}_{part}"] = round(val, 5)


def _metric_editor(metric, label):
    state = st.session_state
    lo, target, hi = (state[f"cfg_{metric}_{part}"] for part in ("min", "target", "max"))
    tol = round(hi-target, 5) if abs(target-lo-(hi-target)) < 1e-7 else None
    state["range_"+metric] = (lo, hi)
    state["center_"+metric] = target
    state["error_"+metric] = tol
    step = .01 if metric == "bloom" else .0001
    fmt = "%.2f" if metric == "bloom" else "%.4f"
    st.slider(label+" · 允许范围", 0., max(350. if metric=="bloom" else 8., hi), step=step, format=fmt, key="range_"+metric,
              on_change=_change_metric, args=(metric,"range"))
    a,b = st.columns(2)
    a.number_input("目标 · "+label, min_value=0., step=step, format=fmt, key="center_"+metric, on_change=_change_metric, args=(metric,"target"))
    b.number_input("允许误差 ±", min_value=0., step=step, format=fmt, key="error_"+metric, on_change=_change_metric, args=(metric,"error"),
                   placeholder="当前上下偏差不同")
    st.caption(f"实际范围 {lo:g}–{hi:g} · 目标 {target:g}")


OPTION_HELP = {
    "weight_overflow_kg": "在订单重量之上，最多允许多投多少公斤。",
    "bloom": "成品凝胶的强度。填写可接受的冻力范围。",
    "visc": "成品胶液的黏稠程度。填写可接受的粘度范围。",
    "bloom_spread": "入选批次中，最高与最低冻力允许相差多少。",
    "trans_450": "成品在 450 nm 波长下至少要透过多少比例的光。",
    "trans_620": "成品在 620 nm 波长下至少要透过多少比例的光。",
    "color": "成品可接受的最高色泽读数。",
    "moisture": "成品中水分所占的最高比例。",
    "black": "成品可接受的最高黑点检测值。",
    "fiber": "成品可接受的最高纤维检测值。",
    "ph": "成品酸碱度允许的最低值和最高值。",
    "cond": "成品溶液的电导率最多可以达到多少。",
    "visc_drop": "成品粘度允许下降的最大百分比。",
    "min_batches": "每套配方至少要用几个不同的半成品批号。",
    "max_weight_spread_kg": "每套配方里，投得最多和最少的两个批次最多能差多少公斤。",
    "demo_share_max": "带演示标记的库存，合计最多占每套投料的多少。填 0 可排除演示料。",
    "max_batches": "每套配方最多可以用几个不同的半成品批号。",
    "max_split_bags": "每套配方里，最多允许从几只库存袋中只取一部分。",
    "min_use_kg": "选中一个批次后，至少要从这个批次取多少公斤。",
    "min_split_kg": "一只袋只取部分时，取出的量和袋内剩余量各自至少要有多少公斤。",
    "locked_batches": "指定每套配方都要使用的批号。",
    "excluded_batches": "指定本次配料要避开的批号。",
    "allowed_sources": "限定可用的原料皮种，例如酸法牛皮。",
    "use_calibration": "按皮种系数修正冻力和粘度，再预测混合后的指标。",
    "allow_tail_full_clear": "某批剩余库存低于单批起配量时，允许一次用完。",
    **{k: v[1] for k, v in STRATEGY_PROFILES.items()},
}


def _render_target():
    st.markdown("**订单投料量**")
    st.caption("填写这张订单计划投入的总重量，也可以选择常用重量。")
    _number_and_slider(st, "目标投料量 (kg)", "target_weight_kg", 1, 20000, 1)
    for col, tons in zip(st.columns(5), (1, 3, 5, 8, 10)):
        col.button(f"{tons} 吨", key=f"weight_preset_{tons}", on_click=st.session_state.update,
                   args=({"cfg_target_weight_kg": tons * 1000},), width="stretch")


def _render_options(pool, capacity_mode):
    state = st.session_state
    categories = [k for k in GROUPS if k != "优化策略" or not capacity_mode]
    category = st.radio("配料条件", categories, horizontal=True, key="option_category")
    choices = {k: v for k, v in GROUPS[category].items() if not capacity_mode or k != "weight_overflow_kg"}
    left, right = st.columns(2)
    for i, (key, label) in enumerate(choices.items()):
        with (left if i % 2 == 0 else right).container(border=True):
            active = key in state["enabled_options"]
            st.button(("✓ " if active else "＋ ") + label, key=("remove_" if active else "add_") + key,
                      on_click=_toggle_option, args=(key,), type="primary" if active else "secondary")
            st.caption(OPTION_HELP[key])
            if not active:
                continue
            if key in NUMERIC_FIELDS:
                field,low,high,step = NUMERIC_FIELDS[key]
                if key in {"min_batches", "max_batches", "max_split_bags"}:
                    high = max(high, len({b.batch_id for b in pool}))
                _number_and_slider(st,label,field,low,high,step,high=100. if key in ("trans_450","trans_620","moisture","visc_drop","demo_share_max") else None)
            elif key in ("bloom","visc"):
                _metric_editor(key,label)
            elif key=="ph":
                bounds = st.slider("允许 pH",0.,14.,(state["cfg_ph_min"],state["cfg_ph_max"]),step=.1)
                state["cfg_ph_min"],state["cfg_ph_max"] = bounds
            elif key in ("allowed_sources","locked_batches","excluded_batches"):
                choices = sorted({b.source if key=="allowed_sources" else b.batch_id for b in pool})
                state["cfg_"+key] = st.multiselect(label,choices,default=[v for v in state["cfg_"+key] if v in choices])



def _build_current_request(pool: List[BatchItem], *, capacity: bool = False) -> BlendRequest:
    manual_raw = str(st.session_state.get("manual_lock_text", "") or "").strip()
    manual_ids = [
        tok.strip()
        for tok in manual_raw.replace("，", ",").replace(";", ",").replace("\n", ",").split(",")
        if tok.strip()
    ]
    ui_locks = [str(x).strip() for x in st.session_state.get("cfg_locked_batches", []) if str(x).strip()]
    merged_locks = list(dict.fromkeys(ui_locks + manual_ids))

    ui_excls = [str(x).strip() for x in st.session_state.get("cfg_excluded_batches", []) if str(x).strip()]
    all_sources = sorted({b.source for b in pool})
    allowed_sources = st.session_state.get("cfg_allowed_sources", all_sources or ["酸法牛皮"])
    spec = str(st.session_state.get("cfg_spec", "220BL")).strip()

    req = assemble_web_request(
        st.session_state.get("base_req_dict", {}),
        {
            "batch_no": str(st.session_state.get("cfg_batch_no", "2611060")),
            "product_name": str(st.session_state.get("cfg_product_name", "食品添加剂 明胶")),
            "spec": spec,
            "preferred_strategy": str(st.session_state.get("cfg_preferred_strategy", "balanced")),
            "preferred_strategies": list(st.session_state.get("cfg_preferred_strategies", [])),
            "target_weight_kg": 1 if capacity else int(st.session_state.get("cfg_target_weight_kg", 10000)),
            "weight_overflow_kg": int(st.session_state.get("cfg_weight_overflow_kg", 50)),
            "mesh_size": str(st.session_state.get("cfg_mesh_size", "8目")),
            "bag_type": str(st.session_state.get("cfg_bag_type", "常规外袋")),
            "bloom_target": st.session_state.get("cfg_bloom_target"),
            "bloom_min": st.session_state.get("cfg_bloom_min"),
            "bloom_max": st.session_state.get("cfg_bloom_max"),
            "visc_target": st.session_state.get("cfg_visc_target"),
            "visc_min": st.session_state.get("cfg_visc_min"),
            "visc_max": st.session_state.get("cfg_visc_max"),
            "bloom_spread_max": float(st.session_state.get("cfg_bloom_spread_max", 150.0)),
            "color_max": float(st.session_state.get("cfg_color_max", 4.5)),
            "moisture_max": float(st.session_state.get("cfg_moisture_max", 12.5)),
            "visc_drop_max": float(st.session_state.get("cfg_visc_drop_max", 5.0)),
            "ph_min": float(st.session_state.get("cfg_ph_min", 5.4)),
            "ph_max": float(st.session_state.get("cfg_ph_max", 6.2)),
            "cond_max": float(st.session_state.get("cfg_cond_max", 90.0)),
            "trans_450_min": float(st.session_state.get("cfg_trans_450_min", 85.0)),
            "trans_620_min": float(st.session_state.get("cfg_trans_620_min", 96.0)),
            "black_max": float(st.session_state.get("cfg_black_max", 5.5)),
            "fiber_max": float(st.session_state.get("cfg_fiber_max", 5.5)),
            "peroxide_max": float(st.session_state.get("cfg_peroxide_max", 0.0)),
            "so2_max": float(st.session_state.get("cfg_so2_max", 10.0)),
            "chromium_max": float(st.session_state.get("cfg_chromium_max", 2.0)),
            "allowed_sources": list(allowed_sources),
            "allow_pending_micro": bool(st.session_state.get("cfg_allow_pending_micro", True)),
            "allow_unmeasured_safety": bool(st.session_state.get("cfg_allow_unmeasured_safety", True)),
            "locked_batches": merged_locks,
            "excluded_batches": ui_excls,
            "max_batches": int(st.session_state.get("cfg_max_batches", 6)),
            "min_use_kg": int(st.session_state.get("cfg_min_use_kg", 500)),
            "allow_tail_full_clear": bool(st.session_state.get("cfg_allow_tail_full_clear", False)),
            "max_split_bags": int(st.session_state.get("cfg_max_split_bags", 1)),
            "min_split_kg": int(st.session_state.get("cfg_min_split_kg", 20)),
            "use_calibration": bool(st.session_state.get("cfg_use_calibration", False)),
        },
    )
    enabled = st.session_state["enabled_options"]
    req.min_batches = st.session_state["cfg_min_batches"] if "min_batches" in enabled else 1
    req.max_weight_spread_kg = st.session_state["cfg_max_weight_spread_kg"] if "max_weight_spread_kg" in enabled else None
    req.demo_share_max = st.session_state["cfg_demo_share_max"] if "demo_share_max" in enabled else 100.0
    req.disabled_quality = [key for key in OPTIONAL_QUALITY if key not in enabled]
    for field, neutral in {"weight_overflow_kg": 0, "max_batches": max(1,len(pool)), "max_split_bags": len(pool),
                           "min_use_kg": 0, "min_split_kg": 1, "locked_batches": [], "excluded_batches": [],
                           "allowed_sources": all_sources}.items():
        if field not in enabled:
            setattr(req, field, neutral)
    req.use_calibration = "use_calibration" in enabled
    req.allow_tail_full_clear = "allow_tail_full_clear" in enabled
    return req


def _render_composition_visuals(pool: List[BatchItem], req: BlendRequest, sol: RecipeSolution) -> None:
    """Show composition at lot level and measurements at inventory-unit level."""
    ranked = sorted(sol.lot_weights_kg.items(), key=lambda pair: (-pair[1], pair[0]))
    labels = [lot for lot, _ in ranked]
    amounts = [kg for _, kg in ranked]
    st.markdown("#### 各批实际投料量")
    st.caption(f"共 {sol.total_kg:,} kg · {len(ranked)} 批 · "
               f"最重 {amounts[0]:,} kg − 最轻 {amounts[-1]:,} kg = {amounts[0]-amounts[-1]:,} kg")
    fig_bar = go.Figure(go.Bar(y=labels, x=amounts, orientation="h", marker_color="#287B76",
                               text=[f"{v:,} kg　·　{v/sol.total_kg:.1%}" for v in amounts],
                               textposition="outside", cliponaxis=False,
                               hovertemplate="%{y}<br>%{x:,} kg<extra></extra>"))
    fig_bar.update_layout(height=max(330, 38*len(ranked)+95), plot_bgcolor="#FCFDFC",
                          xaxis=dict(title="投料重量 (kg)", range=[0,amounts[0]*1.26], gridcolor="#E2E9EB"),
                          yaxis=dict(autorange="reversed", type="category", automargin=True),
                          margin=dict(l=30, r=66, t=18, b=46))
    st.plotly_chart(fig_bar, width="stretch", key="recipe_amount_chart")

    st.markdown("#### 入选半成品与订单目标")
    view = st.radio("查看质量指标", ["逐批对照", "全库存分布"], horizontal=True,
                    label_visibility="collapsed", key="quality_map_view")
    if view == "逐批对照":
        basis = "各批指标已按皮种系数校准。" if req.use_calibration else ""
        has_target = any(key not in req.disabled_quality for key in ("bloom", "visc"))
        legend = "绿色竖线是目标，绿带是成品允许范围。" if has_target else ""
        st.caption(f"圆点代表各批半成品，菱形代表按投料重量加权后的成品。{legend}{basis}")
        st.html(batch_comparison_html(req, sol))
    else:
        basis = "按皮种系数校准的指标值" if req.use_calibration else "库存检验值"
        st.caption(f"每个原料点代表一条库存记录，坐标采用{basis}。菱形表示各批按投料重量加权后的成品预测。")
        st.plotly_chart(quality_map(pool, req, sol), width="stretch", key="recipe_quality_chart")

    st.markdown("#### 入选批次的重量占比")
    fig_pie = go.Figure(go.Pie(labels=labels, values=amounts, hole=0.60, sort=False,
                               textinfo="percent", textposition="inside",
                               marker=dict(line=dict(width=2, color="white")),
                               hovertemplate="%{label}<br>%{value:,} kg · %{percent}<extra></extra>"))
    fig_pie.add_annotation(text=f"<b>{sol.total_kg:,} kg</b><br>{len(ranked)} 批", showarrow=False,
                           x=0.5,y=0.5,font=dict(size=19,color="#244650"))
    fig_pie.update_layout(height=390, colorway=["#287B76","#496D8C","#D59C51","#7C7297","#89AEA2","#9B756C"],
                          margin=dict(l=22,r=22,t=16,b=48),
                          legend=dict(orientation="h",x=0.5,xanchor="center",y=-0.06))
    st.plotly_chart(fig_pie, width="stretch", key="recipe_share_chart")

    with st.expander("车间领料明细"):
        for idx_i, it in enumerate(sol.items, 1):
            bag_chips = ""
            for wb in it.whole_bags_picked:
                bag_chips += f"<span class='bag-chip-whole'>✅ 整拿 {wb} kg</span>"
            if it.split_taken_kg > 0:
                bag_chips += (
                    f"<span class='bag-chip-split'>✂️ 拆袋({it.split_bag_orig_kg}kg) → 取 {it.split_taken_kg}kg / 袋余 {it.split_leftover_kg}kg</span>"
                )
            if it.remaining_bags_after:
                rem_str = " + ".join(str(x) for x in it.remaining_bags_after)
                bag_chips += f"<span class='bag-chip-keep'>📦 领后结余：{it.remaining_stock_kg:,} kg（{rem_str}）</span>"
            else:
                bag_chips += "<span class='bag-chip-keep'>该库存单元已清空</span>"

            lock_badge = (
                "<span style='background:#dbeafe; color:#1e40af; padding:2px 8px; border-radius:6px; font-size:13px; font-weight:700; margin-left:8px;'>🔒 指定必选</span>"
                if it.batch_id in req.locked_batches else ""
            )
            st.markdown(
                f"""
                <div class="bag-row-card">
                    <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; margin-bottom:8px;">
                        <div style="font-size:18px; font-weight:800; color:#0f172a;">
                            #{idx_i} &nbsp;{escape(it.batch_id)} <span style="font-size:15px; font-weight:600; color:#475569;">（{escape(it.source)} · {escape(it.storage_unit_id) or '原表第 ' + str(it.source_row) + ' 行'} · 库龄 {int(round(it.age_days))} 天）</span>{lock_badge}
                        </div>
                        <div style="font-size:18px; font-weight:800; color:#1d4ed8;">
                            领用 {it.used_kg:,} kg <span style="font-size:14px; font-weight:600; color:#64748b;">（占比 {it.weight_ratio_pct:.1f}% · 共 {it.pieces_count} 件）</span>
                        </div>
                    </div>
                    <div style="font-size:15px; color:#334155; margin-bottom:8px;">
                        <b>冻力</b>：{int(round(it.bloom))} g &nbsp;｜&nbsp; <b>勃氏粘度</b>：{it.viscosity:.2f} mPa·s &nbsp;｜&nbsp;
                        <b>450nm 透光率</b>：{it.trans_450:.1f}% &nbsp;｜&nbsp; <b>620nm 透光率</b>：{it.trans_620:.1f}% &nbsp;｜&nbsp;
                        <b>色泽</b>：{it.color:.1f} &nbsp;｜&nbsp; <b>水份</b>：{it.moisture:.1f}%
                    </div>
                    <div>{bag_chips}</div>
                </div>
                """,
                unsafe_allow_html=True,
            )


# ============================================================================
# 主入口渲染
# ============================================================================
_ensure_initialized()
pool: List[BatchItem] = st.session_state.get("pool", [])

cur_step = st.session_state["wizard_step"]
state = st.session_state
capacity_mode = state["task_mode"] == CAPACITY_MODE
ready = state["cfg_target_weight_kg"] is not None
req = _build_current_request(pool, capacity=capacity_mode) if pool and (ready or capacity_mode) else None
cap_call, cap_problem = capacity_input(pool, req) if pool and capacity_mode else (None, None)
if capacity_mode:
    saved_capacity = state.get("capacity_result")
    current_result = bool(cap_call and saved_capacity and saved_capacity[0] == cap_call)
else:
    current_result = req is not None and state.get("last_req_sig") == req.to_dict()
step_titles = ("上传库存 Excel", "填写配料要求", "算法求解", "结果展示")
requested_step = None

for step, (column, title) in enumerate(zip(st.columns(4), step_titles), 1):
    if column.button(
        f"{step}. {title}",
        key=f"jump_step_{step}",
        disabled=(step > 1 and not pool) or (step == 4 and not current_result),
        type="primary" if step == cur_step else "secondary",
        width="stretch",
    ):
        requested_step = step

# Save the conditions-page controls before leaving that step.
if cur_step != 2 and requested_step is not None and requested_step != cur_step:
    _go_to_step(requested_step)

if cur_step == 1:
    archived_replay = Path(ROOT_DIR, "演示交付", "求解过程交互回放.html")
    if archived_replay.is_file() and st.toggle("观看样例库存的 16 步配方演进", key="preview_evolution"):
        st.iframe(archived_replay.read_text(encoding="utf8"), height="content", alt="样例库存的历史求解回放")
    _render_upload(pool)
    if pool:
        if st.button("下一步 · 填写配料要求", key="open_conditions", type="primary"):
            _go_to_step(2)
elif cur_step == 2:
    st.subheader("填写配料要求")
    state["mode_picker"] = state["task_mode"]
    def switch_task():
        state["task_mode"] = state["mode_picker"]
    st.radio("你想计算什么？", [ORDER_MODE, CAPACITY_MODE], horizontal=True, key="mode_picker", on_change=switch_task)
    if capacity_mode:
        st.write("比较两种生产安排能配出多少公斤：只做一套配方，或把同一份库存分给多套配方。")
        with st.container(border=True):
            st.markdown("**生产安排**")
            render_capacity_limits()
        with st.expander("试用示例"):
            st.caption("限定冻力和粘度，每套最多投 1,000 kg，看看同一份库存可以安排几套。")
            st.button("套用窄区间产量示例", on_click=_apply_capacity_example, key="capacity_example")
    else:
        with st.container(border=True):
            _render_target()
        with st.expander("试用选材对照订单"):
            st.caption("精确投入 3,000 kg，选 2–4 批，批间投料量最多相差 100 kg。比较少用皮种、少用批次和均匀投料。")
            if st.button("套用选材对照订单", key="demo_selection"):
                _apply_request_settings(material_selection_order(), ("bloom", "visc", *SELECTION_FIELDS))
                st.rerun()
        with st.expander("其他示例 · 可行性与取料边界"):
            available = any(b.batch_id == DEMO_BATCH and sorted(b.bags)==[768,777] and not b.bag_mismatch for b in pool)
            st.caption(f"同一批次 {DEMO_BATCH} 有 768 kg 和 777 kg 两袋。选择一种订单，再到算法求解页核对条件。")
            if not available:
                st.info("本次库存缺少示例所需的两袋。可在下方自行填写配料要求。")
            for column,(code,label,weight,overflow,description) in zip(st.columns(4), DEMO_CASES):
                example = example_request(code,weight,overflow)
                column.write(description)
                if column.button(f"套用{label}",key="demo_"+code,disabled=not available,width="stretch"):
                    fields = ["bloom", "visc", *BAG_EXAMPLE_FIELDS]
                    if overflow:
                        fields.append("weight_overflow_kg")
                    _apply_request_settings(example, fields)
                    st.rerun()
    st.caption("按需添加质量和选材条件。带 ✓ 的选项会参与本次计算，再点一次可取消。")
    _render_options(pool, capacity_mode)
    if state["enabled_options"] or ready or capacity_mode:
        st.button("重填订单", key="clear_requirements", on_click=_empty_order)

    if requested_step == 4 and not current_result:
        _go_to_step(3)
    if requested_step is not None and requested_step != cur_step:
        _go_to_step(requested_step)

    if st.button("下一步 · 算法求解", key="review_conditions", type="primary"):
        _go_to_step(3)

elif cur_step == 3:
    if capacity_mode:
        render_capacity_review(pool, req, cap_call, cap_problem, _go_to_step)
        st.stop()
    if req is None:
        st.subheader("按订单重量配料")
        st.info("还差订单重量。填写后即可开始计算。")
        _render_target()
        if st.button("改为测算库存可配量", key="choose_capacity"):
            state["task_mode"] = CAPACITY_MODE
            _go_to_step(2)
        st.stop()
    st.subheader("算法求解")
    chosen_modes = req.preferred_strategies or [req.preferred_strategy]
    weight_high = req.target_weight_kg + req.weight_overflow_kg
    w_col, b_col, v_col = st.columns(3)
    w_col.metric("投料范围", f"{req.target_weight_kg:,}–{weight_high:,} kg")
    b_col.metric("冻力范围", "未启用" if "bloom" in req.disabled_quality else f"{req.bloom_min:g}–{req.bloom_max:g} g")
    v_col.metric("粘度范围", "未启用" if "visc" in req.disabled_quality else f"{req.visc_min:g}–{req.visc_max:g} mPa·s")
    st.write("求解策略 · " + "、".join(STRATEGY_LABELS[mode] for mode in chosen_modes))
    if req.max_weight_spread_kg is not None:
        st.write(f"选材条件 · 使用 {req.min_batches}–{req.max_batches} 批，所有入选批次的最大投料量 − 最小投料量 ≤ {req.max_weight_spread_kg:,} kg。")
    call = make_solve_call(req.canonical_business_dict(), compute_inventory_snapshot_hash(pool), MAX_DEMO_PLANS)
    with st.expander("查看算法实际输入"):
        labels = {"bloom":"冻力", "visc":"勃氏粘度", **GROUPS["质量指标"]}
        render_model(req, labels, pool)
        st.markdown("**提交参数 JSON**")
        st.json(call, expanded=False)
        st.download_button("下载本单工具调用 JSON", json.dumps(call, ensure_ascii=False, indent=2),
                           "blend-call.json", "application/json", on_click="ignore")

    if req.parse_errors:
        st.error("；".join(req.parse_errors))
    if st.button("开始计算", key="start_solve", type="primary", disabled=bool(req.parse_errors)):
        with st.spinner("正在校验约束并求解配方 · 整单计算预算 20 秒…", show_time=True):
            report = run_with_live_progress(solve_call, pool, call)
        st.session_state.update(
            last_report=report, last_req=req, last_req_sig=req.to_dict(),
            selected_sol_id=report.solutions[0].solution_id if report.is_strictly_feasible else None,
            multi_plan_excel_bytes=None,
        )
        _go_to_step(4)

else:
    if not current_result:
        _go_to_step(3 if pool else 1)
    bar1, bar2 = st.columns(2)
    if bar1.button("修改配料条件", key="edit_conditions", width="stretch"):
        _go_to_step(2)
    if bar2.button("重新计算", width="stretch"):
        _go_to_step(3)

    if capacity_mode:
        render_capacity_result(cap_call, saved_capacity[1])
        st.stop()
    report = st.session_state["last_report"]
    if report.is_strictly_feasible and report.solutions and not st.session_state.get("multi_plan_excel_bytes"):
        data = export_multi_plan_excel(req, pool, report, max_sheets=MAX_DEMO_PLANS)
        st.session_state["multi_plan_excel_bytes"] = data
        st.session_state["demo_output_saved"] = False
        tmp_path = None
        try:
            with NamedTemporaryFile(dir=os.path.dirname(DEFAULT_DEMO_OUTPUT_EXCEL), suffix=".xlsx", delete=False) as tmp:
                tmp_path = tmp.name
                tmp.write(data)
            os.replace(tmp_path, DEFAULT_DEMO_OUTPUT_EXCEL)
            tmp_path = None
            st.session_state["demo_output_saved"] = True
        except OSError:
            # 下载使用本次结果的字节，不受本地同名文件占用影响。
            pass
        finally:
            if tmp_path:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # 1. 结果状态总览横幅（工程化、清晰、无不自信表述）
    if report.pipeline_status == "STRICT_FEASIBLE":
        top_sol = next((sol for sol in report.solutions if sol.solution_id == st.session_state["selected_sol_id"]), report.solutions[0])
        result_label = "已确认唯一可行配方" if report.search_completeness == "PROVEN_UNIQUE" else f"已找到 **{len(report.solutions)}** 套可行配方"
        st.success(f"✅ {result_label} · 用时 **{report.total_elapsed_ms / 1000:.1f} 秒**")
        demo_kg = sum(item.used_kg for item in top_sol.items if item.is_reconstructed_demo)
        weights = top_sol.lot_weights_kg.values()
        low, high = min(weights), max(weights)
        limit_note = f"（上限 {req.max_weight_spread_kg:,} kg）" if req.max_weight_spread_kg is not None else ""
        st.write(f"当前方案 · 最重 {high:,} kg − 最轻 {low:,} kg = **{high-low:,} kg**{limit_note}"
                 f" · 总投料 {top_sol.total_kg:,} kg · 演示料 {demo_kg:,} kg")
        if top_sol.issuance_block_reasons:
            st.caption("质检复核项 · " + "；".join(top_sol.issuance_block_reasons))
        m1, m2, m3, m4 = st.columns(4)
        bloom_note = "未设置冻力目标" if "bloom" in req.disabled_quality else f"距目标中心 {top_sol.bloom_dev:+.2f} g"
        visc_note = "未设置粘度目标" if "visc" in req.disabled_quality else f"距目标中心 {top_sol.visc_dev:+.3f} mPa·s"
        m3.markdown(
            f"""<div class="kpi-card"><div class="kpi-label">所选方案预测冻力</div>
            <div class="kpi-value">{top_sol.effective_bloom:.2f} g</div>
            <div class="kpi-sub">{bloom_note}</div></div>""",
            unsafe_allow_html=True,
        )
        m4.markdown(
            f"""<div class="kpi-card" style="border-top-color:#0284c7;"><div class="kpi-label">所选方案勃氏粘度</div>
            <div class="kpi-value">{top_sol.effective_visc:.3f}</div>
            <div class="kpi-sub">{visc_note}</div></div>""",
            unsafe_allow_html=True,
        )
        m1.markdown(
            f"""<div class="kpi-card" style="border-top-color:#287B76;"><div class="kpi-label">入选批次最大投料差</div>
            <div class="kpi-value">{high-low:,} kg</div>
            <div class="kpi-sub">最轻 {low:,} kg · 最重 {high:,} kg</div></div>""",
            unsafe_allow_html=True,
        )
        m2.markdown(
            f"""<div class="kpi-card" style="border-top-color:#496D8C;"><div class="kpi-label">入选半成品</div>
            <div class="kpi-value">{top_sol.batch_count} 批</div>
            <div class="kpi-sub">共 {len({item.source for item in top_sol.items})} 种皮种 · {top_sol.total_kg:,} kg</div></div>""",
            unsafe_allow_html=True,
        )
        st.markdown("<div style='height:14px;'></div>", unsafe_allow_html=True)

    elif report.pipeline_status == "INFEASIBLE_ELASTIC":
        st.warning(
            f"🔧 **当前条件下无可行配方**（耗时 **{report.total_elapsed_ms:.0f} ms** · 未生成生产指令）。"
            f"下方列出冲突条件和可试算的调整。"
        )
        with st.container(border=True):
            st.markdown("#### 🎯 可调整的条件")
            for msg in report.conflict_summary:
                st.markdown(f"- {msg}")
    elif report.pipeline_status == "TIMEOUT_UNKNOWN":
        st.warning(f"⏱️ **本次限时未找到配方**（耗时 **{report.total_elapsed_ms:.0f} ms**）。这不代表物料无解，建议返回调整条件或稍后重试。")
        with st.container(border=True):
            for err in report.blocking_errors:
                st.markdown(f"- {err}")

    else:
        headline_err = {
            "INVALID_INPUT": "请先修正输入，求解尚未开始",
            "INFEASIBLE_HARD_PHYSICAL": "当前条件下无可行配方",
            "SOLVER_ERROR": "求解未完成，请检查系统状态后重试",
            "INFEASIBLE_DIAGNOSIS_INCOMPLETE": "原条件已证无解，调整条件尚待算出",
        }.get(report.pipeline_status, "订单参数或库存校验未通过")
        st.error(f"⚙️ **{headline_err}**（耗时 **{report.total_elapsed_ms:.0f} ms** · 未生成生产指令）")
        with st.container(border=True):
            for err in dict.fromkeys([*report.blocking_errors, *report.conflict_summary]):
                st.markdown(f"- {err}")
    if report.is_strictly_feasible and len(report.strategy_runs) > 1:
        solutions_by_id = {sol.solution_id: (index, sol) for index, sol in enumerate(report.solutions, 1)}
        rows = []
        for run in report.strategy_runs:
            if run.solution_id not in solutions_by_id:
                continue
            index, candidate = solutions_by_id[run.solution_id]
            amounts = sorted(candidate.lot_weights_kg.values())
            rows.append({"策略": STRATEGY_LABELS[run.strategy_code], "方案": index,
                         "皮种数": len({it.source for it in candidate.items}), "批次数": candidate.batch_count,
                         "各批投料 (kg)": " / ".join(map(str, amounts)), "最大相差 (kg)": amounts[-1]-amounts[0]})
        if rows:
            st.markdown("#### 同一订单的选材对照")
            st.dataframe(rows, hide_index=True, width="stretch")
    render_replay(report.to_agent_dict())
    _show_relaxations(report)
    _render_agent_result(report)

    # 诊断报告与可行方案使用不同的展示区域。
    if not report.is_strictly_feasible or not report.solutions:
        diag_excel = export_multi_plan_excel(req, pool, report, output_path=None, max_sheets=1)
        c_d1, c_d2 = st.columns([1.4, 2.0])
        with c_d1:
            st.download_button(
                label="📥 导出约束诊断报告 Excel",
                data=diag_excel,
                file_name=f"福宁浦约束诊断报告_{req.batch_no}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )
        st.stop()

    # 2. 当前方案排序展示区（支持最多 5 套方案清晰分排展示，保证大字号无挤压）
    st.subheader(f"计算结果（{len(report.solutions)} 套）")
    st.caption(f"本次找到 {report.candidate_count} 个不同候选。{report.ranking_policy}")
    strategies = req.preferred_strategies or [req.preferred_strategy]
    st.caption("所选策略 · " + "、".join(STRATEGY_LABELS.get(strategy, strategy) for strategy in strategies))
    if not st.session_state.get("demo_output_saved"):
        st.info("本地搭配表未更新，可直接下载本次结果。")

    ids = [solution.solution_id for solution in report.solutions]
    active_plan_idx = ids.index(top_sol.solution_id)
    sol_active = top_sol
    for start in range(0, len(ids), 3):
        for offset, column in enumerate(st.columns(3)):
            index = start + offset
            if index >= len(ids):
                break
            sol = report.solutions[index]
            with column.container(border=True):
                st.button(f"方案 {index+1} · {sol.strategy_name.split('·')[-1].strip()}",
                          key=f"select_plan_{index+1}", width="stretch",
                          type="primary" if index == active_plan_idx else "secondary",
                          on_click=st.session_state.update, args=({"selected_sol_id": sol.solution_id},))
                if "min_pieces" in sol.matched_strategies or "min_partial_batches" in sol.matched_strategies or sol.strategy_code in ("min_pieces", "min_partial_batches"):
                    partial = sol.partial_batch_count
                    st.caption(f"领用 {sol.total_pieces} 件 · 领后有余量 {partial} 批")
                st.write(f"{sol.total_kg:,} kg · {sol.batch_count} 批 · {sol.effective_bloom:.1f} g · {sol.effective_visc:.2f} mPa·s")
                scope = "备选空间 · " if sol.objective_scope == "DIVERSE_CANDIDATE_REGION" else ""
                amounts = sol.lot_weights_kg.values()
                st.caption(scope + f"{len({it.source for it in sol.items})} 种皮种 · 批间最大相差 {max(amounts)-min(amounts):,} kg")
    st.markdown(f"#### 当前查看 · 方案 {active_plan_idx+1}")
    dl_col = st.container()
    multi_excel_bytes = st.session_state["multi_plan_excel_bytes"]
    with dl_col:
        st.markdown("<div style='height:18px;'></div>", unsafe_allow_html=True)
        st.download_button(
            label=f"📥 下载产物搭配 Excel（{len(report.solutions)} 个方案 Sheet）",
            data=multi_excel_bytes,
            file_name="产物搭配方案输出.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True,
        )

    # 排序对比明细表
    with st.expander("📊 展开多方案排序指标横向对照表", expanded=False):
        rank_rows = []
        for idx_r, s in enumerate(report.solutions, 1):
            rank_rows.append({
                "推荐排序": f"第 {idx_r} 位",
                "方案策略": s.strategy_name,
                **{STRATEGY_LABELS[mode] + " · 排序值": score for mode, score in s.ranking_objectives.items()},
                "预测冻力(g)": round(s.effective_bloom, 2),
                "冻力偏差(g)": "—" if "bloom" in req.disabled_quality else f"{s.bloom_dev:+.2f}",
                "勃氏粘度": round(s.effective_visc, 3),
                "粘度偏差": "—" if "visc" in req.disabled_quality else f"{s.visc_dev:+.3f}",
                "总重(kg)": s.total_kg,
                "入选半成品批数": s.batch_count,
                "入选皮种数": len({it.source for it in s.items}),
                "批间最大投料差(kg)": max(s.lot_weights_kg.values()) - min(s.lot_weights_kg.values()),
                "冻力极差(g)": round(s.bloom_spread, 1),
                "450nm(%)": round(s.weighted_trans_450, 1),
                "620nm(%)": round(s.weighted_trans_620, 1),
                "平均库龄(天)": round(s.avg_age_days, 1),
                "求解耗时(ms)": round(s.solve_time_ms, 0),
            })
        st.dataframe(pd.DataFrame(rank_rows), use_container_width=True, hide_index=True)

    st.markdown("<div style='height:8px;'></div>", unsafe_allow_html=True)

    tab1, tab2, tab4 = st.tabs([
        "📊 方案组成与图表",
        "🎯 理化指标达标",
        "🖨️ 车间生产指令单",
    ])

    with tab1:
        _render_composition_visuals(pool, req, sol_active)

    with tab2:
        st.markdown(f"#### 🎯 排序第 {active_plan_idx + 1} 位【{sol_active.strategy_name}】全项理化指标核验")
        qa_cols = st.columns(4)
        for idx_q, qc in enumerate(sol_active.qa_checks):
            if qc.status == "GREEN":
                bd, bg, badge, sub_col = "#10b981", "#ecfdf5", "✅ 达标", "#047857"
            elif qc.status == "YELLOW":
                bd, bg, badge, sub_col = "#f59e0b", "#fffbeb", "ℹ️ 质检项说明", "#b45309"
            else:
                bd, bg, badge, sub_col = "#ef4444", "#fef2f2", "⚠️ 超限", "#b91c1c"
            with qa_cols[idx_q % 4]:
                st.markdown(
                    f"""
                    <div style="border-left:5px solid {bd}; background:{bg}; padding:14px 16px; border-radius:10px; margin-bottom:12px;">
                        <div style="font-size:14px; font-weight:700; color:#475569;">{badge} · {qc.metric_name}</div>
                        <div style="font-size:26px; font-weight:800; color:#0f172a; margin:4px 0;">
                            {qc.predicted_value:.8g} <span style="font-size:14px; font-weight:600; color:#64748b;">{qc.unit}</span>
                        </div>
                        <div style="font-size:13px; color:#334155;">标准：{qc.rule_desc}</div>
                        <div style="font-size:13px; font-weight:700; color:{sub_col}; margin-top:2px;">{qc.margin_desc}</div>
                    </div>
                    """,
                    unsafe_allow_html=True,
                )

        st.markdown("#### 单侧质量限值的相对余量")
        bounds = {
            "trans_450": (req.trans_450_min, 1), "trans_620": (req.trans_620_min, 1),
            "moisture": (req.moisture_max, -1), "color": (req.color_max, -1),
            "black": (req.black_max, -1), "fiber": (req.fiber_max, -1),
            "cond": (req.cond_max, -1), "visc_drop": (req.visc_drop_max, -1),
            "so2": (req.so2_max, -1), "chromium": (req.chromium_max, -1),
            "bloom_spread": (req.bloom_spread_max, -1),
        }
        margins = []
        for qc in sol_active.qa_checks:
            if qc.metric_key in bounds:
                limit, direction = bounds[qc.metric_key]
                if limit > 0:
                    margin = direction * (qc.predicted_value - limit) * 100 / limit
                    evidence = "含估算值" if qc.evidence_status == "INCLUDES_ESTIMATES" else "来自检验记录"
                    margins.append((margin, qc.metric_name, qc.predicted_value, limit, qc.unit, qc.status, evidence))
        if margins:
            margins.sort()
            fig_qa = go.Figure(go.Bar(
                x=[v[0] for v in margins], y=[v[1] for v in margins], orientation="h",
                marker_color=[{"RED":"#B8593B", "YELLOW":"#AD7C2D", "GREEN":"#287B76"}[v[5]] for v in margins],
                customdata=[[v[2],v[3],v[4],v[6]] for v in margins],
                hovertemplate="%{y}<br>预测 %{customdata[0]:.8g} %{customdata[2]}<br>限值 %{customdata[1]} %{customdata[2]}<br>余量 %{x:.2f}% · %{customdata[3]}<extra></extra>"))
            fig_qa.update_layout(height=max(360, 37*len(margins)+95), xaxis_title="相对限值的余量 (%)",
                                 yaxis=dict(autorange="reversed", automargin=True), plot_bgcolor="#FCFDFC",
                                 margin=dict(l=30,r=24,t=16,b=48))
            st.caption("下限使用（预测值 − 下限）÷ 下限，上限使用（上限 − 预测值）÷ 上限。零表示贴线。图中仅含已启用且限值为正的单侧指标。")
            st.plotly_chart(fig_qa, width="stretch", key="recipe_margin_chart")

    with tab4:
        trs = "".join(
            f"<tr><td><b>{escape(it.batch_id)}</b> {escape(it.storage_unit_id)}</td><td>{escape(it.qty_display)}</td><td style='text-align:center;'>{it.pieces_count}</td>"
            f"<td style='text-align:center;'>{int(round(it.bloom))}</td><td style='text-align:center;'>{it.viscosity:.2f}</td>"
            f"<td>{escape(it.order_remark)}</td></tr>"
            for it in sol_active.items
        )
        mesh_options = dict.fromkeys(["8目", "20目", "30目", "40目", "50目", "60目", req.mesh_size])
        bag_options = dict.fromkeys(["常规外袋", "白纸袋", "英文袋", "常规吨袋", "空白吨袋", "益心专用袋", "仙乐专用袋", req.bag_type])
        mesh_html = "，".join(f"{'☑' if value == req.mesh_size else '□'}{escape(value)}" for value in mesh_options)
        bag_html = "，".join(f"{'☑' if value == req.bag_type else '□'}{escape(value)}" for value in bag_options)

        if report.is_strictly_feasible and sol_active.can_issue_order:
            st.markdown(f"#### 🖨️ 标准《明胶批包装（配制、混合）生产指令》(`NO:RSOP-MD-014A2`)")
            doc_title = "明胶批包装（配制、混合）生产指令"
            doc_code = f"NO:RSOP-MD-014A2 ｜ 方案编号:{sol_active.solution_id}"
        else:
            st.markdown(f"#### 📋 配方领料组成预览（配方预览 · 未生成正式生产指令）")
            doc_title = "明胶混配领料组成预览表（配方预览）"
            doc_code = f"未生成正式生产指令 ｜ 方案编号:{sol_active.solution_id}"

        st.markdown(
            f"""
            <div class="rsop-box">
                <div style="text-align:center; font-size:20px; font-weight:bold;">福建省福宁浦生物科技有限公司</div>
                <div style="text-align:center; font-size:24px; font-weight:bold; margin:6px 0;">{doc_title}</div>
                <div style="text-align:right; font-size:15px; font-weight:bold;">{doc_code}</div>
                <table class="rsop-table">
                <tr><td width="16%"><b>产品名称</b></td><td colspan="5">{escape(req.product_name)}</td></tr>
                    <tr>
                    <td><b>产品规格</b></td><td><b>{escape(req.spec)}</b></td>
                    <td><b>批 号</b></td><td><b>{escape(req.batch_no)}</b></td>
                        <td><b>生产日期</b></td><td>{escape(req.prod_date)}</td>
                    </tr>
                    <tr>
                        <td><b>包装规格</b></td><td>{escape(req.pack_spec)}</td>
                        <td><b>批 量</b></td><td colspan="3">目标 {req.target_weight_kg:,} kg；实投 {sol_active.total_kg:,} kg</td>
                    </tr>
                    <tr><td colspan="6" style="text-align:center; font-weight:bold; background:#f8fafc; font-size:17px;">配 料 计 算 量</td></tr>
                    <tr><th>半成品批号</th><th>数量 / Kg</th><th>领用数 / 件</th><th>冻力 / g</th><th>粘度 / mPa·s</th><th>车间整拿与拆包指引</th></tr>
                    {trs}
                    <tr style="font-weight:bold; background:#eff6ff;">
                        <td>合计 / 加权指标</td><td>{sol_active.total_kg:,}</td>
                        <td style="text-align:center;">{sol_active.total_pieces}</td>
                        <td style="text-align:center;">{sol_active.effective_bloom:.1f}</td>
                        <td style="text-align:center;">{sol_active.effective_visc:.2f}</td>
                        <td>共拆零 {sol_active.split_bag_count} 袋 ｜ 策略：{sol_active.strategy_name}</td>
                    </tr>
                    <tr><td><b>颗粒目数</b></td><td colspan="5">{mesh_html}，□____目</td></tr>
                    <tr><td><b>包装袋</b></td><td colspan="5">{bag_html}，□________袋</td></tr>
                    <tr><td><b>备注：</b></td><td colspan="5">{escape(req.order_note)}</td></tr>
                </table>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if not sol_active.can_issue_order and sol_active.issuance_block_reasons:
            with st.expander("查看当前方案未触发正式签发的质量数据明细", expanded=False):
                for br in sol_active.issuance_block_reasons:
                    st.markdown(f"- {br}")
