# 配料工具调用约定 v1

适用演示版本 v2026.12.04

前驱将定量订单交给 blend_solve_v1，将按区间询问最大产量的请求交给 blend_capacity_v1。后驱使用 blend_select_v1。桌面工作台与调用方共享 src/agent_tools.py 及求解器响应模型。此项目提供本地 Python 和 JSON 文件适配器。服务端需要把有权限的库存和当次报告传给适配器；下面示例中的文件路径由运行工具的应用控制。

桌面订单默认勾选冻力和粘度，按当前规格向工具传入这两项的实际范围与定量订单的目标。切换规格会同时重填这六个值。用户取消某项时省略该项字段，留空目标时仅传上下限。产量模式传入范围。复现桌面订单时使用其导出的调用参数。

桌面工作台提交的定量配方和产量测算均使用 `recipe_only: true`。前驱在 `order` 或 `conditions` 中传相同标志，并只填写用户要求的质量属性或显式指定 `disabled_quality`。配方模式的 `solutions[].qa_checks` 和产量模式的 `recipes[].predicted_quality` 只含本单属性。只给重量时，指标为空。领料行保留库存单元、投料量与本单属性；方案用于配方计算，`can_issue_order` 为 false。简式工具调用默认按配方模式执行。需要复算旧版综合报告时传 `recipe_only: false`；未标记模式但含原综合质检上限的旧调用也按原逻辑处理。原料入池仍执行库存一致性和已确认不合格记录的检查。

## 产品需求与库存预检

订单条件独立保存为 `gelatin.product-requirements.v1` JSON。前驱可以复用 `order` 和用户填写的规则，调用时重新绑定当前库存快照。工具入口和页面均支持 Excel 首张工作表或带同名表头的 CSV。直接发给工具的 JSON 使用明确的结构化字段；页面附带的中文解析器可处理来源、必用或排除批号、起配量、批数、优先库位、返回套数和时限。解析卡支持修改、删除；未识别的原话交回用户核对。

```json
{
  "name": "blend_precheck_v1",
  "arguments": {
    "inventory_snapshot_hash": "用实际快照替换",
    "order": {
      "recipe_only": true, "spec": "客户自定", "target_weight_kg": 1200,
      "bloom_min": 210, "bloom_max": 245, "visc_min": 2.6, "visc_max": 3.3,
      "min_use_kg": 500, "bloom_target": 230, "visc_target": 3.05
    }
  }
}
```

预检输出 `BLOCKED` 或 `READY_FOR_SOLVER`，以及 `errors`、`usable_lots`、`usable_kg` 和逐指标 `ranges`。区间按实际库存重量从低到高、从高到低分别取满订单总量得到。通过预检后将同一订单送入 `blend_solve_v1`，验证多指标联合约束、批号和实际袋重。定量订单时限可设 0–120 秒，默认 60 秒；产量工具的时限范围为 0–60 秒。桌面页面固定使用 60 秒。

| 配方设置 | 求解与复核 |
| --- | --- |
| `objectives` | 顺序可选 `cost_first`、`inventory_rotation`、`batch_lean`，逐层锁定已证明的最优值。成本优先需要完整单价。轮转优先较早到期的投料，缺少完整到期日时采用检验或入库日期。批次数按不同批号计。省略时沿用原客户优先级 |
| `safety_margin` | 可填 `bloom` 和 `visc` 的原生单位数值，各自向内收紧上下限 |
| `headroom` | 按指定属性抬高下限。与双边余量叠加时采用两项下限中较严的一个 |
| `incompatible_sources` | 例如 `[["来源甲","来源乙"]]`，一套配方中这两种来源最多启用一种；每一组须由订单明确指定 |
| `preferred_storage_units` | 优先消耗指定库位，在可行前提下先最小化其他库位投料量 |
| `product_brief` | 兼容已有调用方附带的订单说明。`source_family` 只限制显式指定的来源。自定义备注随结果传递 |

产量模式接受余量、富余量和来源隔离，每一套分别执行。后驱的所选方案提供 `items[].source_row`、`stock_kg`、`used_kg`、`remaining_stock_kg` 与 `remaining_bags_after`，下载的余库基于上传时的同一原表和指定方案生成。库存写入业务系统由后续流程处理。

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

