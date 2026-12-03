"""Portable product briefs and reviewable, deterministic order patches."""

import re
from copy import deepcopy

CUSTOM_SPEC = "客户自定"
FINISHED_CHECKS = {"胶囊": ("崩解时间", ("min",)), "糖果": ("成品质构硬度", ("N", "gf"))}
BRIEF_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "use": {"type": "string"},
        "variant": {"type": "string"},
        "reference": {"type": "string"},
        "method": {"type": "string"},
        "acceptance": {"type": "string"},
        "confirmed": {"type": "boolean"},
        "source_family": {"enum": ["牛皮", "猪皮", "鱼皮"]},
        "finished_check": {
            "type": "object",
            "additionalProperties": False,
            "required": ["name", "unit"],
            "properties": {
                "name": {"enum": ["崩解时间", "成品质构硬度"]},
                "unit": {"enum": ["min", "N", "gf"]},
                "min": {"type": "number", "minimum": 0},
                "max": {"type": "number", "minimum": 0},
                "method": {"type": "string"},
            },
        },
    },
}
TEMPLATE_SCHEMA = "gelatin.product-requirements.v1"
TRANSFER_FIELDS = {
    "attributes",
    "workshop",
    "spec",
    "use_history_preference",
    "target_weight_kg",
    "weight_overflow_kg",
    "min_use_kg",
    "min_batches",
    "max_batches",
    "max_weight_spread_kg",
    "product_brief",
    "allowed_sources",
    "style_profile",
    "order_note",
    "pack_spec",
    "bag_type",
    "mix_hours",
    *{f"{m}_{s}" for m in ("bloom", "visc") for s in ("min", "max", "target")},
}
PATCH_LABELS = {
    "source": "仅使用来源",
    "locked_batches": "必用批号",
    "excluded_batches": "排除批号",
    "max_batches": "最多批数",
    "min_batches": "最少批数",
    "min_use_kg": "每批最少公斤数",
    "max_solutions": "备选方案数",
    "budget": "求解时限（秒）",
    "preferred_storage": "优先库位",
}


def brief_errors(brief):
    if not isinstance(brief, dict) or set(brief) - BRIEF_SCHEMA["properties"].keys():
        return ["产品需求单包含无法识别的字段。"]
    if not brief:
        return []
    if (
        type(brief.get("confirmed", False)) is not bool
        or any(
            not isinstance(value, str) or len(value) > 1000
            for k, value in brief.items()
            if k not in ("confirmed", "finished_check")
        )
    ):
        return ["请核对产品用途和需求说明。"]
    if "source_family" in brief and brief["source_family"] not in ("牛皮", "猪皮", "鱼皮"):
        return ["产品需求单的原料类别无效。"]
    if "finished_check" in brief:
        from math import isfinite

        rule = brief["finished_check"]
        expected = FINISHED_CHECKS.get(brief.get("use"))
        if (
            not expected
            or not isinstance(rule, dict)
            or set(rule) - {"name", "unit", "min", "max", "method"}
            or rule.get("name") != expected[0]
            or rule.get("unit") not in expected[1]
            or not isinstance(rule.get("method", ""), str)
        ):
            return ["成品验收项目及单位与产品用途不匹配。"]
        bounds = [rule[k] for k in ("min", "max") if k in rule]
        if (
            not bounds
            or any(type(v) not in (int, float) or not isfinite(v) or v < 0 for v in bounds)
            or len(bounds) == 2
            and bounds[0] > bounds[1]
        ):
            return ["请补全成品验收值及单位，下限应小于或等于上限。"]
    return []


def finished_check_text(brief):
    c = brief.get("finished_check")
    if not c:
        return ""
    limits = " ".join(sign + f"{c[k]:g}" for k, sign in (("min", "≥"), ("max", "≤")) if k in c)
    return " · ".join(filter(None, (f"{c['name']} {limits} {c['unit']}", c.get("method"))))


def parse_patches(text):
    patches, unknown = [], []
    patterns = [
        ("source", r"(?:只用|只使用|仅用|仅使用|仅允许|只允许)\s*([^，,。；;\s]+)"),
        ("locked_batches", r"(?:必用|必须使用|锁定)(?:批号)?\s*([\w./-]+)"),
        ("excluded_batches", r"(?:排除|禁用|不用)(?:批号)?\s*([\w./-]+)"),
        ("preferred_storage", r"优先(?:使用)?\s*([\w-]+?)\s*(?:仓库|库位|仓)"),
        ("max_solutions", r"(?:生成|返回|要)\s*(\d+)\s*(?:套|个)(?:备选)?(?:配方|方案)?"),
        ("budget", r"(\d+)\s*秒(?:内)?(?:给结果|求解|完成)?"),
        ("max_batches", r"(?:最多|不超过)(?:使用|用)?\s*(\d+)\s*批"),
        ("min_batches", r"(?:至少|最少)(?:使用|用)?\s*(\d+)\s*批"),
        ("min_use_kg", r"每批(?:至少|最少)\s*(\d+)\s*(?:kg|公斤|千克)"),
    ]
    for phrase in re.split(r"[,，;；。\n]+", text):
        phrase = phrase.strip()
        if not phrase:
            continue
        for key, pattern in patterns:
            match = re.fullmatch(pattern, phrase, re.I)
            if match:
                value = match[1]
                if key in ("budget", "max_solutions", "max_batches", "min_batches", "min_use_kg"):
                    value = int(value)
                patches.append({"text": phrase, "key": key, "value": value})
                break
        else:
            unknown.append(phrase)
    return patches, unknown


