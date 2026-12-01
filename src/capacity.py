"""Maximise quality-conforming blend mass over sequential runs sharing physical bags."""

from collections import defaultdict
from dataclasses import replace
from math import floor, fsum, isfinite
from time import monotonic

from .data_loader import STATUTORY_SAFETY_CEILINGS, compute_inventory_snapshot_hash
from .milp_engine import (
    QUALITY_BOUNDS,
    _effective_bv,
    _HighsBuilder,
    filter_and_precheck,
    validate_request_inputs,
)
from .search_trace import SearchTrace, lot_mix

# Defaults for a fixed production order (including its free-text tonnage) do not describe capacity.
from .style_profile import add_source_isolation, isolated, style_bound

FIXED_ORDER_FIELDS = {
    "precision_targets", "use_history_preference",
    "target_weight_kg",
    "weight_overflow_kg",
    "preferred_strategy",
    "preferred_strategies",
    "batch_no",
    "product_name",
    "prod_date",
    "pack_spec",
    "mesh_size",
    "bag_type",
    "mix_hours",
    "order_note",
}


def capacity_conditions(request):
    return {
        k: v
        for k, v in request.canonical_business_dict().items()
        if k not in FIXED_ORDER_FIELDS
    }


def _quality(pool, req):
    measures = {
        "bloom_min": [_effective_bv(b, req.use_calibration)[0] for b in pool],
        "visc_min": [_effective_bv(b, req.use_calibration)[1] for b in pool],
    }
    measures["bloom_max"] = measures["bloom_min"]
    measures["visc_max"] = measures["visc_min"]
    measures.update(
        {
            bound: [getattr(b, attribute) for b in pool]
            for bound, attribute, _ in QUALITY_BOUNDS
        }
    )
    if not req.recipe_only:
        measures["so2_max"] = [b.effective_so2 for b in pool]
        measures["chromium_max"] = [b.effective_chromium for b in pool]
    return {
        bound: (
            min(
                style_bound(req, bound), STATUTORY_SAFETY_CEILINGS.get(bound, float("inf"))
            ),
            values,
        )
        for bound, values in measures.items()
        if bound not in req.omitted_quality_bounds and bound.rsplit("_", 1)[0] not in req.disabled_quality
    }


