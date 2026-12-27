"""Spelkoll – hämtar odds från The Odds API och räknar fram värdespel.

Kör:  python spelkoll_odds.py            -> skriver spelkoll_out.json
      python spelkoll_odds.py --demo     -> räknar på inbyggda exempeldata (ingen API-nyckel)

API-nyckeln läses från miljövariabeln ODDS_API_KEY eller filen odds_api_key.txt bredvid skriptet.
Bara standardbiblioteket används.
"""
import json, math, os, sys, urllib.request, urllib.parse
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))

# ---- Inställningar -------------------------------------------------------
# Ligor (The Odds API:s sport-nycklar). Varje liga kostar 1 kredit per körning.
# Valda efter provhämtning 2026-11-30: ligor där svenska bolag oftare avviker från skarpa källor.
MAX_LEAGUES = 7          # 7 ligor x 2 körningar/dag ryms i gratisnivåns 500 krediter/mån
LEAGUES = {
    "soccer_denmark_superliga": ("Fotboll", "Superligaen"),
    "soccer_netherlands_eredivisie": ("Fotboll", "Eredivisie"),
    "soccer_efl_champ": ("Fotboll", "Championship"),
    "soccer_austria_bundesliga": ("Fotboll", "Österrike"),
    "soccer_spain_segunda_division": ("Fotboll", "Segunda División"),
    "soccer_turkey_super_league": ("Fotboll", "Süper Lig"),
    "soccer_switzerland_superleague": ("Fotboll", "Schweiz"),
}
# Tar över i tur och ordning när en liga ovan saknar matcher inom HOURS_AHEAD (uppehåll, landslagsfönster).
# Mellanstora ligor: de största (EPL, La Liga ...) är så effektiva att svenska bolag sällan avviker.
RESERVE = {
    "soccer_germany_bundesliga2": ("Fotboll", "2. Bundesliga"),
    "soccer_italy_serie_b": ("Fotboll", "Serie B"),
    "soccer_belgium_first_div": ("Fotboll", "Belgien"),
    "soccer_portugal_primeira_liga": ("Fotboll", "Portugal"),
    "soccer_spl": ("Fotboll", "Skottland"),
    "soccer_england_league1": ("Fotboll", "League One"),
    "soccer_england_league2": ("Fotboll", "League Two"),
    "soccer_germany_liga3": ("Fotboll", "3. Liga"),
    "soccer_france_ligue_two": ("Fotboll", "Ligue 2"),
    "soccer_poland_ekstraklasa": ("Fotboll", "Polen"),
    "soccer_greece_super_league": ("Fotboll", "Grekland"),
    "soccer_sweden_allsvenskan": ("Fotboll", "Allsvenskan"),
    "soccer_norway_eliteserien": ("Fotboll", "Eliteserien"),
}
SHARP = ["pinnacle", "betfair_ex_eu", "matchbook"]   # rättvist pris (spelar inte där)
# Där vi spelar. Smarkets är en spelbörs: oddset räknas efter kommission.
# Smarkets räknas inte i konsensus, så att ett bolag aldrig jämförs mot sig självt.
TARGET = {"svenskaspel_se": "Svenska Spel", "smarkets": "Smarkets"}
EXCHANGES = {"betfair_ex_eu", "smarkets", "matchbook"}
MIN_SHARP = 2            # minst så många skarpa källor (Pinnacle ensam räcker)
HOURS_AHEAD = 96         # matcher som startar inom så många timmar (kostar inget extra)
MAX_SHARP_MARGIN = 1.08  # skarp källa med högre marginal räknas inte
MAX_BOOK_MARGIN = 1.15   # spelbolag med högre marginal räknas inte
MAX_SOURCE_GAP = 0.08    # största tillåtna skillnad i sannolikhet mellan skarpa källor
MAX_EDGE = 0.20         # högre edge än så är nästan alltid fel data, inte värde
CLOSING_AHEAD_MIN = 20   # stängningsläget hämtar odds när en bevakad match startar inom så här många minuter
CLOSE_WINDOW_MIN = 90  # odds inom så här många minuter före start sparas som stängningsodds

