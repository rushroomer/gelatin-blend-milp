"""Local acceptance on the original 38-unit demo and the 120-unit historical reconstruction."""

import json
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
    root = Path(__file__).resolve().parent
    hist_req, hist_pool, _ = load_excel_input(
        next((root / "demo_data").glob("case2*.xlsx"))
    )
    sample = load_inventory_pool(root / "演示用半成品库存表.xlsx")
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
