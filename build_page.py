"""Bygger docs/index.html av appens sida (spelkoll.html) med Supabase i stället för Claude-databasen.
Kör: python build_page.py <spelkoll.html> <supabase-url> <anon-nyckel>"""
import json, re, sys
src, url, anon = sys.argv[1], sys.argv[2], sys.argv[3]
s = open(src, encoding="utf-8").read()
s = s.replace('<meta name="claude:viewport-fit-sides" content="cover">\n', "")
head, body = s.split("<header>", 1)
body = "<header>" + body

NEW_CONNECT = r'''async function connect(){
  const CFG = window.SPELKOLL_CFG || {};
  let sb;
  try {
    const { createClient } = await import("https://cdn.jsdelivr.net/npm/@supabase/supabase-js@2/+esm");
    sb = createClient(CFG.url, CFG.anonKey, {auth:{persistSession:true, autoRefreshToken:true, detectSessionInUrl:true, flowType:"implicit"}});
  } catch(e){ $("#sync").textContent="Kunde inte ladda databasen: kalkylatorerna fungerar ändå"; console.warn(e); renderAll(); return; }
  const { data:{ session } } = await sb.auth.getSession();
  if (/access_token|error_description|error=/.test(location.hash)) { history.replaceState(null, "", location.pathname + "#tips"); route(); }
  if (!session){ showLogin(sb); renderAll(); return; }
  const db = makeDb(sb);
  S.db = db;
  const timer=setTimeout(()=>{ if(!S.live) $("#sync").textContent="Loggen svarar inte än, visar det som finns"; },10000);
  const onErr=e=>{ clearTimeout(timer); $("#sync").textContent="Anslutningen bröts. Ladda om sidan senare."; console.warn(e); };
  const mark=m=>{ if(!m.fromCache){ S.live=true; clearTimeout(timer); $("#sync").textContent="Gemensam logg · synkad"; } };
  db.collection("bets").onSnapshot(s=>{ S.bets=s.docs.map(d=>({id:d.id,...d.data()})); mark(s.metadata); renderKpis(); renderLog(); renderStats(); }, onErr);
  db.collection("tips").onSnapshot(s=>{ S.tips=s.docs.map(d=>({id:d.id,...d.data()})); mark(s.metadata); renderTips(); renderCalcResult(); }, onErr);
  db.doc("config/rules").onSnapshot(d=>{ if(d.exists) S.settings={...DEFAULTS,...d.data()}; renderAll(); }, onErr);
  db.doc("config/job").onSnapshot(d=>{ S.job=d.exists? d.data():null; renderTips(); }, onErr);
  const out = el("button",{class:"ghost logout",onclick:async()=>{ await sb.auth.signOut(); location.reload(); }},"Logga ut");
  $("footer") ? $("footer").append(" · ", out) : document.body.append(out);
}

function showLogin(sb){
  $("#sync").textContent="Inte inloggad";
  const email = el("input",{type:"email",autocomplete:"email",placeholder:"din@epost.se","aria-label":"E-post"});
  const msg = el("p",{class:"login-msg"});
  const btn = el("button",{class:"login-btn",onclick:async()=>{
    const e = email.value.trim(); if(!e){ email.focus(); return; }
    btn.disabled = true; msg.textContent = "Skickar…";
    const { error } = await sb.auth.signInWithOtp({ email:e, options:{ shouldCreateUser:false, emailRedirectTo: location.origin + location.pathname } });
    btn.disabled = false;
    msg.textContent = error ? "Det gick inte: " + (error.message||"okänt fel") + ". Bara inbjudna adresser kan logga in." : "Kolla mejlen och tryck på länken. Du förblir inloggad på den här enheten.";
  }},"Skicka inloggningslänk");
  email.addEventListener("keydown", ev=>{ if(ev.key==="Enter") btn.click(); });
  const box = el("section",{class:"login",id:"login"},
    el("h2",{text:"Logga in för att se tips och logg"}),
    el("p",{text:"Skriv din e-post så kommer en inloggningslänk. Kalkylatorn och trav-kollen fungerar utan inloggning."}),
    el("div",{class:"login-row"}, email, btn), msg);
  $("main").prepend(box);
}

function makeDb(sb){
  const subs = [];
  const chk = r => { if (r.error) throw r.error; return r.data; };
  async function refresh(c){
    const mine = subs.filter(s=>s.coll===c); if(!mine.length) return;
    let rows;
    try { rows = chk(await sb.from("docs").select("id,data").eq("collection",c).limit(5000)); }
    catch(e){ mine.forEach(s=>s.err&&s.err(e)); return; }
    for (const s of mine){
      if (s.id==null) s.cb({docs: rows.map(r=>({id:r.id, data:()=>r.data})), metadata:{fromCache:false}});
      else { const r = rows.find(x=>x.id===s.id); s.cb({exists:!!r, data:()=>r?r.data:undefined, metadata:{fromCache:false}}); }
    }
  }
  const pending = new Set(); let t = null;
  const queue = c => { pending.add(c); clearTimeout(t); t = setTimeout(()=>{ const cs=[...pending]; pending.clear(); cs.forEach(refresh); }, 200); };
  const refreshAll = () => [...new Set(subs.map(s=>s.coll))].forEach(queue);
  sb.channel("docs").on("postgres_changes",{event:"*",schema:"public",table:"docs"}, p=>{
    const c = (p.new && p.new.collection) || (p.old && p.old.collection); if (c) queue(c); else refreshAll();
  }).subscribe();
  document.addEventListener("visibilitychange", ()=>{ if(!document.hidden) refreshAll(); });
  setInterval(()=>{ if(!document.hidden) refreshAll(); }, 120000);
  const sub = (coll,id,cb,err) => { subs.push({coll,id,cb,err}); queue(coll); };
  return {
    collection: c => ({ onSnapshot:(cb,err)=>sub(c,null,cb,err) }),
    doc: path => { const [c,i] = path.split("/"); return {
      onSnapshot:(cb,err)=>sub(c,i,cb,err),
      set: async d => { chk(await sb.from("docs").upsert({collection:c,id:i,data:d},{onConflict:"collection,id"})); queue(c); },
      update: async p => { chk(await sb.rpc("merge_doc",{c, i, patch:p})); queue(c); },
      delete: async () => { chk(await sb.from("docs").delete().eq("collection",c).eq("id",i)); queue(c); },
    }; }
  };
}
'''
start = body.index("async function connect(){")
end = body.index("route(); renderCalcTables();", start)
body = body[:start] + NEW_CONNECT + "\n" + body[end:]

