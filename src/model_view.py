"""Explain the same order, inventory coefficients and objective used by HiGHS."""
from collections import defaultdict

import streamlit as st

from .data_loader import SOURCE_CALIBRATION, STATUTORY_SAFETY_CEILINGS, STRATEGY_LABELS
from .style_profile import style_bound
from .milp_engine import (
    BASE_MASS_COST, BLOOM_ERROR_SCALE, DEFAULT_SOLVE_BUDGET_SECONDS, QUALITY_BOUNDS,
    RANKING_POLICY, STRATEGY_PROFILES, TAIL_BLOOM_SHARE, TAIL_STOCK_SCALE_KG, VISC_ERROR_SCALE,
    _effective_bv, filter_and_precheck,
    validate_request_inputs,
)


# Optional averages share the model builder's actual measurements and bound names.
# Labels, reporting units and JSON output keys belong to the presentation layer.
METRICS = {
    "bloom": ("冻力", "g", "effective_bloom"),
    "visc": ("勃氏粘度", "mPa·s", "effective_visc"),
    "bloom_spread": ("入选原料冻力极差", "g", "bloom_spread"),
    "color": ("色泽", "号", "weighted_color"),
    "moisture": ("水分", "%", "weighted_moisture"),
    "visc_drop": ("粘度下降率", "%", "weighted_visc_drop"),
    "ph": ("pH", "无量纲", "weighted_ph"),
    "cond": ("电导率", "μS/cm", "weighted_cond"),
    "trans_450": ("450 nm 透光率", "%", "weighted_trans_450"),
    "trans_620": ("620 nm 透光率", "%", "weighted_trans_620"),
    "black": ("黑点", "个", "weighted_black"),
    "fiber": ("纤维", "根", "weighted_fiber"),
    "so2": ("二氧化硫", "ppm", "weighted_so2"),
    "chromium": ("铬", "ppm", "weighted_chromium"),
}


def quality_rows(req):
    """Order-level constraint map, including disabled metrics for auditing."""
    bounds = {
        "bloom": ["bloom_min", "bloom_max"], "visc": ["visc_min", "visc_max"],
        "bloom_spread": ["bloom_spread_max"],
        "so2": ["so2_max"], "chromium": ["chromium_max"],
    }
    measurements = {
        "bloom": "bloom", "visc": "viscosity", "bloom_spread": "bloom",
        "so2": "effective_so2", "chromium": "effective_chromium",
    }
    for bound, measurement, _ in QUALITY_BOUNDS:
        key = bound.rsplit("_", 1)[0]
        bounds.setdefault(key, []).append(bound)
        measurements[key] = measurement

    rows = []
    for key, (label, unit, output) in METRICS.items():
        fields = [f for f in bounds[key] if f not in req.omitted_quality_bounds]
        active = key not in req.disabled_quality
        permanent = key in ("so2", "chromium")
        limits = [style_bound(req, k) for k in fields]
        if permanent:
            limits[0] = min(limits[0], STATUTORY_SAFETY_CEILINGS[fields[0]])
        if not fields:
            rule = "仅优化目标值"
        elif len(fields) == 2:
            rule = f"{limits[0]:g} ≤ 值 ≤ {limits[1]:g}"
        else:
            relation = "≥" if fields[0].endswith("_min") else "≤"
            rule = f"值 {relation} {limits[0]:g}"
        meaning = "按实投 kg 加权"
        if key == "bloom_spread":
            meaning = "入选库存原始冻力最大值 − 最小值"
        elif key in ("bloom", "visc") and req.use_calibration:
            meaning = "逐皮种校准后按投料量加权"
        rows.append({
            "指标": label, "单位": unit, "本单状态": "必检" if permanent else ("启用" if active else "停用"),
            "生效界限": rule if active else "—", "计算口径": meaning,
            "库存系数": measurements[key], "订单字段": " / ".join(fields), "结果字段": output,
        })
    return rows


