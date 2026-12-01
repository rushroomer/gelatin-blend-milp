"""Generate browser teaching fixtures and compare every preset with the project MILP."""

import argparse
import csv
import json
from dataclasses import replace
from fractions import Fraction
from itertools import product
from pathlib import Path
import sys

STEP = 100
STYLES = {
    "precision": ("error", "cost", "batches"),
    "cost": ("cost", "batches", "error"),
    "lean": ("batches", "cost", "error"),
}
HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
sample = json.loads((PROJECT / "src/example_order.json").read_text(encoding="utf-8"))["order"]
ORDERS = [
    dict(id="default", kg=sample["target_weight_kg"], family="不限", minKg=sample["min_use_kg"],
         bloom=[sample["bloom_" + s] for s in ("min","target","max")],
         visc=[sample["visc_" + s] for s in ("min","target","max")], style="precision"),
    dict(id="tight", kg=1000, family="牛皮", minKg=300, bloom=[228,235,242], visc=[3,3.1,3.24], style="precision"),
    dict(id="short", kg=800, family="不限", minKg=100, bloom=[207,218,230], visc=[2.64,2.85,3.08], style="lean"),
]
STOCK = {"A": PROJECT / "src/example_inventory.csv", "B": HERE / "low_stock.csv"}


def read_lots():
    snapshots = {}
    for tag, path in STOCK.items():
        with path.open(encoding="utf-8-sig", newline="") as stream:
            snapshots[tag] = list(csv.DictReader(stream))
    assert [lot["批号"] for lot in snapshots["A"]] == [lot["批号"] for lot in snapshots["B"]]
    result = []
    for a,b in zip(snapshots["A"], snapshots["B"]):
        result.append(dict(id=a["批号"], source=a["皮种"], family="牛皮" if "牛皮" in a["皮种"] else "猪皮",
                           bloom=float(a["冻力"]), visc=float(a["粘度"]), price=int(a["单价（元/kg）"]),
                           stock={"A":int(a["结余数量"]),"B":int(b["结余数量"])}))
    return result


def rational(number):
    return Fraction(str(number))


def measure(order, lots, weights):
    mass = sum(weights)
    assert mass == order["kg"]
    data = {
        "weights": tuple(weights),
        "batches": sum(kg > 0 for kg in weights),
        "cost": sum(kg * lot["price"] for kg, lot in zip(weights, lots)),
        "error": Fraction(),
    }
    for key in ("bloom", "visc"):
        q = sum(kg * rational(lot[key]) for kg, lot in zip(weights, lots)) / mass
        low, target, high = map(rational, order[key])
        if q < low or q > high:
            return None
        data[key] = q
        distance = abs(q - target)
        allowed = high - target if q >= target else target - low
        fallback = Fraction(2) if key == "bloom" else Fraction(1, 20)
        data["error"] += distance / (allowed or fallback)
    return data


def enumerate_grid(order, lots, tag):
    choices = []
    for lot in lots:
        usable = order["family"] in ("不限", lot["family"])
        cap = min(lot["stock"][tag], order["kg"]) if usable else 0
        choices.append((0, *range(order["minKg"], cap + 1, STEP)))
    recipes = []
    for weights in product(*choices):
        if sum(weights) != order["kg"]:
            continue
        recipe = measure(order, lots, weights)
        if recipe is not None:
            recipes.append(recipe)
    return recipes


def rank(entry, style):
    return (*[entry[k] for k in STYLES[style]], entry["weights"])


def compact(entry):
    return {key: float(val) if isinstance(val, Fraction) else val for key, val in entry.items()}