def _build(pool, req, count, minimum, cap, deadline):
    model = _HighsBuilder(
        time_limit=max(0, deadline - monotonic()), mip_rel_gap=0, mip_abs_gap=0
    )
    units_by_lot = defaultdict(list)
    for i, b in enumerate(pool):
        units_by_lot[b.batch_id].append(i)
    quality = _quality(pool, req)
    remaining_vars = {}
    previous_active = None
    runs = []
    for _ in range(count):
        if monotonic() >= deadline:
            raise TimeoutError
        active = model.add_var(0, 1, vtype="B")
        if previous_active is not None:
            model.add_constr({active: 1, previous_active: -1}, ub=0)
        previous_active = active
        amounts, unit_flags, bag_choices, splits = [], [], [], []
        for i, b in enumerate(pool):
            if i % 32 == 0 and monotonic() >= deadline:
                raise TimeoutError
            used = model.add_var(0, min(cap, b.stock_kg), cost=-1)
            selected = model.add_var(0, 1, vtype="B")
            model.add_constr({used: 1, selected: -min(cap, b.stock_kg)}, ub=0)
            model.add_constr({used: 1, selected: -1}, lb=0)
            amounts.append(used)
            unit_flags.append(selected)
            picks, partials = [], []
            for j, w in enumerate(b.bags):
                whole = model.add_var(0, 1, vtype="B")
                split = model.add_var(
                    0,
                    int(req.max_split_bags > 0 and w >= 2 * req.min_split_kg),
                    vtype="B",
                )
                take = model.add_var(0, min(w, cap), vtype="I")
                left = model.add_var(0, w)
                prev = remaining_vars.get((i, j))
                balance = {left: 1, take: 1}
                rhs = w if prev is None else 0
                if prev is not None:
                    balance[prev] = -1
                model.add_constr(balance, lb=rhs, ub=rhs)
                model.add_constr({whole: 1, split: 1}, ub=1)
                model.add_constr({take: 1, whole: -w, split: -w}, ub=0)
                model.add_constr({take: 1, whole: -1, split: -req.min_split_kg}, lb=0)
                model.add_constr({left: 1, whole: w}, ub=w)
                model.add_constr({left: 1, split: -req.min_split_kg}, lb=0)
                remaining_vars[i, j] = left
                picks.append((take, left))
                partials.append(split)
            model.add_constr(
                {used: -1, **{take: 1 for take, left in picks}}, lb=0, ub=0
            )
            bag_choices.append(picks)
            splits.append(partials)
        model.add_constr({**dict.fromkeys(amounts, 1), active: -cap}, ub=0)
        model.add_constr({**dict.fromkeys(amounts, 1), active: -minimum}, lb=0)
        add_source_isolation(model, pool, unit_flags, req.style_profile.get("incompatible_sources", []))
        flags = []
        if req.max_weight_spread_kg is not None:
            smallest = model.add_var(0, cap)
            largest = model.add_var(0, cap)
            model.add_constr({largest: 1, smallest: -1}, ub=req.max_weight_spread_kg)
        for lot, indices in units_by_lot.items():
            selected = model.add_var(0, 1, vtype="B")
            flags.append(selected)
            quantity = {amounts[i]: 1 for i in indices}
            model.add_constr({**quantity, selected: -cap}, ub=0)
            model.add_constr({**quantity, selected: -1}, lb=0)
            if lot in req.locked_batches:
                model.add_constr({selected: 1, active: -1}, lb=0)
            use_min = {**quantity, selected: -req.min_use_kg}
            if req.allow_tail_full_clear and req.min_use_kg:
                cleared = model.add_var(0, 1, vtype="B")
                stock = sum(pool[i].stock_kg for i in indices)
                leftovers = {
                    remaining_vars[i, j]: 1
                    for i in indices
                    for j in range(len(pool[i].bags))
                }
                model.add_constr({**leftovers, cleared: stock}, ub=stock)
                use_min[cleared] = req.min_use_kg
            model.add_constr(use_min, lb=0)
            model.add_constr({v: 1 for i in indices for v in splits[i]}, ub=1)
            if req.max_weight_spread_kg is not None:
                model.add_constr({**quantity, largest: -1}, ub=0)
                model.add_constr({**quantity, smallest: -1, selected: -cap}, lb=-cap)
        model.add_constr({**dict.fromkeys(flags, 1), active: -req.min_batches}, lb=0)
        model.add_constr({**dict.fromkeys(flags, 1), active: -req.max_batches}, ub=0)
        model.add_constr(
            {v: 1 for group in splits for v in group}, ub=req.max_split_bags
        )
        for bound, (limit, values) in quality.items():
            terms = {v: q - limit for v, q in zip(amounts, values)}
            model.add_constr(
                terms, **({"lb": 0} if bound.endswith("_min") else {"ub": 0})
            )
        if req.demo_share_max < 100:
            model.add_constr(
                {
                    v: 100 * b.is_reconstructed_demo - req.demo_share_max
                    for v, b in zip(amounts, pool)
                },
                ub=0,
            )
        if "bloom_spread" not in req.disabled_quality:
            lo, hi = min(b.bloom for b in pool), max(b.bloom for b in pool)
            bottom, top = model.add_var(lo, hi), model.add_var(lo, hi)
            for flag, b in zip(unit_flags, pool):
                model.add_constr({top: 1, flag: -(b.bloom - lo)}, lb=lo)
                model.add_constr({bottom: 1, flag: hi - b.bloom}, ub=hi)
            model.add_constr({top: 1, bottom: -1}, ub=req.bloom_spread_max)
        runs.append(bag_choices)
    return model, runs, quality


