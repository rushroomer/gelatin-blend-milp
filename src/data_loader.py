"""
数据加载、规格知识库补全、参数白名单校验与半成品库存解析模块（Agent 生产可用性增强版）
--------------------------------------------------------------------------------------
核心能力：
1. 请求字段严格白名单校验 (`apply_spec_defaults`)：拼写错误字段（如 `max_spilt_bags`）直接拦截并提示近似字段名，绝不静默回退默认值；
   逐字段记录生效值来源 (`USER_EXPLICIT` / `SPEC_DEFAULT:<spec>` / `SYSTEM_DEFAULT`)。
2. 库存快照哈希与源行号追踪 (`compute_inventory_snapshot_hash` / `source_row`)：支持重复批号精准定位与签发前快照一致性复核。
3. 忠实读取原厂《牛皮》《猪皮》表实际结余，分离法定安全硬红线 (`STATUTORY_SAFETY_CEILINGS`) 与订单收紧参数。
"""
from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

INVENTORY_POOL_SHEET = "2_半成品库存池"
DEFAULT_MIN_USE_KG = 500


STATUTORY_SAFETY_CEILINGS: Dict[str, float] = {
    "chromium_max": 2.0,          # GB 6783 铬 ≤ 2.0 mg/kg
    "so2_max": 30.0,              # GB 6783 二氧化硫 ≤ 30 mg/kg
    "batch_so2_max": 50.0,        # 半成品单批准入绝对上限
    "peroxide_issuable_max": 0.0, # 正式签发红线：过氧化物 = 0
}

SPEC_KNOWLEDGE_BASE: Dict[str, Dict[str, Any]] = {
    "220BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 236.0, "bloom_min": 230.0, "bloom_max": 242.0,
        "visc_target": 2.80, "visc_min": 2.75, "visc_max": 2.88,
        "bloom_spread_max": 150.0,
        "allowed_sources": ["酸法牛皮", "酸碱法牛皮"],
        "color_max": 4.5, "moisture_max": 12.5, "visc_drop_max": 5.0,
        "ph_min": 5.4, "ph_max": 6.2, "cond_max": 90.0,
        "trans_450_min": 84.0, "trans_620_min": 96.0,
        "black_max": 5.5, "fiber_max": 5.5,
        "peroxide_max": 0.0, "so2_max": 20.0, "batch_so2_max": 30.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 70.0,
    },
    "240BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 253.0, "bloom_min": 248.0, "bloom_max": 260.0,
        "visc_target": 2.85, "visc_min": 2.70, "visc_max": 3.10,
        "bloom_spread_max": 140.0,
        "allowed_sources": ["酸法牛皮", "酸碱法牛皮", "鲜皮"],
        "color_max": 4.5, "moisture_max": 12.5, "visc_drop_max": 5.0,
        "ph_min": 5.4, "ph_max": 6.2, "cond_max": 100.0,
        "trans_450_min": 84.0, "trans_620_min": 95.0,
        "black_max": 6.0, "fiber_max": 5.5,
        "peroxide_max": 0.0, "so2_max": 25.0, "batch_so2_max": 30.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 70.0,
    },
    "260BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 270.0, "bloom_min": 266.0, "bloom_max": 282.0,
        "visc_target": 3.50, "visc_min": 3.00, "visc_max": 3.90,
        "bloom_spread_max": 120.0,
        "allowed_sources": ["酸法牛皮", "鲜皮", "鲜猪皮"],
        "color_max": 4.0, "moisture_max": 12.5, "visc_drop_max": 5.0,
        "ph_min": 5.4, "ph_max": 6.2, "cond_max": 100.0,
        "trans_450_min": 85.0, "trans_620_min": 96.0,
        "black_max": 6.0, "fiber_max": 5.0,
        "peroxide_max": 0.0, "so2_max": 20.0, "batch_so2_max": 30.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 72.0,
    },
    "200BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 216.0, "bloom_min": 210.0, "bloom_max": 223.0,
        "visc_target": 3.10, "visc_min": 2.70, "visc_max": 3.60,
        "bloom_spread_max": 160.0,
        "allowed_sources": ["酸法牛皮", "碱法牛皮", "酸碱法牛皮"],
        "color_max": 5.0, "moisture_max": 13.0, "visc_drop_max": 6.0,
        "ph_min": 5.3, "ph_max": 6.3, "cond_max": 120.0,
        "trans_450_min": 80.0, "trans_620_min": 94.0,
        "black_max": 8.0, "fiber_max": 6.0,
        "peroxide_max": 0.0, "so2_max": 30.0, "batch_so2_max": 40.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 65.0,
    },
    "180BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 196.0, "bloom_min": 190.0, "bloom_max": 205.0,
        "visc_target": 2.85, "visc_min": 2.40, "visc_max": 3.50,
        "bloom_spread_max": 170.0,
        "allowed_sources": ["酸法牛皮", "碱法牛皮", "酸碱法牛皮"],
        "color_max": 5.5, "moisture_max": 13.0, "visc_drop_max": 6.0,
        "ph_min": 5.3, "ph_max": 6.3, "cond_max": 130.0,
        "trans_450_min": 78.0, "trans_620_min": 93.0,
        "black_max": 9.0, "fiber_max": 6.0,
        "peroxide_max": 0.0, "so2_max": 30.0, "batch_so2_max": 40.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 65.0,
    },
    "160BL": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 175.0, "bloom_min": 168.0, "bloom_max": 184.0,
        "visc_target": 2.75, "visc_min": 2.20, "visc_max": 3.50,
        "bloom_spread_max": 180.0,
        "allowed_sources": ["酸法牛皮", "碱法牛皮", "酸碱法牛皮"],
        "color_max": 5.5, "moisture_max": 13.0, "visc_drop_max": 6.0,
        "ph_min": 5.3, "ph_max": 6.3, "cond_max": 140.0,
        "trans_450_min": 76.0, "trans_620_min": 92.0,
        "black_max": 10.0, "fiber_max": 6.0,
        "peroxide_max": 0.0, "so2_max": 30.0, "batch_so2_max": 50.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 60.0,
    },
    "200胶囊": {
        "product_name": "胶囊用明胶",
        "bloom_target": 215.0, "bloom_min": 211.0, "bloom_max": 220.0,
        "visc_target": 4.60, "visc_min": 4.35, "visc_max": 4.95,
        "bloom_spread_max": 150.0,
        "allowed_sources": ["酸法牛皮", "碱法牛皮", "鲜皮", "母猪皮", "二层"],
        "color_max": 5.0, "moisture_max": 13.0, "visc_drop_max": 6.0,
        "ph_min": 5.3, "ph_max": 6.3, "cond_max": 120.0,
        "trans_450_min": 80.0, "trans_620_min": 94.0,
        "black_max": 8.0, "fiber_max": 5.0,
        "peroxide_max": 0.0, "so2_max": 25.0, "batch_so2_max": 30.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.0, "batch_trans_450_min": 68.0,
    },
    "100PS": {
        "product_name": "食品添加剂 明胶",
        "bloom_target": 119.0, "bloom_min": 108.0, "bloom_max": 132.0,
        "visc_target": 2.38, "visc_min": 1.95, "visc_max": 2.65,
        "bloom_spread_max": 160.0,
        "allowed_sources": ["鲜皮", "鲜猪皮", "母猪皮", "鲜冻皮", "二层", "胶头"],
        "color_max": 5.5, "moisture_max": 13.0, "visc_drop_max": 8.0,
        "ph_min": 5.2, "ph_max": 6.4, "cond_max": 150.0,
        "trans_450_min": 75.0, "trans_620_min": 91.0,
        "black_max": 10.0, "fiber_max": 6.0,
        "peroxide_max": 0.0, "so2_max": 30.0, "batch_so2_max": 50.0, "chromium_max": 2.0,
        "batch_moisture_max": 14.5, "batch_trans_450_min": 60.0,
    },
}

