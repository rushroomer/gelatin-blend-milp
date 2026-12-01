"""Draw the projectable process diagram using the shared example and a real MILP result."""
import argparse
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.agent_tools import make_solve_call, solve_call
from src.data_loader import compute_inventory_snapshot_hash
from src.inventory_balance import read_inventory


def draw(path, font_dir):
    pool = read_inventory((ROOT / "src/example_inventory.csv").read_bytes(), "stock.csv")
    order = json.loads((ROOT / "src/example_order.json").read_text(encoding="utf-8"))["order"]
    report = solve_call(pool, make_solve_call(order, compute_inventory_snapshot_hash(pool), max_solutions=1))
    plan = report.solutions[0]
    image = Image.new("RGB",(1600,900),"#f4f6f1")
    g = ImageDraw.Draw(image)
    def t(x,y,value,size=28,color="#173d36",bold=False):
        f = ImageFont.truetype(str(font_dir / ("msyhbd.ttc" if bold else "msyh.ttc")),size)
        g.text((x,y),value,font=f,fill=color,anchor="lt")
    def panel(box):
        g.rounded_rectangle(box,radius=18,fill="#ffffff",outline="#cbd9d1",width=2)
    g.rectangle((0,0,1600,16),fill="#0b6457")
    t(65,62,"从订单到配方",62,bold=True)
    t(68,154,"输入订单和可用库存，求解后得到每个批号的实际投料量。",29,"#46635b")
    columns=[(65,"订单与库存",["订单重量、冻力与粘度","各批余量、检测值、单价"]),
             (596,"MILP 选批与分配",["满足订单和投料限制","依次比较目标偏差、成本、批数"]),
             (1127,"输出配方单",["列出批号、投料和占比","核对指标，导出生产单"])]
    for x,title,items in columns:
        panel((x,274,x+407,522))
        t(x+24,316,title,36,bold=True)
        for i,label in enumerate(items):
            t(x+24,413+i*44,label,22,"#3d5952")
    for x in (480,1011):
        g.line((x+14,397,x+87,397),fill="#247664",width=5)
        g.polygon([(x+83,386),(x+100,397),(x+83,408)],fill="#247664")
    g.rounded_rectangle((65,611,1534,829),radius=20,fill="#173d36")
    t(96,643,f"示例订单    {order['target_weight_kg']:,} kg",31,"#d2f1e0",True)
    pieces="    +    ".join(f"{k}  {kg:,} kg" for k,kg in plan.lot_weights_kg.items())
    t(96,706,pieces,38,"#ffffff",True)
    checks={key:sum(i.used_kg*getattr(next(b for b in pool if b.batch_id==i.batch_id),key) for i in plan.items)/plan.total_kg for key in ("bloom","viscosity")}
    t(96,778,f"加权冻力 {checks['bloom']:g} g     ·     加权粘度 {checks['viscosity']:g} mPa·s",23,"#c3e1d2")
    path.parent.mkdir(parents=True,exist_ok=True)
    image.save(path)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("output",type=Path)
    parser.add_argument("--fonts",type=Path,default=Path("C:/Windows/Fonts"))
    args=parser.parse_args()
    draw(args.output,args.fonts)