def _read_plan(pool, req, runs, quality, vector, minimum, cap):
    """Recheck the actual integer picks against the original bags and the per-run order."""
    balances = [list(b.bags) for b in pool]
    plan = []
    for run in runs:
        items, weights, lot_remaining = [], defaultdict(int), defaultdict(int)
        lot_splits = defaultdict(int)
        amounts = []
        for i, (b, choices) in enumerate(zip(pool, run)):
            bags = []
            for j, (take, left) in enumerate(choices):
                kg = round(vector[take])
                before = balances[i][j]
                after = before - kg
                if not 0 <= kg <= before or after != round(vector[left]):
                    raise ValueError("袋余量核对失败")
                if kg and after:
                    lot_splits[b.batch_id] += 1
                    if min(kg, after) < req.min_split_kg:
                        raise ValueError("最少拆取或留存量未满足")
                if kg:
                    bags.append(
                        {
                            "bag_index": j + 1,
                            "before_kg": before,
                            "used_kg": kg,
                            "remaining_kg": after,
                        }
                    )
                balances[i][j] = after
            amount = sum(p["used_kg"] for p in bags)
            amounts.append(amount)
            lot_remaining[b.batch_id] += sum(balances[i])
            if amount:
                weights[b.batch_id] += amount
                items.append(
                    {
                        "batch_id": b.batch_id,
                        "storage_unit_id": b.storage_unit_id,
                        "source_row": b.source_row,
                        "source": b.source,
                        "used_kg": amount,
                        "bags": bags,
                        **({} if req.recipe_only else {
                            "imputed_fields": b.imputed_fields,
                            "missing_safety_fields": b.missing_safety_fields,
                            "is_reconstructed_demo": b.is_reconstructed_demo,
                        }),
                    }
                )
        total = sum(amounts)
        if not total:
            continue
        enabled_qualities = {}
        for bound, (limit, values) in quality.items():
            value = fsum(w * q for w, q in zip(amounts, values)) / total
            if (bound.endswith("_min") and value < limit - 1e-7) or (
                bound.endswith("_max") and value > limit + 1e-7
            ):
                raise ValueError(f"配方质量越界 {bound}")
            enabled_qualities[bound.rsplit("_", 1)[0]] = value
        blooms = [b.bloom for b, w in zip(pool, amounts) if w]
        spread = max(weights.values()) - min(weights.values())
        valid = (
            isolated({b.source for b, w in zip(pool, amounts) if w}, req.style_profile.get("incompatible_sources", []))
            and minimum <= total <= cap
            and req.min_batches <= len(weights) <= req.max_batches
            and set(req.locked_batches) <= weights.keys()
            and not set(req.excluded_batches) & weights.keys()
            and all(
                w >= req.min_use_kg
                or req.allow_tail_full_clear
                and not lot_remaining[lot]
                for lot, w in weights.items()
            )
            and (req.max_weight_spread_kg is None or spread <= req.max_weight_spread_kg)
            and max(lot_splits.values(), default=0) <= 1
            and sum(lot_splits.values()) <= req.max_split_bags
            and 100 * sum(w for b, w in zip(pool, amounts) if b.is_reconstructed_demo)
            <= req.demo_share_max * total + 1e-7
            and (
                "bloom_spread" in req.disabled_quality
                or max(blooms) - min(blooms) <= req.bloom_spread_max + 1e-7
            )
        )
        if not valid:
            raise ValueError("配方工艺约束复核失败")
        if req.recipe_only and "bloom_spread" not in req.disabled_quality:
            enabled_qualities["bloom_spread"] = max(blooms) - min(blooms)
        plan.append(
            {
                "run": len(plan) + 1,
                "total_kg": total,
                "lot_weights_kg": dict(weights),
                "items": items,
                "predicted_quality": enabled_qualities,
                "weight_spread_kg": spread,
            }
        )
    return plan