SOURCE_CALIBRATION: Dict[str, Tuple[float, float]] = {
    "酸法牛皮": (1.000, 1.000),
    "酸碱法牛皮": (0.995, 1.012),
    "碱法牛皮": (0.992, 1.018),
    "鲜皮": (1.005, 0.985),
    "鲜猪皮": (1.005, 0.985),
    "母猪皮": (1.002, 0.990),
    "二层": (0.990, 0.980),
    "胶头": (0.988, 0.975),
}


@dataclass
class BatchItem:
    batch_id: str
    source: str
    category: str
    extraction_pass: str
    line_code: str
    bags: List[int]
    bags_raw: str
    stock_kg: int
    orig_weight_kg: int
    test_date: str
    age_days: float
    bloom: float
    viscosity: float
    viscosity_drop: float
    moisture: float
    ph: float
    color: float
    conductivity: float
    iph: float
    peroxide: Optional[float]
    so2: Optional[float]
    ash: Optional[float]
    chromium: Optional[float]
    so2_calc: float
    chromium_calc: float
    trans_450: float
    trans_620: float
    bacteria_str: str
    mold_str: str
    ecoli_str: str
    salmonella_str: str
    micro_status: str
    black_spots: float
    fibers: float
    impurity_raw: str
    remark: str = ""
    source_row: int = 0              # 源表格行号（用于重复批号精确定位）
    storage_unit_id: str = ""        # 库位/唯一库存单元ID（可选，用于区分同批号不同库位）
    bag_mismatch: bool = False
    bag_mismatch_note: str = ""
    is_reconstructed_demo: bool = False
    missing_safety_fields: List[str] = field(default_factory=list)
    imputed_fields: List[str] = field(default_factory=list)
    so2_source_header: str = ""
    so2_source_value: str = ""
    unit_cost_per_kg: Optional[float] = None
    unresolved_safety_readings: Dict[str, str] = field(default_factory=dict)

    expiry_date: str = ""
    odor: str = ""
    density: Optional[float] = None
    rotation_date_missing: bool = False

    @property
    def effective_so2(self) -> float:
        return self.so2 if self.so2 is not None else self.so2_calc

    @property
    def effective_chromium(self) -> float:
        return self.chromium if self.chromium is not None else self.chromium_calc


@dataclass
class BlendRequest:
    batch_no: str = "2611060"
    product_name: str = "食品添加剂 明胶"
    spec: str = "220BL"
    prod_date: str = "2026-11-10"
    pack_spec: str = "25kg/袋"
    target_weight_kg: int = 10000
    weight_overflow_kg: int = 50
    mesh_size: str = "8目"
    bag_type: str = "常规外袋"
    mix_hours: float = 1.0
    order_note: str = "入库10吨，混合，加拌1小时"

    # L1 成品核心质量目标与上下限
    bloom_target: float = 236.0
    bloom_min: float = 232.0
    bloom_max: float = 240.0
    visc_target: float = 2.80
    visc_min: float = 2.75
    visc_max: float = 2.85
    bloom_spread_max: float = 150.0

    # L2 成品次要理化与外观加权约束
    color_max: float = 4.5
    moisture_max: float = 12.5
    visc_drop_max: float = 5.0
    ph_min: float = 5.4
    ph_max: float = 6.2
    cond_max: float = 90.0
    trans_450_min: float = 85.0
    trans_620_min: float = 96.0
    black_max: float = 5.5
    fiber_max: float = 5.5
    so2_max: float = 15.0
    chromium_max: float = 2.0

    # L0 半成品逐批准入红线与范围
    allowed_sources: List[str] = field(default_factory=lambda: ["酸法牛皮"])
    peroxide_max: float = 0.0
    batch_so2_max: float = 30.0
    batch_moisture_max: float = 14.0
    batch_trans_450_min: float = 70.0
    allow_pending_micro: bool = True
    allow_unmeasured_safety: bool = True
    locked_batches: List[str] = field(default_factory=list)
    excluded_batches: List[str] = field(default_factory=list)

    # L3 车间工艺、拆包与用户排序偏好
    min_batches: int = 1
    max_weight_spread_kg: Optional[int] = None
    demo_share_max: float = 100.0
    max_batches: int = 7
    min_use_kg: int = DEFAULT_MIN_USE_KG
    allow_tail_full_clear: bool = False
    max_split_bags: int = 1
    min_split_kg: int = 20
    preferred_strategy: str = "balanced"
    use_calibration: bool = False
    recipe_only: bool = False
    disabled_quality: List[str] = field(default_factory=list)
    preferred_strategies: List[str] = field(default_factory=list)

    product_brief: Dict[str, Any] = field(default_factory=dict)
    attributes: Dict[str, Any] = field(default_factory=dict)
    workshop: Dict[str, Any] = field(default_factory=dict)
    style_profile: Dict[str, Any] = field(default_factory=dict)
    precision_targets: List[str] = field(default_factory=list)
    use_history_preference: bool = False

    # 审计元数据（不属于外部业务输入白名单）
    omitted_quality_bounds: List[str] = field(default_factory=list)
    auto_completed_fields: List[str] = field(default_factory=list)
    effective_field_sources: Dict[str, str] = field(default_factory=dict)
    parse_errors: List[str] = field(default_factory=list)
    unknown_spec_missing_core: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    def canonical_business_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        for meta_k in ("omitted_quality_bounds", "auto_completed_fields", "effective_field_sources", "parse_errors", "unknown_spec_missing_core"):
            d.pop(meta_k, None)
        for omitted in self.omitted_quality_bounds:
            d.pop(omitted, None)
        if self.preferred_strategy != "customer_priority" and not self.precision_targets:
            d.pop("precision_targets")
        if self.preferred_strategy != "customer_priority" and not self.use_history_preference:
            d.pop("use_history_preference")
        if self.recipe_only:
            for name in list(d):
                metric = name.removesuffix("_target").removesuffix("_min").removesuffix("_max")
                if metric in self.disabled_quality:
                    del d[name]
            for name in ("so2_max", "pack_spec", "mesh_size", "bag_type", "mix_hours", "prod_date", "order_note"):
                d.pop(name)
            spec_defaults = SPEC_KNOWLEDGE_BASE.get(self.spec, {})
            for name in ("peroxide_max", "chromium_max", "batch_so2_max", "batch_moisture_max",
                         "batch_trans_450_min", "allow_pending_micro", "allow_unmeasured_safety"):
                neutral = {"batch_moisture_max": 100., "batch_trans_450_min": 0.}
                if d[name] == neutral.get(name, spec_defaults.get(name, self.__dataclass_fields__[name].default)):
                    d.pop(name)
        else:
            d.pop("recipe_only")
        if not self.attributes and self.effective_field_sources.get("attributes")!="USER_EXPLICIT": d.pop("attributes",None)
        if not d["workshop"]: d.pop("workshop")
        if not d["product_brief"]:
            d.pop("product_brief")
        if not d["style_profile"]:
            d.pop("style_profile")
        if not d["disabled_quality"]:
            d.pop("disabled_quality")
        if not d["preferred_strategies"]:
            d.pop("preferred_strategies")
        return d


