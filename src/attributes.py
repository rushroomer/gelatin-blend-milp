"""Order-defined material gates and constraints on the mass-weighted blend."""
import math

NUMBERS = {
    "bloom": ("冻力", "g"), "viscosity": ("粘度", "mPa·s"),
    "viscosity_drop": ("粘度下降", "%"), "moisture": ("水分", "%"),
    "ash": ("灰分", "%"), "trans_450": ("450 nm 透射比", "%"),
    "trans_620": ("620 nm 透射比", "%"), "chromium": ("铬", "mg/kg"),
    "ph": ("pH", ""), "iph": ("等电点", ""), "so2": ("二氧化硫", "mg/kg"),
    "peroxide": ("过氧化物", "mg/kg"),
}
COUNTS={"bacteria_str":"菌落总数","mold_str":"霉菌和酵母菌"}
PATHOGENS={"ecoli_str":"大肠埃希菌","salmonella_str":"沙门氏菌"}
SIDES=("单批最低","单批最高","成品最低","成品最高")
FIELDS=("lot_min","lot_max","mix_min","mix_max")

def errors(rules):
    if not isinstance(rules,dict):return ["属性条件格式错误"]
    for key,rule in rules.items():
        if key=="odor":
            if not isinstance(rule,str) or not rule.strip():return ["气味需填写允许值"]
        elif key in PATHOGENS:
            if rule is not True:return ["致病菌条件无效"]
        elif key in COUNTS:
            if type(rule) not in (int,float) or not math.isfinite(rule) or rule<0:return ["菌数上限无效"]
        elif key in NUMBERS:
            if not isinstance(rule,dict) or set(rule)-set(FIELDS):return ["属性范围格式错误"]
            if any(type(v) not in (int,float) or not math.isfinite(v) or v<0 for v in rule.values()):return ["属性边界须为非负有限数"]
            for group in ("lot","mix"):
                if rule.get(group+"_min",0)>rule.get(group+"_max",math.inf):return [NUMBERS[key][0]+"下限超过上限"]
        else:return ["未知属性："+str(key)]
    return []

def issues(b,rules):
    from .data_loader import _parse_micro_bound
    reasons=[]
    for key,rule in rules.items():
        val=getattr(b,key,None)
        if key in NUMBERS:
            if not rule:continue
            name=NUMBERS[key][0]
            if val is None or not math.isfinite(val) or key in b.imputed_fields or key in b.unresolved_safety_readings:
                reasons.append((name+"缺少实测值",b.batch_id))
            elif not rule.get("lot_min",-math.inf)<=val<=rule.get("lot_max",math.inf):
                reasons.append((name+"超出单批准入范围",b.batch_id))
        elif key in COUNTS:
            if not any(c.isdigit() for c in str(val)) or _parse_micro_bound(str(val),rule)[0]!="OK":
                reasons.append((COUNTS[key]+"超限或缺测",b.batch_id))
        elif key in PATHOGENS and str(val).strip() not in ("未检出","阴性"):
            reasons.append((PATHOGENS[key]+"未确认阴性",b.batch_id))
        elif key=="odor" and (not val or val.strip()!=rule.strip()):
            reasons.append(("气味未匹配指定检验结果",b.batch_id))
    return reasons

def constrain(model,candidates,weights,rules):
    for key,rule in rules.items():
        if key not in NUMBERS:continue
        for side in ("mix_min","mix_max"):
            if side in rule:
                terms={x:getattr(batch,key)-rule[side] for x,batch in zip(weights,candidates)}
                model.add_constr(terms,**({"lb":0.} if side=="mix_min" else {"ub":0.}))

def editor(st,state,bounds):
    import pandas as pd
    rules=dict(state.get("cfg_attributes") or {})
    legacy=state.get("cfg_workshop",{})
    for k in ("moisture","chromium","peroxide","so2"):
        if k in legacy:rules.setdefault(k,{"lot_max":legacy[k]})
    if "bacteria" in legacy:rules.setdefault("bacteria_str",legacy["bacteria"])
    if legacy.get("pathogens"):rules.update(dict.fromkeys(PATHOGENS,True))
    rows=[]
    for key,(label,unit) in NUMBERS.items():
        row={"属性":label,"单位":unit}
        values=dict(rules.get(key,{}))
        if key in ("bloom","viscosity"):
            axis="bloom" if key=="bloom" else "visc"
            if state["cfg_use_"+axis]:
                lo,_,hi=bounds(state,axis)
                values.update(mix_min=lo,mix_max=hi)
        row.update({s:values.get(k) for s,k in zip(SIDES,FIELDS)})
        rows.append(row)
    frame=pd.DataFrame(rows).astype({s:"float64" for s in SIDES})
    st.caption("单批列筛选每个批号，成品列按实际投料重量加权。可只填一侧，也可同时填写两种范围。启用的属性需要实测值。")
    with st.form("attribute_control"):
        edited=st.data_editor(frame,hide_index=True,disabled=["属性","单位"],width="stretch",
            column_config={s:st.column_config.NumberColumn(s,min_value=0.,format="%.6g") for s in SIDES})
        result={}
        for key,(_,row) in zip(NUMBERS,edited.iterrows()):
            limits={k:float(row[s]) for s,k in zip(SIDES,FIELDS) if pd.notna(row[s])}
            if limits:result[key]=limits
        with st.expander("气味和微生物 · 只做单批准入"):
            odor=st.text_input("允许的气味检验结果（匹配库存「气味」列）",value=rules.get("odor","")).strip()
            if odor:result["odor"]=odor
            for k,label in COUNTS.items():
                v=st.number_input(label+"上限（CFU/g）",min_value=0.,value=rules.get(k),placeholder="不限")
                if v is not None:result[k]=v
            for k,label in PATHOGENS.items():
                if st.checkbox(label+"须未检出",value=rules.get(k,False)):result[k]=True
        if st.form_submit_button("应用属性范围"):
            problems=errors(result)
            if problems:st.error("；".join(problems));return
            for key,axis in (("bloom","bloom"),("viscosity","visc")):
                lim=result.get(key,{})
                lo,hi=lim.pop("mix_min",None),lim.pop("mix_max",None)
                old=bounds(state,axis)
                if (lo,hi)!=(old[0],old[2]) or not state["cfg_use_"+axis]:
                    state["cfg_"+axis+"_mode"]="手填上下限"
                    state["cfg_"+axis+"_min"],state["cfg_"+axis+"_max"]=lo,hi
                    state["cfg_use_"+axis]=lo is not None or hi is not None
                    if old[1] is not None and not (lo or 0)<=old[1]<=(hi if hi is not None else math.inf):
                        state["cfg_"+axis+"_target"]=None
                if not lim:result.pop(key,None)
            state["cfg_attributes"]=result
            state["cfg_workshop"]={k:v for k,v in state.get("cfg_workshop",{}).items() if k not in ("moisture","chromium","so2","peroxide","bacteria","pathogens")}
            st.rerun()


def summary_rows(rules):
    rows=[]
    for key,rule in rules.items():
        if key in NUMBERS:
            name,unit=NUMBERS[key]
            row={"属性":name,"单位":unit}
            row.update({label:rule.get(field) for field,label in zip(FIELDS,SIDES)})
        else:
            label=({"odor":"气味"} | COUNTS | PATHOGENS)[key]
            row={"属性":label,"准入要求":"未检出" if key in PATHOGENS else str(rule)}
        rows.append(row)
    return rows
