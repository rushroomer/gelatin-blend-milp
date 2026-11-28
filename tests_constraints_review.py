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

    def test_every_quality_boundary_in_fixed_and_capacity_calls(self):
        from src.agent_tools import execute_tool, make_capacity_call, make_solve_call
        # Each order changes just one bound to either side of one measured lot.
        fields = {"bloom_min":"bloom","bloom_max":"bloom","visc_min":"viscosity","visc_max":"viscosity",
                  "color_max":"color","moisture_max":"moisture","visc_drop_max":"viscosity_drop",
                  "ph_min":"ph","ph_max":"ph","cond_max":"conductivity","trans_450_min":"trans_450",
                  "trans_620_min":"trans_620","black_max":"black_spots","fiber_max":"fibers"}
        pool = [self.base]
        snapshot = compute_inventory_snapshot_hash(pool)
        for key, attr in fields.items():
            for inside in (True, False):
                with self.subTest(key=key, inside=inside):
                    offset = .1 * (1 if inside == key.endswith("_max") else -1)
                    condition = {key:getattr(self.base,attr)+offset, "min_use_kg": 1}
                    fixed = execute_tool(make_solve_call(dict(condition,target_weight_kg=100), snapshot, 1),pool)
                    capacity = execute_tool(make_capacity_call(condition, snapshot, max_runs=1,max_run_kg=100),pool)
                    self.assertEqual(fixed["is_strictly_feasible"], inside)
                    self.assertEqual(capacity["single"]["feasible_kg"], 100 if inside else 0)
                    if inside:
                        self.assertNotIn("precision", fixed["solutions"][0]["ranking_objectives"])
                        self.assertNotIn(key.rsplit("_",1)[0]+"_target",fixed["effective_request"])

    def test_explicit_lot_filter_and_price_roundtrip(self):
        from src.agent_tools import make_solve_call, solve_call
        pool = [replace(self.base, batch_id=k, moisture=m, unit_cost_per_kg=c) for k,m,c in
                (("A",18.,2.125),("B",6.,0.))]
        snap = compute_inventory_snapshot_hash(pool)
        def solve(**options):
            return solve_call(pool,make_solve_call(dict(target_weight_kg=200, min_use_kg=1, **options),snap,1))
        self.assertTrue(solve(moisture_max=12.).is_strictly_feasible)
        self.assertFalse(solve(batch_moisture_max=14.).is_strictly_feasible)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/"prices.xlsx"
            write_inventory_excel(path,pool)
            self.assertEqual([b.unit_cost_per_kg for b in load_inventory_pool(path)],[2.125,0.])
        for value in (-1,"3美元","1元/吨"):
            with self.assertRaises(ValueError):
                self.parse({**self.row,"单价（元/kg）":value})

    def test_priority_conflicts_and_unknown_prices(self):
        from src.agent_tools import make_solve_call, execute_tool
        def solve(data, **order):
            pool = [replace(self.unit(k,k,w), bloom=q, unit_cost_per_kg=p) for k,w,q,p in data]
            call = make_solve_call(dict(target_weight_kg=100,min_use_kg=1,max_split_bags=0,**order),
                                   compute_inventory_snapshot_hash(pool),1)
            return execute_tool(call,pool)
        data=[("A",100,234,1),("B",50,236,10),("C",50,236,10),("D",100,236,12)]
        bounds = {"bloom_min":233., "bloom_max":239., "bloom_target":236.}
        report=solve(data,**bounds)
        self.assertEqual(report["solutions"][0]["lot_weights_kg"],{"B":50,"C":50})
        self.assertEqual(report["solutions"][0]["ranking_objectives"],{"precision":0.,"material_cost":1000.,"batch_count":2})
        self.assertEqual(solve(data,**bounds,max_batches=1)["solutions"][0]["lot_weights_kg"],{"D":100})
        self.assertEqual(solve([*data[:-1],("D",100,236,10)],**bounds)["solutions"][0]["lot_weights_kg"],{"D":100})
        missing=solve([*data[:-1],("D",100,236,None)],**bounds)
        self.assertEqual(missing["cost_comparison"],"SKIPPED_INCOMPLETE_PRICES")
        self.assertEqual(missing["solutions"][0]["lot_weights_kg"],{"D":100})
        self.assertEqual(solve(data,bloom_min=233.)["solutions"][0]["lot_weights_kg"],{"A":100})
        self.assertEqual(solve([("A",100,260,1)],bloom_min=250.)["solutions"][0]["qa_checks"][0]["rule_desc"],"≥ 250.0")
        # Target-only order accepts a lot outside the template interval.
        self.assertEqual(solve([("A",100,260,1)],bloom_target=261.)["solutions"][0]["ranking_objectives"]["precision"],.5)

    def test_random_priority_vs_exhaustive_oracle(self):
        from random import Random
        from src.agent_tools import make_solve_call, execute_tool
        rng = Random(20261128)
        for i in range(48):
            pool=[replace(self.unit(str(k),str(k),rng.randint(2,7)),bloom=float(rng.randint(228,240)),
                          viscosity=rng.choice([2.7,2.8,2.9]),unit_cost_per_kg=rng.choice([0.,1.25,12.]))
                  for k in range(4)]
            target=rng.randint(5,11)
            order=dict(target_weight_kg=target,min_use_kg=1,weight_overflow_kg=i%4,bloom_min=229.,bloom_max=239.,
                       bloom_target=234.,visc_target=2.8,visc_min=2.65,visc_max=3.1,
                       max_batches=1+i%4,max_weight_spread_kg=i%5,max_split_bags=1)
            feasible=[]
            for qty in product(*(range(b.stock_kg+1) for b in pool)):
                total=sum(qty)
                if not target<=total<=target+i%4:
                    continue
                picks=[x for x in qty if x]
                if len(picks)>order["max_batches"] or max(picks)-min(picks)>i%5:
                    continue
                if sum(0<x<b.stock_kg for b,x in zip(pool,qty))>1:
                    continue
                bloom=sum(b.bloom*x for b,x in zip(pool,qty))/total
                visc=sum(b.viscosity*x for b,x in zip(pool,qty))/total
                if not 229<=bloom<=239 or not 2.65<=visc<=3.1:
                    continue
                err=abs(bloom-234)/5+abs(visc-2.8)/(.3 if visc>=2.8 else .15)
                feasible.append((round(err,8),sum(b.unit_cost_per_kg*x for b,x in zip(pool,qty)),len(picks)))
            report=execute_tool(make_solve_call(order,compute_inventory_snapshot_hash(pool),1),pool)
            self.assertEqual(report["is_strictly_feasible"],bool(feasible),(i,report["pipeline_status"]))
            if feasible:
                s=report["solutions"][0]
                values=s["ranking_objectives"]
                self.assertAlmostEqual(values["precision"],min(feasible)[0],places=7)
                self.assertEqual((values["material_cost"],s["batch_count"]),min(feasible)[1:])
                self.assertTrue(all(stage["status"].startswith("OPTIMAL") for stage in s["priority_stages"]))

    def test_default_lot_minimum_blocks_one_kg_unless_order_allows_it(self):
        from src.agent_tools import execute_tool, make_capacity_call, make_solve_call
        pool = [self.unit("A", "1", 999), self.unit("B", "2", 1)]
        snapshot = compute_inventory_snapshot_hash(pool)
        for limits, expected_mass in (({}, 999), ({"min_use_kg": 1}, 1000), ({"min_use_kg": 0}, 1000)):
            with self.subTest(limits=limits):
                fixed = execute_tool(make_solve_call(dict(target_weight_kg=1000, **limits), snapshot, 1), pool)
                self.assertEqual(fixed["effective_request"]["min_use_kg"], limits.get("min_use_kg", 500))
                self.assertEqual(fixed["is_strictly_feasible"], expected_mass == 1000)
                capacity = execute_tool(make_capacity_call(limits, snapshot, max_runs=2, max_run_kg=1000), pool)
                for mode in ("single", "multiple"):
                    self.assertEqual(capacity[mode]["feasible_kg"], expected_mass)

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
