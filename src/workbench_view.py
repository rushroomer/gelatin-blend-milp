"""Optional product, order and stock controls for the Streamlit workstation."""

import json
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from .inventory_balance import balance_rows, export_balance
from .product_requirements import (
    PATCH_LABELS,
    parse_patches,
    product_template,
    read_template,
)
from .style_profile import METRIC_LABELS, OBJECTIVES, style_bound


def state_field(container, method, label, cfg, **kwargs):
    s = st.session_state
    key = "wb_" + cfg
    s[key] = s[cfg]

    def save():
        s[cfg] = s[key]

    return getattr(container, method)(label, key=key, on_change=save, **kwargs)


def base_state():
    return dict(
        cfg_brief={},
        cfg_style={},
        cfg_sources=[],
        cfg_locked=[],
        cfg_excluded=[],
        cfg_order_id="",
        cfg_notes="",
        cfg_budget=60,
        cfg_patches=[],
        patch_unknown=[],
    )


def render_preferences(pool, capacity):
    s = st.session_state
    sources = sorted({b.source for b in pool} | set(s.cfg_sources))
    lots = sorted({b.batch_id for b in pool} | set(s.cfg_locked) | set(s.cfg_excluded))
    state_field(st, "multiselect", "允许的皮种（留空表示全部）", "cfg_sources", options=sources)
    cols = st.columns(2)
    state_field(cols[0], "multiselect", "必用批号", "cfg_locked", options=lots)
    state_field(cols[1], "multiselect", "排除批号", "cfg_excluded", options=lots)
    if s.cfg_brief.get("source_family"):
        st.caption("载入订单的来源限制 · " + s.cfg_brief["source_family"])
    profile = s.cfg_style
    if not capacity:
        st.session_state["wb_modes"] = profile.get("objectives", [])
        st.multiselect(
            "配方偏好（按选择顺序比较）",
            list(OBJECTIVES),
            key="wb_modes",
            format_func=OBJECTIVES.get,
            on_change=lambda: s.cfg_style.update(objectives=s.wb_modes),
        )
        st.caption(
            "成本优先需要单价。库存轮转优先较早到期的库存，缺少到期日时参考检验或入库先后。批次精简优先使用较少的批号。"
        )


def render_patches(pool):
    s = st.session_state
    with st.expander("用一句话补充要求"):
        st.caption("每条按示例填写，用逗号或换行分隔。点击解析后逐条核对，可修改或删除。")
        st.code("只使用牛皮，最多使用4批，返回4套方案\n必用批号 B-101，排除批号 P-201\n每批至少500公斤，至少使用2批")
        raw = st.text_area(
            "补充要求", key="patch_draft", placeholder="只使用牛皮，每批至少 500 kg，生成 3 套方案"
        )
        if st.button("解析要求", key="parse_requirements"):
            found, unknown = parse_patches(raw)
            unknown.extend(p["text"] for p in found if p["key"]=="budget")
            found = [p for p in found if p["key"]!="budget"]
            s.cfg_patches = list({p["text"]: p for p in [*s.cfg_patches, *found]}.values())
            s.patch_unknown = unknown
            st.rerun()
        if s.patch_unknown:
            st.warning("这些原话还需改写或在表单填写：" + "；".join(s.patch_unknown))
        for idx, p in enumerate(s.cfg_patches):
            col, edit, remove = st.columns([5, 1, 1])
            extra = ""
            if p["key"] == "source":
                hits = [
                    b
                    for b in pool
                    if b.source == p["value"]
                    or (p["value"] in ("牛皮", "猪皮", "鱼皮") and p["value"] in b.source)
                ]
                extra = (
                    f" · 匹配 {len({b.batch_id for b in hits})} 批，{sum(b.stock_kg for b in hits):,} kg"
                )
            col.write(f"「{p['text']}」 → {PATCH_LABELS[p['key']]} {p['value']}{extra}")
            with edit.popover("修改"):
                revised = st.text_input("修改这条原话", value=p["text"], key=f"revise_{idx}_{p['text']}")
                if st.button("保存修改", key=f"update_patch_{idx}"):
                    parsed, failed = parse_patches(revised)
                    if len(parsed) == 1 and not failed and parsed[0]["key"] != "budget":
                        s.cfg_patches = [
                            parsed[0] if j == idx else old for j, old in enumerate(s.cfg_patches)
                        ]
                        st.rerun()
                    st.warning("每张卡片填写一条可识别的要求。")
            if remove.button("删除", key=f"delete_patch_{idx}"):
                s.cfg_patches = [v for j, v in enumerate(s.cfg_patches) if j != idx]
                st.rerun()


