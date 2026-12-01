"""Optional product, order and stock controls for the Streamlit workstation."""

import json
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from .inventory_balance import balance_rows, export_balance
from .product_requirements import (
    CUSTOM_SPEC,
    FINISHED_CHECKS,
    PATCH_LABELS,
    USES,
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
        cfg_budget=20,
        cfg_patches=[],
        patch_unknown=[],
    )


def render_product(load_spec):
    s = st.session_state
    brief = s.cfg_brief
    s["wb_product_use"] = brief.get("use", USES[0])

    def change_product():
        use = s.wb_product_use
        s.cfg_brief = {} if use == USES[0] else {"use": use}
        s.trial_metadata = {}
        load_spec("220BL" if use == USES[0] else CUSTOM_SPEC)

    st.radio("最终产品用途", USES, key="wb_product_use", horizontal=True, on_change=change_product)
    if not brief or brief.get("use") == USES[0]:
        return
    use = brief["use"]
    hint = "硬胶囊壳、软胶囊壳" if use == "胶囊" else "凝胶软糖、夹心糖果"
    with st.container(border=True):
        st.markdown(f"**{use}产品需求单**")
        left, right = st.columns(2)
        for panel, prop, label, example in (
            (left, "variant", "产品类型或客户品名", hint),
            (right, "reference", "规格单版本或确认记录", "客户编号、版本或确认日期"),
            (left, "method", "检测方法与条件", "冻力、粘度的检测方法、温度与浓度"),
            (
                right,
                "acceptance",
                "成品复核或工艺备注",
                "胶囊壳成形与崩解验收" if use == "胶囊" else "口感、凝胶状态及试样验收",
            ),
        ):
            key = "brief_" + prop
            s[key] = brief.get(prop, "")
            panel.text_input(
                label,
                key=key,
                max_chars=250,
                placeholder=example,
                on_change=lambda p=prop, k=key: s.cfg_brief.update({p: s[k]}),
            )
        families = ("不限", "牛皮", "猪皮", "鱼皮")
        s["brief_family"] = brief.get("source_family", "不限")

        def set_family():
            if s.brief_family == "不限":
                s.cfg_brief.pop("source_family", None)
            else:
                s.cfg_brief["source_family"] = s.brief_family

        st.radio("允许使用的动物来源", families, key="brief_family", horizontal=True, on_change=set_family)
        title, units = FINISHED_CHECKS[use]
        with st.expander("添加成品验收项 · " + title):
            s["brief_enable_check"] = "finished_check" in brief

            def enable_check():
                if s.brief_enable_check:
                    s.cfg_brief["finished_check"] = {"name": title, "unit": units[0]}
                else:
                    s.cfg_brief.pop("finished_check", None)

            if st.checkbox("记录" + title, key="brief_enable_check", on_change=enable_check):
                rule = brief["finished_check"]
                boxes = st.columns(3)
                for box, k, lab in zip(boxes, ("min", "max"), ("验收下限", "验收上限")):
                    widget = "finished_" + k
                    s[widget] = rule.get(k)

                    def save_bound(k=k, w=widget):
                        if s[w] is None:
                            s.cfg_brief["finished_check"].pop(k, None)
                        else:
                            s.cfg_brief["finished_check"][k] = s[w]

                    box.number_input(lab, min_value=0.0, value=None, key=widget, on_change=save_bound)
                s["finished_unit"] = rule["unit"]
                boxes[2].selectbox(
                    "单位",
                    units,
                    key="finished_unit",
                    on_change=lambda: s.cfg_brief["finished_check"].update(unit=s.finished_unit),
                )
                s["finished_method"] = rule.get("method", "")
                st.text_input(
                    "成品测试条件或方法",
                    key="finished_method",
                    max_chars=250,
                    on_change=lambda: s.cfg_brief["finished_check"].update(method=s.finished_method),
                )
                st.caption("此项随生产单交给质检，以成品实测验收。")
        s["brief_confirmed"] = brief.get("confirmed", False)
        st.checkbox(
            "产品方已确认这版需求",
            key="brief_confirmed",
            on_change=lambda: s.cfg_brief.update(confirmed=s.brief_confirmed),
        )
        st.caption("冻力、粘度和选材限制进入计算。检测方法和成品验收备注随需求单交给生产与质检。")
        evidence = json.loads(Path(__file__).with_name("product_history.json").read_text(encoding="utf-8"))
        groups = evidence["products"][use]
        if groups:
            with st.expander("参考同用途的历史生产单"):
                choices = sorted(groups, key=lambda k: -groups[k]["n"])
                name = st.selectbox("历史规格", choices, format_func=lambda k: f"{k} · {groups[k]['n']} 单")
                g = groups[name]
                st.caption("2019–2022 台账，按各单实际投料加权。下表为历史分布，客户验收范围由双方确认。")
                st.table(
                    [
                        {
                            "指标": label,
                            "P10": round(g[m][0], 4),
                            "中位数": round(g[m][1], 4),
                            "P90": round(g[m][2], 4),
                        }
                        for m, label in METRIC_LABELS.items()
                    ]
                )
                if g["n"] < 3:
                    st.caption("该规格只有个别记录，供核对原单使用。")
                if st.button("用历史 P10–P90 试算", key="use_history_ranges", disabled=g["n"] < 3):
                    load_spec(CUSTOM_SPEC)
                    for m in METRIC_LABELS:
                        for suffix, value in zip(("min", "target", "max"), g[m]):
                            s["cfg_" + m + "_" + suffix] = value
                        s["cfg_use_" + m] = True
                    s.cfg_brief.update(reference=f"历史试算 · {name} · {g['n']} 单", confirmed=False)
                    st.rerun()
        else:
            st.caption("台账中已核对的规格名未标注此用途，请填写产品方给定的指标和范围。")


