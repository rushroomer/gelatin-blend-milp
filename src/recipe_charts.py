"""Plot the target window and ingredient measurements in the solver's units."""
from collections import Counter
from html import escape
from math import fsum

import plotly.graph_objects as go

from .milp_engine import _effective_bv


def _focus_range(lower, upper, target, prediction, min_span):
    left = min(lower, target, prediction)
    right = max(upper, target, prediction)
    margin = (right - left) * 0.40 if right > left else min_span
    return [left - margin, right + margin]


def _blend_prediction(req, sol):
    items = [(_effective_bv(it, req.use_calibration), it.used_kg) for it in sol.items]
    return tuple(fsum(pair[axis] * kg for pair, kg in items) / sol.total_kg for axis in (0, 1))


def batch_comparison_html(req, sol):
    """One consistent scale per metric, shared by every ingredient and the final blend."""
    selected = sorted(sol.items, key=lambda item: (-item.used_kg, item.batch_id, item.source_row))
    blend = _blend_prediction(req, sol)
    values = [_effective_bv(item, req.use_calibration) for item in selected] + [blend]
    headers, scales = [], {}
    for axis, (key, name, unit) in enumerate((("bloom", "冻力", "g"), ("visc", "勃氏粘度", "mPa·s"))):
        enabled = key not in req.disabled_quality
        if req.recipe_only and not enabled:
            continue
        lo, target, hi = (getattr(req, f"{key}_{part}") for part in ("min", "target", "max"))
        anchors = [pair[axis] for pair in values]
        if enabled:
            anchors.extend((lo, target, hi))
        start, end = min(anchors), max(anchors)
        pad = (end - start) * 0.06 if end > start else (0.01 if axis == 0 else 0.001)
        scales[axis] = (start-pad, end+pad, enabled, lo, target, hi)
        order = f"目标 <b>{target:.10g}</b> · 范围 {lo:.10g}–{hi:.10g}" if enabled else "本单未设置目标"
        if enabled and key+"_target" in req.omitted_quality_bounds:
            order = f"范围 {lo:.10g}–{hi:.10g}"
        headers.append(f'<div><strong>{name} <small>({unit})</small></strong><div class="bc-sub">{order}</div></div>')

    def reading(n):
        return f"{n:.6f}".rstrip("0").rstrip(".")

    def metric_cell(axis, value):
        left, right, enabled, lo, target, hi = scales[axis]
        def pos(n):
            return 100 * (n-left) / (right-left)
        marks, delta = "", ""
        if enabled:
            marks = f'<i class="bc-band" style="left:{pos(lo):.5f}%;width:{pos(hi)-pos(lo):.5f}%"></i>'
        key = ("bloom", "visc")[axis]
        if enabled and key+"_target" not in req.omitted_quality_bounds:
            marks += f'<i class="bc-target" style="left:{pos(target):.5f}%"></i>'
            diff = value - target
            if abs(diff) < 1e-9:
                delta = "与目标相同"
            else:
                amount = reading(abs(diff)) if abs(diff) >= 1e-6 else "&lt;0.000001"
                delta = ("高 " if diff > 0 else "低 ") + amount
        marks += f'<i class="bc-dot" style="left:{pos(value):.5f}%"></i>'
        return (f'<div class="bc-cell" title="{value:.10g}">'
                f'<div class="bc-values"><b>{reading(value)}</b><small>{delta}</small></div>'
                f'<div class="bc-track" aria-hidden="true">{marks}</div></div>')

    def row(label, detail, pair, css=""):
        return (f'<div class="bc-row {css}"><div><strong>{label}</strong><div class="bc-sub">{detail}</div></div>'
                + "".join(metric_cell(i, pair[i]) for i in scales) + '</div>')

    checks = {check.metric_key: check for check in sol.qa_checks}
    checked = [checks[k] for k, field in (("bloom", "bloom"), ("viscosity", "visc"))
               if k in checks and field not in req.disabled_quality]
    blend_note = f"{sol.total_kg:,} kg"
    if checked:
        blend_note += " · " + ("预测超出设定范围" if any(c.status == "RED" for c in checked) else "预测在设定范围内")
    rows = [row("混配结果", blend_note, blend, "bc-blend")]
    lot_counts = Counter(item.batch_id for item in selected)
    for item, pair in zip(selected, values):
        detail = f'{item.used_kg:,} kg · {item.used_kg / sol.total_kg:.1%}'
        if item.storage_unit_id:
            detail += " · " + escape(item.storage_unit_id)
        elif lot_counts[item.batch_id] > 1:
            detail += f" · 原表第 {item.source_row} 行"
        rows.append(row(escape(item.batch_id), detail, pair))

    return """<style>
      .bc-wrap{max-width:1180px;container-type:inline-size}.bc-grid{border:1px solid #d6e1e3;border-radius:10px;overflow:hidden;background:white;color:#173442}
      .bc-row{display:grid;grid-template-columns:minmax(140px,0.9fr) repeat(var(--bc-count,2),minmax(150px,1.5fr));align-items:center;gap:clamp(12px,3vw,46px);padding:10px 18px;border-top:1px solid #e6eded;font:14px/1.35 "Segoe UI","Microsoft YaHei",sans-serif}
      .bc-header{border:0;background:#f4f7f8}.bc-sub,.bc-values small,.bc-header small{font-size:12px;color:#4d6571}.bc-sub{margin-top:3px}
      .bc-values{display:flex;align-items:baseline;gap:10px;font-variant-numeric:tabular-nums}.bc-values b{font-weight:620}
      .bc-track{position:relative;margin:7px 5px 4px;background:#e7edf0;height:5px;border-radius:3px}
      .bc-band,.bc-dot,.bc-target{position:absolute;top:50%;display:block}
      .bc-band{height:100%;min-width:1px;background:#7cc9b2;transform:translateY(-50%)}
      .bc-target{height:15px;width:2px;background:#16816b;transform:translate(-50%,-50%)}
      .bc-dot{width:11px;height:11px;border:1.5px solid white;box-sizing:border-box;border-radius:50%;background:#2c5876;transform:translate(-50%,-50%)}
      .bc-blend{background:#eef7f5}.bc-blend .bc-dot{border-radius:2px;background:#ac4c2c;transform:translate(-50%,-50%) rotate(45deg)}
      @container(max-width:560px){.bc-row{grid-template-columns:minmax(0,1fr) repeat(var(--bc-count,2),minmax(0,1.1fr));padding:9px 7px;gap:8px;font-size:13px}.bc-values{flex-wrap:wrap;gap:0 4px}.bc-row strong,.bc-sub{overflow-wrap:anywhere}}
    </style>""" + f'<div class="bc-wrap" style="--bc-count:{len(scales)}">' + """<div class="bc-grid"><div class="bc-row bc-header"><div><strong>批号与投料</strong></div>""" + "".join(headers) + "</div>" + "".join(rows) + "</div></div>"


