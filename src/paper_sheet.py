"""Direct worksheet editing and local revision history for the desktop demo."""
import base64
import hashlib
import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

import streamlit as st
from .print_forms import production_html

ASSETS = Path(__file__).parent
COMPONENT = st.components.v2.component("gelatin_production_sheet",
    html='<iframe title="可编辑生产单" style="display:block;width:100%;height:690px;border:0"></iframe>',
    js="""export default function({parentElement,data,setTriggerValue}){
      const frame=parentElement.querySelector('iframe');
      if(frame.dataset.key!==data.key){frame.dataset.key=data.key;frame.srcdoc=data.html;}
      function receive(e){if(e.source===frame.contentWindow && e.data?.type==='gelatin-paper-save' && e.data.nonce===data.key)setTriggerValue('saved',e.data);}
      window.addEventListener('message',receive);
      return ()=>window.removeEventListener('message',receive);
    }""")

def render_sheet(book, snapshot, solution, label):
    folder = Path(os.getenv("GELATIN_HISTORY_DIR") or Path(os.getenv("LOCALAPPDATA") or Path.home()) / "FactoryBlendDemo")
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "production-history.sqlite3")) as db:
        db.execute("CREATE TABLE IF NOT EXISTS sheets (id TEXT PRIMARY KEY, label TEXT, book BLOB, snapshot TEXT, solution TEXT, changes TEXT)")
        history = dict(db.execute("SELECT id,label FROM sheets ORDER BY rowid DESC"))
        choice = st.selectbox("查看生产单", ["", *history], format_func=lambda k: history.get(k,"当前方案"), key="paper_revision")
        changes = {}
        if choice:
            book,snapshot,solution,raw = db.execute("SELECT book,snapshot,solution,changes FROM sheets WHERE id=?", (choice,)).fetchone()
            changes = json.loads(raw)
        key = hashlib.sha256((snapshot+solution+str(choice)).encode()).hexdigest()
        html = production_html(book,snapshot,solution).decode()
        config = dict(key=key, nonce=key, label=solution, changes=changes, values={}, desktop=True,
                      originalOrders=json.loads((ASSETS/"original_orders.json").read_text("utf8")),
                      xlsx=base64.b64encode(book).decode())
        code = (ASSETS/"paper_zip.js").read_text("utf8")+"\n"+(ASSETS/"paper_editor.js").read_text("utf8")+"\nstartPaper("+json.dumps(config).replace("<","\\u003c")+");"
        html = html.replace("<body>","<body>"+(ASSETS/"paper_tools.html").read_text("utf8")).replace("</body>","<script>"+code+"</script></body>")
        saved = COMPONENT(data=dict(key=key,html=html),key="production_sheet",on_saved_change=lambda:None).saved
        if saved and saved.get("nonce")==key and saved["event"] not in history:
            edited = saved.get("changes")
            import re
            allowed = set(re.findall(r'data-cell="([A-Z]+[0-9]+)"',html))
            if not isinstance(edited,dict) or any(k not in allowed or not isinstance(v,str) or len(v)>32767 for k,v in edited.items()):
                st.error("无法保存，请检查单元格内容。")
                return
            title = datetime.now().strftime("%Y-%m-%d %H:%M:%S")+" · "+(edited.get("D5") or solution)+" · "+(label if not choice else "历史单修订")
            with db:
                db.execute("INSERT OR IGNORE INTO sheets VALUES (?,?,?,?,?,?)",(saved["event"],title,book,snapshot,solution,json.dumps(edited)))
            st.session_state["paper_last_save"]=title
            st.rerun()
        if st.session_state.get("paper_last_save"):
            st.caption("最近保存　"+st.session_state["paper_last_save"])
