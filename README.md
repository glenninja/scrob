<div align="center">
  <img src="frontend/public/mobil/ikon-180.png" alt="" width="96" />
  <h1>Glimta</h1>
  <p>Vad som är värt att se, begäran till Radarr och Sonarr och betyg. Byggt för iPhone i Safari.</p>
</div>

---

Glimta är en hemskärmsapp för en enda person. Allt du tittar på hämtas från Jellyfin (även det du ser i Infuse),
så appen frågar aldrig om du har sett något. Den frågar i stället vad du tyckte: 1–10 stjärnor för filmer och säsonger.

- **Hem:** betygsfrågan för det du nyss sett, Fortsätt, Att se, nytt sedan sist och det som snart kommer.
- **Utforska:** topplistor, sök, För dig och begäran med val av kvalitet och säsonger till Radarr och Sonarr.
- **Hyllan:** dina filmer och serier som små affischer, fyra per rad.
- **Historik:** det du sett, med dina betyg.
- **Notiser** när något du begärt eller lagt i Att se har laddats ner.
- Tre mörka teman och svenska eller engelska.

## Kom igång

Glimta körs som en enda container med inbäddad Postgres. Se [deploy/glimta](deploy/glimta/README.md) för
installation på en NAS med ZimaOS eller med `docker compose`, uppdateringar och flytten från Scrob Mobil.

```sh
docker run -d --name glimta -p 7360:7330 \
  -e SECRET_KEY="$(openssl rand -hex 32)" -e TZ=Europe/Stockholm \
  -v glimta_data:/app/backend/data -v glimta_db:/app/postgres/data \
  ghcr.io/glenninja/glimta:latest
```

Öppna sedan `http://<server>:7360/m` i Safari, skapa ditt konto och lägg in TMDB, Jellyfin, Radarr och Sonarr
under **Inställningar → Tjänster**. Lägg till appen på hemskärmen via **Dela → Lägg till på hemskärmen**.
Notiser kräver HTTPS med ett giltigt certifikat.

## Utveckling

- `frontend/`: Astro SSR med Node-adaptern. `npm run build` och `npm test`.
- `backend/`: FastAPI, SQLAlchemy och Alembic med Postgres.
  `uv sync && DATABASE_URL=postgresql+asyncpg://x:x@localhost/x SECRET_KEY=x uv run python -m pytest tests -q`.
- Kravlistan och besluten finns i [docs/mobil](docs/mobil).

## Ursprung och licens

Glimta bygger på [Scrob](https://github.com/ellite/scrob) av ellite och är frikopplat från det sedan december 2026.
Koden är licensierad under GPL-3.0, se [LICENSE.md](LICENSE.md).