def _render_selection(req, eligible):
    W = req.target_weight_kg
    high = W + req.weight_overflow_kg
    st.markdown("**实际选材与投料重量**")
    st.latex(rf"X_b=\sum_{{i:\,b(i)=b}}x_i,\quad S=\{{b:X_b>0\}},\quad "
             rf"T=\sum_{{b\in S}}X_b,\qquad {W:g}\le T\le {high:g}")
    st.caption("i 为库存单元，b 为半成品批号，xᵢ 与 Xᵦ 分别为单元和整批实投量，单位均为 kg。S 只含实际投料的批号。")
    spread = r"\Delta_X=\max_{b\in S}X_b-\min_{b\in S}X_b"
    if req.max_weight_spread_kg is not None:
        spread += rf"\le {req.max_weight_spread_kg:g}\ \mathrm{{kg}}"
    st.latex(rf"{req.min_batches}\le |S|\le {req.max_batches},\qquad " + spread)
    st.caption("同一皮种可以选多个批号。批次数为 |S|；皮种数按实际投入的原料皮种去重。单批投料时重量差为 0。"
               + ("本单未设置批间重量差上限。" if req.max_weight_spread_kg is None else ""))
    modes = req.preferred_strategies or [req.preferred_strategy]
    if eligible and (req.max_weight_spread_kg is not None or "uniform_weights" in modes):
        stocks = defaultdict(int)
        for item in eligible:
            stocks[item.batch_id] += item.stock_kg
        M = min(max(stocks.values()), high)
        st.markdown("**投料差怎样进入线性模型**")
        st.latex(rf"H\ge X_b,\quad L\le X_b+{M:g}(1-y_b),\quad "
                 rf"0\le L\le H\le {M:g},\quad d=H-L")
        st.caption("yᵦ=1 表示批号 b 实际入选。H 包住最大投料量，L 包住入选批号的最小投料量。"
                   "对 d 限幅即可限制实际极差，最小化 d 即可寻找最均匀的配比。")
    if req.demo_share_max < 100:
        st.latex(rf"\sum_{{i\in I_{{\mathrm{{demo}}}}}} x_i\le {req.demo_share_max/100:g}\,T")
        st.caption(f"演示记录由库存标记识别，按所有演示记录的合计用量占实际总重计，上限 {req.demo_share_max:g}%。")
    else:
        st.caption("演示料占比上限为 100%，本单允许在库存和其他约束范围内使用演示记录。")

    st.markdown("**库存取用与起配量**")
    st.write(f"每个入选批号至少投 {req.min_use_kg:g} kg。"
             + ("尾料整批清仓已启用；合规结余小于起配量时，须全部取尽。"
                if req.allow_tail_full_clear else "本单按通常起配量执行。"))
    st.write("允许皮种 · " + ("、".join(req.allowed_sources) or "全部") +
             "　必用批号 · " + ("、".join(req.locked_batches) or "无") +
             "　排除批号 · " + ("、".join(req.excluded_batches) or "无"))
    sample = next((b for b in eligible if b.batch_id in req.locked_batches), next(iter(eligible), None))
    if sample:
        terms = "+".join(f"{v}z_{{{j}}}" for j, v in enumerate(sample.bags[:6], 1))
        if len(sample.bags) > 6:
            terms += r"+\cdots"
        st.caption(f"库存单元示例　{sample.batch_id}，库存 {sample.stock_kg:,} kg；zⱼ 表示整领取袋，s 表示从一只库存袋称取的整数 kg。")
        st.latex(rf"x={terms}+s,\quad z_j\in\{{0,1\}},\quad 0\le x\le {sample.stock_kg}")
    st.caption(f"订单最多拆 {req.max_split_bags} 袋，每批最多拆一袋。被拆袋的取出量及余量均至少 {req.min_split_kg} kg。")


