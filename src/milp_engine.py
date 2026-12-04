"""
核心四阶段子袋级精确 MILP 求解引擎 (Agent 调用契约与生产防呆完备版)
--------------------------------------------------------------------------------
新增生产级防呆与 Agent 契约能力：
1. 库存重复记录硬阻断 (`DUPLICATE_INVENTORY_BATCH_ID`)：同一 `batch_id`（且无独立 `storage_unit_id`）重复出现时，
   返回重复批号与全部源表行号，直接阻断求解与签发，严防同一物理吨袋被重复扣减两次。
2. 物理袋级死区无解独立状态 (`INFEASIBLE_HARD_PHYSICAL`)：当严格模型已证无解且放宽全部 L1~L3 约束仍无诊断配方
   （例如 1 袋 300kg 要求精确 290kg 且最小拆取/余料 20kg 落在 280..300kg 死区）时，不再返回空 `INFEASIBLE_ELASTIC`，
   而是输出明确物理冲突根因与核查袋重/调整公差动作指引。
3. 结构化版本契约 (`schema_version="1.1.0"`, `request_id`, `inventory_snapshot_hash`, `solution_id`,
   `disposition_status`, `search_completeness`) 与严格方案选择核验 (`resolve_selected_solution`)。
4. 支持用户意图排序偏好 (`preferred_strategy`: `balanced` / `min_split` / `fifo_tail`)，自动输出备选差异对照。
"""
from __future__ import annotations

import copy
import json
import hashlib
import math
import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from . import workshop, attributes
import highspy
import numpy as np

from .history_habits import history_profile, history_score
from .search_trace import SearchTrace, lot_mix
from .data_loader import (
    INTERNAL_META_FIELDS,
    SOURCE_CALIBRATION,
    STRATEGY_LABELS,
    STATUTORY_SAFETY_CEILINGS,
    BatchItem,
    BlendRequest,
    apply_spec_defaults,
    compute_inventory_snapshot_hash,
    compute_request_id,
    evaluate_micro_status,
    strategy_validation_errors,
)

SCHEMA_VERSION = "1.1.0"
from .style_profile import add_source_isolation, isolated, rotation_costs, style_bound

DEFAULT_SOLVE_BUDGET_SECONDS = 60.0
MAX_SOLVE_BUDGET_SECONDS = 120.0
BLOOM_ERROR_SCALE = 2.0
VISC_ERROR_SCALE = 0.05
TAIL_BLOOM_SHARE = 0.65
TAIL_STOCK_SCALE_KG = 3000.0
BASE_MASS_COST = 0.15
RANKING_POLICY = ("保留已求得的独立策略代表解；其余名额按用户所选策略的目标值依次升序补齐，"
                  "展示次序使用相同规则。目标值保留九位小数比较，同值优先可进入签发审核的方案，再按领料指纹排序。"
                  "排名范围为本次发现的严格可行候选。")


# ============================================================================
# 1. 结果与结构化契约定义
# ============================================================================
@dataclass
class SelectedBatchDetail:
    batch_id: str
    storage_unit_id: str
    source_row: int
    source: str
    extraction_pass: str
    test_date: str
    age_days: float
    orig_weight_kg: int
    stock_kg: int
    bags_raw: str
    used_kg: int
    weight_ratio_pct: float
    pieces_count: int
    whole_bags_picked: List[int]
    split_bag_orig_kg: int
    split_taken_kg: int
    split_leftover_kg: int
    remaining_bags_after: List[int]
    remaining_stock_kg: int
    qty_display: str
    order_remark: str
    warehouse_guide: str
    bloom: float
    viscosity: float
    color: float
    moisture: float
    viscosity_drop: float
    ph: float
    conductivity: float
    iph: float
    peroxide: Optional[float]
    so2: Optional[float]
    chromium: Optional[float]
    so2_calc: float
    chromium_calc: float
    trans_450: float
    trans_620: float
    black_spots: float
    fibers: float
    impurity_raw: str
    micro_status: str
    bacteria_str: str
    mold_str: str
    ecoli_str: str
    salmonella_str: str
    missing_safety_fields: List[str] = field(default_factory=list)
    imputed_fields: List[str] = field(default_factory=list)
    is_reconstructed_demo: bool = False
    unit_cost_per_kg: Optional[float] = None
    ash: Optional[float] = None
    tail_clear_exempted: bool = False
    so2_source_header: str = ""
    so2_source_value: str = ""


@dataclass
class QualityCheckItem:
    metric_key: str
    metric_name: str
    predicted_value: float
    unit: str
    rule_desc: str
    status: str
    margin_desc: str
    evidence_status: str = "MEASURED_INPUTS"


@dataclass
class RecipeSolution:
    solution_id: str                 # 绑定当前 request_id 的唯一方案 ID
    strategy_code: str
    strategy_name: str
    strategy_desc: str
    disposition_status: str          # ISSUABLE_AUDIT_READY / COMPUTED_PENDING_QA_REVIEW / DIAGNOSTIC_REFERENCE_ONLY
    disposition_label: str           # 可进入签发审核 / 计算可行·待人工复核 / 诊断参考·禁止签发
    comparison_vs_primary: str       # 相对首选方案的可操作差异摘要
    is_feasible_strict: bool
    can_issue_order: bool
    issuance_block_reasons: List[str]
    applied_exceptions: List[str]
    solve_status: str                # OPTIMAL_EXACT / OPTIMAL_TOLERANCE / FEASIBLE_TIME_LIMIT
    mip_gap_pct: float
    primal_bound: float
    dual_bound: float
    rel_tol_pct: float
    abs_tol: float
    max_constr_residual: float
    max_int_residual: float
    solve_time_ms: float
    total_kg: int
    batch_count: int
    total_pieces: int
    split_bag_count: int
    weighted_bloom: float
    calibrated_bloom: float
    effective_bloom: float
    bloom_dev: float
    bloom_spread: float
    weighted_visc: float
    calibrated_visc: float
    effective_visc: float
    visc_dev: float
    weighted_color: float
    weighted_moisture: float
    weighted_visc_drop: float
    weighted_ph: float
    weighted_cond: float
    weighted_iph: float
    weighted_so2: Optional[float]
    weighted_chromium: Optional[float]
    weighted_trans_450: float
    weighted_trans_620: float
    weighted_black: float
    weighted_fiber: float
    avg_age_days: float
    bag_signature: str
    items: List[SelectedBatchDetail]
    qa_checks: List[QualityCheckItem]
    violations: Dict[str, float] = field(default_factory=dict)
    matched_strategies: List[str] = field(default_factory=list)
    objective_scope: str = "FULL_FEASIBLE_REGION"
    lot_weights_kg: Dict[str, int] = field(default_factory=dict)
    partial_batch_count: int = 0
    ranking_objectives: Dict[str, float] = field(default_factory=dict)
    priority_stages: List[dict] = field(default_factory=list)
    optimality_proof: str = ""


@dataclass
class ParamChangeDetail:
    field_name: str
    cn_label: str
    layer: str
    old_value: Any
    suggested_value: Any
    violation_amount: float
    unit: str
    layer_status: str
    layer_mip_gap_pct: float


@dataclass
class DiagnosisSuggestion:
    title: str
    reason: str
    patch_params: Dict[str, Any]
    param_changes: List[ParamChangeDetail] = field(default_factory=list)
    verified_strictly_feasible: bool = False
    verified_preview_summary: str = ""


@dataclass
class StrategyRun:
    strategy_code: str
    objective_description: str
    solve_status: str = "NOT_RUN"
    solution_id: Optional[str] = None
    mip_gap_pct: Optional[float] = None
    primal_bound: Optional[float] = None
    dual_bound: Optional[float] = None
    optimality_proof: str = ""
    search_trace: Optional[Dict[str, Any]] = None


@dataclass
class OptimizationReport:
    schema_version: str
    request_id: str
    inventory_snapshot_hash: str
    pipeline_status: str             # STRICT_FEASIBLE / INFEASIBLE_ELASTIC / INFEASIBLE_HARD_PHYSICAL / HARD_BLOCKED / TIMEOUT_UNKNOWN / INVALID_INPUT / SOLVER_ERROR
    reason_code: str
    responsible_role: str            # 下单/工艺员 | 仓库管理员 | QC质检/质量负责人 | 系统/求解器运维
    next_action_guide: str           # 明确下一步纠正或交接动作
    search_completeness: str         # PROVEN_UNIQUE / PORTFOLIO_COMPLETE / PARTIAL_TIME_LIMITED / NONE
    search_completeness_desc: str
    is_strictly_feasible: bool
    precheck_passed: bool
    total_pool_count: int
    eligible_pool_count: int
    eligible_stock_kg: int
    filtered_reasons: Dict[str, int]
    blocking_errors: List[str]
    precheck_warnings: List[str]
    effective_request: Dict[str, Any]
    effective_field_sources: Dict[str, str]
    solutions: List[RecipeSolution]
    conflict_summary: List[str]
    relax_suggestions: List[DiagnosisSuggestion]
    total_elapsed_ms: float
    strategy_runs: List[StrategyRun] = field(default_factory=list)
    solve_budget_seconds: float = DEFAULT_SOLVE_BUDGET_SECONDS
    candidate_count: int = 0
    ranking_policy: str = ""

    def to_agent_dict(self) -> Dict[str, Any]:
        def json_value(value: Any) -> Any:
            if isinstance(value, float) and not math.isfinite(value):
                return None
            if isinstance(value, dict):
                return {key: json_value(item) for key, item in value.items()}
            if isinstance(value, list):
                return [json_value(item) for item in value]
            return value

        result = json_value(asdict(self))
        if self.effective_request.get("recipe_only"):
            from .recipe_output import project_report
            project_report(result)
        return result


def resolve_selected_solution(
    report: OptimizationReport,
    selected_idx: Optional[int] = 0,
    selected_solution_id: Optional[str] = None,
    expected_snapshot_hash: Optional[str] = None,
    expected_request_id: Optional[str] = None,
) -> Optional[RecipeSolution]:
    """
    严格校验导出或确认时的方案选择（修复越界索引 99 与负索引 -1 静默回退最后一套的漏洞！）：
    - 若指定了 expected_snapshot_hash / expected_request_id 且与当前报告不一致，抛出 ValueError 要求重新核验；
    - 若无候选方案 (len == 0)：当显式传入非零索引或 solution_id 时抛出 ValueError，默认预览允许返回 None；
    - 若有候选方案：严格校验 `0 <= selected_idx < len(report.solutions)` 或精确匹配 `solution_id`！
    """
    if expected_snapshot_hash and expected_snapshot_hash != report.inventory_snapshot_hash:
        raise ValueError(
            f"库存快照版本已变更（期望 `{expected_snapshot_hash}`，当前 `{report.inventory_snapshot_hash}`），原方案已失效，请重新求解核验。"
        )
    if expected_request_id and expected_request_id != report.request_id:
        raise ValueError(
            f"订单请求 ID 不匹配（期望 `{expected_request_id}`，当前 `{report.request_id}`），请重新求解核验。"
        )

    n_sols = len(report.solutions)
    if n_sols == 0:
        if selected_solution_id is not None:
            raise ValueError(f"当前报告无候选方案，无法选择方案 ID `{selected_solution_id}`。")
        if selected_idx not in (None, 0):
            raise ValueError(f"当前报告无候选方案，方案索引 `{selected_idx}` 无效。")
        return None

    if selected_solution_id is not None:
        for s in report.solutions:
            if s.solution_id == selected_solution_id:
                if selected_idx is not None and selected_idx != report.solutions.index(s):
                    raise ValueError(
                        f"方案 ID `{selected_solution_id}` 与传入索引 `{selected_idx}` 不一致，拒绝导出。"
                    )
                return s
        valid_ids = [s.solution_id for s in report.solutions]
        raise ValueError(f"未找到方案 ID `{selected_solution_id}`（当前有效方案 ID：{valid_ids}）。")

    if selected_idx is None:
        selected_idx = 0
    if not isinstance(selected_idx, int) or selected_idx < 0 or selected_idx >= n_sols:
        raise ValueError(
            f"方案选择索引 `{selected_idx}` 越界无效！当前共有 {n_sols} 套候选方案，合法索引范围为 [0, {n_sols - 1}]。"
        )
    return report.solutions[selected_idx]


# ============================================================================
# 2. HiGHS 求解器包装器
# ============================================================================
def _isfinite_bound(x: float) -> bool:
    return x != float("inf") and x != float("-inf") and abs(x) < 1e25


@dataclass
class _SolveOutcome:
    status: str
    values: Optional[np.ndarray]
    primal_bound: float = 0.0
    dual_bound: float = 0.0
    mip_gap: float = 0.0
    rel_tol: float = 0.0
    abs_tol: float = 0.0
    max_constr_res: float = 0.0
    max_int_res: float = 0.0


class _HighsBuilder:
    def __init__(self, time_limit: float = 1.4, mip_rel_gap: float = 0.005, mip_abs_gap: float = 0.015):
        self.time_limit = float(time_limit)
        self.mip_rel_gap = float(mip_rel_gap)
        self.mip_abs_gap = float(mip_abs_gap)
        self.trace = None
        self.composition = None
        self.n_vars = 0
        self.col_lb: List[float] = []
        self.col_ub: List[float] = []
        self.col_cost: List[float] = []
        self.col_is_int: List[bool] = []
        self.rows: List[Tuple[List[int], List[float], float, float]] = []

    def add_var(self, lb: float, ub: float, cost: float = 0.0, vtype: str = "C") -> int:
        idx = self.n_vars
        self.n_vars += 1
        self.col_lb.append(float(lb))
        self.col_ub.append(float(ub))
        self.col_cost.append(float(cost))
        self.col_is_int.append(vtype in ("B", "I"))
        return idx

    def clear_costs(self) -> None:
        self.col_cost = [0.0] * self.n_vars

    def add_cost(self, var_idx: int, delta_cost: float) -> None:
        self.col_cost[var_idx] += float(delta_cost)

    def add_constr(self, terms: Dict[int, float], lb: float = -highspy.kHighsInf, ub: float = highspy.kHighsInf) -> None:
        idxs = []
        vals = []
        for k, v in terms.items():
            if abs(v) > 1e-12:
                idxs.append(int(k))
                vals.append(float(v))
        if not idxs:
            if (_isfinite_bound(lb) and lb > 1e-9) or (_isfinite_bound(ub) and ub < -1e-9):
                dummy = self.add_var(0.0, 0.0, vtype="C")
                self.rows.append(([dummy], [1.0], float(lb), float(ub)))
            return
        self.rows.append((idxs, vals, float(lb), float(ub)))

    def _run_highs(self, presolve_mode: str, deadline: float) -> Tuple[highspy.Highs, highspy.HighsModelStatus]:
        h = highspy.Highs()
        h.silent()
        h.setOptionValue("output_flag", False)
        h.setOptionValue("presolve", presolve_mode)
        h.setOptionValue("mip_rel_gap", self.mip_rel_gap)
        h.setOptionValue("mip_abs_gap", self.mip_abs_gap)

        inf = highspy.kHighsInf
        lb_arr = np.array([x if _isfinite_bound(x) else -inf for x in self.col_lb], dtype=np.float64)
        ub_arr = np.array([x if _isfinite_bound(x) else inf for x in self.col_ub], dtype=np.float64)
        h.addVars(self.n_vars, lb_arr, ub_arr)

        for idx in range(self.n_vars):
            if abs(self.col_cost[idx]) > 0.0:
                h.changeColCost(idx, self.col_cost[idx])
            if self.col_is_int[idx]:
                h.changeColIntegrality(idx, highspy.HighsVarType.kInteger)

        h.changeObjectiveSense(highspy.ObjSense.kMinimize)

        if self.rows:
            row_lb = np.array([r[2] if _isfinite_bound(r[2]) else -inf for r in self.rows], dtype=np.float64)
            row_ub = np.array([r[3] if _isfinite_bound(r[3]) else inf for r in self.rows], dtype=np.float64)
            starts = []
            indices = []
            values = []
            nnz = 0
            for idxs, vals, _, _ in self.rows:
                starts.append(nnz)
                indices.extend(idxs)
                values.extend(vals)
                nnz += len(idxs)
            h.addRows(
                len(self.rows),
                row_lb,
                row_ub,
                nnz,
                np.array(starts, dtype=np.int32),
                np.array(indices, dtype=np.int32),
                np.array(values, dtype=np.float64),
            )

        if self.trace is not None:
            self.trace.bind(h, self, self.composition)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return h, highspy.HighsModelStatus.kTimeLimit
        h.setOptionValue("time_limit", remaining)
        h.run()
        if self.trace is not None and h.getInfo().mip_node_count >= 0:
            self.trace.nodes = int(h.getInfo().mip_node_count)
        return h, h.getModelStatus()

    def _verify_solution_vector(self, vec: np.ndarray) -> Tuple[bool, float, float]:
        if len(vec) != self.n_vars or not np.all(np.isfinite(vec)):
            return False, float("inf"), float("inf")

        max_int_res = 0.0
        for i in range(self.n_vars):
            if _isfinite_bound(self.col_lb[i]) and vec[i] < self.col_lb[i] - 1e-4:
                return False, float("inf"), float("inf")
            if _isfinite_bound(self.col_ub[i]) and vec[i] > self.col_ub[i] + 1e-4:
                return False, float("inf"), float("inf")
            if self.col_is_int[i]:
                ires = abs(vec[i] - round(vec[i]))
                if ires > max_int_res:
                    max_int_res = ires

        max_c_res = 0.0
        for idxs, vals, rlb, rub in self.rows:
            lhs = sum(vals[k] * vec[idxs[k]] for k in range(len(idxs)))
            if _isfinite_bound(rlb) and lhs < rlb:
                max_c_res = max(max_c_res, rlb - lhs)
            if _isfinite_bound(rub) and lhs > rub:
                max_c_res = max(max_c_res, lhs - rub)

        is_ok = (max_int_res <= 1e-3) and (max_c_res <= 1e-2)
        return is_ok, max_c_res, max_int_res

    def solve(self, deadline: Optional[float] = None) -> _SolveOutcome:
        if self.n_vars == 0:
            return _SolveOutcome("SOLVER_ERROR", None)

        local_deadline = time.monotonic() + self.time_limit
        deadline = min(deadline, local_deadline) if deadline is not None else local_deadline
        if deadline <= time.monotonic():
            return _SolveOutcome("TIMEOUT_NO_SOLUTION", None)
        h, st = self._run_highs("choose", deadline)
        if st == highspy.HighsModelStatus.kUnboundedOrInfeasible:
            if deadline <= time.monotonic():
                return _SolveOutcome("TIMEOUT_NO_SOLUTION", None)
            h, st = self._run_highs("off", deadline)

        sol = h.getSolution()
        info = h.getInfo()
        has_vec = bool(sol.value_valid) and len(sol.col_value) == self.n_vars
        has_int_vars = any(self.col_is_int)

        primal = float(getattr(info, "objective_function_value", 0.0))
        if has_int_vars:
            dual = float(info.mip_dual_bound)
            raw_gap = float(info.mip_gap)
        else:
            dual = primal if st == highspy.HighsModelStatus.kOptimal else -math.inf
            raw_gap = 0.0 if st == highspy.HighsModelStatus.kOptimal else math.inf
        if not math.isfinite(raw_gap) or raw_gap < 0.0:
            raw_gap = abs(primal - dual) / max(1e-9, abs(primal)) if (math.isfinite(primal) and math.isfinite(dual)) else math.inf

        if st == highspy.HighsModelStatus.kOptimal and has_vec:
            vec = np.array(sol.col_value, dtype=np.float64)
            ok, cres, ires = self._verify_solution_vector(vec)
            if not ok:
                return _SolveOutcome("SOLVER_ERROR", None)
            abs_diff = abs(primal - dual) if (math.isfinite(primal) and math.isfinite(dual)) else math.inf
            same_bound = math.isfinite(abs_diff) and abs_diff <= 8 * math.ulp(max(1.0, abs(primal), abs(dual)))
            st_exact = "OPTIMAL_EXACT" if same_bound and raw_gap <= 1e-12 else "OPTIMAL_TOLERANCE"
            return _SolveOutcome(st_exact, vec, primal, dual, raw_gap, self.mip_rel_gap, self.mip_abs_gap, cres, ires)

        if st in (
            highspy.HighsModelStatus.kTimeLimit,
            highspy.HighsModelStatus.kSolutionLimit,
            highspy.HighsModelStatus.kObjectiveBound,
            highspy.HighsModelStatus.kObjectiveTarget,
        ):
            if has_vec:
                vec = np.array(sol.col_value, dtype=np.float64)
                ok, cres, ires = self._verify_solution_vector(vec)
                if ok:
                    return _SolveOutcome("FEASIBLE_TIME_LIMIT", vec, primal, dual, raw_gap, self.mip_rel_gap, self.mip_abs_gap, cres, ires)
            return _SolveOutcome("TIMEOUT_NO_SOLUTION", None)

        if st == highspy.HighsModelStatus.kInfeasible:
            return _SolveOutcome("INFEASIBLE_PROVEN", None)

        if st == highspy.HighsModelStatus.kUnbounded:
            return _SolveOutcome("UNBOUNDED_ERROR", None)

        return _SolveOutcome("SOLVER_ERROR", None)