CREDITS_LEFT = None      # senast kända antal API-krediter (sätts vid varje anrop)

RULES = {"minOdds": 1.80, "minEdge": 0.05, "raisedEdge": 0.065, "crowd": 10, "commission": 0.02}
# --------------------------------------------------------------------------


def fair_probs(odds):
    """Power-metoden: hitta k så att sum((1/odds)^k) = 1. Drar ner skrällarnas sannolikhet mer än
    favoriternas, vilket stämmer bättre med hur bolagen lägger marginalen (favorit–skräll-bias)."""
    inv = [1 / o for o in odds]
    if sum(inv) <= 1:
        s = sum(inv)
        return [x / s for x in inv]
    lo, hi = 1.0, 3.0
    for _ in range(60):
        k = (lo + hi) / 2
        if sum(x ** k for x in inv) > 1:
            lo = k
        else:
            hi = k
    p = [x ** hi for x in inv]
    s = sum(p)
    return [x / s for x in p]


def min_play_odds(prob, edge_req, min_odds, book_key, commission):
    """Lägsta odds hos bolaget (som det står på kupongen) för att tipset ska hålla regeln."""
    need = max(min_odds, (1 + edge_req) / prob)
    if book_key in EXCHANGES:
        need = 1 + (need - 1) / (1 - commission)
    return math.ceil(round(need * 100, 6)) / 100  # avrunda uppåt till två decimaler


def eff(odds, book, commission):
    return 1 + (odds - 1) * (1 - commission) if book in EXCHANGES else odds


def api_key():
    k = os.environ.get("ODDS_API_KEY")
    p = os.path.join(HERE, "odds_api_key.txt")
    if not k and os.path.exists(p):
        k = open(p, encoding="utf-8").read().strip()
    if not k:
        sys.exit("Ingen API-nyckel: sätt ODDS_API_KEY eller skapa odds_api_key.txt")
    return k


def load_rules():
    """Reglerna från appen (rules.json skrivs av den schemalagda Claude-körningen). Saknas filen gäller RULES."""
    r = dict(RULES)
    p = os.path.join(HERE, "rules.json")
    try:
        with open(p, encoding="utf-8") as f:
            for k, v in json.load(f).items():
                if k in r and isinstance(v, (int, float)):
                    r[k] = float(v)
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"Varning: kunde inte läsa rules.json ({e}), standardregler används", file=sys.stderr)
    return r


def fetch(sport_key, key, event_ids=None):
    params = {
        "apiKey": key, "markets": "h2h", "oddsFormat": "decimal", "dateFormat": "iso",
        "bookmakers": ",".join(SHARP + list(TARGET)),  # 10 st = 1 kredit
    }
    if event_ids:
        params["eventIds"] = ",".join(event_ids)
    q = urllib.parse.urlencode(params)
    url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/odds?{q}"
    with urllib.request.urlopen(url, timeout=30) as r:
        left = r.headers.get("x-requests-remaining")
        _note_left(left)
        return json.load(r), left


def _note_left(v):
    global CREDITS_LEFT
    try:
        CREDITS_LEFT = int(float(v))
    except (TypeError, ValueError):
        pass


def credits_check(key):
    """Antal krediter kvar, utan kostnad (listan över ligor är gratis). None om det inte gick."""
    try:
        url = "https://api.the-odds-api.com/v4/sports?" + urllib.parse.urlencode({"apiKey": key})
        with urllib.request.urlopen(url, timeout=30) as r:
            _note_left(r.headers.get("x-requests-remaining"))
            r.read()
    except Exception as e:
        print(f"Varning: kunde inte läsa krediter ({e})", file=sys.stderr)
        return None
    return CREDITS_LEFT