def merge_patches(order, patches, pool, limit, budget):
    order, errors = deepcopy(order), []
    sources = {b.source for b in pool}
    resolved_controls = {}
    for patch in patches:
        k, v = patch["key"], patch["value"]
        if k == "source":
            matches = {s for s in sources if s == v or (v in ("牛皮", "猪皮", "鱼皮") and v in s)}
            selected = matches & set(order.get("allowed_sources", sources))
            if not selected:
                errors.append(f"“{patch['text']}”与当前允许来源交集为 0 批。")
            else:
                order["allowed_sources"] = sorted(selected)
        elif k in ("locked_batches", "excluded_batches"):
            order[k] = sorted(set(order.get(k, [])) | {v})
        elif k == "max_batches":
            order[k] = min(order.get(k, v), v)
        elif k in ("min_batches", "min_use_kg"):
            order[k] = max(order.get(k, 0), v)
        elif k == "preferred_storage":
            units = sorted(
                {
                    b.storage_unit_id
                    for b in pool
                    if b.storage_unit_id
                    and (
                        b.storage_unit_id == v
                        or b.storage_unit_id.startswith((v + "仓", v + "-", v + "库"))
                    )
                }
            )
            if not units:
                errors.append(f"库存中找不到“{v}”对应的库位。")
            else:
                p = order.setdefault("style_profile", {})
                p["preferred_storage_units"] = sorted(
                    set(p.get("preferred_storage_units", [])) | set(units)
                )
        elif k in ("max_solutions", "budget"):
            if k in resolved_controls and v != resolved_controls[k]:
                errors.append(f"“{PATCH_LABELS[k]}”有两个不同的设置，请删除其中一条。")
            resolved_controls[k] = v
        else:
            errors.append("发现未识别的补充要求。")
    limit = resolved_controls.get("max_solutions", limit)
    budget = resolved_controls.get("budget", budget)
    if not 1 <= limit <= 10 or not 1 <= budget <= 120:
        errors.append("备选方案须为 1 至 10 套，求解时限须为 1 至 120 秒。")
    return order, limit, budget, errors


def product_template(order, patches, limit, budget):
    return {
        "schema": TEMPLATE_SCHEMA,
        "order": {k: v for k, v in order.items() if k in TRANSFER_FIELDS and v is not None},
        "requirements": [
            p["text"] for p in patches if p["key"] not in ("locked_batches", "excluded_batches")
        ],
        "max_solutions": limit,
        "solve_budget_seconds": budget,
    }


def read_template(obj):
    from .agent_tools import _validate_fields
    from .data_loader import SPEC_KNOWLEDGE_BASE

    if (
        not isinstance(obj, dict)
        or set(obj) - {"input_modes"} != {"schema", "order", "requirements", "max_solutions", "solve_budget_seconds"}
        or obj["schema"] != TEMPLATE_SCHEMA
    ):
        raise ValueError("请选择本系统导出的产品需求单 JSON。")
    order = obj["order"]
    if (
        not isinstance(order, dict)
        or set(order) - TRANSFER_FIELDS
        or order.get("spec") not in {*SPEC_KNOWLEDGE_BASE, CUSTOM_SPEC}
    ):
        raise ValueError("需求单的字段或规格无效。")
    _validate_fields(order)
    from .agent_tools import build_order_request

    preview = build_order_request(order, [])
    if preview.parse_errors:
        raise ValueError("；".join(preview.parse_errors))
    for k in ("min_batches", "max_batches", "target_weight_kg"):
        if k in order and order[k] < 1:
            raise ValueError("订单重量和批数须大于零。")
    if any(order.get(k, 0) < 0 for k in ("min_use_kg", "weight_overflow_kg")):
        raise ValueError("起配量和超投量须为非负数。")
    from .attributes import errors as attribute_errors
    if attribute_errors(order.get("attributes",{})): raise ValueError("属性范围无效")
    from .workshop import errors
    if errors(order.get("workshop",{})): raise ValueError("现场配料条件无效")
    if brief_errors(order.get("product_brief", {})):
        raise ValueError("订单补充条件无效。")
    if (
        type(obj["max_solutions"]) is not int
        or not 1 <= obj["max_solutions"] <= 10
        or type(obj["solve_budget_seconds"]) is not int
        or not 1 <= obj["solve_budget_seconds"] <= 120
    ):
        raise ValueError("需求单的套数或求解时限超出范围。")
    lines = obj["requirements"]
    if not isinstance(lines, list) or not all(isinstance(s, str) for s in lines):
        raise ValueError("补充要求格式无效。")
    patches, unknown = parse_patches("\n".join(lines))
    if unknown:
        raise ValueError("需求单中有未识别的补充要求。")
    return order, patches, obj["max_solutions"], obj["solve_budget_seconds"]