def _render_quality(req, eligible):
    st.markdown("**用量加权的预测**")
    st.latex(r"\bar q=\frac{\sum_i q_i x_i}{T},\qquad "
             r"L_q T\le \sum_i q_i x_i\le U_q T")
    st.caption("质量区间在模型里是线性不等式。只有上限或下限的指标只取相应一侧。冻力极差使用入选原料的原始测值。")
    st.dataframe(quality_rows(req), hide_index=True, width="stretch")
    st.write(f"冻力目标中心 {req.bloom_target:g} g，粘度目标中心 {req.visc_target:g} mPa·s。"
             "上下限决定是否可行；目标中心在相应的精度策略中决定优先程度。")
    sample = next((b for b in eligible if b.batch_id in req.locked_batches), next(iter(eligible), None))
    if sample:
        eb, ev = _effective_bv(sample, req.use_calibration)
        kb, kv = SOURCE_CALIBRATION.get(sample.source, (1.0, 1.0)) if req.use_calibration else (1.0, 1.0)
        st.caption(f"生效系数示例　{sample.batch_id} · {sample.source}　"
                   f"冻力 {sample.bloom:g} × {kb:g} = {eb:g} g；"
                   f"粘度 {sample.viscosity:g} × {kv:g} = {ev:g} mPa·s。")
    st.caption("皮种校准开关只作用于冻力与粘度的混配预测；无配置的皮种倍率为 1。"
               "质量加权线性预测（包括 pH）属于工艺假设，其误差需用独立成品实测验证。")


def _render_admission(req, pool, eligible, reasons, blocks, warnings):
    st.write(f"上传 {len(pool)} 条库存记录，准入候选 {len(eligible)} 条，候选账面结余合计 "
             f"{sum(b.stock_kg for b in eligible):,} kg。起配、袋重组合、质量和订单条件继续限制可投用量。")
    counts = [f"{key} {value} 次" for key, value in reasons.items() if value]
    if counts:
        st.caption("触发的检查可重叠 · " + "，".join(counts))
    for message in [*blocks, *warnings]:
        st.warning(message)
    st.dataframe([
        {"逐项检查": "批号、库位与子袋", "本单准入要求": "库存单元可辨识，结余与袋重可核对，皮种在准入范围，必用批号可用。"},
        {"逐项检查": "水分 / 450 nm 透光率", "本单准入要求": f"单元水分 ≤ {req.batch_moisture_max:g}%，450 nm 透光率 ≥ {req.batch_trans_450_min:g}%。"},
        {"逐项检查": "过氧化物 / SO₂ / 铬", "本单准入要求": f"过氧化物读值 ≤ {req.peroxide_max:g}，SO₂ ≤ {req.batch_so2_max:g} ppm，铬 ≤ {min(req.chromium_max, STATUTORY_SAFETY_CEILINGS['chromium_max']):g} ppm。"},
        {"逐项检查": "微生物", "本单准入要求": "菌落、霉菌、大肠杆菌、沙门氏菌及杂菌备注共同判定状态。FAIL 排除。"
         + ("△ 待复检允许进入试算。" if req.allow_pending_micro else "△ 待复检排除。")},
        {"逐项检查": "安全项缺测", "本单准入要求": "缺测记录允许参与试算。" if req.allow_unmeasured_safety else "缺测记录排除。"},
    ], hide_index=True, width="stretch")
    st.caption("SO₂ 的计算单位为 ppm（mg/kg）。源表标 mL 的原值需由质检确认检测法与换算关系。"
               "同批任一库位确证微生物不合格或实测硬安全项超限，整批禁用。缺测按该库位的准入设置处理。")


def objective_formula(mode, req):
    W = req.target_weight_kg
    simple = {
        "customer_priority": r"\operatorname{lexmin}\; (E,\ \sum_i p_i x_i,\ |S|,\ H)",
        "historical_recipe": r"\min\;\left||S|-N_{50}\right|+\frac{\max(0,\Delta_X-D_{75})}{T_{\max}+1}",
        "feasible_only": r"\min 0", "compact_batch": r"\min |S|",
        "uniform_weights": r"\min \Delta_X", "min_sources": r"\min |\{g(i):x_i>0\}|",
        "min_partial_batches": r"\min\sum_{b\in S}\mathbf{1}[X_b<K_b]",
        "min_pieces": r"\min\sum_i\left(\sum_j z_{ij}+u_i\right)",
        "min_overweight": rf"\min (T-{W:g})", "min_split": r"\min\sum_i u_i",
        "min_split_weight": r"\min\sum_i s_i",
        "min_bloom_error": r"\min D_B", "min_visc_error": r"\min D_V",
    }
    if mode in simple:
        return simple[mode]
    _, _, weights = STRATEGY_PROFILES[mode]
    wb = 0 if "bloom" in req.disabled_quality else weights["w_bloom"]
    wv = 0 if "visc" in req.disabled_quality else weights["w_visc"]
    return (rf"\min\; {wb:g}D_B+{wv:g}D_V+{weights['w_split']:g}\sum_i u_i"
            rf"+{weights['w_batch']:g}|S|"
            rf"+\frac{{1}}{{{W:g}}}\sum_i\left({weights['w_fifo']:g}f_i+{weights['w_tail']:g}t_i+{BASE_MASS_COST:g}\right)x_i")