def transfer_ui(order_fields, reset, load_spec):
    s = st.session_state
    with st.expander("保存或载入订单条件"):
        original = order_fields(False)
        obj = product_template(original, s.cfg_patches, s.cfg_plan_limit, s.cfg_budget)
        keys = ["min_mode","min_pct"] + [m+"_"+k for m in ("bloom","visc") for k in ("mode","pct","abs")]
        obj["input_modes"] = {key:s["cfg_"+key] for key in keys}
        st.download_button(
            "保存订单条件", json.dumps(obj, ensure_ascii=False, indent=2), "订单条件.json",
            "application/json", on_click="ignore", key="save_product_template",
        )
        upload = st.file_uploader("载入订单条件 JSON", type=["json"], key="product_template")
        if upload and st.button("应用订单条件", key="apply_product_template"):
            try:
                document = json.loads(upload.getvalue().decode("utf-8-sig"))
                modes = document.pop("input_modes", {}) if isinstance(document,dict) else {}
                if not isinstance(modes,dict) or set(modes)-set(keys):
                    raise ValueError("订单输入方式无效。")
                for key,value in modes.items():
                    if key.endswith("mode"):
                        allowed = ["固定重量","订单重量百分比"] if key=="min_mode" else ["手填上下限","目标 ± 百分比","目标 ± 数值"]
                        if value not in allowed: raise ValueError("未知输入方式。")
                    elif type(value) not in (float,int) or not 0<=value<float("inf") or (key=="min_pct" and value>100):
                        raise ValueError("订单误差或投料百分比无效。")
                order, patches, limit, budget = read_template(document)
            except (ValueError, UnicodeError) as exc:
                st.error(str(exc))
                return
            reset()
            load_spec(order["spec"])
            for m in METRIC_LABELS:
                s["cfg_use_" + m] = any(m + "_" + part in order for part in ("min", "max", "target"))
                for part in ("min", "max", "target"):
                    s["cfg_" + m + "_" + part] = order.get(m + "_" + part)
            for k in (
                "min_use_kg",
                "min_batches",
                "max_batches",
                "max_weight_spread_kg",
                "weight_overflow_kg",
                "target_weight_kg",
            ):
                if k in order:
                    s["cfg_" + k] = order[k]
            s["cfg_target_weight_kg"]-=int(order.get("workshop",{}).get("grinding",0))
            s.update(
                cfg_attributes=order.get("attributes",{}),
                cfg_workshop=order.get("workshop",{}),
                cfg_brief={k: v for k, v in order.get("product_brief", {}).items() if k != "confirmed"},
                cfg_style=order.get("style_profile", {}),
                cfg_sources=order.get("allowed_sources", []),
                cfg_patches=[p for p in patches if p["key"]!="budget"],
                cfg_order_id=order.get("batch_no", ""),
                cfg_notes=order.get("order_note", ""),
                cfg_min_mode="固定重量", cfg_budget=60,
                cfg_plan_limit=limit,
                cfg_history_enabled=order.get("use_history_preference", True),
                trial_metadata={k: order[k] for k in ("pack_spec", "bag_type", "mix_hours") if k in order},
            )
            for key,value in modes.items():
                s["cfg_"+key] = value if key.endswith("mode") else float(value)
            st.rerun()


def render_preflight(result):
    if result["errors"]:
        st.error("\n\n".join(dict.fromkeys(result["errors"])))
        return
    names = {"bloom": "冻力 (g)", "visc": "粘度 (mPa·s)"}
    limits = "　·　".join(f"{names[k]} {lo:.5g}–{hi:.5g}" for k, (lo, hi) in result["ranges"].items())
    st.caption(
        f"可用库存 {result['usable_kg']:,} kg，{result['usable_lots']} 批。"
        + (f"按本单重量估算的单项外界：{limits}。两项能否同时满足由求解器核对。" if limits else "")
    )


