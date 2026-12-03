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

def measured_categories(pool, key):
    return {str(getattr(batch,key,"") or "").strip() for batch in pool} - {"", "未检/待确认"}


def category_error(key, rule):
    allowed={"include","exclude"} | ({"max"} if key in COUNTS else set())
    if not rule or set(rule)-allowed:
        return "准入条件字段无效"
    for field in ("include","exclude"):
        values=rule.get(field,[])
        if not isinstance(values,list) or any(not isinstance(v,str) or not v.strip() for v in values):
            return "准入选项须为检验值列表"
    if set(rule.get("include",[])) & set(rule.get("exclude",[])):
        return "同一检验值不能同时选入和排除"
    maximum=rule.get("max",0)
    if type(maximum) not in (int,float) or not math.isfinite(maximum) or maximum<0:
        return "菌数上限无效"


def errors(rules):
    if not isinstance(rules,dict):return ["属性条件格式错误"]
    for key,rule in rules.items():
        if key in ({"odor"} | set(COUNTS) | set(PATHOGENS)) and isinstance(rule,dict):
            error=category_error(key,rule)
            if error:return [error]
        elif key=="odor":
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
        elif isinstance(rule,dict):
            reading=str(val or "").strip()
            if (not reading or reading=="未检/待确认" or
                rule.get("include") and reading not in rule["include"] or reading in rule.get("exclude",[]) or
                "max" in rule and (not any(c.isdigit() for c in reading) or _parse_micro_bound(reading,rule["max"])[0]!="OK")):
                label=({"odor":"气味"} | COUNTS | PATHOGENS)[key]
                reasons.append((label+"不符合准入条件",b.batch_id))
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

def summary_rows(rules):
    rows=[]
    for key,rule in rules.items():
        if key in NUMBERS:
            name,unit=NUMBERS[key]
            row={"属性":name,"单位":unit}
            row.update({label:rule.get(field) for field,label in zip(FIELDS,SIDES)})
        else:
            label=({"odor":"气味"} | COUNTS | PATHOGENS)[key]
            if isinstance(rule,dict):
                parts=[title+" "+ "、".join(rule[k]) for k,title in (("include","仅选择"),("exclude","排除")) if rule.get(k)]
                if "max" in rule:parts.append(f"上限 {rule['max']:g} CFU/g")
                desc="；".join(parts)
            else:
                desc="未检出" if key in PATHOGENS else str(rule)
            row={"属性":label,"准入要求":desc}
        rows.append(row)
    return rows
