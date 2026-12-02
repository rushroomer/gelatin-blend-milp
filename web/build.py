"""Build the offline and hosted order page from the same order and stock as the desktop demo."""
import base64
import argparse
import csv
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return {row["批号"]: row for row in csv.DictReader(stream)}


def build(output):
    default = json.loads((ROOT / "src/example_order.json").read_text(encoding="utf-8"))["order"]
    stock_a = read_csv(ROOT / "src/example_inventory.csv")
    stock_b = read_csv(HERE / "low_stock.csv")
    if stock_a.keys() != stock_b.keys():
        raise ValueError("两份演示库存应包含相同的批号")
    lots = []
    for batch, row in stock_a.items():
        source = row["皮种"]
        lots.append(dict(id=batch, source=source, family="牛皮" if "牛皮" in source else "猪皮",
                         bloom=float(row["冻力"]), visc=float(row["粘度"]), price=float(row["单价（元/kg）"]),
                         stock={"A": int(row["结余数量"]), "B": int(stock_b[batch]["结余数量"])}))
    data = dict(step=100, lots=lots, order=dict(kg=default["target_weight_kg"], minKg=default["min_use_kg"],
                **{key: [default.get(f"{key}_{part}") for part in ("min","target","max")] for key in ("bloom","visc")}))
    data["form"] = (HERE / "production_template.html").read_text(encoding="utf-8")
    for key, name in (("editor","paper_editor.js"),("zip","paper_zip.js"),("tools","paper_tools.html")):
        data[key] = (ROOT / "src" / name).read_text(encoding="utf-8")
    data["originalOrders"] = json.loads((ROOT / "src/original_orders.json").read_text(encoding="utf-8"))
    data["book"] = base64.b64encode((ROOT / "src/production_form.xlsx").read_bytes()).decode()
    sections = {"STYLES": (HERE / "screen.css").read_text(encoding="utf-8"),
                "DATA": "const DATA = " + json.dumps(data, ensure_ascii=False).replace("<", r"\u003c") + ";",
                "SOLVER": (HERE / "solver.js").read_text(encoding="utf-8"),
                "APP": (HERE / "app.js").read_text(encoding="utf-8")}
    html = (HERE / "template.html").read_text(encoding="utf-8")
    html = html.replace("{{VERSION}}", (ROOT / "VERSION").read_text(encoding="ascii").strip())
    for key, content in sections.items():
        html = html.replace(f"/* {key} */", content)
    for tag in ("A", "B"):
        total = sum(lot["stock"][tag] for lot in lots)
        html = html.replace(f"库存 {tag} · " + ("4,100" if tag == "A" else "1,200") + " kg", f"库存 {tag} · {total:,} kg")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(html.encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