def fetch_scores(key):
    """Slutresultat för öppna spel i settle.json ([{eventId, sportKey}], skrivs av den schemalagda körningen).
    Kostar 2 krediter per liga med öppna spel (daysFrom=3). Returnerar {eventId: {...}} för avgjorda matcher."""
    p = os.path.join(HERE, "settle.json")
    if not os.path.exists(p):
        return {}
    with open(p, encoding="utf-8") as f:
        want = json.load(f)
    by_sport = {}
    for w in want:
        if w.get("eventId") and w.get("sportKey"):
            by_sport.setdefault(w["sportKey"], set()).add(w["eventId"])
    res = {}
    for sk, ids in by_sport.items():
        q = urllib.parse.urlencode({"apiKey": key, "daysFrom": 3, "dateFormat": "iso", "eventIds": ",".join(sorted(ids))})
        try:
            with urllib.request.urlopen(f"https://api.the-odds-api.com/v4/sports/{sk}/scores?{q}", timeout=30) as r:
                _note_left(r.headers.get("x-requests-remaining"))
                games = json.load(r)
        except Exception as e:
            print(f"Varning: resultat {sk}: {e}", file=sys.stderr)
            continue
        for g in games:
            if not g.get("completed") or not g.get("scores"):
                continue
            sc = {s["name"]: s["score"] for s in g["scores"]}
            try:
                h, a = int(sc[g["home_team"]]), int(sc[g["away_team"]])
            except (KeyError, ValueError, TypeError):
                continue
            res[g["id"]] = {"home": g["home_team"], "away": g["away_team"], "homeScore": h, "awayScore": a,
                            "score": f"{h}–{a}", "result": "1" if h > a else "2" if a > h else "X"}
    return res