CSS = """
.login{border:1px solid var(--line);background:var(--surface);border-radius:10px;padding:16px 18px;margin-bottom:18px}
.login h2{margin:0 0 4px;font-size:1.1rem}
.login p{margin:0 0 10px;color:var(--muted);font-size:.9rem}
.login-row{display:flex;gap:8px;flex-wrap:wrap}
.login-row input{flex:1 1 220px;font:inherit;padding:8px 10px;border:1px solid var(--line);border-radius:6px}
.login-btn{background:var(--accent);color:var(--accent-fg);border-color:var(--accent)}
.login-msg{margin-top:10px!important;color:var(--fg)!important}
.logout{font-size:.78rem;padding:2px 8px}
</style>"""
head = head.replace("</style>", CSS, 1)
cfg = json.dumps({"url": url, "anonKey": anon}).replace("<", "\\u003c")
page = ('<!doctype html>\n<html lang="sv">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">\n'
        '<meta name="theme-color" content="#0f6b52">\n'
        f'<script>window.SPELKOLL_CFG={cfg};</script>\n'
        + head.strip() + "\n</head>\n<body>\n" + body.strip() + "\n</body>\n</html>\n")
open(sys.argv[4] if len(sys.argv) > 4 else "docs/index.html", "w", encoding="utf-8").write(page)
print("ok", len(page))
