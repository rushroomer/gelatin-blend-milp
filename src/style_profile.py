"""Business names and exact constraints shared by the order solver and capacity model."""

from collections import defaultdict
from datetime import date
from math import isfinite

OBJECTIVES = {
    "cost_first": "原料成本最低",
    "inventory_rotation": "优先轮转库存",
    "batch_lean": "使用批号最少",
}
METRIC_LABELS = {"bloom": "冻力", "visc": "粘度"}
PROFILE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "preferred_storage_units": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "objectives": {"type": "array", "items": {"enum": list(OBJECTIVES)}, "uniqueItems": True},
        **{
            key: {
                "type": "object",
                "additionalProperties": False,
                "properties": {m: {"type": "number", "minimum": 0} for m in METRIC_LABELS},
            }
            for key in ("safety_margin", "headroom")
        },
        "incompatible_sources": {
            "type": "array",
            "items": {
                "type": "array",
                "minItems": 2,
                "maxItems": 2,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
            },
        },
    },
}


def validate_style(req):
    p = req.style_profile
    if not isinstance(p, dict) or set(p) - PROFILE_SCHEMA["properties"].keys():
        return ["style_profile 包含未知设置，或格式不是对象。"]
    modes = p.get("objectives", [])
    if (
        not isinstance(modes, list)
        or any(not isinstance(k, str) or k not in OBJECTIVES for k in modes)
        or len(set(modes)) != len(modes)
    ):
        return ["请按优先顺序填写互不重复的配方偏好。"]
    units = p.get("preferred_storage_units", [])
    if not isinstance(units, list) or any(not isinstance(s, str) or not s.strip() for s in units):
        return ["优先库位需要非空库位名称。"]
    if (modes or units) and (req.preferred_strategies or req.preferred_strategy != "customer_priority"):
        return ["配方偏好排序与旧版独立策略不能同时指定。"]
    errors = []
    for key in ("safety_margin", "headroom"):
        settings = p.get(key, {})
        if not isinstance(settings, dict) or set(settings) - METRIC_LABELS.keys():
            return ["余量只支持冻力和粘度。"]
        for metric, value in settings.items():
            if type(value) not in (float, int) or not isfinite(value) or value < 0:
                return ["余量必须是有限非负数。"]
            if (
                metric in req.disabled_quality
                or metric + "_min" in req.omitted_quality_bounds
                or (key == "safety_margin" and metric + "_max" in req.omitted_quality_bounds)
            ):
                errors.append(f"请先填写{METRIC_LABELS[metric]}的相应规格边界，再设置余量。")
    for metric, label in METRIC_LABELS.items():
        if (metric in p.get("safety_margin", {}) or metric in p.get("headroom", {})) and (
            metric + "_max" not in req.omitted_quality_bounds
            and style_bound(req, metric + "_min") > style_bound(req, metric + "_max") + 1e-10
        ):
            errors.append(f"{label}余量超出订单区间，请减小余量。")
    pairs = p.get("incompatible_sources", [])
    if not isinstance(pairs, list) or any(
        not isinstance(pair, list)
        or len(pair) != 2
        or any(not isinstance(s, str) or not s.strip() for s in pair)
        or pair[0] == pair[1]
        for pair in pairs
    ):
        errors.append("每条来源隔离要求须指定两种不同的皮种。")
    return errors


def style_bound(req, key):
    value = getattr(req, key)
    metric, _, side = key.rpartition("_")
    if metric not in METRIC_LABELS or side not in ("min", "max"):
        return value
    margin = req.style_profile.get("safety_margin", {}).get(metric, 0)
    if side == "max":
        return value - margin
    return value + max(margin, req.style_profile.get("headroom", {}).get(metric, 0))


def add_source_isolation(model, batches, selected, pairs):
    if not pairs:
        return
    by_source = defaultdict(list)
    for batch, var in zip(batches, selected):
        by_source[batch.source].append(var)
    for a, b in pairs:
        if a in by_source and b in by_source:
            side = model.add_var(0, 1, vtype="B")
            model.add_constr({**dict.fromkeys(by_source[a], 1), side: -len(by_source[a])}, ub=0)
            model.add_constr(
                {**dict.fromkeys(by_source[b], 1), side: len(by_source[b])}, ub=len(by_source[b])
            )


def isolated(sources, pairs):
    return all(a not in sources or b not in sources for a, b in pairs)


def rotation_costs(pool):
    # Lower coefficients consume earlier dated stock first. Work in days from the
    # earliest eligible date so zero-cost inventory does not induce overproduction.
    expiry = all(b.expiry_date for b in pool)
    dates = [date.fromisoformat(b.expiry_date if expiry else b.test_date).toordinal() for b in pool]
    start = min(dates)
    return ("到期日" if expiry else "检验/入库日期"), [n - start for n in dates]