# ============================================================================
# 3. 阶段 0 & 1：输入白名单校验 + 库存重复防重 + L0 准入审查
# ============================================================================
def validate_request_inputs(req: BlendRequest) -> List[str]:
    errs: List[str] = list(req.parse_errors) + workshop.errors(req.workshop) + attributes.errors(req.attributes)
    defaults = BlendRequest()

    for fname in req.__dataclass_fields__:
        if fname in INTERNAL_META_FIELDS:
            continue
        val = getattr(req, fname)
        expected = getattr(defaults, fname)
        if fname == "max_weight_spread_kg" and val is None:
            continue
        if type(expected) is bool and type(val) is not bool:
            errs.append(f"参数 `{fname}` 必须是布尔值。")
        elif (type(expected) is int or fname == "max_weight_spread_kg") and type(val) is not int:
            errs.append(f"参数 `{fname}` 必须是整数。")
        elif type(expected) is float and type(val) not in (float, int):
            errs.append(f"参数 `{fname}` 必须是数值。")
        elif isinstance(expected, list) and (not isinstance(val, list) or any(not isinstance(v, str) for v in val)):
            errs.append(f"参数 `{fname}` 必须是字符串列表。")
        if isinstance(val, (int, float)):
            if not math.isfinite(float(val)):
                msg = f"输入参数 `{fname}` 包含非法非有限数值 ({val})。"
                if msg not in errs:
                    errs.append(msg)

    if errs:
        return errs
    for msg in strategy_validation_errors(req):
        if msg not in errs:
            errs.append(msg)

    if errs:
        return errs

    if req.target_weight_kg <= 0:
        errs.append(f"目标投料总重 `target_weight_kg` 必须为正数（当前为 {req.target_weight_kg} kg）。")
    if req.weight_overflow_kg < 0:
        errs.append(f"允许投料正偏差 `weight_overflow_kg` 不能为负数（当前为 {req.weight_overflow_kg} kg）。")
    if req.bloom_min > req.bloom_max:
        errs.append(f"冻力上下限倒置：下限 ({req.bloom_min}g) > 上限 ({req.bloom_max}g)。")
    if req.visc_min > req.visc_max:
        errs.append(f"勃氏粘度上下限倒置：下限 ({req.visc_min}) > 上限 ({req.visc_max})。")
    if req.ph_min > req.ph_max:
        errs.append(f"pH 上下限倒置：下限 ({req.ph_min}) > 上限 ({req.ph_max})。")
    if req.bloom_spread_max < 0:
        errs.append(f"半成品冻力极差上限 `bloom_spread_max` 不能为负数（当前为 {req.bloom_spread_max}g）。")
    if req.min_batches < 1:
        errs.append("至少使用批数必须大于等于 1。")
    if req.max_weight_spread_kg is not None and req.max_weight_spread_kg < 0:
        errs.append("批间投料量差上限不能小于零。")
    if not 0 <= req.demo_share_max <= 100:
        errs.append("演示批次合计占比必须在 0 至 100% 之间。")
    if req.max_batches < 1:
        errs.append(f"最大混配批数 `max_batches` 至少为 1（当前为 {req.max_batches}）。")
    if req.min_batches > req.max_batches:
        errs.append("最少使用批次不能超过最多使用批次。")
    if req.min_use_kg < 0:
        errs.append(f"单批最小起配量 `min_use_kg` 不能为负数（当前为 {req.min_use_kg} kg）。")
    if req.max_split_bags < 0:
        errs.append(f"最多允许拆袋数 `max_split_bags` 不能为负数（当前为 {req.max_split_bags}）。")
    if req.min_split_kg < 1:
        errs.append(f"单袋最小拆取/余料下限 `min_split_kg` 至少为 1 kg（当前为 {req.min_split_kg} kg）。")
    if req.peroxide_max < 0:
        errs.append(f"过氧化物上限 `peroxide_max` 不能为负数（当前为 {req.peroxide_max}）。")

    cr_ceil = STATUTORY_SAFETY_CEILINGS["chromium_max"]
    if req.chromium_max > cr_ceil + 1e-9 or req.chromium_max <= 0:
        errs.append(
            f"铬上限 `chromium_max` ({req.chromium_max} ppm) 超出法定/工厂准入红线范围 (0, {cr_ceil}] ppm，订单参数仅允许收紧，严禁突破红线放宽。"
        )
    so2_ceil = STATUTORY_SAFETY_CEILINGS["so2_max"]
    if req.so2_max > so2_ceil + 1e-9 or req.so2_max <= 0:
        errs.append(
            f"成品二氧化硫上限 `so2_max` ({req.so2_max} ppm) 超出法定/工厂准入红线范围 (0, {so2_ceil}] ppm。"
        )
    b_so2_ceil = STATUTORY_SAFETY_CEILINGS["batch_so2_max"]
    if req.batch_so2_max > b_so2_ceil + 1e-9 or req.batch_so2_max <= 0:
        errs.append(
            f"单批二氧化硫上限 `batch_so2_max` ({req.batch_so2_max} ppm) 超出工厂准入红线范围 (0, {b_so2_ceil}] ppm。"
        )
    return errs


def _check_duplicate_inventory(pool: List[BatchItem]) -> List[str]:
    """
    生产级库存重复记录拦截：
    按物理库存唯一键 `(batch_id, storage_unit_id)` 检查；若同一批号重复出现且未赋予不同 `storage_unit_id`，
    无法区分物理吨袋，立即返回重复记录批号与源表行号，阻断求解与重复扣库！
    """
    key_positions: Dict[Tuple[str, str], List[int]] = defaultdict(list)
    for idx, b in enumerate(pool):
        pos = b.source_row if b.source_row > 0 else (idx + 1)
        key_positions[(b.batch_id, b.storage_unit_id)].append(pos)

    dup_msgs: List[str] = []
    locations_by_lot: Dict[str, set] = defaultdict(set)
    for bid, unit in key_positions:
        locations_by_lot[bid].add(unit)
    for bid, locations in locations_by_lot.items():
        if len(locations) > 1 and "" in locations:
            dup_msgs.append(f"批号 `{bid}` 的部分记录缺少库位编码，无法判断是否与有库位的记录重复。")
    for (bid, uid), rows in key_positions.items():
        if len(rows) > 1:
            u_desc = f" (库位单元 `{uid}`)" if uid else " (缺少独立库位/库存单元标识 `storage_unit_id`)"
            dup_msgs.append(
                f"【库存批次重复记录】批号 `{bid}`{u_desc} 重复出现 {len(rows)} 次（位于源表行号 {rows}），"
                f"存在同一物理库存被重复领用风险！请仓库去重或补充唯一 `库位编码/库存单元ID` 后重试。"
            )
    return dup_msgs


def _check_single_batch_l0(b: BatchItem, req: BlendRequest) -> List[Tuple[str, str]]:
    issues: List[Tuple[str, str]] = []
    allowed_src = set(req.allowed_sources) if req.allowed_sources else set()

    if (b.bag_mismatch or not isinstance(b.stock_kg, int) or b.stock_kg <= 0 or not b.bags
            or any(type(w) is not int or w <= 0 for w in b.bags) or sum(b.bags) != b.stock_kg):
        issues.append(("子袋重量与结余不符", b.bag_mismatch_note or "分别数量之和不等于结余数量"))
    numeric_fields = ("bloom", "viscosity", "age_days", "so2_calc", "chromium_calc", "iph",
                      *(measurement for _, measurement, _ in QUALITY_BOUNDS))
    invalid_fields = set()
    for key in dict.fromkeys((*numeric_fields, "peroxide", "so2", "chromium")):
        value = getattr(b, key)
        if value is None and key in ("peroxide", "so2", "chromium"):
            continue
        if not isinstance(value, (float, int)) or isinstance(value, bool) or not math.isfinite(value) or value < 0:
            invalid_fields.add(key)
            issues.append(("库存数值无效", f"{key} 必须是有限的非负数"))
    if b.micro_status not in {"PASS", "UNMEASURED", "WARN_PENDING", "FAIL"}:
        issues.append(("未知微生物检验状态", str(b.micro_status)))
    raw_micro_status = evaluate_micro_status(b.bacteria_str, b.mold_str, b.ecoli_str, b.salmonella_str)
    if b.micro_status == "PASS" and raw_micro_status not in ("PASS", "FAIL"):
        issues.append(("微生物原始记录与合格标志不一致", "需核对原始检测记录"))
    console=req.recipe_only and req.effective_field_sources.get("attributes")=="USER_EXPLICIT"
    if b.unresolved_safety_readings and not console:
        issues.append(("安全项读数需核对", str(b.unresolved_safety_readings)))
    family = req.product_brief.get("source_family")
    if (allowed_src and b.source not in allowed_src) or (family and family not in b.source):
        issues.append(("皮种不在允许范围", f"皮种为 `{b.source}`，不在允许列表 {sorted(allowed_src)} 内"))

    if console:
        return issues + attributes.issues(b,req.attributes)
    if b.peroxide is None:
        if not req.allow_unmeasured_safety:
            issues.append(("安全项缺测未放行", "过氧化物缺测（未检/待确认）"))
    elif "peroxide" not in invalid_fields and b.peroxide > req.peroxide_max + 1e-9:
        issues.append(("过氧化物超标", f"过氧化物={b.peroxide} > 上限 {req.peroxide_max}"))

    if b.so2 is None:
        if not req.allow_unmeasured_safety:
            issues.append(("安全项缺测未放行", "二氧化硫缺测（未检/待确认）"))
    elif "so2" not in invalid_fields and b.so2 > req.batch_so2_max + 1e-9:
        issues.append(("单批二氧化硫超标", f"单批 SO₂={b.so2} > 单批准入上限 {req.batch_so2_max}"))

    eff_cr_limit = min(req.chromium_max, STATUTORY_SAFETY_CEILINGS["chromium_max"])
    if b.chromium is None:
        if not req.allow_unmeasured_safety:
            issues.append(("安全项缺测未放行", "铬含量缺测（未检/待确认）"))
    elif "chromium" not in invalid_fields and b.chromium > eff_cr_limit + 1e-9:
        issues.append(("单批铬超标", f"铬={b.chromium} ppm > 准入红线 {eff_cr_limit} ppm"))

    if "moisture" not in invalid_fields and b.moisture > req.batch_moisture_max + 1e-9:
        issues.append(("单批水份初筛超标", f"水份={b.moisture}% > 单批初筛上限 {req.batch_moisture_max}%"))
    if "trans_450" not in invalid_fields and b.trans_450 < req.batch_trans_450_min - 1e-9:
        issues.append(("单批透光率初筛不足", f"450nm透光率={b.trans_450}% < 单批初筛下限 {req.batch_trans_450_min}%"))

    if b.micro_status == "FAIL" or raw_micro_status == "FAIL":
        issues.append(("微生物不合格", f"微生物检出或菌落/霉菌超标 (细菌:{b.bacteria_str}, 霉菌:{b.mold_str}, 大肠:{b.ecoli_str}, 沙门:{b.salmonella_str})"))
    elif b.micro_status == "WARN_PENDING" and not req.allow_pending_micro:
        issues.append(("微生物待检(△)未放行", "含 △ 待复检标记，且当前未开启允许待检批次"))
    elif b.micro_status == "UNMEASURED" and not req.allow_unmeasured_safety:
        issues.append(("安全项缺测未放行", "微生物关键项缺测或为待检文本（未检/待确认）"))

    return issues


