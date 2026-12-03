"""Versioned JSON calls shared by the UI and the orchestration layer."""

import math
from dataclasses import fields

from .product_requirements import BRIEF_SCHEMA
from .style_profile import PROFILE_SCHEMA
from .history_habits import history_profile
from .capacity import FIXED_ORDER_FIELDS, capacity_report
from .data_loader import (
    ALLOWED_REQUEST_FIELDS, DEFAULT_MIN_USE_KG, OPTIONAL_QUALITY,
    BlendRequest,
    apply_spec_defaults,
    compute_inventory_snapshot_hash,
)
from .milp_engine import (
    DEFAULT_SOLVE_BUDGET_SECONDS, MAX_SOLVE_BUDGET_SECONDS,
    OptimizationReport,
    _effective_bv,
    run_optimization_pipeline,
)

SOLVE = "blend_solve_v1"
PRECHECK = "blend_precheck_v1"
SELECT = "blend_select_v1"
CAPACITY = "blend_capacity_v1"


class ToolCallError(ValueError):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _default_limit(order):
    manual = order.get("preferred_strategies") or [order.get("preferred_strategy", "customer_priority")]
    recipe = order.get("recipe_only", "so2_max" not in order and "chromium_max" not in order)
    return 4 if recipe and manual == ["customer_priority"] else 10


def make_solve_call(
    order,
    inventory_snapshot_hash,
    max_solutions=None,
    budget=DEFAULT_SOLVE_BUDGET_SECONDS,
):
    return {
        "name": SOLVE,
        "arguments": {
            "inventory_snapshot_hash": inventory_snapshot_hash,
            "order": order,
            "max_solutions": max_solutions if max_solutions is not None else _default_limit(order),
            "solve_budget_seconds": budget,
        },
    }


def _arguments(call, name, required, optional=()):
    if (
        not isinstance(call, dict)
        or set(call) != {"name", "arguments"}
        or call["name"] != name
    ):
        raise ToolCallError("INVALID_CALL", f"需要工具 {name} 和 arguments 对象")
    args = call["arguments"]
    if (
        not isinstance(args, dict)
        or not required <= args.keys()
        or set(args) - required - set(optional)
    ):
        raise ToolCallError("INVALID_CALL", "调用参数缺失或包含未知字段")
    return args


def _match_snapshot(pool, args):
    if args["inventory_snapshot_hash"] != compute_inventory_snapshot_hash(pool):
        raise ToolCallError(
            "STALE_INVENTORY", "库存快照与本次调用不一致，请根据最新库存重新确认订单"
        )


def _validate_fields(order):
    if not set(order) <= ALLOWED_REQUEST_FIELDS:
        raise ToolCallError("INVALID_CALL", "订单包含未知字段")
    for key, value in order.items():
        spec = ORDER_PROPERTIES[key]
        if value is None and key == "max_weight_spread_kg":
            continue
        kind = "integer" if key == "max_weight_spread_kg" else spec["type"]
        if type(value) not in JSON_TYPES[kind]:
            raise ToolCallError("INVALID_CALL", f"字段 {key} 类型错误")
        if kind == "array" and not all(isinstance(v, str) and v.strip() for v in value):
            raise ToolCallError("INVALID_CALL", f"字段 {key} 需要非空字符串数组")
        if isinstance(value, float) and not math.isfinite(value):
            raise ToolCallError("INVALID_CALL", f"字段 {key} 需要有限数")


