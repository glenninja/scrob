# CLAUDE.md – glenninja/scrob, grenen `mobil`

Den här filen ger Claude Code sammanhang och finns bara på grenen `mobil` i forken.
Ägaren heter Jacob (GitHub: glenninja). Skriv till honom på svenska.

## Vad grenen är till för
`mobil` är appen **Glimta** (tidigare Scrob Mobil), ett nytt gränssnitt som började som en del av Scrob, byggt för en enda användare på **iPhone i Safari**. Det ska ersätta
både dagens Scrob-gränssnitt och Seerr. Kraven står i `docs/mobil/KRAVLISTA.md`; läs den först.
Originalet ligger i Claude Docs: https://claude.ai/artifact/SJzCw3qCiYVJSadT2gz5gS
`docs/mobil/prototyp.html` är en klickbar prototyp och visar riktning och interaktioner (temat "Biograf").
Den är ingen färdig design.

## Hårda regler
- **Ändringar görs bara i forken glenninja/scrob.** Pusha aldrig till ellite/scrob, öppna inga PR:er där och skriv inga issues eller kommentarer där.
- `main` är en ren spegel av upstream. `glenn` är den befintliga anpassningen och driver dagens testinstans; rör den inte härifrån.
  Arbetet sker på `mobil`.
- `mobil` är frikopplad från upstream (beslut 2026-12-11): ändringar från ellite/scrob tas inte längre in, och kod som appen
  inte behöver tas bort. Appen heter Glimta (beslut 2026-12-14) och körs som en egen instans.
  Interna namn som databasen `scrob`, kakor och nycklar i koden behåller sina namn; byt bara det användaren ser.
- Committa som `glenninja <glenninja@users.noreply.github.com>`:
  `git -c user.name="glenninja" -c user.email="glenninja@users.noreply.github.com" commit ...`
- Före varje push måste `npm run build` och `npm test` gå igenom i `frontend/`, och backendtesterna i `backend/`:
  `uv sync && DATABASE_URL=postgresql+asyncpg://x:x@localhost/x SECRET_KEY=x uv run python -m pytest tests -q`.
- Egna Alembic-migreringar är tillåtna sedan frikopplingen. Bygg dem på den befintliga kedjan och rör inte gamla migreringar.
- `CLAUDE.md` står i upstreams `.gitignore`. Lägg till den med `git add -f CLAUDE.md`.

## Stack
Frontend är Astro SSR (Node-adapter) i `frontend/`, utan Tailwind. Sedan frikopplingens steg 2 finns bara mobilen kvar: `src/mobile/`, `src/pages/m/`, `src/middleware.ts`, proxyn `src/pages/api/proxy/` och `src/pages/logout.astro`. Backend är FastAPI, SQLAlchemy och Alembic i `backend/`, med Postgres. Sedan steg 3 finns bara det mobilen använder: routrarna `mobile_*`, inloggningen, Jellyfin-webhooken och -synken, betyg, bilder och de hjälpfunktioner i `media`, `history`, `shows`, `lists` och `calendar` som mobilen anropar. Tabellerna för borttagna tjänster finns kvar i databasen. Migreringarna importerar `core/watch_event_cleanup.py` och `core/config.py`, så de får inte tas bort.
Omnibus-avbilden (`Dockerfile.omnibus`) innehåller en inbäddad Postgres 17 och är den enda avbilden. Den enda workflowen är `.github/workflows/mobil-image.yml`, som kör frontend- och backendtesterna och sedan bygger avbilden.

## Föreslagen uppbyggnad (bekräfta med Jacob i fas 0)
- Bygg det nya gränssnittet i samma Astro-app, med egen layout och egna sidor i fork-egna filer.
  Exempel: `frontend/src/mobile/` för komponenter och `frontend/src/pages/m/` (eller som ersättning för startsidan) för sidor.
  Då återanvänds inloggning, `/api/proxy` och `src/lib/api.ts`, och konflikterna med upstream blir få.
- Ny backend läggs i egna routrar, till exempel `backend/routers/mobile_*.py`. Upstream-filer får bara en rad var för att koppla in dem.
- Avbilden byggs av `.github/workflows/mobil-image.yml` som `ghcr.io/glenninja/glimta:latest`. Under flytten byggs den också
  som `ghcr.io/glenninja/scrob:mobil-omnibus` för den gamla containern `scrob-mobil`.

## Arbetsordning
Följ faserna i kravlistan. **Börja med fas 0 (grund) och fas 1 (Hem).**
Hem ska formas efter Jacobs behov, så visa ett förslag och vänta på svar innan större delar byggs.
Hem består av betygsfrågan "Nyss sett", Fortsätt och Att se. Ta reda på vilka befintliga API:er som täcker detta,
till exempel next-up, hide, watchlist, history och ratings, och vad som saknas.

## Designbeslut Jacob har tagit
- iPhone i Safari är det enda som räknas. Datorn behöver inte stödjas.
- Allt sett synkas från Jellyfin och Infuse, så appen ska inte be om "har sett". Den frågar om betyg: 1–10 hela stjärnor, för filmer och säsonger.
- Fyra flikar: Hem (start), Utforska, Hyllan och Historik. Allt gränssnitt är på svenska.
- Utforska ska ge en wow-känsla och ersätta Seerr: begäran med val av kvalitet och säsonger till Radarr och Sonarr.
- Hyllan visar små affischer, fyra per rad, utan text.
- Pushnotis när något jag begärt eller lagt i Att se har laddats ner.
- Tre mörka teman att välja mellan: Biograf, Streaming och Neutral (hette Scrob; id:t är fortfarande `scrob`).

## Testinstanser på NAS:en (ZimaOS, 10.1.0.10)
- Den stabila instansen är containern `scrob` (bellamy/scrob:latest-omnibus). **Rör den inte.**
- `scrob-test` på port 7340 kör `ghcr.io/glenninja/scrob:glenn-omnibus` och hör till grenen `glenn`.
- `glimta` på port 7360 kör `ghcr.io/glenninja/glimta:latest` och hör till grenen `mobil`. Se `deploy/glimta/README.md`.
- `scrob-mobil` på port 7350 är den gamla instansen av samma app. Den stängs av när flytten till `glimta` är klar.
- Uppdatera en instans så här, eftersom `docker restart` inte räcker: `docker pull <image> && sudo docker compose -f <compose-fil> up -d`.

## Visuell kontroll lokalt
- Starta `npx astro dev --port <n> --host 127.0.0.1` i `frontend/`. Den startar ibland inte; byt port och försök igen.
- Inloggade sidor behöver en mock-backend. Cookien `token=x` loggar in.
- Lägg tillfälliga sidor som `src/pages/zz-preview-*.astro` och ta bort dem innan commit.
- Ta skärmdumpar med Playwright i 390 px (`is_mobile`, `has_touch`), till exempel iPhone 15 i Safari.