def filter_and_precheck(
    pool: List[BatchItem], req: BlendRequest
) -> Tuple[List[BatchItem], Dict[str, int], bool, str, str, str, List[str], List[str]]:
    reasons: Dict[str, int] = {
        "排除名单黑名单": 0,
        "子袋重量与结余不符": 0,
        "皮种不在允许范围": 0,
        "过氧化物超标": 0,
        "单批二氧化硫超标": 0,
        "单批铬超标": 0,
        "单批水份初筛超标": 0,
        "单批透光率初筛不足": 0,
        "微生物不合格": 0,
        "微生物待检(△)未放行": 0,
        "安全项缺测未放行": 0,
    }
    blocking_errors: List[str] = []
    warnings: List[str] = []

    if not pool:
        blocking_errors.append("【无可用在库批次】导入的库存表中实际 `结余数量 > 0` 的有效批次为 0 批（若为已核销历史台账，请核对盘点结余或使用演示数据集）。")
        return [], reasons, False, "EMPTY_ACTIVE_INVENTORY", "仓库管理员", "导入含真实正结余的库存快照，或核对结余数量列。", blocking_errors, warnings

    dup_errs = _check_duplicate_inventory(pool)
    if dup_errs:
        return [], reasons, False, "DUPLICATE_INVENTORY_BATCH_ID", "仓库管理员", "清理重复批号行，或为同批号不同托盘补充唯一 `库位编码/库存单元ID`。", dup_errs, warnings

    excl_set = set(req.excluded_batches)
    lock_set = set(req.locked_batches)
    pool_map = {b.batch_id: b for b in pool}

    overlap = sorted(lock_set & excl_set)
    if overlap:
        blocking_errors.append(f"【锁批冲突】批号 {overlap} 同时出现在“锁定必用”与“排除禁用”列表中。")

    missing_locks = sorted(lock_set - set(pool_map.keys()))
    if missing_locks:
        blocking_errors.append(f"【锁批缺失】锁定的必用批号 {missing_locks} 在当前库存池中不存在。")

    if len(lock_set) > req.max_batches:
        blocking_errors.append(f"【锁批超限】锁定必用批数 ({len(lock_set)} 批) 超过最大混配批数上限 ({req.max_batches} 批)。")

    eligible: List[BatchItem] = []
    confirmed_safety_issues = {"微生物不合格", "过氧化物超标", "单批二氧化硫超标", "单批铬超标"}
    failed_lots: Dict[str, str] = {}
    rejected_locks: Dict[str, List[str]] = defaultdict(list)
    for b in pool:
        if b.batch_id in excl_set:
            reasons["排除名单黑名单"] += 1
            continue

        l0_issues = _check_single_batch_l0(b, req) + workshop.issues(b,req.workshop)
        if l0_issues:
            for r_key, msg in l0_issues:
                reasons[r_key] = reasons.get(r_key, 0) + 1
                if r_key in confirmed_safety_issues or r_key.startswith("单批") and req.workshop:
                    failed_lots[b.batch_id] = f"{r_key}（{msg}）"
            if b.batch_id in lock_set:
                detail_str = "；".join(f"{rk}({msg})" for rk, msg in l0_issues)
                rejected_locks[b.batch_id].append(detail_str)
            continue

        eligible.append(b)
    if failed_lots:
        remaining = [b for b in eligible if b.batch_id not in failed_lots]
        reasons["同批其他库位已确认安全超限"] = len(eligible) - len(remaining)
        eligible = remaining
    lot_stock: Dict[str, int] = defaultdict(int)
    for b in eligible:
        lot_stock[b.batch_id] += b.stock_kg
    for bid, details in rejected_locks.items():
        if bid not in lot_stock:
            blocking_errors.append(f"【锁批未通过准入红线】必用批号 `{bid}` 无可用库存单元：{'；'.join(details)}。")
    for bid in sorted(lock_set & lot_stock.keys()):
        if not req.allow_tail_full_clear and lot_stock[bid] < req.min_use_kg:
            blocking_errors.append(f"【锁批库存不足起配量】必用批号 `{bid}` 合计 {lot_stock[bid]} kg < 起配量 {req.min_use_kg} kg。")

    if "bloom" not in req.disabled_quality and (req.bloom_target < req.bloom_min or req.bloom_target > req.bloom_max):
        warnings.append(f"提示：目标中心冻力 ({req.bloom_target}g) 超出设定的允许区间 [{req.bloom_min}, {req.bloom_max}]g。")
    if "visc" not in req.disabled_quality and (req.visc_target < req.visc_min or req.visc_target > req.visc_max):
        warnings.append(f"提示：目标中心勃氏粘度 ({req.visc_target}) 超出设定的允许区间 [{req.visc_min}, {req.visc_max}]。")

    if req.style_profile.get("objectives") and not req.allow_tail_full_clear:
        eligible = [b for b in eligible if lot_stock[b.batch_id] >= req.min_use_kg]
    if ("inventory_rotation" in req.style_profile.get("objectives", []) and
            not all(b.expiry_date for b in eligible) and any(b.rotation_date_missing for b in eligible)):
        blocking_errors.append("库存轮转需要完整的到期日，或每行可追溯的检验/入库日期。")
        return eligible, reasons, False, "MISSING_ROTATION_DATE", "仓库", "请补齐库存日期。", blocking_errors, warnings
    if "cost_first" in req.style_profile.get("objectives", []) and not _priced(eligible):
        blocking_errors.append("成本优先需要所有可用库存的单价（元/kg），请补齐单价或修改偏好。")
        return eligible, reasons, False, "MISSING_UNIT_COST", "配料员", "补齐库存单价或修改配方偏好。", blocking_errors, warnings
    if blocking_errors:
        return eligible, reasons, False, "LOCKED_BATCH_BLOCKED", "下单/工艺员", "移除或替换违规/不存在的锁定必用批号，或由 QC 补录复检结果。", blocking_errors, warnings

    usable_batches = [b for b in eligible if req.allow_tail_full_clear or lot_stock[b.batch_id] >= req.min_use_kg]
    tot_stock = sum(b.stock_kg for b in usable_batches)
    if tot_stock < req.target_weight_kg:
        blocking_errors.append(
            f"【合规可用库存不足】满足安全红线且达到起配量({req.min_use_kg}kg)的候选库存合计 {tot_stock:,} kg，"
            f"低于目标投料量 {req.target_weight_kg:,} kg（缺口 {req.target_weight_kg - tot_stock:,} kg）。"
        )
        return eligible, reasons, False, "INSUFFICIENT_ELIGIBLE_STOCK", "仓库管理员 / 工艺员", "补充在库合格半成品、下调目标批量，或经授权扩充允许皮种范围。", blocking_errors, warnings

    min_locked_sum = sum(
        (min(req.min_use_kg, lot_stock[bid]) if req.allow_tail_full_clear else req.min_use_kg)
        for bid in lock_set
    )
    if min_locked_sum > req.target_weight_kg + req.weight_overflow_kg:
        blocking_errors.append(
            f"【锁批总重超标】锁定批次的最小起配重量之和 ({min_locked_sum:,} kg) 已超过订单最大允许总重 ({req.target_weight_kg + req.weight_overflow_kg:,} kg)。"
        )
        return eligible, reasons, False, "LOCKED_WEIGHT_EXCEEDS_ORDER", "下单/工艺员", "减少锁定必用批次数量或调增订单目标批量。", blocking_errors, warnings

    if not req.recipe_only:
        so2_min_pool = min(b.effective_so2 for b in usable_batches)
        if so2_min_pool > req.so2_max + 1e-9:
            blocking_errors.append(f"【安全红线不可达】候选池最低二氧化硫为 {so2_min_pool:.1f} ppm，高于成品红线 {req.so2_max:.1f} ppm（安全红线禁止弹性放宽）。")
            return eligible, reasons, False, "SAFETY_REDLINE_UNREACHABLE", "QC质检/质量负责人", "调拨低二氧化硫原料批次入库，安全红线不可放宽。", blocking_errors, warnings

        cr_min_pool = min(b.effective_chromium for b in usable_batches)
        if cr_min_pool > req.chromium_max + 1e-9:
            blocking_errors.append(f"【安全红线不可达】候选池最低铬含量为 {cr_min_pool:.2f} ppm，高于国标红线 {req.chromium_max:.2f} ppm（安全红线禁止弹性放宽）。")
            return eligible, reasons, False, "SAFETY_REDLINE_UNREACHABLE", "QC质检/质量负责人", "调拨低铬合格半成品入库，安全红线不可放宽。", blocking_errors, warnings

    b_vals = [_effective_bv(b, req.use_calibration)[0] for b in usable_batches]
    v_vals = [_effective_bv(b, req.use_calibration)[1] for b in usable_batches]
    if "bloom" not in req.disabled_quality and (max(b_vals) < req.bloom_min):
        warnings.append(f"候选池最高冻力仅 {max(b_vals):.1f}g，低于目标下限 {req.bloom_min:.1f}g。")
    if "bloom" not in req.disabled_quality and (min(b_vals) > req.bloom_max):
        warnings.append(f"候选池最低冻力为 {min(b_vals):.1f}g，高于目标上限 {req.bloom_max:.1f}g。")
    if "visc" not in req.disabled_quality and (max(v_vals) < req.visc_min):
        warnings.append(f"候选池最高勃氏粘度仅 {max(v_vals):.2f} mPa·s，低于目标下限 {req.visc_min:.2f}。")
    if "visc" not in req.disabled_quality and (min(v_vals) > req.visc_max):
        warnings.append(f"候选池最低勃氏粘度为 {min(v_vals):.2f} mPa·s，高于目标上限 {req.visc_max:.2f}。")

    return eligible, reasons, True, "OK", "系统自动流转", "", blocking_errors, warnings


# ============================================================================
# 4. 精确子袋级 MILP 建模与求解
# ============================================================================
STRATEGY_PROFILES = {
    "customer_priority": ("按客户优先级", "先满足全部条件，再依次比较目标偏差、原料总成本和入选批数。", {}),
    "historical_recipe": ("参考历史配料习惯", "优先接近同规格、同重量历史订单的批次数中位数，再减少超过历史上四分位数的批间投料差。", {}),
    "uniform_weights": ("均衡各批投料量", "最小化入选批次的最大与最小投料重量之差。单批的重量差为零，可配合至少使用批数。", {}),
    "feasible_only": ("可行配方", "只检查启用的约束和准入规则。", {}),
    "min_partial_batches": ("减少部分领用批次", "最小化已领用且仍有库存余量的批次数，整批用完计零。", {}),
    "min_pieces": ("减少领用件数", "最小化实际接触的库存袋数。每只整领袋或拆取袋各计一件。", {}),
    "balanced": (
        "均衡精准型",
        "冻力与勃氏粘度高度贴合中心目标值，兼顾少拆包与批次精简。",
        {"w_bloom": 14.0, "w_visc": 16.0, "w_split": 2.5, "w_batch": 0.6, "w_fifo": 0.4, "w_tail": 0.3},
    ),
    "min_split": ("尽量少拆袋", "最小化实际拆取的袋数。", {}),
    "fifo_tail": (
        "清旧消尾型（库存周转优先）",
        "在严守成品冻力与粘度区间前提下，优先消耗高库龄旧料与低冻力/零头批次。",
        {"w_bloom": 3.5, "w_visc": 4.5, "w_split": 2.0, "w_batch": 0.3, "w_fifo": 8.0, "w_tail": 6.0},
    ),
    "compact_batch": ("尽量少用半成品批次", "最小化实际入选的不同批号数。", {}),
    "min_sources": (
        "最少原料种类",
        "在满足配料条件的方案中，最小化实际使用的皮种数。",
        {},
    ),
    "min_overweight": (
        "最少超投重量",
        "最小化实际投料超过目标投料的重量。",
        {},
    ),
    "min_split_weight": (
        "最少拆零重量",
        "最小化所有拆袋中实际称取的原料重量。",
        {},
    ),
    "min_bloom_error": (
        "冻力目标优先",
        "最小化总投料重量乘以预测冻力与目标冻力的绝对偏差。",
        {},
    ),
    "min_visc_error": (
        "粘度目标优先",
        "最小化总投料重量乘以预测粘度与目标粘度的绝对偏差。",
        {},
    ),
    "balanced_alt": (
        "稳健均衡备选型",
        "在贴合冻力/粘度中心与少拆袋、库存周转之间取得综合平衡的差异化备选方案。",
        {"w_bloom": 10.0, "w_visc": 11.0, "w_split": 8.0, "w_batch": 2.0, "w_fifo": 2.5, "w_tail": 1.5},
    ),
}


def _effective_bv(b: BatchItem, use_calibration: bool) -> Tuple[float, float]:
    if not use_calibration:
        return b.bloom, b.viscosity
    kb, kv = SOURCE_CALIBRATION.get(b.source, (1.0, 1.0))
    return b.bloom * kb, b.viscosity * kv


@dataclass
class _BuiltMilpContext:
    mb: _HighsBuilder
    lot_y_vars: List[int]
    lot_x_vars: List[int]
    lot_stocks: List[int]
    y_vars: List[int]
    u_vars: List[int]
    x_vars: List[int]
    z_vars: List[List[int]]
    v_vars: List[List[int]]
    s_vars: List[int]
    weight_range: Optional[int]
    dB_p: int
    dB_m: int
    dV_p: int
    dV_m: int
    slacks_by_layer: Dict[str, Dict[str, Tuple[int, float]]]


# (request bound, batch measurement, normalization per target kg).
QUALITY_BOUNDS = (
    ("color_max", "color", 0.5), ("moisture_max", "moisture", 0.5),
    ("visc_drop_max", "viscosity_drop", 1.0), ("ph_min", "ph", 0.1),
    ("ph_max", "ph", 0.1), ("cond_max", "conductivity", 10.0),
    ("trans_450_min", "trans_450", 1.5), ("trans_620_min", "trans_620", 1.0),
    ("black_max", "black_spots", 1.0), ("fiber_max", "fibers", 1.0),
)


