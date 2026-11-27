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
        i = next(
            i
            for i, r in enumerate(rows)
            if r[6:8] == ("库位 / 库存单元", "实际投料 (kg)")
        )
        self.assertEqual(
            {r[6]: r[7] for r in rows[i + 1 : i + 3]}, {"A": 500, "B": 500}
        )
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

    def test_wire_validation(self):
        self.assertEqual({t["name"] for t in tool_definitions()}, {"blend_select_v1", "blend_solve_v1", "blend_capacity_v1"})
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
            self.assertEqual(page.session_state["enabled_options"], [])
            page.radio(key="mode_picker").set_value("测算库存可配量").run()
            page.button(key="add_bloom").click().run()
            page.number_input(key="capacity_max").set_value(600).run()
            page.button(key="review_conditions").click().run()
            self.assertEqual(page.session_state["wizard_step"], 3)
            page.button(key="capacity_solve").click().run()
            self.assertEqual(page.session_state["wizard_step"], 4)
            self.assertFalse(page.exception, [e.message for e in page.exception])
            cap_call, cap_report = page.session_state["capacity_result"]
            self.assertIsNone(cap_call["arguments"]["max_runs"])
            self.assertNotIn("target_weight_kg", cap_call["arguments"]["conditions"])
            self.assertTrue(any("求解记录时间轴" in w.proto.srcdoc for w in page.get("iframe")))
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
            page.number_input(key="number_target_weight_kg").set_value(1000).run()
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
            self.assertTrue(any("求解记录时间轴" in w.proto.srcdoc for w in page.get("iframe")))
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
