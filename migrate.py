"""Engångsflytt: lägger in export.json ({"bets":{id:data}, "tips":{...}, "config":{...}}) i Supabase.
Nycklar läses från ../supabase_url.txt och ../supabase_service_key.txt (ligger utanför repot)."""
import json, os, sys
HERE = os.path.dirname(os.path.abspath(__file__))
up = os.path.dirname(HERE)
os.environ["SUPABASE_URL"] = open(os.path.join(up, "supabase_url.txt"), encoding="utf-8").read().strip()
os.environ["SUPABASE_SERVICE_KEY"] = open(os.path.join(up, "supabase_service_key.txt"), encoding="utf-8").read().strip()
import importlib, cloud
cloud.SB_URL, cloud.SB_KEY = os.environ["SUPABASE_URL"].rstrip("/"), os.environ["SUPABASE_SERVICE_KEY"]
data = json.load(open(sys.argv[1] if len(sys.argv) > 1 else os.path.join(up, "export.json"), encoding="utf-8"))
rows = [{"collection": c, "id": i, "data": d} for c, docs in data.items() for i, d in docs.items()]
for k in range(0, len(rows), 200):
    cloud._req("POST", "docs", rows[k:k + 200], params={"on_conflict": "collection,id"},
               prefer="resolution=merge-duplicates,return=minimal")
for c in data:
    print(c, len(cloud.db_list(c)), "dokument i Supabase")
