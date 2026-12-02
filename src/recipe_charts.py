"""Plot the target window and ingredient measurements in the solver's units."""
from collections import Counter
from html import escape
from math import fsum

import plotly.graph_objects as go

from .milp_engine import _effective_bv
from .style_profile import style_bound


def lot_colors(lots):
    palette = ["#176e92", "#a64e20", "#427431", "#78539e", "#a63f63", "#007973", "#655b27", "#475caa"]
    unique = sorted(set(lots))
    return {lot: palette[i] if i < len(palette) else f"hsl({(i*137.5)%360:.2f},55%,40%)"
            for i,lot in enumerate(unique)}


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
    colors = lot_colors(sol.lot_weights_kg)
    blend = _blend_prediction(req, sol)
    values = [_effective_bv(item, req.use_calibration) for item in selected] + [blend]
    headers, scales = [], {}
    for axis, (key, name, unit) in enumerate((("bloom", "冻力", "g"), ("visc", "勃氏粘度", "mPa·s"))):
        enabled = key not in req.disabled_quality
        if req.recipe_only and not enabled:
            continue
        lo, target, hi = (style_bound(req, f"{key}_{part}") for part in ("min", "target", "max"))
        anchors = [pair[axis] for pair in values]
        if enabled:
            anchors.extend(v for s,v in zip(("min","target","max"),(lo,target,hi)) if key+"_"+s not in req.omitted_quality_bounds)
        start, end = min(anchors), max(anchors)
        pad = (end - start) * 0.06 if end > start else (0.01 if axis == 0 else 0.001)
        scales[axis] = (start-pad, end+pad, enabled, lo, target, hi)
        order = f"目标 <b>{target:.10g}</b> · 范围 {lo:.10g}–{hi:.10g}" if enabled else "本单未设置目标"
        if enabled:
            boundaries = [s for s in ("min","max") if key+"_"+s not in req.omitted_quality_bounds]
            rule = f"范围 {lo:.10g}–{hi:.10g}" if len(boundaries)==2 else f"≥ {lo:.10g}" if boundaries==["min"] else f"≤ {hi:.10g}" if boundaries else ""
            aim = "" if key+"_target" in req.omitted_quality_bounds else f"目标 <b>{target:.10g}</b>"
            order = " · ".join(filter(None,(aim,rule)))
        headers.append(f'<div><strong>{name} <small>({unit})</small></strong><div class="bc-sub">{order}</div></div>')

    def reading(n):
        return f"{n:.6f}".rstrip("0").rstrip(".")

    def metric_cell(axis, value, color, share):
        left, right, enabled, lo, target, hi = scales[axis]
        def pos(n):
            return 100 * (n-left) / (right-left)
        marks, delta = "", ""
        key = ("bloom", "visc")[axis]
        if enabled and not {key+"_min",key+"_max"}.issubset(req.omitted_quality_bounds):
            low_pos = 0 if key+"_min" in req.omitted_quality_bounds else pos(lo)
            high_pos = 100 if key+"_max" in req.omitted_quality_bounds else pos(hi)
            marks = f'<i class="bc-band" style="left:{low_pos:.5f}%;width:{high_pos-low_pos:.5f}%"></i>'
        if enabled and key+"_target" not in req.omitted_quality_bounds:
            marks += f'<i class="bc-target" style="left:{pos(target):.5f}%"></i>'
            diff = value - target
            if abs(diff) < 1e-9:
                delta = "与目标相同"
            else:
                amount = reading(abs(diff)) if abs(diff) >= 1e-6 else "&lt;0.000001"
                delta = ("高 " if diff > 0 else "低 ") + amount
        marks += f'<i class="bc-dot" style="left:{pos(value):.5f}%;background:{color}"></i>'
        contribution = f" · 贡献 {share * value / blend[axis]:.1%}" if share is not None and blend[axis] else ""
        return (f'<div class="bc-cell" title="{value:.10g}">'
                f'<div class="bc-values"><b>{reading(value)}</b><small>{delta}{contribution}</small></div>'
                f'<div class="bc-track" aria-hidden="true">{marks}</div></div>')

    def row(label, detail, pair, css="", color="#ac4c2c", share=None):
        return (f'<div class="bc-row {css}"><div><strong style="border-left:4px solid {color};padding-left:5px">{label}</strong><div class="bc-sub">{detail}</div></div>'
                + "".join(metric_cell(i, pair[i],color,share) for i in scales) + '</div>')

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
        rows.append(row(escape(item.batch_id), detail, pair, color=colors[item.batch_id],share=item.used_kg/sol.total_kg))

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


