"""Focused counterexamples for request, inventory, multi-location lots and quality gates."""
from dataclasses import replace
from itertools import product
from pathlib import Path
import tempfile
import unittest

import pandas as pd

from src.data_loader import (
    apply_spec_defaults, compute_inventory_snapshot_hash, load_inventory_pool,
    parse_inventory_dataframe, parse_sub_bags,
)
from src.excel_io import write_inventory_excel
from src.milp_engine import build_qa_checks, filter_and_precheck, solve_strict_single, validate_request_inputs


class ConstraintReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.row = {
            "结余数量": 100, "分别数量": "100", "批号": "A", "皮种": "酸法牛皮",
            "冻力": 236, "勃氏粘度": 2.80045, "色泽": 3, "粘度下降": 2,
            "水份": 11, "PH": 5.8, "电导率": 40, "等电点": 5.8,
            "过氧化物": 0, "二氧化硫 (ppm)": 4, "铬": 0.2,
            "透光率450": 90, "透光率620": 98, "细菌总数": "<10", "霉菌": "<10",
            "大肠杆菌": "未检出", "沙门氏菌": "未检出", "杂质": "2黑2纤",
        }
        cls.base = cls.parse(cls.row)
        cls.req = apply_spec_defaults(dict(spec="220BL", target_weight_kg=100, weight_overflow_kg=0,
                                          min_use_kg=1, max_split_bags=0))

    @staticmethod
    def parse(row):
        return parse_inventory_dataframe(pd.DataFrame([row]), use_positional_fallbacks=False)[0]

    @classmethod
    def unit(cls, batch, location, weight):
        return replace(cls.base, batch_id=batch, storage_unit_id=location,
                       stock_kg=weight, bags=[weight], bags_raw=str(weight), orig_weight_kg=weight)

    def test_request_integer_boolean_and_snapshot(self):
        for key, value in [("min_batches", 2.5), ("max_weight_spread_kg", 1.1),
                           ("target_weight_kg", True), ("allow_pending_micro", "maybe")]:
            self.assertTrue(validate_request_inputs(apply_spec_defaults({key: value})))
        self.assertTrue(validate_request_inputs(replace(self.req, min_batches=3, max_batches=2)))
        for changed in [replace(self.base, ph=6), replace(self.base, source="鲜皮"),
                        replace(self.base, imputed_fields=["ph"])]:
            self.assertNotEqual(compute_inventory_snapshot_hash([self.base]), compute_inventory_snapshot_hash([changed]))
        self.assertTrue(parse_sub_bags("50.6+49.4", 100)[1])
        self.assertTrue(parse_sub_bags("-100", 100)[1])
        self.assertFalse(parse_sub_bags("40 kg + 60 kg", 100)[1])

    def test_lot_grouping_against_independent_enumeration(self):
        pool = [self.unit("A","L1",20), self.unit("A","L2",30), self.unit("B","L3",40)]
        for target, cap in product([20, 30, 40, 50, 60, 70, 90], [5, 20]):
            req = replace(self.req, target_weight_kg=target, max_weight_spread_kg=cap,
                          min_use_kg=30, locked_batches=["A"])
            options = []
            for pick in product([0,1], repeat=3):
                weights = {"A": 20*pick[0]+30*pick[1], "B":40*pick[2]}
                used = {bid:w for bid,w in weights.items() if w}
                if ("A" in used and sum(used.values()) == target and min(used.values()) >= 30
                        and max(used.values()) - min(used.values()) <= cap):
                    options.append(used)
            _, sol, _, _ = solve_strict_single(pool, req, strategy_code="compact_batch")
            self.assertEqual(sol is not None, bool(options), (target,cap))
            if sol:
                self.assertIn(sol.lot_weights_kg, options)
                self.assertEqual(sol.batch_count, len(sol.lot_weights_kg))
                self.assertEqual(sol.partial_batch_count, int(sol.lot_weights_kg["A"] < 50))
        req = replace(self.req, target_weight_kg=50, min_use_kg=50, locked_batches=["A"], max_batches=1)
        self.assertTrue(filter_and_precheck(pool,req)[2])
        self.assertEqual(solve_strict_single(pool,req)[1].lot_weights_kg, {"A":50})
        self.assertFalse(filter_and_precheck([self.unit("A","",20), self.unit("A","L2",30)], req)[2])

    def test_split_and_tail_apply_to_lot(self):
        pool = [self.unit("A","L1",100), self.unit("A","L2",100)]
        req = replace(self.req,target_weight_kg=90,max_split_bags=2,min_split_kg=20)
        self.assertIsNone(solve_strict_single(pool,req)[1])  # taking 45+45 would use two partial bags of A
        req = replace(req,target_weight_kg=200,min_use_kg=300,allow_tail_full_clear=True)
        sol = solve_strict_single(pool,req)[1]
        self.assertEqual(len(sol.applied_exceptions),1)
        self.assertTrue(all(i.tail_clear_exempted for i in sol.items))
        self.assertIsNone(solve_strict_single(pool,replace(req,target_weight_kg=100))[1])

    def test_raw_units_roundtrip_and_safety_gates(self):
        for header in ["二氧化硫 ＜1ml", "二氧化硫"]:
            row = dict(self.row)
            row[header] = row.pop("二氧化硫 (ppm)")
            batch = self.parse(row)
            self.assertIsNone(batch.so2)
            self.assertEqual(batch.so2_source_value,"4")
            self.assertFalse(filter_and_precheck([batch],replace(self.req,allow_unmeasured_safety=False))[2])
            preview = solve_strict_single([batch],self.req)[1]
            self.assertFalse(preview.can_issue_order)
            so2_check = next(c for c in preview.qa_checks if c.metric_key == "so2")
            self.assertEqual((so2_check.status, so2_check.evidence_status), ("YELLOW","INCLUDES_ESTIMATES"))
            other = replace(self.base, batch_id="B", storage_unit_id="L2")
            with tempfile.TemporaryDirectory() as folder:
                file = Path(folder)/"units.xlsx"
                write_inventory_excel(file,[batch,other])
                restored = load_inventory_pool(file)
                self.assertEqual((restored[0].so2,restored[0].so2_source_header,restored[0].so2_source_value),
                                 (None,header,"4"))
                self.assertEqual((restored[1].so2, restored[1].storage_unit_id),(4,"L2"))
        for unsafe in [self.parse({**self.row,"铬":">2"}),replace(self.base,moisture=float("nan")),
                       replace(self.base,stock_kg=101),replace(self.base,ecoli_str="阳性")]:
            self.assertFalse(filter_and_precheck([unsafe],self.req)[2])
        # A stale precomputed estimate cannot override a later laboratory value.
        bad = replace(self.base,so2=25.,so2_calc=1.)
        self.assertFalse(filter_and_precheck([bad],replace(self.req,so2_max=20.))[2])

    def test_full_precision_and_disabled_quality_gate(self):
        req=replace(self.req,visc_min=2.80044,visc_max=2.80046,visc_target=2.80045)
        sol=solve_strict_single([self.base],req)[1]
        check=next(c for c in sol.qa_checks if c.metric_key=="viscosity")
        self.assertNotEqual(check.status,"RED")
        self.assertAlmostEqual(check.predicted_value,2.80045)
        self.assertEqual(sol.qa_checks,build_qa_checks(sol,req))
        self.assertTrue(sol.can_issue_order)
        self.assertEqual(sol.abs_tol,1e-8)
        self.assertFalse(solve_strict_single([self.base],replace(req,disabled_quality=["moisture"]))[1].can_issue_order)

    def test_confirmed_lot_hold_and_unit_specific_holds(self):
        left=self.unit("A","L1",100)
        right=self.unit("A","L2",100)
        req=replace(self.req,locked_batches=["A"],allow_unmeasured_safety=False)
        for failed in [replace(left,micro_status="FAIL"), replace(left,ecoli_str="阳性"), replace(left,chromium=3),
                       replace(left,chromium=3,moisture=float("nan"))]:
            eligible, counts, ok, *_=filter_and_precheck([failed,right],req)
            self.assertFalse(ok)
            self.assertFalse(eligible)
            self.assertEqual(counts["同批其他库位已确认安全超限"],1)
        for local in [replace(left,bag_mismatch=True), replace(left,so2=None,so2_calc=100)]:
            eligible, _, ok, *_=filter_and_precheck([local,right],req)
            self.assertTrue(ok)
            self.assertEqual([b.storage_unit_id for b in eligible],["L2"])


if __name__ == "__main__":
    unittest.main()
