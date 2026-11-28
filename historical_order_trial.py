"""Replay one reconciled historical order using the original local workbook."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from itertools import combinations
import json
from pathlib import Path
import re

import pandas as pd
from openpyxl import load_workbook

from src.agent_tools import build_order_request, make_solve_call, solve_call
from src.data_loader import compute_inventory_snapshot_hash, load_inventory_pool, parse_inventory_dataframe
from src.excel_io import export_multi_plan_excel, write_inventory_excel
from src.milp_engine import filter_and_precheck


ORDER_ID = "2204116"
STEM = "历史订单2204116"
COW = ["酸法牛皮", "碱法牛皮", "酸碱法牛皮"]


def issue_dates(forms):
    dates = defaultdict(set)
    for row in forms:
        for col in range(len(row)-5):
            if row[col] == "产品规格" and isinstance(row[col+5], datetime):
                dates[str(row[col+3]).strip()].add(row[col+5].date())
    return dates


def reconciled_order(forms, process, batch_no):
    idx, = (i for i,r in enumerate(forms) if str(r[3]) == batch_no and r[0] == "产品规格")
    stop = next(i for i in range(idx+5,len(forms)) if str(forms[i][0]).startswith("备注"))
    note = forms[stop][1]
    plan = int(re.search(r"共(\d+)Kg",forms[idx+1][3],re.I)[1])
    material = [r for r in forms[idx+5:stop] if r[0] and r[0] != "操作要点"]
    p, = (i for i,r in enumerate(process) if str(r[0]) == batch_no and r[2] == forms[idx][1])
    end = next((i for i in range(p+2,len(process)) if process[i][0] is not None and isinstance(process[i][2],str) and process[i][4] is None), len(process))
    used = [r for r in process[p+2:end] if isinstance(r[4],(int,float)) and r[4]>0]
    printed = {str(r[0]):(int(str(r[1]).split("/")[0]), r[3], r[4]) for r in material}
    assert len(printed)==len(material)==len(used)
    assert printed == {str(r[5]):(r[4],r[12],r[14]) for r in used}
    kg = sum(r[4] for r in used)
    centers = [sum(Fraction(str(r[col])) * r[4] for r in used) / kg for col in (12,14)]
    assert any(row[0] is None and row[1]==kg for row in forms[idx+5:stop])
    if len(used)>1 or process[p+1][4] is not None:
        assert kg == process[p+1][4] and all(abs(float(center)-process[p+1][col])<1e-8 for center,col in zip(centers,(2,0)))
    fields = dict(spec=forms[idx][1],batch_no=batch_no,prod_date=forms[idx][5].date().isoformat(),
                  pack_spec=forms[idx+1][1],order_note=note,target_weight_kg=plan)
    return fields,centers,printed,[idx+1,stop+1,p+1,end]


def read_order(forms, process):
    fields,centers,printed,refs=reconciled_order(forms,process,ORDER_ID)
    note=fields["order_note"]
    assert all(token in note for token in ("纯牛皮","白纸袋","加拌1小时"))
    order = dict(fields,bag_type="白纸袋",mix_hours=1.,
                 weight_overflow_kg=0,min_use_kg=500,allowed_sources=COW,
                 recipe_only=True,preferred_strategy="customer_priority",use_history_preference=True)
    for key,center in zip(("bloom","visc"),centers):
        order.update({key+"_min":float(center*99/100),key+"_target":float(center),key+"_max":float(center*101/100)})
    return order, centers, printed, issue_dates(forms), refs


def reconstruct(sheets, dates, order):
    """Keep intact lots only. Unknown issue dates and other same-day issues reserve the entire lot."""
    day = datetime.fromisoformat(order["prod_date"]).date()
    result, origins = [], {}
    for sheet, rows in sheets:
        columns = [i for i,v in enumerate(rows[1]) if v == "拌粉批号"]
        header = [str(v or f"col_{i}") for i,v in enumerate(rows[1][:33])]
        header[2] = "皮种"
        selected = []
        for n,r in enumerate(rows[2:],3):
            if not isinstance(r[4],datetime) or r[4].date() >= day or not isinstance(r[5],int) or r[5]<500:
                continue
            if not r[1] or not r[2] or not all(isinstance(r[k],(int,float)) and r[k]>0 for k in (8,10)):
                continue
            if not re.fullmatch(r"\d+(?:\s*\+\s*\d+)*",str(r[3]).strip()):
                continue
            bags = [int(w) for w in re.findall(r"\d+",str(r[3]))]
            if min(bags)<=0 or sum(bags)!=r[5]:
                continue
            issues = [(str(r[k]).strip(),r[k+1]) for k in columns if r[k] is not None or r[k+1] not in (None,0)]
            if not all(isinstance(q,(int,float)) and q>0 and q==int(q) for _,q in issues):
                continue
            if r[0] != r[5]-sum(q for _,q in issues):
                continue
            if any(bid!=order["batch_no"] and (not dates.get(bid) or min(dates[bid])<=day) for bid,_ in issues):
                continue
            selected.append([r[5],*r[1:33]])
            bid = str(r[1]).strip()
            origins.setdefault(bid,[]).append((sheet,n))
        result.extend(parse_inventory_dataframe(pd.DataFrame(selected,columns=header),
                                                default_category=sheet,is_reconstructed_demo=True))
    # An ambiguous physical identity cannot contribute twice.
    return [b for b in result if len(origins[b.batch_id])==1],origins


def historical_slots(original, weight, eligible, centers):
    """Largest-remainder integer kg allocation preserves the seven historic proportions."""
    raw = [Fraction(row[0]*weight, sum(v[0] for v in original.values())) for row in original.values()]
    amounts = [int(v) for v in raw]
    for i in sorted(range(len(raw)),key=lambda i:raw[i]-amounts[i],reverse=True)[:weight-sum(amounts)]:
        amounts[i] += 1
    lots = list(original)
    used,anchors = set(),[None]*len(raw)
    for i in sorted(range(len(raw)), key=lambda i:amounts[i],reverse=True):
        bid = lots[i]
        _,bloom,visc = original[bid]
        matches = [b for b in eligible if b.stock_kg>=amounts[i] and b.batch_id not in used]
        choice = min(matches,key=lambda b:(b.batch_id!=bid,
                     abs(b.bloom-bloom)/float(centers[0])+abs(b.viscosity-visc)/float(centers[1]),b.batch_id))
        used.add(choice.batch_id)
        anchors[i] = choice.batch_id
    return amounts,anchors


def slot_trials(pool, amounts, anchors, centers):
    """Exhaust every zero-, one- and two-slot substitution for this fixed seven-weight recipe."""
    from itertools import product
    by_id = {b.batch_id:b for b in pool}
    total = sum(amounts)
    bounds = []
    for tol in (0,5,10):
        row = []
        for c in centers:
            lo,hi = (c*total*10000*(1000+sign*tol)/1000 for sign in (-1,1))
            row.append((-(-lo.numerator//lo.denominator),hi.numerator//hi.denominator))
        bounds.append(row)
    scaled = {}
    for bid,b in by_id.items():
        pair = [Decimal(str(v))*10000 for v in (b.bloom,b.viscosity)]
        assert all(v==int(v) for v in pair)
        scaled[bid]=tuple(map(int,pair))
    totals = [0]*3
    sets = [set() for _ in bounds]
    accepted = []
    for size in (0,1,2):
        for slots in combinations(range(len(amounts)),size):
            fixed = {bid for i,bid in enumerate(anchors) if i not in slots}
            choices = [[b.batch_id for b in pool if b.stock_kg>=amounts[i] and b.batch_id not in fixed
                        and b.batch_id!=anchors[i]] for i in slots]
            for replace_ids in product(*choices):
                if len(set(replace_ids))!=len(replace_ids):
                    continue
                ids = anchors.copy()
                for i,bid in zip(slots,replace_ids):
                    ids[i]=bid
                values = [sum(w*scaled[bid][axis] for w,bid in zip(amounts,ids)) for axis in (0,1)]
                for j,interval in enumerate(bounds):
                    if all(lo<=v<=hi for v,(lo,hi) in zip(values,interval)):
                        totals[j]+=1
                        sets[j].add(tuple(sorted(ids)))
                        if j==2:
                            accepted.append([*ids,*(v/(total*10000) for v in values)])
    return [[n,len(group)] for n,group in zip(totals,sets)],accepted


def verify_alternatives(rows, amounts, pool, centers, expected):
    """Replay each candidate's withdrawals and independently check both quality windows."""
    by_id = {b.batch_id:b for b in pool}
    seen, combinations_seen = set(), set()
    total = sum(amounts)
    for row in rows:
        ids = tuple(row[:-2])
        assert len(set(ids))==len(amounts) and ids not in seen
        seen.add(ids)
        combinations_seen.add(tuple(sorted(ids)))
        for bid,weight in zip(ids,amounts):
            lot = by_id[bid]
            assert lot.source in COW and 500<=weight<=lot.stock_kg and sum(lot.bags)==lot.stock_kg
            remaining=weight
            for bag in lot.bags:
                remaining-=min(bag,remaining)
                if remaining==0:
                    break
            assert remaining==0
        for axis,key in enumerate(("bloom","viscosity")):
            avg = sum(w*Fraction(str(getattr(by_id[bid],key))) for bid,w in zip(ids,amounts))/total
            assert abs(avg/centers[axis]-1)<=Fraction(1,100) and abs(float(avg)-row[-2+axis])<1e-10
    assert [len(seen),len(combinations_seen)]==expected