def _scenario(
    pool,
    req,
    count,
    minimum,
    cap,
    deadline,
    fallback=None,
    label=None,
    on_improvement=None,
):
    plan = fallback or []
    kg = sum(run["total_kg"] for run in plan)
    upper = min(sum(b.stock_kg for b in pool), count * cap)
    trace = SearchTrace(
        "max",
        "kg",
        kg,
        upper,
        [r["lot_weights_kg"] for r in plan],
        label=label or ("单配方" if count == 1 else f"最多 {count} 套合计"),
        on_improvement=on_improvement,
    )

    def response(status, **extra):
        return dict(
            status=status,
            feasible_kg=kg,
            upper_bound_kg=upper,
            recipes=plan,
            search_trace=trace.finish(
                status, kg, upper, [r["lot_weights_kg"] for r in plan]
            ),
            **extra,
        )

    if kg == upper:
        return response("OPTIMAL")
    status = "TIMEOUT_UNKNOWN"
    try:
        model, runs, quality = _build(pool, req, count, minimum, cap, deadline)
        model.trace = trace
        model.composition = lambda vec: lot_mix(
            (
                [sum(round(vec[take]) for take, _ in bags) for bags in run]
                for run in runs
            ),
            pool,
        )
        result = model.solve(deadline=deadline)
        status = result.status
        if result.values is not None:
            candidate = _read_plan(
                pool, req, runs, quality, result.values, minimum, cap
            )
            amount = sum(run["total_kg"] for run in candidate)
            if amount >= kg:
                plan, kg = candidate, amount
            if isfinite(result.dual_bound):
                bound = floor(-result.dual_bound + 1e-6)
                if bound < kg:
                    raise ValueError("最大化上界小于可行重量")
                upper = min(upper, bound)
    except TimeoutError:
        pass
    except ValueError as exc:
        return response("SOLVER_ERROR", error=str(exc))
    if status in {"SOLVER_ERROR", "UNBOUNDED_ERROR", "INFEASIBLE_PROVEN"}:
        status = "SOLVER_ERROR"  # the zero-run plan is always feasible
    elif kg == upper:
        status = "OPTIMAL"
    else:
        status = "FEASIBLE_LIMIT" if kg else "TIMEOUT_UNKNOWN"
    return response(status)


def _pooled_upper(pool, req, deadline):
    """All feasible runs combined satisfy these linear quality and stock constraints."""
    upper = sum(
        b.stock_kg for b in pool if req.demo_share_max or not b.is_reconstructed_demo
    )
    if monotonic() >= deadline:
        return upper
    model = _HighsBuilder(time_limit=deadline - monotonic())
    amounts = [model.add_var(0, b.stock_kg, cost=-1) for b in pool]
    for bound, (limit, values) in _quality(pool, req).items():
        model.add_constr(
            {x: v - limit for x, v in zip(amounts, values)},
            **({"lb": 0} if bound.endswith("_min") else {"ub": 0}),
        )
    model.add_constr(
        {
            x: 100 * b.is_reconstructed_demo - req.demo_share_max
            for x, b in zip(amounts, pool)
        },
        ub=0,
    )
    res = model.solve(deadline=deadline)
    if (
        res.status.startswith("OPTIMAL")
        and res.values is not None
        and isfinite(res.dual_bound)
    ):
        return min(upper, floor(-res.dual_bound + 1e-6))
    return upper


