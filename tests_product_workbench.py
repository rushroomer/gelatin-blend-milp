"""Regression checks for stock changes, product-specific orders and model validation."""

import csv
import io
import tempfile
import unittest
from dataclasses import replace
from itertools import product
from pathlib import Path
from zipfile import ZipFile

import numpy as np
from openpyxl import Workbook, load_workbook

from historical_response_study import attach_assays
from src.agent_tools import (
    PRECHECK,
    build_order_request,
    execute_tool,
    make_capacity_call,
    make_solve_call,
    solve_call,
)
from src.data_loader import compute_inventory_snapshot_hash
from src.inventory_balance import export_balance, read_inventory
from src.print_forms import alignment_page, production_html
from src.product_requirements import merge_patches, parse_patches, product_template, read_template
from src.production_form import export_simulated_production_form
from src.response_surface import evaluate, postcheck
from tests_blend_pressure import stock


def fixed(pool, **order):
    fields = {"target_weight_kg": 100, "min_use_kg": 1, "max_split_bags": 0, **order}
    return solve_call(pool, make_solve_call(fields, compute_inventory_snapshot_hash(pool), 1))


def precheck(pool, **order):
    return execute_tool(
        {
            "name": PRECHECK,
            "arguments": {
                "inventory_snapshot_hash": compute_inventory_snapshot_hash(pool),
                "order": {"target_weight_kg": 100, "min_use_kg": 1, **order},
            },
        },
        pool,
    )


def book_data():
    buf = io.BytesIO()
    wb = Workbook()
    sheet = wb.active
    sheet.title = "库存"
    sheet.append(
        ["备注", "批号", "原料类型", "可用库存", "子袋明细", "冻力", "粘度", "库位编码", "原始重量"]
    )
    for i, (location, kg) in enumerate([("A", 60), ("B", 70), ("C", 80)]):
        sheet.append(["留存", "X" if i < 2 else "Y", "酸法牛皮", kg, str(kg), 220, 3.2, location, kg])
    wb.create_sheet("其他").append(["不动", "=1+2"])
    wb.save(buf)
    wb.close()
    return buf.getvalue()