运行 `python blend_tool.py definitions` 获取三项工具的名称、说明及 JSON Schema。工具编排器可将每项的 inputSchema 作为函数参数 schema。完整字段直接从 BlendRequest 生成，业务组合校验仍由模型执行。重量为整数 kg，冻力为 g，粘度为 mPa·s，demo_share_max 为 0–100 的百分数。max_weight_spread_kg 作用于按批号汇总后的实际用量。min_sources 数皮种，compact_batch 数批号，uniform_weights 最小化最大与最小批次实投量的差。

## 响应和失败处理

- 成功调用返回完整报告。effective_request 是本次实际订单。对照 strategy_runs[].solution_id 找策略代表解，solutions[].ranking_objectives 显示所选目标的得分。报告给出的排名只针对本次发现的候选。optimality_proof 为 STRICT_WITNESS_AT_GLOBAL_LOWER_BOUND 时，严格可行方案达到该目标的全库存数学下界。
- 只有 pipeline_status 为 STRICT_FEASIBLE 才能展示原订单的正式候选。读取每个候选自身的 can_issue_order 和 issuance_block_reasons。qa_checks[].evidence_status 标明预测的输入是否含估算。准入审核、成品实测与生产签发由业务侧负责。
- INVALID_INPUT / HARD_BLOCKED 返回订单或库存的阻断原因。INFEASIBLE 开头的状态按原单无解处理，建议放宽的参数需要订单方确认并重新求解。TIMEOUT_UNKNOWN 表示本次预算内尚未判定，SOLVER_ERROR 表示计算失败。
- 格式错误或快照过期返回 `{"error":{"code":"…","message":"…"}}`。错误码包括 INVALID_CALL、STALE_INVENTORY、NO_STRICT_REPORT、SELECTION_MISMATCH。文件适配器在上述错误时退出码为 2，并保存错误响应。Excel 文件打不开等 I/O 错误应由编排层捕获。
- 后驱调用必须提供 request_id、inventory_snapshot_hash 和 solution_id。运行端应取出同一次执行保存的可信完整报告，同时重新读取当前库存。选中后返回 schema_version、请求及快照 ID 和 solution。按 items[].storage_unit_id 与 used_kg 领用，按 lot_weights_kg 核对各批合计。选择操作只读。
- 服务层应自行分配 run_id 并保存完整响应。相同 request_id 可对应不同时间的限时搜索，不能据此推断候选列表相同。默认 60 秒为求解预算；原生求解器退出、工作簿导出和页面渲染会影响实际等待时间。

## 用户问「现有库存最多能配多少」

前驱确认产品规格、冻力与粘度等区间、每套的选材条件。用户指定套数上限时再填写该值。用户有设备限制时再填写单套投料上下限。网页选择「测算库存可配量」后可直接开始测算。结果页可下载相同的调用和响应 JSON。CLI 沿用上面的 `blend_tool.py call`，无需订单目标重量。

```json
{
  "name": "blend_capacity_v1",
  "arguments": {
    "inventory_snapshot_hash": "<使用 snapshot 子命令取得>",
    "conditions": {
      "spec": "220BL",
      "bloom_min": 232.8, "bloom_target": 233, "bloom_max": 233.2,
      "visc_min": 2.785, "visc_target": 2.8, "visc_max": 2.815,
      "min_batches": 2, "max_batches": 4, "min_use_kg": 300,
      "max_weight_spread_kg": 100, "demo_share_max": 0, "max_split_bags": 4
    },
    "max_runs": null,
    "min_run_kg": 1,
    "max_run_kg": null,
    "solve_budget_seconds": 20
  }
}
```