def crosscheck(project, lots, cases):
    sys.path.insert(0, str(project))
    from src.agent_tools import make_solve_call, solve_call
    from src.data_loader import compute_inventory_snapshot_hash
    from src.inventory_balance import read_inventory
    from math import isclose

    puzzles = {o["id"]: o for o in ORDERS}
    bases = {
        s: read_inventory(STOCK[s].read_bytes(), "stock.csv") for s in ("A", "B")
    }
    comparisons = 0
    improvements = 0
    for case in cases:
        order = dict(puzzles[case["order"]], minKg=case["minKg"])
        snapshot = case["snapshot"]
        for scale in (100, 1):
            if scale == 1 and order["minKg"] != puzzles[case["order"]]["minKg"]:
                continue
            # Scaling integer mass units imposes exactly the browser's 100 kg lattice.
            # In this version all four source records permit splitting. One virtual bag
            # per lot avoids introducing an artificial 450/100 kg bag indivisibility.
            pool = (
                bases[snapshot]
                if scale == 1
                else [
                    replace(
                        b,
                        stock_kg=b.stock_kg // scale,
                        bags=[b.stock_kg // scale],
                        bags_raw=str(b.stock_kg // scale),
                        orig_weight_kg=b.stock_kg // scale,
                        unit_cost_per_kg=b.unit_cost_per_kg * scale,
                    )
                    for b in bases[snapshot]
                ]
            )
            fields = dict(
                spec="客户自定",
                target_weight_kg=order["kg"] // scale,
                min_use_kg=order["minKg"] // scale,
                use_history_preference=False,
            )
            if order["family"] != "不限":
                fields["allowed_sources"] = sorted(
                    {b.source for b in pool if order["family"] in b.source}
                )
            for key in ("bloom", "visc"):
                fields.update(
                    {key + "_" + suffix: v for suffix, v in zip(("min", "target", "max"), order[key])}
                )
            for style in STYLES:
                styles = {"cost": ["cost_first", "batch_lean"], "lean": ["batch_lean", "cost_first"]}
                params = dict(fields)
                if style in styles:
                    params["style_profile"] = {"objectives": styles[style]}
                report = solve_call(
                    pool, make_solve_call(params, compute_inventory_snapshot_hash(pool), 1, 8)
                )
                comparisons += 1
                if not case["count"]:
                    assert not report.is_strictly_feasible and report.pipeline_status in {
                        "HARD_BLOCKED", "INFEASIBLE_HARD_PHYSICAL", "INFEASIBLE_ELASTIC"
                    }, (case["order"], snapshot, order["minKg"], style, scale, report.pipeline_status)
                    continue
                assert report.is_strictly_feasible, (case, style, scale, report.blocking_errors)
                sol = report.solutions[0]
                assert all(x["status"].startswith("OPTIMAL") for x in sol.priority_stages), (
                    scale,
                    style,
                    sol.priority_stages,
                )
                amounts = {row.batch_id: row.used_kg * scale for row in sol.items}
                picked = tuple(amounts.get(lot["id"], 0) for lot in lots)
                for amount, lot in zip(picked, lots):
                    assert not amount or (
                        order["minKg"] <= amount <= lot["stock"][snapshot]
                        and order["family"] in ("不限", lot["family"])
                    )
                answer = measure(order, lots, picked)
                assert answer is not None, (case, scale, picked)
                reference = case["top"][style]
                keys = STYLES[style][: 3 if style == "precision" else 2]
                difference = next(
                    (
                        (float(answer[key]), float(reference[key]))
                        for key in keys
                        if not isclose(
                            float(answer[key]), float(reference[key]), rel_tol=1e-8, abs_tol=1e-8
                        )
                    ),
                    None,
                )
                if scale == 100:
                    assert difference is None, (case["order"], style, scale, difference)
                elif difference:
                    assert difference[0] < difference[1], (case["order"], style, scale, difference)
                    improvements += 1
    print(
        f"Compared {comparisons} real MILP calls; native 1 kg achieved a better leading score in {improvements} comparisons."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, help="Run comparisons against this desktop checkout.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    lots = read_lots()
    checks = []
    for order, snapshot, min_kg in product(ORDERS, ("A", "B"), (100, 300, 500)):
        req = dict(order, minKg=min_kg)
        recipes = enumerate_grid(req, lots, snapshot)
        check = {
            "order": req["id"],
            "snapshot": snapshot,
            "minKg": min_kg,
            "count": len(recipes),
            "top": {},
        }
        if recipes:
            check["top"] = {
                style: compact(min(recipes, key=lambda rec: rank(rec, style))) for style in STYLES
            }
        checks.append(check)
    if args.project:
        crosscheck(args.project.resolve(), lots, checks)
    result = {"stepKg": STEP, "lots": lots, "orders": ORDERS, "checks": checks}
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf8"
    )
    for order in ORDERS:
        for c in checks:
            if c["order"] == order["id"] and c["minKg"] == order["minKg"]:
                print(c["order"], c["snapshot"], c["count"], c["top"].get(order["style"]))


if __name__ == "__main__":
    main()