def _construct_milp_context(
    cand: List[BatchItem],
    req: BlendRequest,
    exclude_batch_sets: Optional[List[List[int]]] = None,
    exclude_bag_cuts: Optional[List[Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]]] = None,
    elastic: bool = False,
    balance_weights: bool = False,
    time_limit: float = 1.4,
    mip_rel_gap: float = 0.005,
    mip_abs_gap: float = 0.015,
) -> _BuiltMilpContext:
    mb = _HighsBuilder(time_limit=time_limit, mip_rel_gap=mip_rel_gap, mip_abs_gap=mip_abs_gap)
    n = len(cand)
    TW = float(req.target_weight_kg)
    TW_max = float(req.target_weight_kg + req.weight_overflow_kg)
    lock_set = set(req.locked_batches)
    s_min = float(req.min_split_kg)

    y_vars: List[int] = []
    u_vars: List[int] = []
    x_vars: List[int] = []
    z_vars: List[List[int]] = []
    v_vars: List[List[int]] = []
    s_vars: List[int] = []

    by_lot: Dict[str, List[int]] = defaultdict(list)
    for i, b in enumerate(cand):
        by_lot[b.batch_id].append(i)
    lot_stock = {bid: sum(cand[i].stock_kg for i in indices) for bid, indices in by_lot.items()}
    # With exactly two minimum portions and no overflow, a two-lot blend is
    # 50/50. Bound each possible partner by its measured range across locations.
    # Multi-location averages may occupy the box, so only reject disjoint boxes.
    no_partner=set()
    if (not elastic and not req.allow_tail_full_clear and
            2*req.min_use_kg==TW==TW_max and len(by_lot)<=1200):
        bounds=[]
        for axis in ("bloom","visc"):
            sides=[]
            for side,default in (("min",-math.inf),("max",math.inf)):
                key=axis+"_"+side
                sides.append(default if axis in req.disabled_quality or key in req.omitted_quality_bounds else style_bound(req,key))
            bounds.append(sides)
        boxes={}
        for bid,indices in by_lot.items():
            if lot_stock[bid]>=req.min_use_kg:
                vals=[_effective_bv(cand[j],req.use_calibration) for j in indices]
                boxes[bid]=[(min(v),max(v)) for v in zip(*vals)]
        for bid,box in boxes.items():
            if len(by_lot[bid])!=1:continue
            values=[b[0] for b in box]
            if lot_stock[bid]>=TW and all(lo-1e-8<=v<=hi+1e-8 for v,(lo,hi) in zip(values,bounds)):
                continue
            partner=[(2*lo-v-1e-7,2*hi-v+1e-7) for v,(lo,hi) in zip(values,bounds)]
            if not any(other!=bid and all(right>=low and left<=high for (left,right),(low,high) in zip(candidate,partner))
                       for other,candidate in boxes.items()):
                no_partner.add(bid)
    for i, b in enumerate(cand):
        is_locked = b.batch_id in lock_set and len(by_lot[b.batch_id]) == 1
        cannot_meet_min = (not elastic) and (not req.allow_tail_full_clear) and (lot_stock[b.batch_id] < req.min_use_kg)
        # If two distinct lots cannot fit, a single-location lot supplies the
        # entire blend. Keep multi-location lots intact and allow elastic diagnosis.
        if (not elastic and not is_locked and not req.allow_tail_full_clear and
                2*req.min_use_kg > TW_max and len(by_lot[b.batch_id])==1):
            for axis,value in zip(("bloom","visc"),_effective_bv(b,req.use_calibration)):
                if axis in req.disabled_quality:
                    continue
                for side in ("min","max"):
                    key=axis+"_"+side
                    if key in req.omitted_quality_bounds:
                        continue
                    bound=style_bound(req,key)
                    if (side=="min" and value<bound-1e-8) or (side=="max" and value>bound+1e-8):
                        cannot_meet_min=True
        cannot_meet_min |= b.batch_id in no_partner and not is_locked
        yi_ub = 0.0 if cannot_meet_min else 1.0
        yi_lb = 1.0 if (is_locked and not cannot_meet_min) else 0.0

        yi = mb.add_var(yi_lb, yi_ub, vtype="B")
        ui = mb.add_var(0.0, yi_ub, vtype="B")
        xi = mb.add_var(0.0, float(b.stock_kg) * yi_ub, vtype="C")
        max_splittable_w = max([w0 for w0 in b.bags if w0 >= 2.0 * s_min], default=0)
        si = mb.add_var(0.0, float(max(0.0, max_splittable_w - s_min)) * yi_ub, vtype="I")
        y_vars.append(yi)
        u_vars.append(ui)
        x_vars.append(xi)
        s_vars.append(si)

        zb_list: List[int] = []
        vb_list: List[int] = []
        m_bags = len(b.bags)

        for idx_b, w_bag in enumerate(b.bags):
            zb = mb.add_var(0.0, yi_ub, vtype="B")
            can_split_this_bag = (w_bag >= 2.0 * s_min) and (yi_ub > 0.5)
            vb = mb.add_var(0.0, 1.0 if can_split_this_bag else 0.0, vtype="B")
            zb_list.append(zb)
            vb_list.append(vb)
            mb.add_constr({zb: 1.0, vb: 1.0, yi: -1.0}, ub=0.0)

        for idx_b in range(m_bags - 1):
            if b.bags[idx_b] == b.bags[idx_b + 1]:
                mb.add_constr({zb_list[idx_b]: 1.0, zb_list[idx_b + 1]: -1.0}, lb=0.0)
                mb.add_constr({vb_list[idx_b]: 1.0, vb_list[idx_b + 1]: -1.0}, ub=0.0)

        z_vars.append(zb_list)
        v_vars.append(vb_list)

        u_terms = {vb: 1.0 for vb in vb_list}
        u_terms[ui] = -1.0
        mb.add_constr(u_terms, lb=0.0, ub=0.0)
        # A selected batch must contribute at least one whole or split bag.
        mb.add_constr({yi: 1.0, ui: -1.0, **dict.fromkeys(zb_list, -1.0)}, ub=0.0)

        mb.add_constr({si: 1.0, ui: -s_min}, lb=0.0)
        s_ub_terms: Dict[int, float] = {si: 1.0}
        for idx_b, w_bag in enumerate(b.bags):
            if w_bag >= 2.0 * s_min:
                s_ub_terms[vb_list[idx_b]] = -(float(w_bag) - s_min)
        mb.add_constr(s_ub_terms, ub=0.0)

        x_terms: Dict[int, float] = {xi: 1.0, si: -1.0}
        for idx_b, w_bag in enumerate(b.bags):
            x_terms[zb_list[idx_b]] = x_terms.get(zb_list[idx_b], 0.0) - float(w_bag)
        mb.add_constr(x_terms, lb=0.0, ub=0.0)
        mb.add_constr({xi: 1.0, yi: -float(b.stock_kg)}, ub=0.0)

    attributes.constrain(mb,cand,x_vars,req.attributes)
    workshop.constrain(mb,cand,x_vars,y_vars,req)
    add_source_isolation(mb, cand, y_vars, req.style_profile.get("incompatible_sources", []))
    lot_y_vars, lot_x_vars = [], []
    for bid, indices in by_lot.items():
        if len(indices) == 1:
            lot_y, lot_x = y_vars[indices[0]], x_vars[indices[0]]
        else:
            lot_y = mb.add_var(float(bid in lock_set), 1, vtype="B")
            lot_x = mb.add_var(0, lot_stock[bid])
            for i in indices:
                mb.add_constr({y_vars[i]: 1, lot_y: -1}, ub=0)
            mb.add_constr({lot_y: 1, **{y_vars[i]: -1 for i in indices}}, ub=0)
            mb.add_constr({lot_x: 1, **{x_vars[i]: -1 for i in indices}}, lb=0, ub=0)
            mb.add_constr({u_vars[i]: 1 for i in indices}, ub=1)
        lot_x_vars.append(lot_x)
        lot_y_vars.append(lot_y)
    mb.add_constr({xi: 1.0 for xi in x_vars}, lb=TW, ub=TW_max)
    max_single_stock = max(lot_stock.values())
    min_batches_lb = float(max(1, math.ceil(TW / max(1.0, float(max_single_stock)))))
    mb.add_constr({yi: 1.0 for yi in lot_y_vars}, lb=min_batches_lb)

    if not req.recipe_only:
        eff_cr_limit = min(req.chromium_max, STATUTORY_SAFETY_CEILINGS["chromium_max"])
        eff_so2_limit = min(req.so2_max, STATUTORY_SAFETY_CEILINGS["so2_max"])
        mb.add_constr({x_vars[i]: cand[i].effective_so2 - eff_so2_limit for i in range(n)}, ub=0.0)
        mb.add_constr({x_vars[i]: cand[i].effective_chromium - eff_cr_limit for i in range(n)}, ub=0.0)

    slacks_by_layer: Dict[str, Dict[str, Tuple[int, float]]] = {"L1": {}, "L2": {}, "L3": {}}

    def add_layered_ub(layer: str, terms: Dict[int, float], rhs: float, name: str, scale_div: float) -> None:
        if name in req.omitted_quality_bounds or name.removesuffix("_min").removesuffix("_max") in req.disabled_quality:
            return
        if elastic:
            sl = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
            slacks_by_layer[layer][name] = (sl, max(1e-6, scale_div))
            t2 = dict(terms)
            t2[sl] = -1.0
            mb.add_constr(t2, ub=rhs)
        else:
            mb.add_constr(terms, ub=rhs)

    def add_layered_lb(layer: str, terms: Dict[int, float], rhs: float, name: str, scale_div: float) -> None:
        if name in req.omitted_quality_bounds or name.removesuffix("_min").removesuffix("_max") in req.disabled_quality:
            return
        if elastic:
            sl = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
            slacks_by_layer[layer][name] = (sl, max(1e-6, scale_div))
            t2 = dict(terms)
            t2[sl] = 1.0
            mb.add_constr(t2, lb=rhs)
        else:
            mb.add_constr(terms, lb=rhs)

    if elastic:
        sl_min_use = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
        slacks_by_layer["L3"]["min_use_kg"] = (sl_min_use, 100.0)
        for x, y, stock in zip(lot_x_vars, lot_y_vars, lot_stock.values()):
            req_min_i = float(min(req.min_use_kg, stock)) if req.allow_tail_full_clear else float(req.min_use_kg)
            mb.add_constr({x: 1.0, y: -req_min_i, sl_min_use: 1.0}, lb=0.0)
    else:
        for x, y, stock in zip(lot_x_vars, lot_y_vars, lot_stock.values()):
            minimum = min(req.min_use_kg, stock) if req.allow_tail_full_clear else req.min_use_kg
            mb.add_constr({x: 1.0, y: -float(minimum)}, lb=0.0)

    weight_range = None
    if balance_weights or req.max_weight_spread_kg is not None:
        M = min(float(max_single_stock), TW_max)
        largest = mb.add_var(0, M)
        smallest = mb.add_var(0, M)
        weight_range = mb.add_var(0, M)
        mb.add_constr({weight_range: 1, largest: -1, smallest: 1}, lb=0, ub=0)
        for x, y in zip(lot_x_vars, lot_y_vars):
            mb.add_constr({largest: 1, x: -1}, lb=0)
            mb.add_constr({smallest: 1, x: -1, y: M}, ub=M)
        if req.max_weight_spread_kg is not None:
            add_layered_ub("L3", {weight_range: 1}, req.max_weight_spread_kg, "max_weight_spread_kg", 100.0)
    if req.min_batches > 1:
        add_layered_lb("L3", dict.fromkeys(lot_y_vars, 1.0), req.min_batches, "min_batches", 1.0)
    if req.demo_share_max < 100:
        terms = {x: 100.0 * float(batch.is_reconstructed_demo) - req.demo_share_max
                 for x, batch in zip(x_vars, cand)}
        add_layered_ub("L3", terms, 0, "demo_share_max", TW)
    add_layered_ub("L3", {yi: 1.0 for yi in lot_y_vars}, float(req.max_batches), "max_batches", 1.0)
    add_layered_ub("L3", {ui: 1.0 for ui in u_vars}, float(req.max_split_bags), "max_split_bags", 1.0)

    b_min_p = min(b.bloom for b in cand)
    b_max_p = max(b.bloom for b in cand)
    b_hi = mb.add_var(b_min_p, b_max_p, vtype="C")
    b_lo = mb.add_var(b_min_p, b_max_p, vtype="C")
    for i, b in enumerate(cand):
        mb.add_constr({b_hi: 1.0, y_vars[i]: -(b.bloom - b_min_p)}, lb=b_min_p)
        mb.add_constr({b_lo: 1.0, y_vars[i]: (b_max_p - b.bloom)}, ub=b_max_p)
    add_layered_ub("L3", {b_hi: 1.0, b_lo: -1.0}, float(req.bloom_spread_max), "bloom_spread_max", 15.0)

    eff_bv = [_effective_bv(b, req.use_calibration) for b in cand]
    add_layered_lb("L1", {x_vars[i]: eff_bv[i][0] - style_bound(req, "bloom_min") for i in range(n)}, 0.0, "bloom_min", TW * 2.0)
    add_layered_ub("L1", {x_vars[i]: eff_bv[i][0] - style_bound(req, "bloom_max") for i in range(n)}, 0.0, "bloom_max", TW * 2.0)
    add_layered_lb("L1", {x_vars[i]: eff_bv[i][1] - style_bound(req, "visc_min") for i in range(n)}, 0.0, "visc_min", TW * 0.05)
    add_layered_ub("L1", {x_vars[i]: eff_bv[i][1] - style_bound(req, "visc_max") for i in range(n)}, 0.0, "visc_max", TW * 0.05)

    dB_p = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
    dB_m = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
    t_b = {x_vars[i]: eff_bv[i][0] - req.bloom_target for i in range(n)}
    t_b[dB_p] = -1.0
    t_b[dB_m] = 1.0
    mb.add_constr(t_b, lb=0.0, ub=0.0)

    dV_p = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
    dV_m = mb.add_var(0.0, highspy.kHighsInf, vtype="C")
    t_v = {x_vars[i]: eff_bv[i][1] - req.visc_target for i in range(n)}
    t_v[dV_p] = -1.0
    t_v[dV_m] = 1.0
    mb.add_constr(t_v, lb=0.0, ub=0.0)

    for bound, measurement, scale in QUALITY_BOUNDS:
        limit = getattr(req, bound)
        terms = {x_vars[i]: getattr(batch, measurement) - limit for i, batch in enumerate(cand)}
        add_bound = add_layered_lb if bound.endswith("_min") else add_layered_ub
        add_bound("L2", terms, 0.0, bound, TW * scale)

    if exclude_batch_sets:
        for prev_set in exclude_batch_sets:
            if len(prev_set) >= 4:
                mb.add_constr({y_vars[idx]: 1.0 for idx in prev_set}, ub=float(len(prev_set) - 2))
            elif len(prev_set) >= 1:
                s_set = set(prev_set)
                terms_cut = {y_vars[idx]: (1.0 if idx in s_set else -1.0) for idx in range(n)}
                mb.add_constr(terms_cut, ub=float(len(prev_set) - 1))

    if exclude_bag_cuts:
        for z_on_list, v_on_list in exclude_bag_cuts:
            tot_active = len(z_on_list) + len(v_on_list)
            if tot_active >= 1:
                bag_cut: Dict[int, float] = {}
                for i_idx, b_idx in z_on_list:
                    bag_cut[z_vars[i_idx][b_idx]] = 1.0
                for i_idx, b_idx in v_on_list:
                    bag_cut[v_vars[i_idx][b_idx]] = 1.0
                for i_idx in range(n):
                    for b_idx in range(len(cand[i_idx].bags)):
                        if (i_idx, b_idx) not in z_on_list:
                            bag_cut[z_vars[i_idx][b_idx]] = bag_cut.get(z_vars[i_idx][b_idx], 0.0) - 1.0
                        if (i_idx, b_idx) not in v_on_list:
                            bag_cut[v_vars[i_idx][b_idx]] = bag_cut.get(v_vars[i_idx][b_idx], 0.0) - 1.0
                mb.add_constr(bag_cut, ub=float(tot_active - 1))

    return _BuiltMilpContext(
        mb=mb, y_vars=y_vars, u_vars=u_vars, x_vars=x_vars,
        lot_x_vars=lot_x_vars, lot_y_vars=lot_y_vars, lot_stocks=list(lot_stock.values()),
        z_vars=z_vars, v_vars=v_vars, s_vars=s_vars,
        weight_range=weight_range, dB_p=dB_p, dB_m=dB_m, dV_p=dV_p, dV_m=dV_m,
        slacks_by_layer=slacks_by_layer,
    )


def _inventory_mass_cost(batch, max_age: float, max_bloom: float, weights: Dict[str, float]) -> float:
    fifo = 1.0 - batch.age_days / max_age
    tail = TAIL_BLOOM_SHARE * batch.bloom / max_bloom + (1.0 - TAIL_BLOOM_SHARE) * min(1.0, batch.stock_kg / TAIL_STOCK_SCALE_KG)
    return weights["w_fifo"] * fifo + weights["w_tail"] * tail + BASE_MASS_COST


def _apply_business_objective(ctx: _BuiltMilpContext, cand: List[BatchItem], req: BlendRequest, strategy_code: str, scale: float = 1.0) -> None:
    if strategy_code == "historical_recipe":
        profile = history_profile(req.spec, req.target_weight_kg)
        assert profile is not None and ctx.weight_range is not None
        center = profile["batches"][1]
        limit = profile["spread"][2]
        deviation = ctx.mb.add_var(0, highspy.kHighsInf, cost=scale)
        ctx.mb.add_constr({**dict.fromkeys(ctx.lot_y_vars, 1), deviation: -1}, ub=center)
        ctx.mb.add_constr({**dict.fromkeys(ctx.lot_y_vars, 1), deviation: 1}, lb=center)
        # Excess cannot exceed the permitted total weight, so its contribution is < 1.
        normalizer = req.target_weight_kg + req.weight_overflow_kg + 1
        excess = ctx.mb.add_var(0, highspy.kHighsInf, cost=scale/normalizer)
        ctx.mb.add_constr({ctx.weight_range: 1, excess: -1}, ub=limit)
        return
    if strategy_code == "uniform_weights":
        assert ctx.weight_range is not None
        ctx.mb.add_cost(ctx.weight_range, scale)
        return
    if strategy_code == "feasible_only":
        return
    if strategy_code == "min_pieces":
        for whole, split in zip(ctx.z_vars, ctx.u_vars):
            for take in whole:
                ctx.mb.add_cost(take, scale)
            ctx.mb.add_cost(split, scale)
        return
    if strategy_code == "min_partial_batches":
        for stock, used, selected in zip(ctx.lot_stocks, ctx.lot_x_vars, ctx.lot_y_vars):
            partial = ctx.mb.add_var(0, 1, cost=scale, vtype="B")
            # R = S*y - x is zero for both unused and completely consumed lots.
            ctx.mb.add_constr({selected: stock, used: -1, partial: -stock}, ub=0)
            ctx.mb.add_constr({selected: stock, used: -1, partial: -1}, lb=0)
        return
    if strategy_code == "min_overweight":
        excess = ctx.mb.add_var(0, req.weight_overflow_kg, cost=scale)
        ctx.mb.add_constr({excess: -1, **dict.fromkeys(ctx.x_vars, 1)}, lb=req.target_weight_kg, ub=req.target_weight_kg)
        return

    tw = float(req.target_weight_kg)
    separate_objectives = {
        "compact_batch": (ctx.lot_y_vars, 1.0),
        "min_split": (ctx.u_vars, 1.0),
        "min_split_weight": (ctx.s_vars, 1.0),
        "min_bloom_error": ((ctx.dB_p, ctx.dB_m), tw * BLOOM_ERROR_SCALE),
        "min_visc_error": ((ctx.dV_p, ctx.dV_m), tw * VISC_ERROR_SCALE),
    }
    if strategy_code in separate_objectives:
        variables, normalizer = separate_objectives[strategy_code]
        for variable in variables:
            ctx.mb.add_cost(variable, scale / normalizer)
        return

    if strategy_code == "min_sources":
        batches_by_source = defaultdict(list)
        for batch, selected in zip(cand, ctx.y_vars):
            batches_by_source[batch.source].append(selected)
        for batch_vars in batches_by_source.values():
            source_used = ctx.mb.add_var(0, 1, cost=scale, vtype="B")
            for selected in batch_vars:
                ctx.mb.add_constr({selected: 1, source_used: -1}, ub=0)
            ctx.mb.add_constr({source_used: 1, **dict.fromkeys(batch_vars, -1)}, ub=0)
        return

    _, _, w = STRATEGY_PROFILES[strategy_code]
    w = dict(w)
    for metric in ("bloom", "visc"):
        if metric in req.disabled_quality:
            w["w_" + metric] = 0.0
    TW = float(req.target_weight_kg)
    for var in (ctx.dB_p, ctx.dB_m):
        ctx.mb.add_cost(var, scale * w["w_bloom"] / (TW * BLOOM_ERROR_SCALE))
    for var in (ctx.dV_p, ctx.dV_m):
        ctx.mb.add_cost(var, scale * w["w_visc"] / (TW * VISC_ERROR_SCALE))

    max_age = max(1.0, max(b.age_days for b in cand))
    max_bloom = max(1.0, max(b.bloom for b in cand))
    for var in ctx.lot_y_vars:
        ctx.mb.add_cost(var, scale * w["w_batch"])
    for i, b in enumerate(cand):
        ctx.mb.add_cost(ctx.u_vars[i], scale * w["w_split"])
        ctx.mb.add_cost(ctx.x_vars[i], scale * _inventory_mass_cost(b, max_age, max_bloom, w) / TW)