- `conditions` 采用同一套规格默认值、准入和选材字段。响应回显实际条件。已启用的质量区间、用料批数、批间重量差和必用批号分别约束每一套配方。只对用量大于零的批号计算重量差。每套可以选择不同的半成品组合。
- `max_runs` 省略或传 null 时表示不限套数，也可传正整数指定最多套数。`multiple.recipes` 的长度为本次实际使用的套数。不限套数受库存、每套最小投料与原有选材条件约束。小库存可按物理可行套数建联合模型；较大库存先按余量扩展可行方案，再按剩余时间尝试联合调整。合计上界取全库存的有效界限。只有达到全局上界或完整联合模型给出证明时才能称为最大产量。`min_run_kg` 默认为 1，`max_run_kg` 默认为空，表示按库存求上限。计算量为整数 kg；`basis=BLENDED_INPUT_MASS` 表示混配投入，不含后续工序损耗或售价。
- `single` 与 `multiple` 为同一初始库存的两种生产安排，分别最大化单套用量和多套合计用量。二者应并列比较。多套方案内每个库存单元、每袋的余量随生产顺序更新。
- 后驱按每个场景的 `status` 表述结果。`OPTIMAL` 表示已核验配方达到数学上界；`FEASIBLE_LIMIT` 报告已找到重量 `feasible_kg` 和上界 `upper_bound_kg`；`TIMEOUT_UNKNOWN` 表示搜索尚未找到正产量，最大值仍待确定。只有最优上下界均为零才报告可配 0 kg。`SOLVER_ERROR` 应提示计算异常。
- `recipes[]` 依次给出每套总重、按批号合计的投料量、批间重量差和启用的质量预测。其 `items[]` 给出库位、库存表行、补估和安全缺测字段，以及以原袋为索引的使用前重量、实投量和余量。后驱可据此复算质量与用料。产能报告均为预览，`can_issue_order=false`。
- 顶层 `INVALID_INPUT` 和 `PRECHECK_BLOCKED` 表示输入或库存未通过检查。未知字段、错误类型、过期快照沿用现有工具错误格式。整个测算共享求解时限，页面按场景显示「最大可配量」或「方案可配量」。理论上界保存在完整计算记录中。运行 `python tests_capacity.py` 可重放独立穷举对照。

## 读取求解回放

已运行的独立定量策略在 `strategy_runs[].search_trace` 返回搜索记录。产量测算在 `single.search_trace` 和 `multiple.search_trace` 返回对应记录。提前判零、库存拦截或跳过的策略可能没有轨迹。后驱应兼容缺少此字段的历史报告。

- `direction` 为 `min` 或 `max`，`unit` 给出本场景目标的单位。`model` 在进入原生求解器时记录变量、整数变量和约束数量。`events[].ms` 是该场景开始后实际经过的毫秒。
- `candidate` 和 `bound` 来自 HiGHS 回调。按改进或抽样记录界限，长轨迹保留最多 96 个时刻。`best` 为当时最佳目标值，`bound` 为理论界限，未知量为 null。节点数指求解器处理的搜索节点。容量场景从库存与设备的已知上界开始，多套计算可继承单套可行方案。
- `mix` 按套列出本时刻候选配方中每个批号的投料 kg。过程候选用于解释搜索，最终业务结论沿用场景状态与核验后的配方。直接获得数学下界证书的策略可以只有开始和结束两条记录。不同策略各自计时，各自解释目标与单位。

## 定量配方的默认优先级

前驱提交客户实际给出的字段。省略策略时，定量配方使用 customer_priority，默认返回四套，可用 max_solutions 取 1–10 套。核对 effective_request，后驱读取每套的 ranking_objectives 和 priority_stages。显式指定其他策略时按所选策略比较。blend_capacity_v1 始终分别最大化单套与多套共用库存的总投料量。

| 优先级 | 如何计算 | 数据与状态 |
| --- | --- | --- |
| 客户参数要求 | 重量、质量界限和选材限制全部同时满足才可输出配方 | 严格可行读取 is_strictly_feasible。无解诊断供重新下单 |
| 客户精度要求 | 按实际总重计算平均冻力和粘度，与明确给出的目标比较。同一指标的正、负偏差分别除以该侧允许偏差，两项都启用时相加 | precision_targets 只可含有目标值的 bloom、visc。传空数组只检查区间。缺少该侧正容差时以 2 g 或 0.05 mPa·s 作归一化尺度 |
| 成本 | 各库存单元实际用量 × 单价，合计元 | 库存可选列「单价（元/kg）」或 unit_cost_per_kg。可用库存单价齐全时返回 material_cost；缺价在 cost_comparison 标记 SKIPPED_INCOMPLETE_PRICES，零价可填写 0 |
| 简单 | 尽量减少实际使用的不同批号，同批多库位合计一次 | batch_count。相同精度、成本和批数下，可用历史配方偏好打破平局 |

每一级在同一组硬条件下寻优，锁定该级最优值后才计算下一级。仅在求解数值容差内锁定。允许超投时精度按实际总重归一化。限时获得的可行方案保留阶段状态，NOT_RUN 表示该级未运行。单级目标的界限和记录随 priority_stages 返回，各阶段单位见记录。已完成计算的价格为预计原料成本，未计人工、能耗、损耗。

