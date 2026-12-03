# 明胶配方 MILP 工具

适用演示版本 v2026.12.04

新订单默认 10,000 kg，现场常规单多投 10–25 kg，每批最低投料为订单重量的 10%，最多返回 4 套。冻力和粘度可分别选择目标 ± 百分比、目标 ± 数值或手填上下限。桌面求解预算为 60 秒。

本项目从库存与订单计算候选配方，返回各批投料及本单所选属性的预测值、允许范围与目标偏差。前驱确认订单和库存，后驱按方案 ID 读取配方。工具通过本地 Python 调用，不执行扣库。

选择「用演示库存打开属性控制台」，点选水分双控、透射比、微生物准入或水分与 pH 示例即可填表。订单重量与冻力、粘度均在表内编辑。气味和微生物的「仅选择」和「排除」按库存检验结果生成。属性控制台可分别设置单批准入和按投料量加权的成品上下限。留空的边界不参与限制，气味和微生物只做单批准入。

桌面现场配料默认按同一皮种工艺选材，冻力极差不超过 100 g、粘度极差不超过 3 mPa·s。可设置单批检验门槛、密度极差和磨粉补量。10 吨常规单默认多投 10–25 kg。跨工艺方案只供小样试混，可登记实测值。

## 打开演示

下载演示包后解压。双击 `01 本地配方试算.html` 即可看到 10,000 kg 示例及各批投料量，编辑重量、冻力或粘度后配方自动更新。网页按 100 kg 枚举四个教学批次，可将选中的配方下载为 CSV。双击 `02 明胶配方演示.exe` 可导入自己的库存并使用公斤级 MILP，或用内置库存一键生成 1,200 kg 教学配方。操作录屏在第三项，流程和效果图在第四项。[下载演示包](https://github.com/rushroomer/gelatin-blend-milp/releases/latest/download/gelatin-blend-milp-windows-demo.zip)

Python、两端的演示订单与库存、网页源文件、录屏及打包脚本均在本仓库。运行 `python web/build.py 配方试算.html` 即可离线生成同一网页。替换桌面端库存后，订单条件可以沿用；仅用户选中的属性进入本次配方及结果。

## 接手运行

使用 Python 3.13，在仓库根目录运行以下 PowerShell 命令。测试库存由固定种子生成，不需要现场数据。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python tests_blend_pressure.py --count 0 --sample sample.xlsx
.\.venv\Scripts\python -m streamlit run app.py
```

上传 sample.xlsx，在「按订单重量配料」中点击订单规格。冻力和粘度默认勾选，每次切换规格都会刷新两项的范围和目标。填写 1,000 kg，点「生成配方单」。单批最低投料默认 10% 订单重量，可在选材限制中修改，也可设置批数与批间投料差。结果页用二维图对照入选半成品、混配预测与订单目标，可下载配方单。核对条件页可下载工具调用。

## 按成品区间估算最大产量

在订单页选择「测算库存可配量」，点击规格、确认冻力和粘度范围，按设备情况填写单套重量，再点「测算库存可配量」。结果会比较单套产量与多套合计。

前驱调用 `blend_capacity_v1`。页面同时展示单配方与不限套数的合计产量，也可填写套数上限，多套共享同一份库存。结果含上下界、每套用料与预测质量。下载计算记录即可复核。接口示例见 [AGENT_INTERFACE.md](AGENT_INTERFACE.md)。

## 核对当前方案
在当前方案生产单上点击单元格即可编辑。可以保存多个版本、查看五张工厂原单的实投明细、恢复原始单，并将当前内容导出为 Excel 或打印。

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

发布编号读取仓库根目录的 `VERSION`。网页和教程的 HTML 元数据、Windows 程序属性以及对应的 GitHub 发布标签均使用这个编号。

Windows 发布时运行 `python desktop/build_exe.py`。构建同时更新桌面 EXE、源码验收包、项目方文件夹及对应 ZIP，并逐文件校验。

## 更新操作教程

启动本地 Streamlit 界面后，在安装了 Node.js、Playwright、Edge 和 FFmpeg 的制作机上运行以下命令。录制程序会创建两份教学库存，在浏览器实际操作求解和导出。使用一个新的输出目录即可从头重录。

```powershell
node desktop/record_tutorial.cjs http://127.0.0.1:8501 outputs/tutorial ffmpeg
python desktop/build_tutorial.py outputs/tutorial "演示交付/明胶配方新手教程.html" ffmpeg
```

生成的单个 HTML 含全部视频、操作字幕和练习文件。随后运行 Windows 构建即可把教程包含在交付包中。

## 历史检测与非线性复核

运行 `python historical_response_study.py audit "半成品库存数据2019~2022.xlsx" --output study.json` 可重建配方核查。若有独立成品检测导出，追加 `--assays finished-qc.csv`。CSV 列为 `year,batch_no,spec,assay_id,evidence_type,bloom,visc`，证据类型填写 `finished_product_assay`。检测单号须唯一，批号、年份、规格须与已核对生产单匹配，同一订单在一个分组中使用一次。

研究程序在 2019–2021 训练集筛选 3–5 个有用量变化的原料来源，拟合原料占比对线性预测残差的二次响应面。2022 留出集独立比较加权预测、线性残差修正和二次修正。输出 RMSE、MAPE、R²、系数区间及配对误差改善区间。仅对通过留出验证且位于训练取值范围内的属性开放事后复核。命令为 `python historical_response_study.py postcheck study.json response.json SOLUTION_ID`。当前台账的加权汇总可用于重建配方，训练还需要可追溯的成品实测记录。

## 历史订单回放

本地具备历史台账时，运行以下命令重建订单 2204116 的库存、工具调用、七批替换试算和 MILP 输出。桌面和 Python 页面在库存页提供同一个试算入口。

```powershell
python historical_order_trial.py "半成品库存数据2019~2022.xlsx" "演示交付/历史订单试算"
```

五张不同规格的独立限时搜索可用以下命令复算。输出保留各单原始配方、按日重建的候选库存、指标、实际投料，以及搜索是否穷尽。

```powershell
python historical_free_search.py "半成品库存数据2019~2022.xlsx" "outputs/free_milp/studies.json" --seconds 30
```