def _run_limit(pool, req, minimum):
    # Each positive run uses distinct lots and at least one integer kg per selected lot.
    per_lot = 1 if req.allow_tail_full_clear else max(1, req.min_use_kg)
    count = sum(b.stock_kg for b in pool) // max(minimum, per_lot * req.min_batches)
    if req.max_split_bags == 0:
        count = min(count, sum(len(b.bags) for b in pool) // req.min_batches)
    for locked in req.locked_batches:
        count = min(
            count, sum(b.stock_kg for b in pool if b.batch_id == locked) // per_lot
        )
    return count


def _unlimited(pool, req, single, minimum, cap, deadline, horizon):
    """Extend checked plans on the residual ledger; retain a horizon-independent bound."""
    plan = list(single["recipes"])
    kg = single["feasible_kg"]
    upper = _pooled_upper(pool, req, deadline)
    if upper < kg:
        upper = sum(b.stock_kg for b in pool)
    if not kg and single["status"] == "OPTIMAL":
        upper = 0
    trace = SearchTrace(
        "max",
        "kg",
        kg,
        upper,
        [r["lot_weights_kg"] for r in plan],
        label="不限套数合计",
    )
    if (
        kg < upper
        and horizon <= 32
        and horizon * sum(len(b.bags) for b in pool) <= 1200
    ):
        # Every feasible number of runs fits this joint model, so its dual is global.
        return _scenario(
            pool, req, horizon, minimum, cap, deadline, plan, label="不限套数合计"
        )
    balances = {(b.batch_id, b.storage_unit_id): list(b.bags) for b in pool}

    def consume(run):
        for item in run["items"]:
            left = balances[item["batch_id"], item["storage_unit_id"]]
            for bag in item["bags"]:
                j = bag["bag_index"] - 1
                if (
                    left[j] != bag["before_kg"]
                    or left[j] - bag["used_kg"] != bag["remaining_kg"]
                ):
                    raise ValueError("跨套原袋余量核对失败")
                left[j] = bag["remaining_kg"]

    for run in plan:
        consume(run)
    while kg < upper and monotonic() < deadline and len(plan) < horizon:
        residual = []
        original_indices = {}
        for b in pool:
            key = (b.batch_id, b.storage_unit_id)
            left = balances[key]
            indices = [i for i, w in enumerate(left) if w]
            if indices:
                original_indices[key] = indices
                residual.append(
                    replace(b, bags=[left[i] for i in indices], stock_kg=sum(left))
                )
        if not residual or not set(req.locked_batches) <= {
            b.batch_id for b in residual
        }:
            break
        prefix = [r["lot_weights_kg"] for r in plan]

        def observe(weight, mix):
            if kg + weight > trace.best:
                trace.best, trace.mix = kg + weight, prefix + mix
                trace.record("candidate")

        # Local dual bounds describe the current residual only; retain the pooled global bound.
        stage = _scenario(
            residual,
            req,
            1,
            minimum,
            cap,
            min(deadline, monotonic() + 3.5),
            label=f"第 {len(plan) + 1} 套 · 剩余库存",
            on_improvement=observe,
        )
        if stage["status"] == "SOLVER_ERROR":
            return dict(
                status="SOLVER_ERROR",
                error=stage.get("error", "剩余库存求解异常"),
                feasible_kg=kg,
                upper_bound_kg=upper,
                recipes=plan,
                search_trace=trace.finish("SOLVER_ERROR", kg, upper, prefix),
            )
        if not stage["recipes"]:
            break
        run = stage["recipes"][0]
        for item in run["items"]:
            indices = original_indices[item["batch_id"], item["storage_unit_id"]]
            for bag in item["bags"]:
                bag["bag_index"] = indices[bag["bag_index"] - 1] + 1
        consume(run)
        run["run"] = len(plan) + 1
        plan.append(run)
        kg += run["total_kg"]
        observe(0, [run["lot_weights_kg"]])
    # Reconsider earlier choices together if sequential extensions leave time.
    # A restricted-depth joint solve contributes witnesses only, never a global dual.
    if kg < upper and monotonic() < deadline - 0.15:
        bag_count = sum(len(b.bags) for b in pool)
        depth = horizon if horizon * bag_count <= 3500 else min(horizon, len(plan) + 2)
        if depth >= len(plan) and depth * bag_count <= 10000:

            def observe_joint(weight, mix):
                if weight > trace.best:
                    trace.best, trace.mix = weight, mix
                    trace.record("candidate")

            joint = _scenario(
                pool,
                req,
                depth,
                minimum,
                cap,
                deadline,
                plan,
                label=f"联合调整 · {depth} 套",
                on_improvement=observe_joint,
            )
            if joint["status"] != "SOLVER_ERROR":
                kg, plan = joint["feasible_kg"], joint["recipes"]
                if depth == horizon:
                    upper = min(upper, joint["upper_bound_kg"])
    status = (
        "OPTIMAL" if kg == upper else ("FEASIBLE_LIMIT" if kg else "TIMEOUT_UNKNOWN")
    )
    return dict(
        status=status,
        feasible_kg=kg,
        upper_bound_kg=upper,
        recipes=plan,
        search_scope="RESIDUAL_EXTENSION_WITH_GLOBAL_BOUND",
        search_trace=trace.finish(
            status, kg, upper, [r["lot_weights_kg"] for r in plan]
        ),
    )


def capacity_report(pool, req, max_runs, min_run_kg, max_run_kg, budget):
    start = monotonic()
    available = sum(
        b.stock_kg for b in pool if type(b.stock_kg) is int and b.stock_kg > 0
    )
    cap = min(max_run_kg or available, available)
    req = replace(
        req,
        target_weight_kg=min_run_kg,
        weight_overflow_kg=max(0, cap - min_run_kg),
        preferred_strategy="feasible_only",
        preferred_strategies=[],
    )
    conditions = capacity_conditions(req)
    report = {
        "tool": "blend_capacity_v1",
        "inventory_snapshot_hash": compute_inventory_snapshot_hash(pool),
        "conditions": conditions,
        "max_runs": max_runs,
        "min_run_kg": min_run_kg,
        "max_run_kg": max_run_kg,
        "solve_budget_seconds": budget,
        "unit": "kg",
        "basis": "BLENDED_INPUT_MASS",
        "can_issue_order": False,
    }
    errors = validate_request_inputs(req)
    if errors:
        return dict(report, status="INVALID_INPUT", errors=errors)
    eligible, _, ok, code, _, _, errors, warnings = filter_and_precheck(pool, req)
    if not ok and code in {
        "INSUFFICIENT_ELIGIBLE_STOCK",
        "LOCKED_WEIGHT_EXCEEDS_ORDER",
        "SAFETY_REDLINE_UNREACHABLE",
    }:
        zero = {
            "status": "OPTIMAL",
            "feasible_kg": 0,
            "upper_bound_kg": 0,
            "recipes": [],
        }
        return dict(
            report,
            status="COMPLETED",
            single=zero,
            multiple=zero,
            reason_code=code,
            warnings=warnings + errors,
            eligible_kg=sum(b.stock_kg for b in eligible),
        )
    if not ok:
        return dict(
            report,
            status="PRECHECK_BLOCKED",
            reason_code=code,
            errors=errors,
            warnings=warnings,
        )
    eligible_kg = sum(b.stock_kg for b in eligible)
    physical_limit = _run_limit(eligible, req, min_run_kg)
    count = physical_limit if max_runs is None else min(max_runs, physical_limit)
    if not count or cap < min_run_kg:
        zero = {
            "status": "OPTIMAL",
            "feasible_kg": 0,
            "upper_bound_kg": 0,
            "recipes": [],
        }
        return dict(
            report,
            status="COMPLETED",
            single=zero,
            multiple=zero,
            eligible_kg=eligible_kg,
        )
    single_deadline = start + budget * (0.4 if count > 1 else 1)
    single = _scenario(eligible, req, 1, min_run_kg, cap, single_deadline)
    if max_runs is None and count > 1:
        multi = _unlimited(
            eligible, req, single, min_run_kg, cap, start + budget, count
        )
    else:
        multi = (
            single
            if count == 1
            else _scenario(
                eligible, req, count, min_run_kg, cap, start + budget, single["recipes"]
            )
        )
    return dict(
        report,
        status="COMPLETED",
        eligible_kg=eligible_kg,
        single=single,
        multiple=multi,
        elapsed_seconds=round(monotonic() - start, 3),
        warnings=warnings,
    )