def main(ledger,folder):
    folder.mkdir(parents=True,exist_ok=True)
    wb=load_workbook(ledger,read_only=True,data_only=True)
    try:
        forms=list(wb["2022年拌粉单打印"].values)
        process=list(wb["拌粉过程（2022）"].values)
        order,centers,original,dates,refs=read_order(forms,process)
        pool,origins=reconstruct(((name,list(wb[name].values)) for name in ("牛皮","猪皮")),dates,order)
    finally:
        wb.close()
    inventory=folder/(STEM+"_候选库存.xlsx")
    write_inventory_excel(inventory,pool)
    pool=load_inventory_pool(inventory)
    req=build_order_request(order,pool)
    eligible=sorted(filter_and_precheck(pool,req)[0],key=lambda b:(b.test_date,b.batch_id))
    assert len(eligible)>=38 and len({b.batch_id for b in pool})==len(pool)
    amounts,anchors=historical_slots(original,order["target_weight_kg"],eligible,centers)
    assert sum(amounts)==order["target_weight_kg"] and min(amounts)>=req.min_use_kg
    # Include the common starting recipe, then sample the remaining lots evenly by inspection date.
    rest=[b for b in eligible if b.batch_id not in anchors]
    take=38-len(anchors)
    small=[b for b in eligible if b.batch_id in anchors]+[rest[i*(len(rest)-1)//(take-1)] for i in range(take)]
    counts={}
    for group in (small,eligible):
        counts[len(group)],examples=slot_trials(group,amounts,anchors,centers)
        verify_alternatives(examples,amounts,group,centers,counts[len(group)][2])
    with (folder/(STEM+"_七批替换配方.csv")).open("w",encoding="utf-8-sig",newline="") as stream:
        writer=csv.writer(stream)
        writer.writerow([*(f"投 {w} kg 的批号" for w in amounts),"加权冻力 (g)","加权粘度 (mPa·s)"])
        writer.writerows(examples)
    call=make_solve_call(order,compute_inventory_snapshot_hash(pool),10)
    (folder/(STEM+"_工具调用.json")).write_text(json.dumps(call,ensure_ascii=False,indent=2),encoding="utf-8")
    report=solve_call(pool,call)
    print(report.pipeline_status,len(report.solutions),counts,flush=True)
    by_id={b.batch_id:b for b in eligible}
    summaries=[]
    for sol in report.solutions:
        masses=sol.lot_weights_kg
        kg=sum(masses.values())
        assert kg==order["target_weight_kg"] and all(500<=w<=by_id[bid].stock_kg for bid,w in masses.items())
        for it in sol.items:
            bags=Counter(by_id[it.batch_id].bags)
            bags.subtract(it.whole_bags_picked)
            if it.split_taken_kg:
                bags[it.split_bag_orig_kg]-=1
                assert 0<it.split_taken_kg<it.split_bag_orig_kg
            assert min(bags.values())>=0 and sum(it.whole_bags_picked)+it.split_taken_kg==it.used_kg
        actual=[sum(Fraction(str(getattr(by_id[bid],key)))*w for bid,w in masses.items())/kg for key in ("bloom","viscosity")]
        assert all(abs(v/c-1)<=Fraction(1,100) for v,c in zip(actual,centers))
        summaries.append(dict(lots=masses,values=list(map(float,actual))))
    if summaries:
        (folder/(STEM+"_MILP配方.xlsx")).write_bytes(export_multi_plan_excel(req,pool,report,max_sheets=10))
    audit=dict(order=order,original=original,refs=refs,pool=len(pool),eligible=len(eligible),
               eligible_ids=list(by_id),small_ids=[b.batch_id for b in small],counts=counts,amounts=amounts,anchors=anchors,
               selected_history_in_pool=sorted(original.keys() & by_id.keys()),solver_status=report.pipeline_status,
               solutions=summaries,stock={b.batch_id:[b.stock_kg,b.bloom,b.viscosity,b.source,*origins[b.batch_id][0]] for b in pool})
    (folder/(STEM+"_复核.json")).write_text(json.dumps(audit,ensure_ascii=False,indent=2),encoding="utf-8")
    brief={k:audit[k] for k in ("pool","eligible","counts","amounts","selected_history_in_pool")}
    (folder/(STEM+"_试算摘要.json")).write_text(json.dumps(brief,ensure_ascii=False,indent=2),encoding="utf-8")


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger",type=Path)
    parser.add_argument("folder",type=Path)
    args=parser.parse_args()
    main(args.ledger,args.folder)