INTERNAL_META_FIELDS = {"omitted_quality_bounds", "auto_completed_fields", "effective_field_sources", "parse_errors", "unknown_spec_missing_core"}
ALLOWED_REQUEST_FIELDS = set(BlendRequest.__dataclass_fields__.keys()) - INTERNAL_META_FIELDS


def compute_inventory_snapshot_hash(pool: List[BatchItem]) -> str:
    payload = [asdict(batch) for batch in pool]
    for record in payload:
        if not record["odor"]: record.pop("odor")
        if record["density"] is None: record.pop("density")
        if not record["rotation_date_missing"]:
            record.pop("rotation_date_missing")
        if not record["expiry_date"]:
            record.pop("expiry_date")
        if record["unit_cost_per_kg"] is None:
            record.pop("unit_cost_per_kg")
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def compute_request_id(req: BlendRequest, snapshot_hash: str) -> str:
    raw = json.dumps(req.canonical_business_dict(), ensure_ascii=False, sort_keys=True, default=str) + "|" + snapshot_hash
    modes = req.preferred_strategies or [req.preferred_strategy]
    if ("historical_recipe" in modes or ("customer_priority" in modes and req.use_history_preference)) and isinstance(req.target_weight_kg, int):
        from .history_habits import history_profile
        raw += "|" + json.dumps(history_profile(req.spec, req.target_weight_kg), sort_keys=True)
    return "REQ-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()


# ============================================================================
# 2. 字段解析工具函数
# ============================================================================
def parse_batch_code(batch_id: str) -> Tuple[str, str]:
    s = str(batch_id).strip()
    m = re.match(r"^(\d{2})(\d{3,4})(\d{2})([A-Za-z]\d+.*)$", s)
    if m:
        pass_code = m.group(3)
        line_code = m.group(4)
        pass_map = {
            "10": "1道(头道)", "20": "2道", "30": "3道",
            "40": "4道", "50": "5道", "56": "5/6道(尾道)", "45": "4/5道",
        }
        return pass_map.get(pass_code, f"{pass_code}道"), line_code
    return "常规道次", "-"


def parse_sub_bags(
    raw_str: Any, stock_kg: float, allow_reconstruct: bool = False
) -> Tuple[List[int], bool, str]:
    if pd.notna(stock_kg) and (not math.isfinite(float(stock_kg)) or not float(stock_kg).is_integer()):
        return [], True, "当前模型按整数 kg 称量，结余必须是有限整数 kg"
    stock_int = int(float(stock_kg)) if pd.notna(stock_kg) and float(stock_kg) > 0 else 0
    if stock_int <= 0:
        return [], False, ""

    if pd.isna(raw_str) or not str(raw_str).strip():
        if allow_reconstruct:
            return [stock_int], False, "历史无袋明细按整批演示"
        return [stock_int], True, "缺少分别数量子袋明细，待仓库核验"

    bag_text = re.sub(r"(?<=\d)\s*(?:kg|公斤|千克)", "", str(raw_str).strip(), flags=re.I)
    parts = re.split(r"[+＋,，、;；/\s]+", bag_text)
    if not all(re.fullmatch(r"\d+(?:\.0+)?", part) and int(part.split(".")[0]) > 0 for part in parts):
        return [stock_int], True, "子袋需以分隔符列出每袋的正整数 kg，请核对原表"
    nums = [int(part.split(".")[0]) for part in parts]

    total_bags = sum(nums)
    if total_bags == stock_int:
        return nums, False, ""

    from itertools import combinations
    if len(nums) <= 12 and stock_int < total_bags:
        valid_subsets = set()
        for k in range(1, len(nums) + 1):
            for comb in combinations(nums, k):
                if sum(comb) == stock_int:
                    valid_subsets.add(tuple(sorted(comb, reverse=True)))
        if len(valid_subsets) == 1:
            target_multiset = list(next(iter(valid_subsets)))
            kept = []
            for w in nums:
                if w in target_multiset:
                    kept.append(w)
                    target_multiset.remove(w)
            return kept, False, "唯一剩余袋组合与结余一致"

    if allow_reconstruct:
        rem = stock_int
        kept_r: List[int] = []
        for w in reversed(nums):
            if rem <= 0:
                break
            take = min(w, rem)
            kept_r.append(take)
            rem -= take
        if rem > 0:
            kept_r.append(rem)
        return list(reversed([x for x in kept_r if x > 0])), False, "历史台账子袋重建"

    return [stock_int], True, f"子袋明细({raw_str}={total_bags}kg)与结余({stock_int}kg)不符，待仓库核对"


def parse_impurities(raw_str: Any) -> Tuple[Optional[float], Optional[float], str]:
    if pd.isna(raw_str) or not str(raw_str).strip():
        return None, None, "未检/待确认"
    s = str(raw_str).strip()
    m_b = re.search(r"(\d+(?:\.\d+)?)\s*黑", s)
    m_f = re.search(r"(\d+(?:\.\d+)?)\s*纤", s)
    if not m_b and not m_f and s in ("无", "0"):
        return 0.0, 0.0, s
    if not m_b and not m_f:
        return None, None, s
    b = float(m_b.group(1)) if m_b else 0.0
    f = float(m_f.group(1)) if m_f else 0.0
    return b, f, s


def _parse_micro_bound(val_str: str, default_limit: float) -> Tuple[str, Optional[float]]:
    s = val_str.strip().replace("＜", "<").replace("≤", "<=")
    if not s:
        return "UNMEASURED", None
    if any(tok in s for tok in ["阳性", "超标", "不合格"]):
        return "FAIL", float("inf")
    if any(tok in s for tok in ["△", "Δ", "复检"]):
        return "WARN_PENDING", None
    if any(tok in s for tok in ["待检", "未检", "待查", "待定", "待确认", "未知", "?"]):
        return "UNMEASURED", None
    if s in ("阴性", "合格"):
        return "OK", 0.0

    lt_bounds = [float(x) for x in re.findall(r"<\s*=?\s*(\d+(?:\.\d+)?)", s)]
    no_lt = re.sub(r"<\s*=?\s*\d+(?:\.\d+)?", " ", s)
    measured_nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", no_lt)]
    leftover = re.sub(r"\d+(?:\.\d+)?", " ", no_lt)
    leftover = re.sub(r"(酵母|霉菌|菌落|个/g|cfu/g|CFU/g|/g|,|，|;|；|\s)+", "", leftover)
    if leftover:
        return "UNMEASURED", None

    if not lt_bounds and not measured_nums:
        return "UNMEASURED", None

    if measured_nums and max(measured_nums) > default_limit:
        return "FAIL", max(measured_nums)
    if lt_bounds and max(lt_bounds) > default_limit:
        return "UNMEASURED", max(lt_bounds)

    eff_val = max(measured_nums) if measured_nums else 0.0
    return "OK", eff_val


