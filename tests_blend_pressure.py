"""Reproducible random oracle and history-centred scale tests. All inventory is synthetic."""

import argparse
import itertools
import json
import math
import random
from collections import Counter
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook

from src.data_loader import BatchItem, BlendRequest
from src.excel_io import export_multi_plan_excel, write_inventory_excel
from src.milp_engine import run_optimization_pipeline


def stock(i, kg, bloom, visc, source):
    return BatchItem(
        batch_id=f"SYN{i:05d}",
        source=source,
        category="合成",
        extraction_pass="1",
        line_code="A",
        bags=[kg],
        bags_raw=str(kg),
        stock_kg=kg,
        orig_weight_kg=kg,
        test_date="2026-01-01",
        age_days=10,
        bloom=bloom,
        viscosity=visc,
        viscosity_drop=1,
        moisture=10,
        ph=5.8,
        color=2,
        conductivity=25,
        iph=5.5,
        peroxide=0,
        so2=3,
        ash=0.5,
        chromium=0.1,
        so2_calc=3,
        chromium_calc=0.1,
        trans_450=93,
        trans_620=99,
        bacteria_str="<10",
        mold_str="<10",
        ecoli_str="未检出",
        salmonella_str="未检出",
        micro_status="PASS",
        black_spots=1,
        fibers=1,
        impurity_raw="1黑1纤",
        is_reconstructed_demo=True,
        source_row=i + 2,
    )


def order(**params):
    return replace(
        BlendRequest(),
        allowed_sources=["酸法牛皮", "酸碱法牛皮"],
        batch_no="SYN-ORDER",
        **params,
    )


def eligible(amounts, pool, req):
    chosen = [(b, kg) for b, kg in zip(pool, amounts) if kg]
    total = sum(amounts)
    if (
        not req.target_weight_kg
        <= total
        <= req.target_weight_kg + req.weight_overflow_kg
    ):
        return False
    if not req.min_batches <= len(chosen) <= req.max_batches:
        return False
    weights = [kg for b, kg in chosen]
    if (
        min(weights) < req.min_use_kg
        or max(weights) - min(weights) > req.max_weight_spread_kg
    ):
        return False
    bids = {b.batch_id for b, kg in chosen}
    if not set(req.locked_batches) <= bids or set(req.excluded_batches) & bids:
        return False
    if sum(kg < b.stock_kg for b, kg in chosen) > req.max_split_bags:
        return False
    for b, kg in chosen:
        if not 0 < kg <= b.stock_kg or (
            kg < b.stock_kg and min(kg, b.stock_kg - kg) < req.min_split_kg
        ):
            return False
    for field, low, high in [
        ("bloom", req.bloom_min, req.bloom_max),
        ("viscosity", req.visc_min, req.visc_max),
    ]:
        value = math.fsum(getattr(b, field) * kg for b, kg in chosen) / total
        if not low - 1e-8 <= value <= high + 1e-8:
            return False
    return True


def score(amounts, pool, mode):
    nonzero = [kg for kg in amounts if kg]
    if mode == "compact_batch":
        return len(nonzero)
    if mode == "min_sources":
        return len({b.source for b, kg in zip(pool, amounts) if kg})
    return max(nonzero) - min(nonzero)


def audit(pool, req, report, truth=None):
    """Check original inventory, order and actual exported worksheet without model helpers."""
    payload = report.to_agent_dict()
    if not report.is_strictly_feasible:
        assert report.pipeline_status != "STRICT_FEASIBLE"
        return 0
    assert report.pipeline_status == "STRICT_FEASIBLE"
    wb = load_workbook(
        BytesIO(export_multi_plan_excel(req, pool, report)), read_only=True
    )
    assert len(wb.worksheets) == len(payload["solutions"])
    try:
        for ws, sol in zip(wb, payload["solutions"]):
            amounts = sol["lot_weights_kg"]
            items = {it["batch_id"]: it for it in sol["items"]}
            assert len(items) == len(sol["items"]) and set(items) == set(amounts)
            assert set(items) <= {b.batch_id for b in pool}
            vector = tuple(amounts.get(b.batch_id, 0) for b in pool)
            assert eligible(vector, pool, req) and (truth is None or vector in truth)
            total = sum(vector)
            assert total == sol["total_kg"] and len(items) == sol["batch_count"]
            rows = list(ws.values)
            hdr = next(i for i, r in enumerate(rows) if r[:2] == ("序号", "半成品批号"))
            detail = rows[hdr + 1 : hdr + 1 + len(items)]
            assert {r[1]: r[3] for r in detail} == amounts and rows[
                hdr + 1 + len(items)
            ][0] == "合计"
            orderhdr = next(
                i
                for i, r in enumerate(rows)
                if r[:2] == ("半成品批号", "领用数量 / Kg")
            )
            pick = rows[orderhdr + 1 : orderhdr + 1 + len(items)]
            assert {r[0]: int(str(r[1]).split("/")[0]) for r in pick} == amounts
            assert any(sol["solution_id"] in r for r in rows)
            for b, kg in zip(pool, vector):
                if kg:
                    it = items[b.batch_id]
                    assert (
                        it["used_kg"]
                        == kg
                        == sum(it["whole_bags_picked"]) + it["split_taken_kg"]
                    )
                    assert (
                        b.stock_kg - kg
                        == it["remaining_stock_kg"]
                        == sum(it["remaining_bags_after"])
                    )
                    assert it["source"] == b.source
            assert (
                abs(
                    sol["effective_bloom"]
                    - sum(b.bloom * k for b, k in zip(pool, vector)) / total
                )
                < 0.011
            )
            assert (
                abs(
                    sol["effective_visc"]
                    - sum(b.viscosity * k for b, k in zip(pool, vector)) / total
                )
                < 0.0011
            )
            assert not sol["can_issue_order"] and not set(sol["violations"])
            for mode, value in sol["ranking_objectives"].items():
                assert value == score(vector, pool, mode)
    finally:
        wb.close()
    return len(payload["solutions"])


