"""Regression checks for objective scores, portfolio coverage and the shared solve clock."""
from dataclasses import replace
from pathlib import Path
import math
import time
from unittest.mock import patch

from src.data_loader import load_inventory_pool
from src.demo_examples import DEMO_BATCH, demo_order, material_selection_order
from src import milp_engine as eng


def stock(base, code, weight, bloom):
    return replace(base, batch_id=code, storage_unit_id=code, stock_kg=weight, orig_weight_kg=weight,
                   bags=[weight], bags_raw=str(weight), bloom=bloom, age_days=30)


def test_named_count_objectives(base):
    # A full 200 kg lot misses the quality centre but still satisfies the range.
    # Selecting two centric lots or splitting a centric lot must never win on count alone.
    request = replace(demo_order(200, 0), bloom_min=190.0, bloom_target=240.0, bloom_max=250.0,
                      max_batches=3, locked_batches=[], min_use_kg=1)
    whole = stock(base, "A", 200, 200)
    data = [whole, stock(base, "B", 100, 240), stock(base, "C", 100, 240)]
    for mode, pool, req, optimum in (
        ("compact_batch", data, request, 1),
        ("min_split", [whole, stock(base, "D", 245, 240)], replace(request, max_split_bags=1), 0),
    ):
        report = eng.run_optimization_pipeline(pool, replace(req, preferred_strategies=[mode]), max_solutions=1)
        assert report.is_strictly_feasible
        [s] = report.solutions
        assert [i.batch_id for i in s.items] == ["A"]
        assert s.solve_status == "OPTIMAL_EXACT" and s.primal_bound == s.ranking_objectives[mode] == optimum


def test_portfolio(base):
    # Six admissible single lots; each one fits. The budgeted search must preserve
    # the independently obtained representatives while ranking by the declared priorities.
    req = replace(demo_order(100, 0), locked_batches=[], bloom_min=200, bloom_target=223, bloom_max=250,
                  preferred_strategies=["min_bloom_error", "compact_batch"], min_use_kg=1)
    pool = [stock(base, chr(65+i), 100, 220+i) for i in range(6)]
    result = eng.run_optimization_pipeline(pool, req, max_solutions=3)
    assert result.candidate_count == 6 and len(result.solutions) == 3
    ids = {s.solution_id for s in result.solutions}
    assert all(run.solution_id in ids for run in result.strategy_runs)
    scores = [s.ranking_objectives for s in result.solutions]
    for s, score in zip(result.solutions, scores):
        assert score["min_bloom_error"] == abs(s.items[0].bloom - 223)/2
        assert score["compact_batch"] == 1
    assert [v["min_bloom_error"] for v in scores] == sorted(v["min_bloom_error"] for v in scores)
    assert scores[0]["min_bloom_error"] == 0 and result.ranking_policy
    assert result.search_completeness != "PROVEN_UNIQUE"
    by_sig = {s.bag_signature: s.solution_id for s in result.solutions}
    all_six = eng.run_optimization_pipeline(pool, req, max_solutions=8)
    assert all(s.solution_id == by_sig[s.bag_signature] for s in all_six.solutions if s.bag_signature in by_sig)
    reranked = eng._rank_candidates(list(reversed(all_six.solutions)), req.preferred_strategies, pool, req, 8)
    assert [s.solution_id for s in reranked] == [s.solution_id for s in all_six.solutions]


def test_score_agreement(base):
    # Use raw inventory coefficients, including calibration and nonzero overflow.
    # Every ranking value must agree with that objective's native MILP primal.
    req = replace(demo_order(13, 2), locked_batches=[], min_use_kg=1, min_split_kg=2,
                  max_batches=3, max_split_bags=1, bloom_min=180., bloom_target=221.8,
                  bloom_max=270., visc_min=2., visc_max=4., use_calibration=True)
    pool = [stock(base, "A", 8, 222.431), stock(base, "B", 9, 228.077), stock(base, "C", 12, 231.005)]
    for mode in eng.STRATEGY_PROFILES.keys() - {"balanced_alt", "customer_priority", "historical_recipe"}:
        report = eng.run_optimization_pipeline(pool, replace(req, preferred_strategies=[mode]), max_solutions=1)
        [s] = report.solutions
        assert math.isclose(s.primal_bound, s.ranking_objectives[mode], abs_tol=1e-6), (mode, s.primal_bound, s.ranking_objectives)


def test_budget(pool):
    req = material_selection_order()
    with patch.object(eng._HighsBuilder, "_run_highs", side_effect=AssertionError("started after deadline")):
        report = eng.run_optimization_pipeline(pool, req, max_solutions=10, solve_budget_seconds=0)
        assert report.pipeline_status == "TIMEOUT_UNKNOWN" and not report.relax_suggestions
        assert report.solve_budget_seconds == 0 and all(s.solve_status == "SKIPPED_TIME_BUDGET" for s in report.strategy_runs)
    start = time.monotonic()
    short = eng.run_optimization_pipeline(pool, req, max_solutions=10, solve_budget_seconds=0.25)
    elapsed = time.monotonic() - start
    assert short.pipeline_status in {"TIMEOUT_UNKNOWN", "STRICT_FEASIBLE"}
    assert short.solve_budget_seconds == 0.25 and elapsed < 1.25
    assert abs(short.total_elapsed_ms/1000 - elapsed) < .2
    # Keep the strict-infeasibility proof if the shared budget expires before diagnosis.
    clock = [200.0]
    def fake_strict(*args, time_limit, **kwargs):
        assert time_limit <= .25
        clock[0] += .25
        return "INFEASIBLE_PROVEN", None, [], None
    with patch.object(eng.time, "monotonic", side_effect=lambda: clock[0]), \
         patch.object(eng, "solve_strict_single", side_effect=fake_strict), \
         patch.object(eng._HighsBuilder, "_run_highs", side_effect=AssertionError("renewed diagnostic clock")):
        incomplete = eng.run_optimization_pipeline(pool, req, solve_budget_seconds=.25)
        assert incomplete.pipeline_status == "INFEASIBLE_DIAGNOSIS_INCOMPLETE" and not incomplete.relax_suggestions
    print(f"0.25 s budget: {elapsed:.3f} s, {short.pipeline_status}")


if __name__ == "__main__":
    inventory = load_inventory_pool(Path(__file__).with_name("演示用半成品库存表.xlsx"))
    sample = next(b for b in inventory if b.batch_id == DEMO_BATCH)
    test_named_count_objectives(sample)
    test_portfolio(sample)
    test_score_agreement(sample)
    test_budget(inventory)
    print("PASS search review")