def upcoming(sport_key, key, now):
    """Antal matcher inom HOURS_AHEAD. Event-listan kostar inga krediter."""
    url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/events?" + urllib.parse.urlencode({"apiKey": key})
    with urllib.request.urlopen(url, timeout=30) as r:
        evs = json.load(r)
    end = now + timedelta(hours=HOURS_AHEAD)
    return sum(1 for e in evs if now < datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")) <= end)


def pick_leagues(key):
    """Upp till MAX_LEAGUES ligor som faktiskt har matcher inom HOURS_AHEAD: huvudlistan först, sedan RESERVE i tur
    och ordning. Ligor utan matcher hoppas över så att ingen kredit går åt i onödan. Allt detta är gratis."""
    now = datetime.now(timezone.utc)
    try:
        url = "https://api.the-odds-api.com/v4/sports?" + urllib.parse.urlencode({"apiKey": key})
        with urllib.request.urlopen(url, timeout=30) as r:
            active = {s["key"] for s in json.load(r) if s.get("active")}
    except Exception as e:
        print(f"Varning: kunde inte läsa aktiva ligor ({e}), kör huvudlistan", file=sys.stderr)
        return dict(LEAGUES)
    chosen, counts = {}, {}
    for k, v in list(LEAGUES.items()) + list(RESERVE.items()):
        if len(chosen) >= MAX_LEAGUES:
            break
        if k not in active:
            continue
        try:
            n = upcoming(k, key, now)
        except Exception as e:
            print(f"Varning: matcher {k}: {e}", file=sys.stderr)
            n = 1  # osäkert: ta med hellre än att missa
        counts[k] = n
        if n > 0:
            chosen[k] = v
    print("ligor: " + ", ".join(f"{v[1]} ({counts[k]})" for k, v in chosen.items()))
    return chosen


def consensus(ev):
    """Marginalfria sannolikheter från de skarpa källorna: (utfall, bolagens odds, källor, {utfall: sannolikhet}).
    None om källorna saknas eller säger emot varandra."""
    books = {}
    for bm in ev.get("bookmakers", []):
        m = next((m for m in bm.get("markets", []) if m["key"] == "h2h"), None)
        if not m:
            continue
        books[bm["key"]] = {o["name"]: float(o["price"]) for o in m["outcomes"]}
    # Ett bolags odds räknas bara om de bildar en hel marknad (1/odds summerar till minst 1).
    # Annars är det olika marknader, t.ex. 1X2 hos ett bolag och vinnare inkl. förlängning hos ett annat.
    # En för hög marginal betyder tunn marknad eller platshållarodds (t.ex. 1,04/1,04/1,01 på en börs).
    def margin(o): return sum(1 / x for x in o.values())
    books = {b: o for b, o in books.items()
             if 0.995 <= margin(o) <= (MAX_SHARP_MARGIN if b in SHARP else MAX_BOOK_MARGIN)}
    sharp = [b for b in SHARP if b in books]
    if len(sharp) < MIN_SHARP and sharp != ["pinnacle"]:
        return None
    names = list(books[sharp[0]].keys())
    sharp = [b for b in sharp if set(books[b].keys()) == set(names)]
    per = [fair_probs([books[b][n] for n in names]) for b in sharp]
    # Källorna måste vara överens; annars är någon av dem gammal eller fel.
    if len(per) > 1 and any(max(p[i] for p in per) - min(p[i] for p in per) > MAX_SOURCE_GAP for i in range(len(names))):
        print(f"Hoppar över {ev['home_team']} – {ev['away_team']}: källorna säger emot varandra", file=sys.stderr)
        return None
    cons = {n: sum(p[i] for p in per) / len(per) for i, n in enumerate(names)}
    return names, books, sharp, cons


def analyse(events, sport, league, sport_key, rules, now):
    tips, latest = [], []
    for ev in events:
        ko = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
        if ko < now or ko > now + timedelta(hours=HOURS_AHEAD):
            continue
        c = consensus(ev)
        if not c:
            continue
        names, books, sharp, cons = c
        event = f'{ev["home_team"]} – {ev["away_team"]}'
        for n in names:
            sel = "1" if n == ev["home_team"] else "2" if n == ev["away_team"] else "X" if n == "Draw" else n
            best = None
            for tb, tname in TARGET.items():
                if tb not in books or set(books[tb].keys()) != set(names):
                    continue  # annan marknadstyp än de skarpa källorna
                raw = books[tb].get(n)
                if not raw:
                    continue
                latest.append({"eventId": ev["id"], "selection": sel, "book": tname, "odds": raw,
                               "prob": round(cons[n], 4),
                               "minutesToStart": round((ko - now).total_seconds() / 60)})
                if best is None or raw > best[1]:
                    best = (tb, raw)
            if best:  # spela bara där oddset är högst
                tb, raw = best
                tname = TARGET[tb]
                e_odds = eff(raw, tb, rules["commission"])
                edge = cons[n] * e_odds - 1
                if edge > MAX_EDGE:
                    print(f"Hoppar över misstänkt edge {edge:.0%}: {ev['home_team']} – {ev['away_team']} {sel} ({tname})", file=sys.stderr)
                    continue
                if e_odds >= rules["minOdds"] and edge >= rules["minEdge"]:
                    tips.append({
                        "id": f'{ev["id"]}-{sel}'[:180],
                        "eventId": ev["id"], "sportKey": sport_key,
                        "event": event, "sport": sport, "league": league,
                        "kickoff": ko.isoformat().replace("+00:00", "Z"),
                        "selection": sel, "selectionName": n, "book": tname,
                        "odds": round(e_odds, 3), "prob": round(cons[n], 4), "edge": round(edge, 4),
                        "sources": [{"name": b, "odds": books[b][n]} for b in sharp],
                        "fetchedAt": now.isoformat().replace("+00:00", "Z"),
                    })
    return tips, latest


def closing():
    """Stängningsläge: körs ofta (var 15:e min) av Windows schemaläggare, utan Claude.
    Läser watch.json (matcher med tips eller öppna spel) och hämtar odds för de som startar inom
    CLOSING_AHEAD_MIN minuter. Kostar bara krediter när en bevakad match är nära start.
    Sparar i closing.json: {eventId: {fetchedAt, minutesToStart, odds: {bolag: {utfall: odds}},
    fair: {utfall: sannolikhet utan marginal}}}."""
    now = datetime.now(timezone.utc)
    wp, cp = os.path.join(HERE, "watch.json"), os.path.join(HERE, "closing.json")
    try:
        watch = json.load(open(wp, encoding="utf-8"))
    except FileNotFoundError:
        return
    try:
        done = json.load(open(cp, encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        done = {}
    due = {}
    for w in watch:
        ko = datetime.fromisoformat(w["kickoff"].replace("Z", "+00:00"))
        mins = (ko - now).total_seconds() / 60
        if 0 < mins <= CLOSING_AHEAD_MIN and w["eventId"] not in done and w.get("sportKey"):
            due.setdefault(w["sportKey"], []).append(w["eventId"])
    if not due:
        return
    key = api_key()
    for sk, ids in due.items():
        try:
            evs, left = fetch(sk, key, ids)
        except Exception as e:
            log(f"stängning {sk}: fel {e}")
            continue
        for ev in evs:
            ko = datetime.fromisoformat(ev["commence_time"].replace("Z", "+00:00"))
            sel = lambda n: "1" if n == ev["home_team"] else "2" if n == ev["away_team"] else "X" if n == "Draw" else n
            odds = {}
            for bm in ev.get("bookmakers", []):
                if bm["key"] not in TARGET:
                    continue
                m = next((m for m in bm.get("markets", []) if m["key"] == "h2h"), None)
                if not m:
                    continue
                odds[TARGET[bm["key"]]] = {sel(o["name"]): float(o["price"]) for o in m["outcomes"]}
            c = consensus(ev)  # rättvist stängningspris från de skarpa källorna, ingår i samma anrop
            fair = {sel(n): round(q, 4) for n, q in c[3].items()} if c else {}
            done[ev["id"]] = {"fetchedAt": now.isoformat().replace("+00:00", "Z"),
                              "minutesToStart": round((ko - now).total_seconds() / 60), "odds": odds, "fair": fair}
        log(f"stängning {sk}: {len(evs)} matcher, krediter kvar {left}")
    # rensa poster äldre än 7 dagar
    cutoff = (now - timedelta(days=7)).isoformat()
    done = {k: v for k, v in done.items() if v.get("fetchedAt", "") >= cutoff}
    with open(cp, "w", encoding="utf-8") as f:
        json.dump(done, f, ensure_ascii=False, indent=1)


def log(msg):
    with open(os.path.join(HERE, "spelkoll.log"), "a", encoding="utf-8") as f:
        f.write(f"{datetime.now().isoformat(timespec='seconds')} {msg}\n")


def run(demo=False):
    now = datetime.now(timezone.utc)
    RULES.update(load_rules())
    all_tips, all_latest, left = [], [], None
    if demo:
        ko = (now + timedelta(hours=5)).isoformat()
        demo_ev = [{"id": "demo1", "commence_time": ko, "home_team": "Frölunda HC", "away_team": "Färjestad BK",
                    "bookmakers": [
                        {"key": "pinnacle", "markets": [{"key": "h2h", "outcomes": [
                            {"name": "Frölunda HC", "price": 2.30}, {"name": "Draw", "price": 4.20}, {"name": "Färjestad BK", "price": 2.75}]}]},
                        {"key": "betfair_ex_eu", "markets": [{"key": "h2h", "outcomes": [
                            {"name": "Frölunda HC", "price": 2.34}, {"name": "Draw", "price": 4.30}, {"name": "Färjestad BK", "price": 2.80}]}]},
                        {"key": "svenskaspel_se", "markets": [{"key": "h2h", "outcomes": [
                            {"name": "Frölunda HC", "price": 2.55}, {"name": "Draw", "price": 3.90}, {"name": "Färjestad BK", "price": 2.55}]}]},
                    ]}]
        t, l = analyse(demo_ev, "Hockey", "SHL", "icehockey_sweden_hockey_league", RULES, now)
        all_tips += t; all_latest += l
    else:
        key = api_key()
        for sk, (sport, league) in pick_leagues(key).items():
            try:
                evs, left = fetch(sk, key)
            except Exception as e:  # en liga som fallerar stoppar inte resten
                print(f"Varning: {sk}: {e}", file=sys.stderr)
                continue
            t, l = analyse(evs, sport, league, sk, RULES, now)
            all_tips += t; all_latest += l
    qualifying = len(all_tips)
    thr = RULES["raisedEdge"] if qualifying > RULES["crowd"] else RULES["minEdge"]
    book_key = {v: k for k, v in TARGET.items()}
    for t in all_tips:
        t["minPlayOdds"] = min_play_odds(t["prob"], thr, RULES["minOdds"], book_key.get(t["book"]), RULES["commission"])
    out = {
        "lastRun": now.isoformat().replace("+00:00", "Z"),
        "creditsLeft": int(left) if left and left.isdigit() else None,
        "threshold": thr, "qualifying": qualifying,
        "tips": sorted(all_tips, key=lambda x: -x["edge"]),
        "latestOdds": all_latest,          # för stängningsodds/CLV på loggade spel
        "closeWindowMin": CLOSE_WINDOW_MIN,
    }
    out["rules"] = RULES
    if not demo:
        out["scores"] = fetch_scores(key)  # slutresultat för öppna spel (settle.json)
    path = os.path.join(HERE, "spelkoll_demo.json" if demo else "spelkoll_out.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    print(f"{qualifying} tips (krav {thr:.1%}), krediter kvar: {out['creditsLeft']}. Skrev {path}")
    if not demo:
        log(f"tipskoll: {qualifying} tips, krediter kvar {out['creditsLeft']}")
    if not demo:
        try:
            notify([t for t in out["tips"] if t["edge"] >= thr])
        except Exception as e:  # notisfel får aldrig stoppa körningen
            log(f"ntfy: fel {e}")
            print(f"Varning: ntfy: {e}", file=sys.stderr)


APP_URL = "https://claude.ai/artifact/NJoKkmJ5ebyC2bUgrgaRnC"


def ntfy_topic():
    p = os.path.join(HERE, "ntfy_topic.txt")
    if not os.path.exists(p):
        import secrets
        with open(p, "w", encoding="utf-8") as f:
            f.write("spelkoll-" + secrets.token_hex(8))
    with open(p, encoding="utf-8") as f:
        return f.read().strip()


def ntfy_send(title, message, tags="soccer"):
    body = json.dumps({"topic": ntfy_topic(), "title": title, "message": message,
                       "tags": [tags], "click": APP_URL}).encode("utf-8")
    req = urllib.request.Request("https://ntfy.sh/", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()


def notify(tips):
    """Skicka en notis för tips som inte redan notifierats (notified.json)."""
    p = os.path.join(HERE, "notified.json")
    seen = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else []
    new = [t for t in tips if t["id"] not in seen]
    if not new:
        return
    try:  # budgetstopp: skrivs till rules.json av den schemalagda körningen
        r = json.load(open(os.path.join(HERE, "rules.json"), encoding="utf-8"))
        if r.get("budgetLeftKr") is not None and r["budgetLeftKr"] < r.get("unitKr", 50):
            log(f"ntfy: budget slut ({r['budgetLeftKr']} kr), ingen notis")
            return
    except (OSError, ValueError):
        pass
    lines = []
    for t in new[:8]:
        ko = datetime.fromisoformat(t["kickoff"].replace("Z", "+00:00")).astimezone()
        lines.append(f"{t['event']} ({ko:%a %d/%m %H:%M}): {t['selection']} @ {t['odds']:.2f} "
                     f"{t['book']}, edge +{t['edge']:.1%}")
    if len(new) > 8:
        lines.append(f"…och {len(new) - 8} till")
    title = f"Spelkoll: {len(new)} nytt tips" if len(new) == 1 else f"Spelkoll: {len(new)} nya tips"
    ntfy_send(title, "\n".join(lines))
    with open(p, "w", encoding="utf-8") as f:
        json.dump((seen + [t["id"] for t in new])[-500:], f)
    log(f"ntfy: skickade {len(new)} tips")


if __name__ == "__main__":
    if "--closing" in sys.argv:
        try:
            closing()
        except Exception as e:
            log(f"stängning: fel {e}")
    elif "--scores" in sys.argv:
        # Bara slutresultat: uppdaterar scores i en färsk spelkoll_out.json (Windows-körningen har redan hämtat odds).
        p = os.path.join(HERE, "spelkoll_out.json")
        out = json.load(open(p, encoding="utf-8"))
        out["scores"] = fetch_scores(api_key())
        with open(p, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print(f"scores: {len(out['scores'])} avgjorda matcher")
    elif "--test-notify" in sys.argv:
        ntfy_send("Spelkoll: testnotis", "Det fungerar! Här kommer nya värdespel.", "white_check_mark")
        print("Kanal:", ntfy_topic())
    else:
        run(demo="--demo" in sys.argv)