def _extract_solution(
    ctx: _BuiltMilpContext,
    outcome: _SolveOutcome,
    cand: List[BatchItem],
    req: BlendRequest,
    strategy_code: str,
    elastic: bool,
    elapsed_ms: float,
    sol_id: str,
) -> Tuple[RecipeSolution, List[int], Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]]:
    vals = outcome.values
    assert vals is not None
    selected_indices: List[int] = []
    z_active: List[Tuple[int, int]] = []
    v_active: List[Tuple[int, int]] = []
    details: List[SelectedBatchDetail] = []
    applied_exceptions: List[str] = []

    for i, b in enumerate(cand):
        used_kg = int(round(vals[ctx.x_vars[i]]))
        if used_kg <= 0:
            continue
        selected_indices.append(i)

        whole_picked: List[int] = []
        split_orig = 0
        split_taken = 0
        rem_bags: List[int] = []

        s_val_batch = int(round(vals[ctx.s_vars[i]]))
        for idx_b, w_bag in enumerate(b.bags):
            z_on = vals[ctx.z_vars[i][idx_b]] > 0.5
            v_on = vals[ctx.v_vars[i][idx_b]] > 0.5
            if z_on:
                whole_picked.append(w_bag)
                z_active.append((i, idx_b))
            elif v_on and s_val_batch > 0:
                split_orig = w_bag
                split_taken = s_val_batch
                v_active.append((i, idx_b))
                if w_bag - s_val_batch > 0:
                    rem_bags.append(w_bag - s_val_batch)
            else:
                rem_bags.append(w_bag)

        calc_kg = sum(whole_picked) + split_taken
        used_kg = calc_kg if calc_kg > 0 else used_kg
        pieces_cnt = len(whole_picked) + (1 if split_taken > 0 else 0)
        split_left = max(0, split_orig - split_taken)
        rem_stock = b.stock_kg - used_kg
        qty_disp = f"{used_kg}" if used_kg >= b.orig_weight_kg else f"{used_kg}/{b.orig_weight_kg}"

        if split_taken > 0:
            if whole_picked:
                order_rem = f"{split_taken}（{split_orig}）+" + "+".join(str(w0) for w0 in whole_picked)
                wh_guide = (
                    f"整领 {len(whole_picked)} 袋 ({'+'.join(str(w0) for w0 in whole_picked)}) "
                    f"+ 拆 [{split_orig}] 袋取 {split_taken}kg（余 {split_left}kg 回库）"
                )
            else:
                order_rem = f"{split_taken}（{split_orig}）"
                wh_guide = f"拆 [{split_orig}] 袋称取 {split_taken}kg（余 {split_left}kg 回库）"
        else:
            if rem_stock == 0:
                order_rem = ""
                wh_guide = f"全批整领 {len(whole_picked)} 袋 ({'+'.join(str(w0) for w0 in whole_picked)})，零拆包清批"
            else:
                order_rem = "整袋:" + "+".join(str(w0) for w0 in whole_picked) if len(whole_picked) > 1 else f"整袋:{whole_picked[0]}"
                wh_guide = f"整领 {len(whole_picked)} 袋 ({'+'.join(str(w0) for w0 in whole_picked)})，无需拆包"

        details.append(SelectedBatchDetail(
            batch_id=b.batch_id,
            storage_unit_id=b.storage_unit_id,
            source_row=b.source_row,
            source=b.source,
            extraction_pass=b.extraction_pass,
            test_date=b.test_date,
            age_days=b.age_days,
            orig_weight_kg=b.orig_weight_kg,
            stock_kg=b.stock_kg,
            bags_raw=b.bags_raw,
            used_kg=used_kg,
            weight_ratio_pct=0.0,
            pieces_count=pieces_cnt,
            whole_bags_picked=whole_picked,
            split_bag_orig_kg=split_orig,
            split_taken_kg=split_taken,
            split_leftover_kg=split_left,
            remaining_bags_after=rem_bags,
            remaining_stock_kg=rem_stock,
            qty_display=qty_disp,
            order_remark=order_rem,
            warehouse_guide=wh_guide,
            bloom=b.bloom,
            viscosity=b.viscosity,
            color=b.color,
            moisture=b.moisture,
            viscosity_drop=b.viscosity_drop,
            ph=b.ph,
            conductivity=b.conductivity,
            iph=b.iph,
            ash=b.ash, peroxide=b.peroxide,
            so2=b.so2,
            chromium=b.chromium,
            so2_calc=b.effective_so2,
            chromium_calc=b.effective_chromium,
            trans_450=b.trans_450,
            trans_620=b.trans_620,
            black_spots=b.black_spots,
            fibers=b.fibers,
            impurity_raw=b.impurity_raw,
            micro_status=b.micro_status,
            bacteria_str=b.bacteria_str,
            mold_str=b.mold_str,
            ecoli_str=b.ecoli_str,
            salmonella_str=b.salmonella_str,
            missing_safety_fields=list(b.missing_safety_fields),
            imputed_fields=list(b.imputed_fields), unit_cost_per_kg=b.unit_cost_per_kg,
            is_reconstructed_demo=b.is_reconstructed_demo,
            tail_clear_exempted=False,
            so2_source_header=b.so2_source_header, so2_source_value=b.so2_source_value,
        ))

    tot_kg = sum(d.used_kg for d in details)
    lot_weights: Dict[str, int] = defaultdict(int)
    lot_stock: Dict[str, int] = defaultdict(int)
    for b in cand:
        lot_stock[b.batch_id] += b.stock_kg
    for d in details:
        d.weight_ratio_pct = round(100.0 * d.used_kg / max(1, tot_kg), 2)
        lot_weights[d.batch_id] += d.used_kg
    tail_lots = {bid for bid, weight in lot_weights.items()
                 if req.allow_tail_full_clear and weight == lot_stock[bid] and weight < req.min_use_kg}
    for bid in sorted(tail_lots):
        applied_exceptions.append(f"批次 `{bid}` 应用尾料整批清仓豁免（{lot_weights[bid]}kg < 起配量 {req.min_use_kg}kg）")
    for d in details:
        d.tail_clear_exempted = d.batch_id in tail_lots

    def w_avg(fn) -> float:
        return sum(d.used_kg * fn(d) for d in details) / max(1, tot_kg)

    w_bloom = w_avg(lambda d: d.bloom)
    w_visc = w_avg(lambda d: d.viscosity)
    cal_bloom = w_avg(lambda d: d.bloom * SOURCE_CALIBRATION.get(d.source, (1.0, 1.0))[0])
    cal_visc = w_avg(lambda d: d.viscosity * SOURCE_CALIBRATION.get(d.source, (1.0, 1.0))[1])
    eff_bloom = cal_bloom if req.use_calibration else w_bloom
    eff_visc = cal_visc if req.use_calibration else w_visc
    bloom_spread = (max(d.bloom for d in details) - min(d.bloom for d in details)) if details else 0.0

    # Recompute business violations from the actual picked bags, independently of
    # the solver's auxiliary slacks (unoptimized slack variables can be oversized).
    measured = {key: w_avg(lambda d: getattr(d, attr)) for key, attr, _ in QUALITY_BOUNDS}
    measured.update(bloom_min=eff_bloom, bloom_max=eff_bloom, visc_min=eff_visc, visc_max=eff_visc,
                    max_batches=len(lot_weights), max_split_bags=len(v_active), bloom_spread_max=bloom_spread)
    if not req.recipe_only:
        measured.update(so2_max=w_avg(lambda d: d.so2_calc), chromium_max=w_avg(lambda d: d.chromium_calc))
    measured["min_batches"] = len(lot_weights)
    measured["demo_share_max"] = 100 * sum(d.used_kg for d in details if d.is_reconstructed_demo) / tot_kg
    if req.max_weight_spread_kg is not None:
        picked = lot_weights.values()
        measured["max_weight_spread_kg"] = max(picked) - min(picked)
    violations = {}
    for key, actual in measured.items():
        if key in req.omitted_quality_bounds or key.removesuffix("_min").removesuffix("_max") in req.disabled_quality:
            continue
        bound = style_bound(req, key)
        excess = bound - actual if (key.endswith("_min") or key == "min_batches") else actual - bound
        if excess > 1e-7:
            violations[key] = excess
    if not isolated({d.source for d in details}, req.style_profile.get("incompatible_sources", [])):
        violations["incompatible_sources"] = 1
    underweight = max((req.min_use_kg - weight for bid, weight in lot_weights.items() if bid not in tail_lots), default=0)
    if underweight > 0:
        violations["min_use_kg"] = underweight

    block_reasons: List[str] = []
    if not req.recipe_only:
        if req.disabled_quality:
            block_reasons.append("本单停用质量指标（" + "、".join(req.disabled_quality) + "），须按已批准的成品规格复核。")
        if elastic or len(violations) > 0:
            block_reasons.append("当前为弹性松弛诊断参考候选（违反原始严格约束），禁止作为生产指令签发")
        demo_batches = [d.batch_id for d in details if d.is_reconstructed_demo]
        if demo_batches:
            block_reasons.append(f"含历史核销台账演示重建批次 ({', '.join(demo_batches[:4])})，需使用真实盘点库存后签发")
        perox_nonzero = [d.batch_id for d in details if d.peroxide is not None and d.peroxide > STATUTORY_SAFETY_CEILINGS["peroxide_issuable_max"] + 1e-9]
        if perox_nonzero:
            block_reasons.append(f"含过氧化物实测值 > 0 的批次 ({', '.join(perox_nonzero[:4])})，违反现行‘不得显蓝色(=0)’签发红线")
        pending_micro_b = [f"{d.batch_id}({d.micro_status})" for d in details if d.micro_status != "PASS"]
        if pending_micro_b:
            block_reasons.append(f"含微生物非 PASS 批次 [{', '.join(pending_micro_b)}]，须实验室复检合格确认后签发")
        missing_saf_b = []
        for d in details:
            missing = list(d.missing_safety_fields)
            for key, label in (("peroxide", "过氧化物"), ("so2", "二氧化硫"), ("chromium", "铬")):
                if getattr(d, key) is None and not any(label in name for name in missing):
                    missing.append(label)
            if missing:
                missing_saf_b.append(f"{d.batch_id}({','.join(missing)})")
        if missing_saf_b:
            block_reasons.append(f"入选批次存在未检/待确认安全字段 [{'; '.join(missing_saf_b)}]，须 QC 核准确认")
        imputed_b = [f"{d.batch_id}({','.join(d.imputed_fields)})" for d in details if d.imputed_fields]
        if imputed_b:
            block_reasons.append(f"入选批次存在分位数保守预估字段 [{'; '.join(imputed_b)}]，不可用预估值直接签发")

    is_strict = (not elastic) and (len(violations) == 0)
    can_issue = not req.recipe_only and is_strict and (len(block_reasons) == 0)

    if not is_strict:
        disp_code, disp_label = "DIAGNOSTIC_REFERENCE_ONLY", "诊断参考 · 禁止签发"
    elif req.recipe_only:
        disp_code, disp_label = "RECIPE_ONLY", "配方方案"
    elif can_issue:
        disp_code, disp_label = "ISSUABLE_AUDIT_READY", "可进入签发审核"
    else:
        disp_code, disp_label = "COMPUTED_PENDING_QA_REVIEW", "计算可行 · 待人工复核(禁直接扣库签发)"

    if (req.workshop and not req.workshop.get("single_source",True)) or (req.recipe_only and len({i.source for i in details})>1):
        can_issue=False
        disp_code,disp_label="TRIAL_ONLY","仅供小样试混"
        block_reasons.append("需实测跨工艺混配结果")

    base_title, prof_desc, _ = STRATEGY_PROFILES.get(strategy_code, STRATEGY_PROFILES["balanced"])
    if elastic:
        prof_name = "诊断预览 · 词典序分层违约候选"
        prof_desc = "严格约束已证无解，按 L1 ≫ L2 ≫ L3 词典序分层求得的参考方案（同层单项系帕累托分配之一，禁止直接签发）。"
    else:
        prof_name = base_title

    sig_parts = sorted((d.batch_id, d.storage_unit_id, sorted(d.whole_bags_picked),
                        d.split_taken_kg, d.split_bag_orig_kg) for d in details)
    bag_sig = json.dumps(sig_parts, separators=(",", ":"), ensure_ascii=False)

    sol_obj = RecipeSolution(
        solution_id=sol_id,
        strategy_code="elastic_fallback" if elastic else strategy_code,
        strategy_name=prof_name,
        strategy_desc=prof_desc,
        disposition_status=disp_code,
        disposition_label=disp_label,
        comparison_vs_primary="",
        is_feasible_strict=is_strict,
        can_issue_order=can_issue,
        issuance_block_reasons=block_reasons,
        applied_exceptions=applied_exceptions,
        solve_status=outcome.status,
        objective_scope="RELAXED_DIAGNOSTIC" if elastic else "FULL_FEASIBLE_REGION",
        mip_gap_pct=outcome.mip_gap * 100.0,
        primal_bound=outcome.primal_bound,
        dual_bound=outcome.dual_bound,
        rel_tol_pct=outcome.rel_tol * 100.0,
        abs_tol=outcome.abs_tol,
        max_constr_residual=outcome.max_constr_res,
        max_int_residual=outcome.max_int_res,
        solve_time_ms=round(elapsed_ms, 1),
        total_kg=tot_kg,
        batch_count=len(lot_weights),
        lot_weights_kg=dict(lot_weights),
        partial_batch_count=sum(weight < lot_stock[bid] for bid, weight in lot_weights.items()),
        total_pieces=sum(d.pieces_count for d in details),
        split_bag_count=sum(1 for d in details if d.split_taken_kg > 0),
        weighted_bloom=round(w_bloom, 2),
        calibrated_bloom=round(cal_bloom, 2),
        effective_bloom=round(eff_bloom, 2),
        bloom_dev=round(eff_bloom - req.bloom_target, 2),
        bloom_spread=round(bloom_spread, 1),
        weighted_visc=round(w_visc, 4),
        calibrated_visc=round(cal_visc, 4),
        effective_visc=round(eff_visc, 4),
        visc_dev=round(eff_visc - req.visc_target, 4),
        weighted_color=round(w_avg(lambda d: d.color), 2),
        weighted_moisture=round(w_avg(lambda d: d.moisture), 2),
        weighted_visc_drop=round(w_avg(lambda d: d.viscosity_drop), 2),
        weighted_ph=round(w_avg(lambda d: d.ph), 2),
        weighted_cond=round(w_avg(lambda d: d.conductivity), 1),
        weighted_iph=round(w_avg(lambda d: d.iph), 2),
        weighted_so2=None if req.recipe_only else round(w_avg(lambda d: d.so2_calc), 2),
        weighted_chromium=None if req.recipe_only else round(w_avg(lambda d: d.chromium_calc), 3),
        weighted_trans_450=round(w_avg(lambda d: d.trans_450), 2),
        weighted_trans_620=round(w_avg(lambda d: d.trans_620), 2),
        weighted_black=round(w_avg(lambda d: d.black_spots), 2),
        weighted_fiber=round(w_avg(lambda d: d.fibers), 2),
        avg_age_days=round(w_avg(lambda d: d.age_days), 1),
        bag_signature=bag_sig,
        items=details,
        qa_checks=[],
        violations=violations,
    )
    sol_obj.qa_checks = build_qa_checks(sol_obj, req, measured)
    for key,limits in req.attributes.items():
        if key not in attributes.NUMBERS or not any(side in limits for side in ("mix_min","mix_max")):continue
        value=w_avg(lambda row:getattr(row,key))
        lo,hi=limits.get("mix_min",-math.inf),limits.get("mix_max",math.inf)
        name,unit=attributes.NUMBERS[key]
        rule=" · ".join(part for part in (f"≥ {lo:g}" if math.isfinite(lo) else "",f"≤ {hi:g}" if math.isfinite(hi) else "") if part)
        ok=lo-1e-7<=value<=hi+1e-7
        sol_obj.qa_checks.append(QualityCheckItem("attribute_"+key,name,value,unit,rule,"GREEN" if ok else "RED","按实际投料复算"))
        if not ok:sol_obj.violations["attribute_"+key]=max(lo-value,value-hi)

    return sol_obj, selected_indices, (z_active, v_active)


VALID_SOLVE_STATUSES = ("OPTIMAL_EXACT", "OPTIMAL_TOLERANCE", "FEASIBLE_TIME_LIMIT")


