from dataclasses import replace
from pathlib import Path
import unittest
from src.data_loader import load_inventory_pool
from src.agent_tools import build_order_request
from src.milp_engine import run_optimization_pipeline
from src.attributes import NUMBERS,errors,issues

class AttributeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        b=load_inventory_pool(Path(__file__).with_name("演示用半成品库存表.xlsx"))[0]
        cls.pool=[replace(b,stock_kg=w,orig_weight_kg=w,bags=[w],source_row=i,batch_id=str(i),
                          imputed_fields=[],unresolved_safety_readings={},**{k:v for k in NUMBERS})
                  for i,(w,v) in enumerate([(100,1.),(300,3.)])]

    def solve(self,attr,pool=None):
        pool=pool or self.pool
        req=build_order_request(dict(recipe_only=True,target_weight_kg=400,attributes=attr,min_use_kg=0),pool)
        return run_optimization_pipeline(pool,req,max_solutions=1,solve_budget_seconds=3)

    def test_all_numeric(self):
        for k in NUMBERS:
            with self.subTest(k=k):
                report=self.solve({k:dict(mix_min=2.5,mix_max=2.5,lot_min=1)})
                self.assertTrue(report.is_strictly_feasible,report.blocking_errors)
                check=next(c for c in report.solutions[0].qa_checks if c.metric_key=="attribute_"+k)
                self.assertEqual(check.predicted_value,2.5)
                self.assertFalse(self.solve({k:dict(lot_max=2.5)}).is_strictly_feasible)
                self.assertFalse(self.solve({k:dict(mix_min=2.6)}).is_strictly_feasible)

    def test_blank_missing_and_categories(self):
        b=replace(self.pool[0],ash=None,odor="酸臭味",ecoli_str="阳性",imputed_fields=["moisture"])
        self.assertEqual(issues(b,{}),[])
        for rule in ({"ash":{"mix_max":1}},{"moisture":{"lot_min":1}},{"odor":"无异味"},{"ecoli_str":True}):
            self.assertTrue(issues(b,rule))
        self.assertTrue(errors({"odor":{"mix_max":2}}))
        self.assertTrue(errors({"ash":{"mix_min":3,"mix_max":2}}))

    def test_inventory_value_filters(self):
        b=replace(self.pool[0],salmonella_str="未检出",bacteria_str="<10",odor="无异味")
        self.assertFalse(issues(b,{"bacteria_str":{"include":["<10"],"max":1000},
                                   "salmonella_str":{"exclude":["△"]},"odor":{"include":["无异味"]}}))
        for key,val in (("odor",""),("salmonella_str","未检/待确认"),("salmonella_str","△")):
            self.assertTrue(issues(replace(b,**{key:val}),{key:{"exclude":["△"]}}))
        self.assertTrue(errors({"odor":{"include":["A"],"exclude":["A"]}}))