def comparison_row(req, sol, label):
    row = {"方案": label, "批数": sol.batch_count, "投料 (kg)": sol.total_kg}
    if req.workshop: row["加权库龄（天）"] = sol.avg_age_days
    if all(i.unit_cost_per_kg is not None for i in sol.items):
        row["原料成本 (元)"] = round(sum(i.used_kg * i.unit_cost_per_kg for i in sol.items), 2)
    for q in sol.qa_checks:
        k = {"bloom": "bloom", "viscosity": "visc"}.get(q.metric_key)
        if k:
            row[METRIC_LABELS[k] + f" ({q.unit})"] = q.predicted_value
            if k + "_min" not in req.omitted_quality_bounds:
                row[METRIC_LABELS[k] + "高于有效下限"] = round(
                    q.predicted_value - style_bound(req, k + "_min"), 5
                )
    return row


def render_contributions(req, sol):
    from .milp_engine import _effective_bv

    axes = [m for m in METRIC_LABELS if m not in req.disabled_quality]
    if not axes:
        return
    metric = st.radio("查看各批对混配结果的贡献", axes, format_func=METRIC_LABELS.get, horizontal=True)
    axis = int(metric == "visc")
    sums = {}
    for i in sol.items:
        sums[i.batch_id] = (
            sums.get(i.batch_id, 0.0)
            + _effective_bv(i, req.use_calibration)[axis] * i.used_kg / sol.total_kg
        )
    unit = "mPa·s" if axis else "g"
    from .recipe_charts import lot_colors
    from html import escape
    colors = lot_colors(sums)
    total = sum(sums.values())
    fig = go.Figure()
    legend = []
    for lot, value in sorted(sums.items(), key=lambda kv: -kv[1]):
        pct = f"{value/total:.1%}" if total else "—"
        fig.add_bar(name=lot, y=["混配预测"], x=[value], orientation="h",
                    marker_color=colors[lot], text=[pct], textposition="inside",
                    insidetextanchor="middle", textfont_color="white",
                    hovertemplate=f"{escape(lot)} · {pct}<br>%{{x:.4g}} {unit}<extra></extra>")
        legend.append(f'<span style="white-space:nowrap"><b style="color:{colors[lot]}">●</b> {escape(lot)}　{pct}</span>')
    fig.update_layout(barmode="stack", height=190, showlegend=False,
                      uniformtext=dict(minsize=12,mode="hide"), margin=dict(l=8,r=16,t=8,b=56),
                      xaxis=dict(title=dict(text=f"{METRIC_LABELS[metric]}贡献（{unit}）",standoff=12),automargin=True),
                      yaxis=dict(automargin=True))
    st.plotly_chart(fig,width="stretch",key="contribution_chart")
    st.html('<div style="display:flex;gap:8px 20px;flex-wrap:wrap">'+"".join(legend)+'</div>')
    st.caption(f"各段按批次属性 × 投料重量 ÷ 总投料量计算，合计 {sum(sums.values()):.6g} {unit}。")


def render_balance(report, sol):
    s = st.session_state
    with st.expander("本方案投料后的库存"):
        rows = balance_rows(sol)
        level = st.number_input(
            "低库存提醒线（每个库位 kg，可留空）",
            min_value=0,
            value=None,
            step=1,
            key="stock_alert_threshold",
        )
        if level is not None:
            for row in rows:
                row["补库提示"] = "低于提醒线" if row["剩余 (kg)"] < level else ""
            st.caption(
                f"本次动用的库位中，{sum(bool(r['补库提示']) for r in rows)} 个投料后低于 {level:,} kg。"
            )
        st.dataframe(rows, hide_index=True, width="stretch")
        st.caption(f"共投料 {sol.total_kg:,} kg。每套方案单独从上传时的库存计算。")
        key = (report.request_id, report.inventory_snapshot_hash, sol.solution_id)
        if st.button("生成本方案余库文件", key="generate_balance"):
            try:
                data = export_balance(
                    s.inventory_bytes, s.inventory_file_name, report.inventory_snapshot_hash, sol
                )
            except (ValueError, OSError) as exc:
                st.error(str(exc))
            else:
                s.balance_export = (key, data)
        cached = s.get("balance_export")
        if cached and cached[0] == key:
            source = Path(s.inventory_file_name)
            st.download_button(
                "下载更新后的库存",
                cached[1],
                source.stem + "_余库" + source.suffix,
                on_click="ignore",
                key="download_balance",
            )
