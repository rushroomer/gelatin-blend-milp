"""Run the bundled Streamlit demo or its end-to-end acceptance check."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def edit_console(page, label, cells):
    grid = page.data_editor[0]
    index = grid.value.index[grid.value["属性"] == label][0]
    widgets = page._tree.get_widget_states()
    msg = next((w for w in widgets.widgets if w.id == grid.proto.id), None)
    if msg is None:
        msg = widgets.widgets.add(id=grid.proto.id)
    msg.string_value = json.dumps({"edited_rows":{str(index):cells}, "added_rows":[], "deleted_rows":[]})
    page._run(widgets)
    assert not page.exception, [e.message for e in page.exception]


def check_demo(inventory_path: Path) -> None:
    from io import BytesIO

    import openpyxl
    from streamlit.testing.v1 import AppTest

    with patch("streamlit.testing.v1.local_script_runner.asyncio.new_event_loop", side_effect=asyncio.BaseEventLoop):
        page = AppTest.from_file(str(ROOT / "app.py"), default_timeout=25).run()
        assert not page.exception and page.button(key="jump_step_2").proto.disabled
        page.button(key="quick_example").click().run()
        sample_recipe = page.session_state["last_report"].solutions[0]
        assert dict(sample_recipe.lot_weights_kg) == {"B-101": 600, "B-102": 600}
        assert page.session_state["wizard_step"] == 4
        print("PASS standalone built-in order, two lots of 600 kg", flush=True)
        page = AppTest.from_file(str(ROOT / "app.py"), default_timeout=25).run()
        page.file_uploader[0].set_value((
            inventory_path.name,
            inventory_path.read_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )).run()
        assert not page.exception and page.session_state["wizard_step"] == 2
        assert len(page.session_state["pool"]) == 38
        import time
        page.selectbox(key="order_spec_picker").set_value("220BL").run()
        started = time.monotonic()
        page.button(key="solve_order_now").click().run(timeout=60)
        elapsed = time.monotonic()-started
        solved = page.session_state["last_report"]
        assert not page.exception and page.session_state["wizard_step"] == 4
        assert elapsed < 60 and solved.is_strictly_feasible and 1 <= len(solved.solutions) <= 4
        assert all(len({i.source for i in s.items})==1 for s in solved.solutions)
        assert all(10000 <= s.total_kg <= 10025 and min(s.lot_weights_kg.values()) >= 1000 for s in solved.solutions)
        print(f"PASS 220BL 10-tonne order to results in {elapsed:.2f}s; {len(solved.solutions)} recipes",flush=True)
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
        page.button(key="jump_step_1").click().run()
        assert len(page.dataframe[0].value) == 38
        assert not next(item for item in page.expander if item.label == "核对库存明细").proto.expanded
        page.button(key="clear_inventory").click().run()
        assert page.session_state["wizard_step"] == 1 and not page.session_state["pool"]
        page.file_uploader[0].set_value((
            inventory_path.name,
            inventory_path.read_bytes(),
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )).run()
        assert not page.exception and page.session_state["wizard_step"] == 2
        assert page.session_state["wizard_step"] == 2
        from src.data_loader import SPEC_KNOWLEDGE_BASE
        for metric in ("bloom", "visc"):
            assert page.session_state["cfg_use_"+metric]
        assert not any(w.key == "option_category" for w in page.radio)
        edit_console(page, "订单重量", {"成品最低": 1000, "成品最高": 1025})
        page.number_input(key="number_max_weight_spread_kg").set_value(120).run()
        for spec in (*SPEC_KNOWLEDGE_BASE, "220BL"):
            page.selectbox(key="order_spec_picker").set_value(spec).run()
            for metric in ("bloom", "visc"):
                for suffix in ("min","target","max"):
                    field = metric+"_"+suffix
                    assert page.session_state["cfg_"+field] == SPEC_KNOWLEDGE_BASE[spec][field]
            assert page.session_state["cfg_target_weight_kg"] == 1000
            assert page.number_input(key="number_max_weight_spread_kg").value == 120
        edit_console(page,"冻力",{"目标":235.})
        edit_console(page,"粘度",{"目标":2.81})
        page.selectbox(key="order_spec_picker").set_value("240BL").run()
        page.button(key="review_conditions").click().run()
        args = json.loads(page.json[0].value)["arguments"]
        order = args["order"]
        for field in ("bloom_min","bloom_target","bloom_max","visc_min","visc_target","visc_max"):
            assert order[field] == SPEC_KNOWLEDGE_BASE["240BL"][field]
        assert set(order) == {"attributes","workshop","recipe_only","spec","target_weight_kg","weight_overflow_kg","use_history_preference",
                              "min_use_kg","max_weight_spread_kg","bloom_min","bloom_target","bloom_max","visc_min","visc_target","visc_max"}
        assert order["min_use_kg"] == 100
        assert order["spec"] == "240BL" and order["max_weight_spread_kg"] == 120
        print("PASS all spec switches refresh both metrics and preserve batch limits; wire values verified",flush=True)
        page.button(key="jump_step_2").click().run()
        edit_console(page,"粘度",{"成品最低":None,"成品最高":None,"目标":None})
        edit_console(page,"冻力",{"目标":None})
        page.button(key="review_conditions").click().run()
        order = json.loads(page.json[0].value)["arguments"]["order"]
        assert "bloom_target" not in order and not any(k.startswith("visc") for k in order)
        page.button(key="jump_step_2").click().run()
        page.button(key="clear_requirements").click().run()
        assert all(page.session_state["cfg_use_"+q] for q in ("bloom","visc"))
        assert page.number_input(key="number_max_weight_spread_kg").value is None
        edit_console(page, "订单重量", {"成品最低": 1000, "成品最高": 1025})
        page.button(key="solve_order_now").click().run()
        report = page.session_state["last_report"]
        assert not page.exception and page.session_state["wizard_step"] == 4 and report.is_strictly_feasible
        plan = report.solutions[0]
        assert min(plan.lot_weights_kg.values()) >= 100
        assert page.selectbox(key="paper_revision").value == ""
        charts = [json.loads(widget.proto.spec) for widget in page.get("plotly_chart")]
        assert any(any(t.get("name") == "入选半成品" for t in chart["data"]) for chart in charts)
        assert 1000 <= plan.total_kg <= 1050 and {q.metric_key for q in plan.qa_checks} == {"bloom","viscosity"}
        payload = json.loads(page.json[0].value)
        assert payload == report.to_agent_dict()
        assert not any("求解记录时间轴" in frame.proto.srcdoc for frame in page.get("iframe"))
        book = openpyxl.load_workbook(BytesIO(page.session_state["multi_plan_excel_bytes"]),read_only=True)
        try:
            sheet = str(list(book.active.values))
            assert "冻力" in sheet and "粘度" in sheet and "透光率" not in sheet and "水分" not in sheet
        finally:
            book.close()
        page.button(key="generate_balance").click().run()
        from src.inventory_balance import read_inventory
        exported = page.session_state["balance_export"][1]
        leftovers = read_inventory(exported,"余库.xlsx")
        assert sum(x.stock_kg for x in leftovers) == sum(x.stock_kg for x in page.session_state["pool"])-plan.total_kg
        print("PASS selected recipe balances reimport into the same inventory schema",flush=True)
        print("PASS default 1,000 kg recipe, Excel and JSON have only Bloom and viscosity",flush=True)
        page.button(key="edit_conditions").click().run()
        edit_console(page,"冻力",{"成品最低":None,"成品最高":None,"目标":None})
        edit_console(page,"粘度",{"成品最低":None,"成品最高":None,"目标":None})
        edit_console(page,"订单重量",{"成品最高":1000})
        for field, value in (("min_batches",2),("max_batches",2),("max_weight_spread_kg",0)):
            page.number_input(key="number_"+field).set_value(value).run()
        page.button(key="solve_order_now").click().run()
        report = page.session_state["last_report"]
        assert not page.exception and report.is_strictly_feasible
        assert sorted(report.solutions[0].lot_weights_kg.values()) == [500,500]
        assert not report.solutions[0].qa_checks
        assert not any("入选半成品" in widget.proto.spec for widget in page.get("plotly_chart"))
        print("PASS weight-only order, two lots at 500 kg each",flush=True)
        # Reuse one ordinary order across two inventory snapshots.
        user = AppTest.from_file(str(ROOT / "app.py"),default_timeout=35).run()
        csv_a = "批号,皮种,结余数量,分别数量,冻力,粘度,检验日期\nA,酸法牛皮,1000,1000,225,3,2022-04-01\nB,猪皮,1000,1000,210,2.5,2022-04-02\n".encode("utf-8-sig")
        def upload_stock(name, data):
            user.file_uploader(key="wiz_upload").set_value((name,data,"text/csv")).run()
            assert not user.exception
        upload_stock("甲库存.csv",csv_a)
        user.button(key="jump_step_1").click().run()
        upload_stock("误传.csv","备注\n没有库存列".encode("utf-8-sig"))
        assert len(user.session_state["pool"])==2 and user.session_state["inventory_file_name"]=="甲库存.csv"
        user.button(key="open_conditions").click().run()
        edit_console(user, "订单重量", {"成品最低": 2001, "成品最高": 2026})
        assert user.button(key="solve_order_now").proto.disabled
        user.button(key="review_conditions").click().run()
        assert user.button(key="start_solve").proto.disabled
        user.button(key="jump_step_2").click().run()
        assert not any(w.key == "wb_product_use" for w in user.radio)
        assert not any(w.key == "brief_confirmed" for w in user.checkbox)
        user.selectbox(key="order_spec_picker").set_value("客户自定").run()
        edit_console(user, "订单重量", {"成品最低": 1000, "成品最高": 1025})
        edit_console(user,"冻力",{"成品最低":220.})
        edit_console(user,"粘度",{"成品最低":2.8})
        user.text_area(key="patch_draft").set_value("只使用牛皮，返回2套方案").run()
        user.button(key="parse_requirements").click().run()
        user.button(key="solve_order_now").click().run()
        assert user.session_state["wizard_step"] == 4
        assert not user.exception and user.session_state["last_report"].is_strictly_feasible
        req = user.session_state["last_req"]
        assert req.allowed_sources == ["酸法牛皮"] and not req.product_brief
        user.button(key="jump_step_1").click().run()
        upload_stock("乙库存.csv",csv_a.replace(b"225",b"200"))
        assert user.session_state["wizard_step"] == 2 and user.session_state["cfg_target_weight_kg"]==1000
        assert user.button(key="solve_order_now").proto.disabled and not any("上次配方" in e.label for e in user.expander)
        edit_console(user,"冻力",{"成品最低":190.})
        assert not user.button(key="solve_order_now").proto.disabled
        user.button(key="delete_patch_0").click().run()
        assert len(user.session_state["cfg_patches"])==1
        print("PASS direct solve with optional one-sided limits, invalid upload recovery, inventory swap, order patches and stale results",flush=True)
        historical = ROOT / "演示交付" / "历史订单试算" / "历史订单2204116_工具调用.json"
        if historical.is_file():
            expected = json.loads(historical.read_text(encoding="utf-8"))
            expected["arguments"]["solve_budget_seconds"] = 60
            trial = AppTest.from_file(str(ROOT / "app.py"), default_timeout=95).run()
            trial.button(key="load_historical_order").click().run()
            assert trial.session_state["wizard_step"] == 2 and not trial.exception
            trial.button(key="review_conditions").click().run()
            assert json.loads(trial.json[0].value) == expected
            trial.button(key="start_solve").click().run()
            result = trial.session_state["last_report"]
            assert not trial.exception and result.is_strictly_feasible
            assert all(sol.total_kg == 10000 and min(sol.lot_weights_kg.values())>=500
                       and all(item.source in expected["arguments"]["order"]["allowed_sources"] for item in sol.items)
                       for sol in result.solutions)
            print("PASS historical order, inventory snapshot, UI tool call and strict recipes",flush=True)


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
