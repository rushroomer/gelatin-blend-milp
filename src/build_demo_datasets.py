"""
构建三套标准演示 Excel 数据集（已按 QA-01 / QA-03 / QA-05 对齐参数与历史重建标记）：
1. case1_202611_现场实拍32批库存.xlsx：允许溢重统一为 50 kg（对齐 implementation_plan.md 验收口径），
   完整保留现场图 1 原始缺测项（如未测铬为 None，绝不伪造数值）与 △ 待复检标记。
2. case2_2022_历史真实库存抽样池.xlsx：显式标记 `is_reconstructed_demo=True`（历史重建演示数据，禁止正式签发）。
3. case3_过约束冲突弹性诊断测试.xlsx：触发严格证明无解 -> 词典序分层弹性松弛 + 自动严格复算核验。
"""
from __future__ import annotations

import os
import sys
import pandas as pd

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from src.data_loader import BatchItem, BlendRequest, parse_inventory_dataframe
from src.excel_io import export_multi_plan_excel, write_input_excel, write_inventory_excel
from src.milp_engine import run_optimization_pipeline


SCREENSHOT_32_ROWS = [
    (3411, "26086110A1",   "酸法牛皮",   "737+805+770+773+326", "2026-11-06", 3411, 4.5, 244, 3.17, 5.0, 10.7, 5.7,  88, 5.9,  0,  6, 0.30, 86, 96, "<10", "<10", "未检出", "未检出", "3黑4纤"),
    (3332, "26086120A1",   "酸法牛皮",   "733+755+751+753+340", "2026-11-06", 3332, 4.5, 253, 3.09, 4.5, 10.9, 5.6,  54, 5.9,  0,  6, None, 89, 97, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    (2222, "26086120A3",   "酸法牛皮",   "767+745+710",         "2026-11-06", 2222, 4.0, 270, 3.24, 5.9, 11.0, 5.7,  49, None, 0,  6, None, 80, 92, "<10", "<10", "未检出", "未检出", "5黑4纤"),
    (1545, "26086130A1",   "酸法牛皮",   "777+768",             "2026-11-06", 1545, 4.5, 223, 2.80, 4.6, 11.3, 5.8,  35, 5.9,  0,  3, None, 87, 97, "<10", "<10", "未检出", "△",     "4黑3纤"),
    (1999, "26086130A3",   "酸法牛皮",   "816+767+416",         "2026-11-06", 1999, 5.5, 145, 2.38, 2.5, 12.2, 5.7,  34, None, 0,  3, None, 84, 96, "<10", "<10", "未检出", "未检出", "6黑3纤"),
    (2255, "26086140A1",   "酸法牛皮",   "851+864+540",         "2026-11-06", 2255, 6.5,  88, 1.99, 2.0, 12.0, 5.7,  51, 5.5,  0,  3, None, 82, 95, "<10", "<10", "未检出", "未检出", "6黑6纤"),
    (1704, "260858567A2",  "酸碱法牛皮", "881+823",             "2026-11-06", 1704, 6.5,  85, 1.99, 4.0, 11.2, 5.6,  56, 5.4,  0,  3, None, 83, 96, "<10", "<10", "未检出", "△",     "5黑4纤"),
    (2684, "26086310B5",   "酸法牛皮",   "794+800+780+310",     "2026-11-06", 2684, 3.0, 287, 3.72, 4.8, 10.4, 5.8,  81, 5.8,  0,  1, 0.28, 86, 96, "<10", "<10", "未检出", "未检出", "3黑3纤"),
    (2244, "26086320B5",   "酸法牛皮",   "771+768+705",         "2026-11-06", 2244, 3.5, 274, 3.09, 5.8, 11.4, 5.9,  43, 5.8,  0,  1, None, 92, 99, "<10", "<10", "未检出", "未检出", "4黑4纤"),
    (3133, "26086320B6",   "酸法牛皮",   "811+760+790+772",     "2026-11-06", 3133, 3.0, 286, 3.33, 4.5, 10.9, 5.9,  75, None, 0,  1, None, 90, 98, "<10", "<10", "未检出", "未检出", "5黑6纤"),
    (3300, "26086510A1",   "酸法牛皮",   "769+759+739+732+301", "2026-11-07", 3300, 3.5, 282, 3.60, 2.5, 10.7, 6.0,  42, 6.0,  0,  3, 0.17, 90, 97, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    (2997, "26086520A3",   "酸法牛皮",   "764+754+746+733",     "2026-11-07", 2997, 4.0, 299, 3.60, 3.1, 10.3, 5.9,  30, 6.1,  0,  3, None, 91, 98, "<10", "<10", "未检出", "△",     "5黑3纤"),
    (2966, "26086530A2",   "酸法牛皮",   "780+743+770+673",     "2026-11-07", 2966, 4.5, 260, 3.08, 2.3, 11.0, 5.9,  32, 6.1,  0,  3, None, 87, 97, "<10", "<10", "未检出", "△",     "4黑6纤"),
    (1549, "26086530A3",   "酸法牛皮",   "782+767",             "2026-11-07", 1549, 4.5, 238, 2.88, 2.4, 10.7, 5.9,  33, None, 0,  3, None, 84, 96, "<10", "<10", "未检出", "△",     "5黑6纤"),
    (2526, "260858567A3",  "酸碱法牛皮", "872+824+830",         "2026-11-07", 2526, 6.0,  89, 2.02, 2.0, 10.9, 5.7,  61, 5.5,  0,  3, None, 85, 97, "<10", "<10", "未检出", "△",     "5黑4纤"),
    (1685, "260858567A3②", "酸碱法牛皮", "844+841",             "2026-11-07", 1685, 6.0,  89, 2.06, 1.9, 11.3, 5.7,  63, None, 0,  3, None, 85, 96, "<10", "<10", "未检出", "△",     "6黑3纤"),
    (2950, "26086610B5",   "酸法牛皮",   "796+786+787+581",     "2026-11-07", 2950, 3.5, 292, 3.41, 2.9, 10.2, 5.9, 111, 5.7,  0,  3, 0.21, 89, 97, "<10", "<10", "未检出", "未检出", "4黑5纤"),
    (2859, "26086620B4",   "酸法牛皮",   "801+786+783+489",     "2026-11-07", 2859, 4.5, 270, 2.88, 1.4, 11.3, 5.8,  34, 5.8,  0,  3, None, 90, 98, "<10", "<10", "未检出", "未检出", "6黑3纤"),
    (3195, "26086620B5",   "酸法牛皮",   "834+788+791+782",     "2026-11-07", 3195, 4.5, 279, 2.95, 2.0, 12.1, 5.7,  15, None, 0,  3, None, 90, 98, "<10", "<10", "未检出", "未检出", "5黑6纤"),
    (2082, "26086330B6",   "酸法牛皮",   "821+814+447",         "2026-11-07", 2082, 4.5, 226, 2.50, 2.0, 11.6, 5.7,  35, 5.8,  0,  1, None, 90, 98, "<10", "<10", "未检出", "未检出", "6黑4纤"),
    (1634, "26086340B4",   "酸法牛皮",   "840+794",             "2026-11-07", 1634, 4.5, 186, 2.21, 1.8, 10.7, 5.7,  34, 5.8,  0,  1, None, 84, 96, "<10", "<10", "未检出", "未检出", "5黑4纤"),
    (1999, "26087010A1",   "酸碱法牛皮", "765+794+440",         "2026-11-08", 1999, 4.5, 183, 3.70, 2.7, 10.5, 5.9,  68, 5.5,  0,  6, 0.31, 85, 96, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    (2950, "26086710A2",   "酸碱法牛皮", "743+747+734+726",     "2026-11-08", 2950, 4.5, 250, 4.32, 2.5, 10.3, 5.9,  86, 5.3,  0, 15, 1.32, 83, 95, "<10", "<10", "未检出", "未检出", "5黑2纤"),
    (1756, "26086720A1",   "酸碱法牛皮", "756+743+257",         "2026-11-08", 1756, 4.5, 248, 4.43, 4.5, 10.4, 6.0,  89, 5.2,  0, 15, None, 86, 96, "<10", "<10", "未检出", "未检出", "3黑2纤"),
    (1476, "26086730A2",   "酸碱法牛皮", "764+712",             "2026-11-08", 1476, 5.0, 222, 4.67, 5.1, 10.3, 6.3, 110, 5.1,  0, 15, None, 83, 97, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    (2138, "26086740A3",   "酸碱法牛皮", "780+781+577",         "2026-11-08", 2138, 5.5, 199, 4.39, 3.6,  9.2, 5.8,  91, 5.2,  0, 15, None, 75, 93, "<10", "<10", "未检出", "未检出", "5黑2纤"),
    (3651, "26086910B4",   "酸法牛皮",   "818+795+797+801+440", "2026-11-08", 3651, 3.5, 289, 3.54, 1.7,  9.7, 5.8,  39, 5.4,  0,  3, 0.17, 89, 97, "<10", "<10", "未检出", "未检出", "6黑1纤"),
    (3256, "26086920B5",   "酸法牛皮",   "827+811+818+800",     "2026-11-08", 3256, 4.0, 268, 2.95, 1.4, 11.8, 5.9,  35, 5.4,  0,  3, None, 89, 98, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    (2150, "26086920B6",   "酸法牛皮",   "814+831+505",         "2026-11-08", 2150, 4.0, 295, 3.22, 1.2, 11.8, 5.9,  31, None, 0,  3, None, 89, 98, "<10", "<10", "未检出", "未检出", "3黑2纤"),
    (2129, "26086930B6",   "酸法牛皮",   "831+872+426",         "2026-11-08", 2129, 4.5, 109, 1.80, 2.2, 12.3, 5.7,  50, 5.7,  0,  3, None, 88, 98, "<10", "<10", "未检出", "未检出", "6黑4纤"),
    (2007, "26086630B5",   "酸法牛皮",   "863+884+260",         "2026-11-08", 2007, 4.5, 118, 1.84, 0.0, 12.1, 5.8,  28, 5.9,  0,  1, None, 88, 98, "<10", "<10", "未检出", "未检出", "5黑3纤"),
    (2142, "26086640B6",   "酸法牛皮",   "880+885+377",         "2026-11-08", 2142, 4.5, 155, 2.02, 0.0, 11.8, 5.8,  26, 5.9,  0,  1, None, 86, 98, "<10", "<10", "未检出", "未检出", "2黑4纤"),
]

HUMAN_BENCHMARK_2611060 = [
    {"batch_id": "26086320B6", "used_kg":  760, "pieces": 1, "bloom": 286, "viscosity": 3.33, "remark": ""},
    {"batch_id": "26086530A3", "used_kg": 1549, "pieces": 2, "bloom": 238, "viscosity": 2.88, "remark": ""},
    {"batch_id": "26086330B6", "used_kg": 2082, "pieces": 3, "bloom": 226, "viscosity": 2.50, "remark": ""},
    {"batch_id": "26086910B4", "used_kg": 2038, "pieces": 3, "bloom": 289, "viscosity": 3.54, "remark": ""},
    {"batch_id": "26086920B5", "used_kg": 1440, "pieces": 2, "bloom": 268, "viscosity": 2.95, "remark": "640（818）+800"},
    {"batch_id": "26086640B6", "used_kg": 2142, "pieces": 3, "bloom": 155, "viscosity": 2.02, "remark": ""},
]


def _rows_to_pool(rows) -> list[BatchItem]:
    cols = [
        "结余数量", "批号", "皮种", "分别数量", "检验日期", "重量kg",
        "色泽", "冻力Bloom g", "勃氏粘度 mPa.s", "粘度下降 %", "水份 %", "PH",
        "电导率", "等电点", "过氧化物", "二氧化硫 ＜1ml", "铬", "透光率450nm", "透光率620nm",
        "细菌总数", "霉菌", "大肠杆菌", "沙门氏菌", "杂质"
    ]
    df = pd.DataFrame(rows, columns=cols)
    return parse_inventory_dataframe(df, is_reconstructed_demo=False)


def build_all_datasets() -> None:
    demo_dir = os.path.join(ROOT_DIR, "demo_data")
    os.makedirs(demo_dir, exist_ok=True)

    pool_c1 = _rows_to_pool(SCREENSHOT_32_ROWS)
    req_c1 = BlendRequest(
        batch_no="2611060",
        product_name="食品添加剂 明胶",
        spec="220BL",
        prod_date="2026-11-10",
        pack_spec="25kg/袋",
        target_weight_kg=10000,
        weight_overflow_kg=50,          # 对齐计划验收口径 10,000 ~ 10,050 kg
        mesh_size="8目",
        bag_type="常规外袋",
        order_note="入库10吨，混合，加拌1小时",
        bloom_target=236.0, bloom_min=233.0, bloom_max=239.0,
        visc_target=2.80, visc_min=2.76, visc_max=2.84,
        bloom_spread_max=150.0,
        color_max=4.5, moisture_max=12.0, visc_drop_max=4.5,
        ph_min=5.5, ph_max=6.1, cond_max=80.0,
        trans_450_min=86.0, trans_620_min=96.5,
        black_max=5.2, fiber_max=5.0,
        so2_max=10.0, batch_so2_max=30.0, chromium_max=2.0,
        allowed_sources=["酸法牛皮"],
        peroxide_max=0.0,
        allow_pending_micro=True,
        allow_unmeasured_safety=True,
        max_batches=6,
        min_use_kg=500,                 # 对齐计划默认口径 500 kg
        allow_tail_full_clear=False,
        max_split_bags=1,
        min_split_kg=20,
    )
    path_c1 = os.path.join(demo_dir, "case1_202611_现场实拍32批库存.xlsx")
    write_input_excel(path_c1, req_c1, pool_c1, benchmark_rows=HUMAN_BENCHMARK_2611060)
    print(f"[OK] Built {path_c1} ({len(pool_c1)} batches, {sum(b.stock_kg for b in pool_c1):,} kg)")

    hist_path = os.path.join(ROOT_DIR, "半成品库存数据2019~2022.xlsx")
    if os.path.exists(hist_path):
        df_cow = pd.read_excel(hist_path, sheet_name="牛皮", header=1).tail(100).copy()
        df_cow.iloc[:, 0] = df_cow.iloc[:, 5]
        pool_cow = parse_inventory_dataframe(df_cow, default_category="牛皮", is_reconstructed_demo=True)[-85:]

        df_pig = pd.read_excel(hist_path, sheet_name="猪皮", header=1).tail(50).copy()
        df_pig.iloc[:, 0] = df_pig.iloc[:, 5]
        pool_pig = parse_inventory_dataframe(df_pig, default_category="猪皮", is_reconstructed_demo=True)[-35:]

        pool_c2 = pool_cow + pool_pig
        req_c2 = BlendRequest(
            batch_no="2212088",
            product_name="食品添加剂 明胶",
            spec="220BL",
            prod_date="2022-12-28",
            target_weight_kg=10000,
            weight_overflow_kg=50,
            bloom_target=234.0, bloom_min=230.0, bloom_max=238.0,
            visc_target=2.85, visc_min=2.75, visc_max=2.95,
            bloom_spread_max=150.0,
            color_max=5.0, moisture_max=13.0, visc_drop_max=5.0,
            ph_min=5.4, ph_max=6.2, cond_max=100.0,
            trans_450_min=80.0, trans_620_min=94.0,
            black_max=10.0, fiber_max=6.0,
            so2_max=30.0, batch_so2_max=40.0, chromium_max=2.0,
            batch_trans_450_min=65.0,
            allowed_sources=["酸法牛皮", "酸碱法牛皮", "碱法牛皮", "鲜皮"],
            peroxide_max=30.0,
            allow_pending_micro=True,
            allow_unmeasured_safety=True,
            max_batches=8,
            min_use_kg=500,
            max_split_bags=1,
            min_split_kg=20,
        )
        path_c2 = os.path.join(demo_dir, "case2_2022_历史真实库存抽样池.xlsx")
        write_input_excel(path_c2, req_c2, pool_c2)
        print(f"[OK] Built {path_c2} ({len(pool_c2)} batches, {sum(b.stock_kg for b in pool_c2):,} kg)")

    req_c3 = BlendRequest(
        batch_no="2611061-严苛测试",
        product_name="食品添加剂 明胶",
        spec="220BL",
        prod_date="2026-11-10",
        target_weight_kg=10000,
        weight_overflow_kg=20,
        bloom_target=236.0, bloom_min=234.0, bloom_max=238.0,
        visc_target=2.80, visc_min=2.78, visc_max=2.82,
        bloom_spread_max=100.0,
        color_max=4.0, moisture_max=11.5,
        trans_450_min=91.5, trans_620_min=98.5,
        black_max=3.5, fiber_max=3.5,
        so2_max=10.0, batch_so2_max=30.0, chromium_max=2.0,
        allowed_sources=["酸法牛皮"],
        max_batches=4,
        min_use_kg=1500,
        max_split_bags=0,
        min_split_kg=20,
    )
    path_c3 = os.path.join(demo_dir, "case3_过约束冲突弹性诊断测试.xlsx")
    write_input_excel(path_c3, req_c3, pool_c1)
    print(f"[OK] Built {path_c3}")


def build_lightweight_demo_workbooks() -> None:
    """
    构建项目演示专用的轻量化半成品库存 Excel（约 17KB，不依赖 18MB 历史大表）：
    - 完整忠实保留 32 批现场实拍原始批号及源检验记录（含原始铬未测为空、沙门氏菌 △ 待复检标记，绝不篡改真实批号质检值）；
    - 另补充 6 批独立合成批号（DM261101B2 ~ DM261106C2，显式标记 is_reconstructed_demo=True 演示样本）用于 180BL/200BL/240BL 多规格演示；
    - 同步生成默认多方案产物搭配输出 Excel（1 个 Sheet = 1 套方案，最多 5 个 Sheet，严格遵循签发门禁）。
    """
    extra_multi_spec_rows = [
        (3120, "DM261101B2", "酸法牛皮", "780+790+775+775", "2026-11-05", 3120, 4.0, 212, 2.68, 2.2, 11.2, 5.8, 42, 5.8, 0, 2, 0.22, 88, 97, "<10", "<10", "未检出", "未检出", "3黑3纤"),
        (2890, "DM261102B3", "酸法牛皮", "740+730+720+700", "2026-11-05", 2890, 4.0, 198, 2.55, 2.1, 11.4, 5.7, 45, 5.8, 0, 2, 0.24, 87, 97, "<10", "<10", "未检出", "未检出", "4黑3纤"),
        (3040, "DM261103A4", "碱法牛皮", "760+760+760+760", "2026-11-04", 3040, 4.5, 192, 2.74, 2.4, 11.5, 5.8, 48, 5.7, 0, 3, 0.26, 86, 96, "<10", "<10", "未检出", "未检出", "4黑4纤"),
        (2760, "DM261104A5", "碱法牛皮", "700+690+690+680", "2026-11-04", 2760, 4.5, 218, 2.92, 2.3, 11.1, 5.8, 46, 5.7, 0, 3, 0.25, 87, 97, "<10", "<10", "未检出", "未检出", "3黑3纤"),
        (2640, "DM261105C1", "酸法牛皮", "660+660+660+660", "2026-11-06", 2640, 3.5, 256, 3.02, 2.0, 10.8, 5.8, 38, 5.9, 0, 2, 0.19, 90, 98, "<10", "<10", "未检出", "未检出", "3黑2纤"),
        (2980, "DM261106C2", "酸法牛皮", "750+750+740+740", "2026-11-06", 2980, 4.0, 178, 2.42, 2.2, 11.6, 5.7, 40, 5.8, 0, 2, 0.21, 86, 97, "<10", "<10", "未检出", "未检出", "4黑3纤"),
    ]
    # 1. 忠实保留 32 批现场原始检验记录（不篡改真实批号的 None / △）
    pool_real = _rows_to_pool(SCREENSHOT_32_ROWS)
    # 2. 6 批独立合成多规格扩展样本显式标记 is_reconstructed_demo=True
    pool_synth = _rows_to_pool(extra_multi_spec_rows)
    for sb in pool_synth:
        sb.is_reconstructed_demo = True
        sb.remark = "多规格演示样本"
    pool_demo = pool_real + pool_synth

    req_demo = BlendRequest(
        batch_no="2611060",
        product_name="食品添加剂 明胶",
        spec="220BL",
        prod_date="2026-11-10",
        pack_spec="25kg/袋",
        target_weight_kg=10000,
        weight_overflow_kg=50,
        mesh_size="8目",
        bag_type="常规外袋",
        order_note="入库10吨，混合，加拌1小时",
        bloom_target=236.0, bloom_min=233.0, bloom_max=239.0,
        visc_target=2.80, visc_min=2.76, visc_max=2.84,
        bloom_spread_max=150.0,
        color_max=4.5, moisture_max=12.0, visc_drop_max=4.5,
        ph_min=5.5, ph_max=6.1, cond_max=80.0,
        trans_450_min=86.0, trans_620_min=96.5,
        black_max=5.2, fiber_max=5.0,
        so2_max=10.0, batch_so2_max=30.0, chromium_max=2.0,
        allowed_sources=["酸法牛皮"],
        peroxide_max=0.0,
        allow_pending_micro=True,
        allow_unmeasured_safety=True,
        max_batches=6,
        min_use_kg=500,
        allow_tail_full_clear=False,
        max_split_bags=1,
        min_split_kg=20,
    )

    in_path = os.path.join(ROOT_DIR, "演示用半成品库存表.xlsx")
    write_inventory_excel(in_path, pool_demo)
    print(f"[OK] Built lightweight demo input: {in_path} ({len(pool_demo)} batches, {os.path.getsize(in_path)/1024:.1f} KB)")

    rep_demo = run_optimization_pipeline(pool_demo, req_demo, max_solutions=5)
    out_path = os.path.join(ROOT_DIR, "产物搭配方案输出.xlsx")
    export_multi_plan_excel(req_demo, pool_demo, rep_demo, output_path=out_path, max_sheets=5)
    print(f"[OK] Built multi-plan output: {out_path} ({len(rep_demo.solutions)} sheets, {os.path.getsize(out_path)/1024:.1f} KB)")


if __name__ == "__main__":
    build_all_datasets()
    build_lightweight_demo_workbooks()
