"""Rebuild anonymous recipe habit profiles from the original 2019–2022 workbook."""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path
from statistics import median, quantiles

from openpyxl import load_workbook


def norm(value):
    return re.sub(r"\s+", "", str(value or "")).upper()


def print_forms(sheet):
    rows = list(sheet.values)
    forms = defaultdict(list)
    for i, row in enumerate(rows[:-2]):
        for col, value in enumerate(row[:-5]):
            if norm(value) != "产品规格" or norm(row[col + 2]) != "批号":
                continue
            key = norm(row[col + 3]), norm(row[col + 1])
            mass = re.search(r"([\d,]+(?:\.\d+)?)(?:KG|公斤|千克)", norm(rows[i+1][col+3]))
            if not all(key) or not mass:
                continue
            header = next((n for n in range(i+2, min(i+9, len(rows)))
                           if "半成品批号" in norm(rows[n][col])), None)
            if header is None:
                continue
            lots = Counter()
            for detail in rows[header+1:header+55]:
                lot = norm(detail[col])
                if "操作要点" in lot or lot in ("产品规格", "产品名称"):
                    break
                amount = re.fullmatch(r"(\d+(?:\.\d+)?)(?:[/／]\d+(?:\.\d+)?)?", norm(detail[col+1]))
                if re.search(r"\d", lot) and amount and float(amount[1]) > 0:
                    lots[lot] += float(amount[1])
            forms[key].append((float(mass[1].replace(",", "")), lots))
    return forms


def verified_recipes(sheet, forms, *, with_composition=False):
    rows = list(sheet.iter_rows(max_col=16, values_only=True))
    starts = [i for i, r in enumerate(rows) if i and r[0] is not None and isinstance(r[2], str) and r[4] is None]
    matches = defaultdict(list)
    for start, end in zip(starts, starts[1:]+[len(rows)]):
        if end < start+3:
            continue
        key = norm(rows[start][0]), norm(rows[start][2])
        summary = rows[start+1]
        picked = [r for r in rows[start+2:end] if isinstance(r[4], (int,float)) and r[4]>0 and r[5] is not None]
        total = sum(r[4] for r in picked)
        if not picked or not all(isinstance(summary[j], (int,float)) for j in (0,2,4)) or abs(total-summary[4]) > .01:
            continue
        # The older sheets change their Bloom and viscosity column positions.
        for b,v in ((12,14),(11,12)):
            if all(isinstance(r[k], (int,float)) for r in picked for k in (b,v)):
                bloom, visc = [math.fsum(r[4]*r[k] for r in picked)/total for k in (b,v)]
                if abs(bloom-summary[2]) <= .02 and abs(visc-summary[0]) <= .002:
                    break
        else:
            continue
        amounts = Counter()
        for r in picked:
            amounts[norm(r[5])] += r[4]
        targets = {target for target, lots in forms.get(key, []) if amounts == lots}
        if len(targets) == 1:
            target = targets.pop()
            if with_composition:
                source_weights = Counter()
                for row in picked:
                    source_weights[str(row[6] or "未记载").strip()] += row[4]
                matches[key].append({"batch_no": key[0], "spec": key[1], "kg": total,
                                     "linear": {"bloom": bloom, "visc": visc},
                                     "shares": {s: w/total for s, w in source_weights.items()}})
            else:
                matches[key].append((key[1], target, len(amounts), max(amounts.values())-min(amounts.values()), total-target))
    return [records[0] for records in matches.values() if len(records) == 1]


def learn(path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    groups = defaultdict(list)
    yearly = {}
    try:
        for year in range(2019, 2023):
            sheets = [s for s in workbook if str(year) in s.title]
            forms = print_forms(next(s for s in sheets if "打印" in s.title))
            verified = verified_recipes(next(s for s in sheets if "过程" in s.title), forms)
            yearly[year] = len(verified)
            for spec, kg, n, spread, extra in verified:
                groups[spec, kg].append((year,n,spread,extra))
    finally:
        workbook.close()
    profiles = []
    for (spec, kg), records in sorted(groups.items()):
        years = sorted({r[0] for r in records})
        if len(records) < 30 or len(years) < 2 or not kg.is_integer():
            continue
        def quartiles(index):
            values = [r[index] for r in records]
            q = quantiles(values, n=4, method="inclusive")
            return [q[0], median(values), q[2]]
        profiles.append(dict(spec=spec, kg=int(kg), n=len(records), years=years,
                             batches=quartiles(1), spread=quartiles(2), overflow=quartiles(3)))
    return dict(verified_by_year=yearly, profiles=profiles)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(learn(args.workbook), ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