def evaluate_micro_status(
    bacteria: Any, mold: Any, ecoli: Any, salmonella: Any, misc: Any = "",
    bacteria_limit: float = 1000.0, mold_limit: float = 100.0,
) -> str:
    def _clean(v: Any) -> str:
        if v is None or (isinstance(v, float) and math.isnan(v)) or pd.isna(v):
            return ""
        s = str(v).strip()
        return "" if s.lower() == "nan" else s

    b_s, m_s, e_s, s_s, x_s = _clean(bacteria), _clean(mold), _clean(ecoli), _clean(salmonella), _clean(misc)
    joined = " ".join([b_s, m_s, e_s, s_s, x_s])

    if any(tok in joined for tok in ["阳性", "超标", "不合格"]):
        return "FAIL"
    for pathogen in (e_s, s_s):
        if ("检出" in pathogen and "未检出" not in pathogen) or pathogen in ("+", "阳性"):
            return "FAIL"

    b_state, _ = _parse_micro_bound(b_s, bacteria_limit)
    m_state, _ = _parse_micro_bound(m_s, mold_limit)
    if b_state == "FAIL" or m_state == "FAIL":
        return "FAIL"

    if "△" in joined or "Δ" in joined or b_state == "WARN_PENDING" or m_state == "WARN_PENDING":
        return "WARN_PENDING"

    if any(tok in x_s for tok in ["待检", "未检", "待确认"]):
        return "UNMEASURED"

    if b_state != "OK" or m_state != "OK":
        return "UNMEASURED"

    if e_s not in ("未检出", "阴性") or s_s not in ("未检出", "阴性"):
        return "UNMEASURED"

    return "PASS"


def infer_category(source: str) -> str:
    s = str(source)
    if "牛" in s:
        return "牛皮"
    if any(k in s for k in ["猪", "鲜皮", "鲜冻皮", "二层", "胶头", "毛皮"]):
        return "猪皮"
    return "其他"


def _to_float(val: Any) -> Optional[float]:
    if val is None or pd.isna(val):
        return None
    s = str(val).strip()
    if not s or s.lower() == "nan" or s in ("-", "—", "无", "未检出", "未检/待确认", "待检", "△", "Δ"):
        return None
    try:
        v = float(s)
        return v if math.isfinite(v) else None
    except ValueError:
        return None


def _to_date_str(val: Any, fallback: str = "2026-11-06") -> str:
    if val is None or pd.isna(val):
        return fallback
    if isinstance(val, (dt.datetime, dt.date, pd.Timestamp)):
        return pd.Timestamp(val).strftime("%Y-%m-%d")
    s = str(val).strip()
    if s.isdigit() and 40000 <= int(s) <= 60000:
        base = dt.date(1899, 12, 30) + dt.timedelta(days=int(s))
        return base.strftime("%Y-%m-%d")
    ts = pd.to_datetime(s, errors="coerce")
    if pd.notna(ts):
        return ts.strftime("%Y-%m-%d")
    return fallback