def _certify_two_lot_solution(cand, req, mode, deadline, sol_id):
    """Witness search only. A strict solution at a universal lower bound certifies the full pool."""
    if (len(cand) < 200 or mode not in {"min_sources", "uniform_weights", "compact_batch"}
            or not req.min_batches <= 2 <= req.max_batches or len(req.locked_batches) > 2):
        return None
    # Omitting locations of a selected lot would change minimum-use and tail-clear semantics.
    if len({b.batch_id for b in cand}) != len(cand):
        return None
    if mode == "compact_batch" and req.min_batches != 2:
        return None
    by_weight = defaultdict(list)
    for i, b in enumerate(cand):
        by_weight[b.stock_kg].append(i)
    locks = set(req.locked_batches)
    for i, a in enumerate(cand):
        for j in by_weight.get(req.target_weight_kg - a.stock_kg, ()):
            if time.monotonic() >= deadline:
                return None
            if j <= i:
                continue
            b = cand[j]
            if not locks <= {a.batch_id, b.batch_id}:
                continue
            spread = abs(a.stock_kg - b.stock_kg)
            if req.max_weight_spread_kg is not None and spread > req.max_weight_spread_kg:
                continue
            if (mode == "uniform_weights" and spread) or (mode == "min_sources" and a.source != b.source):
                continue
            p, q = _effective_bv(a, req.use_calibration), _effective_bv(b, req.use_calibration)
            bloom, visc = [(a.stock_kg * p[k] + b.stock_kg * q[k]) / req.target_weight_kg for k in (0, 1)]
            if ("bloom" not in req.disabled_quality and not req.bloom_min <= bloom <= req.bloom_max
                    or "visc" not in req.disabled_quality and not req.visc_min <= visc <= req.visc_max):
                continue
            # Exact target already consumes both units completely. Validate all other requirements in the native model.
            _, sol, used, cuts = solve_strict_single([a, b], req, strategy_code=mode,
                                                      time_limit=deadline-time.monotonic(), sol_id=sol_id)
            if sol is None:
                continue
            actual = {"compact_batch": sol.batch_count, "min_sources": len({it.source for it in sol.items}),
                      "uniform_weights": max(sol.lot_weights_kg.values()) - min(sol.lot_weights_kg.values())}[mode]
            floor = {"compact_batch": 2, "min_sources": 1, "uniform_weights": 0}[mode]
            if actual != floor:
                continue
            sol.solve_status = "OPTIMAL_EXACT"
            sol.primal_bound = sol.dual_bound = float(floor)
            sol.mip_gap_pct = 0.0
            sol.optimality_proof = "STRICT_WITNESS_AT_GLOBAL_LOWER_BOUND"
            indices = (i, j)
            whole, split = cuts
            return sol.solve_status, sol, [indices[k] for k in used], (
                [(indices[k], bag) for k, bag in whole], [(indices[k], bag) for k, bag in split])
    return None


def _priced(pool):
    return all(isinstance(b.unit_cost_per_kg, (int, float)) and math.isfinite(b.unit_cost_per_kg)
               and b.unit_cost_per_kg >= 0 for b in pool)


def _precision_scale(req, metric, side):
    """Use the customer's allowed deviation on the measured side of the target."""
    suffix = "_max" if side > 0 else "_min"
    field = metric + suffix
    tolerance = side * (getattr(req, field) - getattr(req, metric + "_target"))
    if field not in req.omitted_quality_bounds and tolerance > 0:
        return tolerance
    return BLOOM_ERROR_SCALE if metric == "bloom" else VISC_ERROR_SCALE


def _priority_solve(ctx, cand, req, deadline, record_trace):
    """Solve in order, locking each optimum. A timed-out lower stage retains the last verified witness."""
    model = ctx.mb
    stages = []
    precision = {}
    for key, pair in (("bloom", (ctx.dB_p, ctx.dB_m)), ("visc", (ctx.dV_p, ctx.dV_m))):
        if key in req.precision_targets:
            for side, var in zip((1, -1), pair):
                precision[var] = 1 / _precision_scale(req, key, side)
    if precision:
        stages.append(("precision", precision))
    if _priced(cand):
        stages.append(("material_cost", {x: b.unit_cost_per_kg for x, b in zip(ctx.x_vars, cand)}))
    stages.append(("batch_count", dict.fromkeys(ctx.lot_y_vars, 1.)))
    requested = req.style_profile.get("objectives", [])
    rotation_label = "库存轮转"
    if requested:
        available = dict(stages)
        if "inventory_rotation" in requested:
            basis, days = rotation_costs(cand)
            rotation_label += f"（{basis}）"
            available["rotation"] = dict(zip(ctx.x_vars, days))
        keys = {"cost_first": "material_cost", "inventory_rotation": "rotation", "batch_lean": "batch_count"}
        stages = [(keys[name], available[keys[name]]) for name in requested]
    if req.workshop.get("fifo") and not requested:
        oldest=max(b.age_days for b in cand)
        stages.append(("rotation",{v:oldest-b.age_days for v,b in zip(ctx.x_vars,cand)}))
    storage = req.style_profile.get("preferred_storage_units")
    if storage:
        stages.insert(0, ("storage", {x: float(b.storage_unit_id not in storage) for x, b in zip(ctx.x_vars, cand)}))
    if not requested and req.use_history_preference and history_profile(req.spec, req.target_weight_kg):
        _apply_business_objective(ctx, cand, req, "historical_recipe")
        stages.append(("history", {i: c for i, c in enumerate(model.col_cost) if c}))
    units = {"precision": "分", "material_cost": "元", "batch_count": "批", "history": "分"}
    labels = {"precision": "目标偏差", "material_cost": "原料总成本", "batch_count": "入选批数", "history": "历史配料习惯"}
    labels["storage"], units["storage"] = "优先库位以外投料", "kg"
    labels["rotation"], units["rotation"] = rotation_label, "天·kg"
    records = [{"key": k, "label": labels[k], "status": "NOT_RUN"} for k, _ in stages]
    best = None
    physical_integer_vars = set(ctx.x_vars) | {i for i, discrete in enumerate(model.col_is_int) if discrete}
    for (key, terms), record in zip(stages, records):
        per_kg = key == "precision" or (key=="rotation" and req.workshop.get("fifo") and not requested)
        fractional = per_kg and bool(req.weight_overflow_kg)
        ratio = 0.
        while True:
            # For variable total mass, minimize the true blend deviation A/T.
            # Dinkelbach iterations solve A-r*T until the current ratio is optimal.
            model.clear_costs()
            factor = req.target_weight_kg if key == "precision" else 1
            costs = {i: c/factor for i, c in terms.items()}
            if fractional:
                costs.update({i:costs.get(i,0)-ratio/factor for i in ctx.x_vars})
            for i, c in costs.items():
                model.add_cost(i, c)
            stage_trace = SearchTrace(label=labels[key], unit=units[key]) if record_trace and not fractional else None
            model.trace = stage_trace
            out = model.solve(deadline=deadline)
            record["status"] = out.status
            if stage_trace:
                mix = model.composition(out.values) if out.values is not None else []
                record["trace"] = stage_trace.finish(out.status, out.primal_bound if mix else None,
                                                     out.dual_bound if mix else None, mix)
            if out.values is None or out.status not in VALID_SOLVE_STATUSES:
                if best is None:
                    return out, records
                if out.status not in ("TIMEOUT_NO_SOLUTION", "FEASIBLE_TIME_LIMIT"):
                    return _SolveOutcome("SOLVER_ERROR", None), records
                best.status = "FEASIBLE_TIME_LIMIT"
                return best, records
            # Lot-weight columns are continuous aliases of integer bag allocations.
            # A tiny primal residual scaled by price can exclude the incumbent at the next stage.
            value = math.fsum((round(out.values[i]) if i in physical_integer_vars else out.values[i]) * c
                              for i, c in terms.items())
            mass = sum(round(out.values[i]) for i in ctx.x_vars)
            score = value / mass if per_kg else value
            # A limited ratio iteration can return a worse witness than its starting point.
            if not fractional or best is None or "value" not in record or score <= record["value"]:
                best = out
                record["value"] = score
            if out.status == "FEASIBLE_TIME_LIMIT":
                best.status = out.status
                return best, records
            if not fractional or abs(score-ratio) <= 1e-9 or score <= 1e-10:
                lock = dict(terms)
                upper = value
                if fractional:
                    lock.update({i:lock.get(i,0)-score for i in ctx.x_vars})
                    upper = 0.
                model.add_constr(lock, ub=upper + 1e-7)
                break
            ratio = score
    return best, records


def solve_strict_single(
    cand: List[BatchItem],
    req: BlendRequest,
    strategy_code: str = "balanced",
    exclude_batch_sets: Optional[List[List[int]]] = None,
    exclude_bag_cuts: Optional[List[Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]]] = None,
    time_limit: float = 1.4,
    sol_id: str = "SOL-1",
    trace: Optional[SearchTrace] = None,
) -> Tuple[str, Optional[RecipeSolution], List[int], Optional[Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]]]:
    t0 = time.monotonic()
    if time_limit <= 0:
        return "TIMEOUT_NO_SOLUTION", None, [], None
    if not req.style_profile and not exclude_batch_sets and not exclude_bag_cuts:
        proved = _certify_two_lot_solution(cand, req, strategy_code, t0 + min(0.6, time_limit * 0.08), sol_id)
        if proved is not None:
            proved[1].solve_time_ms = (time.monotonic() - t0) * 1000
            return proved
    ctx = _construct_milp_context(
        cand, req, exclude_batch_sets=exclude_batch_sets, exclude_bag_cuts=exclude_bag_cuts,
        elastic=False, balance_weights=(strategy_code in ("uniform_weights", "historical_recipe") or (strategy_code=="customer_priority" and req.use_history_preference)), time_limit=time_limit, mip_rel_gap=0.0, mip_abs_gap=1e-8,
    )
    stages = []
    ctx.mb.composition = lambda vec: lot_mix(([round(vec[v]) for v in ctx.x_vars],), cand)
    if strategy_code == "customer_priority":
        outcome, stages = _priority_solve(ctx, cand, req, t0 + time_limit, trace is not None)
    else:
        _apply_business_objective(ctx, cand, req, strategy_code)
        ctx.mb.trace = trace
        outcome = ctx.mb.solve(deadline=t0 + time_limit)
    elapsed_ms = (time.monotonic() - t0) * 1000.0
    if outcome.values is not None and outcome.status in VALID_SOLVE_STATUSES:
        sol, s_idx, bag_cut = _extract_solution(ctx, outcome, cand, req, strategy_code, elastic=False, elapsed_ms=elapsed_ms, sol_id=sol_id)
        if stages:
            sol.priority_stages = stages
            # Bounds use different units at each stage. Only stage-specific bounds are meaningful.
            sol.primal_bound = sol.dual_bound = sol.mip_gap_pct = math.nan
        selected = {item.batch_id for item in sol.items}
        if (sol.violations or not set(req.locked_batches) <= selected or selected.intersection(req.excluded_batches)
                or not req.target_weight_kg <= sol.total_kg <= req.target_weight_kg + req.weight_overflow_kg
                or any(item.remaining_stock_kg < 0 or sum(item.remaining_bags_after) != item.remaining_stock_kg
                       for item in sol.items)):
            return "SOLVER_ERROR", None, [], None
        return outcome.status, sol, s_idx, bag_cut
    return outcome.status, None, [], None


def solve_lexicographic_elastic(
    cand: List[BatchItem], req: BlendRequest, time_limit_per_stage: float = 0.6, sol_id: str = "DIAG-1",
    *, deadline: Optional[float] = None,
) -> Tuple[str, Optional[RecipeSolution], Dict[str, Tuple[str, float]]]:
    t0 = time.monotonic()
    if deadline is None:
        deadline = t0 + 3 * time_limit_per_stage
    layer_info = {layer: ("NOT_RUN", math.inf) for layer in ("L1", "L2", "L3")}
    if deadline <= t0:
        return "TIMEOUT_NO_SOLUTION", None, layer_info
    ctx = _construct_milp_context(
        cand, req, elastic=True, time_limit=time_limit_per_stage,
        mip_rel_gap=0.0, mip_abs_gap=1e-6,
    )
    final_out = None
    for layer in layer_info:
        terms = {idx: 1.0 / divisor for idx, divisor in ctx.slacks_by_layer[layer].values()}
        ctx.mb.clear_costs()
        for idx, cost in terms.items():
            ctx.mb.add_cost(idx, cost)
        out = ctx.mb.solve(deadline=deadline)
        if out.values is None:
            layer_info[layer] = (out.status, math.inf)
            if final_out is None:
                return out.status, None, layer_info
            break  # A later priority must not bypass this unoptimized level.
        final_out = out
        layer_info[layer] = (out.status, round(out.mip_gap * 100.0, 4))
        attained = math.fsum(cost * out.values[idx] for idx, cost in terms.items())
        ctx.mb.add_constr(terms, ub=attained + 1e-5)

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    sol, _, _ = _extract_solution(ctx, final_out, cand, req, "balanced", elastic=True, elapsed_ms=elapsed_ms, sol_id=sol_id)
    return final_out.status, sol, layer_info


def build_qa_checks(sol: RecipeSolution, req: BlendRequest, measured: Optional[Dict[str, float]] = None) -> List[QualityCheckItem]:
    if measured is None:
        # Direct callers can rebuild the same checks from the serialized item measurements.
        total = sum(item.used_kg for item in sol.items)
        if not total:
            return []
        def average(field: str) -> float:
            return sum(item.used_kg * getattr(item, field) for item in sol.items) / total
        measured = {key: average(field) for key, field, _ in QUALITY_BOUNDS}
        factors = SOURCE_CALIBRATION if req.use_calibration else {}
        measured.update(
            bloom_min=sum(item.used_kg * item.bloom * factors.get(item.source, (1, 1))[0] for item in sol.items) / total,
            visc_min=sum(item.used_kg * item.viscosity * factors.get(item.source, (1, 1))[1] for item in sol.items) / total,
            bloom_spread_max=max(item.bloom for item in sol.items)-min(item.bloom for item in sol.items),
        )
        if not req.recipe_only:
            measured.update(so2_max=average("so2_calc"), chromium_max=average("chromium_calc"))
    checks: List[QualityCheckItem] = []

    def check_range(key: str, name: str, val: float, lo: float, hi: float, unit: str, tgt: Optional[float] = None) -> None:
        if val < lo - 1e-7 or val > hi + 1e-7:
            st = "RED"
            msg = f"超界 ({val - hi:+.2f}{unit})" if val > hi else f"不足 ({val - lo:+.2f}{unit})"
        else:
            span = max(1e-6, hi - lo)
            edge_dist = min(val - lo, hi - val) / span
            st = "YELLOW" if edge_dist < 0.12 else "GREEN"
            msg = f"距目标 {val - tgt:+.2f}{unit}" if tgt is not None else "安全裕度充足"
        metric = "visc" if key == "viscosity" else key
        limits = [s for s in ("min", "max") if f"{metric}_{s}" not in req.omitted_quality_bounds]
        rule = {"min": f"≥ {lo}", "max": f"≤ {hi}", "min,max": f"[{lo}, {hi}]", "": ""}[",".join(limits)]
        if tgt is not None and f"{metric}_target" not in req.omitted_quality_bounds:
            rule = (rule + f" 目标 {tgt}").strip()
        checks.append(QualityCheckItem(key, name, round(val, 9), unit, rule, st, msg))

    def check_max(key: str, name: str, val: float, hi: float, unit: str) -> None:
        if val > hi + 1e-7:
            st, msg = "RED", f"超标 +{val - hi:.2f}{unit}"
        elif val > hi * 0.92:
            st, msg = "YELLOW", f"临界 (余量 {hi - val:.2f}{unit})"
        else:
            st, msg = "GREEN", f"余量 {hi - val:.2f}{unit}"
        checks.append(QualityCheckItem(key, name, round(val, 9), unit, f"≤ {hi}", st, msg))

    def check_min(key: str, name: str, val: float, lo: float, unit: str) -> None:
        if val < lo - 1e-7:
            st, msg = "RED", f"偏低 {val - lo:.2f}{unit}"
        elif val < lo + max(0.5, lo * 0.015):
            st, msg = "YELLOW", f"贴边 (+{val - lo:.2f}{unit})"
        else:
            st, msg = "GREEN", f"富余 +{val - lo:.2f}{unit}"
        checks.append(QualityCheckItem(key, name, round(val, 9), unit, f"≥ {lo}", st, msg))

    b_label = "校准预测冻力 (Bloom)" if req.use_calibration else "加权冻力 (Bloom)"
    v_label = "校准预测勃氏粘度" if req.use_calibration else "加权勃氏粘度"
    b_target = req.bloom_target if req.preferred_strategy != "customer_priority" or "bloom" in req.precision_targets else None
    v_target = req.visc_target if req.preferred_strategy != "customer_priority" or "visc" in req.precision_targets else None
    check_range("bloom", b_label, measured["bloom_min"], style_bound(req,"bloom_min"), style_bound(req,"bloom_max"), "g", b_target)
    check_range("viscosity", v_label, measured["visc_min"], style_bound(req,"visc_min"), style_bound(req,"visc_max"), "mPa·s", v_target)
    check_max("bloom_spread", "半成品冻力极差", measured["bloom_spread_max"], req.bloom_spread_max, "g")
    check_max("visc_drop", "加权粘度下降", measured["visc_drop_max"], req.visc_drop_max, "%")
    check_max("cond", "加权电导率", measured["cond_max"], req.cond_max, "μS/cm")
    check_max("moisture", "加权水份", measured["moisture_max"], req.moisture_max, "%")
    check_range("ph", "加权 pH 值", measured["ph_min"], req.ph_min, req.ph_max, "")
    check_max("color", "加权色泽", measured["color_max"], req.color_max, "号")
    check_min("trans_450", "透光率 (450nm)", measured["trans_450_min"], req.trans_450_min, "%")
    check_min("trans_620", "透光率 (620nm)", measured["trans_620_min"], req.trans_620_min, "%")
    check_max("black", "物理杂质·黑点", measured["black_max"], req.black_max, "个")
    check_max("fiber", "物理杂质·纤维", measured["fiber_max"], req.fiber_max, "根")
    if not req.recipe_only:
        check_max("so2", "加权二氧化硫 (L0红线)", measured["so2_max"], req.so2_max, "ppm")
        check_max("chromium", "加权铬含量 (L0红线)", measured["chromium_max"], req.chromium_max, "ppm")
    estimated_metrics = {field for item in sol.items for field in item.imputed_fields}
    if any(item.so2 is None for item in sol.items):
        estimated_metrics.add("so2")
    if any(item.chromium is None for item in sol.items):
        estimated_metrics.add("chromium")
    measurement_by_key = {key.removesuffix("_min").removesuffix("_max"): field
                          for key, field, _ in QUALITY_BOUNDS}
    for check in checks:
        if measurement_by_key.get(check.metric_key, check.metric_key) in estimated_metrics:
            check.evidence_status = "INCLUDES_ESTIMATES"
            check.status = "RED" if check.status == "RED" else "YELLOW"
            check.margin_desc = "含估算系数，需补充实测复核；" + check.margin_desc
    disabled = {"viscosity" if key == "visc" else key for key in req.disabled_quality}
    return [check for check in checks if check.metric_key not in disabled]