def random_orders(count, seed):
    rng = random.Random(seed)
    totals = Counter()
    examples = {}
    for n in range(count):
        pool = [
            stock(
                i,
                rng.randint(4, 9),
                rng.randint(221, 244),
                rng.randint(263, 305) / 100,
                rng.choice(["酸法牛皮", "酸碱法牛皮"]),
            )
            for i in range(4)
        ]
        witness = [b.stock_kg if i in (0, 1) else 0 for i, b in enumerate(pool)]
        if n % 3 == 0:
            witness[0] -= 2
        total = sum(witness)
        center = sum(b.bloom * k for b, k in zip(pool, witness)) / total
        visc = sum(b.viscosity * k for b, k in zip(pool, witness)) / total
        delta = rng.choice([0.001, 0.25, 2, 5])
        vdelta = rng.choice([0.0001, 0.002, 0.04])
        mode = rng.choice(["compact_batch", "uniform_weights", "min_sources"])
        req = order(
            target_weight_kg=total + (n % 4 == 1),
            weight_overflow_kg=n % 2,
            min_batches=2,
            max_batches=rng.choice([2, 3, 4]),
            min_use_kg=2,
            min_split_kg=2,
            max_split_bags=n % 3,
            max_weight_spread_kg=0 if n % 5 == 0 else 6,
            bloom_target=center,
            bloom_min=center - delta,
            bloom_max=center + delta,
            visc_target=visc,
            visc_min=visc - vdelta,
            visc_max=visc + vdelta,
            locked_batches=[pool[0].batch_id] if n % 4 == 0 else [],
            excluded_batches=[pool[1].batch_id] if n % 7 == 0 else [],
            preferred_strategies=[mode],
        )
        possibilities = [[0, b.stock_kg, *range(2, b.stock_kg - 1)] for b in pool]
        truth = {v for v in itertools.product(*possibilities) if eligible(v, pool, req)}
        report = run_optimization_pipeline(
            pool, req, max_solutions=2, solve_budget_seconds=3
        )
        assert report.is_strictly_feasible == bool(truth), (
            seed,
            n,
            len(truth),
            report.pipeline_status,
        )
        if report.search_completeness == "PROVEN_UNIQUE":
            assert len(truth) == 1, (seed, n, len(truth))
        if not truth:
            assert report.pipeline_status in {
                "INFEASIBLE_ELASTIC",
                "INFEASIBLE_HARD_PHYSICAL",
                "INFEASIBLE_DIAGNOSIS_INCOMPLETE",
                "HARD_BLOCKED",
            }, (seed, n, report.pipeline_status)
        else:
            run = report.strategy_runs[0]
            if run.solve_status == "OPTIMAL_EXACT":
                best = min(score(v, pool, mode) for v in truth)
                representative = next(
                    s for s in report.solutions if s.solution_id == run.solution_id
                )
                vector = tuple(
                    representative.lot_weights_kg.get(b.batch_id, 0) for b in pool
                )
                assert score(vector, pool, mode) == best, (seed, n, mode, vector, best)
                # HiGHS reports floating-point bounds even when a picked-weight objective is integral.
                assert abs(run.primal_bound - best) < 1e-5, (
                    seed,
                    n,
                    mode,
                    best,
                    run.primal_bound,
                )
                totals["proven_objectives_checked"] += 1
        totals["worksheets_checked"] += audit(pool, req, report, truth)
        totals["feasible" if truth else "infeasible"] += 1
        if truth and len(examples) < 3:
            examples[n] = {
                "target": req.target_weight_kg,
                "cap": req.max_weight_spread_kg,
                "mode": mode,
                "result": report.solutions[0].lot_weights_kg,
            }
    return {"seed": seed, "orders": count, **dict(totals), "examples": examples}