### 本单要求怎样组成求解模型

设 x 为各库存单元实投 kg，T 为合计实投 kg，X 为同批号各库位投料之和，S 为正投料批号集合。规格用于匹配历史和提供界面录入参考。产品名、订单号等表头字段用于识别订单。

| 订单字段 | 对应约束或操作 |
| --- | --- |
| target_weight_kg、weight_overflow_kg | 订单重量 ≤ T ≤ 订单重量 + 允许多投 kg |
| bloom、visc 的 min / max / target | 上下限约束实投加权预测；明确的目标参与精度排序；单边要求仅约束相应一侧 |
| use_calibration | 求冻力、粘度前逐库存单元应用皮种校准系数 |
| bloom_spread_max | 入选库存单元原始冻力的最大值减最小值 ≤ 上限 |
| ph_min、ph_max | 加权 pH 满足填写的对应界限 |
| color_max、moisture_max、visc_drop_max、cond_max、black_max、fiber_max | 各所选指标分别满足 Σ(库存指标 − 对应上限) × x ≤ 0 |
| trans_450_min、trans_620_min | 两种波长分别满足 Σ(库存指标 − 对应下限) × x ≥ 0 |
| min_batches、max_batches | 不同入选批号数满足上下限 |
| max_weight_spread_kg | 仅比较 S，所有入选批号的最大 X 减最小 X ≤ 上限 |
| min_use_kg、allow_tail_full_clear | 定量和产量测算默认每套每个入选批号至少投 500 kg，同批号跨库位合计。小试可显式传其他整数 kg，0 取消下限。默认关闭尾料清仓，显式允许时，库存不足起配量的批号须取尽才可入选 |
| locked_batches、excluded_batches、allowed_sources | 必选批号至少贡献一份投料；禁用批号和不允许的皮种从候选中排除 |
| demo_share_max | 标记批次的合计投料 ≤ T × 上限百分比 |
| max_split_bags、min_split_kg | 限制部分取用袋数；每袋取出量和余量都须达到下限。库存按实袋核减 |
| batch_moisture_max、batch_trans_450_min | 显式单批筛选，与成品水分和成品透光率分开生效 |
| max_runs、min_run_kg、max_run_kg | 产量模式共用一份库存，各套独立满足质量和选材条件。可省略套数上限 |
| preferred_strategies | 手选策略在同一组硬条件下分别寻优。少用批次按批号计，少用原料种类按皮种计，均匀投料最小化入选批间投料差 |

例如只要求冻力至少 250 g、精确投入 1,000 kg，order 为 {"target_weight_kg":1000,"bloom_min":250}。需同时贴近 255 g 时再传 bloom_target。整单成本比较由库存的价格信息决定。

### 历史参考

同规格、同计划重量且至少 30 单、跨两个年份时可匹配 history_reference。use_history_preference=false 可单独关闭历史平局偏好。前驱显式选 historical_recipe 时可以单独比较历史习惯。历史统计 n 和 years 描述样本；batches、spread、overflow 依次记录各自 P25、中位数、P75。匿名汇总可用 learn_history.py 从原表重建。

## 现场配料

订单可传入 `workshop`。例如 `{"single_source":true,"fifo":true,"bloom_gap":100,"visc_gap":3,"moisture":12,"grinding":100}`。调用方的 target_weight_kg 须包含磨粉补量。跨工艺小样的 disposition_status 为 TRIAL_ONLY，不可签发。

## 属性控制台

定量订单的 attributes 对象支持 lot_min、lot_max、mix_min、mix_max。例如 `{"attributes":{"ash":{"lot_max":2,"mix_max":1.5},"ph":{"mix_min":5,"mix_max":7},"odor":"无异味","salmonella_str":true}}`。单侧边界可独立省略。空对象表示启用控制台且无附加属性门槛；已有订单规格和独立工艺条件照常生效。

库存分类字段 odor、bacteria_str、mold_str、ecoli_str、salmonella_str 支持 include 和 exclude 字符串数组。例如 `{"salmonella_str":{"include":["未检出"],"exclude":["△"]},"bacteria_str":{"max":1000}}`。两类选项不得重叠。启用时缺测批次无法入选；菌落总数及霉菌和酵母菌还可用 max 表示 CFU/g 上限。订单重量行对应 target_weight_kg 与 weight_overflow_kg（最高减最低）。