def build_order_request(params, pool):
    """Build a recipe from the same explicit order fields for the UI and agent."""
    # Previously exported comprehensive calls identify their product-wide QC limits.
    recipe_only = params.get("recipe_only", "so2_max" not in params and "chromium_max" not in params)
    if not recipe_only:
        return apply_spec_defaults(params)
    if "so2_max" in params:
        raise ToolCallError("INVALID_CALL", "综合质检请求请使用 recipe_only=false")
    if "allowed_sources" in params and not params["allowed_sources"] and pool:
        raise ToolCallError("INVALID_CALL", "请填写至少一种允许皮种，或省略此条件。")
    neutral = dict(recipe_only=True, preferred_strategy="customer_priority", min_use_kg=DEFAULT_MIN_USE_KG,
                   max_batches=max(1, len(pool)), min_split_kg=1, max_split_bags=len(pool),
                   allowed_sources=sorted({b.source for b in pool}), weight_overflow_kg=0)
    neutral["use_history_preference"] = bool(history_profile(params.get("spec"), params.get("target_weight_kg")))
    neutral["precision_targets"] = [q for q in ("bloom", "visc") if q+"_target" in params
                                    and q not in params.get("disabled_quality", [])]
    # A one-sided order must not acquire the other limit from a spec template.
    omitted = []
    for metric, attr in (("bloom", "bloom"), ("visc", "viscosity"), ("ph", "ph")):
        keys = [metric+s for s in ("_min", "_max", "_target")]
        if not any(k in params for k in keys):
            continue
        omitted.extend(k for k in keys if k not in params and k != "ph_target")
        values = [getattr(b, attr) if metric == "ph" else _effective_bv(b, params.get("use_calibration", False))[int(metric=="visc")] for b in pool]
        values.extend(params[k] for k in keys if k in params)
        lo, hi, center = keys
        neutral[lo], neutral[hi] = min(values), max(values)
        if metric != "ph":
            neutral[center] = (params.get(lo, min(values)) + params.get(hi, max(values))) / 2
    requested = {k.removesuffix("_target").removesuffix("_min").removesuffix("_max") for k in params}
    neutral.update(batch_moisture_max=100., batch_trans_450_min=0.)
    neutral["disabled_quality"] = [k for k in OPTIONAL_QUALITY if k not in requested]
    if any(q+"_target" not in params for q in params.get("precision_targets", [])):
        raise ToolCallError("INVALID_CALL", "精度目标需提供对应的目标值。")
    if any(q in requested for q in params.get("disabled_quality", [])):
        raise ToolCallError("INVALID_CALL", "同一指标不能同时填写要求并停用。")
    req = apply_spec_defaults({**neutral, **params}, omitted_quality_bounds=omitted)
    if "min_use_kg" not in params:
        req.effective_field_sources["min_use_kg"] = "SYSTEM_DEFAULT"
    return req


def make_capacity_call(
    conditions, snapshot, max_runs=None, min_run_kg=1, max_run_kg=None, budget=60
):
    return {
        "name": CAPACITY,
        "arguments": {
            "conditions": conditions,
            "inventory_snapshot_hash": snapshot,
            "max_runs": max_runs,
            "min_run_kg": min_run_kg,
            "max_run_kg": max_run_kg,
            "solve_budget_seconds": budget,
        },
    }


def capacity_call(pool, call):
    args = _arguments(
        call,
        CAPACITY,
        {"inventory_snapshot_hash", "conditions"},
        ("max_runs", "min_run_kg", "max_run_kg", "solve_budget_seconds"),
    )
    _match_snapshot(pool, args)
    conditions = args["conditions"]
    if not isinstance(conditions, dict) or set(conditions) & FIXED_ORDER_FIELDS:
        raise ToolCallError(
            "INVALID_CALL",
            "产量条件应填写质量与选材约束，单配方重量请用 min_run_kg / max_run_kg",
        )
    _validate_fields(conditions)
    if any(conditions.get("style_profile", {}).get(k) for k in ("objectives","preferred_storage_units")):
        raise ToolCallError("INVALID_CALL", "产量模式使用最大公斤数作为目标，请只传余量或来源隔离条件。")
    runs, minimum, maximum = (
        args.get("max_runs"),
        args.get("min_run_kg", 1),
        args.get("max_run_kg"),
    )
    if (
        (runs is not None and (type(runs) is not int or runs < 1))
        or type(minimum) is not int
        or minimum < 1
    ):
        raise ToolCallError(
            "INVALID_CALL", "配方数量可为空或正整数，单配方最小投料量须为正整数"
        )
    if maximum is not None and (type(maximum) is not int or maximum < minimum):
        raise ToolCallError(
            "INVALID_CALL", "单配方最大投料量须为不小于最小投料量的整数"
        )
    budget = args.get("solve_budget_seconds", DEFAULT_SOLVE_BUDGET_SECONDS)
    if (
        type(budget) not in (int, float)
        or not 0 <= budget <= DEFAULT_SOLVE_BUDGET_SECONDS
    ):
        raise ToolCallError("INVALID_CALL", "求解时限必须在 0–60 秒内")
    req = build_order_request(dict(conditions, preferred_strategy="feasible_only"), pool)
    return capacity_report(pool, req, runs, minimum, maximum, budget)