# ============================================================================
# 3. 库存表解析与源行号记录
# ============================================================================
def parse_inventory_dataframe(
    df_raw: pd.DataFrame,
    default_category: str = "牛皮",
    is_reconstructed_demo: bool = False,
    *,
    use_positional_fallbacks: bool = True,
) -> List[BatchItem]:
    df = df_raw.copy()
    row_offset = 2  # Excel 表头后起始行号估计
    if use_positional_fallbacks and "结余数量" not in [str(c).strip() for c in df.columns]:
        for r_idx in range(min(3, len(df))):
            row_vals = [str(v).strip() for v in df.iloc[r_idx].values]
            if "结余数量" in row_vals or "批  号" in row_vals or "批号" in row_vals:
                df.columns = [str(v).strip() if pd.notna(v) else f"col_{k}" for k, v in enumerate(df.iloc[r_idx].values)]
                df = df.iloc[r_idx + 1:].reset_index(drop=True)
                row_offset = r_idx + 3
                break

    col_names = [str(c).strip() for c in df.columns]

    def find_col(keywords: List[str], fallback_idx: Optional[int] = None) -> Optional[int]:
        for idx, cname in enumerate(col_names):
            cname_clean = re.sub(r"\s+", "", cname)
            for kw in keywords:
                if kw in cname_clean:
                    return idx
        return fallback_idx if use_positional_fallbacks and fallback_idx is not None and fallback_idx < len(col_names) else None

    c_stock = find_col(["结余数量", "可用库存"], 0)
    c_id = find_col(["批号"], 1)
    c_source = find_col(["皮种", "原料类型"], 2)
    c_bags = find_col(["分别数量", "子袋明细"], 3)
    c_date = find_col(["检验日期", "入库日期"], 4)
    c_expiry = find_col(["到期日", "有效期至"])
    c_orig_w = find_col(["重量kg", "原始重量", "总重"], 5)
    c_color = find_col(["色泽"], 7)
    c_bloom = find_col(["冻力", "Bloom"], 8)
    c_visc = find_col(["勃氏粘度", "粘度mPa"], 10)
    c_vdrop = find_col(["粘度下降"], 12)
    c_density = find_col(["密度"])
    c_moist = find_col(["水份", "水分", "干燥失重"], 14)
    c_ph = find_col(["PH", "pH"], 15)
    c_cond = find_col(["电导率"], 16)
    c_iph = find_col(["等电点", "IpH", "IPH"], 17)
    c_perox = find_col(["过氧化物"], 18)
    c_so2 = find_col(["二氧化硫"], 19)
    so2_header = col_names[c_so2] if c_so2 is not None else ""
    so2_is_ppm = bool(re.search(r"ppm|mg\s*/\s*kg", so2_header, re.I))
    c_so2_original_header = find_col(["原始检验列名"])
    c_so2_original_value = find_col(["原始检验值（单位待核）"])
    c_ash = find_col(["灰分"], 20)
    c_cr = find_col(["铬"], 21)
    c_tr1 = find_col(["透光率450","透射比450","450nm透射比","450nm透光率","透光率"], 22) if use_positional_fallbacks else find_col(["透光率450","透射比450","450nm透射比","450nm透光率"])
    c_tr2 = find_col(["透光率620","透射比620","620nm透射比","620nm透光率"])
    if use_positional_fallbacks and c_tr2 is None and c_tr1 is not None and c_tr1 + 1 < len(col_names):
        next_c = col_names[c_tr1 + 1]
        if "Unnamed" in next_c or "col_" in next_c or next_c == "" or "620" in next_c or "透光" in next_c:
            c_tr2 = c_tr1 + 1

    c_bact = find_col(["细菌总数","菌落总数"])
    c_mold = find_col(["霉菌"])
    c_ecoli = find_col(["大肠杆菌","大肠埃希菌"])
    c_salm = find_col(["沙门氏菌"])
    c_misc = find_col(["杂菌"])
    c_imp = find_col(["杂质"])
    c_odor=find_col(["气味","气味判定"])
    c_rem = find_col(["备注"])
    c_demo_flag = find_col(["演示重建标记"])
    price_names = {"单价(元/kg)", "单价（元/kg）", "单价元/kg", "unit_cost_per_kg"}
    c_price = next((i for i, name in enumerate(col_names) if re.sub(r"\s+", "", name).lower() in price_names), None)
    c_unit_id = find_col(["库位编码", "库存单元ID", "storage_unit_id"])

    raw_records: List[Dict[str, Any]] = []
    for df_i, row in df.iterrows():
        bid = row.iloc[c_id] if c_id is not None else None
        if pd.isna(bid) or not str(bid).strip() or str(bid).strip() in ("批号", "批  号", "nan"):
            continue
        bloom = _to_float(row.iloc[c_bloom]) if c_bloom is not None else None
        visc = _to_float(row.iloc[c_visc]) if c_visc is not None else None
        if bloom is None or visc is None or bloom <= 0 or visc <= 0:
            continue

        row_is_demo = is_reconstructed_demo
        if c_demo_flag is not None and pd.notna(row.iloc[c_demo_flag]):
            if str(row.iloc[c_demo_flag]).strip() in ("是", "True", "true", "1", "历史重建"):
                row_is_demo = True

        stock_val = _to_float(row.iloc[c_stock]) if c_stock is not None else None
        orig_w_val = _to_float(row.iloc[c_orig_w]) if c_orig_w is not None else None
        if stock_val is None or stock_val <= 0:
            continue

        bags_raw = str(row.iloc[c_bags]).strip() if (c_bags is not None and pd.notna(row.iloc[c_bags])) else ""
        bags, bag_mismatch, bag_note = parse_sub_bags(bags_raw, stock_val, allow_reconstruct=row_is_demo)
        if not bags:
            continue

        src = str(row.iloc[c_source]).strip() if (c_source is not None and pd.notna(row.iloc[c_source])) else (
            "酸法牛皮" if default_category == "牛皮" else "鲜皮"
        )
        imp_val = row.iloc[c_imp] if c_imp is not None else None
        b_spot, f_spot, imp_str = parse_impurities(imp_val)

        def _raw_txt(col_i: Optional[int]) -> str:
            if col_i is None or pd.isna(row.iloc[col_i]):
                return ""
            s = str(row.iloc[col_i]).strip()
            return "" if s in ("nan", "未检/待确认") else s

        unresolved = {}
        for key, col in (("peroxide", c_perox), ("chromium", c_cr), ("so2", c_so2 if so2_is_ppm else None)):
            raw = _raw_txt(col)
            if raw and _to_float(raw) is None and raw not in ("-", "—", "无", "未检出", "待检", "△", "Δ", "未检", "待确认"):
                unresolved[key] = raw

        expiry = ""
        if _raw_txt(c_expiry):
            try:
                expiry = pd.Timestamp(_raw_txt(c_expiry)).date().isoformat()
            except (ValueError, TypeError, OverflowError):
                raise ValueError(f"库存第 {int(df_i)+row_offset} 行的到期日期无效。") from None
        price = None
        if _raw_txt(c_price):
            try:
                price = float(_raw_txt(c_price))
                if not math.isfinite(price) or price < 0:
                    raise ValueError
            except ValueError:
                raise ValueError(f"库存第 {int(df_i)+row_offset} 行的单价须填写非负元/kg，未知可留空。") from None
        raw_records.append({
            "unit_cost_per_kg": price, "expiry_date": expiry,
            "rotation_date_missing": not _to_date_str(row.iloc[c_date] if c_date is not None else None, ""),
            "source_row": int(df_i) + row_offset,
            "storage_unit_id": _raw_txt(c_unit_id),
            "batch_id": str(bid).strip(),
            "source": src,
            "bags": bags,
            "bags_raw": bags_raw if bags_raw else "未填子袋明细",
            "bag_mismatch": bag_mismatch,
            "bag_mismatch_note": bag_note,
            "is_reconstructed_demo": row_is_demo,
            "stock_kg": int(round(stock_val)),
            "orig_weight_kg": int(round(orig_w_val)) if orig_w_val else int(round(stock_val)),
            "test_date": _to_date_str(row.iloc[c_date] if c_date is not None else None),
            "bloom": bloom,
            "viscosity": visc,
            "viscosity_drop": _to_float(row.iloc[c_vdrop]) if c_vdrop is not None else None,
            "density": _to_float(row.iloc[c_density]) if c_density is not None else None,
            "moisture": _to_float(row.iloc[c_moist]) if c_moist is not None else None,
            "ph": _to_float(row.iloc[c_ph]) if c_ph is not None else None,
            "color": _to_float(row.iloc[c_color]) if c_color is not None else None,
            "conductivity": _to_float(row.iloc[c_cond]) if c_cond is not None else None,
            "iph": _to_float(row.iloc[c_iph]) if c_iph is not None else None,
            "peroxide": _to_float(row.iloc[c_perox]) if c_perox is not None else None,
            "so2": _to_float(row.iloc[c_so2]) if so2_is_ppm else None,
            "so2_source_header": _raw_txt(c_so2_original_header) or so2_header,
            "so2_source_value": _raw_txt(c_so2_original_value) or _raw_txt(c_so2),
            "unresolved_safety_readings": unresolved,
            "ash": _to_float(row.iloc[c_ash]) if c_ash is not None else None,
            "chromium": _to_float(row.iloc[c_cr]) if c_cr is not None else None,
            "trans_450": _to_float(row.iloc[c_tr1]) if c_tr1 is not None else None,
            "trans_620": _to_float(row.iloc[c_tr2]) if c_tr2 is not None else None,
            "bacteria_str": _raw_txt(c_bact),
            "mold_str": _raw_txt(c_mold),
            "ecoli_str": _raw_txt(c_ecoli),
            "salmonella_str": _raw_txt(c_salm),
            "misc_str": _raw_txt(c_misc),
            "black_spots": b_spot,
            "fibers": f_spot,
            "impurity_raw": imp_str,
            "odor": _raw_txt(c_odor),
            "remark": _raw_txt(c_rem),
        })

    if not raw_records:
        return []

    def q_fill(field_name: str, q: float, default_v: float) -> float:
        vals = [r[field_name] for r in raw_records if r[field_name] is not None]
        return float(np.percentile(vals, q)) if vals else default_v

    defaults = {
        "viscosity_drop": q_fill("viscosity_drop", 75, 2.5),
        "moisture": q_fill("moisture", 75, 11.5),
        "ph": q_fill("ph", 50, 5.8),
        "color": q_fill("color", 75, 4.5),
        "conductivity": q_fill("conductivity", 75, 60.0),
        "iph": q_fill("iph", 50, 5.8),
        "trans_450": q_fill("trans_450", 25, 84.0),
        "trans_620": q_fill("trans_620", 25, 96.0),
        "black_spots": q_fill("black_spots", 75, 5.0),
        "fibers": q_fill("fibers", 75, 4.0),
    }
    so2_q75 = q_fill("so2", 75, 6.0)
    cr_q75 = q_fill("chromium", 75, 0.35)

    dates = [pd.Timestamp(r["test_date"]) for r in raw_records]
    ref_date = max(dates) if dates else pd.Timestamp("2026-11-09")

    items: List[BatchItem] = []
    for r in raw_records:
        imputed: List[str] = []
        missing_safety: List[str] = []

        for k, dv in defaults.items():
            if r[k] is None:
                r[k] = round(dv, 2)
                imputed.append(k)

        if r["peroxide"] is None:
            missing_safety.append("过氧化物")
        if r["so2"] is None:
            missing_safety.append("二氧化硫（原列单位或测值待核为 ppm 或 mg/kg）" if r["so2_source_value"] else "二氧化硫")
        if r["chromium"] is None:
            missing_safety.append("铬")

        micro_st = evaluate_micro_status(
            r["bacteria_str"], r["mold_str"], r["ecoli_str"], r["salmonella_str"], r["misc_str"]
        )
        if micro_st == "UNMEASURED":
            missing_safety.append("微生物")

        ext_pass, line_code = parse_batch_code(r["batch_id"])
        age = max(0.0, float((ref_date - pd.Timestamp(r["test_date"])).days))

        items.append(BatchItem(
            batch_id=r["batch_id"],
            source=r["source"],
            category=infer_category(r["source"]),
            extraction_pass=ext_pass,
            line_code=line_code,
            bags=r["bags"],
            bags_raw=r["bags_raw"],
            stock_kg=r["stock_kg"],
            orig_weight_kg=r["orig_weight_kg"],
            odor=r["odor"], density=r["density"], test_date=r["test_date"],
            age_days=age,
            bloom=float(r["bloom"]),
            viscosity=float(r["viscosity"]),
            viscosity_drop=float(r["viscosity_drop"]),
            moisture=float(r["moisture"]),
            ph=float(r["ph"]),
            color=float(r["color"]),
            conductivity=float(r["conductivity"]),
            iph=float(r["iph"]),
            peroxide=r["peroxide"],
            so2=r["so2"],
            ash=r["ash"],
            chromium=r["chromium"],
            so2_calc=float(r["so2"]) if r["so2"] is not None else round(so2_q75, 2),
            chromium_calc=float(r["chromium"]) if r["chromium"] is not None else round(cr_q75, 3),
            trans_450=float(r["trans_450"]),
            trans_620=float(r["trans_620"]),
            bacteria_str=r["bacteria_str"] if r["bacteria_str"] else "未检/待确认",
            mold_str=r["mold_str"] if r["mold_str"] else "未检/待确认",
            ecoli_str=r["ecoli_str"] if r["ecoli_str"] else "未检/待确认",
            salmonella_str=r["salmonella_str"] if r["salmonella_str"] else "未检/待确认",
            micro_status=micro_st,
            black_spots=float(r["black_spots"]),
            fibers=float(r["fibers"]),
            impurity_raw=r["impurity_raw"],
            remark=r["remark"],
            source_row=r["source_row"],
            storage_unit_id=r["storage_unit_id"],
            bag_mismatch=r["bag_mismatch"],
            bag_mismatch_note=r["bag_mismatch_note"],
            is_reconstructed_demo=r["is_reconstructed_demo"],
            unit_cost_per_kg=r["unit_cost_per_kg"], expiry_date=r["expiry_date"], rotation_date_missing=r["rotation_date_missing"],
            so2_source_header=r["so2_source_header"], so2_source_value=r["so2_source_value"],
            unresolved_safety_readings=r["unresolved_safety_readings"],
            missing_safety_fields=missing_safety,
            imputed_fields=imputed,
        ))
    return items


