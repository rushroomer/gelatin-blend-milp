"""Business-facing projection of a recipe and the properties requested for it."""

from .data_loader import OPTIONAL_QUALITY
from .milp_engine import QUALITY_BOUNDS, _effective_bv

MEASUREMENT = {bound.rsplit("_", 1)[0]: attr for bound, attr, _ in QUALITY_BOUNDS}
MEASUREMENT.update(bloom="bloom", viscosity="viscosity", bloom_spread="bloom")


from .attributes import NUMBERS
MEASUREMENT.update({"attribute_"+key:key for key in NUMBERS})

def target_delta(check_key, value, request):
    key = {"bloom": "bloom_target", "viscosity": "visc_target"}.get(check_key)
    if request.get("preferred_strategy") == "customer_priority" and key and key.removesuffix("_target") not in request.get("precision_targets", []):
        return None
    return round(value - request[key], 9) if key and key in request else None


def quality_rows_for_sheet(req, sol):
    request = req.canonical_business_dict()
    rows = []
    for check in sol.qa_checks:
        row = {"属性": check.metric_name, "订单要求": check.rule_desc, "配方预测": check.predicted_value,
               "单位": check.unit, "结果": ("超出范围" if check.status == "RED" else "含估值，待核对" if check.evidence_status == "INCLUDES_ESTIMATES" else "已计算" if check.rule_desc.startswith("目标") else "在范围内")}
        delta = target_delta(check.metric_key, check.predicted_value, request)
        if delta is not None:
            row["与目标偏差"] = delta
        rows.append(row)
    return rows


def ingredient_rows(req, sol):
    rows = []
    for item in sol.items:
        row = {"批号": item.batch_id, "库位": item.storage_unit_id or f"原表第 {item.source_row} 行",
               "皮种": item.source, "投料 (kg)": item.used_kg, "占比 (%)": item.weight_ratio_pct}
        bloom, viscosity = _effective_bv(item, req.use_calibration)
        for check in sol.qa_checks:
            key = check.metric_key
            if key not in MEASUREMENT:
                continue
            value = bloom if key == "bloom" else viscosity if key == "viscosity" else getattr(item, MEASUREMENT[key])
            label = "批次原始冻力" if key == "bloom_spread" else check.metric_name
            row[f"{label} ({check.unit})"] = value
        for key in req.attributes:
            if key in NUMBERS and "attribute_"+key not in {c.metric_key for c in sol.qa_checks}:
                name,unit=NUMBERS[key]
                row[f"准入 · {name} ({unit})"]=getattr(item,key)
        if "material_cost" in sol.ranking_objectives:
            row["单价（元/kg）"] = item.unit_cost_per_kg
            row["原料金额（元）"] = round(item.used_kg * item.unit_cost_per_kg, 6)
        rows.append(row)
    return rows


def project_report(result):
    """Use the same compact solution for the solve response and downstream selection."""
    request = result["effective_request"]
    modes = request.get("preferred_strategies") or [request.get("preferred_strategy")]
    if "historical_recipe" in modes or ("customer_priority" in modes and request.get("use_history_preference") and not request.get("style_profile",{}).get("objectives")):
        from .history_habits import history_profile
        reference = history_profile(request.get("spec"), request.get("target_weight_kg"))
        if reference is not None:
            result["history_reference"] = dict(reference)
    properties = set(OPTIONAL_QUALITY) - set(request.get("disabled_quality", []))
    properties = {"viscosity" if key == "visc" else key for key in properties}
    item_keys = {"batch_id", "storage_unit_id", "source_row", "source", "used_kg", "weight_ratio_pct",
                 "whole_bags_picked", "split_taken_kg", "split_bag_orig_kg", "split_leftover_kg"}
    item_keys.update(("bloom","viscosity","qty_display","order_remark","pieces_count","stock_kg", "remaining_stock_kg", "remaining_bags_after", "test_date", "age_days"))
    item_keys.update(k for k in request.get("attributes",{}) if k in NUMBERS)
    item_keys.update(MEASUREMENT[key] for key in properties)
    base_keys = {"solution_id", "strategy_code", "strategy_name", "matched_strategies", "is_feasible_strict",
                 "can_issue_order", "solve_status", "total_kg", "batch_count", "lot_weights_kg", "violations",
                 "priority_stages", "ranking_objectives", "objective_scope", "optimality_proof", "items", "qa_checks"}
    for index, sol in enumerate(result["solutions"]):
        priced = "material_cost" in sol["ranking_objectives"]
        sol["items"] = [{k: v for k, v in item.items() if k in item_keys or (priced and k == "unit_cost_per_kg")} for item in sol["items"]]
        for check in sol["qa_checks"]:
            check.pop("margin_desc", None)
            delta = target_delta(check["metric_key"], check["predicted_value"], request)
            if delta is not None:
                check["target_deviation"] = delta
        result["solutions"][index] = {k: v for k, v in sol.items() if k in base_keys}
    preferences = request.get("style_profile", {}).get("objectives", [])
    if "customer_priority" in modes and result.get("solutions"):
        scored = result["solutions"][0]["ranking_objectives"]
        result["cost_comparison"] = ("INCLUDED" if "material_cost" in scored else
                                     "NOT_REQUESTED" if preferences else "SKIPPED_INCOMPLETE_PRICES")
    result["effective_field_sources"] = {k: v for k, v in result["effective_field_sources"].items() if k in request}
    result["filtered_reasons"] = {k: v for k, v in result["filtered_reasons"].items() if v}
    if result.get("is_strictly_feasible"):
        result["next_action_guide"] = "选择配方方案"
        result["responsible_role"] = "配方员"
        if modes == ["customer_priority"]:
            stages = result["solutions"][0]["priority_stages"]
            result["ranking_policy"] = " → ".join(["客户参数要求", *(s["label"] for s in stages)])
        else:
            result["ranking_policy"] = "按本单所选策略排序，同一配方合并展示。"