def scale_pool(size, seed):
    rng = random.Random(seed)
    # Two available 500 kg units guarantee a feasible solution even in the narrowest range.
    pool = [
        stock(0, 500, 220, 2.70, "酸法牛皮"),
        stock(1, 500, 245.94, 3.0948, "酸法牛皮"),
    ]
    for i in range(2, size):
        pool.append(
            stock(
                i,
                rng.randint(270, 810),
                rng.randint(197, 271),
                rng.randint(2150, 3540) / 1000,
                rng.choice(["酸法牛皮", "酸碱法牛皮"]),
            )
        )
    rng.shuffle(pool)
    return pool


def scale(size, tight, seed):
    pool = scale_pool(size, seed)
    center, visc = 232.97, 2.8974
    delta, vdelta = (0.2, 0.002) if tight else (6, 0.065)
    req = order(
        target_weight_kg=1000,
        weight_overflow_kg=0,
        min_batches=2,
        max_batches=4,
        max_weight_spread_kg=100,
        min_use_kg=200,
        min_split_kg=20,
        max_split_bags=2,
        bloom_target=center,
        bloom_min=center - delta,
        bloom_max=center + delta,
        visc_target=visc,
        visc_min=visc - vdelta,
        visc_max=visc + vdelta,
        preferred_strategies=["min_sources"],
    )
    assert eligible(
        [500 if b.batch_id in {"SYN00000", "SYN00001"} else 0 for b in pool], pool, req
    )
    report = run_optimization_pipeline(pool, req, max_solutions=1)
    checked = audit(pool, req, report)
    assert report.is_strictly_feasible or report.pipeline_status == "TIMEOUT_UNKNOWN", (
        report.pipeline_status
    )
    return {
        "lots": size,
        "tight": tight,
        "status": report.pipeline_status,
        "verified_plans": checked,
        "elapsed_s": round(report.total_elapsed_ms / 1000, 3),
        "solve_status": report.strategy_runs[0].solve_status
        if report.strategy_runs
        else None,
    }


def many_bags(size, seed):
    from tests_history_replay import check

    rng = random.Random(seed)
    pool = []
    for i in range(size):
        bags = [rng.randint(180, 490) for _ in range(rng.randint(2, 4))]
        if i < 4:
            bags = [350, 400]
        bloom = (224.97, 240.97, 228.97, 236.97)[i] if i < 4 else rng.randint(198, 272)
        visc = (
            (2.7, 3.0948, 2.8, 2.9948)[i] if i < 4 else rng.randint(2240, 3430) / 1000
        )
        b = stock(i, sum(bags), bloom, visc, "酸法牛皮")
        pool.append(replace(b, bags=bags, bags_raw="+".join(map(str, bags))))
    rng.shuffle(pool)
    req = order(
        target_weight_kg=3000,
        weight_overflow_kg=0,
        min_batches=4,
        max_batches=8,
        min_use_kg=300,
        max_weight_spread_kg=100,
        max_split_bags=3,
        bloom_min=232.77,
        bloom_target=232.97,
        bloom_max=233.17,
        visc_min=2.8954,
        visc_target=2.8974,
        visc_max=2.8994,
        preferred_strategies=["compact_batch"],
    )
    # Four complete 750 kg units average exactly to both centres; the solver receives no warm start.
    known = [b for b in pool if b.batch_id in {f"SYN{i:05d}" for i in range(4)}]
    assert sum(b.stock_kg for b in known) == 3000
    assert abs(sum(b.bloom for b in known) / 4 - req.bloom_target) < 1e-8
    assert abs(sum(b.viscosity for b in known) / 4 - req.visc_target) < 1e-8
    report = run_optimization_pipeline(pool, req, max_solutions=1)
    assert report.is_strictly_feasible or report.pipeline_status == "TIMEOUT_UNKNOWN"
    return {
        "lots": size,
        "bags": sum(len(b.bags) for b in pool),
        "minimum_lots": 4,
        "status": report.pipeline_status,
        "verified_plans": check(pool, req, report),
        "elapsed_s": round(report.total_elapsed_ms / 1000, 3),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=20261127)
    parser.add_argument("--count", type=int, default=80)
    parser.add_argument("--sizes", type=int, nargs="*", default=[])
    parser.add_argument("--many-bags", type=int, nargs="*", default=[])
    parser.add_argument("--sample", type=Path)
    args = parser.parse_args()
    if args.sample:
        write_inventory_excel(str(args.sample), scale_pool(38, args.seed))
    if args.count:
        print(
            json.dumps(random_orders(args.count, args.seed), ensure_ascii=False),
            flush=True,
        )
    for size in args.sizes:
        for tight in (False, True):
            print(json.dumps(scale(size, tight, args.seed)), flush=True)
    for size in args.many_bags:
        print(json.dumps(many_bags(size, args.seed)), flush=True)