def _render_objectives(req, eligible):
    modes = req.preferred_strategies or [req.preferred_strategy]
    for mode in modes:
        st.markdown(f"**{STRATEGY_LABELS.get(mode, mode)}**")
        st.latex(objective_formula(mode, req))
        st.caption(STRATEGY_PROFILES[mode][1])
        if mode == "min_sources":
            st.latex(r"y_i\le a_{g(i)},\qquad "
                     r"a_g\le \sum_{i:\,g(i)=g}y_i,\qquad a_g\in\{0,1\}")
            st.caption("yᵢ 表示是否使用库存单元 i。任一该皮种单元被选中时 a 就取 1；使用多个相同皮种仍只计一次。")
    if any(mode in ("min_bloom_error", "min_visc_error") or STRATEGY_PROFILES[mode][2] for mode in modes):
        W = req.target_weight_kg
        st.markdown("**目标偏差采用请求重量归一化**")
        st.latex(rf"D_B=\frac{{|\sum_i(B_i-{req.bloom_target:g})x_i|}}{{{BLOOM_ERROR_SCALE*W:g}}},\qquad "
                 rf"D_V=\frac{{|\sum_i(V_i-{req.visc_target:g})x_i|}}{{{VISC_ERROR_SCALE*W:g}}}")
        st.caption(f"Bᵢ、Vᵢ 是这单生效的冻力与粘度系数。两个分母分别为请求重量乘以 {BLOOM_ERROR_SCALE:g} g 和 {VISC_ERROR_SCALE:g} mPa·s。"
                   "当允许超投时，同一预测误差的分子随实际投料量增加。")
    if eligible and any(STRATEGY_PROFILES[m][2] for m in modes):
        age = max(1, max(b.age_days for b in eligible))
        bloom = max(1, max(b.bloom for b in eligible))
        st.latex(rf"f_i=1-\frac{{a_i}}{{{age:g}}},\qquad "
                 rf"t_i={TAIL_BLOOM_SHARE:g}\,\frac{{B_i^{{\mathrm{{raw}}}}}}{{{bloom:g}}}"
                 rf"+{1-TAIL_BLOOM_SHARE:g}\min\!\left(1,\frac{{K_i}}{{{TAIL_STOCK_SCALE_KG:g}}}\right)")
        st.caption("aᵢ 为距库存样本最近检验日期的天数，Bᵣₐw 为原始冻力，Kᵢ 为库存单元结余 kg。"
                   "系数 f 偏好日期较早的库存，t 偏好低冻力、小结余库存。")
    st.caption("g(i) 为皮种，Kᵦ 为该批的合规库存，uᵢ 表示拆取一袋，sᵢ 为拆取 kg。"
               "各策略独立求解；备选搜索可施加差异化约束。界限与 Gap 对应该次目标及搜索范围。")
    st.markdown("**候选如何排序**")
    st.write(RANKING_POLICY)
    st.caption(f"默认整单求解预算 {DEFAULT_SOLVE_BUDGET_SECONDS:g} 秒。质量预测误差按本单指标单位查看；Gap 反映目标值的最优性差距。")


