"""Run the bundled Streamlit demo or its end-to-end acceptance check."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def check_demo(inventory_path: Path) -> None:
    from io import BytesIO

    import openpyxl
    from streamlit.testing.v1 import AppTest

    with patch("streamlit.testing.v1.local_script_runner.asyncio.new_event_loop", side_effect=asyncio.BaseEventLoop):
        page = AppTest.from_file(str(ROOT / "app.py"), default_timeout=25).run()
        assert not page.exception and page.button(key="jump_step_2").proto.disabled
        page.file_uploader[0].set_value((
            inventory_path.name,
            inventory_path.read_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )).run()
        assert not page.exception and page.session_state["wizard_step"] == 1
        assert len(page.session_state["pool"]) == 38
        from dataclasses import replace
        from src.demo_examples import DEMO_BATCH, demo_order
        from src.capacity import capacity_conditions
        from src.agent_tools import make_capacity_call, execute_tool
        from src.data_loader import compute_inventory_snapshot_hash
        sample = next(b for b in page.session_state["pool"] if b.batch_id==DEMO_BATCH)
        three = [replace(sample,batch_id=f"CHECK-{i}",bags=[100],stock_kg=100,orig_weight_kg=100) for i in range(3)]
        conditions = capacity_conditions(demo_order(100,0))
        conditions.update(locked_batches=[], min_use_kg=1)
        call=make_capacity_call(conditions,compute_inventory_snapshot_hash(three),max_run_kg=100)
        multiple=execute_tool(call,three)["multiple"]
        assert multiple["status"]=="OPTIMAL" and multiple["feasible_kg"]==300 and len(multiple["recipes"])==3
        print("PASS unlimited capacity from packaged solver",flush=True)
        assert len(page.dataframe[0].value) == 38
        assert not next(item for item in page.expander if item.label == "核对库存明细").proto.expanded
        page.file_uploader[0].set_value(None).run()
        assert page.session_state["wizard_step"] == 1 and not page.session_state["pool"]
        page.file_uploader[0].set_value((
            inventory_path.name,
            inventory_path.read_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )).run()
        assert not page.exception and page.session_state["wizard_step"] == 1
        page.button(key="open_conditions").click().run()
        assert page.session_state["wizard_step"] == 2
        assert page.session_state["enabled_options"] == []
        page.button(key="weight_preset_10").click().run()
        assert page.checkbox(key="history_switch").value
        page.button(key="review_conditions").click().run()
        order_call = next(json.loads(w.value) for w in page.json if "blend_solve_v1" in w.value)
        assert order_call["arguments"]["order"]["preferred_strategy"] == "customer_priority" and order_call["arguments"]["order"]["use_history_preference"]
        page.button(key="jump_step_2").click().run()
        page.checkbox(key="history_switch").uncheck().run()
        page.button(key="review_conditions").click().run()
        order_call = next(json.loads(w.value) for w in page.json if "blend_solve_v1" in w.value)
        assert order_call["arguments"]["order"]["preferred_strategy"] == "customer_priority" and not order_call["arguments"]["order"]["use_history_preference"]
        page.button(key="jump_step_2").click().run()
        page.button(key="clear_requirements").click().run()
        print("PASS matched historical default, opt-out and explicit order JSON", flush=True)
        for category, count in (("质量指标", 10), ("批次与作业", 12)):
            page.radio(key="option_category").set_value(category).run()
            options = [button for button in page.button if str(button.key).startswith("add_")]
            assert len(options) == count and all(button.label.startswith("＋") for button in options)
            assert len(page.caption) >= count
        assert not page.button(key="review_conditions").proto.disabled
        page.button(key="review_conditions").click().run()
        assert page.session_state["wizard_step"] == 3 and not page.exception
        assert page.number_input(key="number_target_weight_kg").value is None
        page.button(key="weight_preset_1").click().run()
        assert page.session_state["cfg_target_weight_kg"] == 1000
        page.button(key="jump_step_2").click().run()
        page.button(key="solve_order_now").click().run()
        assert page.session_state["wizard_step"] == 4 and not page.exception
        blank_req = page.session_state["last_req"]
        assert not page.session_state["last_report"].solutions[0].qa_checks
        assert not any('class="bc-grid"' in widget.proto.body for widget in page.get("html"))
        assert "本单指标" not in [tab.label for tab in page.tabs]
        blank_json = page.session_state["last_report"].to_agent_dict()["solutions"][0]
        assert not blank_json["qa_checks"] and not blank_json["can_issue_order"]
        assert not ({"weighted_so2", "weighted_chromium", "effective_bloom", "issuance_block_reasons"} & blank_json.keys())
        assert not blank_req.preferred_strategies and blank_req.preferred_strategy == "customer_priority"
        assert len(blank_req.disabled_quality) == 12 and page.session_state["last_report"].is_strictly_feasible
        print("PASS empty initial requirements and weight-only feasibility", flush=True)
        page.button(key="edit_conditions").click().run()
        for field in ("weight_overflow_kg", "bloom", "visc"):
            page.button(key="add_" + field).click().run()
        page.number_input(key="number_target_weight_kg").set_value(10001).run()
        assert page.slider(key="slider_target_weight_kg").value == 10001
        page.slider(key="slider_weight_overflow_kg").set_value(65).run()
        assert page.number_input(key="number_weight_overflow_kg").value == 65
        page.slider(key="range_bloom").set_value((232.0, 239.0)).run()
        assert page.number_input(key="center_bloom").value == 235.5
        page.number_input(key="error_bloom").set_value(4.0).run()
        assert tuple(page.slider(key="range_bloom").value) == (231.5,239.5)
        page.radio(key="option_category").set_value("质量指标").run()
        page.button(key="add_color").click().run()
        page.button(key="remove_color").click().run()
        page.radio(key="option_category").set_value("优化策略").run()
        strategies = ["min_pieces", "min_partial_batches", "min_overweight"]
        for key in strategies:
            page.button(key="add_"+key).click().run()
        page.button(key="review_conditions").click().run()
        assert page.session_state["wizard_step"] == 3 and page.button(key="jump_step_4").proto.disabled
        page.button(key="start_solve").click().run()
        assert page.session_state["wizard_step"] == 4
        assert not page.exception, [item.message for item in page.exception]
        request = page.session_state["last_req"]
        assert (request.target_weight_kg, request.weight_overflow_kg, request.bloom_target) == (10001, 65, 235.5)
        assert request.preferred_strategies == strategies and "color" in request.disabled_quality
        report = page.session_state["last_report"]
        assert report.is_strictly_feasible, report.reason_code
        assert {mode for solution in report.solutions for mode in solution.matched_strategies} == set(strategies)
        payload = json.loads(page.json[0].value)
        assert payload == report.to_agent_dict()
        replay = next(view.proto.srcdoc for view in page.get("iframe") if "求解记录时间轴" in view.proto.srcdoc)
        assert "__REPLAY_DATA__" not in replay
        assert any(run.get("search_trace") for run in payload["strategy_runs"])
        assert [run["strategy_code"] for run in payload["strategy_runs"]] == strategies
        assert any(button.proto.label == "下载结果 JSON" for button in page.get("download_button"))
        book = openpyxl.load_workbook(BytesIO(page.session_state["multi_plan_excel_bytes"]), read_only=True)
        try:
            assert len(book.sheetnames) == len(report.solutions) <= 10
        finally:
            book.close()
        print(f"PASS {len(report.solutions)} HiGHS plans generated from {len(page.session_state['pool'])} uploaded batches", flush=True)
        page.selectbox(key="plan_picker").set_value(report.solutions[-1].solution_id).run()
        assert page.session_state["selected_sol_id"] == report.solutions[-1].solution_id
        for code, count in (("unique", 1), ("multiple", 2), ("infeasible", 0), ("split", 2)):
            page.button(key="edit_conditions").click().run()
            page.button(key=f"demo_{code}").click().run()
            page.button(key="review_conditions").click().run()
            page.button(key="start_solve").click().run()
            assert not page.exception, [item.message for item in page.exception]
            report = page.session_state["last_report"]
            assert sum(solution.is_feasible_strict for solution in report.solutions) == count
            if code == "split":
                assert all(s.split_bag_count == 1 for s in report.solutions)
            if code == "unique":
                assert report.search_completeness == "PROVEN_UNIQUE"
            if code == "infeasible":
                assert report.pipeline_status.startswith("INFEASIBLE_")
            assert json.loads(page.json[0].value)["pipeline_status"] == report.pipeline_status
            if code == "infeasible":
                option = next(i for i, sg in enumerate(report.relax_suggestions, 1)
                              if sg.patch_params == {"weight_overflow_kg": 8} and sg.verified_strictly_feasible)
                page.button(key=f"relax_{option}").click().run()
                assert page.session_state["wizard_step"] == 3
                page.button(key="start_solve").click().run()
                adjusted = page.session_state["last_report"]
                assert adjusted.is_strictly_feasible and adjusted.solutions[0].total_kg == 777
                assert report.effective_request["weight_overflow_kg"] == 0
                print("PASS verified fallback: 769 kg + 8 kg = 777 kg", flush=True)
            print(f"PASS {code}: {count} strict HiGHS solutions", flush=True)
        page.button(key="edit_conditions").click().run()
        page.button(key="clear_requirements").click().run()
        assert not page.session_state["enabled_options"] and not page.button(key="review_conditions").proto.disabled
        assert len(page.session_state["pool"]) == 38

        page.radio(key="option_category").set_value("投料与主指标").run()
        page.button(key="weight_preset_1").click().run()
        page.radio(key="option_category").set_value("批次与作业").run()
        for field, value in (("min_batches", 2), ("max_batches", 2),
                             ("max_weight_spread_kg", 0), ("demo_share_max", 0.0)):
            page.button(key="add_"+field).click().run()
            page.number_input(key="number_"+field).set_value(value).run()
        page.radio(key="option_category").set_value("优化策略").run()
        page.button(key="add_uniform_weights").click().run()
        page.button(key="review_conditions").click().run()
        assert not page.exception
        page.button(key="start_solve").click().run()
        report = page.session_state["last_report"]
        assert not page.exception and report.is_strictly_feasible
        for plan in report.solutions:
            assert sorted(d.used_kg for d in plan.items) == [500,500]
            assert all(not d.is_reconstructed_demo for d in plan.items)
        print("PASS selected constraints: 1000 kg, 2 x 500 kg, 0 demo material", flush=True)


if __name__ == "__main__":
    with (ROOT / "demo.log").open("w", encoding="utf-8", buffering=1) as log:
        sys.stdout = sys.stderr = log
        if sys.argv[1] == "--check":
            import os

            os.environ["FACTORY_DEMO_OUTPUT_DIR"] = str(ROOT)
            check_demo(Path(sys.argv[2]))
        else:
            from streamlit.web.cli import main

            port = sys.argv[1]
            sys.argv = [
                "streamlit", "run", str(ROOT / "app.py"),
                "--server.address", "127.0.0.1", "--server.port", port,
                "--server.headless", "true", "--server.fileWatcherType", "none",
                "--browser.gatherUsageStats", "false",
            ]
            main()