class ProductWorkbench(unittest.TestCase):
    def setUp(self):
        self.pool = [
            replace(
                stock(i, 100, q, 3.0, src),
                unit_cost_per_kg=price,
                test_date=test,
                expiry_date=expiry,
                storage_unit_id=f"A-{i}",
            )
            for i, (q, src, price, test, expiry) in enumerate(
                [
                    (220, "酸法牛皮", 1.0, "2021-01-01", "2024-12-30"),
                    (230, "碱法牛皮", 3.0, "2021-02-01", "2023-12-30"),
                    (240, "猪皮", 5.0, "2021-03-01", "2025-12-30"),
                ]
            )
        ]

    def test_cost_lock_uses_physical_integer_kilograms(self):
        data = (
            "批号,皮种,结余数量,分别数量,冻力,粘度,单价（元/kg）\n"
            "B-101,酸法牛皮,1200,600+600,220,2.9,33\n"
            "B-102,碱法牛皮,1200,600+600,240,3.2,40\n"
            "B-103,酸法牛皮,900,450+450,230,3.05,35\n"
            "P-201,猪皮,800,400+400,205,2.6,29\n"
        ).encode("utf-8-sig")
        pool = read_inventory(data, "teaching.csv")
        order = dict(spec="客户自定", target_weight_kg=1000, min_use_kg=100,
                     bloom_min=228, bloom_target=235, bloom_max=242,
                     visc_min=3.0, visc_target=3.10, visc_max=3.24,
                     allowed_sources=["碱法牛皮", "酸法牛皮"], use_history_preference=False)
        report = solve_call(pool, make_solve_call(order, compute_inventory_snapshot_hash(pool), 1, 8))
        self.assertTrue(report.is_strictly_feasible, report.blocking_errors)
        solution = report.solutions[0]
        self.assertEqual({i.batch_id: i.used_kg for i in solution.items}, {"B-102": 500, "B-103": 500})
        self.assertEqual(solution.ranking_objectives["material_cost"], 37500)

    def test_weighted_precheck_and_single_sided_orders(self):
        p = self.pool
        r = precheck(p, target_weight_kg=301)
        self.assertEqual(r["status"], "BLOCKED")
        self.assertIn("1 kg", str(r["errors"]))
        r = precheck(p, target_weight_kg=250, bloom_min=235)
        self.assertEqual(r["ranges"]["bloom"], [228, 232])
        self.assertTrue(r["errors"])
        self.assertEqual(precheck(p, target_weight_kg=250, max_batches=2)["status"], "BLOCKED")
        self.assertEqual(precheck(p, target_weight_kg=10, bloom_target=1000)["status"], "READY_FOR_SOLVER")
        split_lot = [
            replace(p[0], stock_kg=60, bags=[60]),
            replace(p[0], stock_kg=60, bags=[60], storage_unit_id="Z", source_row=4),
        ]
        self.assertEqual(precheck(split_lot, min_use_kg=100)["usable_kg"], 120)
        self.assertEqual(
            precheck(p, visc_min=2, style_profile={"safety_margin": {"visc": 0.1}})["status"], "BLOCKED"
        )
        self.assertEqual(
            precheck(p, bloom_min=210, style_profile={"headroom": {"bloom": 11}})["status"],
            "READY_FOR_SOLVER",
        )

    def test_style_objectives_and_hard_constraints(self):
        p = self.pool

        def best(profile, **bounds):
            res = fixed(p, style_profile=profile, **bounds)
            self.assertTrue(res.is_strictly_feasible, res.blocking_errors)
            return res.solutions[0]

        for objective, winner in (("cost_first", 0), ("inventory_rotation", 1)):
            sol = best({"objectives": [objective]}, bloom_target=240)
            self.assertEqual(set(sol.lot_weights_kg), {p[winner].batch_id})
        sol = best({"objectives": ["batch_lean", "cost_first"]})
        self.assertEqual(list(sol.ranking_objectives), ["batch_count", "material_cost"])
        sol = best({"preferred_storage_units": ["A-2"]})
        self.assertEqual(set(sol.lot_weights_kg), {p[2].batch_id})
        self.assertEqual(
            precheck([replace(p[0], unit_cost_per_kg=None)], style_profile={"objectives": ["cost_first"]})[
                "reason_code"
            ],
            "MISSING_UNIT_COST",
        )
        self.assertEqual(
            precheck(
                [replace(p[0], expiry_date="", rotation_date_missing=True)],
                style_profile={"objectives": ["inventory_rotation"]},
            )["reason_code"],
            "MISSING_ROTATION_DATE",
        )
        sol = best(
            {"objectives": ["cost_first"], "safety_margin": {"bloom": 5}, "headroom": {"bloom": 10}},
            bloom_min=220,
            bloom_max=240,
        )
        self.assertEqual(sol.lot_weights_kg, {p[1].batch_id: 100})
        pair = {"incompatible_sources": [["酸法牛皮", "碱法牛皮"]]}
        self.assertFalse(fixed(p[:2], target_weight_kg=200, style_profile=pair).is_strictly_feasible)
        c = make_capacity_call(
            {"style_profile": pair, "min_use_kg": 1},
            compute_inventory_snapshot_hash(p[:2]),
            max_runs=2,
            max_run_kg=200,
        )
        cap = execute_tool(c, p[:2])
        self.assertEqual((cap["single"]["feasible_kg"], cap["multiple"]["feasible_kg"]), (100, 200))

    def test_preflight_never_blocks_bruteforce_witness(self):
        rng = np.random.default_rng(73)
        for _ in range(45):
            batch = [
                replace(b, bloom=float(rng.integers(190, 250)), stock_kg=5, bags=[5]) for b in self.pool
            ]
            picked = rng.integers(0, 6, 3)
            if not sum(picked):
                continue
            mass = int(sum(picked))
            value = float(sum(n * b.bloom for n, b in zip(picked, batch)) / mass)
            result = precheck(
                batch,
                target_weight_kg=mass,
                bloom_min=value - 0.05,
                bloom_max=value + 0.05,
                visc_min=2.99,
                visc_max=3.01,
            )
            self.assertEqual(result["status"], "READY_FOR_SOLVER", result)

    def test_ranked_styles_against_independent_enumeration(self):
        rng = np.random.default_rng(137)
        for trial in range(30):
            weights = list(map(int, rng.integers(5, 13, 6)))
            pool = [
                replace(
                    self.pool[i % 3],
                    batch_id=f"R-{i}",
                    source_row=i + 2,
                    stock_kg=w,
                    bags=[w],
                    unit_cost_per_kg=float(rng.integers(1, 9)),
                )
                for i, w in enumerate(weights)
            ]
            mass = weights[0] + weights[-1]
            order = ["cost_first", "batch_lean"] if trial % 2 else ["batch_lean", "cost_first"]
            compatible = [["猪皮", "酸法牛皮"]] if trial % 3 else []
            options = []
            for bits in product((0, 1), repeat=6):
                chosen = [b for b, take in zip(pool, bits) if take]
                q = sum(b.stock_kg * b.bloom for b in chosen) / mass
                if sum(b.stock_kg for b in chosen) != mass or not 219 <= q <= 237:
                    continue
                sources = {b.source for b in chosen}
                if any(a in sources and b in sources for a, b in compatible):
                    continue
                scores = {
                    "cost_first": sum(b.stock_kg * b.unit_cost_per_kg for b in chosen),
                    "batch_lean": len(chosen),
                }
                options.append(tuple(scores[k] for k in order))
            report = fixed(
                pool,
                target_weight_kg=mass,
                bloom_min=217,
                bloom_max=239,
                style_profile={
                    "objectives": order,
                    "incompatible_sources": compatible,
                    "safety_margin": {"bloom": 2},
                },
            )
            self.assertEqual(report.is_strictly_feasible, bool(options))
            if options:
                self.assertEqual(tuple(report.solutions[0].ranking_objectives.values()), min(options))

    def test_finished_acceptance_is_separate_from_blend_attributes(self):
        brief = {
            "use": "胶囊",
            "source_family": "牛皮",
            "variant": "硬胶囊",
            "finished_check": {"name": "崩解时间", "max": 12, "unit": "min", "method": "教学条件"},
        }
        r = fixed(self.pool, product_brief=brief)
        self.assertTrue(r.is_strictly_feasible)
        self.assertFalse(r.solutions[0].qa_checks)
        self.assertTrue(all("牛皮" in i.source for i in r.solutions[0].items))
        self.assertEqual(r.effective_request["product_brief"], brief)
        bad = dict(brief, finished_check=dict(brief["finished_check"], unit="N"))
        self.assertEqual(precheck(self.pool, product_brief=bad)["status"], "BLOCKED")

    def test_balance_preserves_sheet_ids_and_reimports(self):
        data = book_data()
        p = read_inventory(data, "test.xlsx")
        self.assertEqual(len(p), 3)
        report = fixed(
            p, target_weight_kg=110, locked_batches=["X"], max_batches=1, max_split_bags=2, min_split_kg=1
        )
        self.assertTrue(report.is_strictly_feasible, report.blocking_errors)
        sol = report.solutions[0]
        after = export_balance(data, "test.xlsx", report.inventory_snapshot_hash, sol)
        remaining = read_inventory(after, "test.xlsx")
        self.assertEqual(sum(b.stock_kg for b in p) - sum(b.stock_kg for b in remaining), 110)
        self.assertTrue(all(sum(b.bags) == b.stock_kg for b in remaining))
        with ZipFile(io.BytesIO(data)) as a, ZipFile(io.BytesIO(after)) as b:
            for name in a.namelist():
                if name not in ("xl/worksheets/sheet1.xml", "xl/workbook.xml"):
                    self.assertEqual(a.read(name), b.read(name))
        wb = load_workbook(io.BytesIO(after))
        self.assertEqual(wb.active["I2"].value, 60)
        self.assertTrue(wb.calculation.fullCalcOnLoad)
        self.assertTrue(wb.calculation.forceFullCalc)
        self.assertEqual(wb.calculation.calcMode, "auto")
        wb.close()
        with self.assertRaises(ValueError):
            export_balance(after, "test.xlsx", report.inventory_snapshot_hash, sol)
        with self.assertRaises(ValueError):
            export_balance(data, "test.xlsx", "old", sol)

    def test_csv_and_template_roundtrip(self):
        csv_data = "批号,原料类型,可用库存,子袋明细,冻力,粘度,客户列\nA,牛皮,100,100,225,3,原值\nB,猪皮,100,100,225,3,保留\n".encode(
            "utf-8-sig"
        )
        p = read_inventory(csv_data, "test.csv")
        r = fixed(p, locked_batches=["A"])
        final = export_balance(csv_data, "test.csv", r.inventory_snapshot_hash, r.solutions[0]).decode(
            "utf-8-sig"
        )
        self.assertEqual(list(csv.reader(io.StringIO(final)))[1][2:4], ["0", ""])
        self.assertIn("保留", final)
        patches, unknown = parse_patches("只使用牛皮，生成 3 套方案，30 秒内给结果，排除批号 B，想要好吃")
        self.assertEqual(unknown, ["想要好吃"])
        order = {
            "product_brief": {"use": "糖果", "variant": "软糖", "reference": "QA-140", "confirmed": True},
            "target_weight_kg": 100,
            "spec": "客户自定",
            "bloom_min": 220,
            "min_use_kg": 1,
        }
        cfg = product_template(order, patches, 1, 20)
        parsed, effective, limit, budget = read_template(cfg)
        self.assertEqual(parsed, order)
        self.assertNotIn("B", str(effective))
        cooked, k, seconds, err = merge_patches(parsed, effective, p, limit, budget)
        self.assertEqual((k, seconds, err), (3, 30, []))
        self.assertEqual(cooked["allowed_sources"], ["牛皮"])
        p2 = [replace(p[0], source="酸法牛皮")]
        self.assertEqual(
            merge_patches(parsed, effective, p2, limit, budget)[0]["allowed_sources"], ["酸法牛皮"]
        )
        self.assertNotEqual(compute_inventory_snapshot_hash(p), compute_inventory_snapshot_hash(p2))
        report = fixed(p, **cooked)
        wire = report.to_agent_dict()
        self.assertEqual(wire["effective_request"]["product_brief"], order["product_brief"])
        self.assertIn("remaining_stock_kg", wire["solutions"][0]["items"][0])
        form = export_simulated_production_form(build_order_request(cooked, p), report.solutions[0])
        self.assertIn(
            "QA-140",
            production_html(form, report.inventory_snapshot_hash, report.solutions[0].solution_id).decode(),
        )
        self.assertIn("软糖", alignment_page(order, patches, True).decode())

    def test_rsm_holdout_and_provenance(self):
        self.assertEqual(evaluate([], "bloom")["status"], "NEED_ASSAYS")
        rng = np.random.default_rng(94)
        rows = []
        for i in range(150):
            a, b, c = rng.dirichlet([2, 2, 2])
            y = 220 + 60 * a * b + rng.normal(0, 0.1)
            rows.append(
                dict(
                    year=2022 if i >= 100 else 2020,
                    batch_no=str(i),
                    spec="X",
                    assay_id=str(i),
                    shares={"A": a, "B": b, "C": c},
                    linear={"bloom": 220},
                    assays={"bloom": y},
                )
            )
        study = evaluate(rows, "bloom")
        self.assertEqual(study["status"], "VALIDATED_POSTCHECK", study)
        self.assertEqual(study["holdout_orders"], 50)
        self.assertLess(study["rsm"]["rmse"], study["baseline"]["rmse"])
        sol = {
            "is_feasible_strict": True,
            "total_kg": 100,
            "items": [{"source": k, "bloom": 220, "used_kg": n} for k, n in zip("ABC", [30, 40, 30])],
        }
        self.assertEqual(
            postcheck({"bloom": study}, sol, {"bloom_max": 221})["bloom"]["status"], "REVIEW_SPEC"
        )
        for x in rows:
            x["assays"]["bloom"] = 220.0
        self.assertEqual(evaluate(rows, "bloom")["status"], "KEEP_LINEAR")
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "qc.csv"
            f.write_text(
                "year,batch_no,spec,assay_id,evidence_type,bloom,visc\n2020,A,X,QC01,weighted_mean,220,3\n"
            )
            with self.assertRaises(ValueError):
                attach_assays([dict(year=2020, batch_no="A", spec="X", assays={})], f)


if __name__ == "__main__":
    unittest.main()
