"""Compare joint MILP capacity with exhaustive sequential stock allocations."""

import itertools
import random
import unittest
from dataclasses import replace
from functools import lru_cache

from src.agent_tools import execute_tool, make_capacity_call
from src.data_loader import compute_inventory_snapshot_hash
from tests_blend_pressure import stock


def pool_of(weights, strengths):
    return [
        stock(i, w, b, 2.8, "酸法牛皮")
        for i, (w, b) in enumerate(zip(weights, strengths))
    ]


def conditions(**changes):
    return dict(
        {
            "bloom_min": 230,
            "bloom_max": 230,
            "bloom_target": 230,
            "min_use_kg": 1,
            "max_batches": 5,
            "max_split_bags": 0,
            "min_split_kg": 1,
        },
        **changes,
    )


def run(pool, settings, count=2, minimum=1, maximum=None, budget=10):
    call = make_capacity_call(
        settings, compute_inventory_snapshot_hash(pool), count, minimum, maximum, budget
    )
    return execute_tool(call, pool)


def exhaustive(pool, c, count, minimum, maximum):
    @lru_cache(None)
    def best(state, runs):
        if not runs:
            return 0
        choices = [
            [0, *range(c["min_split_kg"], w - c["min_split_kg"] + 1), w] if w else [0]
            for w in state
        ]
        maximum_total = 0
        for take in itertools.product(*choices):
            total = sum(take)
            if not minimum <= total <= maximum:
                continue
            used = [w for w in take if w]
            if (
                not c["min_batches"] <= len(used) <= c["max_batches"]
                or max(used) - min(used) > c["max_weight_spread_kg"]
            ):
                continue
            if sum(0 < w < s for w, s in zip(take, state)) > c["max_split_bags"]:
                continue
            if any(
                0 < w < c["min_use_kg"] and not (c["allow_tail_full_clear"] and w == s)
                for w, s in zip(take, state)
            ):
                continue
            bloom = sum(w * b.bloom for w, b in zip(take, pool))
            if c["bloom_min"] * total <= bloom <= c["bloom_max"] * total:
                remain = tuple(s - w for s, w in zip(state, take))
                maximum_total = max(maximum_total, total + best(remain, runs - 1))
        return maximum_total

    return best(tuple(b.stock_kg for b in pool), count)


