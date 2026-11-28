"""Check that report projections preserve the solver's precision and stock-unit identity."""
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import unittest

from openpyxl import load_workbook

from src.data_loader import load_inventory_pool
from src.demo_examples import demo_order
from src.excel_io import export_multi_plan_excel, export_result_excel
from src.milp_engine import run_optimization_pipeline
from src.recipe_charts import batch_comparison_html, quality_map
from src.production_form import export_simulated_production_form


class RecipeViews(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name("演示用半成品库存表.xlsx")
        batch = next(b for b in load_inventory_pool(path) if b.batch_id == "26086130A1")
        cls.pool = [replace(batch, storage_unit_id=place, bags=[kg], bags_raw=str(kg),
                            stock_kg=kg, orig_weight_kg=kg, viscosity=2.80045, source_row=row)
                    for row, (place, kg) in enumerate([("A", 768), ("B", 777)], 2)]
        cls.req = demo_order(777, 0)
        cls.report = run_optimization_pipeline(cls.pool, cls.req, max_solutions=2)
        cls.sol = cls.report.solutions[0]

    def test_window_and_measurements(self):
        req, sol = self.req, self.sol
        figure = quality_map(self.pool, req, sol, focus=True)
        traces = {trace.name: trace for trace in figure.data}
        self.assertIn("A", traces["其他库存"].text[0])
        self.assertIn("B", traces["入选半成品"].text[0])
        self.assertAlmostEqual(traces["配方预测"].y[0], 2.80045)
        actual = figure.layout.shapes[0]
        self.assertEqual((actual.x0, actual.x1, actual.y0, actual.y1),
                         (req.bloom_min, req.bloom_max, req.visc_min, req.visc_max))
        self.assertIsNone(quality_map(self.pool, req, sol, focus=False).layout.xaxis.range)
        one_axis = quality_map(self.pool, replace(req, disabled_quality=["visc"]), sol, focus=True)
        self.assertIsNone(one_axis.layout.yaxis.range)
        self.assertFalse(any(trace.name == "订单目标" for trace in one_axis.data))
        no_window = quality_map(self.pool, replace(req, disabled_quality=["bloom", "visc"]), sol, focus=True)
        self.assertFalse(no_window.layout.shapes)

    def test_batch_comparison_shows_individual_deviations_and_weighted_mix(self):
        item = self.sol.items[0]
        first = replace(item, used_kg=250, bloom=200, viscosity=2.7, storage_unit_id="A")
        second = replace(item, used_kg=750, bloom=240, viscosity=2.9, storage_unit_id="B")
        sol = replace(self.sol, items=[first, second], total_kg=1000)
        req = replace(self.req, bloom_min=229.99, bloom_target=230, bloom_max=230.01,
                      visc_min=2.849, visc_target=2.85, visc_max=2.851)
        page = batch_comparison_html(req, sol)
        chart = quality_map(self.pool, req, sol, selected_only=True)
        by_name = {t.name:t for t in chart.data}
        self.assertNotIn("其他库存", by_name)
        selected = by_name["入选半成品"]
        self.assertEqual(dict(zip(selected.x, selected.marker.size)), {200:250, 240:750})
        self.assertLess(chart.layout.xaxis.range[0], 200)
        self.assertGreater(chart.layout.xaxis.range[1], 240)
        self.assertLess(chart.layout.yaxis.range[0], 2.7)
        self.assertGreater(chart.layout.yaxis.range[1], 2.9)
        self.assertAlmostEqual(by_name["配方预测"].x[0], 230)
        self.assertAlmostEqual(by_name["配方预测"].y[0], 2.85)
        def links(chart):
            return {(s.x0, s.y0, s.x1, s.y1) for s in chart.layout.shapes if s.type == "line" and s.layer == "below"}
        self.assertEqual(links(chart), {(200, 2.7, 230, 2.85), (240, 2.9, 230, 2.85)})
        partial = replace(req, omitted_quality_bounds=["visc_target"])
        self.assertEqual(links(quality_map(self.pool, partial, sol, selected_only=True)),
                         {(200, 2.7, 230, 2.7), (240, 2.9, 230, 2.9)})
        ranges = replace(req, omitted_quality_bounds=["visc_target", "bloom_target"])
        self.assertFalse(links(quality_map(self.pool, ranges, sol, selected_only=True)))
        overlap = replace(sol, items=[first, replace(second, bloom=200, viscosity=2.7)])
        bubble = quality_map(self.pool, req, overlap, selected_only=True).data[0]
        self.assertEqual(list(bubble.marker.size), [1000])
        self.assertTrue(all(s in bubble.customdata[0] for s in ("A", "B", "250 kg", "750 kg")))
        for text in ("250 kg · 25.0% · A", "750 kg · 75.0% · B", "低 30", "高 10",
                     "低 0.15", "高 0.05", "229.99–230.01", "<b>230</b>", "<b>2.85</b>"):
            self.assertIn(text, page)
        self.assertEqual(page.count("与目标相同"), 2)
        no_targets = batch_comparison_html(replace(req, disabled_quality=["bloom", "visc"]), sol)
        self.assertNotIn('class="bc-target"', no_targets)
        self.assertEqual(no_targets.count("本单未设置目标"), 2)

    def test_simulated_production_form_tracks_selection_and_preserves_footer(self):
        item = self.sol.items[0]
        for count in (1, 6, 8, 20):
            items = [replace(item, batch_id=f"=LOT-{n}", used_kg=100, qty_display="100/777",
                             pieces_count=1, split_taken_kg=100, order_remark="100（777）") for n in range(count)]
            sol = replace(self.sol, items=items, total_kg=100*count)
            req = replace(self.req, target_weight_kg=sol.total_kg, disabled_quality=["visc"],
                          effective_field_sources={"pack_spec":"USER_EXPLICIT"})
            ws = load_workbook(BytesIO(export_simulated_production_form(req,sol))).active
            end = 22 + max(0, count-6)
            self.assertEqual(ws["D3"].value, "NO:RSOP-MD-014A2")
            self.assertEqual(ws["D6"].value, f"{4*count}袋；共{100*count}Kg")
            self.assertTrue(all(ws[a].value is None for a in ("D5","F5","B7","E7","E10")))
            for n in range(count):
                self.assertEqual(ws.cell(10+n,1).data_type,"s")
                self.assertEqual(tuple(ws.cell(10+n,c).value for c in (1,2,3,6)),(f"=LOT-{n}","100/777",1,"100（777）"))
            self.assertEqual(ws.cell(end-5,2).value, 100*count)
            self.assertEqual(ws.cell(end-4,1).value, "操作要点")
            self.assertIn(f"B{end-4}:F{end-4}", {str(m) for m in ws.merged_cells.ranges})
            self.assertEqual(ws.cell(end,5).value,"磨粉确认/日期：")
            self.assertIn("模拟单",ws.cell(end-1,2).value)
        with self.assertRaises(ValueError):
            export_simulated_production_form(self.req,replace(self.sol,is_feasible_strict=False))

    def test_excel_projections(self):
        audit = load_workbook(BytesIO(export_result_excel(self.req, self.pool, self.report)))
        ledger = audit["4_库存预扣与溯源"]
        self.assertEqual([(ledger.cell(i, 11).value, ledger.cell(i, 5).value, ledger.cell(i, 7).value)
                          for i in (2, 3)], [("A", 0, 768), ("B", 777, 0)])
        audit.close()
        summary = load_workbook(BytesIO(export_multi_plan_excel(self.req, self.pool, self.report)))
        rows = list(summary.active.values)
        ingredient = next(row for row in rows if row[1] == self.pool[0].batch_id)
        self.assertEqual(ingredient[6], 2.80045)
        self.assertTrue(any(row[0] == self.sol.solution_id and row[1:4] == (1, 1, 0) for row in rows))
        self.assertTrue(any(row[0] == "当前候选中的排序依据" and row[1] == self.report.ranking_policy for row in rows))
        summary.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
