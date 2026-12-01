"""Audit historical recipe baselines and optionally join an independent final-QC export."""

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from openpyxl import load_workbook

from learn_history import norm, print_forms, verified_recipes
from src.response_surface import evaluate, postcheck


def historical_inputs(path):
    wb = load_workbook(path, read_only=True, data_only=True)
    rows = []
    try:
        for year in range(2019, 2023):
            sheets = [s for s in wb if str(year) in s.title]
            forms = print_forms(next(s for s in sheets if "打印" in s.title))
            checked = verified_recipes(
                next(s for s in sheets if "过程" in s.title), forms, with_composition=True
            )
            rows.extend(dict(r, year=year, assays={}) for r in checked)
    finally:
        wb.close()
    return rows


def attach_assays(rows, path):
    records = {(r["year"], r["batch_no"], r["spec"]): r for r in rows}
    used = set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        fields = {"year", "batch_no", "spec", "assay_id", "evidence_type", "bloom", "visc"}
        reader = csv.DictReader(f)
        if not fields <= set(reader.fieldnames or []):
            raise ValueError("检测表缺少列：" + ", ".join(sorted(fields - set(reader.fieldnames or []))))
        for line, a in enumerate(reader, 2):
            key = (int(a["year"]), norm(a["batch_no"]), norm(a["spec"]))
            ref = a["assay_id"].strip()
            if a["evidence_type"] != "finished_product_assay" or not ref or ref in used:
                raise ValueError(f"第 {line} 行需提供唯一、可追溯的成品实测单号。")
            if key not in records or records[key]["assays"]:
                raise ValueError(f"第 {line} 行没有唯一匹配的已核对生产单。")
            ys = {k: float(a[k]) for k in ("bloom", "visc") if a[k].strip()}
            if not ys or not all(math.isfinite(n) and n > 0 for n in ys.values()):
                raise ValueError(f"第 {line} 行的成品检测值无效。")
            records[key].update(assays=ys, assay_id=ref)
            used.add(ref)


def product_evidence(rows):
    result = {}
    for use, keywords in (("胶囊", ("胶囊",)), ("糖果", ("糖果", "软糖", "硬糖", "凝胶糖"))):
        groups = defaultdict(list)
        for r in rows:
            if any(k in r["spec"] for k in keywords):
                groups[r["spec"]].append(r)
        result[use] = {
            spec: {
                "n": len(group),
                "years": sorted({r["year"] for r in group}),
                **{
                    m: [float(x) for x in np.percentile([r["linear"][m] for r in group], [10, 50, 90])]
                    for m in ("bloom", "visc")
                },
            }
            for spec, group in sorted(groups.items())
        }
    return {"verified_by_year": dict(Counter(r["year"] for r in rows)), "products": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    study = sub.add_parser("audit")
    study.add_argument("workbook", type=Path)
    study.add_argument("--assays", type=Path)
    study.add_argument("--output", type=Path, required=True)
    study.add_argument("--product-evidence", type=Path)
    check = sub.add_parser("postcheck")
    for name in ("study", "report"):
        check.add_argument(name, type=Path)
    check.add_argument("solution_id")
    args = parser.parse_args()
    if args.cmd == "postcheck":
        results, report = (json.loads(p.read_text(encoding="utf-8-sig")) for p in (args.study, args.report))
        sol = next((s for s in report["solutions"] if s["solution_id"] == args.solution_id), None)
        if not sol:
            parser.error("本次报告中没有所选方案")
        print(
            json.dumps(postcheck(results, sol, report["effective_request"]), ensure_ascii=False, indent=2)
        )
        return
    rows = historical_inputs(args.workbook)
    if args.assays:
        attach_assays(rows, args.assays)
    evidence = product_evidence(rows)
    diagnostics = {}
    for source in sorted({s for r in rows for s in r["shares"]}):
        vals = [r["shares"].get(source, 0) for r in rows]
        diagnostics[source] = {
            "orders": sum(v > 0 for v in vals),
            "min": min(vals),
            "max": max(vals),
            "sd": float(np.std(vals)),
        }
    data = {
        "verified_by_year": evidence["verified_by_year"],
        "independent_assays": sum(bool(r["assays"]) for r in rows),
        "source_shares": diagnostics,
        **{m: evaluate(rows, m) for m in ("bloom", "visc")},
    }
    for path, value in ((args.output, data), (args.product_evidence, evidence)):
        if path:
            path.write_text(
                json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
            )
    print(
        len(rows),
        "verified recipes;",
        data["independent_assays"],
        "independent assays;",
        {k: sum(g["n"] for g in v.values()) for k, v in evidence["products"].items()},
    )


if __name__ == "__main__":
    main()