def quality_map(pool, req, sol, *, focus=False, selected_only=False):
    bloom_on = "bloom" not in req.disabled_quality
    visc_on = "visc" not in req.disabled_quality
    picked = {(it.batch_id, it.storage_unit_id, it.source_row): it for it in sol.items}
    # Bounds can be tighter than the rounded KPI labels. Plot the model's actual centroid.
    predicted_bloom, predicted_visc = _blend_prediction(req, sol)
    figure = go.Figure()
    if not selected_only:
        xs, ys, details = [], [], []
        for batch in pool:
            if (batch.batch_id, batch.storage_unit_id, batch.source_row) in picked:
                continue
            x, y = _effective_bv(batch, req.use_calibration)
            xs.append(x)
            ys.append(y)
            label = escape(batch.batch_id)
            if batch.storage_unit_id:
                label += " · " + escape(batch.storage_unit_id)
            details.append(f"{label}<br>{escape(batch.source)} · 库存 {batch.stock_kg:,} kg")
        if xs:
            figure.add_scatter(x=xs, y=ys, mode="markers", name="其他库存", text=details,
                               marker=dict(size=7, color="#AAB8C4", line=dict(color="white", width=1)),
                               hovertemplate="%{text}<br>冻力 %{x:.2f} g · 粘度 %{y:.4f} mPa·s<extra></extra>")

    # Coincident measurements share a bubble; keep every issuing location in its tooltip.
    groups = {}
    for item in sorted(sol.items, key=lambda it: (-it.used_kg, it.batch_id, it.source_row)):
        groups.setdefault(_effective_bv(item, req.use_calibration), []).append(item)
    colors = lot_colors(sol.lot_weights_kg)
    points = list(groups)
    amounts = [sum(it.used_kg for it in groups[p]) for p in points]
    details = {}
    for p, amount in zip(points, amounts):
        lines = [f"{escape(it.batch_id)} · {escape(it.storage_unit_id) if it.storage_unit_id else f'原表第 {it.source_row} 行'} · {it.used_kg:,} kg"
                 for it in groups[p]]
        lines.append(f"合计 {amount:,} kg · 占配方 {amount / sol.total_kg:.1%}")
        details[p] = "<br>".join(lines)
    labels = []
    positions = []
    if selected_only and len(points) <= 8:
        # Close neighbours on the same horizontal line get labels on opposite sides.
        span_x = max(p[0] for p in points) - min(p[0] for p in points)
        span_y = max(p[1] for p in points) - min(p[1] for p in points)
        for i, p in enumerate(points):
            lots = sorted({it.batch_id for it in groups[p]})
            labels.append(escape(lots[0]) if len(lots) == 1 else f"{len(lots)} 个批号")
            nearby = {positions[j] for j, q in enumerate(points[:i])
                      if abs(p[0]-q[0]) <= .16 * span_x and abs(p[1]-q[1]) <= .14 * span_y}
            positions.append(next((v for v in ("top center", "bottom center") if v not in nearby), "top center"))
    figure.add_scatter(x=[p[0] for p in points], y=[p[1] for p in points], name="入选半成品",
                       mode="markers+text" if labels else "markers", text=labels or list(details.values()),
                       textposition=positions or "top center", textfont=dict(color="#294856", size=12),
                       customdata=list(details.values()), cliponaxis=False,
                       marker=dict(color=[colors[groups[p][0].batch_id] if len({i.batch_id for i in groups[p]})==1 else "#59646e" for p in points], opacity=.9, size=amounts, sizemode="area",
                                   sizeref=2 * max(amounts) / 46**2, sizemin=3,
                                   line=dict(color="white", width=1.5)),
                       hovertemplate="%{customdata}<br>冻力 %{x:.6~f} g · 粘度 %{y:.6~f} mPa·s<extra></extra>")

    edge = dict(color="#278672", width=1.6)
    area = dict(fillcolor="rgba(66, 162, 133, 0.10)", line=edge, layer="below",
                name="订单允许范围", showlegend=True)
    if bloom_on and visc_on:
        keys = ("bloom_min","bloom_max","visc_min","visc_max")
        if not set(keys).intersection(req.omitted_quality_bounds):
            figure.add_shape(type="rect", x0=style_bound(req,keys[0]), x1=style_bound(req,keys[1]),
                             y0=style_bound(req,keys[2]), y1=style_bound(req,keys[3]), **area)
        else:
            for key in keys:
                if key not in req.omitted_quality_bounds:
                    if key.startswith("bloom"): figure.add_vline(x=style_bound(req,key),line=edge)
                    else: figure.add_hline(y=style_bound(req,key),line=edge)
        if not {"bloom_target", "visc_target"}.intersection(req.omitted_quality_bounds):
            figure.add_scatter(x=[req.bloom_target], y=[req.visc_target], name="订单目标", mode="markers",
                               marker=dict(symbol="circle-open", size=24, color="#127557", line=dict(width=3)),
                               hovertemplate="订单目标<br>%{x:g} g · %{y:g} mPa·s<extra></extra>")
        elif "bloom_target" not in req.omitted_quality_bounds:
            figure.add_vline(x=req.bloom_target, line=dict(color="#278672", dash="dot"), annotation_text="冻力目标")
        elif "visc_target" not in req.omitted_quality_bounds:
            figure.add_hline(y=req.visc_target, line=dict(color="#278672", dash="dot"), annotation_text="粘度目标")
    elif bloom_on:
        figure.add_vrect(x0=req.bloom_min, x1=req.bloom_max, **area)
        figure.add_vline(x=req.bloom_target, line=dict(color="#278672", dash="dot"))
    elif visc_on:
        figure.add_hrect(y0=req.visc_min, y1=req.visc_max, **area)
        figure.add_hline(y=req.visc_target, line=dict(color="#278672", dash="dot"))

    aim_x = bloom_on and "bloom_target" not in req.omitted_quality_bounds
    aim_y = visc_on and "visc_target" not in req.omitted_quality_bounds
    if selected_only and (aim_x or aim_y):
        for x, y in points:
            figure.add_shape(type="line", x0=x, y0=y,
                             x1=req.bloom_target if aim_x else x, y1=req.visc_target if aim_y else y,
                             line=dict(color="rgba(44,105,113,.58)", width=1.5, dash="dot"), layer="below")

    coincident = details.get((predicted_bloom, predicted_visc))
    figure.add_scatter(x=[predicted_bloom], y=[predicted_visc], mode="markers",
                       name="配方预测", marker=dict(symbol="diamond", size=12, color="#BD492B",
                                               line=dict(width=1.2, color="white")),
                       text=[coincident or ""],
                       hovertemplate="配方预测<br>%{x:.6~f} g · %{y:.6~f} mPa·s"
                                     + ("<br>同位置半成品<br>%{text}" if coincident else "") + "<extra></extra>")
    if selected_only:
        for axis, metric, update, minimum_pad, prediction in (
            (0, "bloom", figure.update_xaxes, .5, predicted_bloom),
            (1, "visc", figure.update_yaxes, .005, predicted_visc),
        ):
            anchors = [p[axis] for p in points] + [prediction]
            if metric not in req.disabled_quality:
                anchors.extend(getattr(req, f"{metric}_{k}") for k in ("min", "target", "max")
                               if f"{metric}_{k}" not in req.omitted_quality_bounds)
            left, right = min(anchors), max(anchors)
            pad = max((right - left) * .10, minimum_pad)
            update(range=[left-pad, right+pad])
    elif focus and bloom_on:
        figure.update_xaxes(range=_focus_range(req.bloom_min, req.bloom_max, req.bloom_target, predicted_bloom, 0.5))
    if focus and visc_on and not selected_only:
        figure.update_yaxes(range=_focus_range(req.visc_min, req.visc_max, req.visc_target, predicted_visc, 0.005))
    figure.update_xaxes(title_text="冻力 (g)", automargin=True, zeroline=False, gridcolor="#E2E9EB")
    figure.update_yaxes(title_text="勃氏粘度 (mPa·s)", automargin=True, zeroline=False, gridcolor="#E2E9EB")
    figure.update_layout(height=440, margin=dict(l=52, r=22, t=20, b=64),
                         plot_bgcolor="#FCFDFC", paper_bgcolor="white", hovermode="closest",
                         hoverlabel=dict(align="left"), dragmode="pan",
                         legend=dict(orientation="h", y=-0.20, x=0, font=dict(size=13)))
    return figure