class Capacity(unittest.TestCase):
    def check(self, r, one, many):
        self.assertEqual(r.get("status"), "COMPLETED", r)
        for k, expected in (("single", one), ("multiple", many)):
            s = r[k]
            self.assertEqual(
                (s["status"], s["feasible_kg"], s["upper_bound_kg"]),
                ("OPTIMAL", expected, expected),
                s,
            )
            self.assertEqual(sum(x["total_kg"] for x in s["recipes"]), expected)
        self.assertFalse(r["can_issue_order"])

    def test_unlimited_matches_exhaustive(self):
        rng = random.Random(792)
        for i in range(12):
            p = pool_of(
                [rng.randint(2, 4) for _ in range(3)],
                [rng.choice([229, 230, 231]) for _ in range(3)],
            )
            c = conditions(
                min_batches=1,
                max_batches=2,
                min_use_kg=1,
                min_split_kg=1,
                max_split_bags=i % 2,
                allow_tail_full_clear=bool(i % 2),
                max_weight_spread_kg=2,
            )
            with self.subTest(i=i):
                horizon = sum(b.stock_kg for b in p) // 2
                self.check(
                    run(p, c, None, 2, 4),
                    exhaustive(p, c, 1, 2, 4),
                    exhaustive(p, c, horizon, 2, 4),
                )

    def test_unlimited_shared_bag_and_omitted_parameter(self):
        p = pool_of([41], [230])
        c = conditions(max_split_bags=1, min_split_kg=1, max_batches=1)
        call = make_capacity_call(c, compute_inventory_snapshot_hash(p), max_run_kg=1)
        del call["arguments"]["max_runs"]
        result = execute_tool(call, p)
        self.check(result, 1, 41)
        self.assertIsNone(result["max_runs"])
        bags = [run["items"][0]["bags"][0] for run in result["multiple"]["recipes"]]
        self.assertEqual(
            [(b["bag_index"], b["before_kg"], b["remaining_kg"]) for b in bags],
            [(1, kg, kg - 1) for kg in range(41, 0, -1)],
        )
        self.check(run(p, c, 2, maximum=1), 1, 2)

    def test_greedy_trap(self):
        # One 8 kg run consumes 2+2+4, leaving only a 5 kg run.
        # Joint planning instead makes two 7 kg runs with 5+2 in each.
        self.check(
            run(pool_of([2, 2, 4, 5, 5], [230] * 5), conditions(), maximum=8), 8, 14
        )

    def test_ranges_per_run(self):
        p = pool_of([50] * 4, [220, 240, 220, 240])
        settings = conditions(min_batches=2, max_batches=2, max_weight_spread_kg=0)
        self.check(run(p, settings), 100, 200)
        self.check(run(p, settings, maximum=50), 0, 0)

    def test_replay_observations(self):
        import json

        from src.replay_view import replay_html, replay_scenes

        p = pool_of([2, 2, 4, 5, 5], [230] * 5)
        p[0] = replace(p[0], batch_id="</script><span>")
        report = run(p, conditions(), maximum=8)
        for scenario in ("single", "multiple"):
            case = report[scenario]
            trace = case["search_trace"]
            events = trace["events"]
            self.assertEqual(
                (events[0]["kind"], events[-1]["kind"]), ("start", "finish")
            )
            self.assertEqual(events[-1]["best"], case["feasible_kg"])
            self.assertEqual(events[-1]["bound"], case["upper_bound_kg"])
            self.assertTrue(any(x["kind"] == "candidate" for x in events))
            self.assertEqual(sorted(x["ms"] for x in events), [x["ms"] for x in events])
            self.assertLessEqual(len(events), 96)
            for e in events:
                self.assertEqual(sum(sum(run.values()) for run in e["mix"]), e["best"])
                self.assertLessEqual(e["best"], e["bound"])
        scenes = replay_scenes(report)
        scenes[0]["scope"] = "</script><span>"
        html = replay_html(scenes)
        self.assertNotIn("</script><span>", html)
        payload = html.split('id="payload">', 1)[1].split("</script>", 1)[0]
        self.assertEqual(json.loads(payload), scenes)
        limited = run(p, conditions(), budget=0)["single"]["search_trace"]
        self.assertEqual(
            (limited["status"], limited["events"][-1]["bound"]), ("TIMEOUT_UNKNOWN", 18)
        )

    def test_shared_remaining_stock(self):
        p = pool_of([10], [230])
        r = run(p, conditions(max_split_bags=1, min_split_kg=2), maximum=6)
        self.check(r, 6, 10)
        first, second = [x["items"][0]["bags"][0] for x in r["multiple"]["recipes"]]
        self.assertEqual(
            (first["before_kg"], first["remaining_kg"], second["remaining_kg"]),
            (10, second["before_kg"], 0),
        )

    def test_one_lot_two_locations(self):
        p = pool_of([4, 4], [230, 230])
        p = [
            replace(p[0], storage_unit_id="A"),
            replace(p[1], batch_id=p[0].batch_id, storage_unit_id="B"),
        ]
        self.check(
            run(
                p, conditions(max_batches=1, locked_batches=[p[0].batch_id]), maximum=8
            ),
            8,
            8,
        )

    def test_invalid_timeout_and_short_stock(self):
        p = pool_of([10], [230])
        r = run(p, conditions(), budget=0)
        self.assertEqual(
            (r["multiple"]["status"], r["multiple"]["upper_bound_kg"]),
            ("TIMEOUT_UNKNOWN", 10),
        )
        self.check(run(p, conditions(), minimum=11), 0, 0)
        for c in (conditions(target_weight_kg=1), conditions(bloom_min="230")):
            self.assertEqual(run(p, c)["error"]["code"], "INVALID_CALL")
        self.assertEqual(
            run(p, conditions(), minimum=3, maximum=2)["error"]["code"], "INVALID_CALL"
        )
        self.assertEqual(
            execute_tool(make_capacity_call(conditions(), "stale"), p)["error"]["code"],
            "STALE_INVENTORY",
        )

    def test_exhaustive_small_inventories(self):
        rng = random.Random(2709)
        for case in range(36):
            n = rng.randint(2, 4)
            p = pool_of(
                [rng.randint(2, 5) for _ in range(n)],
                [rng.choice((228, 230, 232)) for _ in range(n)],
            )
            minimum, maximum = rng.randint(1, 3), rng.randint(4, 9)
            runs = rng.choice((2, 3))
            c = conditions(
                bloom_min=rng.randint(228, 230),
                bloom_max=rng.randint(230, 232),
                min_batches=rng.randint(1, 2),
                max_batches=rng.randint(2, n),
                min_use_kg=rng.randint(1, 3),
                allow_tail_full_clear=rng.choice([True, False]),
                max_weight_spread_kg=rng.randint(0, 4),
                max_split_bags=rng.randint(0, 2),
                min_split_kg=rng.randint(1, 2),
            )
            with self.subTest(case=case):
                self.check(
                    run(p, c, runs, minimum, maximum),
                    exhaustive(p, c, 1, minimum, maximum),
                    exhaustive(p, c, runs, minimum, maximum),
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
