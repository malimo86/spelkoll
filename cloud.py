"""Spelkoll i molnet: körs av GitHub Actions, ingen dator eller Claude behövs.

  python cloud.py tips      -> odds, nya tips, notis, resultat, CLV (kl 10 och 17)
  python cloud.py closing   -> stängningsodds för matcher som startar snart (var 15:e minut)

Miljövariabler (GitHub-hemligheter): ODDS_API_KEY, SUPABASE_URL, SUPABASE_SERVICE_KEY, NTFY_TOPIC, APP_URL.
Data ligger i Supabase-tabellen docs (collection, id, data) med samlingarna bets, tips och config.
Bara standardbiblioteket används.
"""
import json, os, sys, tempfile, urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone

import spelkoll_odds as core

SB_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SB_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")


# ---------- Supabase (PostgREST) ----------
def _req(method, path, body=None, params=None, prefer=None):
    url = f"{SB_URL}/rest/v1/{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    h = {"apikey": SB_KEY, "Content-Type": "application/json"}
    if SB_KEY.startswith("eyJ"):  # äldre service_role-nyckel (JWT); nya sb_secret_-nycklar räcker i apikey
        h["Authorization"] = f"Bearer {SB_KEY}"
    if prefer:
        h["Prefer"] = prefer
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=30) as r:
        txt = r.read().decode("utf-8")
        return json.loads(txt) if txt else None


def db_list(coll):
    rows = _req("GET", "docs", params={"collection": f"eq.{coll}", "select": "id,data", "limit": "5000"})
    return {r["id"]: r["data"] for r in rows}


def db_get(coll, id_):
    rows = _req("GET", "docs", params={"collection": f"eq.{coll}", "id": f"eq.{id_}", "select": "data"})
    return rows[0]["data"] if rows else None


def db_set(coll, id_, data):
    _req("POST", "docs", [{"collection": coll, "id": id_, "data": data}],
         params={"on_conflict": "collection,id"}, prefer="resolution=merge-duplicates,return=minimal")


def db_merge(coll, id_, patch):
    _req("POST", "rpc/merge_doc", {"c": coll, "i": id_, "patch": patch})


def db_delete(coll, id_):
    _req("DELETE", "docs", params={"collection": f"eq.{coll}", "id": f"eq.{id_}"}, prefer="return=minimal")


# ---------- hjälp ----------
def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


def workdir():
    """core läser och skriver sina filer i core.HERE: peka om till en tom tillfällig mapp."""
    d = tempfile.mkdtemp(prefix="spelkoll-")
    core.HERE = d
    core.APP_URL = os.environ.get("APP_URL", core.APP_URL)
    if os.environ.get("NTFY_TOPIC"):
        with open(os.path.join(d, "ntfy_topic.txt"), "w", encoding="utf-8") as f:
            f.write(os.environ["NTFY_TOPIC"].strip())
    return d


