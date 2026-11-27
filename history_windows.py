"""Estimate stress-test windows from reconciled 220BL blends in the 2022 process ledger."""

import argparse
import json
import math
from statistics import median, quantiles

from openpyxl import load_workbook


def summaries(path):
    wb = load_workbook(path, read_only=True, data_only=True)
    samples = []
    block = []

    def reconcile(rows):
        if len(rows) < 2 or str(rows[0][2]).strip().upper() != "220BL":
            return
        summary = rows[1]
        if not all(isinstance(summary[j], (float, int)) for j in (0, 2, 4)):
            return
        used = [
            r
            for r in rows[2:]
            if isinstance(r[4], (float, int)) and r[4] > 0 and r[5] is not None
        ]
        if not used or not all(
            isinstance(r[j], (float, int)) for r in used for j in (12, 14)
        ):
            return
        kg = sum(r[4] for r in used)
        if abs(kg - summary[4]) > 0.01:
            return
        bloom, visc = [math.fsum(r[4] * r[j] for r in used) / kg for j in (12, 14)]
        if abs(summary[2] - bloom) <= 0.02 and abs(summary[0] - visc) <= 0.002:
            samples.append((bloom, visc))

    try:
        for row in wb["拌粉过程（2022）"].iter_rows(
            min_row=2, max_col=15, values_only=True
        ):
            if row[0] is not None and isinstance(row[2], str) and row[4] is None:
                reconcile(block)
                block = []
            block.append(row)
        reconcile(block)
    finally:
        wb.close()
    if len(samples) < 10:
        raise ValueError("Too few reconciled 220BL samples")
    out = {"sheet": "拌粉过程（2022）", "spec": "220BL", "matched_orders": len(samples)}
    for j, name in enumerate(("bloom", "visc")):
        data = [s[j] for s in samples]
        q = quantiles(data, n=4, method="inclusive")
        out[name] = dict(zip(("p25", "median", "p75"), (q[0], median(data), q[2])))
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger")
    args = parser.parse_args()
    print(json.dumps(summaries(args.ledger), ensure_ascii=False, indent=2))