def solve_call(pool, call, *, checkpoint=None):
    args = _arguments(
        call,
        SOLVE,
        {"inventory_snapshot_hash", "order"},
        ("max_solutions", "solve_budget_seconds"),
    )
    _match_snapshot(pool, args)
    order = args["order"]
    if (
        not isinstance(order, dict)
        or "target_weight_kg" not in order
        or order["target_weight_kg"] is None
    ):
        raise ToolCallError(
            "INVALID_CALL", "订单需要明确的整数目标重量 target_weight_kg"
        )
    _validate_fields(order)
    limit = args.get("max_solutions", _default_limit(order))
    budget = args.get("solve_budget_seconds", DEFAULT_SOLVE_BUDGET_SECONDS)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ToolCallError("INVALID_CALL", "max_solutions 必须为 1–10 的整数")
    if (
        type(budget) not in (int, float)
        or not 0 <= budget <= MAX_SOLVE_BUDGET_SECONDS
    ):
        raise ToolCallError("INVALID_CALL", "solve_budget_seconds 必须在 0–120 秒内")
    return run_optimization_pipeline(
        pool,
        build_order_request(order, pool),
        max_solutions=limit,
        solve_budget_seconds=budget, checkpoint=checkpoint,
    )


def execute_tool(call, pool, *, report=None):
    """Caller supplies trusted inventory and a previously stored report, never agent-supplied results."""
    try:
        if isinstance(call, dict) and call.get("name") == PRECHECK:
            from .order_precheck import precheck_order
            args = _arguments(call, PRECHECK, {"inventory_snapshot_hash", "order"})
            _match_snapshot(pool, args)
            if not isinstance(args["order"], dict) or "target_weight_kg" not in args["order"]:
                raise ToolCallError("INVALID_CALL", "预检需要明确的订单重量。")
            _validate_fields(args["order"])
            return precheck_order(pool, build_order_request(args["order"], pool))
        if isinstance(call, dict) and call.get("name") == SOLVE:
            return solve_call(pool, call).to_agent_dict()
        if isinstance(call, dict) and call.get("name") == CAPACITY:
            return capacity_call(pool, call)
        args = _arguments(
            call, SELECT, {"request_id", "inventory_snapshot_hash", "solution_id"}
        )
        if any(not isinstance(value, str) or not value for value in args.values()):
            raise ToolCallError("INVALID_CALL", "方案选择需要三个非空 ID")
        _match_snapshot(pool, args)
        saved = (
            report.to_agent_dict() if isinstance(report, OptimizationReport) else report
        )
        if (
            not isinstance(saved, dict)
            or saved.get("pipeline_status") != "STRICT_FEASIBLE"
        ):
            raise ToolCallError("NO_STRICT_REPORT", "需要调用方保存的严格可行报告")
        if any(
            saved.get(key) != args[key]
            for key in ("inventory_snapshot_hash", "request_id")
        ):
            raise ToolCallError(
                "SELECTION_MISMATCH", "订单或库存版本与保存的报告不一致"
            )
        solution = next(
            (
                s
                for s in saved["solutions"]
                if s["solution_id"] == args["solution_id"] and s["is_feasible_strict"]
            ),
            None,
        )
        if solution is None:
            raise ToolCallError("SELECTION_MISMATCH", "该次计算没有对应的严格候选")
        return {
            "schema_version": saved["schema_version"],
            "request_id": saved["request_id"],
            "inventory_snapshot_hash": saved["inventory_snapshot_hash"],
            "solution": solution,
        }
    except ToolCallError as exc:
        return {"error": {"code": exc.code, "message": str(exc)}}