# ============================================================================
# 4. 严格白名单参数合成与来源审计
# ============================================================================
CORE_UNKNOWN_SPEC_REQUIRED = ("bloom_min", "bloom_max", "bloom_target", "visc_min", "visc_max", "visc_target")
STRATEGY_LABELS = {
    "customer_priority": "按客户优先级",
    "historical_recipe": "参考历史配料习惯",
    "feasible_only": "仅满足已启用条件",
    "uniform_weights": "各批投料重量尽量一致",
    "compact_batch": "尽量少用批次",
    "min_sources": "尽量少用原料种类",
    "balanced": "贴近冻力与粘度目标",
    "min_bloom_error": "优先贴近冻力目标",
    "min_visc_error": "优先贴近粘度目标",
    "min_overweight": "最少超投重量",
    "fifo_tail": "优先消耗旧料和尾料",
    "min_partial_batches": "尽量减少领后有余量的批次",
    "min_pieces": "尽量减少领用件数",
    "min_split": "尽量少拆袋",
    "min_split_weight": "最少拆零重量",
}
OPTIONAL_QUALITY = ("bloom", "visc", "bloom_spread", "trans_450", "trans_620", "color", "moisture", "black", "fiber", "ph", "cond", "visc_drop")
VALID_STRATEGIES = tuple(STRATEGY_LABELS)


def strategy_validation_errors(req: BlendRequest) -> List[str]:
    from .style_profile import validate_style
    from .product_requirements import brief_errors
    errors = validate_style(req) + brief_errors(req.product_brief)
    if not isinstance(req.disabled_quality, list) or any(q not in OPTIONAL_QUALITY for q in req.disabled_quality):
        errors.append("停用列表包含未知质量指标。")
    elif any(f"min_{q}_error" in (req.preferred_strategies or [req.preferred_strategy]) for q in req.disabled_quality):
        errors.append("单项质量优化策略需要启用对应指标。")
    if isinstance(req.preferred_strategies, list) and "historical_recipe" in (req.preferred_strategies or [req.preferred_strategy]):
        from .history_habits import history_profile
        if history_profile(req.spec, req.target_weight_kg) is None:
            errors.append("此规格和订单重量没有可用的历史配料样本，请选择其他策略。")
    if any(q not in ("bloom", "visc") or q in req.disabled_quality for q in req.precision_targets):
        errors.append("精度目标需要选择已启用的冻力或粘度。")
    if req.preferred_strategy not in VALID_STRATEGIES:
        errors.append(
            f"偏好策略 `preferred_strategy` 值 `{req.preferred_strategy}` 非法，允许值为 {list(VALID_STRATEGIES)}。"
        )
    if not isinstance(req.preferred_strategies, list):
        errors.append("求解策略 `preferred_strategies` 必须是列表。")
    elif any(strategy not in VALID_STRATEGIES for strategy in req.preferred_strategies):
        errors.append(f"求解策略 `preferred_strategies` 包含未知策略，允许值为 {list(VALID_STRATEGIES)}。")
    return errors