def render_preferences(pool, capacity):
    s = st.session_state
    sources = sorted({b.source for b in pool} | set(s.cfg_sources))
    lots = sorted({b.batch_id for b in pool} | set(s.cfg_locked) | set(s.cfg_excluded))
    state_field(st, "multiselect", "允许的皮种（留空表示全部）", "cfg_sources", options=sources)
    cols = st.columns(2)
    state_field(cols[0], "multiselect", "必用批号", "cfg_locked", options=lots)
    state_field(cols[1], "multiselect", "排除批号", "cfg_excluded", options=lots)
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
    for m, label in METRIC_LABELS.items():
        if not s["cfg_use_" + m]:
            continue
        cols = st.columns(2)
        for col, k, title in zip(
            cols, ("safety_margin", "headroom"), ("上下限各留余量", "高于下限的富余量")
        ):
            key = f"wb_{k}_{m}"
            s[key] = profile.get(k, {}).get(m)

            def save(key=key, k=k, m=m):
                vals = s.cfg_style.setdefault(k, {})
                if s[key]:
                    vals[m] = s[key]
                else:
                    vals.pop(m, None)

            col.number_input(
                f"{label} · {title}",
                min_value=0.0,
                value=None,
                step=1.0 if m == "bloom" else 0.01,
                placeholder="按原规格",
                key=key,
                on_change=save,
            )
    sources_all = sorted(set(sources) | {v for p in profile.get("incompatible_sources", []) for v in p})
    pairs = [(a, b) for i, a in enumerate(sources_all) for b in sources_all[i + 1 :]]
    s["wb_pairs"] = [tuple(sorted(p)) for p in profile.get("incompatible_sources", [])]
    st.multiselect(
        "不可同配的皮种组合",
        pairs,
        key="wb_pairs",
        format_func=lambda p: " 与 ".join(p),
        on_change=lambda: s.cfg_style.update(incompatible_sources=[list(p) for p in s.wb_pairs]),
    )
    if not capacity:
        state_field(st, "number_input", "求解时限（秒）", "cfg_budget", min_value=1, max_value=120, step=1)


def render_patches(pool):
    s = st.session_state
    with st.expander("用一句话补充要求"):
        raw = st.text_area(
            "补充要求", key="patch_draft", placeholder="只使用牛皮，每批至少 500 kg，生成 3 套方案"
        )
        if st.button("解析要求", key="parse_requirements"):
            found, unknown = parse_patches(raw)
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
                    if len(parsed) == 1 and not failed:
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
    with st.expander("保存或载入常用产品需求"):
        st.caption(
            "换库存可沿用同一份需求。保存的文件包含产品资料、选材规则和求解偏好，本次指定的批号仅随当前订单使用。"
        )
        from .print_forms import alignment_page

        original = order_fields(False)
        obj = product_template(original, s.cfg_patches, s.cfg_plan_limit, s.cfg_budget)
        st.download_button(
            "下载给产品方的核对单",
            alignment_page(original, s.cfg_patches, s.cfg_brief.get("confirmed")),
            "产品需求核对单.html",
            "text/html",
            on_click="ignore",
            key="alignment_page",
        )
        st.download_button(
            "保存产品需求单",
            json.dumps(obj, ensure_ascii=False, indent=2),
            "产品需求单.json",
            "application/json",
            on_click="ignore",
            key="save_product_template",
        )
        upload = st.file_uploader("载入产品需求单 JSON", type=["json"], key="product_template")
        if upload and st.button("应用这份产品需求", key="apply_product_template"):
            try:
                order, patches, limit, budget = read_template(
                    json.loads(upload.getvalue().decode("utf-8-sig"))
                )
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
            s.update(
                cfg_brief=order.get("product_brief", {}),
                cfg_style=order.get("style_profile", {}),
                cfg_sources=order.get("allowed_sources", []),
                cfg_patches=patches,
                cfg_order_id=order.get("batch_no", ""),
                cfg_notes=order.get("order_note", ""),
                cfg_budget=budget,
                cfg_plan_limit=limit,
                cfg_history_enabled=order.get("use_history_preference", True),
                trial_metadata={k: order[k] for k in ("pack_spec", "bag_type", "mix_hours") if k in order},
            )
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
    fig = go.Figure()
    for lot, v in sorted(sums.items(), key=lambda kv: -kv[1]):
        fig.add_bar(
            name=lot,
            y=["混配预测"],
            x=[v],
            orientation="h",
            hovertemplate=f"{lot} · %{{x:.4g}} {unit}<extra></extra>",
        )
    fig.update_layout(
        barmode="stack",
        height=220,
        margin=dict(l=5, r=12, t=8, b=10),
        xaxis_title=f"{METRIC_LABELS[metric]}贡献 ({unit})",
        legend=dict(orientation="h"),
    )
    st.plotly_chart(fig, width="stretch", key="contribution_chart")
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
