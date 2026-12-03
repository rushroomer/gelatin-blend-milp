r"""
福宁浦生物科技 — 明胶混配配方智能推荐系统 (工程演示版)
启动方式：
  .\.venv\Scripts\python.exe -m streamlit run app.py
"""
from __future__ import annotations

from dataclasses import replace
from decimal import Decimal, ROUND_CEILING
import json
import os
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import List
from zipfile import BadZipFile

import plotly.graph_objects as go
import streamlit as st
from openpyxl.utils.exceptions import InvalidFileException

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.data_loader import (
    DEFAULT_MIN_USE_KG,
    SPEC_KNOWLEDGE_BASE,
    BatchItem,
    BlendRequest,
    compute_inventory_snapshot_hash,
    load_inventory_pool,
)
from src.agent_tools import SELECT, build_order_request, make_solve_call
from src.desktop_deadline import solve_desktop_order
from src.capacity_view import capacity_input, render_capacity_limits, render_capacity_review, render_capacity_result
from src.excel_io import export_multi_plan_excel
from src.production_form import export_simulated_production_form
from src.history_habits import history_profile
from src.recipe_output import ingredient_rows, quality_rows_for_sheet
from src.recipe_charts import lot_colors, batch_comparison_html, quality_map
from src.milp_engine import OptimizationReport, RecipeSolution
from src.inventory_balance import read_inventory
from src.order_precheck import precheck_order
from src.product_requirements import CUSTOM_SPEC, merge_patches, PATCH_LABELS
from src.style_profile import OBJECTIVES, style_bound
from src import workbench_view as workbench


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
        max-width: 1280px;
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

    </style>
    """,
    unsafe_allow_html=True,
)


# ============================================================================
# 常量与五候选预设库（默认读取轻量化《演示用半成品库存表.xlsx》，不读取 18MB 历史大表）
# ============================================================================
MAX_DEMO_PLANS = 10
DEFAULT_DEMO_OUTPUT_EXCEL = os.path.join(os.environ.get("FACTORY_DEMO_OUTPUT_DIR", ROOT_DIR), "产物搭配方案输出.xlsx")
def _render_agent_result(report: OptimizationReport) -> None:
    payload = report.to_agent_dict()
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
METRICS = {"bloom": ("冻力", "g"), "visc": ("粘度", "mPa·s")}
TRIAL_DIR = Path(ROOT_DIR) / "演示交付" / "历史订单试算"
TRIAL_STOCK = TRIAL_DIR / "历史订单2204116_候选库存.xlsx"
TRIAL_CALL = TRIAL_DIR / "历史订单2204116_工具调用.json"
BATCH_LIMITS = {
    "min_use_kg": ("每个批号最低投料（kg）", 0),
    "min_batches": ("最少使用几批", 1),
    "max_batches": ("最多使用几批", 1),
    "max_weight_spread_kg": ("两批投料最多相差多少 kg", 0),
}


def _load_spec(spec):
    state = st.session_state
    state["cfg_spec"] = spec
    for metric in METRICS:
        for suffix in ("min", "target", "max"):
            field = f"{metric}_{suffix}"
            state["cfg_"+field] = SPEC_KNOWLEDGE_BASE.get(spec, {}).get(field)


def _show_relaxations(report):
    editable = set(BATCH_LIMITS) | {"target_weight_kg", "weight_overflow_kg"}
    for metric in METRICS:
        if st.session_state["cfg_use_"+metric]:
            editable.update(metric+"_"+s for s in ("min","max","target"))
    choices = [v for v in report.relax_suggestions if v.patch_params and set(v.patch_params) <= editable]
    if not choices:
        return
    st.markdown("#### 调整订单再试算")
    for index, suggestion in enumerate(choices, 1):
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
                for key, value in suggestion.patch_params.items():
                    st.session_state["cfg_" + key] = value
                _go_to_step(3)


def _empty_order():
    _load_spec("220BL")
    st.session_state.update(**workbench.base_state(), cfg_target_weight_kg=10000, cfg_plan_limit=4, cfg_min_mode="订单重量百分比", cfg_min_pct=10.0, cfg_bloom_mode="手填上下限", cfg_visc_mode="手填上下限", cfg_bloom_pct=1.0, cfg_visc_pct=1.0, cfg_bloom_abs=1.0, cfg_visc_abs=.05, task_mode=ORDER_MODE, trial_metadata={},
                            cfg_use_bloom=True, cfg_use_visc=True, cfg_history_enabled=True,
                            cfg_capacity_runs=None, cfg_capacity_min=1, cfg_capacity_max=None,
                            cfg_min_use_kg=DEFAULT_MIN_USE_KG, cfg_min_batches=None, cfg_max_batches=None, cfg_max_weight_spread_kg=None,
                            cfg_attributes={}, cfg_workshop={"single_source":True,"fifo":True,"bloom_gap":100.,"visc_gap":3.}, cfg_weight_overflow_kg=25, capacity_result=None, solve_now=False,
                            last_report=None, last_req_sig=None, selected_sol_id=None)


def _ensure_initialized() -> None:
    st.session_state.setdefault("cfg_min_use_kg", DEFAULT_MIN_USE_KG)
    if "cfg_use_bloom" not in st.session_state:
        _empty_order()
        st.session_state.setdefault("pool", [])
        st.session_state.setdefault("inventory_file_name", None)
        st.session_state["wizard_step"] = 2 if st.session_state["pool"] else 1


def _read_uploaded_inventory() -> None:
    state = st.session_state
    upload = state.get("wiz_upload")
    if upload is None:
        state.update(pool=[], inventory_file_name=None, inventory_bytes=None, inventory_upload_error=None,
                     upload_checks=[], wizard_step=1, solve_now=False, balance_export=None)
        return
    checks = []
    try:
        raw = upload.getvalue()
        pool = read_inventory(raw, upload.name, checks)
    except (ValueError, OSError, BadZipFile, InvalidFileException, KeyError, SyntaxError, EOFError) as exc:
        state["inventory_upload_error"] = str(exc) if isinstance(exc, ValueError) else "无法读取此库存文件，请核对格式。"
        return
    state.update(pool=pool, inventory_file_name=upload.name, inventory_bytes=raw, inventory_upload_error=None,
                 wizard_step=2 if pool else 1, upload_checks=checks, solve_now=False, balance_export=None)


def _load_example():
    data_dir = Path(ROOT_DIR) / "src"
    stock = (data_dir / "example_inventory.csv").read_bytes()
    sample = json.loads((data_dir / "example_order.json").read_text(encoding="utf-8"))["order"]
    _empty_order()
    st.session_state["cfg_workshop"]={}
    st.session_state["cfg_attributes"]=None
    _load_spec(sample["spec"])
    state = st.session_state
    for metric in METRICS:
        for part in ("min", "target", "max"):
            field = f"{metric}_{part}"
            state["cfg_" + field] = sample.get(field)
    state.update(pool=read_inventory(stock, "演示库存 A.csv"), inventory_file_name="演示库存 A.csv",
                 inventory_bytes=stock, inventory_upload_error=None, cfg_target_weight_kg=sample["target_weight_kg"],
                 cfg_weight_overflow_kg=sample.get("weight_overflow_kg",0), cfg_min_mode="固定重量", cfg_min_use_kg=sample["min_use_kg"], cfg_history_enabled=False, wizard_step=3, solve_now=True)


def _load_historical_order():
    args = json.loads(TRIAL_CALL.read_text(encoding="utf-8"))["arguments"]
    pool = load_inventory_pool(TRIAL_STOCK)
    if compute_inventory_snapshot_hash(pool) != args["inventory_snapshot_hash"]:
        st.session_state["inventory_upload_error"] = "历史样本与订单版本不一致，请重新解压演示包。"
        return
    order = args["order"]
    _empty_order()
    st.session_state["cfg_workshop"]={}
    st.session_state["cfg_attributes"]=None
    _load_spec(order["spec"])
    state = st.session_state
    for field in ("target_weight_kg", "weight_overflow_kg", "min_use_kg",
                  *(f"{key}_{part}" for key in METRICS for part in ("min","target","max"))):
        state["cfg_"+field] = order[field]
    state.update(pool=pool, inventory_file_name=TRIAL_STOCK.name, inventory_bytes=TRIAL_STOCK.read_bytes(), inventory_upload_error=None,
                 cfg_min_mode="固定重量", cfg_plan_limit=args["max_solutions"], cfg_history_enabled=order["use_history_preference"],
                 trial_metadata={k:order[k] for k in ("allowed_sources","batch_no","prod_date","pack_spec",
                                                        "bag_type","mix_hours","order_note","preferred_strategy")},
                 wizard_step=2)


def _render_upload(pool: List[BatchItem]) -> None:
    st.subheader("半成品库存")
    st.file_uploader(
        "上传半成品库存（Excel 或 CSV）", type=["xlsx", "csv"], accept_multiple_files=False,
        key="wiz_upload", on_change=_read_uploaded_inventory,
        help="只读取第一张工作表，请将半成品库存放在最左侧。",
    )
    if pool:
        def clear_inventory():
            st.session_state.pop("wiz_upload", None)
            _read_uploaded_inventory()
        st.button("清空当前库存", key="clear_inventory", on_click=clear_inventory)
    if st.session_state.get("inventory_upload_error"):
        st.error(st.session_state["inventory_upload_error"])
        sample_path = Path(ROOT_DIR) / "演示用半成品库存表.xlsx"
        if sample_path.is_file():
            st.download_button("下载库存模板", sample_path.read_bytes(), sample_path.name, on_click="ignore")
        if pool: st.caption("继续使用上一次成功加载的库存及订单要求。")
    if not pool:
        st.button("用内置库存生成示例配方", key="quick_example", type="primary", on_click=_load_example)
        if TRIAL_STOCK.is_file() and TRIAL_CALL.is_file():
            st.button("试算历史订单 · 160BL 纯牛皮 10 吨", key="load_historical_order", on_click=_load_historical_order)
        comparison = TRIAL_DIR / "五张订单_MILP自由配料对照.xlsx"
        if comparison.is_file():
            st.download_button("查看五张历史订单的自由配料对照", comparison.read_bytes(), comparison.name,
                               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", on_click="ignore")
        return
    st.success(f"{st.session_state['inventory_file_name']} · {len(pool)} 条库存 · 共 {sum(b.stock_kg for b in pool):,} kg")
    with st.expander("核对库存明细"):
        st.caption(f"库存快照 {compute_inventory_snapshot_hash(pool)} · {len({b.batch_id for b in pool})} 个批号")
        st.dataframe([{"批号": b.batch_id, "皮种": b.source, "结余 (kg)": b.stock_kg,
                       "冻力 (g)": b.bloom, "粘度 (mPa·s)": b.viscosity,
                       "袋重核对": b.bag_mismatch_note or ("需核对" if b.bag_mismatch else "一致")}
                      for b in pool], hide_index=True, width="stretch")


def _go_to_step(step: int) -> None:
    st.session_state["wizard_step"] = step
    st.rerun()


def _save_field(field, widget):
    st.session_state["cfg_" + field] = st.session_state[widget]


def _number(panel, label, field, *, low, step, fmt=None, placeholder=None):
    key = "number_" + field
    st.session_state[key] = st.session_state["cfg_" + field]
    panel.number_input(label, min_value=low, step=step, value=None, format=fmt, key=key,
                       placeholder=placeholder, on_change=_save_field, args=(field, key))


def _metric_editor(panel, metric, capacity):
    state = st.session_state
    label, unit = METRICS[metric]
    key = "use_" + metric
    state[key] = state["cfg_" + key]
    if not panel.checkbox(f"{label}（{unit}）", key=key, on_change=_save_field, args=(key, key)):
        return
    step, fmt = (.01, "%.2f") if metric == "bloom" else (.0001, "%.4f")
    mode = workbench.state_field(panel, "selectbox", "允许误差", "cfg_"+metric+"_mode",
                                 options=["手填上下限","目标 ± 百分比","目标 ± 数值"])
    if mode != "手填上下限":
        _number(panel, "目标"+label, metric+"_target", low=0., step=step, fmt=fmt)
        percent = mode == "目标 ± 百分比"
        _number(panel, "允许误差（%）" if percent else f"允许误差（{unit}）",
                metric+("_pct" if percent else "_abs"), low=0., step=.1 if percent else step)
        bounds = _metric_bounds(state, metric)
        if bounds[0] is not None:
            panel.caption(f"允许范围 {bounds[0]:g} 至 {bounds[2]:g} {unit}")
        return
    cols = panel.columns(2 if capacity else 3)
    names = [("min", "最低"), ("max", "最高")]
    if not capacity:
        names.insert(1, ("target", "目标（可留空）"))
    for col, (suffix, title) in zip(cols, names):
        _number(col, title, metric+"_"+suffix, low=0., step=step, fmt=fmt,
                placeholder="仅看范围" if suffix == "target" else "请填写")


def _render_target():
    _number(st, "订单重量（kg）", "target_weight_kg", low=1, step=1, placeholder="填写投料重量")


def _metric_bounds(state, metric):
    target = state["cfg_"+metric+"_target"]
    mode = state["cfg_"+metric+"_mode"]
    if mode == "手填上下限":
        return state["cfg_"+metric+"_min"], target, state["cfg_"+metric+"_max"]
    pct = mode == "目标 ± 百分比"
    error = state["cfg_"+metric+("_pct" if pct else "_abs")]
    if target is None or error is None:
        return None, None, None
    delta = target * error / 100 if pct else error
    return max(0., round(target-delta,10)), target, round(target+delta,10)


def _order_fields(capacity):
    state = st.session_state
    values = {"recipe_only": True, "spec": state["cfg_spec"]}
    metadata = state.get("trial_metadata", {})
    if metadata:
        values.update({k:v for k,v in metadata.items() if not capacity or k=="allowed_sources"})
    if state["cfg_sources"]:
        values["allowed_sources"] = state["cfg_sources"]
    for field, key in (("locked_batches","cfg_locked"),("excluded_batches","cfg_excluded")):
        if state[key]: values[field] = state[key]
    if state["cfg_brief"]:
        values["product_brief"] = dict(state["cfg_brief"])
    style = {k:v for k,v in state["cfg_style"].items() if v and not (capacity and k in ("objectives","preferred_storage_units"))}
    for key in ("safety_margin","headroom","incompatible_sources"):
        style.pop(key,None)
    if style: values["style_profile"] = style
    if not capacity:
        if state["cfg_order_id"]: values["batch_no"] = state["cfg_order_id"]
        if state["cfg_notes"]: values["order_note"] = state["cfg_notes"]
    if not capacity:
        values.update(target_weight_kg=state["cfg_target_weight_kg"], weight_overflow_kg=state["cfg_weight_overflow_kg"] or 0,
                      use_history_preference=bool(state["cfg_history_enabled"] and history_profile(state["cfg_spec"], state["cfg_target_weight_kg"])))
    for metric in METRICS:
        if state["cfg_use_"+metric]:
            for suffix, value in zip(("min","target","max"), _metric_bounds(state,metric)):
                if value is not None and (not capacity or suffix != "target"):
                    values[metric+"_"+suffix] = value
    for field in BATCH_LIMITS:
        if state["cfg_"+field] is not None:
            values[field] = state["cfg_"+field]
    if not capacity and state["cfg_min_mode"] == "订单重量百分比":
        kg = Decimal(str(state["cfg_target_weight_kg"] or 0))
        pct = Decimal(str(state["cfg_min_pct"] or 0))
        values["min_use_kg"] = int((kg*pct/100).to_integral_value(rounding=ROUND_CEILING))
    if not capacity and state.get("cfg_attributes") is not None:
        values["attributes"]=dict(state["cfg_attributes"])
    if not capacity and state.get("cfg_workshop"):
        values["workshop"]=dict(state["cfg_workshop"])
        values["target_weight_kg"]=(values["target_weight_kg"] or 0)+int(values["workshop"].get("grinding",0))
        if not history_profile(values["spec"],values["target_weight_kg"]): values["use_history_preference"]=False
    return values


def _effective_fields(capacity):
    patches = [p for p in st.session_state["cfg_patches"] if p["key"] != "budget"]
    if capacity:
        patches = [p for p in patches if p["key"] not in ("max_solutions","budget","preferred_storage")]
    return merge_patches(_order_fields(capacity), patches, st.session_state["pool"],
                         st.session_state["cfg_plan_limit"], 60)


def _build_current_request(pool, *, capacity=False):
    values, _, _, patch_errors = _effective_fields(capacity)
    if capacity:
        values.update(target_weight_kg=1, preferred_strategy="feasible_only")
    request = build_order_request(values, pool)
    request.parse_errors.extend(patch_errors)
    for metric, (label, _) in METRICS.items():
        if not st.session_state["cfg_use_"+metric]:
            continue
        lower, upper = values.get(metric+"_min"), values.get(metric+"_max")
        target = values.get(metric+"_target")
        if lower is None and upper is None and target is None:
            request.parse_errors.append(f"请填写{label}的下限、上限或目标，或取消该指标。")
        elif lower is not None and upper is not None and lower > upper:
            request.parse_errors.append(f"{label}的下限不能大于上限。")
        elif target is not None and ((lower is not None and target < lower) or (upper is not None and target > upper)):
            request.parse_errors.append(f"{label}目标应位于所填范围内，或留空仅按范围计算。")
    if request.min_batches > request.max_batches:
        request.parse_errors.append("最少使用批数不能超过最多使用批数。")
    if not capacity and request.target_weight_kg + request.weight_overflow_kg < request.min_use_kg:
        request.parse_errors.append(f"本单总量低于单批最低投料 {request.min_use_kg:,} kg，可在选材限制中调整。")
    return request


def _render_composition_visuals(pool: List[BatchItem], req: BlendRequest, sol: RecipeSolution) -> None:
    """Show composition at lot level and measurements at inventory-unit level."""
    ranked = sorted(sol.lot_weights_kg.items(), key=lambda pair: (-pair[1], pair[0]))
    labels = [lot for lot, _ in ranked]
    amounts = [kg for _, kg in ranked]
    st.markdown("#### 各批实际投料量")
    st.caption(f"共 {sol.total_kg:,} kg · {len(ranked)} 批 · "
               f"最重 {amounts[0]:,} kg − 最轻 {amounts[-1]:,} kg = {amounts[0]-amounts[-1]:,} kg")
    colors = lot_colors(labels)
    fig_bar = go.Figure(go.Bar(y=labels, x=amounts, orientation="h", marker_color=[colors[lot] for lot in labels],
                               text=[f"{v:,} kg　·　{v/sol.total_kg:.1%}" for v in amounts],
                               textposition="outside", cliponaxis=False,
                               hovertemplate="%{y}<br>%{x:,} kg<extra></extra>"))
    fig_bar.update_layout(height=max(330, 38*len(ranked)+95), plot_bgcolor="#FCFDFC",
                          xaxis=dict(title="投料重量 (kg)", range=[0,amounts[0]*1.26], gridcolor="#E2E9EB"),
                          yaxis=dict(autorange="reversed", type="category", automargin=True),
                          margin=dict(l=30, r=66, t=18, b=46))
    st.plotly_chart(fig_bar, width="stretch", key="recipe_amount_chart")

    axes = [key for key in ("bloom", "visc") if key not in req.disabled_quality]
    if axes:
        st.markdown("#### 入选半成品与订单目标")
        st.caption("圆点表示各批半成品，菱形表示混配结果，绿色区间表示订单要求。")
        st.html(batch_comparison_html(req, sol))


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
live_order, limit, budget, _ = _effective_fields(capacity_mode)
snapshot = compute_inventory_snapshot_hash(pool)
signature = (live_order, snapshot, limit, budget)
preflight = precheck_order(pool, req) if req and not capacity_mode else None
cap_call, cap_problem = capacity_input(pool, req, live_order) if pool and capacity_mode else (None, None)
if capacity_mode:
    saved_capacity = state.get("capacity_result")
    current_result = bool(cap_call and saved_capacity and saved_capacity[0] == cap_call)
else:
    current_result = req is not None and state.get("last_req_sig") == signature
step_titles = ((1, "库存"), (2, "订单要求"), (4, "配方结果"))
requested_step = None

for column, (step, title) in zip(st.columns(3), step_titles):
    if column.button(
        title,
        key=f"jump_step_{step}",
        disabled=(step > 1 and not pool) or (step == 4 and not current_result),
        type="primary" if step == (2 if cur_step == 3 else cur_step) else "secondary",
        width="stretch",
    ):
        requested_step = step

# Save the conditions-page controls before leaving that step.
if cur_step != 2 and requested_step is not None and requested_step != cur_step:
    _go_to_step(requested_step)

if cur_step == 1:
    _render_upload(pool)
    workbench.transfer_ui(_order_fields, _empty_order, _load_spec)
    tutorial = Path(ROOT_DIR) / "演示交付" / "明胶配方新手教程.html"
    if tutorial.is_file():
        st.download_button("观看新手教程 · 下载后打开",tutorial.read_bytes(),tutorial.name,"text/html",on_click="ignore")
    else:
        st.link_button("观看新手教程","https://github.com/rushroomer/gelatin-blend-milp/releases/latest/download/gelatin-blend-demo-guide.html")
    if pool:
        if st.button("下一步 · 填写配料要求", key="open_conditions", type="primary"):
            _go_to_step(2)
elif cur_step == 2:
    st.subheader("订单要求")
    st.caption(f"库存 · {state.inventory_file_name} · {len(pool)} 条")
    if state.get("trial_metadata", {}).get("batch_no") == "2204116":
        st.caption("历史订单 2204116 · " + state["trial_metadata"]["order_note"] +
                   " 初始冻力和粘度取历史配方加权值，各允许 ±1%。")
        brief_path = TRIAL_DIR / "历史订单2204116_试算摘要.json"
        list_path = TRIAL_DIR / "历史订单2204116_七批替换配方.csv"
        if brief_path.is_file() and list_path.is_file():
            with st.expander("查看原单七批配比的试算记录"):
                brief = json.loads(brief_path.read_text(encoding="utf-8"))
                st.caption("原单实投 10,006 kg。按原比例折合 10,000 kg，固定七份用量，最多替换两批。下表为这组固定条件的结果。")
                st.dataframe([{"可选牛皮批数":int(size),"指标容差":tol,"不同配比":row[0],"不同批号组合":row[1]}
                              for size,rows in brief["counts"].items()
                              for tol,row in zip(("精确匹配","±0.5%","±1%"),rows)],
                             hide_index=True,width="stretch")
                st.download_button("下载 ±1% 的全部七批配比", list_path.read_bytes(), list_path.name,
                                   "text/csv", on_click="ignore")
    state["mode_picker"] = state["task_mode"]
    def switch_task():
        state["task_mode"] = state["mode_picker"]
    st.radio("你想计算什么？", [ORDER_MODE, CAPACITY_MODE], horizontal=True, key="mode_picker", on_change=switch_task)
    state["order_spec_picker"] = state["cfg_spec"]
    st.radio("订单规格", [*SPEC_KNOWLEDGE_BASE, CUSTOM_SPEC], horizontal=True, key="order_spec_picker",
                 on_change=lambda: _load_spec(state["order_spec_picker"]))
    st.caption("切换规格会重新填入冻力、粘度的目标和范围，可再按订单修改。")
    if capacity_mode:
        render_capacity_limits()
    else:
        _render_target()
        from src.workshop import editor
        editor(st)
        st.caption("历史 3,099 张订单中，2,514 张计划投料 10,000 kg。")
    if not capacity_mode:
        from src.attributes import editor as attribute_editor
        with st.expander("属性控制台 · 半成品准入与成品加权",expanded=True):
            attribute_editor(st,state,_metric_bounds)
    for panel, metric in zip(st.columns(2), METRICS):
        _metric_editor(panel, metric, capacity_mode)

    problem = cap_problem if capacity_mode else (" ".join(preflight["errors"]) if preflight else None)
    for metric, (label, _) in METRICS.items():
        if state["cfg_use_"+metric] and state["cfg_"+metric+"_mode"]!="手填上下限" and _metric_bounds(state,metric)[0] is None:
            problem = f"请填写{label}目标与允许误差。"
    if problem:
        st.warning(problem)
    if st.button("测算库存可配量" if capacity_mode else "生成配方单", key="solve_order_now", type="primary",
                 disabled=bool(problem) or (not capacity_mode and not ready)):
        state["solve_now"] = True
        _go_to_step(3)
    with st.expander("选材限制与备选配方" if not capacity_mode else "选材限制"):
        st.caption("批数按不同半成品批号计算。投料差比较选中批号里最重和最轻的一批。")
        for col, (field, (label, low)) in zip(st.columns(2) + st.columns(2), BATCH_LIMITS.items()):
            if field == "min_use_kg" and not capacity_mode:
                mode = workbench.state_field(col,"selectbox","单批最低投料方式","cfg_min_mode",
                                             options=["订单重量百分比","固定重量"])
                if mode == "订单重量百分比":
                    workbench.state_field(col,"number_input","占订单重量（%）","cfg_min_pct",min_value=0.,max_value=100.,step=.5)
                    col.caption(f"每个入选批号至少 {_order_fields(False)['min_use_kg']:,} kg")
                    continue
            placeholder = f"默认 {DEFAULT_MIN_USE_KG} kg" if field == "min_use_kg" else "不限"
            _number(col, label, field, low=low, step=1, placeholder=placeholder)
            if field == "min_use_kg":
                col.caption("同一批号分库位领料时合计。填 0 可取消下限。")
        if not capacity_mode:
            left, right = st.columns(2)
            _number(left, "最多允许多投（kg）", "weight_overflow_kg", low=0, step=1)
            state["plan_count"] = state["cfg_plan_limit"]
            right.number_input("最多返回几套备选配方", 1, MAX_DEMO_PLANS, key="plan_count",
                               on_change=_save_field, args=("plan_limit", "plan_count"))
            profile = history_profile(state["cfg_spec"], state["cfg_target_weight_kg"])
            if profile:
                state["history_switch"] = state["cfg_history_enabled"]
                st.checkbox(f"条件相同时参考同规格的 {profile['n']} 张历史配方", key="history_switch",
                            on_change=_save_field, args=("history_enabled", "history_switch"))
    with st.expander("来源与配方偏好"):
        workbench.render_preferences(pool, capacity_mode)
    if not capacity_mode:
        workbench.render_patches(pool)
        workbench.transfer_ui(_order_fields, _empty_order, _load_spec)
    if requested_step == 4 and not current_result:
        _go_to_step(3)
    if requested_step is not None and requested_step != cur_step:
        _go_to_step(requested_step)

    with st.expander("订单工具与重填"):
        review, reset = st.columns(2)
        if review.button("查看订单条件与工具输入", key="review_conditions"):
            _go_to_step(3)
        reset.button("重填订单", key="clear_requirements", on_click=_empty_order)

elif cur_step == 3:
    if capacity_mode:
        render_capacity_review(pool, req, cap_call, cap_problem, _go_to_step)
        st.stop()
    if req is None:
        st.subheader("按订单重量配料")
        st.info("还差订单重量。填写后即可开始计算。")
        _render_target()
        st.caption("历史 3,099 张订单中，2,514 张计划投料 10,000 kg。")
        if st.button("改为测算库存可配量", key="choose_capacity"):
            state["task_mode"] = CAPACITY_MODE
            _go_to_step(2)
        st.stop()
    st.subheader("核对本单条件")
    if req.attributes:
        from src.attributes import summary_rows
        st.dataframe(summary_rows(req.attributes),hide_index=True,width="stretch")

    weight_high = req.target_weight_kg + req.weight_overflow_kg
    weight_low = req.target_weight_kg + (10 if req.workshop and req.target_weight_kg-req.workshop.get("grinding",0)==10000 and req.weight_overflow_kg>=10 else 0)
    metrics = [("投料范围", f"{weight_low:,}–{weight_high:,} kg" if req.weight_overflow_kg else f"{req.target_weight_kg:,} kg")]
    for m,(name,unit) in METRICS.items():
        if m not in req.disabled_quality:
            parts = [f"{sign}{live_order[m+'_'+side]:g}" for side,sign in (("min","≥"),("target","目标 "),("max","≤")) if m+"_"+side in live_order]
            metrics.append((name+"要求", " · ".join(parts)+" "+unit))
    for col, (name, value) in zip(st.columns(len(metrics)), metrics):
        col.metric(name, value)
    priorities = req.style_profile.get("objectives", [])
    sort_labels = ["优先使用指定库位"] if req.style_profile.get("preferred_storage_units") else []
    sort_labels.extend([OBJECTIVES[k] for k in priorities] if priorities else ["目标偏差", "原料成本", "使用批数"])
    st.caption("排序 · " + " → ".join(sort_labels))
    if req.style_profile:
        for m, (label,unit) in METRICS.items():
            if m in req.style_profile.get("headroom",{}) or m in req.style_profile.get("safety_margin",{}):
                st.write(f"{label}有效范围 {style_bound(req,m+'_min'):g} 至 {style_bound(req,m+'_max'):g} {unit}")
        for a,b in req.style_profile.get("incompatible_sources",[]):
            st.write(f"{a} 与 {b} 不可同配。")
    for p in state.cfg_patches:
        st.write(f"「{p['text']}」 · {PATCH_LABELS[p['key']]} {p['value']}")
    st.caption(f"库存快照 {snapshot} · 最多 {limit} 套")
    if req.use_history_preference:
        profile = history_profile(req.spec, req.target_weight_kg)
        st.caption(f"参考 {profile['n']} 单 {req.spec} 历史配方 · 常用 {profile['batches'][1]:g} 批"
                   f" · 批间投料差参考上限 {profile['spread'][2]:,.2f} kg")
    for field, (label, _) in BATCH_LIMITS.items():
        if field == "min_use_kg" and req.min_use_kg:
            st.write(f"每个入选批号至少投料 {req.min_use_kg:,} kg。")
        if field in ("min_batches", "max_batches") and state["cfg_"+field] is not None:
            st.write(f"{label} · {state['cfg_'+field]} 批")
    if req.max_weight_spread_kg is not None:
        st.write(f"入选批号中，最多和最少投料相差不超过 {req.max_weight_spread_kg:,} kg。")
    call = make_solve_call(live_order, snapshot, limit, budget)
    with st.expander("查看算法实际输入"):
        st.json(call, expanded=False)
        st.download_button("下载本单工具调用 JSON", json.dumps(call, ensure_ascii=False, indent=2),
                           "blend-call.json", "application/json", on_click="ignore")

    workbench.render_preflight(preflight)
    blocked = bool(preflight["errors"])
    direct = state.pop("solve_now", False)
    if (st.button("生成配方单", key="start_solve", type="primary", disabled=blocked) or direct) and not blocked:
        with st.spinner(f"正在核对库存并求解配方", show_time=True):
            try:
                report = solve_desktop_order(pool, call)
            except (RuntimeError,ValueError,OSError) as exc:
                st.error(f"本次求解未完成，可核对条件后重试。{exc}")
                st.stop()
        if report.is_strictly_feasible and report.solutions:
            base = {k:v for k,v in live_order.items() if k not in ("style_profile","use_history_preference")}
            scenario_key = json.dumps([snapshot,base],ensure_ascii=False,sort_keys=True)
            scenario_sets = state.setdefault("scenario_sets",{})
            scenario = scenario_sets.setdefault(scenario_key,{})
            label = " → ".join(OBJECTIVES[k] for k in priorities) or "客户优先级"
            for group,words in (("safety_margin","余量"),("headroom","下限富余")):
                for m,v in req.style_profile.get(group,{}).items(): label += f" · {METRICS[m][0]}{words} {v:g}"
            if req.style_profile.get("incompatible_sources"):
                label += " · " + "、".join("/".join(pair) for pair in req.style_profile["incompatible_sources"]) + "隔离"
            if req.style_profile.get("preferred_storage_units"): label += " · 优先指定库位"
            scenario[label] = workbench.comparison_row(req,report.solutions[0],label)
            if len(scenario)>12: scenario.pop(next(iter(scenario)))
            if len(scenario_sets)>8: scenario_sets.pop(next(iter(scenario_sets)))
            state["scenario_key"] = scenario_key
        st.session_state.update(
            last_report=report, last_req=req, last_req_sig=signature,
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
    trial_only = bool(req.workshop and not req.workshop.get("single_source",True))
    production_plans = [] if trial_only else [s for s in report.solutions if len({i.source for i in s.items})==1]

    if production_plans and report.is_strictly_feasible and not st.session_state.get("multi_plan_excel_bytes"):
        data = export_multi_plan_excel(req, pool, replace(report,solutions=production_plans), max_sheets=MAX_DEMO_PLANS)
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
        if len(report.solutions)<limit:
            st.caption(f"本单请求最多 {limit} 套。{report.search_completeness_desc}")
        metrics = [("实际投料", f"{top_sol.total_kg:,} kg"), ("入选批次", f"{top_sol.batch_count} 批")]
        if req.max_weight_spread_kg is not None:
            weights = top_sol.lot_weights_kg.values()
            metrics.append(("批间最大投料差", f"{max(weights)-min(weights):,} kg"))
        if "material_cost" in top_sol.ranking_objectives:
            metrics.append(("预计原料成本", f"¥{top_sol.ranking_objectives['material_cost']:,.2f}"))
        for col, (label, value) in zip(st.columns(len(metrics)), metrics):
            col.metric(label, value)
    elif report.pipeline_status == "INFEASIBLE_ELASTIC":
        st.warning(
            f"🔧 **当前条件下无可行配方**（耗时 **{report.total_elapsed_ms:.0f} ms**）。"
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
        st.error(f"⚙️ **{headline_err}**（耗时 **{report.total_elapsed_ms:.0f} ms**）")
        with st.container(border=True):
            for err in dict.fromkeys([*report.blocking_errors, *report.conflict_summary]):
                st.markdown(f"- {err}")
    _show_relaxations(report)

    # 诊断报告与可行方案使用不同的展示区域。
    if not report.is_strictly_feasible or not report.solutions:
        if req.workshop:
            st.info("本单未生成生产配方。保留订单条件，待新批次入库后重算。")
            st.stop()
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
        _render_agent_result(report)
        st.stop()

    # 2. 当前方案排序展示区（支持最多 5 套方案清晰分排展示，保证大字号无挤压）
    ids = [solution.solution_id for solution in report.solutions]
    active_plan_idx = ids.index(top_sol.solution_id)
    sol_active = top_sol
    if len(ids) > 1:
        st.selectbox("查看配方", ids, index=active_plan_idx, key="plan_picker",
                     format_func=lambda k: f"方案 {ids.index(k)+1} · {report.solutions[ids.index(k)].batch_count} 批",
                     on_change=lambda: state.update(selected_sol_id=state["plan_picker"]))
    primary_checks=[c for c in sol_active.qa_checks if c.metric_key in ("bloom","viscosity")]
    for col, check in zip(st.columns(max(1,len(primary_checks))), primary_checks):
        delta = next((r.get("与目标偏差") for r in quality_rows_for_sheet(req,sol_active) if r["属性"]==check.metric_name),None)
        col.metric(check.metric_name, f"{check.predicted_value:g} {check.unit}",
                   delta=f"距目标 {delta:+.4g}" if delta is not None else None, delta_color="off")
    if len(ids) > 1:
        with st.expander("并排比较本次配方"):
            st.dataframe([workbench.comparison_row(req,s,f"方案 {i}") for i,s in enumerate(report.solutions,1)],
                         hide_index=True,width="stretch")
    compared = state.get("scenario_sets",{}).get(state.get("scenario_key"),{})
    if len(compared)>1:
        with st.expander("同一订单、同一库存的偏好对照",expanded=True):
            st.dataframe(list(compared.values()),hide_index=True,width="stretch")
            st.caption("每行取一次实际求解的首选方案，成本按已知单价计算。")
    st.subheader("配方单")
    st.dataframe(ingredient_rows(req, sol_active), hide_index=True, width="stretch")
    if req.workshop:
        st.caption(f"加权库龄 {sol_active.avg_age_days:g} 天（以本库存最新检验日为基准） · 超出计划投料 {sol_active.total_kg-req.target_weight_kg:,} kg · 磨粉补量 {req.workshop.get('grinding',0):,} kg")
    if sol_active.qa_checks:
        st.dataframe(quality_rows_for_sheet(req, sol_active), hide_index=True, width="stretch")
    if trial_only or len({i.source for i in sol_active.items})>1:
        st.warning("小样试混单：以上为称量比例与理论值，需实测冻力和粘度。")
        from src.workshop import trial_record
        trial_record(st,sol_active,snapshot,req.spec)
        st.stop()
    if top_sol.solve_status == "FEASIBLE_TIME_LIMIT" or top_sol.strategy_code == "feasible_only":
        st.caption("本单条件已满足，限时内尚未确认所选目标的最优值。")
    if "customer_priority" in (req.preferred_strategies or [req.preferred_strategy]) and not req.style_profile.get("objectives"):
        if "material_cost" not in sol_active.ranking_objectives:
            st.caption("可用库存单价未齐，本单已跳过成本比较。库存表支持「单价（元/kg）」列。")
    dl_col, form_col = st.columns(2)
    multi_excel_bytes = st.session_state["multi_plan_excel_bytes"]
    with dl_col:
        st.download_button(
            label="下载配方单 Excel",
            data=multi_excel_bytes,
            file_name="产物搭配方案输出.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
            use_container_width=True, on_click="ignore",
        )

    st.subheader("当前方案生产单")
    from src.paper_sheet import render_sheet
    production_excel = export_simulated_production_form(req, sol_active)
    render_sheet(production_excel, report.inventory_snapshot_hash, sol_active.solution_id, f"方案 {active_plan_idx+1}")
    workbench.render_balance(report, sol_active)
    if not {"bloom", "visc"}.intersection(req.disabled_quality):
        st.subheader("入选半成品的冻力与粘度")
        guide = "虚线从各批连到订单指定的目标。" if not {"bloom_target", "visc_target"}.issubset(req.omitted_quality_bounds) else ""
        st.caption(f"批次圆点越大，投料越多。{guide}绿色标出本单生效的质量边界，橙色菱形是混配预测。指向圆点可查看批号和用量。")
        st.plotly_chart(quality_map(pool, req, sol_active, selected_only=True), width="stretch",
                        key=f"quality_map_{sol_active.solution_id}", config={"displaylogo": False, "scrollZoom": False})
    with st.expander("查看各批投料与指标明细"):
        _render_composition_visuals(pool, req, sol_active)
        workbench.render_contributions(req, sol_active)
    _render_agent_result(report)
