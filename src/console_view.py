"""Order entry, driven by editable order rows and the uploaded inventory."""
import hashlib
import json

import pandas as pd

from .attributes import NUMBERS, COUNTS, PATHOGENS, SIDES, FIELDS, errors, measured_categories

PRESETS = {
    "220BL · 水分双控": ("220BL", 10000, {"moisture": {"lot_max": 12, "mix_max": 11.6}}),
    "240BL · 透射比": ("240BL", 5000, {"trans_450": {"mix_min": 65}, "trans_620": {"mix_min": 85}}),
    "200BL · 微生物准入": ("200BL", 5000, {"bacteria_str": {"max": 1000}, "salmonella_str": {"include": ["未检出"], "exclude": ["△"]}}),
    "160BL · 水分与 pH": ("160BL", 5000, {"moisture": {"mix_max": 14}, "ph": {"mix_min": 4.5, "mix_max": 6.5}}),
}
TARGET = "目标"
MODE = "范围方式"
ERR = "± 误差"
MODES = ["手填上下限", "目标 ± 百分比", "目标 ± 数值"]

def editor(st, state, bounds, pool, capacity=False):
    import copy
    old = state.get("cfg_attributes") or {}
    rules = copy.deepcopy(old)
    legacy = state.get("cfg_workshop", {})
    if not capacity:
        for key in ("moisture", "chromium", "peroxide", "so2"):
            if key in legacy:
                rules.setdefault(key, {"lot_max": legacy[key]})
        if "bacteria" in legacy:
            rules.setdefault("bacteria_str", legacy["bacteria"])
        if legacy.get("pathogens"):
            for key in PATHOGENS:
                rules.setdefault(key, True)
    rows = []
    if not capacity:
        weight = state["cfg_target_weight_kg"]
        rows.append({"属性": "订单重量", "单位": "kg", SIDES[2]: weight,
                     SIDES[3]: None if weight is None else weight + (state["cfg_weight_overflow_kg"] or 0)})
    axes = {"bloom": "bloom", "viscosity": "visc"}
    keys = list(axes if capacity else NUMBERS)
    for key in keys:
        label, unit = NUMBERS[key]
        row = {"属性": label, "单位": unit}
        row.update({s: rules.get(key, {}).get(f) for s, f in zip(SIDES, FIELDS)})
        if key in axes:
            axis = axes[key]
            mode = state["cfg_" + axis + "_mode"]
            row[MODE] = mode
            if state["cfg_use_" + axis]:
                lo, target, hi = bounds(state, axis)
                row.update({SIDES[2]: lo, SIDES[3]: hi, TARGET: target})
                if mode != MODES[0]:
                    row[ERR] = state["cfg_"+axis+("_pct" if mode==MODES[1] else "_abs")]
        rows.append(row)
    cols = ["属性","单位",SIDES[2],TARGET,SIDES[3],MODE,ERR]
    if not capacity:
        cols.extend(SIDES[:2])
    frame = pd.DataFrame(rows, columns=cols)
    numbers = [c for c in cols if c in (*SIDES,TARGET,ERR)]
    frame = frame.astype({s:"float64" for s in numbers})
    # Reset grid deltas when a spec, preset or restored order changes its baseline.
    token = hashlib.sha256(frame.to_json().encode()).hexdigest()[:14]
    st.caption("订单重量填写最低和最高投料量，最高留空时按最低量精确投料；冻力、粘度可填目标及误差。单批列筛选原料，成品列按投料重量加权。")
    cfg = {s:st.column_config.NumberColumn(s,min_value=0.,format="%.6g") for s in numbers}
    cfg[MODE] = st.column_config.SelectboxColumn(MODE,options=MODES)
    edited = st.data_editor(frame,hide_index=True,width="stretch",height="content",key="order_grid_"+token,
                            column_config=cfg,disabled=["属性","单位"],placeholder="—")
    if not edited.equals(frame):
        pending = {}
        for i, row in edited.iterrows():
            def value(c):
                return None if pd.isna(row.get(c)) else row[c]
            lo, hi, target = value(SIDES[2]),value(SIDES[3]),value(TARGET)
            if not capacity and i == 0:
                if lo is None or lo < 1 or int(lo)!=lo or (hi is not None and (hi<lo or int(hi)!=hi)):
                    st.error("订单重量需填正整数，最高投料量须大于或等于最低投料量。")
                    st.stop()
                if any(value(c) is not None for c in (*SIDES[:2], TARGET, MODE, ERR)):
                    st.error("订单重量请填在成品最低和成品最高两列。")
                    st.stop()
                pending.update(cfg_target_weight_kg=int(lo),cfg_weight_overflow_kg=int((hi or lo)-lo))
                continue
            key = keys[i if capacity else i-1]
            limits = {f:value(s) for s,f in zip(SIDES,FIELDS) if value(s) is not None}
            if key in axes:
                axis = axes[key]
                mode = value(MODE) or MODES[0]
                prefix = "cfg_"+axis+"_"
                if mode != MODES[0] and (target is None or value(ERR) is None):
                    st.info("请补全目标和 ± 误差。百分比填 1 表示 ±1%。")
                    st.stop()
                if mode == MODES[0] and (lo is not None and hi is not None and lo>hi or
                    target is not None and (lo is not None and target<lo or hi is not None and target>hi)):
                    st.error(NUMBERS[key][0]+"的目标和上下限不一致，请在表中调整。")
                    st.stop()
                pending.update({prefix+"mode":mode,prefix+"min":lo,prefix+"max":hi,prefix+"target":target,
                                "cfg_use_"+axis:any(v is not None for v in (lo,hi,target))})
                if mode != MODES[0]:
                    pending[prefix+("pct" if mode==MODES[1] else "abs")] = value(ERR)
                limits.pop("mix_min",None)
                limits.pop("mix_max",None)
            elif any(value(c) is not None for c in (MODE,ERR,TARGET)):
                st.error(NUMBERS[key][0]+"请使用单批或成品上下限。")
                st.stop()
            if limits:
                rules[key] = limits
            else:
                rules.pop(key,None)
        problems=errors(rules)
        if problems:
            st.error("；".join(problems))
            st.stop()
        if not capacity:
            pending["cfg_attributes"]=rules
            pending["cfg_workshop"]={k:v for k,v in legacy.items() if k not in {"moisture","chromium","peroxide","so2","bacteria","pathogens"}}
        state.update(pending)
        st.rerun()
    if capacity:
        return
    st.markdown("**气味与微生物准入**")
    st.caption("选项来自当前库存的检验记录。两列均留空表示不限；设置条件后，缺测批次不能入选。")
    headers=st.columns([1.1,1.5,1.5,1])
    for col,title in zip(headers,["检验项目","仅选择","排除","菌数上限（CFU/g）"]):
        col.caption(title)
    for key,label in ({"odor":"气味"} | COUNTS | PATHOGENS).items():
        raw=rules.get(key)
        if isinstance(raw,dict):
            rule=dict(raw)
        elif key=="odor" and raw:
            rule={"include":[raw]}
        elif key in COUNTS and raw is not None:
            rule={"max":raw}
        elif key in PATHOGENS and raw:
            rule={"include":["未检出","阴性"]}
        else:
            rule={}
        options=sorted(measured_categories(pool,key))
        cols=st.columns([1.1,1.5,1.5,1],vertical_alignment="center")
        cols[0].write(label)
        new={}
        marker=hashlib.sha256(json.dumps([raw,options],ensure_ascii=False).encode()).hexdigest()[:12]
        for j,(field,title) in enumerate([("include","仅选择"),("exclude","排除")],1):
            selected=rule.get(field,[])
            choices=list(dict.fromkeys(options+selected))
            values=cols[j].multiselect(label+title,choices,default=selected,disabled=not choices,
                 placeholder="不限" if choices else "库存无检验值",label_visibility="collapsed",key=f"cat_{key}_{field}_{marker}")
            if values:new[field]=values
        if key in COUNTS:
            v=cols[3].number_input(label+"上限",min_value=0.,value=float(rule["max"]) if "max" in rule else None,
                                   placeholder="不限",label_visibility="collapsed",key=f"cat_max_{key}_{marker}")
            if v is not None:new["max"]=v
        if new!=rule:
            if set(new.get("include",[])) & set(new.get("exclude",[])):
                st.error(label+"的同一个检验值不能同时选入和排除。")
                st.stop()
            if new:rules[key]=new
            else:rules.pop(key,None)
            state["cfg_attributes"]=rules
            state["cfg_workshop"]={k:v for k,v in legacy.items() if k not in {"moisture","chromium","peroxide","so2","bacteria","pathogens"}}
            st.rerun()
