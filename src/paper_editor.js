/* Editable worksheet shared by the offline page and the desktop viewer. */
function startPaper(config) {
  const $ = id => document.getElementById(id);
  const original = document.querySelector("table").cloneNode(true);
  const NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
  const prefix = "gelatin.sheet.v1.";
  let base = config, changes = {...config.changes}, initial = {...changes};
  const say = text => $("paper-status").textContent = text;
  const text = node => node.innerText.replace(/\r\n/g,"\n");
  function render() {
    const table = document.querySelector("table");
    const clean = base === config ? original.cloneNode(true) : new DOMParser().parseFromString(base.table,"text/html").querySelector("table").cloneNode(true);
    table.replaceWith(clean);
    for (const cell of clean.querySelectorAll("td[data-cell]")) {
      const key=cell.dataset.cell;
      cell.contentEditable="plaintext-only";
      cell.tabIndex=0;
      const val = Object.hasOwn(changes,key) ? changes[key] : base.values?.[key];

      const originalText = (base.values?.[key] ?? cell.dataset.original ?? cell.textContent).toString();
      if(val!==undefined)cell.textContent=String(val);
      cell.addEventListener("input",()=>{
        const value=text(cell);
        if(value===originalText) delete changes[key]; else changes[key]=value;
        say("已修改 · 可保存版本或直接导出");
      });
    }
  }
  function list() {
    const select=$("paper-history"); select.replaceChildren(new Option("选择已保存的生产单",""));
    if(config.desktop)return;
    try{
      const keys=Object.keys(localStorage).filter(k=>k.startsWith(prefix+"rev.")).sort().reverse();
      for(const k of keys){const rev=JSON.parse(localStorage.getItem(k));select.add(new Option(rev.label,k));}
    }catch{say("浏览器历史不可用，可直接导出文件。");}
  }
  function changed(){return JSON.stringify(initial)!==JSON.stringify(changes);}
  $("paper-history").onchange=e=>{
    if(!e.target.value)return;
    if(changed()&&!confirm("放弃当前未保存的修改并查看历史单？")){e.target.value="";return;}
    try{
      const rev=JSON.parse(localStorage.getItem(e.target.value));
      base=JSON.parse(localStorage.getItem(prefix+"base."+rev.base));changes={...rev.changes};initial={...changes};
      render();say("已打开 "+rev.label);
    }catch{say("读取该历史单失败。");}
  };
  $("paper-current").onclick=()=>{if(changed()&&!confirm("返回当前方案并放弃未保存的修改？"))return;base=config;changes={...config.changes};initial={...changes};render();$("paper-history").value="";say("当前方案");};
  $("paper-reset").onclick=()=>{if(!confirm("恢复这套配方最初生成的生产单？已保存的历史版本会保留。"))return;changes={};render();say("已恢复原始单，可另存新版本。");};
  $("paper-save").onclick=()=>{
    if(config.desktop){
      parent.postMessage({type:"gelatin-paper-save",nonce:config.nonce,changes:{...changes},event:crypto.randomUUID()},"*");
      say("正在保存至本机历史…");return;
    }
    try{
      const id=Date.now()+"."+Math.random().toString(36).slice(2);
      const label=new Date().toLocaleString()+" · "+(changes.D5||base.values?.D5||base.label);
      localStorage.setItem(prefix+"base."+base.key,JSON.stringify(base));
      localStorage.setItem(prefix+"rev."+id,JSON.stringify({base:base.key,label,changes}));
      initial={...changes};list();say("已保存 "+label);
    }catch{say("浏览器未能保存，请直接导出 Excel。");}
  };
  $("paper-export").onclick=async()=>{
    try{
      const archive=await JSZip.loadAsync(base.xlsx,{base64:true});
      const path="xl/worksheets/sheet1.xml", xml=new DOMParser().parseFromString(await archive.file(path).async("string"),"application/xml");
      const rows=Array.from(xml.getElementsByTagNameNS(NS,"row"));
      for(const [key,value] of Object.entries({...base.values,...changes})){
        const row=rows.find(r=>Number(r.getAttribute("r"))===Number(key.slice(1)));
        if(!row)continue;
        let cell=Array.from(row.children).find(c=>c.getAttribute("r")===key);
        if(!cell){cell=xml.createElementNS(NS,"c");cell.setAttribute("r",key);
          const next=Array.from(row.children).find(c=>(c.getAttribute("r")||"")[0]>key[0]);
          row.insertBefore(cell,next||null);}
        const numeric=((cell.getAttribute("t")==="n"||(!cell.hasAttribute("t")&&cell.querySelector("v")))||typeof base.values?.[key]==="number") && /^-?(?:\d+\.?\d*|\.\d+)$/.test(String(value));
        cell.replaceChildren();cell.setAttribute("t",numeric?"n":"inlineStr");
        const node=xml.createElementNS(NS,numeric?"v":"is");cell.append(node);
        const target=numeric?node:node.appendChild(xml.createElementNS(NS,"t"));
        if(!numeric)target.setAttributeNS("http://www.w3.org/XML/1998/namespace","xml:space","preserve");
        target.textContent=String(value);
      }
      archive.file(path,new XMLSerializer().serializeToString(xml));
      const url=URL.createObjectURL(await archive.generateAsync({type:"blob",mimeType:"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}));
      const link=document.createElement("a");link.href=url;link.download="生产单_"+String(changes.D5||base.values?.D5||base.label).replace(/[\\/:*?"<>|]/g,"_")+".xlsx";link.click();
      setTimeout(()=>URL.revokeObjectURL(url),3000);say("已导出当前编辑内容。");
    }catch{say("导出失败，请重试。");}
  };
  $("paper-print").onclick=()=>window.print();
  if(config.desktop){$("paper-history").hidden=true;$("paper-current").hidden=true;}
  const reference=$("reference-order");
  const orders=config.originalOrders||{};
  for(const [id,order] of Object.entries(orders))reference.add(new Option(order.label,id));
  function showReference(){
    const order=orders[reference.value];if(!order)return;
    const box=$("reference-content");box.replaceChildren();
    const header=document.createElement("p");
    header.textContent=order.values.F5+" · 实投 "+order.values.B17+" kg · "+(order.values.B21||"");
    const list=document.createElement("ul");
    for(const [lot,kg] of order.lots){const li=document.createElement("li");li.textContent=lot+"　"+kg+" kg";list.append(li);}
    box.append(header,list);
  }
  reference.onchange=showReference;showReference();
  list();render();
}
