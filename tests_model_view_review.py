"""Checks for the order-specific model and metric view. Run from the project root."""
from dataclasses import fields
from pathlib import Path
import unittest
from unittest.mock import patch
import asyncio

from streamlit.testing.v1 import AppTest

from src.data_loader import BatchItem, OPTIONAL_QUALITY, VALID_STRATEGIES, apply_spec_defaults
from src.milp_engine import RecipeSolution
from src.model_view import METRICS, objective_formula, quality_rows


class ModelViewTests(unittest.TestCase):
    def test_metric_bindings_and_switches(self):
        req = apply_spec_defaults({
            "spec": "220BL", "visc_min": 2.73, "visc_max": 2.82,
            "demo_share_max": 0, "use_calibration": True, "disabled_quality": ["ph", "bloom_spread"],
        })
        self.assertEqual(set(METRICS), set(OPTIONAL_QUALITY) | {"so2", "chromium"})
        rows = {row["指标"]: row for row in quality_rows(req)}
        self.assertEqual(len(rows), 14)
        self.assertEqual(rows["勃氏粘度"]["生效界限"], "2.73 ≤ 值 ≤ 2.82")
        self.assertEqual(rows["勃氏粘度"]["计算口径"], "逐皮种校准后按投料量加权")
        self.assertEqual(rows["pH"]["本单状态"], "停用")
        self.assertEqual(rows["入选原料冻力极差"]["生效界限"], "—")
        self.assertEqual(rows["二氧化硫"]["本单状态"], "必检")
        self.assertEqual(rows["铬"]["本单状态"], "必检")
        inputs = {f.name for f in fields(BatchItem)} | set(vars(BatchItem))
        outputs = {f.name for f in fields(RecipeSolution)}
        for row in rows.values():
            self.assertIn(row["库存系数"], inputs)
            self.assertIn(row["结果字段"], outputs)
            for name in row["订单字段"].split(" / "):
                self.assertTrue(hasattr(req, name), name)

    def test_all_objectives_have_their_own_rule(self):
        req = apply_spec_defaults({"spec": "220BL", "target_weight_kg": 3251})
        expressions = {mode: objective_formula(mode, req) for mode in VALID_STRATEGIES}
        self.assertEqual(len(set(expressions.values())), len(VALID_STRATEGIES))
        self.assertEqual(expressions["compact_batch"], r"\min |S|")
        self.assertIn("3251", expressions["min_overweight"])
        self.assertIn("g(i)", expressions["min_sources"])
        self.assertIn(r"\Delta_X", expressions["uniform_weights"])
        req.disabled_quality = ["bloom"]
        self.assertIn("0D_B", objective_formula("balanced", req))

    def test_rendered_order(self):
        sample = Path(__file__).resolve().parent / "演示用半成品库存表.xlsx"
        script = f"""
from src.data_loader import apply_spec_defaults, load_inventory_pool, VALID_STRATEGIES
from src.model_view import render_model
from src.demo_examples import material_selection_order
order = material_selection_order().canonical_business_dict()
order.update(target_weight_kg=10000, preferred_strategies=list(VALID_STRATEGIES), use_calibration=True)
render_model(apply_spec_defaults(order), {{}}, load_inventory_pool({str(sample)!r}))
"""
        with patch("streamlit.testing.v1.local_script_runner.asyncio.new_event_loop",
                   side_effect=asyncio.BaseEventLoop):
            page = AppTest.from_string(script).run()
        self.assertFalse(page.exception, page.exception)
        self.assertEqual(len(page.tabs), 5)
        equations = "\n".join(element.value for element in page.latex)
        self.assertIn(r"10000\le T\le 10000", equations)
        self.assertIn(r"\le 100\ \mathrm{kg}", equations)
        self.assertIn(r"\min |S|", equations)
        self.assertIn(r"\min D_B", equations)
        self.assertIn("20000", equations)
        self.assertIn("500", equations)
        self.assertEqual(len(page.dataframe[0].value), 14)


if __name__ == "__main__":
    unittest.main(verbosity=2)
