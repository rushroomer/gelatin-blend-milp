"""Enumerate distinct freely chosen lot sets in the native bag-level MILP."""
import argparse
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
from time import monotonic

from openpyxl import load_workbook

from historical_order_trial import COW, issue_dates, reconciled_order, reconstruct
from src.agent_tools import build_order_request
from src.milp_engine import (
    _construct_milp_context, _extract_solution, filter_and_precheck,
)


ORDERS = ("2209027", "2207082", "2211124", "2204137", "2203002")
PIG = {"鲜皮", "鲜冻皮", "鲜猪皮", "母猪皮", "二层", "二层皮", "二层母猪皮"}
TOLERANCE = Fraction(1, 200)


def check_recipe(solution, eligible, original, target, centers):
    stocks = {b.batch_id: b for b in eligible}
    weights = {}
    for item in solution.items:
        b = stocks[item.batch_id]
        assert item.batch_id not in weights and 500 <= item.used_kg <= b.stock_kg
        bags = Counter(b.bags)
        bags.subtract(item.whole_bags_picked)
        if item.split_taken_kg:
            assert 0 < item.split_taken_kg < item.split_bag_orig_kg
            bags[item.split_bag_orig_kg] -= 1
        assert min(bags.values()) >= 0
        assert sum(item.whole_bags_picked) + item.split_taken_kg == item.used_kg
        weights[item.batch_id] = item.used_kg
    assert sum(weights.values()) == solution.total_kg == target
    readings = [sum(kg * Fraction(str(getattr(stocks[bid], key))) for bid, kg in weights.items()) / target
                for key in ("bloom", "viscosity")]
    deviation = [v / c - 1 for v, c in zip(readings, centers)]
    assert all(abs(d) <= TOLERANCE for d in deviation)
    return dict(weights=weights, readings=list(map(float,readings)), delta=list(map(float,deviation)),
                common=sorted(original.keys() & weights.keys()))


def run_order(forms, process, sheets, dates, batch_no, seconds):
    fields, centers, original, refs = reconciled_order(forms, process, batch_no)
    pool, origins = reconstruct(sheets, dates, fields)
    note = fields["order_note"]
    if "纯猪皮" in note:
        pool = [b for b in pool if origins[b.batch_id][0][0]=="猪皮" and b.source in PIG]
        fields["allowed_sources"] = sorted({b.source for b in pool})
    elif "牛皮" in note:
        pool = [b for b in pool if origins[b.batch_id][0][0]=="牛皮" and b.source in COW]
        fields["allowed_sources"] = COW
    for metric, c in zip(("bloom", "visc"), centers):
        fields.update({metric+"_target":float(c), metric+"_min":float(c*(1-TOLERANCE)),
                       metric+"_max":float(c*(1+TOLERANCE))})
    fields.update(recipe_only=True, preferred_strategy="feasible_only", use_history_preference=False,
                  weight_overflow_kg=0, min_use_kg=500)
    req = build_order_request(fields, pool)
    assert not req.parse_errors and req.min_batches==1 and req.max_batches>=len(pool)
    eligible, _, ok, reason, *_ = filter_and_precheck(pool, req)
    assert ok, reason
    assert len({b.batch_id for b in eligible}) == len(eligible)
    start = monotonic()
    deadline = start + seconds
    ctx = _construct_milp_context(eligible, req, time_limit=seconds, mip_rel_gap=0.)
    results, seen = [], set()
    exhausted = False
    while monotonic() < deadline:
        out = ctx.mb.solve(deadline=deadline)
        if out.status == "INFEASIBLE_PROVEN":
            exhausted = True
            break
        if out.values is None:
            if out.status == "TIMEOUT_NO_SOLUTION":
                break
            raise RuntimeError(f"{batch_no}: {out.status}")
        sol, idxs, _ = _extract_solution(ctx,out,eligible,req,"feasible_only",False,0.,str(len(results)+1))
        assert sol.is_feasible_strict and not sol.violations
        record = check_recipe(sol,eligible,original,req.target_weight_kg,centers)
        key = frozenset(record["weights"])
        assert key not in seen
        seen.add(key)
        results.append(record)
        # Forbid precisely this set. Subsets, supersets and one-lot substitutions stay available.
        active = set(idxs)
        ctx.mb.add_constr({v:1 if i in active else -1 for i,v in enumerate(ctx.y_vars)},ub=len(active)-1)
    if req.target_weight_kg < 2*req.min_use_kg:
        possible = {b.batch_id for b in eligible if b.stock_kg>=req.target_weight_kg and
                    all(abs(Fraction(str(v))/c-1)<=TOLERANCE for v,c in zip((b.bloom,b.viscosity),centers))}
        assert all(len(s)==1 for s in seen)
        exhausted = possible == {next(iter(s)) for s in seen}
    ids = {b.batch_id for b in eligible}
    return dict(order=fields, refs=refs, original=original, centers=list(map(float,centers)),
                candidates=len(eligible), original_available=sorted(original.keys() & ids),
                inventory={b.batch_id:[b.stock_kg,b.bloom,b.viscosity,b.source,*origins[b.batch_id][0]]
                           for b in eligible}, seconds=seconds, exhausted=exhausted, results=results)


def main(ledger, destination, seconds):
    wb = load_workbook(ledger, read_only=True, data_only=True)
    try:
        forms = list(wb["2022年拌粉单打印"].values)
        process = list(wb["拌粉过程（2022）"].values)
        sheets = [(n,list(wb[n].values)) for n in ("牛皮","猪皮")]
    finally:
        wb.close()
    dates = issue_dates(forms)
    studies = []
    for bid in ORDERS:
        study = run_order(forms,process,sheets,dates,bid,seconds)
        studies.append(study)
        print(bid, study["order"]["spec"], study["candidates"], len(study["results"]), study["exhausted"], flush=True)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(studies,ensure_ascii=False),encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--seconds", type=float, default=30.)
    args = parser.parse_args()
    if args.seconds<=0:
        parser.error("--seconds must be positive")
    main(args.ledger,args.output,args.seconds)
