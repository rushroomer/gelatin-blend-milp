from dataclasses import replace
from pathlib import Path
import unittest

from src.agent_tools import build_order_request
from src.data_loader import load_inventory_pool
from src.milp_engine import run_optimization_pipeline
from src.workshop import interaction_estimate, issues


class WorkshopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sample=load_inventory_pool(Path(__file__).with_name("演示用半成品库存表.xlsx"))[0]
        cls.pool=[replace(sample,batch_id=str(i),bags=[100],stock_kg=100,orig_weight_kg=100,bloom=b,
                          viscosity=v,density=d,source_row=i+1) for i,(b,v,d) in enumerate([(180,2,1.1),(300,4,1.2)])]

    def solve(self, rules, pool=None, **params):
        pool=pool or self.pool
        order=dict(recipe_only=True,target_weight_kg=200,min_use_kg=1,weight_overflow_kg=0,
                   bloom_min=210.,bloom_target=240.,bloom_max=260.,workshop=rules)
        req=build_order_request(dict(order,**params),pool)
        return run_optimization_pipeline(pool,req,max_solutions=1,solve_budget_seconds=4)

    def test_selected_ranges_and_wide_target(self):
        self.assertTrue(self.solve(dict(bloom_gap=150,visc_gap=2,density_gap=.11,wide_bloom_floor=239,low_share=30)).is_strictly_feasible)
        for rule in [dict(bloom_gap=100),dict(visc_gap=1),dict(density_gap=.05),dict(wide_bloom_floor=245)]:
            report=self.solve(rule)
            self.assertFalse(report.solutions)
            self.assertEqual(report.pipeline_status,"INFEASIBLE_HARD_PHYSICAL")

    def test_age_and_trial(self):
        pool=[replace(b,age_days=100*i,rotation_date_missing=False) for i,b in enumerate(self.pool)]
        rep=self.solve({"fifo":True},pool,target_weight_kg=100,bloom_min=150,bloom_target=240,bloom_max=310)
        self.assertTrue(rep.solutions)
        mixed=[self.pool[0],replace(self.pool[1],source="鲜猪皮")]
        self.assertFalse(self.solve({"single_source":True},mixed).solutions)
        s=self.solve({"single_source":False},mixed).solutions[0]
        self.assertEqual(s.disposition_status,"TRIAL_ONLY")
        self.assertFalse(s.can_issue_order)

    def test_measured_only(self):
        item=replace(self.pool[0],imputed_fields=["moisture"],chromium=None,bacteria_str="<1000",density=None)
        self.assertEqual(len(issues(item,dict(moisture=14,chromium=1,bacteria=100,density_gap=.1))),4)
        self.assertFalse(issues(replace(item,chromium=.2,bacteria_str="<10"),dict(chromium=.5,bacteria=100)))

    def test_two_process_model(self):
        def lots(i):
            return [dict(id="A",source="牛",kg=i),dict(id="B",source="猪",kg=100-i)]
        rows=[dict(spec="220BL",lots=lots(i),theoretical=[230,3],measured=[230,3+2*i*(100-i)/10000]) for i in [10,20,30,40,60]]
        self.assertIsNone(interaction_estimate(rows[:2],"220BL",lots(50),3))
        prediction,n,err=interaction_estimate(rows,"220BL",lots(50),3)
        self.assertAlmostEqual(prediction,3.5)
        self.assertAlmostEqual(err,0)
