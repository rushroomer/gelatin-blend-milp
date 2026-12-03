from desktop.launch_demo import edit_console
"""Cross-check the real UI-generated tool call, JSON projection and warehouse sheet."""

import asyncio
import json
import os
import tempfile
import unittest
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

from src.agent_tools import (
    SELECT,
    execute_tool,
    make_solve_call,
    solve_call,
    tool_definitions,
)
from src.data_loader import apply_spec_defaults, compute_inventory_snapshot_hash
from src.excel_io import export_multi_plan_excel, write_inventory_excel
from tests_blend_pressure import scale_pool, stock


class Handoff(unittest.TestCase):
    def setUp(self):
        first = stock(0, 500, 233, 2.8974, "酸法牛皮")
        self.pool = [
            replace(first, storage_unit_id="A"),
            replace(first, storage_unit_id="B", source_row=3),
        ]
        self.snapshot = compute_inventory_snapshot_hash(self.pool)
        self.call = make_solve_call(
            {
                "target_weight_kg": 1000,
                "weight_overflow_kg": 0,
                "bloom_min": 232.77,
                "bloom_target": 232.97,
                "bloom_max": 233.17,
                "visc_min": 2.8954,
                "visc_target": 2.8974,
                "visc_max": 2.8994,
                "preferred_strategies": ["min_sources"],
            },
            self.snapshot,
            1,
        )

    def test_tool_and_location(self):
        report = solve_call(self.pool, self.call)
        self.assertTrue(report.is_strictly_feasible)
        data = report.to_agent_dict()
        selection = {
            "name": SELECT,
            "arguments": {
                "inventory_snapshot_hash": self.snapshot,
                "request_id": report.request_id,
                "solution_id": report.solutions[0].solution_id,
            },
        }
        selected = execute_tool(selection, self.pool, report=data)["solution"]
        self.assertEqual(selected, data["solutions"][0])
        self.assertFalse(selected["can_issue_order"])
        req = apply_spec_defaults(self.call["arguments"]["order"])
        wb = load_workbook(
            BytesIO(export_multi_plan_excel(req, self.pool, report)), read_only=True
        )
        rows = list(wb.active.values)
        wb.close()
        i = next(i for i, row in enumerate(rows) if row[:2] == ("批号", "库位"))
        self.assertEqual({row[1]: row[3] for row in rows[i + 1:i + 3]}, {"A": 500, "B": 500})
        self.assertNotIn("铬", str(rows))
        selection["arguments"]["solution_id"] = "wrong"
        self.assertEqual(
            execute_tool(selection, self.pool, report=data)["error"]["code"],
            "SELECTION_MISMATCH",
        )
        self.assertEqual(
            execute_tool(selection, self.pool[:1], report=data)["error"]["code"],
            "STALE_INVENTORY",
        )
        self.assertEqual(
            execute_tool(selection, self.pool, report={})["error"]["code"],
            "NO_STRICT_REPORT",
        )

    def test_recipe_scope_matches_fixed_capacity_and_download(self):
        from src.agent_tools import make_capacity_call
        from src.recipe_charts import batch_comparison_html

        # Missing raw readings have large placeholder values. They must not
        # change a recipe whose only quality target is moisture.
        pool = [replace(b, so2=None, chromium=None, so2_calc=999., chromium_calc=999.) for b in self.pool]
        snapshot = compute_inventory_snapshot_hash(pool)
        for params, expected in (({}, set()), ({"moisture_max": 15.}, {"moisture"}),
                                 ({"bloom_min": 232., "bloom_max": 234., "bloom_target": 233.}, {"bloom"})):
            call = make_solve_call(dict(params, target_weight_kg=1000), snapshot, 1)
            report = solve_call(pool, call)
            self.assertTrue(report.is_strictly_feasible)
            scoped = report.to_agent_dict()["solutions"][0]
            self.assertEqual({q["metric_key"] for q in scoped["qa_checks"]}, expected)
            self.assertFalse(scoped["can_issue_order"])
            self.assertNotIn("so2_calc", scoped["items"][0])
            self.assertNotIn("weighted_chromium", scoped)
            req = apply_spec_defaults(report.effective_request)
            if expected == {"bloom"}:
                self.assertNotIn("勃氏粘度", batch_comparison_html(req, report.solutions[0]))
            book = load_workbook(BytesIO(export_multi_plan_excel(req, pool, report)), read_only=True)
            cells = str(list(book.active.values))
            book.close()
            for word in ("二氧化硫", "铬", "质检", "签发", "勃氏粘度"):
                self.assertNotIn(word, cells)
            cap = execute_tool(make_capacity_call(params, snapshot, 2, 1, 500), pool)
            self.assertEqual(cap["multiple"]["feasible_kg"], 1000)
            for run in cap["multiple"]["recipes"]:
                self.assertEqual(set(run["predicted_quality"]), expected)
                self.assertNotIn("missing_safety_fields", run["items"][0])

    def test_history_default_is_scoped_and_soft(self):
        from src.history_habits import history_profile
        from src.agent_tools import make_capacity_call

        pool = [replace(self.pool[0], batch_id=f"LOT-{i}", source_row=i+2, stock_kg=5000,
                        orig_weight_kg=5000, bags=[5000]) for i in range(2)]
        snapshot = compute_inventory_snapshot_hash(pool)
        profile = history_profile("220BL", 10000)
        self.assertEqual((profile["n"], profile["batches"][1], profile["spread"][2]), (608, 9, 2279.75))
        for spec, kg, extra, mode in (
            ("220BL", 10000, {"max_batches": 2}, "customer_priority"),
            ("220BL", 5000, {"preferred_strategy": "feasible_only"}, "feasible_only"),
            ("220BL", 1001, {}, "customer_priority"),
            ("200胶囊", 10000, {}, "customer_priority"),
        ):
            report = execute_tool(make_solve_call(dict(spec=spec, target_weight_kg=kg, **extra), snapshot, 1), pool)
            self.assertTrue(report["is_strictly_feasible"])
            self.assertEqual(report["effective_request"]["preferred_strategy"], mode)
            sol = report["solutions"][0]
            self.assertEqual(sol["total_kg"], kg)
            self.assertFalse(sol["qa_checks"])
            if kg == 10000 and spec == "220BL":
                self.assertEqual(sol["ranking_objectives"]["history"], 7)
                self.assertEqual(sol["batch_count"], 2)
                self.assertEqual(report["history_reference"]["n"], 608)
            else:
                self.assertNotIn("history_reference", report)
        cap = execute_tool(make_capacity_call({"spec": "220BL"}, snapshot, max_runs=1, max_run_kg=10000), pool)
        self.assertEqual(cap["single"]["feasible_kg"], 10000)
        self.assertNotIn("history_reference", cap)

    def test_wire_validation(self):
        self.assertEqual({t["name"] for t in tool_definitions()}, {"blend_precheck_v1", "blend_select_v1", "blend_solve_v1", "blend_capacity_v1"})
        for bad in [
            {"unexpected": 1},
            {"target_weight_kg": True},
            {"target_weight_kg": None},
            {"min_batches": "2"},
            {"preferred_strategies": "compact_batch"},
        ]:
            call = make_solve_call({"target_weight_kg": 1000, **bad}, self.snapshot)
            self.assertEqual(
                execute_tool(call, self.pool)["error"]["code"], "INVALID_CALL"
            )

        for limit in (0, 11, True):
            call = make_solve_call({"target_weight_kg": 1000}, self.snapshot, limit)
            self.assertEqual(
                execute_tool(call, self.pool)["error"]["code"], "INVALID_CALL"
            )

    def test_large_pool_certificate(self):
        pool = scale_pool(250, 131)
        req = dict(
            self.call["arguments"]["order"],
            min_batches=2,
            max_batches=2,
            min_use_kg=200,
            max_weight_spread_kg=0,
            preferred_strategies=["min_sources"],
        )
        call = make_solve_call(req, compute_inventory_snapshot_hash(pool), 1)
        report = solve_call(pool, call)
        run = report.strategy_runs[0]
        self.assertEqual(run.optimality_proof, "STRICT_WITNESS_AT_GLOBAL_LOWER_BOUND")
        self.assertEqual((run.primal_bound, run.dual_bound, run.mip_gap_pct), (1, 1, 0))
        self.assertEqual(
            sorted(report.solutions[0].lot_weights_kg.values()), [500, 500]
        )
    def test_live_ui_replay(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.dict(os.environ, FACTORY_DEMO_OUTPUT_DIR=temp),
            patch(
                "streamlit.testing.v1.local_script_runner.asyncio.new_event_loop",
                side_effect=asyncio.BaseEventLoop,
            ),
        ):
            path = Path(temp) / "sample.xlsx"
            write_inventory_excel(str(path), self.pool)
            page = AppTest.from_file(
                str(Path(__file__).with_name("app.py")), default_timeout=30
            ).run()
            page.file_uploader[0].set_value(
                (
                    "sample.xlsx",
                    path.read_bytes(),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            ).run()
            page.button(key="jump_step_2").click().run()
            # Start from a quality interval alone before entering a fixed-weight order.
            self.assertTrue(all(page.session_state["cfg_use_"+q] for q in ("bloom", "visc")))
            page.radio(key="mode_picker").set_value("测算库存可配量").run()
            edit_console(page,"粘度",{"成品最低":None,"成品最高":None,"目标":None})
            page.number_input(key="capacity_max").set_value(600).run()
            page.button(key="review_conditions").click().run()
            self.assertEqual(page.session_state["wizard_step"], 3)
            page.button(key="capacity_solve").click().run()
            self.assertEqual(page.session_state["wizard_step"], 4)
            self.assertFalse(page.exception, [e.message for e in page.exception])
            cap_call, cap_report = page.session_state["capacity_result"]
            self.assertIsNone(cap_call["arguments"]["max_runs"])
            self.assertNotIn("target_weight_kg", cap_call["arguments"]["conditions"])
            self.assertFalse(any("求解记录时间轴" in w.proto.srcdoc for w in page.get("iframe")))
            self.assertEqual(cap_report["single"]["status"], "OPTIMAL")
            self.assertEqual(cap_report["single"]["feasible_kg"], 600)
            self.assertEqual(cap_report["multiple"]["feasible_kg"], 1000)
            self.assertEqual(execute_tool(cap_call,page.session_state["pool"])["multiple"]["feasible_kg"],1000)
            page.button(key="edit_conditions").click().run()
            self.assertEqual(page.number_input(key="capacity_max").value, 600)
            page.number_input(key="capacity_max").set_value(500).run()
            self.assertTrue(page.button(key="jump_step_4").proto.disabled)
            self.assertFalse(any(json.loads(w.value).get("tool")=="blend_capacity_v1" for w in page.json))
            page.radio(key="mode_picker").set_value("按订单重量配料").run()
            edit_console(page, "订单重量", {"成品最低": 1000, "成品最高": 1025})
            page.button(key="review_conditions").click().run()
            call = next(
                v
                for widget in page.json
                if (v := json.loads(widget.value)).get("name") == "blend_solve_v1"
            )
            page.button(key="start_solve").click().run()
            self.assertFalse(page.exception, [e.message for e in page.exception])
            rendered = next(
                v
                for widget in page.json
                if "pipeline_status" in (v := json.loads(widget.value))
            )
            self.assertEqual(rendered["pipeline_status"], "STRICT_FEASIBLE")
            self.assertFalse(any("求解记录时间轴" in w.proto.srcdoc for w in page.get("iframe")))
            self.assertEqual(rendered["strategy_runs"][0]["search_trace"]["events"][-1]["mix"],[{"SYN00000":1000}])
            replay = execute_tool(call, page.session_state["pool"])
            for k in (
                "schema_version",
                "effective_request",
                "request_id",
                "inventory_snapshot_hash",
                "pipeline_status",
            ):
                self.assertEqual(rendered[k], replay[k])
            self.assertEqual(
                rendered["solutions"][0]["lot_weights_kg"], {"SYN00000": 1000}
            )
            self.assertEqual(
                rendered["solutions"][0]["lot_weights_kg"],
                replay["solutions"][0]["lot_weights_kg"],
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
