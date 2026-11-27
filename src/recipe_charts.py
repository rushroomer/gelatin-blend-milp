"""Plot the target window and ingredient measurements in the solver's units."""
from html import escape
from math import fsum

import plotly.graph_objects as go

from .milp_engine import _effective_bv


def _focus_range(lower, upper, target, prediction, min_span):
    left = min(lower, target, prediction)
    right = max(upper, target, prediction)
    margin = max((right - left) * 0.40, min_span)
    return [left - margin, right + margin]


def quality_map(pool, req, sol, *, focus):
    bloom_on = "bloom" not in req.disabled_quality
    visc_on = "visc" not in req.disabled_quality
    picked = {(it.batch_id, it.storage_unit_id, it.source_row): it for it in sol.items}
    # Bounds can be tighter than the rounded KPI labels. Plot the model's actual centroid.
    selected_values = [(_effective_bv(it, req.use_calibration), it.used_kg) for it in sol.items]
    predicted_bloom = fsum(coords[0] * kg for coords, kg in selected_values) / sol.total_kg
    predicted_visc = fsum(coords[1] * kg for coords, kg in selected_values) / sol.total_kg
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
