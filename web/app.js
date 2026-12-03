"use strict";
const el = (id) => document.getElementById(id);
const axes = {
  bloom: { name: "冻力", unit: "g", step: "0.1" },
  visc: { name: "粘度", unit: "mPa·s", step: "0.01" },
};
const parts = ["下限", "目标", "上限"];
const fmt = (val, digits = 2) =>
  Number(val).toLocaleString("zh-CN", { maximumFractionDigits: digits });
let current = null;
for (const [key, axis] of Object.entries(axes)) {
  const row = document.createElement("div");
  row.className = "metric";
  row.innerHTML =
    '<label><input type="checkbox" checked id="use-' +
    key +
    '">' +
    axis.name +
    "<small>" +
    axis.unit +
    "</small></label>";
  parts.forEach((part, i) => {
    const input = document.createElement("input");
    input.type = "number";
    input.step = axis.step;
    input.min = "0";
    input.id = key + i;
    input.setAttribute("aria-label", axis.name + part);
    input.placeholder = "—";
    input.value = DATA.order[key][i] ?? "";
    row.append(input);
  });
  el("metrics").append(row);
}
el("kg").value = 10000;
for (const lot of DATA.lots) lot.stock.C = lot.stock.A * 3;
el("stock").add(new Option("演示库存 C · 12,300 kg", "C"), 0);
el("stock").value="C";
el("minKg").value = DATA.order.minKg;
for(const [key,axis] of Object.entries(axes)){
  const group=document.createElement("div");
  group.innerHTML='<label>'+axis.name+'误差方式<select id="'+key+'Mode"><option value="range">手填上下限</option><option value="pct">目标 ± 百分比</option><option value="abs">目标 ± 数值</option></select></label><label hidden>允许误差<input id="'+key+'Err" type="number" min="0" step="any" value="1"></label>';
  el("metrics").append(group);
}
function readOrder() {
  const order = {
    kg: el("kg").valueAsNumber,
    minKg: el("minKg").valueAsNumber,
    stock: el("stock").value,
    style: el("style").value,
    family: el("family").value,
  };
  order.overflow=el("overflow").valueAsNumber;
  if(!Number.isSafeInteger(order.overflow)||order.overflow<0)throw Error("允许多投量应为非负整数。");
  if(el("minMode").value==="pct"){
    const pct=el("minPct").valueAsNumber;
    if(!Number.isFinite(pct)||pct<0||pct>100)throw Error("单批最低百分比应在 0 至 100 之间。");
    order.minKg=Math.ceil(order.kg*pct/100);
  }
  el("minKg").disabled=el("minMode").value==="pct";
  el("minPct").disabled=!el("minKg").disabled;
  if (!Number.isSafeInteger(order.kg) || order.kg <= 0)
    throw Error("订单重量应为正整数 kg。");
  if (!Number.isSafeInteger(order.minKg) || order.minKg < 0)
    throw Error("每批最低投料应为零或正整数。");
  for (const [key, axis] of Object.entries(axes)) {
    const active = el("use-" + key).checked;
    const bounds = parts.map((_, i) => {
      const input = el(key + i);
      input.disabled = !active;
      if (!active || (!input.value && !input.validity.badInput)) return null;
      if (!Number.isFinite(input.valueAsNumber) || input.valueAsNumber < 0)
        throw Error("请检查" + axis.name + "的数值。");
      return input.valueAsNumber;
    });
    if (!active) {
      order[key] = null;
      continue;
    }
    const mode=el(key+"Mode").value;
    const err=el(key+"Err");
    err.parentElement.hidden=mode==="range";
    if(mode!=="range"){
      if(bounds[1]===null||!Number.isFinite(err.valueAsNumber)||err.valueAsNumber<0)throw Error("请填写目标和非负误差。");
      const delta=err.valueAsNumber*(mode==="pct"?bounds[1]/100:1);
      bounds[0]=Math.max(0,bounds[1]-delta);bounds[2]=bounds[1]+delta;
      for(const i of [0,2]){el(key+i).value=Number(bounds[i].toFixed(8));el(key+i).disabled=true;}
    }
    const values = bounds.filter((v) => v !== null);
    if (!values.length) throw Error("请填写" + axis.name + "的下限、目标或上限，也可取消勾选。");
    if (values.some((v, i) => i > 0 && v < values[i - 1]))
      throw Error(axis.name + "的下限、目标和上限应从小到大排列。");
    order[key] = bounds;
  }
  return order;
}
function addCell(tr, tag, content) {
  const cell = document.createElement(tag);
  cell.textContent = content;
  tr.append(cell);
}
function chart(order, plan, chosen) {
  const keys = Object.keys(axes).filter((k) => order[k]);
  el("graph-panel").hidden = !keys.length;
  if (!keys.length) {
    el("graph").replaceChildren();
    return;
  }
  if (keys.length === 1) {
    const k = keys[0],
      unit = axes[k].unit,
      target = order[k][1];
    el("graph").innerHTML =
      '<div class="single"><ul>' +
      chosen.map((l) => "<li>" + l.id + " · " + fmt(l[k], 3) + " " + unit + "</li>").join("") +
      "</ul>配方预测 " +
      fmt(plan[k], 3) +
      " " +
      unit +
      (target === null ? "" : " · 订单目标 " + fmt(target, 3) + " " + unit) +
      "</div>";
    return;
  }
  const W = 610,
    H = 214,
    L = 57,
    T = 15,
    R = 42,
    B = 42;
  function extent(k) {
    const vals = [...order[k].filter((v) => v !== null), ...chosen.map((l) => l[k]), plan[k]];
    const min = Math.min(...vals),
      max = Math.max(...vals),
      margin = Math.max((max - min) * 0.1, k === "bloom" ? 1 : 0.015);
    return [min - margin, max + margin];
  }
  const [xmin, xmax] = extent("bloom"),
    [ymin, ymax] = extent("visc");
  const x = (n) => L + ((W - L - R) * (n - xmin)) / (xmax - xmin),
    y = (n) => H - B - ((H - T - B) * (n - ymin)) / (ymax - ymin);
  const txt = (xx, yy, t, anchor = "start", color = "#405a58", size = 11) =>
    '<text x="' +
    xx +
    '" y="' +
    yy +
    '" text-anchor="' +
    anchor +
    '" fill="' +
    color +
    '" font-size="' +
    size +
    '">' +
    t +
    "</text>";
  const line = (x1, y1, x2, y2, color, dash = "", width = 1) =>
    '<line x1="' +
    x1 +
    '" y1="' +
    y1 +
    '" x2="' +
    x2 +
    '" y2="' +
    y2 +
    '" stroke="' +
    color +
    '" stroke-width="' +
    width +
    '" stroke-dasharray="' +
    dash +
    '"/>';
  const [xl, xt, xh] = order.bloom,
    [yl, yt, yh] = order.visc;
  let svg =
    '<svg viewBox="0 0 ' +
    W +
    " " +
    H +
    '" role="img" aria-label="冻力与粘度坐标图，显示每个入选批次、配方预测与订单目标">';
  if ([xl, xh, yl, yh].some((v) => v !== null)) {
    const a = x(xl ?? xmin),
      b = x(xh ?? xmax),
      c = y(yh ?? ymax),
      d = y(yl ?? ymin);
    svg +=
      '<rect x="' +
      a +
      '" y="' +
      c +
      '" width="' +
      (b - a) +
      '" height="' +
      (d - c) +
      '" fill="#eef6ee" stroke="#bdcfbd"/>';
  }
  for (let n = 0; n <= 4; n++) {
    const xx = L + ((W - L - R) * n) / 4,
      yy = T + ((H - T - B) * n) / 4;
    svg +=
      line(L, yy, W - R, yy, "#d9e3dc", "2 4") +
      txt(L - 7, yy + 4, fmt(ymax - ((ymax - ymin) * n) / 4, 2), "end");
    svg += txt(xx, H - B + 16, fmt(xmin + ((xmax - xmin) * n) / 4, 1), "middle");
  }
  svg += line(L, T, L, H - B, "#859b91") + line(L, H - B, W - R, H - B, "#859b91");
  svg +=
    txt(L, T - 4, "粘度 (mPa·s)", "start", "#314c48", 10) +
    txt((L + W - R) / 2, H - 2, "冻力 (g)", "middle");
  const target = xt !== null && yt !== null;
  if (target)
    for (const l of chosen) svg += line(x(l.bloom), y(l.visc), x(xt), y(yt), batchColor(l,chosen), "4 3", 1.7);
  if (xt !== null && !target) svg += line(x(xt), T, x(xt), H - B, "#a57947", "4 3");
  if (yt !== null && !target) svg += line(L, y(yt), W - R, y(yt), "#a57947", "4 3");
  const occupied = [];
  for (const lot of chosen) {
    const xx = x(lot.bloom),
      yy = y(lot.visc);
    svg +=
      '<circle cx="' +
      xx +
      '" cy="' +
      yy +
      '" r="' + (14*Math.sqrt(lot.kg/plan.weights.reduce((a,b)=>a+b,0))) + '" fill="' + batchColor(lot,chosen) + '" stroke="white" stroke-width="1.5"><title>' +
      lot.id +
      " · " +
      fmt(lot.kg) +
      " kg</title></circle>";
    const tx = Math.max(L + 27, Math.min(W - R - 27, xx));
    const ty =
      [yy > 40 ? yy - 10 : yy + 17, yy + 18, yy - 23].find((a) =>
        occupied.every((p) => Math.abs(p[0] - tx) > 45 || Math.abs(p[1] - a) > 11),
      ) ?? yy + 20;
    occupied.push([tx, ty]);
    svg += txt(tx, ty, lot.id, "middle", batchColor(lot,chosen), 12);
  }
  if (target)
    svg +=
      '<circle cx="' +
      x(xt) +
      '" cy="' +
      y(yt) +
      '" r="9" fill="none" stroke="#896333" stroke-width="2"/>';
  const px = x(plan.bloom),
    py = y(plan.visc);
  svg +=
    '<path d="M ' +
    px +
    " " +
    (py - 5) +
    ' l 5 5 -5 5 -5 -5 z" fill="#aa542d" stroke="white"/></svg>';
  el("graph").innerHTML =
    svg +
    '<div class="legend"><span><i class="lg-lot"></i>入选半成品</span>' +
    (xt !== null || yt !== null ? '<span><i class="lg-target"></i>订单目标</span>' : "") +
    '<span><i class="lg-pred"></i>配方预测</span></div>';
}
function batchColor(lot,chosen) {
  const palette=["#176e92","#a64e20","#427431","#78539e","#a63f63","#007973","#655b27","#475caa"];
  const i=chosen.map(item=>item.id).sort().indexOf(lot.id);
  return palette[i]||"hsl("+((i*137.5)%360)+" 55% 40%)";
}
function display() {
  const { order, plans } = current,
    idx = Number(el("choice").value) || 0,
    plan = plans[idx];
  el("recipe-title").textContent = idx ? "备选配方单" : "推荐配方单";
  el("result").hidden = false;
  el("empty").hidden = true;
  el("download").disabled = false;
  el("status").textContent =
    "库存 " + order.stock + " · " + plan.batches + " 批入选 · 满足订单条件";
  const chosen = DATA.lots.map((lot, i) => ({ ...lot, kg: plan.weights[i] })).filter((l) => l.kg);
  current.chosen = chosen;
  current.plan = plan;
  const scores = [];
  for (const [key, axis] of Object.entries(axes))
    if (order[key]) scores.push([axis.name + "预测", fmt(plan[key], 3), axis.unit]);
  scores.push(["原料成本", fmt(plan.cost), "元"]);
  el("scores").innerHTML = scores
    .map(
      ([label, value, unit]) =>
        '<div class="score"><span>' +
        label +
        "</span><strong>" +
        value +
        "</strong><small>" +
        unit +
        "</small></div>",
    )
    .join("");
  el("items").replaceChildren();
  for(const metric of ["bloom","visc"])el(metric+"-share").hidden=!order[metric];
  for (const lot of chosen) {
    const tr = document.createElement("tr");
    addCell(tr, "td", lot.id);
    addCell(tr, "td", fmt(lot.kg) + " kg");
    addCell(tr, "td", fmt((100 * lot.kg) / plan.total) + "%");
    tr.firstChild.style.borderLeft="5px solid "+batchColor(lot,chosen);
    for(const metric of ["bloom","visc"]){
      if(!order[metric])continue;
      const sum=chosen.reduce((total,item)=>total+item.kg*item[metric],0);
      addCell(tr,"td",order[metric]&&sum?fmt(100*lot.kg*lot[metric]/sum,1)+"%":"—");
    }
    el("items").append(tr);
  }
  el("total").textContent = fmt(plan.total) + " kg";
  chart(order, plan, chosen);
  if(new Set(chosen.map(lot=>lot.source)).size>1){
    el("production").hidden=true;
    el("formPreview").srcdoc="";
    el("status").textContent+=" · 跨工艺小样试混，需实测";
  } else updateForm();
}
function updateForm(){
  const {order,plan,chosen}=current;
  const values={B4:"食品添加剂 明胶",B5:"客户自定",D6:order.kg+" kg",B17:plan.total,D17:order.bloom?plan.bloom:"",E17:order.visc?plan.visc:""};
  chosen.forEach((lot,i)=>{const row=10+i;values["A"+row]=lot.id;values["B"+row]=lot.kg;values["D"+row]=order.bloom?lot.bloom:"";values["E"+row]=order.visc?lot.visc:"";});
  const label="方案 "+(Number(el("choice").value)+1)+" · "+order.kg+" kg";
  const table=DATA.form.match(/<table>[\s\S]*?<\/table>/)[0];
  const config={key:JSON.stringify([order,plan.weights]),label,values,changes:{},table,originalOrders:DATA.originalOrders,xlsx:DATA.book};
  const script=DATA.zip+"\n"+DATA.editor+"\nstartPaper("+JSON.stringify(config).replaceAll("<","\\u003c")+");";
  el("formPreview").srcdoc=DATA.form.replace("{{PLAN}}",label).replace("<body>","<body>"+DATA.tools).replace("</body>",()=>"<script>"+script+"</scr"+"ipt></body>");
  el("production").hidden=false;
}
function warn(message) {
  current = null;
  el("production").hidden=true;el("formPreview").srcdoc="";
  el("recipe-title").textContent = "推荐配方单";
  el("status").textContent = "当前条件暂无配方";
  el("empty").hidden = false;
  el("empty").textContent = message;
  el("result").hidden = true;
  el("graph-panel").hidden = true;
  for (const id of ["choice", "items", "scores", "graph", "total"]) el(id).replaceChildren();
  el("download").disabled = true;
}
function recalc() {
  try {
    const order = readOrder(),
      answer = trial(order, DATA.lots, DATA.step);
    if (!answer.plans.length) {
      const max = Math.max(...answer.available);
      if (max > 0 && max < order.minKg)
        return warn(
          "该库存每批最多 " +
            fmt(max) +
            " kg，低于每批最低投料 " +
            fmt(order.minKg) +
            " kg。请更换库存或调整投料条件。",
        );
      if (answer.capacity < order.kg)
        return warn(
          "符合投料条件的库存共 " +
            fmt(answer.capacity) +
            " kg，距订单重量还差 " +
            fmt(order.kg - answer.capacity) +
            " kg。",
        );
      return warn("按 100 kg 投料检查完当前库存，未找到同时满足所选指标和投料条件的组合。");
    }
    answer.plans=answer.plans.slice(0,4);
    current = { order, plans: answer.plans };
    el("choice").replaceChildren();
    answer.plans.forEach((plan, i) =>
      el("choice").add(
        new Option(
          (i ? "方案 " + (i + 1) : "推荐配方") + " / 共 " + answer.plans.length + " 套",
          String(i),
        ),
      ),
    );
    el("alternatives").hidden = answer.plans.length < 2;
    display();
  } catch (error) {
    warn(error.message);
  }
}
el("choice").addEventListener("change", display);
el("download").addEventListener("click", () => {
  if (!current) return;
  const { order, plan, chosen } = current,
    rows = [
      ["明胶配方单", "库存 " + order.stock],
      ["订单重量 (kg)", order.kg],
      ["半成品批号", "皮种", "投料量 (kg)", "占比 (%)"],
      ...chosen.map((l) => [l.id, l.source, l.kg, Number(((100 * l.kg) / plan.total).toFixed(3))]),
      ["合计", "", plan.total, 100],
      [],
      ["指标", "下限", "目标", "上限", "配方预测", "单位"],
    ];
  for (const [k, axis] of Object.entries(axes))
    if (order[k]) rows.push([axis.name, ...order[k], Number(plan[k].toFixed(6)), axis.unit]);
  rows.push(["原料成本 (元)", plan.cost]);
  const csv = rows
    .map((row) => row.map((v) => '"' + String(typeof v==="string" && /^[=+@\-\t\r]/.test(v) ? "'"+v : v ?? "").replaceAll('"', '""') + '"').join(","))
    .join("\r\n");
  const url = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" })),
    link = document.createElement("a");
  link.href = url;
  link.download =
    "配方单_库存" +
    order.stock +
    "_" +
    order.kg +
    "kg_方案" +
    (Number(el("choice").value) + 1) +
    ".csv";
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 3000);
});
for (const field of document.querySelectorAll(".order input,.order select"))
  field.addEventListener("input", recalc);
recalc();