def _render_diagnostics():
    st.markdown("**约束冲突的分层诊断**")
    st.latex(r"L_qT-e_q^-\le\sum_i q_i x_i\le U_qT+e_q^+,\quad e_q^\pm\ge 0")
    st.latex(r"\min_{\mathrm{lex}}(F_1,F_2,F_3),\qquad F_k=\sum_{r\in k}e_r/d_r")
    st.caption("dᵣ 是该条约束的固定尺度。第一层处理冻力与粘度；第二层处理已启用的其他加权质量指标；"
               "第三层处理选材数量、起配量、冻力极差、投料量差、演示料占比和拆袋总数。"
               "库存取用、必用与禁用、SO₂ 与铬的硬边界继续生效。逐层求解状态决定最优性结论。")
    st.markdown("**从结果到签发**")
    st.write("按 strategy_runs[].solution_id 对应到方案；状态、界限和 Gap 随策略记录。"
             "对所选方案核对 items[].used_kg、各批汇总、皮种与质量校验，再检查 can_issue_order 和 issuance_block_reasons。"
             "弹性解仅供诊断；调整后的参数需经确认并重新严格求解。")
    st.caption("等电点只作加权预测；灰分保留库存实测记录。样表的透明度、高温、孢子栏未设置成品约束。"
               "网目、包装、混合时长、订单日期等为订单资料。上述字段的业务验收应另行核对。")


def render_model(req, quality_labels, pool):
    """Render the audited equation view; quality_labels is retained for existing callers."""
    errors = validate_request_inputs(req)
    if errors:
        for message in errors:
            st.error(message)
        return
    eligible, reasons, _, _, _, _, blocks, warnings = filter_and_precheck(pool, req)
    if req.recipe_only:
        st.markdown("**投料范围**")
        st.latex(rf"{req.target_weight_kg} \le \sum_i x_i \le {req.target_weight_kg + req.weight_overflow_kg}")
        active = [row for row in quality_rows(req) if row["本单状态"] == "启用"]
        if active:
            st.markdown("**本单质量要求**")
            st.dataframe(active, hide_index=True, width="stretch")
            if any(row["计算口径"] != "入选库存原始冻力最大值 − 最小值" for row in active):
                st.latex(r"\bar q=\frac{\sum_i q_ix_i}{\sum_i x_i}")
        rows = []
        def add(label, active, rule):
            if active:
                rows.append({"本单要求": label, "模型怎样执行": rule})
        lots = {b.batch_id for b in pool}
        add("使用批数", req.min_batches > 1 or req.max_batches < len(lots),
            f"{req.min_batches} ≤ 实际投料的不同批号数 ≤ {req.max_batches}，同批多库位合计一次")
        add("单批起配量", req.min_use_kg > 0, f"每个入选批号合计至少 {req.min_use_kg} kg")
        add("允许尾料清仓", req.allow_tail_full_clear, "库存不足起配量的批号，启用时整批取尽")
        add("必选批次", req.locked_batches, "以下每个批号均须投料：" + "、".join(req.locked_batches))
        add("禁用批次", req.excluded_batches, "剔除以下批号：" + "、".join(req.excluded_batches))
        add("允许皮种", req.allowed_sources and set(req.allowed_sources) != {b.source for b in pool},
            "仅使用 " + "、".join(req.allowed_sources))
        add("演示批次占比", req.demo_share_max < 100, f"演示料合计 ≤ 实投总重 × {req.demo_share_max:g}%")
        add("拆袋数", req.max_split_bags < len(pool), f"部分领用的袋数 ≤ {req.max_split_bags}")
        add("拆取与留存", req.min_split_kg > 1, f"部分领用时，拆取和剩余各 ≥ {req.min_split_kg} kg")
        add("皮种校准", req.use_calibration, "按每批皮种修正系数计算冻力与粘度")
        if rows:
            st.dataframe(rows, hide_index=True, width="stretch")
        if req.max_weight_spread_kg is not None:
            st.latex(rf"\max_{{b\in S}}X_b-\min_{{b\in S}}X_b\le {req.max_weight_spread_kg}")
        for mode in req.preferred_strategies or [req.preferred_strategy]:
            st.write(STRATEGY_LABELS[mode], "·", STRATEGY_PROFILES[mode][1])
            st.latex(objective_formula(mode, req))
        return
    selection, quality, admission, objectives, diagnostics = st.tabs(
        ["选材与配比", "成品质量指标", "逐批准入", "本单目标函数", "诊断与签发"]
    )
    with selection:
        _render_selection(req, eligible)
    with quality:
        _render_quality(req, eligible)
    with admission:
        _render_admission(req, pool, eligible, reasons, blocks, warnings)
    with objectives:
        _render_objectives(req, eligible)
    with diagnostics:
        _render_diagnostics()