def apply_spec_defaults(partial_params: Dict[str, Any], strict_whitelist: bool = True, *, omitted_quality_bounds=None) -> BlendRequest:
    """
    带严格字段白名单的参数合成器：
    - 若传入未识别或拼写错误的字段名（如 `max_spilt_bags`），立即记入 `parse_errors` 并提示近似字段，绝不静默忽略回退默认值！
    - 记录每个有效字段的取值来源 (`USER_EXPLICIT` / `SPEC_DEFAULT:<spec>` / `SYSTEM_DEFAULT`)。
    """
    parse_errors: List[str] = []

    if strict_whitelist:
        for k in partial_params.keys():
            if k in INTERNAL_META_FIELDS:
                continue
            if k not in ALLOWED_REQUEST_FIELDS:
                close = difflib.get_close_matches(str(k), sorted(ALLOWED_REQUEST_FIELDS), n=2, cutoff=0.6)
                hint = f"（近似合法字段：{close}）" if close else ""
                parse_errors.append(
                    f"请求包含未识别或拼写错误的字段 `{k}`{hint}，系统拒绝静默回退默认值，请修正字段名。"
                )

    spec_raw = partial_params.get("spec", "220BL")
    spec = str(spec_raw).strip() if (spec_raw is not None and str(spec_raw).strip()) else "220BL"
    is_known_spec = spec in SPEC_KNOWLEDGE_BASE
    kb = SPEC_KNOWLEDGE_BASE.get(spec, {})
    req = BlendRequest(spec=spec)
    auto_filled: List[str] = []
    sources_map: Dict[str, str] = {}

    for fname in ALLOWED_REQUEST_FIELDS:
        sources_map[fname] = "SYSTEM_DEFAULT"

    if is_known_spec:
        for k, v in kb.items():
            if hasattr(req, k):
                setattr(req, k, list(v) if isinstance(v, list) else v)
                sources_map[k] = f"SPEC_DEFAULT:{spec}"
    elif not (spec == "客户自定" and partial_params.get("recipe_only") is True):
        missing_core = [
            f for f in CORE_UNKNOWN_SPEC_REQUIRED
            if partial_params.get(f) is None or (isinstance(partial_params.get(f), str) and not str(partial_params.get(f)).strip())
        ]
        if missing_core:
            req.unknown_spec_missing_core = True
            parse_errors.append(
                f"未知产品规格 `{spec}`（不在内置规格库 {list(SPEC_KNOWLEDGE_BASE.keys())} 中），且缺失必填核心参数 {missing_core}，禁止冒用其他规格默认模板。"
            )

    for field_name in ALLOWED_REQUEST_FIELDS:
        if field_name not in partial_params:
            if is_known_spec and field_name in kb:
                auto_filled.append(field_name)
            continue

        user_val = partial_params[field_name]
        if isinstance(user_val, float) and (math.isnan(user_val) or math.isinf(user_val)):
            cur_default = getattr(req, field_name)
            if isinstance(cur_default, (int, float)) and not isinstance(cur_default, bool):
                parse_errors.append(f"输入参数 `{field_name}` 为非法浮点值 ({user_val})。")
                if isinstance(cur_default, float):
                    setattr(req, field_name, user_val)
                continue

        if user_val is None or (isinstance(user_val, str) and user_val.strip() == ""):
            if is_known_spec and field_name in kb:
                auto_filled.append(field_name)
            continue

        cur_default = getattr(req, field_name)
        try:
            if isinstance(cur_default, bool):
                token = str(user_val).strip().lower()
                if token not in {"true", "1", "是", "yes", "允许", "开启", "false", "0", "否", "no", "禁止", "关闭"}:
                    raise ValueError("需要显式的布尔值")
                setattr(req, field_name, token in {"true", "1", "是", "yes", "允许", "开启"})
            elif isinstance(cur_default, int) or field_name == "max_weight_spread_kg":
                fv = float(user_val)
                if isinstance(user_val, bool) or not math.isfinite(fv) or not fv.is_integer():
                    raise ValueError("需要有限整数")
                setattr(req, field_name, int(fv))
            elif isinstance(cur_default, float):
                if isinstance(user_val, bool):
                    raise ValueError("需要数值")
                fv = float(user_val)
                setattr(req, field_name, fv)
                if not math.isfinite(fv):
                    parse_errors.append(f"数值参数 `{field_name}` 包含非有限数值 ({user_val})。")
            elif isinstance(cur_default, dict):
                import json
                parsed = json.loads(user_val) if isinstance(user_val, str) else user_val
                if not isinstance(parsed, dict):
                    raise ValueError("需要对象")
                setattr(req, field_name, parsed)
            elif isinstance(cur_default, list):
                if isinstance(user_val, list):
                    setattr(req, field_name, [str(x).strip() for x in user_val if str(x).strip()])
                else:
                    parts = [x.strip() for x in re.split(r"[,，;；/、\s]+", str(user_val)) if x.strip()]
                    setattr(req, field_name, parts)
            else:
                setattr(req, field_name, str(user_val).strip())
            sources_map[field_name] = "USER_EXPLICIT"
        except (ValueError, TypeError) as exc:
            parse_errors.append(f"参数 `{field_name}` 格式无法解析 ({user_val!r}): {exc}")

    if req.style_profile and (req.style_profile.get("objectives") or req.style_profile.get("preferred_storage_units")) and "preferred_strategy" not in partial_params:
        req.preferred_strategy = "customer_priority"
    req.omitted_quality_bounds = list(omitted_quality_bounds or [])
    parse_errors.extend(strategy_validation_errors(req))

    req.auto_completed_fields = auto_filled
    req.effective_field_sources = sources_map
    req.parse_errors = parse_errors
    return req


def assemble_web_request(base_req_dict: Dict[str, Any], ui_overrides: Dict[str, Any]) -> BlendRequest:
    orig_sources = dict(base_req_dict.get("effective_field_sources", {}))
    orig_auto = list(base_req_dict.get("auto_completed_fields", []))
    merged = {k: v for k, v in base_req_dict.items() if k not in INTERNAL_META_FIELDS}
    changed_keys = {k for k, v in ui_overrides.items() if merged.get(k) != v}
    merged.update(ui_overrides)
    req = apply_spec_defaults(merged, strict_whitelist=True)
    if orig_sources:
        for k, src_val in orig_sources.items():
            if k not in changed_keys:
                req.effective_field_sources[k] = src_val
        req.auto_completed_fields = [k for k in orig_auto if k not in changed_keys]
    return req


def load_inventory_pool(file: BinaryIO, *, checks: Optional[List[str]] = None) -> List[BatchItem]:
    """Load only the first worksheet from a user-uploaded .xlsx."""
    completed = checks if checks is not None else []
    with pd.ExcelFile(file, engine="openpyxl") as workbook:
        completed.append("Excel 工作簿可读取")
        sheet = workbook.sheet_names[0]
        table = pd.read_excel(workbook, sheet_name=0, dtype=object)
    completed.append(f"已读取第一张工作表「{sheet}」")
    return load_inventory_table(table, completed)