VIOLATION_META = {
    "min_batches": ("至少使用批数", "批", "min_batches", "down", "L3"),
    "demo_share_max": ("演示批次合计占比上限", "%", "demo_share_max", "up", "L3"),
    "max_weight_spread_kg": ("批间投料量差上限", "kg", "max_weight_spread_kg", "up", "L3"),
    "max_batches": ("最大混用批数", "批", "max_batches", "up", "L3"),
    "max_split_bags": ("允许拆袋上限", "袋", "max_split_bags", "up", "L3"),
    "min_use_kg": ("单批最小起配量", "kg", "min_use_kg", "down", "L3"),
    "bloom_spread_max": ("半成品冻力最大极差", "g", "bloom_spread_max", "up", "L3"),
    "color_max": ("加权色泽上限", "号", "color_max", "up", "L2"),
    "moisture_max": ("加权水份上限", "%", "moisture_max", "up", "L2"),
    "visc_drop_max": ("粘度下降上限", "%", "visc_drop_max", "up", "L2"),
    "ph_min": ("加权 pH 下限", "", "ph_min", "down", "L2"),
    "ph_max": ("加权 pH 上限", "", "ph_max", "up", "L2"),
    "cond_max": ("加权电导率上限", "μS/cm", "cond_max", "up", "L2"),
    "trans_450_min": ("450nm 透光率下限", "%", "trans_450_min", "down", "L2"),
    "trans_620_min": ("620nm 透光率下限", "%", "trans_620_min", "down", "L2"),
    "black_max": ("黑点杂质上限", "个", "black_max", "up", "L2"),
    "fiber_max": ("纤维杂质上限", "根", "fiber_max", "up", "L2"),
    "bloom_min": ("成品冻力下限", "g", "bloom_min", "down", "L1"),
    "bloom_max": ("成品冻力上限", "g", "bloom_max", "up", "L1"),
    "visc_min": ("成品勃氏粘度下限", "mPa·s", "visc_min", "down", "L1"),
    "visc_max": ("成品勃氏粘度上限", "mPa·s", "visc_max", "up", "L1"),
}


def _rank_candidates(solutions: List[RecipeSolution], modes: List[str], eligible: List[BatchItem],
                     req: BlendRequest, target_k: int) -> List[RecipeSolution]:
    """Score every sampled recipe under the same eligible pool and original objectives."""
    max_age = max(1.0, max(b.age_days for b in eligible))
    max_bloom = max(1.0, max(b.bloom for b in eligible))
    for sol in solutions:
        weights = sol.lot_weights_kg.values()
        deviations = [_effective_bv(item, req.use_calibration) for item in sol.items]
        bloom = abs(math.fsum((q[0]-req.bloom_target)*item.used_kg for q, item in zip(deviations, sol.items)))
        visc = abs(math.fsum((q[1]-req.visc_target)*item.used_kg for q, item in zip(deviations, sol.items)))
        bloom /= BLOOM_ERROR_SCALE * req.target_weight_kg
        visc /= VISC_ERROR_SCALE * req.target_weight_kg
        values = {
            "feasible_only": 0, "min_sources": len({item.source for item in sol.items}),
            "compact_batch": sol.batch_count, "uniform_weights": max(weights)-min(weights),
            "min_split": sol.split_bag_count, "min_split_weight": sum(i.split_taken_kg for i in sol.items),
            "min_partial_batches": sol.partial_batch_count, "min_pieces": sol.total_pieces,
            "min_overweight": sol.total_kg - req.target_weight_kg,
            "min_bloom_error": bloom, "min_visc_error": visc,
        }
        if "historical_recipe" in modes:
            values["historical_recipe"] = history_score(req, sol.batch_count, max(weights) - min(weights))
        for mode in modes:
            if mode == "customer_priority":
                continue
            if mode not in values:
                w = STRATEGY_PROFILES[mode][2]
                stock_cost = math.fsum(item.used_kg * _inventory_mass_cost(item, max_age, max_bloom, w)
                                       for item in sol.items) / req.target_weight_kg
                values[mode] = (w["w_split"] * sol.split_bag_count + w["w_batch"] * sol.batch_count + stock_cost
                                + (0.0 if "bloom" in req.disabled_quality else w["w_bloom"] * bloom)
                                + (0.0 if "visc" in req.disabled_quality else w["w_visc"] * visc))
        scores = {}
        for mode in modes:
            if mode != "customer_priority":
                scores[mode] = values[mode]
                continue
            if req.precision_targets:
                score = 0.
                for q in set(req.precision_targets):
                    axis = 0 if q == "bloom" else 1
                    center = getattr(req, q+"_target")
                    delta = math.fsum((v[axis]-center)*it.used_kg for v,it in zip(deviations,sol.items)) / sol.total_kg
                    score += abs(delta) / _precision_scale(req, q, 1 if delta >= 0 else -1)
                scores["precision"] = score
            if _priced(eligible):
                scores["material_cost"] = math.fsum(item.unit_cost_per_kg * item.used_kg for item in sol.items)
            scores["batch_count"] = sol.batch_count
            if req.use_history_preference and history_profile(req.spec, req.target_weight_kg):
                scores["history"] = history_score(req, sol.batch_count, max(weights) - min(weights))
        requested = req.style_profile.get("objectives", [])
        if requested:
            if "inventory_rotation" in requested:
                _, days = rotation_costs(eligible)
                by_unit = {(b.batch_id, b.storage_unit_id, b.source_row): d for b, d in zip(eligible, days)}
                scores["rotation"] = sum(it.used_kg * by_unit[it.batch_id, it.storage_unit_id, it.source_row] for it in sol.items)
            keys = {"cost_first": "material_cost", "inventory_rotation": "rotation", "batch_lean": "batch_count"}
            scores = {keys[name]: scores[keys[name]] for name in requested}
        if req.workshop.get("fifo") and not requested:
            scores["rotation"]=-sol.avg_age_days
        storage = req.style_profile.get("preferred_storage_units")
        if storage:
            scores = {"storage": sum(it.used_kg for it in sol.items if it.storage_unit_id not in storage), **scores}
        sol.ranking_objectives = {key: round(value, 9) for key, value in scores.items()}
    ranked = sorted(solutions, key=lambda s: (tuple(s.ranking_objectives.values()), not s.can_issue_order, s.bag_signature))
    keep = {s.solution_id for s in ranked if s.matched_strategies}
    for sol in ranked:
        if len(keep) >= target_k:
            break
        keep.add(sol.solution_id)
    return [s for s in ranked if s.solution_id in keep]


def _bind_recipe_id(request_id: str, sol: RecipeSolution) -> None:
    digest = hashlib.sha256(sol.bag_signature.encode("utf-8")).hexdigest()[:16]
    sol.solution_id = f"{request_id}-S-{digest}"


def _annotate_portfolio_differences(solutions: List[RecipeSolution]) -> None:
    if not solutions:
        return
    labels = [
        "方案 A（首选推荐）",
        "方案 B（备选 1）",
        "方案 C（备选 2）",
        "方案 D（备选 3）",
        "方案 E（备选 4）",
    ]
    p0 = solutions[0]
    for idx, s in enumerate(solutions):
        prefix = labels[idx] if idx < len(labels) else f"方案 {idx + 1}"
        s.strategy_name = f"{prefix} · {s.strategy_name}"
        if idx == 0:
            s.comparison_vs_primary = "当前偏好排序首位推荐方案"
        else:
            d_batch = s.batch_count - p0.batch_count
            d_source = len({i.source for i in s.items}) - len({i.source for i in p0.items})
            spread = max(s.lot_weights_kg.values()) - min(s.lot_weights_kg.values())
            first_spread = max(p0.lot_weights_kg.values()) - min(p0.lot_weights_kg.values())
            s.comparison_vs_primary = (
                f"较首选方案：皮种 {d_source:+d} 种，批数 {d_batch:+d} 批，"
                f"批间投料差 {spread-first_spread:+d} kg。"
            )


