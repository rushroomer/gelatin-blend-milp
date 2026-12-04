"""工艺控制只针对本单选用的半成品。"""
import math
from decimal import Decimal

LIMITS = {"moisture":"水分（%）", "chromium":"铬（mg/kg）", "peroxide":"过氧化物（mg/kg）", "so2":"二氧化硫（mg/kg）",
          "bacteria":"菌落总数（CFU/g）"}

def viscosity_group(value, width):
    v = Decimal(str(value))
    if not width:
        return str(v.normalize()) if v % 1 else str(int(v))
    step = Decimal(str(width))
    start = (v // step) * step
    return f"[{start:f}, {start+step:f})"


def errors(rules):
    numeric = set(LIMITS) | {"low_cut","low_pct_min","low_pct_max","bloom_gap","visc_gap","low_share","grinding","density_gap","wide_bloom_floor"}
    switches = {"fifo","single_source","pathogens"}
    if not isinstance(rules,dict):
        return ["现场配料条件格式错误"]
    if "material" in rules and rules["material"] not in ("cow","fresh_pig"):
        return ["未知皮种条件"]
    group_keys={"group_min_kg","group_width"}
    if group_keys & rules.keys() and (not group_keys <= rules.keys() or
            rules["group_min_kg"] not in (1500,2000) or type(rules["group_width"]) not in (int,float) or
            not math.isfinite(rules["group_width"]) or not 0 <= rules["group_width"] <= 100 or
            0 < rules["group_width"] < 0.001):
        return ["请核对粘度分组与组内最低投料。"]
    share_keys={"low_cut","low_pct_min","low_pct_max"}
    if share_keys & rules.keys() and (not share_keys<=rules.keys() or
        not all(type(rules[k]) in (float,int) and math.isfinite(rules[k]) for k in share_keys) or
        not 0<=rules["low_pct_min"]<=rules["low_pct_max"]<=100):
        return ["请填写冻力分界及有效的低料占比范围（0–100%）。"]
    for k,v in rules.items():
        if k in group_keys or k=="material":continue
        if k=="grinding" and type(v) is not int:return ["磨粉补量须为整公斤"]
        if k in numeric and type(v) in (int,float) and math.isfinite(v) and v>=0:
            if k!="low_share" or v<=50: continue
        if k in switches and type(v) is bool: continue
        return ["现场配料条件无效："+str(k)]
    return []

def issues(b, rules):
    problems=[]
    sheet=(b.storage_unit_id or "").split("-")[0]
    if rules.get("material")=="cow" and (sheet=="猪皮" or not (sheet=="牛皮" or b.source in ("酸法牛皮","碱法牛皮","酸碱法牛皮","牛皮"))):
        problems.append(("本单仅用牛皮",b.batch_id))
    if rules.get("material")=="fresh_pig" and not (sheet!="牛皮" and (b.source=="鲜猪皮" or (sheet=="猪皮" and b.source=="鲜皮"))):
        problems.append(("本单仅用明确标识的鲜猪皮",b.batch_id))
    for k,name in LIMITS.items():
        if k not in rules: continue
        if k=="bacteria":
            from .data_loader import _parse_micro_bound
            good=any(c.isdigit() for c in str(b.bacteria_str)) and _parse_micro_bound(str(b.bacteria_str),rules[k])[0]=="OK"
        else:
            value=getattr(b,k)
            good=value is not None and k not in b.imputed_fields and k not in b.unresolved_safety_readings and value<=rules[k]
        if not good: problems.append(("单批"+name+"未达要求或缺测",b.batch_id))
    if rules.get("pathogens") and not all(str(v).strip() in ("未检出","阴性") for v in (b.ecoli_str,b.salmonella_str)):
        problems.append(("致病菌未确认阴性",b.batch_id))
    if rules.get("fifo") and b.rotation_date_missing: problems.append(("轮转日期缺测",b.batch_id))
    if "density_gap" in rules and (b.density is None or not math.isfinite(b.density) or b.density<=0): problems.append(("密度缺测",b.batch_id))
    return problems

def constrain(mb,cand,x,y,req):
    r=req.workshop
    if not r:return
    if set(r)-{"group_min_kg","group_width","material","bloom_gap","visc_gap","low_cut","low_pct_min","low_pct_max"} and req.target_weight_kg-r.get("grinding",0)==10000 and req.weight_overflow_kg>=10:
        mb.add_constr(dict.fromkeys(x,1.),lb=req.target_weight_kg+10)
    if "group_min_kg" in r:
        groups={}
        for i,b in enumerate(cand):
            groups.setdefault(viscosity_group(b.viscosity,r["group_width"]),[]).append(i)
        for members in groups.values():
            active=mb.add_var(0,1,vtype="B")
            kg={x[i]:1. for i in members}
            cap=min(sum(cand[i].stock_kg for i in members),req.target_weight_kg+req.weight_overflow_kg)
            mb.add_constr({**kg,active:-cap},ub=0)
            mb.add_constr({**kg,active:-r["group_min_kg"]},lb=0)
    floor=r.get("wide_bloom_floor")
    wide=None
    if floor is not None:
        wide=mb.add_var(0,1,vtype="B")
        slack=max(0,floor-min(b.bloom for b in cand))*(req.target_weight_kg+req.weight_overflow_kg)
        terms={v:b.bloom-floor for v,b in zip(x,cand)}
        terms[wide]=-slack
        mb.add_constr(terms,lb=-slack)
    pair_rules={"wide_bloom_floor","single_source","bloom_gap","visc_gap","density_gap"}
    for i,b in enumerate(cand if pair_rules & r.keys() else ()):
        for j in range(i):
            a=cand[j]
            if wide is not None and abs(a.bloom-b.bloom)>100:
                mb.add_constr({y[i]:1,y[j]:1,wide:-1},ub=1)
            if ((r.get("single_source") and a.source!=b.source)
                or abs(a.bloom-b.bloom)>r.get("bloom_gap",math.inf)+1e-9
                or abs(a.viscosity-b.viscosity)>r.get("visc_gap",math.inf)+1e-9
                or ("density_gap" in r and abs(a.density-b.density)>r["density_gap"])):
                mb.add_constr({y[i]:1,y[j]:1},ub=1)
    if "low_cut" in r:
        for field,side in (("low_pct_min","lb"),("low_pct_max","ub")):
            frac=r[field]/100
            terms={v:float(b.bloom<r["low_cut"])-frac for b,v in zip(cand,x)}
            mb.add_constr(terms,**{side:0.})
    if r.get("low_share"):
        # Material at the target is neutral; use the two tails as the denominator.
        frac=r["low_share"]/100
        for sign in (-1,1):
            terms={v:(1-frac if sign*(b.bloom-req.bloom_target)>0 else -frac)
                   for v,b in zip(x,cand) if b.bloom!=req.bloom_target}
            mb.add_constr(terms,lb=0)

def editor(st):
    old=st.session_state.get("cfg_workshop",{})
    with st.expander("现场配料条件"+(" · 已启用" if old else "")):
        with st.form("workshop_rules"):
            st.caption("先筛每个批号，再检查整套配方。勾选的检验项目缺测时，该批不能入选。")
            r={k:v for k,v in old.items() if k in LIMITS or k=="pathogens"}
            r["single_source"]=st.checkbox("生产单只用同一皮种工艺",value=old.get("single_source",True))
            st.caption("跨皮种粘度可能偏离加权值。需要混用时，取消此项后仅供小样试混。")
            r["fifo"]=st.checkbox("同等精度、成本和批数下优先用老库存",value=old.get("fifo",True))
            a,b=st.columns(2)
            r["bloom_gap"]=a.number_input("入选冻力最大差（g）",0.,200.,float(old.get("bloom_gap",100)))
            r["visc_gap"]=b.number_input("入选粘度最大差（mPa·s）",0.,value=float(old.get("visc_gap",3)))
            st.caption("苏工经验：冻力差通常控制在 100 g，放宽至 150 g 时应复核理论目标。220BL 常规牛皮可参考 230–239 g，250BL 可参考 260–268 g。")
            for k,title in [("wide_bloom_floor","当冻力差超过 100 g 时，理论冻力至少（g）"),("density_gap","入选密度最大差（与库存密度列同单位）"),("low_share","高、低冻力两侧各占最低比例（%，按两侧合计）")]:
                value=st.number_input(title+("上限" if k in LIMITS else ""),min_value=0.,value=old.get(k),max_value=50. if k=="low_share" else None,placeholder="按订单填写")
                if value is not None:r[k]=value
            st.caption("10 吨常规单默认多投 10–25 kg。投料上下限可在属性控制台的订单重量行调整。")
            r["grinding"]=st.number_input("磨粉另加投料（kg）",min_value=0,value=int(old.get("grinding",0)))
            apply,clear=st.columns(2)
            if apply.form_submit_button("应用现场条件"):
                st.session_state["cfg_workshop"]=r
                st.rerun()
            if clear.form_submit_button("清除现场条件"):
                st.session_state["cfg_workshop"]={}
                st.rerun()

def trial_record(st, sol, snapshot, spec):
    import json
    import os
    import sqlite3
    from pathlib import Path
    from contextlib import closing
    folder=Path(os.getenv("GELATIN_HISTORY_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home())/"FactoryBlendDemo")
    folder.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(folder/"mix-trials.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS trials (sample TEXT PRIMARY KEY, record TEXT NOT NULL)")
        with st.form("actual_trial"):
            sample=st.text_input("小样编号")
            c1,c2=st.columns(2)
            bloom=c1.number_input("小样实测冻力（g）",min_value=0.,value=None)
            visc=c2.number_input("小样实测粘度（mPa·s）",min_value=0.,value=None)
            if st.form_submit_button("保存小样实测"):
                if not sample.strip() or bloom is None or visc is None:
                    st.error("请填写小样编号和两项实测结果。")
                else:
                    record=dict(sample=sample.strip(),snapshot=snapshot,spec=spec,solution=sol.solution_id,
                                lots=[dict(id=i.batch_id,source=i.source,kg=i.used_kg,bloom=i.bloom,visc=i.viscosity) for i in sol.items],
                                theoretical=[sol.weighted_bloom,sol.weighted_visc],measured=[bloom,visc])
                    try:
                        with db:db.execute("INSERT INTO trials VALUES (?,?)",(sample.strip(),json.dumps(record,ensure_ascii=False)))
                    except sqlite3.IntegrityError:st.error("该小样编号已保存，请核对编号。")
                    else:st.success(f"已保存。实测减理论：冻力 {bloom-sol.weighted_bloom:+.2f} g，粘度 {visc-sol.weighted_visc:+.3f} mPa·s。")
        rows=[json.loads(row[0]) for row in db.execute("SELECT record FROM trials ORDER BY rowid")]
        estimate=interaction_estimate(rows,spec,[dict(source=i.source,kg=i.used_kg) for i in sol.items],
                                      sol.weighted_visc)
        if estimate:
            st.caption(f"同规格、同工艺组合的小样估计粘度 {estimate[0]:.3f} mPa·s，基于 {estimate[1]} 个实测配方，逐配方留一验证平均误差 {estimate[2]:.3f} mPa·s。仅供试混。")
        if rows:st.download_button("导出小样理论与实测对照",json.dumps(rows,ensure_ascii=False,indent=2),"试混对照.json")


def interaction_estimate(rows,spec,lots,theory):
    """Fit an interaction residual for a two-process mixture using distinct tested recipes."""
    def fraction(items):
        by_source={}
        for item in items:
            by_source[item["source"]]=by_source.get(item["source"],0)+item["kg"]
        if len(by_source)!=2:return None,None
        pair=tuple(sorted(by_source))
        return pair,by_source[pair[0]]/sum(by_source.values())
    pair,target=fraction(lots)
    if not pair:return None
    grouped={}
    for row in rows:
        if row["spec"]!=spec:continue
        sources,f=fraction(row["lots"])
        if sources!=pair:continue
        key=tuple(sorted((item["id"],item["kg"]) for item in row["lots"]))
        grouped.setdefault(key,(f,[]))[1].append(row["measured"][1]-row["theoretical"][1])
    points=[(f,sum(ys)/len(ys)) for f,ys in grouped.values()]
    if len(points)<5 or len({round(f,3) for f,y in points})<3:return None
    if not min(f for f,y in points)<=target<=max(f for f,y in points):return None
    def fit(data):
        return sum(f*(1-f)*y for f,y in data)/sum((f*(1-f))**2 for f,y in data)
    mae=sum(abs(y-fit(points[:i]+points[i+1:])*f*(1-f)) for i,(f,y) in enumerate(points))/len(points)
    return theory+fit(points)*target*(1-target),len(points),mae
