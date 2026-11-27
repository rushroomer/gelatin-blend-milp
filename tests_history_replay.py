"""Local acceptance on the original 38-unit demo and the 120-unit historical reconstruction."""

import argparse
import json
import random
from collections import Counter
from dataclasses import replace
from io import BytesIO
from pathlib import Path

from openpyxl import load_workbook
from src.data_loader import SOURCE_CALIBRATION, load_excel_input, load_inventory_pool
from src.demo_examples import material_selection_order
from src.excel_io import export_multi_plan_excel
from src.milp_engine import run_optimization_pipeline


def check(pool, req, report):
    original = {(b.batch_id, b.storage_unit_id): b for b in pool}
    if not report.is_strictly_feasible:
        return 0
    wb = load_workbook(
        BytesIO(export_multi_plan_excel(req, pool, report)), read_only=True
    )
    try:
        for sheet, sol in zip(wb, report.solutions, strict=True):
            lots = Counter()
            blo = vis = 0.0
            splits = 0
            demo = 0
            for it in sol.items:
                b = original[it.batch_id, it.storage_unit_id]
                assert (
                    b.source in req.allowed_sources
                    and it.batch_id not in req.excluded_batches
                )
                bag_counts = Counter(b.bags)
                bag_counts.subtract(it.whole_bags_picked)
                if it.split_taken_kg:
                    assert (
                        req.min_split_kg
                        <= it.split_taken_kg
                        <= it.split_bag_orig_kg - req.min_split_kg
                    )
                    bag_counts[it.split_bag_orig_kg] -= 1
                    splits += 1
                assert min(bag_counts.values()) >= 0
                assert it.used_kg == sum(it.whole_bags_picked) + it.split_taken_kg
                assert b.stock_kg - it.used_kg == sum(it.remaining_bags_after)
                lots[it.batch_id] += it.used_kg
                kb, kv = (
                    SOURCE_CALIBRATION.get(b.source, (1, 1))
                    if req.use_calibration
                    else (1, 1)
                )
                blo += it.used_kg * b.bloom * kb
                vis += it.used_kg * b.viscosity * kv
                demo += it.used_kg * b.is_reconstructed_demo
            kg = sum(lots.values())
            assert set(req.locked_batches) <= lots.keys()
            for lot, weight in lots.items():
                if weight < req.min_use_kg:
                    assert req.allow_tail_full_clear and weight == sum(
                        b.stock_kg for b in pool if b.batch_id == lot
                    )
            bounds = [
                ("color", None, req.color_max),
                ("moisture", None, req.moisture_max),
                ("viscosity_drop", None, req.visc_drop_max),
                ("ph", req.ph_min, req.ph_max),
                ("conductivity", None, req.cond_max),
                ("trans_450", req.trans_450_min, None),
                ("trans_620", req.trans_620_min, None),
                ("black_spots", None, req.black_max),
                ("fibers", None, req.fiber_max),
                ("effective_so2", None, req.so2_max),
                ("effective_chromium", None, req.chromium_max),
            ]
            for metric, low, high in bounds:
                avg = (
                    sum(
                        it.used_kg
                        * getattr(original[it.batch_id, it.storage_unit_id], metric)
                        for it in sol.items
                    )
                    / kg
                )
                assert low is None or avg >= low - 1e-7, (metric, avg, low)
                assert high is None or avg <= high + 1e-7, (metric, avg, high)
            blooms = [
                original[it.batch_id, it.storage_unit_id].bloom for it in sol.items
            ]
            assert max(blooms) - min(blooms) <= req.bloom_spread_max + 1e-7
            assert (
                req.target_weight_kg
                <= kg
                <= req.target_weight_kg + req.weight_overflow_kg
            )
            assert (
                req.min_batches <= len(lots) <= req.max_batches
                and splits <= req.max_split_bags
            )
            assert max(lots.values()) - min(lots.values()) <= req.max_weight_spread_kg
            assert req.bloom_min - 1e-7 <= blo / kg <= req.bloom_max + 1e-7
            assert req.visc_min - 1e-7 <= vis / kg <= req.visc_max + 1e-7
            assert 100 * demo <= req.demo_share_max * kg and lots == sol.lot_weights_kg
            data = list(sheet.values)
            start = (
                next(i for i, r in enumerate(data) if r[:2] == ("序号", "半成品批号"))
                + 1
            )
            assert [(r[1], r[3]) for r in data[start : start + len(sol.items)]] == [
                (it.batch_id, it.used_kg) for it in sol.items
            ]
    finally:
        wb.close()
    return len(report.solutions)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--random-orders", type=int, default=0)
    parser.add_argument(
        "--cases",
        type=int,
        nargs="+",
        help="Replay only these zero-based random order numbers",
    )
    parser.add_argument(
        "--budget", type=float, default=5, help="Random-order solve budget in seconds"
    )
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    hist_req, hist_pool, _ = load_excel_input(
        next((root / "demo_data").glob("case2*.xlsx"))
    )
    sample = load_inventory_pool(root / "演示用半成品库存表.xlsx")
    if args.random_orders:
        rng = random.Random(350710)
        for i in range(args.random_orders):
            total = rng.choice([3000, 5000, 10000])
            center = 232.97 + rng.randint(-100, 100) / 100
            visc = 2.8974 + rng.randint(-80, 80) / 10000
            db, dv = rng.choice([(0.2, 0.002), (1.0, 0.015), (4, 0.05)])
            cap = rng.choice([0, 100, 350])
            mode = rng.choice(["compact_batch", "uniform_weights", "min_sources"])
            req = replace(
                material_selection_order(),
                target_weight_kg=total,
                weight_overflow_kg=0,
                min_batches=2,
                max_batches=8,
                max_split_bags=4,
                max_weight_spread_kg=cap,
                bloom_min=center - db,
                bloom_target=center,
                bloom_max=center + db,
                visc_min=visc - dv,
                visc_target=visc,
                visc_max=visc + dv,
                preferred_strategies=[mode],
            )
            if args.cases is not None and i not in args.cases:
                continue
            report = run_optimization_pipeline(
                sample, req, max_solutions=2, solve_budget_seconds=args.budget
            )
            count = check(sample, req, report)
            print(
                json.dumps(
                    {
                        "case": i,
                        "kg": total,
                        "cap": cap,
                        "mode": mode,
                        "window": [db, dv],
                        "status": report.pipeline_status,
                        "checked": count,
                        "weights": list(report.solutions[0].lot_weights_kg.values())
                        if count
                        else [],
                    }
                ),
                flush=True,
            )
        raise SystemExit(0)
    for name, req, pool in [
        ("demo", material_selection_order(), sample),
        ("historical", hist_req, hist_pool),
    ]:
        for tight in (False, True):
            db, dv = (0.2, 0.002) if tight else (6, 0.065)
            req = replace(
                req,
                bloom_target=232.97,
                bloom_min=232.97 - db,
                bloom_max=232.97 + db,
                visc_target=2.8974,
                visc_min=2.8974 - dv,
                visc_max=2.8974 + dv,
                max_weight_spread_kg=100 if name == "demo" else 1500,
                preferred_strategies=["compact_batch"],
            )
            result = run_optimization_pipeline(pool, req, max_solutions=1)
            print(
                json.dumps(
                    dict(
                        pool=name,
                        units=len(pool),
                        tight=tight,
                        status=result.pipeline_status,
                        verified=check(pool, req, result),
                        seconds=result.total_elapsed_ms / 1000,
                    ),
                    ensure_ascii=False,
                ),
                flush=True,
            )