def inventory_columns(headers):
    columns = {re.sub(r"\s+", "", str(column)).casefold(): column for column in headers}
    required = {
        "结余数量": ("结余数量", "可用库存"),
        "批号": ("批号",),
        "皮种": ("皮种", "原料类型"),
        "分别数量": ("分别数量", "子袋明细"),
        "冻力": ("冻力bloomg", "冻力bloom", "冻力g", "冻力", "bloom", "bloomg"),
        "勃氏粘度": ("勃氏粘度mpa.s", "勃氏粘度mpa·s", "勃氏粘度", "粘度mpa.s", "粘度mpa·s", "粘度mpa", "粘度"),
    }
    matched = {
        name: next((columns[alias] for alias in aliases if alias in columns), None)
        for name, aliases in required.items()
    }
    missing = [name for name, column in matched.items() if column is None]
    if missing:
        raise ValueError("第一张工作表缺少库存必要列：" + "、".join(missing))

    return matched


def load_inventory_table(table, completed):
    matched = inventory_columns(table.columns)
    completed.append("六项必需列齐全：批号、皮种、结余数量、分别数量、冻力、勃氏粘度")
    core = list(matched.values())
    names = ("结余数量", "批号", "皮种", "分别数量", "冻力Bloom g", "勃氏粘度 mPa.s")
    # Prefer the identified source columns even if a workbook puts calculated columns first.
    normalized = table.loc[:, core + [column for column in table.columns if column not in core]]
    normalized = normalized.rename(columns=dict(zip(core, names)))
    pool = parse_inventory_dataframe(normalized, use_positional_fallbacks=False)
    if not pool:
        raise ValueError("未读取到可用库存。请检查批号、结余数量、子袋重量、冻力和勃氏粘度。")

    parsed_rows = {batch.source_row for batch in pool}
    stock_col, id_col, source_col = (matched[name] for name in ("结余数量", "批号", "皮种"))
    invalid_rows = []
    for index, row in table.iterrows():
        excel_row = index + 2
        stock = _to_float(row[stock_col])
        has_batch = pd.notna(row[id_col]) and str(row[id_col]).strip()
        has_source = pd.notna(row[source_col]) and str(row[source_col]).strip()
        if (has_batch and stock is None) or (stock is not None and stock > 0 and (excel_row not in parsed_rows or not has_source)):
            invalid_rows.append(excel_row)
    if invalid_rows:
        line_list = "、".join(map(str, invalid_rows[:8]))
        more = f"等 {len(invalid_rows)} 行" if len(invalid_rows) > 8 else "行"
        raise ValueError(f"库存表第 {line_list} {more}数据不完整。请在 Excel 中检查批号、皮种、重量和质量指标后重新上传。")
    completed.append(f"已解析 {len(pool)} 行正结余库存，批号、皮种及正值冻力和粘度已检查")
    completed.append("已逐批核对袋重与结余，结果见库存预览")
    return pool


def load_excel_input(
    filepath: str, demo_reconstruct_historical: bool = False
) -> Tuple[BlendRequest, List[BatchItem], Optional[Dict[str, Any]]]:
    params_dict: Dict[str, Any] = {}
    benchmark: Optional[Dict[str, Any]] = None

    with pd.ExcelFile(filepath) as xls:
        if len(xls.sheet_names) == 1 and not demo_reconstruct_historical and xls.sheet_names[0] not in ("猪皮", "牛皮"):
            return apply_spec_defaults({"spec": "220BL"}), load_inventory_pool(filepath), None
        if "1_订单与约束参数" in xls.sheet_names:
            df_p = pd.read_excel(xls, sheet_name="1_订单与约束参数")
            key_col, val_col = 0, 1
            for idx, c in enumerate(df_p.columns):
                cs = str(c).strip()
                if "参数键" in cs or "字段编码" in cs or cs == "key":
                    key_col = idx
                elif "设定值" in cs or "参数值" in cs or cs == "value":
                    val_col = idx
            for _, row in df_p.iterrows():
                k = row.iloc[key_col]
                v = row.iloc[val_col]
                if pd.notna(k) and str(k).strip():
                    params_dict[str(k).strip()] = None if pd.isna(v) else v

        req = apply_spec_defaults(params_dict, strict_whitelist=True)

        if INVENTORY_POOL_SHEET in xls.sheet_names:
            df_inv = pd.read_excel(xls, sheet_name=INVENTORY_POOL_SHEET)
            pool = parse_inventory_dataframe(df_inv)
        elif "牛皮" in xls.sheet_names or "猪皮" in xls.sheet_names:
            pool = []
            for s_name, cat in [("牛皮", "牛皮"), ("猪皮", "猪皮")]:
                if s_name in xls.sheet_names:
                    df_sh = pd.read_excel(xls, sheet_name=s_name, header=1)
                    if demo_reconstruct_historical:
                        df_sh = df_sh.tail(150).copy()
                        df_sh.iloc[:, 0] = df_sh.iloc[:, 5]
                        pool.extend(parse_inventory_dataframe(df_sh, default_category=cat, is_reconstructed_demo=True))
                    else:
                        pool.extend(parse_inventory_dataframe(df_sh, default_category=cat, is_reconstructed_demo=False))
        else:
            df_inv = pd.read_excel(xls, sheet_name=xls.sheet_names[0])
            pool = parse_inventory_dataframe(df_inv)

        if "3_人工基准方案" in xls.sheet_names:
            df_bm = pd.read_excel(xls, sheet_name="3_人工基准方案")
            bm_rows = []
            for _, row in df_bm.iterrows():
                if pd.notna(row.iloc[0]) and pd.notna(row.iloc[1]):
                    bm_rows.append({
                        "batch_id": str(row.iloc[0]).strip(),
                        "used_kg": int(round(float(row.iloc[1]))),
                        "pieces": int(round(float(row.iloc[2]))) if len(row) > 2 and pd.notna(row.iloc[2]) else 1,
                        "bloom": float(row.iloc[3]) if len(row) > 3 and pd.notna(row.iloc[3]) else 0.0,
                        "viscosity": float(row.iloc[4]) if len(row) > 4 and pd.notna(row.iloc[4]) else 0.0,
                        "remark": str(row.iloc[5]).strip() if len(row) > 5 and pd.notna(row.iloc[5]) else "",
                    })
            if bm_rows:
                tot_w = sum(r["used_kg"] for r in bm_rows)
                benchmark = {
                    "name": "现场人工实操方案 (2611060)",
                    "items": bm_rows,
                    "total_kg": tot_w,
                    "weighted_bloom": round(sum(r["used_kg"] * r["bloom"] for r in bm_rows) / tot_w, 2),
                    "weighted_visc": round(sum(r["used_kg"] * r["viscosity"] for r in bm_rows) / tot_w, 4),
                    "batch_count": len(bm_rows),
                    "split_bags": sum(1 for r in bm_rows if "（" in r["remark"] or "(" in r["remark"]),
                    "bloom_spread": round(max(r["bloom"] for r in bm_rows) - min(r["bloom"] for r in bm_rows), 1),
                }

    return req, pool, benchmark