def quality_map(pool, req, sol, *, focus=False):
    bloom_on = "bloom" not in req.disabled_quality
    visc_on = "visc" not in req.disabled_quality
    picked = {(it.batch_id, it.storage_unit_id, it.source_row): it for it in sol.items}
    # Bounds can be tighter than the rounded KPI labels. Plot the model's actual centroid.
    predicted_bloom, predicted_visc = _blend_prediction(req, sol)
    figure = go.Figure()
    for selected, name, size, color in (
        (False, "其他库存", 7, "#AAB8C4"), (True, "入选半成品", 12, "#285E82"),
    ):
        xs, ys, details = [], [], []
        for batch in pool:
            item = picked.get((batch.batch_id, batch.storage_unit_id, batch.source_row))
            if (item is not None) != selected:
                continue
            x, y = _effective_bv(batch, req.use_calibration)
            xs.append(x)
            ys.append(y)
            label = escape(batch.batch_id)
            if batch.storage_unit_id:
                label += " · " + escape(batch.storage_unit_id)
            amount = f"投料 {item.used_kg:,} kg" if item else f"库存 {batch.stock_kg:,} kg"
            details.append(f"{label}<br>{escape(batch.source)} · {amount}")
        if xs:
            figure.add_scatter(x=xs, y=ys, mode="markers", name=name, text=details,
                               marker=dict(size=size, color=color, line=dict(color="white", width=1)),
                               hovertemplate="%{text}<br>冻力 %{x:.2f} g · 粘度 %{y:.4f} mPa·s<extra></extra>")

    edge = dict(color="#278672", width=1.6)
    area = dict(fillcolor="rgba(66, 162, 133, 0.10)", line=edge, layer="below",
                name="订单允许范围", showlegend=True)
    if bloom_on and visc_on:
        figure.add_shape(type="rect", x0=req.bloom_min, x1=req.bloom_max,
                         y0=req.visc_min, y1=req.visc_max, **area)
        if not {"bloom_target", "visc_target"}.intersection(req.omitted_quality_bounds):
            figure.add_scatter(x=[req.bloom_target], y=[req.visc_target], name="订单目标", mode="markers",
                               marker=dict(symbol="circle-open", size=16, color="#287B69", line=dict(width=2)),
                               hovertemplate="订单目标<br>%{x:g} g · %{y:g} mPa·s<extra></extra>")
    elif bloom_on:
        figure.add_vrect(x0=req.bloom_min, x1=req.bloom_max, **area)
        figure.add_vline(x=req.bloom_target, line=dict(color="#278672", dash="dot"))
    elif visc_on:
        figure.add_hrect(y0=req.visc_min, y1=req.visc_max, **area)
        figure.add_hline(y=req.visc_target, line=dict(color="#278672", dash="dot"))

    figure.add_scatter(x=[predicted_bloom], y=[predicted_visc], mode="markers",
                       name="配方预测", marker=dict(symbol="diamond", size=10, color="#BC5738",
                                               line=dict(width=1.2, color="white")),
                       hovertemplate="配方预测<br>%{x:.3f} g · %{y:.4f} mPa·s<extra></extra>")
    if focus and bloom_on:
        figure.update_xaxes(range=_focus_range(req.bloom_min, req.bloom_max, req.bloom_target, predicted_bloom, 0.5))
    if focus and visc_on:
        figure.update_yaxes(range=_focus_range(req.visc_min, req.visc_max, req.visc_target, predicted_visc, 0.005))
    figure.update_xaxes(title_text="冻力 (g)", automargin=True, zeroline=False, gridcolor="#E2E9EB")
    figure.update_yaxes(title_text="勃氏粘度 (mPa·s)", automargin=True, zeroline=False, gridcolor="#E2E9EB")
    figure.update_layout(height=480, margin=dict(l=60, r=25, t=20, b=65),
                         plot_bgcolor="#FCFDFC", paper_bgcolor="white", hovermode="closest",
                         legend=dict(orientation="h", y=-0.18, x=0, font=dict(size=13)))
    return figure
