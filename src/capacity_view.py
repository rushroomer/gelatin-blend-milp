"""Capacity planning in the order editor, using the same call as the AI client."""

import json

import streamlit as st

from .agent_tools import execute_tool, make_capacity_call
from .capacity import capacity_conditions
from .data_loader import OPTIONAL_QUALITY, compute_inventory_snapshot_hash
from .replay_view import render_replay, run_with_live_progress


def render_capacity(pool, request, apply_example):
    with st.container(border=True):
        st.markdown("#### 这个质量区间最多能配多少？")
        st.caption(
            "每套配方都须满足上面启用的质量和选材条件。多套配方共用当前库存，按投料重量计算。无需填写定量订单的目标重量。"
        )
        st.button("套用窄区间产量示例 · 每套最多 1,000 kg", on_click=apply_example, key="capacity_example")
        ranges = []
        if "bloom" not in request.disabled_quality:
            ranges.append(f"冻力 {request.bloom_min:g}–{request.bloom_max:g} g")
        if "visc" not in request.disabled_quality:
            ranges.append(f"粘度 {request.visc_min:g}–{request.visc_max:g} mPa·s")
        if ranges:
            st.write("本次成品区间 · " + "　｜　".join(ranges))
        cols = st.columns(3)
        runs = cols[0].number_input(
            "最多生产几套配方",
            min_value=1,
            value=None,
            step=1,
            placeholder="不限套数",
            key="capacity_runs",
        )
        minimum = cols[1].number_input(
            "每套最小投料（kg）", min_value=1, step=1, key="capacity_min"
        )
        maximum = cols[2].number_input(
            "每套最大投料（kg）",
            min_value=1,
            value=None,
            placeholder="无设备上限",
            step=1,
            key="capacity_max",
        )
        active = set(OPTIONAL_QUALITY) - set(request.disabled_quality)
        if not active:
            st.caption("要测算特定产品，可在上方启用冻力、粘度等指标并填写区间。")
        if maximum is not None and minimum > maximum:
            st.warning("每套最大投料须大于或等于最小投料。")
            return
        if request.parse_errors:
            st.warning("；".join(request.parse_errors))
            return
        call = make_capacity_call(
            capacity_conditions(request),
            compute_inventory_snapshot_hash(pool),
            runs,
            minimum,
            maximum,
        )
        if st.button("计算单配方和多配方最大产量", key="capacity_solve"):
            with st.spinner("正在按当前库存联合求解，并逐套核对配方…"):
                st.session_state["capacity_result"] = (
                    call,
                    run_with_live_progress(execute_tool, call, pool),
                )
        saved = st.session_state.get("capacity_result")
        if not saved or saved[0] != call:
            return
        report = saved[1]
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