def _order_properties():
    defaults = BlendRequest()
    mapping = {
        int: "integer",
        float: "number",
        str: "string",
        bool: "boolean",
        list: "array",
    }
    properties = {}
    for f in fields(defaults):
        if f.name not in ALLOWED_REQUEST_FIELDS:
            continue
        if f.name in ("workshop","attributes"):
            properties[f.name] = {"type":"object"}
        elif f.name == "product_brief":
            properties[f.name] = BRIEF_SCHEMA
        elif f.name == "style_profile":
            properties[f.name] = PROFILE_SCHEMA
        elif f.name == "max_weight_spread_kg":
            properties[f.name] = {"type": ["integer", "null"], "minimum": 0}
        else:
            kind = mapping[type(getattr(defaults, f.name))]
            properties[f.name] = {"type": kind}
            if kind == "array":
                properties[f.name]["items"] = {"type": "string"}
    return properties


JSON_TYPES = {
    "string": (str,),
    "integer": (int,),
    "number": (float, int),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}
ORDER_PROPERTIES = _order_properties()


def tool_definitions():
    def description(name, text, props, required):
        return {
            "name": name,
            "description": text,
            "inputSchema": {
                "type": "object",
                "properties": props,
                "required": required,
                "additionalProperties": False,
            },
        }

    ident = {"type": "string", "minLength": 1}
    order = {
        "type": "object",
        "properties": ORDER_PROPERTIES,
        "required": ["target_weight_kg"],
        "additionalProperties": False,
    }
    return [
        description(PRECHECK, "按订单重量检查可用库存和属性边界", {"inventory_snapshot_hash": ident, "order": order}, ["inventory_snapshot_hash", "order"]),
        description(
            SOLVE,
            "根据绑定库存求解订单",
            {
                "inventory_snapshot_hash": ident,
                "order": order,
                "max_solutions": {"type": "integer", "minimum": 1, "maximum": 10},
                "solve_budget_seconds": {"type": "number", "minimum": 0, "maximum": MAX_SOLVE_BUDGET_SECONDS},
            },
            ["inventory_snapshot_hash", "order"],
        ),
        description(
            CAPACITY,
            "给定成品区间和库存，计算单配方及多配方合计最大混配重量（kg）",
            {
                "inventory_snapshot_hash": ident,
                "conditions": {
                    "type": "object",
                    "properties": {
                        k: v
                        for k, v in ORDER_PROPERTIES.items()
                        if k not in FIXED_ORDER_FIELDS
                    },
                    "additionalProperties": False,
                },
                "max_runs": {"type": ["integer", "null"], "minimum": 1},
                "min_run_kg": {"type": "integer", "minimum": 1},
                "max_run_kg": {"type": ["integer", "null"], "minimum": 1},
                "solve_budget_seconds": {"type": "number", "minimum": 0, "maximum": 60},
            },
            ["inventory_snapshot_hash", "conditions"],
        ),
        description(
            SELECT,
            "读取已保存的严格候选供复核",
            dict.fromkeys(
                ["request_id", "inventory_snapshot_hash", "solution_id"], ident
            ),
            ["request_id", "inventory_snapshot_hash", "solution_id"],
        ),
    ]