def wjson(d, name, obj):
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def rjson(d, name, default):
    try:
        with open(os.path.join(d, name), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return default


def budget_left(bets, rules, now):
    budget = float(rules.get("budgetKr", 1000))
    unit = float(rules.get("unitKr", 50))
    pl, open_stake = 0.0, 0.0
    for b in bets.values():
        st = float(b.get("stake") or 1)
        s = b.get("status")
        if s == "open":
            open_stake += st
        elif s in ("won", "lost", "void"):
            t = parse(b.get("settledAt") or b.get("created"))
            if t and t.year == now.year and t.month == now.month:
                pl += st * (float(b["odds"]) - 1) if s == "won" else (-st if s == "lost" else 0)
    return round(budget + pl * unit - open_stake * unit), unit


# ---------- API-krediter (gratisnivå 500/mån) ----------
# Tipsen går först. När krediterna börjar ta slut stryks det som är minst viktigt.
WARN_AT = 50          # notis en gång per period under detta
CLOSING_MIN = 40      # stängningsodds hämtas inte under detta
SCORES_MIN = 15       # resultat hämtas inte under detta
SCORES_PM_MIN = 150   # eftermiddagens resultathämtning bara om det finns gott om krediter
TIPS_COST = 7         # ungefär vad en tipskörning kostar (1 per liga)
TIPS_MIN = TIPS_COST + 2


def credits_note(left):
    """Sparar senast kända antal i config/credits och skickar varning en gång per period."""
    st = db_get("config", "credits") or {}
    if left is None:
        return st
    t = iso(now_utc())
    if st.get("left") is not None and left > st["left"] + 50:   # ny månad: krediterna har fyllts på
        st.update(resetAt=t, warned=False, out=False)
    st.update(left=left, at=t)
    try:
        if left < TIPS_MIN and not st.get("out"):
            core.ntfy_send("Spelkoll: API-krediterna är slut",
                           f"{left} krediter kvar. Inga nya tips förrän krediterna fylls på nästa period.", "no_entry")
            st["out"] = st["warned"] = True
        elif left < WARN_AT and not st.get("warned"):
            core.ntfy_send("Spelkoll: API-krediterna tar snart slut",
                           f"{left} krediter kvar. Tipsen prioriteras: stängningsodds pausas under {CLOSING_MIN} "
                           f"och resultat under {SCORES_MIN} (de kan fyllas i för hand).", "warning")
            st["warned"] = True
    except Exception as e:
        print(f"Varning: ntfy: {e}", file=sys.stderr)
    db_set("config", "credits", st)
    return st


# ---------- kl 10 och 17 ----------
def job_tips():
    now = now_utc()
    d = workdir()
    left_now = core.credits_check(core.api_key())
    cr = credits_note(left_now)
    if left_now is not None and left_now < TIPS_MIN:
        db_set("config", "job", {"lastRun": iso(now), "creditsLeft": left_now,
                                 "error": "API-krediterna är slut, inga tips förrän de fylls på"})
        print(f"för få krediter ({left_now}), hoppar över")
        return
    bets = db_list("bets")
    rules = db_get("config", "rules") or {}
    left, unit = budget_left(bets, rules, now)
    r = {k: rules[k] for k in ("minOdds", "minEdge", "raisedEdge", "crowd", "commission")
         if isinstance(rules.get(k), (int, float))}
    r.update({"unitKr": unit, "budgetLeftKr": left})
    wjson(d, "rules.json", r)

    settle, seen = [], set()
    for b in bets.values():
        ko = parse(b.get("kickoff"))
        if (b.get("status") == "open" and b.get("eventId") and b.get("sportKey") and ko
                and now - timedelta(days=3) <= ko <= now - timedelta(hours=2) and b["eventId"] not in seen):
            seen.add(b["eventId"])
            settle.append({"eventId": b["eventId"], "sportKey": b["sportKey"]})
    after = (left_now - TIPS_COST) if left_now is not None else None
    if after is not None and (after < SCORES_MIN or (now.hour >= 12 and after < SCORES_PM_MIN)):
        if settle:
            print(f"resultat hämtas inte nu ({after} krediter efter tipsen)")
        settle = []
    wjson(d, "settle.json", settle)
    wjson(d, "notified.json", (db_get("config", "notified") or {}).get("ids", []))

    try:
        core.run()
    except SystemExit:
        raise
    except Exception as e:
        db_set("config", "job", {"lastRun": iso(now), "error": str(e)[:300]})
        raise
    out = rjson(d, "spelkoll_out.json", None)
    if out is None:
        db_set("config", "job", {"lastRun": iso(now), "error": "ingen utdata"})
        sys.exit("ingen utdata")
    db_set("config", "notified", {"ids": rjson(d, "notified.json", [])[-500:]})

    # Tips
    tips = db_list("tips")
    in_file = set()
    created = updated = deleted = 0
    for t in out["tips"]:
        in_file.add(t["id"])
        cur = tips.get(t["id"])
        if cur is None:
            db_set("tips", t["id"], {**t, "status": "new", "created": iso(now)})
            created += 1
        elif cur.get("status") == "new":
            db_merge("tips", t["id"], {k: t.get(k) for k in
                                       ("odds", "prob", "edge", "minPlayOdds", "sources", "kickoff", "fetchedAt")})
            updated += 1
    for tid, t in tips.items():
        ko = parse(t.get("kickoff"))
        if not ko:
            continue
        if ko < now - timedelta(hours=24) or (t.get("status") == "new" and tid not in in_file and ko < now):
            db_delete("tips", tid)
            deleted += 1

    # CLV i reserv: senaste odds nära start, om stängningsjobbet missat
    latest = {(x["eventId"], x["selection"], x["book"]): x for x in out.get("latestOdds", [])}
    # Stängningsjobbet tar priset närmare start. Bara när det är pausat (få krediter) godtas ett tidigare pris.
    paused = core.CREDITS_LEFT is not None and core.CREDITS_LEFT < CLOSING_MIN
    window = out.get("closeWindowMin", 90) if paused else 20
    clv = 0
    for bid, b in bets.items():
        if (b.get("closingOdds") and b.get("closingProb")) or not b.get("eventId"):
            continue
        x = latest.get((b["eventId"], b.get("selection"), b.get("book")))
        if x and x["minutesToStart"] <= window:
            patch = {}
            if not b.get("closingOdds"):
                patch["closingOdds"] = x["odds"]
            if not b.get("closingProb") and x.get("prob"):
                patch["closingProb"] = x["prob"]
            if patch:
                db_merge("bets", bid, patch)
                clv += 1

    # Resultat
    scores = out.get("scores") or {}
    settled = 0
    for bid, b in bets.items():
        s = scores.get(b.get("eventId") or "")
        if b.get("status") != "open" or not s:
            continue
        if b.get("selection") in ("1", "X", "2"):
            db_merge("bets", bid, {"score": s["score"], "status": "won" if b["selection"] == s["result"] else "lost",
                                   "settledAt": iso(now), "autoSettled": True})
            settled += 1
        else:
            db_merge("bets", bid, {"score": s["score"]})

    left_end = core.CREDITS_LEFT if core.CREDITS_LEFT is not None else out.get("creditsLeft")
    credits_note(left_end)
    db_set("config", "job", {"lastRun": out["lastRun"], "creditsLeft": left_end,
                             "qualifying": out.get("qualifying"), "threshold": out.get("threshold"),
                             "compared": len(out.get("latestOdds", []))})
    print(f"nya tips {created}, uppdaterade {updated}, raderade {deleted}, stängningsodds {clv}, "
          f"avgjorda {settled}, budget kvar {left} kr, krediter kvar {left_end}")


# ---------- var 15:e minut ----------
def job_closing():
    now = now_utc()
    d = workdir()
    core.CLOSING_AHEAD_MIN = int(os.environ.get("CLOSING_AHEAD_MIN", "40"))  # GitHubs schema kan vara sent
    bets = db_list("bets")
    watch, seen = [], set()
    # Bara spelade matcher: stängningsodds sparas bara på spel, så ospelade tips vore bortkastade krediter.
    cands = [b for b in bets.values() if b.get("status") == "open" and not b.get("closingOdds")]
    for x in cands:
        ko = parse(x.get("kickoff"))
        if x.get("eventId") and x.get("sportKey") and ko and ko > now and x["eventId"] not in seen:
            seen.add(x["eventId"])
            watch.append({"eventId": x["eventId"], "sportKey": x["sportKey"], "kickoff": x["kickoff"]})
    soon = [w for w in watch if 0 < (parse(w["kickoff"]) - now).total_seconds() / 60 <= core.CLOSING_AHEAD_MIN]
    done = (db_get("config", "closing") or {}).get("events", {})
    if not any(w["eventId"] not in done for w in soon):
        print(f"inget att hämta ({len(watch)} bevakade)")
        return
    left_now = core.credits_check(core.api_key())
    if left_now is not None and left_now < CLOSING_MIN:
        credits_note(left_now)
        print(f"stängningsodds pausade: {left_now} krediter kvar")
        return
    wjson(d, "watch.json", watch)
    wjson(d, "closing.json", done)
    core.closing()
    done = rjson(d, "closing.json", done)
    db_set("config", "closing", {"events": done})
    if core.CREDITS_LEFT is not None:
        credits_note(core.CREDITS_LEFT)
        try:
            db_merge("config", "job", {"creditsLeft": core.CREDITS_LEFT})
        except Exception:
            pass
    n = 0
    for bid, b in bets.items():
        c = done.get(b.get("eventId") or "")
        if not c:
            continue
        patch = {}
        o = (c.get("odds") or {}).get(b.get("book"), {}).get(b.get("selection"))
        if o and not b.get("closingOdds"):
            patch["closingOdds"] = o
        fair = (c.get("fair") or {}).get(b.get("selection"))
        if fair and not b.get("closingProb"):
            patch["closingProb"] = fair
        if patch:
            db_merge("bets", bid, patch)
            n += 1
    print(f"stängningsodds satta på {n} spel")


if __name__ == "__main__":
    if not SB_URL or not SB_KEY:
        sys.exit("SUPABASE_URL och SUPABASE_SERVICE_KEY saknas")
    {"tips": job_tips, "closing": job_closing}[sys.argv[1] if len(sys.argv) > 1 else "tips"]()
