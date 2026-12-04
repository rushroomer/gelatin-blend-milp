"""Fast necessary conditions for a fixed order. No solver or invented feasibility score."""

from collections import defaultdict
from math import fsum

from .data_loader import compute_inventory_snapshot_hash
from .milp_engine import _effective_bv, filter_and_precheck, validate_request_inputs
from .style_profile import METRIC_LABELS, style_bound


def stock_weighted_extreme(values, weight, highest):
    needed = weight
    terms = []
    for quality, stock in sorted(values, reverse=highest):
        used = min(needed, stock)
        terms.append(quality * used)
        needed -= used
        if not needed:
            return fsum(terms) / weight
    raise ValueError("库存不足以计算该重量的质量边界")


def precheck_order(pool, req):
    result = {
        "status": "BLOCKED",
        "inventory_snapshot_hash": compute_inventory_snapshot_hash(pool),
        "usable_kg": 0,
        "usable_lots": 0,
        "ranges": {},
        "errors": validate_request_inputs(req),
    }
    if result["errors"]:
        return result
    eligible, _, ok, code, _, _, errors, _ = filter_and_precheck(pool, req)
    lots = defaultdict(int)
    for b in eligible:
        lots[b.batch_id] += b.stock_kg
    usable = {lot: kg for lot, kg in lots.items() if req.allow_tail_full_clear or kg >= req.min_use_kg}
    result.update(usable_kg=sum(usable.values()), usable_lots=len(usable))
    if not ok:
        result.update(reason_code=code, errors=errors)
        return result
    errors = result["errors"]
    upper = sum(sorted(usable.values(), reverse=True)[: req.max_batches])
    if upper < req.target_weight_kg:
        errors.append(
            f"最多使用 {req.max_batches} 批时，库存最多可提供 {upper:,} kg，订单还差 {req.target_weight_kg - upper:,} kg。"
        )
    if len(usable) < req.min_batches:
        errors.append(f"要求至少使用 {req.min_batches} 批，达到单批起配量的候选只有 {len(usable)} 批。")
    minimum = sum(sorted(min(req.min_use_kg, stock) for stock in usable.values())[: req.min_batches])
    if minimum > req.target_weight_kg + req.weight_overflow_kg:
        errors.append(f"至少 {req.min_batches} 批按起配量合计需要 {minimum:,} kg，超过本单允许重量。")
    rows = [b for b in eligible if b.batch_id in usable]
    if "group_min_kg" in req.workshop:
        from .workshop import viscosity_group
        groups=defaultdict(int)
        for row in rows:
            groups[viscosity_group(row.viscosity,req.workshop["group_width"])]+=row.stock_kg
        threshold=req.workshop["group_min_kg"]
        available=sum(v for v in groups.values() if v>=threshold)
        if available<req.target_weight_kg:
            errors.append(f"满足每个粘度组至少 {threshold:,} kg 的候选库存合计 {available:,} kg，低于订单重量。")
    for key,field,label in (("bloom_gap","bloom","冻力"),("visc_gap","viscosity","粘度")):
        if key not in req.workshop:
            continue
        ordered=sorted(rows,key=lambda b:getattr(b,field))
        start=available=best=0
        for b in ordered:
            available+=b.stock_kg
            while getattr(b,field)-getattr(ordered[start],field)>req.workshop[key]+1e-9:
                available-=ordered[start].stock_kg
                start+=1
            best=max(best,available)
        if best<req.target_weight_kg:
            errors.append(f"在批间{label}差限制内，最多有 {best:,} kg 候选库存。")
    for axis, (metric, label) in enumerate(METRIC_LABELS.items()):
        if metric in req.disabled_quality:
            continue
        values = [(_effective_bv(b, req.use_calibration)[axis], b.stock_kg) for b in rows]
        lo, hi = [stock_weighted_extreme(values, req.target_weight_kg, high) for high in (False, True)]
        result["ranges"][metric] = [lo, hi]
        low, high = style_bound(req, metric + "_min"), style_bound(req, metric + "_max")
        if (metric + "_min" not in req.omitted_quality_bounds and hi < low - 1e-7) or (
            metric + "_max" not in req.omitted_quality_bounds and lo > high + 1e-7
        ):
            errors.append(
                f"按 {req.target_weight_kg:,} kg 投料，库存的{label}单项估算范围为 {lo:.6g} 至 {hi:.6g}，与订单要求无交集。"
            )
    result["status"] = "BLOCKED" if errors else "READY_FOR_SOLVER"
    return result
