"""Capacity planning in the order editor, using the same call as the AI client."""

import json

import streamlit as st

from .agent_tools import execute_tool, make_capacity_call
from .capacity import capacity_conditions
from .data_loader import OPTIONAL_QUALITY, compute_inventory_snapshot_hash
from .replay_view import render_replay, run_with_live_progress


def _save_limits():
    for key in ("capacity_runs", "capacity_min", "capacity_max"):
        st.session_state["cfg_" + key] = st.session_state[key]


def render_capacity_limits():
    cols = st.columns(3)
    for col, key, label, placeholder, caption in (
        (cols[0], "capacity_max", "每套最多投料（kg）", "不限", "按设备一次能装的重量填写。"),
        (cols[1], "capacity_min", "每套最少投料（kg）", "", "每套配方至少需要达到的重量。"),
        (cols[2], "capacity_runs", "最多生产几套", "不限", "留空时由算法安排所需套数。"),
    ):
        st.session_state[key] = st.session_state["cfg_" + key]
        col.number_input(label, min_value=1, step=1, value=None, placeholder=placeholder,
                         key=key, on_change=_save_limits)
        col.caption(caption)


def capacity_input(pool, request):
    minimum = st.session_state["cfg_capacity_min"]
    maximum = st.session_state["cfg_capacity_max"]
    if minimum is None or (maximum is not None and minimum > maximum):
        return None, "请填写每套最少投料，并确保它小于或等于每套最多投料。"
    if request.parse_errors:
        return None, "；".join(request.parse_errors)
    return make_capacity_call(capacity_conditions(request), compute_inventory_snapshot_hash(pool),
                              st.session_state["cfg_capacity_runs"], minimum, maximum), None


def render_capacity_review(pool, request, call, problem, go_to_step):
    st.subheader("测算库存可配量")
    st.write("同一份库存，分别计算只做一套的投料量，以及分成多套后的总投料量。")
    minimum, maximum = st.session_state["cfg_capacity_min"], st.session_state["cfg_capacity_max"]
    runs = st.session_state["cfg_capacity_runs"]
    cols = st.columns(3)
    cols[0].metric("库存结余", f"{sum(b.stock_kg for b in pool):,} kg")
    cols[1].metric("每套投料", f"{minimum or 0:,}–{maximum:,} kg" if maximum else f"至少 {minimum or 0:,} kg")
    cols[2].metric("配方套数上限", f"{runs} 套" if runs else "不限")
    quality = []
    if "bloom" not in request.disabled_quality:
        quality.append(f"冻力 {request.bloom_min:g}–{request.bloom_max:g} g")
    if "visc" not in request.disabled_quality:
        quality.append(f"粘度 {request.visc_min:g}–{request.visc_max:g} mPa·s")
    if quality:
        st.write("成品主指标 · " + "　｜　".join(quality))
    if len(request.disabled_quality) == len(OPTIONAL_QUALITY):
        st.caption("本次未指定成品质量区间。如需测算特定产品，可返回添加冻力、粘度等条件。")
    if call:
        with st.expander("查看算法实际输入"):
            st.json(call, expanded=False)
    if problem:
        st.warning(problem)
    elif st.button("开始测算可配量", key="capacity_solve", type="primary"):
        with st.spinner("正在分别计算单套与多套方案，并逐套核对库存…"):
            st.session_state["capacity_result"] = (call, run_with_live_progress(execute_tool, call, pool))
        go_to_step(4)
    if st.button("修改测算条件", key="edit_capacity_review"):
        go_to_step(2)


def render_capacity_result(call, report):
    runs = call["arguments"]["max_runs"]
    st.subheader("库存可配量")
    if report.get("status") != "COMPLETED":
        messages = report.get("errors") or [
            report.get("error", {}).get("message", "库存或条件未通过检查")
        ]
        st.error("；".join(messages))
        return
    if report.get("reason_code"):
        st.info("；".join(report.get("warnings", [])))
    labels = {
        "single": "单配方",
        "multiple": "不限套数合计" if runs is None else f"最多 {runs} 套合计",
    }
    for col, (key, title) in zip(st.columns(2), labels.items()):
        case = report[key]
        status = case["status"]
        recipes = case["recipes"]
        if status == "SOLVER_ERROR":
            col.error("本次计算未完成，请重新计算。")
        elif status == "TIMEOUT_UNKNOWN":
            col.metric(title + " · 方案可配量", "待确定")
            col.caption("本次计算尚未找到满足条件的配方。")
        else:
            label = "最大可配量" if status == "OPTIMAL" else "方案可配量"
            col.metric(f"{title} · {label}", f"{case['feasible_kg']:,} kg")
            if not recipes:
                col.caption("当前库存无法配出满足这些条件的产品。")
            elif key == "multiple":
                weights = [run["total_kg"] for run in recipes]
                lo, hi = min(weights), max(weights)
                weight = f"{lo:,}" if lo == hi else f"{lo:,}–{hi:,}"
                col.caption(f"共 {len(recipes)} 套配方，每套投料 {weight} kg。")
        if not recipes or status == "SOLVER_ERROR":
            continue
        with col.expander(f"查看{title}的配方明细"):
            for run in case["recipes"]:
                st.write(
                    f"第 {run['run']} 套 · {run['total_kg']:,} kg · 批间投料量差 {run['weight_spread_kg']:,} kg"
                )
                st.table(
                    [
                        {"批号": lot, "投料（kg）": kg}
                        for lot, kg in run["lot_weights_kg"].items()
                    ]
                )
                q = run["predicted_quality"]
                readings = []
                if "bloom" in q:
                    readings.append(f"冻力 {q['bloom']:.3f} g")
                if "visc" in q:
                    readings.append(f"粘度 {q['visc']:.4f} mPa·s")
                if readings:
                    st.caption("预测 · " + "　｜　".join(readings))
    st.caption(
        "结果按模型预测的混配投料量计，不含生产损耗。每套配方的质量预测与库存用量均可在计算记录中复核。"
    )
    render_replay(report)
    with st.expander("查看 AI 调用及完整计算记录"):
        st.json(call)
        st.json(report)
        for name, obj in (("调用", call), ("结果", report)):
            st.download_button(
                "下载" + name + " JSON",
                json.dumps(obj, ensure_ascii=False, indent=2),
                file_name=f"区间产量_{name}.json",
                mime="application/json",
                key="cap_dl_" + name,
            )
