# Spelkoll

Delad app för värdespel (Fredrics metod: marginalfri konsensus från Pinnacle, Betfair och Matchbook).

- `docs/index.html` – appen (GitHub Pages), data i Supabase med inloggning.
- `cloud.py` + `spelkoll_odds.py` – körs av GitHub Actions: tips kl 10 och 17, stängningsodds var 15:e minut.
- `supabase/schema.sql` – databasen.

Hemligheter (Settings → Secrets and variables → Actions): `ODDS_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `NTFY_TOPIC`.
