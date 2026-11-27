"""The same self-contained solver replay is used in the app and the offline demo."""

import json
from pathlib import Path

from .data_loader import STRATEGY_LABELS


def _scope(req):
    enabled = set(req.get("disabled_quality", []))
    parts = []
    if "bloom" not in enabled:
        parts.append(f"冻力 {req['bloom_min']:g}–{req['bloom_max']:g} g")
    if "visc" not in enabled:
        parts.append(f"粘度 {req['visc_min']:g}–{req['visc_max']:g} mPa·s")
    parts.append(f"每套 {req['min_batches']}–{req['max_batches']} 批")
    if req.get("max_weight_spread_kg") is not None:
        parts.append(f"批间投料差 ≤ {req['max_weight_spread_kg']} kg")
    return "　·　".join(parts)


def replay_scenes(report):
    if report.get("tool") == "blend_capacity_v1":
        if report.get("status") != "COMPLETED":
            return []
        scope = _scope(report["conditions"])
        scenarios = [("single", "单配方最大产量")]
        if report["max_runs"] is None:
            scenarios.append(("multiple", "不限套数合计产量"))
        elif report["max_runs"] > 1:
            scenarios.append(("multiple", f"最多 {report['max_runs']} 套合计产量"))
        return [
            {
                "label": label,
                "scope": scope
                + (
                    f"　·　每套最多 {report['max_run_kg']:,} kg"
                    if report.get("max_run_kg")
                    else ""
                ),
                "unlimited": key == "multiple" and report["max_runs"] is None,
                "mode": "capacity",
                "trace": report[key]["search_trace"],
            }
            for key, label in scenarios
            if report[key].get("search_trace")
        ]
    req = report["effective_request"]
    return [
        {
            "label": STRATEGY_LABELS.get(r["strategy_code"], r["strategy_code"]),
            "scope": f"定量订单 {req['target_weight_kg']:,} kg　·　" + _scope(req),
            "mode": r["strategy_code"],
            "trace": r["search_trace"],
        }
        for r in report.get("strategy_runs", [])
        if r.get("search_trace")
    ]


def replay_html(scenes):
    payload = json.dumps(
        scenes, ensure_ascii=False, allow_nan=False, separators=(",", ":")
    ).replace("<", "\\u003c")
    return (
        Path(__file__)
        .with_name("solver_replay.html")
        .read_text(encoding="utf8")
        .replace("__REPLAY_DATA__", payload)
    )


def run_with_live_progress(calculate, *args):
    """Stream observations on the UI thread while the worker owns its HiGHS instance."""
    from concurrent.futures import ThreadPoolExecutor
    from queue import Empty, SimpleQueue

    import streamlit as st

    from .search_trace import live_observer

    updates = SimpleQueue()

    def solve():
        token = live_observer.set(updates.put)
        try:
            return calculate(*args)
        finally:
            live_observer.reset(token)

    panel = st.empty()
    panel.info("正在核对库存和订单条件…")
    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(solve)
            while not future.done():
                try:
                    update = updates.get(timeout=0.2)
                except Empty:
                    continue
                while not updates.empty():
                    update = updates.get_nowait()
                label, direction, unit, kind, best, bound, nodes = update
                stage = {
                    "start": "准备搜索",
                    "model": "模型已建立",
                    "candidate": "找到候选",
                    "bound": "收紧界限",
                    "finish": "完成本轮复核",
                }[kind]
                fields = [label, stage]
                if best is not None:
                    fields.append(
                        f"当前可行值 {best:,.4f}".rstrip("0").rstrip(".") + " " + unit
                    )
                if bound is not None:
                    fields.append(
                        ("上界 " if direction == "max" else "下界 ")
                        + f"{bound:,.4f}".rstrip("0").rstrip(".")
                        + " "
                        + unit
                    )
                if nodes is not None:
                    fields.append(f"已处理 {nodes:,} 个搜索节点")
                panel.info("　·　".join(fields))
            return future.result()
    finally:
        panel.empty()


def render_replay(report):
    import streamlit as st

    scenes = replay_scenes(report)
    if scenes:
        page = replay_html(scenes)
        st.iframe(
            page,
            height="content",
            alt="HiGHS 求解回放，逐步查看候选、理论界限与配方用量",
        )
        st.download_button(
            "保存本次交互回放",
            page,
            "求解过程回放.html",
            "text/html",
            on_click="ignore",
            key="replay_download_" + str(report.get("tool", "order")),
        )
