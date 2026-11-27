# 配料工具调用约定 v1

前驱使用 blend_solve_v1。后驱使用 blend_select_v1。网页与调用方共享 src/agent_tools.py 及求解器响应模型。此项目提供本地 Python 和 JSON 文件适配器。服务端需要把有权限的库存和当次报告传给适配器；下面示例中的文件路径由运行工具的应用控制。

## 运行一笔合成订单

先按 README 生成 sample.xlsx。在 PowerShell 中运行以下命令，分别构造前驱请求、保存响应、选择一套配方。库存快照取自实际加载后的记录。

```powershell
$python = '.\.venv\Scripts\python'
$snapshot = & $python blend_tool.py snapshot sample.xlsx
$call = @{name='blend_solve_v1'; arguments=@{
  inventory_snapshot_hash=$snapshot; max_solutions=3; solve_budget_seconds=20
  order=@{spec='220BL'; target_weight_kg=1000; weight_overflow_kg=0
    bloom_min=232.77; bloom_target=232.97; bloom_max=233.17
    visc_min=2.8954; visc_target=2.8974; visc_max=2.8994
    min_batches=2; max_batches=4; min_use_kg=200; max_split_bags=2
    max_weight_spread_kg=100; demo_share_max=100; preferred_strategies=@('min_sources')}
}}
$call | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 call.json
& $python blend_tool.py call sample.xlsx call.json response.json
$r = Get-Content -Raw -Encoding UTF8 response.json | ConvertFrom-Json
if ($r.pipeline_status -eq 'STRICT_FEASIBLE') {
  @{name='blend_select_v1'; arguments=@{request_id=$r.request_id
    inventory_snapshot_hash=$snapshot; solution_id=$r.solutions[0].solution_id}
  } | ConvertTo-Json | Set-Content -Encoding UTF8 selection.json
  & $python blend_tool.py call sample.xlsx selection.json selected.json --saved-report response.json
}
```

运行 `python blend_tool.py definitions` 获取两项工具的名称、说明及 JSON Schema。工具编排器可将每项的 inputSchema 作为函数参数 schema。完整字段直接从 BlendRequest 生成，业务组合校验仍由模型执行。重量为整数 kg，冻力为 g，粘度为 mPa·s，demo_share_max 为 0–100 的百分数。max_weight_spread_kg 作用于按批号汇总后的实际用量。min_sources 数皮种，compact_batch 数批号，uniform_weights 最小化最大与最小批次实投量的差。

## 响应和失败处理

- 成功调用返回完整报告。effective_request 是本次实际订单。对照 strategy_runs[].solution_id 找策略代表解，solutions[].ranking_objectives 显示所选目标的得分。报告给出的排名只针对本次发现的候选。optimality_proof 为 STRICT_WITNESS_AT_GLOBAL_LOWER_BOUND 时，严格可行方案达到该目标的全库存数学下界。
- 只有 pipeline_status 为 STRICT_FEASIBLE 才能展示原订单的正式候选。读取每个候选自身的 can_issue_order 和 issuance_block_reasons。qa_checks[].evidence_status 标明预测的输入是否含估算。准入审核、成品实测与生产签发由业务侧负责。
- INVALID_INPUT / HARD_BLOCKED 返回订单或库存的阻断原因。INFEASIBLE 开头的状态按原单无解处理，建议放宽的参数需要订单方确认并重新求解。TIMEOUT_UNKNOWN 表示本次预算内尚未判定，SOLVER_ERROR 表示计算失败。
- 格式错误或快照过期返回 `{"error":{"code":"…","message":"…"}}`。错误码包括 INVALID_CALL、STALE_INVENTORY、NO_STRICT_REPORT、SELECTION_MISMATCH。文件适配器在上述错误时退出码为 2，并保存错误响应。Excel 文件打不开等 I/O 错误应由编排层捕获。
- 后驱调用必须提供 request_id、inventory_snapshot_hash 和 solution_id。运行端应取出同一次执行保存的可信完整报告，同时重新读取当前库存。选中后返回 schema_version、请求及快照 ID 和 solution。按 items[].storage_unit_id 与 used_kg 领用，按 lot_weights_kg 核对各批合计。选择操作只读。
- 服务层应自行分配 run_id 并保存完整响应。相同 request_id 可对应不同时间的限时搜索，不能据此推断候选列表相同。默认 20 秒为求解预算；原生求解器退出、工作簿导出和页面渲染会影响实际等待时间。