def run_optimization_pipeline(
    pool: List[BatchItem],
    req: BlendRequest,
    max_solutions: int = 3,
    *, solve_budget_seconds: float = DEFAULT_SOLVE_BUDGET_SECONDS, checkpoint=None,
) -> OptimizationReport:
    if not math.isfinite(solve_budget_seconds) or not 0 <= solve_budget_seconds <= MAX_SOLVE_BUDGET_SECONDS:
        raise ValueError("solve_budget_seconds 必须在 0 至 120 秒之间。")
    t_start = time.monotonic()
    deadline = t_start + solve_budget_seconds

    def remaining() -> float:
        return max(0.0, deadline - time.monotonic())
    snap_hash = compute_inventory_snapshot_hash(pool)
    req_id = compute_request_id(req, snap_hash)
    eff_req_dict = req.canonical_business_dict()
    eff_sources = dict(req.effective_field_sources)

    # 阶段 0：输入参数与字段白名单校验
    input_errs = validate_request_inputs(req)
    if input_errs:
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="INVALID_INPUT",
            reason_code="REQUEST_VALIDATION_FAILED",
            responsible_role="下单/工艺员 或 调用方Agent",
            next_action_guide="按报错字段名修正拼写、数值范围或补充未知规格的核心上下限后重新提交。",
            search_completeness="NONE",
            search_completeness_desc="输入参数校验未通过，未启动求解器。",
            is_strictly_feasible=False,
            precheck_passed=False,
            total_pool_count=len(pool),
            eligible_pool_count=0,
            eligible_stock_kg=0,
            filtered_reasons={},
            blocking_errors=input_errs,
            precheck_warnings=[],
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=input_errs,
            relax_suggestions=[],
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
        )

    # 阶段 1：库存防重 + L0 准入红线 + 硬约束体检
    eligible, reasons, hard_pass, reason_code, resp_role, next_act, blocking_errors, pre_warnings = filter_and_precheck(pool, req)
    elig_stock = sum(b.stock_kg for b in eligible)

    if not hard_pass:
        suggs: List[DiagnosisSuggestion] = []
        all_sources = sorted({b.source for b in pool})
        if reason_code == "INSUFFICIENT_ELIGIBLE_STOCK" and len(all_sources) > len(req.allowed_sources):
            suggs.append(DiagnosisSuggestion(
                title=f"扩展允许皮种至在库可用皮种 ({', '.join(all_sources[:4])})",
                reason="仅放宽工艺原料皮种范围（严守法定食品安全红线），补充可用候选库存量。",
                patch_params={"allowed_sources": all_sources},
            ))
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="HARD_BLOCKED",
            reason_code=reason_code,
            responsible_role=resp_role,
            next_action_guide=next_act,
            search_completeness="NONE",
            search_completeness_desc="前置准入或库存防重阻断，未进入 MILP 求解。",
            is_strictly_feasible=False,
            precheck_passed=False,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=blocking_errors,
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=blocking_errors,
            relax_suggestions=suggs,
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
        )

    # 勾选的策略独立求解，再用差异化搜索补充备选配方。
    target_k = max(1, min(10, int(max_solutions)))
    candidate_limit = target_k + min(4, target_k) if target_k > 1 and checkpoint is None else target_k
    if req.recipe_only and not req.preferred_strategies and req.preferred_strategy=="customer_priority" and not req.use_history_preference:
        candidate_limit=target_k
    requested_modes = list(dict.fromkeys(req.preferred_strategies))
    selected_modes = requested_modes[:target_k]
    preferred_modes = selected_modes or [req.preferred_strategy]
    strategy_runs = {
        mode: StrategyRun(mode, STRATEGY_PROFILES[mode][1])
        for mode in (requested_modes or preferred_modes)
    }
    for mode in requested_modes[target_k:]:
        strategy_runs[mode].solve_status = "SKIPPED_SOLUTION_LIMIT"
    solutions: List[RecipeSolution] = []
    seen_batch_sets: List[List[int]] = []
    seen_bag_cuts: List[Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]] = []
    solutions_by_signature: Dict[str, RecipeSolution] = {}
    first_strict_status = "TIMEOUT_NO_SOLUTION"
    exhausted_proven = False

    def feasible_report(solutions, exhausted_proven):
        discovered = len(solutions)
        solutions = _rank_candidates(solutions, requested_modes or preferred_modes, eligible, req, target_k)
        _annotate_portfolio_differences(solutions)
        if discovered == 1 and exhausted_proven and req.max_split_bags == 0:
            s_comp = "PROVEN_UNIQUE"
            s_comp_desc = "已穷尽整袋取用组合。在当前禁止拆袋的约束下，仅有一套可行配方。"
        elif discovered <= target_k and exhausted_proven:
            s_comp = "BAG_STRUCTURE_EXHAUSTED"
            s_comp_desc = (
                f"本次搜索返回 {len(solutions)} 套方案（已穷尽不同整袋/拆袋对象组合；"
                f"注：若含拆袋或允许溢重，同一拆袋对象下仍可能存在其他称重克数可行解，不代表全局可行域仅此解）。"
            )
        elif len(solutions) == target_k:
            s_comp = f"PORTFOLIO_TOP_{target_k}"
            s_comp_desc = f"本次找到 {discovered} 套严格可行候选，保留独立策略代表解后按偏好排序展示 {target_k} 套。尚未证明全域前 {target_k} 名。"
        else:
            s_comp = "PARTIAL_TIME_LIMITED"
            s_comp_desc = f"本次搜索找到 {len(solutions)} 套可行方案，尚未证实可行配方总数。"

        any_issuable = any(s.can_issue_order for s in solutions)
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="STRICT_FEASIBLE",
            reason_code="OK_ISSUABLE" if any_issuable else "OK_PENDING_QA_CONFIRMATION",
            responsible_role="配料审核人" if any_issuable else "QC质检员 & 配料审核人",
            next_action_guide=(
                "选定方案 ID 后执行签发前库存快照核对并下发生产指令单。"
                if any_issuable
                else "当前方案计算严格可行，但含待复检/未检确认项，请 QC 完成复核确认后再正式签发（当前已拦截自动扣库签发）。"
            ),
            search_completeness=s_comp,
            search_completeness_desc=s_comp_desc,
            is_strictly_feasible=True,
            precheck_passed=True,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=[],
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=solutions,
            ranking_policy=("客户参数要求 → 客户精度要求 → 原料总成本 → 最少批次" if preferred_modes == ["customer_priority"] else RANKING_POLICY),
            candidate_count=discovered,
            conflict_summary=[],
            relax_suggestions=[],
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
            strategy_runs=list(strategy_runs.values()),
        )

    if checkpoint is not None and preferred_modes == ["customer_priority"] and remaining() > 2:
        # Secure a verified fallback before attempting successive optimality proofs.
        _, witness, _, _ = solve_strict_single(eligible, req, strategy_code="feasible_only",
                                               time_limit=min(3, remaining()/5), sol_id=req_id)
        if witness is not None:
            _bind_recipe_id(req_id, witness)
            checkpoint(feasible_report([witness], False))

    attempts = [(mode, True) for mode in preferred_modes]
    # Search alternatives under a user-selected objective as well.
    attempts.extend((preferred_modes[i % len(preferred_modes)], False) for i in range(candidate_limit))
    for attempt_index, (mode, independent) in enumerate(attempts):
        if len(solutions) == candidate_limit:
            break
        seconds_left = remaining()
        if seconds_left <= 0:
            for run in strategy_runs.values():
                if run.solve_status == "NOT_RUN":
                    run.solve_status = "SKIPPED_TIME_BUDGET"
            break
        if independent:
            slots = len(preferred_modes) - attempt_index + (0.7 if candidate_limit > 1 else 0)
        else:
            slots = min(4, candidate_limit - len(solutions))
        sol_id_str = f"{req_id}-S{len(solutions) + 1}-{mode.upper()}"
        units = {"historical_recipe":"分", "compact_batch":"批","min_sources":"种","uniform_weights":"kg","min_pieces":"件",
                 "min_overweight":"kg","min_split_weight":"kg","min_split":"袋","min_partial_batches":"批"}
        trace = SearchTrace(unit=units.get(mode,"分"),label=STRATEGY_LABELS[mode]) if independent else None
        st_code, sol, used_idx, bag_cut = solve_strict_single(
            eligible, req, strategy_code=mode,
            exclude_batch_sets=None if independent else seen_batch_sets,
            exclude_bag_cuts=None if independent else seen_bag_cuts,
            time_limit=seconds_left / slots, sol_id=sol_id_str, trace=trace,
        )
        if sol is not None:
            _bind_recipe_id(req_id, sol)
        if independent or attempt_index == 0:
            run = strategy_runs[mode]
            run.solve_status = st_code
            if mode == "customer_priority" and sol:
                traced = next((s for s in sol.priority_stages if s.get("trace")), None)
                if traced:
                    run.search_trace = dict(traced["trace"], stage=traced["label"])
            elif trace is not None and mode != "customer_priority":
                run.search_trace = trace.finish(
                    sol.optimality_proof or st_code if sol else st_code,
                    sol.primal_bound if sol and math.isfinite(sol.primal_bound) else None,
                    sol.dual_bound if sol and math.isfinite(sol.dual_bound) else None,
                    [sol.lot_weights_kg] if sol else [],
                )
            if sol is not None:
                previous = solutions_by_signature.get(sol.bag_signature)
                run.solution_id = previous.solution_id if previous is not None else sol.solution_id
                run.primal_bound = sol.primal_bound
                run.optimality_proof = sol.optimality_proof
                run.dual_bound = sol.dual_bound
                if math.isfinite(sol.primal_bound) and math.isfinite(sol.dual_bound):
                    run.mip_gap_pct = sol.mip_gap_pct
        if not solutions and (attempt_index == 0 or st_code == "INFEASIBLE_PROVEN"):
            first_strict_status = st_code

        if sol is not None and bag_cut is not None:
            if seen_bag_cuts and not independent:
                sol.objective_scope = "DIVERSE_CANDIDATE_REGION"
            previous = solutions_by_signature.get(sol.bag_signature)
            if previous is not None:
                if independent:
                    previous.matched_strategies.append(mode)
                if bag_cut not in seen_bag_cuts:
                    seen_bag_cuts.append(bag_cut)
                continue
            if independent:
                sol.matched_strategies.append(mode)
            solutions.append(sol)
            if checkpoint is not None:
                checkpoint(feasible_report(copy.deepcopy(solutions), False))
            solutions_by_signature[sol.bag_signature] = sol
            seen_batch_sets.append(used_idx)
            seen_bag_cuts.append(bag_cut)
        elif not solutions:
            if st_code == "INFEASIBLE_PROVEN" or attempt_index + 1 >= len(preferred_modes):
                break
        elif independent:
            continue
        else:
            # 尝试仅带袋级动作割平面求其他袋组合，区分是“真正唯一”还是“限时未找到更多”
            st_bag, sol2, used_idx2, bag_cut2 = solve_strict_single(
                eligible, req, strategy_code=mode,
                exclude_batch_sets=None, exclude_bag_cuts=seen_bag_cuts,
                time_limit=remaining() / max(1, slots), sol_id=sol_id_str,
            )
            if sol2 is not None and bag_cut2 is not None and sol2.bag_signature not in solutions_by_signature:
                sol2.objective_scope = "DIVERSE_CANDIDATE_REGION"
                _bind_recipe_id(req_id, sol2)
                solutions.append(sol2)
                if checkpoint is not None:
                    checkpoint(feasible_report(copy.deepcopy(solutions), False))
                solutions_by_signature[sol2.bag_signature] = sol2
                seen_batch_sets.append(used_idx2)
                seen_bag_cuts.append(bag_cut2)
            elif st_bag == "INFEASIBLE_PROVEN":
                exhausted_proven = True
                break
            elif bag_cut2 is not None and bag_cut2 not in seen_bag_cuts:
                seen_bag_cuts.append(bag_cut2)

    # A time-sliced quality objective can fail to find an incumbent before proving
    # anything. Spend the remaining allowance on the original hard rows alone.
    # Its witness must not be attributed to an unsuccessful objective run.
    if not solutions and first_strict_status == "TIMEOUT_NO_SOLUTION" and remaining() > 0:
        first_strict_status, witness, _, _ = solve_strict_single(
            eligible, req, strategy_code="feasible_only", time_limit=remaining(), sol_id=req_id)
        if witness is not None:
            _bind_recipe_id(req_id, witness)
            solutions.append(witness)

    if solutions:
        return feasible_report(solutions, exhausted_proven)

    # 区分限时未知与求解异常（绝不把超时描述成需放宽拆袋或物料无解！）
    if first_strict_status == "TIMEOUT_NO_SOLUTION":
        msg = "严格 MILP 在限定时间内尚未找到整数可行解（状态未知 TIMEOUT_NO_SOLUTION，未证实原条件无解）。"
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="TIMEOUT_UNKNOWN",
            reason_code="SOLVER_TIME_LIMIT_NO_INCUMBENT",
            responsible_role="系统运维 / 工艺员",
            next_action_guide="超时不代表物料无解，请优先延长求解时限以原约束重试，或转人工排产核查。",
            search_completeness="NONE",
            search_completeness_desc=msg,
            is_strictly_feasible=False,
            precheck_passed=True,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=[msg],
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=[msg],
            relax_suggestions=[],
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
            strategy_runs=list(strategy_runs.values()),
        )

    if req.workshop and first_strict_status == "INFEASIBLE_PROVEN":
        msg = "库存中没有满足本单全部现场条件的配方，请保留订单等待新批次入库。"
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="INFEASIBLE_HARD_PHYSICAL",
            reason_code=first_strict_status,
            responsible_role="系统/求解器运维",
            next_action_guide=msg,
            search_completeness="NONE",
            search_completeness_desc=msg,
            is_strictly_feasible=False,
            precheck_passed=False,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=[msg],
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=[msg],
            relax_suggestions=[],
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
            strategy_runs=list(strategy_runs.values()),
        )

    if first_strict_status in ("UNBOUNDED_ERROR", "SOLVER_ERROR"):
        msg = f"求解器内部或数值边界异常（状态：{first_strict_status}），非业务物料问题，已阻断自动松弛。"
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="SOLVER_ERROR",
            reason_code=first_strict_status,
            responsible_role="系统/求解器运维",
            next_action_guide="检查模型参数数值量纲并重试，禁止将技术异常视作配方无解。",
            search_completeness="NONE",
            search_completeness_desc=msg,
            is_strictly_feasible=False,
            precheck_passed=False,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=[msg],
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=[msg],
            relax_suggestions=[],
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
            strategy_runs=list(strategy_runs.values()),
        )

    # 阶段 4：严格模型已证无解 (INFEASIBLE_PROVEN) -> 词典序分层弹性松弛
    def verify_adjusted(adjusted, mode, sol_id):
        if remaining() <= 0:
            return "TIMEOUT_NO_SOLUTION", None
        if validate_request_inputs(adjusted):
            return "INVALID_INPUT", None
        checked, _, passed, *_ = filter_and_precheck(pool, adjusted)
        if not passed:
            return "HARD_BLOCKED", None
        status, result, _, _ = solve_strict_single(checked, adjusted, strategy_code=mode,
                                                  time_limit=remaining()/2, sol_id=sol_id)
        return status, result

    def probe_operating_changes():
        phys_suggs: List[DiagnosisSuggestion] = []
        # Change one operating condition at a time. Keep all other strict rows.
        # Optimizing excess mass gives the smallest feasible overrun if proved optimal.
        overflow_limit = max(req.weight_overflow_kg, elig_stock - req.target_weight_kg)
        probes = [("weight_overflow_kg", overflow_limit, "min_overweight", "允许多投", "kg"),
                  ("min_split_kg", 1, preferred_modes[0], "最小拆取和留存", "kg")]
        for field_name, bound, mode, label, unit in probes:
            if remaining() <= 0:
                break
            old = getattr(req, field_name)
            if old == bound:
                continue
            probe_req = copy.copy(req)
            setattr(probe_req, field_name, bound)
            status, candidate, _, _ = solve_strict_single(eligible, probe_req, strategy_code=mode, time_limit=remaining()/3)
            if candidate is None:
                continue
            if field_name == "weight_overflow_kg":
                new = candidate.total_kg - req.target_weight_kg
            else:
                new = min((min(d.split_taken_kg, d.split_leftover_kg) for d in candidate.items if d.split_taken_kg), default=old)
            if new == old:
                continue
            setattr(probe_req, field_name, new)
            _, verified = verify_adjusted(probe_req, preferred_modes[0], f"{req_id}-VER-{field_name}")
            if verified is None:
                continue
            preview = f"按新条件严格复算可投 {verified.total_kg} kg，使用 {verified.batch_count} 批、拆 {verified.split_bag_count} 袋。"
            title = f"{label}由 {old} 调至 {new} {unit}"
            phys_suggs.append(DiagnosisSuggestion(title=title, reason=preview, patch_params={field_name:new},
                verified_strictly_feasible=True, verified_preview_summary=preview))
        return phys_suggs

    el_status, esol, layer_info = solve_lexicographic_elastic(
        eligible, req, time_limit_per_stage=remaining()/4, sol_id=f"{req_id}-DIAG-1", deadline=deadline
    )

    # P0 关键修复：若连放宽全部 L1~L3 约束后仍无诊断解（如 1 袋 300kg 要精确 290kg 且最小拆余料 20kg 的物理死区）！
    if esol is None and el_status != "INFEASIBLE_PROVEN":
        message = f"原条件已证无解，分层松弛尚未得到可验证的调整（{el_status}）。"
        return OptimizationReport(
            schema_version=SCHEMA_VERSION, request_id=req_id, inventory_snapshot_hash=snap_hash,
            pipeline_status="INFEASIBLE_DIAGNOSIS_INCOMPLETE", reason_code=el_status,
            responsible_role="工艺员", next_action_guide="保留原订单，延长诊断时限后重试。",
            search_completeness="NONE", search_completeness_desc=message, is_strictly_feasible=False,
            precheck_passed=True, total_pool_count=len(pool), eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock, filtered_reasons=reasons, blocking_errors=[message],
            precheck_warnings=pre_warnings, effective_request=eff_req_dict, effective_field_sources=eff_sources,
            solutions=[], conflict_summary=[], relax_suggestions=[], strategy_runs=list(strategy_runs.values()),
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000, 1))
    if esol is None:
        hard_phys_msgs = list(pre_warnings) + [
            f"【物理/袋级粒度硬冲突】原订单条件已证无解（INFEASIBLE_PROVEN），且放宽全部 L1~L3 质量与批次约束后仍无诊断配方（弹性模型状态：{el_status}）。",
            f"常见根因：目标投料区间 [{req.target_weight_kg}, {req.target_weight_kg + req.weight_overflow_kg}] kg 落在在库整袋重量与最小拆取/余料留存（`min_split_kg={req.min_split_kg} kg`）的物理不可达死区内，或必选锁批组合违反总重/安全红线。",
        ]
        return OptimizationReport(
            schema_version=SCHEMA_VERSION,
            request_id=req_id,
            inventory_snapshot_hash=snap_hash,
            pipeline_status="INFEASIBLE_HARD_PHYSICAL",
            reason_code="PHYSICAL_BAG_GRANULARITY_OR_REDLINE_DEADLOCK",
            responsible_role="下单/工艺员 & 仓库管理员",
            next_action_guide="核对仓库实际单袋重量、放宽订单允许投料正公差 (`weight_overflow_kg`)、下调单袋最小余料 (`min_split_kg`) 或补充库存批次。",
            search_completeness="NONE",
            search_completeness_desc="原条件已证无解，且因物理袋重/安全红线硬约束限制，不存在 L1~L3 弹性诊断配方。",
            is_strictly_feasible=False,
            precheck_passed=True,
            total_pool_count=len(pool),
            eligible_pool_count=len(eligible),
            eligible_stock_kg=elig_stock,
            filtered_reasons=reasons,
            blocking_errors=hard_phys_msgs,
            precheck_warnings=pre_warnings,
            effective_request=eff_req_dict,
            effective_field_sources=eff_sources,
            solutions=[],
            conflict_summary=hard_phys_msgs,
            relax_suggestions=probe_operating_changes(),
            solve_budget_seconds=solve_budget_seconds,
            total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
            strategy_runs=list(strategy_runs.values()),
        )

    # 存在词典序弹性诊断候选
    conflicts: List[str] = ["原订单严格条件已证无解（INFEASIBLE_PROVEN），以下为按优先级求得的放宽建议（禁止直接签发）："] + list(pre_warnings)
    suggs = []
    combined_patch: Dict[str, Any] = {}
    change_details: List[ParamChangeDetail] = []

    for v_key, v_amt in esol.violations.items():
        label, unit, field_name, direction, layer = VIOLATION_META.get(v_key, (v_key, "", v_key, "up", "L3"))
        cur_val = getattr(req, field_name, 0.0)
        l_st, l_gap = layer_info.get(layer, ("FEASIBLE_TIME_LIMIT", 100.0))
        if l_st == "OPTIMAL_EXACT" and all(layer_info[k][0] == "OPTIMAL_EXACT" for k in layer_info if k < layer):
            opt_tag = f"{layer}层聚合已证精确最小(Gap=0%，各项幅度取自同一候选)"
        elif l_st in ("OPTIMAL_EXACT", "OPTIMAL_TOLERANCE"):
            opt_tag = f"{layer}层在已固定的前序界限内收敛(Gap={l_gap:.3f}%，各项幅度取自同一候选)"
        elif l_st in VALID_SOLVE_STATUSES:
            opt_tag = f"{layer}层限时可行上界(Gap={l_gap:.2f}%)"
        else:
            opt_tag = f"{layer}层目标未获解，取此前可行诊断候选的实际偏差（{l_st}）"

        if direction == "up":
            new_val = int(math.ceil(cur_val + v_amt - 1e-6)) if isinstance(cur_val, int) else math.ceil((cur_val + v_amt) * 10000 - 1e-7) / 10000
            conflicts.append(
                f"[{layer}]【{label}】冲突：原值 `{cur_val}{unit}` → 诊断违约 `+{v_amt:.2f}{unit}`（{opt_tag}），建议调至 `{new_val}{unit}`。"
            )
        else:
            new_val = max(0, int(math.floor(cur_val - v_amt + 1e-6))) if isinstance(cur_val, int) else max(0.0, math.floor((cur_val - v_amt) * 10000 + 1e-7) / 10000)
            conflicts.append(
                f"[{layer}]【{label}】冲突：原值 `{cur_val}{unit}` → 诊断违约 `-{v_amt:.2f}{unit}`（{opt_tag}），建议下调至 `{new_val}{unit}`。"
            )

        combined_patch[field_name] = new_val
        change_details.append(ParamChangeDetail(
            field_name=field_name, cn_label=label, layer=layer,
            old_value=cur_val, suggested_value=new_val,
            violation_amount=v_amt, unit=unit,
            layer_status=l_st, layer_mip_gap_pct=l_gap,
        ))

    if combined_patch:
        test_dict = req.canonical_business_dict()
        test_dict.update(combined_patch)
        test_req = apply_spec_defaults(test_dict, strict_whitelist=True)
        ver_st, ver_sol = verify_adjusted(test_req, preferred_modes[0], f"{req_id}-VER")
        is_verified = (ver_sol is not None) and (ver_st in VALID_SOLVE_STATUSES)
        ver_summary = (
            f"【复算可行】已通过严格 MILP 验算（状态 {ver_st}，Gap={ver_sol.mip_gap_pct:.3f}%）：确认调整后可得总重 {ver_sol.total_kg}kg、"
            f"冻力 {ver_sol.effective_bloom:.2f}g、粘度 {ver_sol.effective_visc:.3f} mPa·s 的严格可行方案。"
            if is_verified and ver_sol is not None
            else "本次复算时限内未确认可行，可用这组条件发起试算。"
        )
        suggs.append(DiagnosisSuggestion(
            title="调整可协商工艺/质量参数（复算可行）" if is_verified else "可试算的参数调整",
            reason=ver_summary,
            patch_params=combined_patch,
            param_changes=change_details,
            verified_strictly_feasible=is_verified,
            verified_preview_summary=ver_summary,
        ))

    suggs.extend(probe_operating_changes())

    return OptimizationReport(
        schema_version=SCHEMA_VERSION,
        request_id=req_id,
        inventory_snapshot_hash=snap_hash,
        pipeline_status="INFEASIBLE_ELASTIC",
        reason_code="NEGOTIABLE_CONSTRAINTS_CONFLICT",
        responsible_role="质量管理部负责人 & 下单/工艺员",
        next_action_guide="审阅原值与建议值对照表，经授权人员确认修改订单/工艺约束后重新执行严格求解（当前诊断候选严禁直接签发）。",
        search_completeness="NONE",
        search_completeness_desc="原严格条件已证无解；分层松弛建议及复算状态见 relax_suggestions。",
        is_strictly_feasible=False,
        precheck_passed=True,
        total_pool_count=len(pool),
        eligible_pool_count=len(eligible),
        eligible_stock_kg=elig_stock,
        filtered_reasons=reasons,
        blocking_errors=[],
        precheck_warnings=pre_warnings,
        effective_request=eff_req_dict,
        effective_field_sources=eff_sources,
        solutions=[esol],
        conflict_summary=conflicts,
        relax_suggestions=suggs,
        solve_budget_seconds=solve_budget_seconds,
        total_elapsed_ms=round((time.monotonic() - t_start) * 1000.0, 1),
        strategy_runs=list(strategy_runs.values()),
    )
