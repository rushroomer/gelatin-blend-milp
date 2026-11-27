# 明胶配方 MILP 工具

本项目从库存与订单计算候选配方，返回各批投料及本单所选属性的预测值、允许范围与目标偏差。前驱确认订单和库存，后驱按方案 ID 读取配方。工具通过本地 Python 调用，不执行扣库。

## 接手运行

使用 Python 3.13，在仓库根目录运行以下 PowerShell 命令。测试库存由固定种子生成，不需要现场数据。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python tests_blend_pressure.py --count 0 --sample sample.xlsx
.\.venv\Scripts\python -m streamlit run app.py
```

上传 sample.xlsx，选择「按订单重量配料」，填写 1,000 kg，点击「下一步 · 算法求解」和「开始计算」。合成库存全部标有演示标记，试用时允许使用演示料。另一种入口是使用已授权的现场库存，自行设置允许皮种、批数和批间重量差。订单可在「查看算法实际输入」下载为工具调用 JSON，结果页可下载完整响应以及当前所选方案的后驱调用。

## 按成品区间估算最大产量

上传库存，在「填写配料要求」选择「测算库存可配量」，填写条件或展开「试用示例」。点击「下一步 · 算法求解」和「开始测算可配量」，在结果页查看两种生产安排。也可自行编辑冻力、粘度、每套最多用几批、批间投料量差等条件。无需预先指定要生产多少 kg。设备容量可填在「每套最多投料」，留空时按库存与选材限制求解。

前驱调用 `blend_capacity_v1`。页面同时展示单配方与不限套数的合计产量，也可填写套数上限，多套共享同一份库存。结果含上下界、每套用料与预测质量。下载计算记录即可复核。接口示例见 [AGENT_INTERFACE.md](AGENT_INTERFACE.md)。

## 给同事演示求解过程

桌面演示首页可直接观看样例库存的 16 步配方演进。左侧显示当前产量和增量，右侧按套显示各批重量，标出新增、退出和用量变化。可暂停、拖动或切换播放速度。本例每套设备容量为 1,000 kg，未设套数上限，归档方案合计 16 套、16,000 kg，属于已找到的可行量。回放默认展示 16 步，自动翻到正发生变化的套次，也可手动翻页。

计算自己的订单时使用相同的回放界面。精选按实际改进次数最多展示 16 个状态；候选较少时显示实际步数。在完整记录中可核对理论界限和最终求解状态。

「保存本次交互回放」导出一个可离线打开的 HTML 文件，含本次记录的批号和各批用量。接收人可以播放、拖动时间轴和切换目标。严格定量订单记录每个独立策略的搜索，区间产量分别记录单套和联合优化。模型建立前就被准入规则拦截的请求显示阻断原因。

## 协作位置

| 责任 | 文件 | 复核方式 |
| --- | --- | --- |
| 前驱接口 | src/agent_tools.py、blend_tool.py | 从 tool_definitions() 获取当前输入 schema，在本地解析库存并绑定快照 |
| 求解 | src/data_loader.py、src/milp_engine.py | 检查输入来源、硬约束、最优性依据、超时与诊断状态 |
| 界面、Excel 与后驱 | app.py、src/excel_io.py、src/recipe_charts.py | 比较同一个 request_id、solution_id 和各库位实投量 |
| 回归 | tests_agent_handoff.py、tests_blend_pressure.py | 网页请求重放、Excel 实单、独立小实例枚举和规模压力测试 |

在功能分支修改后发 pull request。涉及调用字段、单位或状态的更改需要同时更新实现、接口说明和对应回归。历史业务输入各自在授权环境保存；合作者可用上面的合成库存复现工程测试。

```powershell
.\.venv\Scripts\python tests_agent_handoff.py
.\.venv\Scripts\python tests_blend_pressure.py --count 80 --seed 20261127
.\.venv\Scripts\python tests_blend_pressure.py --count 0 --sizes 120 500 1000 2000 --many-bags 500 1000
```

工具调用、失败分支及可复制的示例见 [前后驱接口](AGENT_INTERFACE.md)。本次历史、随机和规模测试的范围及结果见 [可靠性复核](PRESSURE_RESULTS.md)。

Windows 发布时运行 `python desktop/build_exe.py`。构建同时更新桌面 EXE、源码验收包、项目方文件夹及对应 ZIP，并逐文件校验。
