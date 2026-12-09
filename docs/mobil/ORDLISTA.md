# Ordlista: Scrob Mobil från svenska till engelska namn

Den här ordlistan är facit när koden för Scrob Mobil skrivs om till engelska. Allt som delas mellan filer, mellan backend och frontend eller som lagras ska heta exakt så som det står här. Gränssnittstexten (det användaren läser) förblir svensk i det här steget; bara identifierare, sökvägar, nycklar och värden byts.

Ordlistan är hämtad ur koden på grenen `claude/trusting-hopper-m0gwsi` (samma innehåll som `mobil`). Där en rad säger **lagras** finns värdet i databasen, en kaka, localStorage eller på disk och måste flyttas en gång (se sista avsnittet). Där det står **skickas** finns värdet bara i anrop, svar eller i DOM:en och kan bytas rakt av, så länge båda sidor byts samtidigt.

Konventioner: snake_case i Python och i JSON, camelCase för variabler och funktioner i TS, PascalCase för typer och Astro-komponenter, kebab-case i URL:er, data-attribut, CSS-klasser och CSS-variabler. Ordet *mobil* blir **mobile** överallt (`/mobil` → `/mobile`, `mobil_` → `mobile_`, `mobil:` → `mobile:`). Sid-URL:en `/m` förblir `/m`.

Grundval som styr många rader nedan:
- Typen `film`/`serie` blir **`movie`/`series`**, samma som upstreams `MediaType` och `media_type` i `/ratings`. `sasong` blir `season` och `avsnitt` blir `episode`.
- Nedladdningsläget heter **`downloading`** både där koden säger `hamtas` och där den säger `laddas`.
- Procent för nedladdning (0–100) heter **`percent`**. Tittarförlopp för en film i Fortsätt (0–1) heter **`progress`**.

---

## Beslut för översättningen (2026-12-09)

Dessa gäller före allt annat i ordlistan:

- `film`/`serie` blir `movie`/`series`, som upstreams MediaType.
- **Statiska filer behåller sina namn och adresser:** `frontend/public/mobil/`, `mobil.webmanifest` och ikon- och startbildsfilerna byts inte. De är inte kod, och ett byte skulle kräva ändring i `deploy/mobil/zimaos.yml` och kunna störa hemskärmsappen. Avsnittet "Statiska filer" ovan gäller alltså inte.
- **`detail`-texter i backendens felsvar och all annan text som visas för användaren förblir svenska** i det här steget (språkväljaren kommer i ett senare steg). Bara namn i koden, kommentarer, loggtexter och ordlistans nycklar och värden översätts.
- Kommentarer och docstrings skrivs om till engelska.
- De cachade korten i `utvalt` och `fordig` i preferences flyttas inte; de tas bort vid flytten och byggs om vid nästa besök.
- Push-nyttolasten får de nya nycklarna; `sw.js` läser både gamla och nya en tid.
- Interna hjälpfunktioner som inte importeras från en annan fil får agenten döpa själv, med ordförrådet i avsnitt 6.
- `tvavecka` blir `biweek`, `sands` blir det ordlistan anger.
- Grenen `mobil`, `docs/mobil/`, `deploy/mobil/`, workflowen, taggen `mobil-omnibus`, containern `scrob-mobil` och `SCROB_MOBIL_SECRET_KEY` behåller sina namn.

---

## 1. Filer och kataloger

### Backend

| Nu | Nytt |
|---|---|
| `backend/core/mobil_kallor.py` | `backend/core/mobile_sources.py` |
| `backend/routers/mobil_attse.py` | `backend/routers/mobile_watchlist.py` |
| `backend/routers/mobil_begaran.py` | `backend/routers/mobile_requests.py` |
| `backend/routers/mobil_fordig.py` | `backend/routers/mobile_for_you.py` |
| `backend/routers/mobil_hem.py` | `backend/routers/mobile_home.py` |
| `backend/routers/mobil_hyllan.py` | `backend/routers/mobile_shelf.py` (Hyllan och Historik) |
| `backend/routers/mobil_meny.py` | `backend/routers/mobile_menu.py` (snabbmenyn) |
| `backend/routers/mobil_push.py` | `backend/routers/mobile_push.py` |
| `backend/routers/mobil_trailerfil.py` | `backend/routers/mobile_trailer_files.py` |
| `backend/routers/mobil_utforska.py` | `backend/routers/mobile_explore.py` (Utforska, sök, person, titel, Att se) |
| `backend/tests/test_mobil_attse.py` | `backend/tests/test_mobile_watchlist.py` |
| `backend/tests/test_mobil_begaran.py` | `backend/tests/test_mobile_requests.py` |
| `backend/tests/test_mobil_fordig.py` | `backend/tests/test_mobile_for_you.py` |
| `backend/tests/test_mobil_hem.py` | `backend/tests/test_mobile_home.py` |
| `backend/tests/test_mobil_hyllan.py` | `backend/tests/test_mobile_shelf.py` |
| `backend/tests/test_mobil_ko.py` | `backend/tests/test_mobile_queue.py` |
| `backend/tests/test_mobil_meny.py` | `backend/tests/test_mobile_menu.py` |
| `backend/tests/test_mobil_push.py` | `backend/tests/test_mobile_push.py` |
| `backend/tests/test_mobil_trailerfil.py` | `backend/tests/test_mobile_trailer_files.py` |
| `backend/tests/test_mobil_utforska.py` | `backend/tests/test_mobile_explore.py` |

Raden i `backend/main.py` blir (fortfarande en enda rad):

```python
from routers import mobile_home, mobile_explore, mobile_shelf, mobile_requests, mobile_menu, mobile_trailer_files, mobile_push; [app.include_router(r.router, prefix="/mobile", tags=["mobile"]) for r in (mobile_home, mobile_explore, mobile_shelf, mobile_requests, mobile_menu, mobile_trailer_files, mobile_push)]; app.include_router(mobile_push.hook_router, prefix="/webhooks", tags=["mobile"])  # glenninja/scrob, branch mobil
```

`mobile_watchlist` kopplas inte in direkt; den importeras av `mobile_home` och `mobile_shelf`.

### Frontend, `frontend/src/mobil/` → `frontend/src/mobile/`

| Nu | Nytt |
|---|---|
| `api.ts` | `api.ts` |
| `attse.ts` | `watchlist.ts` |
| `begaran.ts` | `requests.ts` |
| `betyg.ts` | `rating.ts` |
| `drapanel.ts` | `dragPanel.ts` |
| `ejintresserad.ts` | `notInterested.ts` |
| `flikar.ts` | `tabs.ts` |
| `format.ts` | `format.ts` |
| `hyllan.ts` | `shelf.ts` |
| `snabbmeny.ts` | `quickMenu.ts` |
| `sok.ts` | `search.ts` |
| `startsida.ts` | `startPage.ts` |
| `toast.ts` | `toast.ts` |
| `tema.css` | `theme.css` |
| `Affisch.astro` | `Poster.astro` |
| `AttSeKnapp.astro` | `WatchlistButton.astro` |
| `BegarKnapp.astro` | `RequestButton.astro` |
| `Flikrad.astro` | `TabBar.astro` |
| `KallaIkon.astro` | `RatingSourceIcon.astro` |
| `Kallor.astro` | `RatingSources.astro` |
| `LageIkon.astro` | `StatusIcon.astro` |
| `MobilLayout.astro` | `MobileLayout.astro` |
| `SidHuvud.astro` | `PageHeader.astro` |
| `Snabbmeny.astro` | `QuickMenu.astro` |
| `Snart.astro` | `Placeholder.astro` |
| `Tillbaka.astro` | `BackButton.astro` |
| `VaggPost.astro` | `GridPoster.astro` |
| `hem/` | `home/` |
| `hem/klient.ts` | `home/client.ts` |
| `hem/NyssSett.astro` | `home/JustWatched.astro` |
| `hem/Fortsatt.astro` | `home/Continue.astro` |
| `hem/NyttSenSist.astro` | `home/NewSinceLastVisit.astro` |
| `hem/RedoAttSe.astro` | `home/ReadyToWatch.astro` |
| `hem/KommerSnart.astro` | `home/ComingSoon.astro` |
| `titel/` | `title/` |
| `titel/klient.ts` | `title/client.ts` |
| `titel/mer.ts` | `title/more.ts` |
| `titel/trailer.ts` | `title/trailer.ts` |
| `titel/BetygKnapp.astro` | `title/RatingButton.astro` |
| `titel/BetygPanel.astro` | `title/RatingPanel.astro` |
| `titel/BegaranPanel.astro` | `title/RequestPanel.astro` |
| `titel/Sasonger.astro` | `title/Seasons.astro` |
| `titel/TrailerSpelare.astro` | `title/TrailerPlayer.astro` |
| `utforska/` | `explore/` |
| `utforska/ForDig.astro` | `explore/ForYou.astro` |
| `utforska/fordig.ts` | `explore/forYou.ts` |
| `utforska/Utvalda.astro` | `explore/Featured.astro` |
| `utforska/utvalda.ts` | `explore/featured.ts` |
| `utforska/Rail.astro` | `explore/Rail.astro` |
| `utforska/sokrad.ts` | `explore/searchBar.ts` |
| `utforska/trailer.ts` | `explore/trailer.ts` |

### Sidor, `frontend/src/pages/m/`

| Nu | Nytt | URL |
|---|---|---|
| `index.astro` | `index.astro` | `/m` |
| `utforska.astro` | `explore.astro` | `/m/explore` |
| `hyllan.astro` | `shelf.astro` | `/m/shelf` |
| `historik.astro` | `history.astro` | `/m/history` |
| `sok.astro` | `search.astro` | `/m/search` |
| `installningar.astro` | `settings.astro` | `/m/settings` |
| `trailers.astro` | `trailers.astro` | `/m/trailers` |
| `klassisk.ts` | `classic.ts` | `/m/classic` |
| `person/[id].astro` | `person/[id].astro` | `/m/person/{id}` |
| `titel/[typ]/[id].astro` | `title/[type]/[id].astro` | `/m/title/{movie\|series}/{id}` |
| `titel/[typ]/[id]/mer.astro` | `title/[type]/[id]/more.astro` | `/m/title/{type}/{id}/more` |

`Astro.params.typ` blir `Astro.params.type`.

### Frontend-tester

| Nu | Nytt |
|---|---|
| `frontend/test/mobil-flikar.test.mjs` | `frontend/test/mobile-tabs.test.mjs` |
| `frontend/test/mobil-format.test.mjs` | `frontend/test/mobile-format.test.mjs` |
| `frontend/test/mobil-startsida.test.mjs` | `frontend/test/mobile-start-page.test.mjs` |

### Statiska filer, `frontend/public/`

| Nu | Nytt |
|---|---|
| `mobil.webmanifest` | `mobile.webmanifest` (`id`, `start_url` och `scope` förblir `/m`) |
| `mobil/` | `mobile/` |
| `mobil/ikon-180.png`, `-192`, `-512` | `mobile/icon-180.png`, `-192`, `-512` |
| `mobil/ikon-maskable-512.png` | `mobile/icon-maskable-512.png` |
| `mobil/start-{B}x{H}.png` (7 st) | `mobile/splash-{B}x{H}.png` |
| `mobil/typsnitt/instrument-serif.woff2` | `mobile/fonts/instrument-serif.woff2` |
| `mobil/typsnitt/instrument-serif-kursiv.woff2` | `mobile/fonts/instrument-serif-italic.woff2` |
| `mobil/typsnitt/OFL.txt` | `mobile/fonts/OFL.txt` |
| `mobil/betyg/imdb.png` | `mobile/ratings/imdb.png` |

`deploy/mobil/zimaos.yml` pekar på `frontend/public/mobil/ikon-512.png` på grenen `mobil` (raw.githubusercontent). Den adressen måste uppdateras samtidigt.

### Övriga fork-ändringar i upstream-filer

| Fil | Nu | Nytt |
|---|---|---|
| `frontend/src/middleware.ts` | `import { mobilStart } from "./mobil/startsida"` | `import { mobileStart } from "./mobile/startPage"` |
| `frontend/src/middleware.ts` | `const mobilStartsida = mobilStart(...)` | `const mobileStartPage = mobileStart(...)` |
| `frontend/public/sw.js` | push-delen, `fonster` | `windows` (nyttolasten: se avsnitt 3.12) |
| `Dockerfile.omnibus` | kommentaren `backend/routers/mobil_trailerfil.py` | `backend/routers/mobile_trailer_files.py` |

Följande lämnas som de är, eftersom de pekar ut grenen och testinstansen och inte är kod: grenen `mobil`, katalogerna `docs/mobil/` och `deploy/mobil/`, `.github/workflows/mobil-image.yml`, avbildstaggen `mobil-omnibus`, containern `scrob-mobil` och `SCROB_MOBIL_SECRET_KEY`.

### Miljövariabler (backend)

Ingen av dem är satt i `deploy/mobil/`, så de kan bytas utan reserv.

| Nu | Nytt |
|---|---|
| `MOBIL_TRAILER_DIR` | `MOBILE_TRAILER_DIR` |
| `MOBIL_YTDLP` | `MOBILE_YTDLP` |
| `MOBIL_TRAILER_MAX_GB` | `MOBILE_TRAILER_MAX_GB` |
| `MOBIL_FFMPEG` | `MOBILE_FFMPEG` |
| `VAPID_SUBJECT` | `VAPID_SUBJECT` (oförändrad) |

Loggprefixet `[mobil]` blir `[mobile]`. Router-taggen `mobil` blir `mobile`.

---

## 2. API-vägar

Alla vägar nedan ligger under prefixet `/mobile` (förut `/mobil`). Klienten anropar dem via `/api/proxy/mobile/...`.

| Metod | Nu | Nytt | Fil |
|---|---|---|---|
| GET | `/mobil/hem` | `/mobile/home` | home |
| POST | `/mobil/betygsko/hoppa` | `/mobile/rating-queue/skip` | home |
| DELETE | `/mobil/betygsko/hoppa?nyckel=` | `/mobile/rating-queue/skip?key=` | home |
| GET | `/mobil/installningar` | `/mobile/settings` | home |
| POST | `/mobil/installningar` | `/mobile/settings` | home |
| GET | `/mobil/utforska` | `/mobile/explore` | explore |
| POST | `/mobil/ej-intresserad` | `/mobile/not-interested` | explore |
| DELETE | `/mobil/ej-intresserad?typ=&tmdb_id=` | `/mobile/not-interested?type=&tmdb_id=` | explore |
| POST | `/mobil/fordig/signal` | `/mobile/for-you/signal` | explore |
| DELETE | `/mobil/fordig/signal?typ=&tmdb_id=` | `/mobile/for-you/signal?type=&tmdb_id=` | explore |
| POST | `/mobil/fordig/aterstall` | `/mobile/for-you/reset` | explore |
| GET | `/mobil/sok?q=` | `/mobile/search?q=` | explore |
| GET | `/mobil/person/{person_id}` | `/mobile/person/{person_id}` | explore |
| GET | `/mobil/titel/{typ}/{tmdb_id}` | `/mobile/title/{type}/{tmdb_id}` | explore |
| GET | `/mobil/titel/{typ}/{tmdb_id}/mer` | `/mobile/title/{type}/{tmdb_id}/more` | explore |
| POST | `/mobil/att-se` | `/mobile/watchlist` | explore |
| DELETE | `/mobil/att-se?typ=&tmdb_id=` | `/mobile/watchlist?type=&tmdb_id=` | explore |
| GET | `/mobil/hyllan` | `/mobile/shelf` | shelf |
| GET | `/mobil/historik/sett` | `/mobile/history/watched` | shelf |
| GET | `/mobil/historik?till=YYYY-MM-DD` | `/mobile/history?until=YYYY-MM-DD` | shelf |
| GET | `/mobil/begaran/{typ}/{tmdb_id}` | `/mobile/requests/{type}/{tmdb_id}` | requests |
| GET | `/mobil/begaran/{typ}/{tmdb_id}/status` | `/mobile/requests/{type}/{tmdb_id}/status` | requests |
| POST | `/mobil/begaran` | `/mobile/requests` | requests |
| DELETE | `/mobil/begaran/{typ}/{tmdb_id}` | `/mobile/requests/{type}/{tmdb_id}` | requests |
| GET | `/mobil/meny/{typ}/{tmdb_id}` | `/mobile/menu/{type}/{tmdb_id}` | menu |
| POST | `/mobil/meny/{typ}/{tmdb_id}/sok` | `/mobile/menu/{type}/{tmdb_id}/search` | menu |
| DELETE | `/mobil/meny/{typ}/{tmdb_id}/filer` | `/mobile/menu/{type}/{tmdb_id}/files` | menu |
| GET | `/mobil/push/status` | `/mobile/push/status` | push |
| POST | `/mobil/push/prenumerera` | `/mobile/push/subscribe` | push |
| POST | `/mobil/push/avprenumerera` | `/mobile/push/unsubscribe` | push |
| POST | `/mobil/push/test` | `/mobile/push/test` | push |
| POST | `/webhooks/mobil-push/{hemlig}` | `/webhooks/mobile-push/{secret}` **och alias** `/webhooks/mobil-push/{secret}` | push (`hook_router`) |
| GET | `/mobil/trailerfil-status` | `/mobile/trailer-status` | trailer_files |
| GET | `/mobil/trailerfil-lage/{nyckel}` | `/mobile/trailer-state/{key}` | trailer_files |
| GET | `/mobil/trailerfil/{namn}` (`{nyckel}.mp4`) | `/mobile/trailer-files/{key}.mp4` | trailer_files |

Vägparametern `{typ}` heter `{type}` och tar värdena `movie` eller `series` (förut `film`/`serie`). Felmeddelandet "typ ska vara film eller serie" blir "type must be movie or series" (detail-texter från backend är inte gränssnittstext, men de visas i toasts; behåll gärna svensk text i `detail` om det visas för användaren).

Webhooken: Radarr och Sonarr har den gamla adressen `.../api/proxy/webhooks/mobil-push/{hemlig}` inlagd. Den nya funktionen ska registreras på båda vägarna (två dekoratorer på samma funktion). `hook_path` i `/mobile/push/status` returnerar den nya vägen.

---

## 3. JSON-kontraktet

Upstream-fält som skickas vidare oförändrade (`tmdb_id`, `tvdb_id`, `media_id`, `show_id`, `list_item_id`, `imdb_id`, `tagline`, `logo`, `trailer`, `trailer_start`, `trailer_crop`, `media_type`, `season_number`, `endpoint`, `keys`, `p256dh`, `auth`, `id`, `q`, `status: "ok"`, `signal`) behåller sina namn. Allt annat byts enligt tabellerna.

### 3.1 Gemensamma värden (enum)

| Begrepp | Nu | Nytt | Lagras? |
|---|---|---|---|
| Typ (titel) | `film`, `serie` | `movie`, `series` | lagras (preferences: `begart`, `ej_intresserad`, `fordig_signaler`, `begaran`, nycklar) och skickas |
| Typ i Nyss sett | `film`, `sasong` | `movie`, `season` | skickas |
| Typ i Historik-rad | `film`, `avsnitt` | `movie`, `episode` | skickas |
| Status på kort (U5), `Status` | `jellyfin`, `begard`, `hamtas`, `null` | `jellyfin`, `requested`, `downloading`, `null` | skickas (även i sparade kort i `utvalt`/`fordig`, se 4) |
| Leverans (Hem), `Leverans` | `jellyfin`, `laddas`, `saknas` | `jellyfin`, `downloading`, `missing` | skickas |
| Ikonläge, `LageIkon.Lage` | `jellyfin`, `begard`, `hamtas`, `saknas` | `jellyfin`, `requested`, `downloading`, `missing` | skickas (data-attribut) |
| Begäranssteg, `BegaranSteg` | `ingen`, `begard`, `vantar`, `hamtas`, `klar` | `none`, `requested`, `waiting`, `downloading`, `downloaded` | skickas |
| Säsongsval, `SasongsVal` | `alla`, `kommande`, `valda` | `all`, `future`, `selected` | **lagras** (`begaran.serie.sasonger`) |
| Hem-del, `HemDel` | `nytt`, `fortsatt`, `redo`, `kommer` | `new`, `continue`, `ready`, `upcoming` | skickas |
| Tema, `Tema` | `biograf`, `streaming`, `scrob` | `cinema`, `streaming`, `scrob` | **lagras** (preferences och kaka) |
| Betygskälla, `KallaId` | `imdb`, `rt`, `publik` | `imdb`, `rt`, `audience` | **lagras** (preferences och kaka) |
| Styrning av högen, `Styrning` | `bada`, `svep`, `knappar` | `both`, `swipe`, `buttons` | **lagras** |
| För dig-typ | `bada`, `film`, `serie` | `both`, `movie`, `series` | **lagras** |
| Utvalt-takt | `dag`, `vecka` (`tvavecka` i `period_for`) | `day`, `week` (`biweek`) | **lagras** |
| Signalhandling | `begar`, `att_se`, `nej` | `request`, `watchlist`, `not_interested` | **lagras** |
| Svepriktning (`Handling` i forYou.ts) | `vanster`, `upp`, `hoger` | `left`, `up`, `right` | skickas |
| Genre-val (`GENRE_VAL`) | se 3.10 | se 3.10 | **lagras** |
| Trailerläge (status) | `klar`, `hamtas`, `vantar`, `fel` | `ready`, `downloading`, `queued`, `failed` | skickas |
| Snabbmenyns chip-ton | `ok`, `fara`, `aktiv` | `ok`, `danger`, `active` | skickas |
| Snabbmenyns chip-ikon (`CHIP`) | `bock`, `klocka`, `pil`, `saknas` | `check`, `clock`, `arrow`, `missing` | skickas |
| Snabbmenyns vy | `val`, `bekrafta` | `choices`, `confirm` | skickas |
| Genrechip i Inställningar | `""`, `gillar`, `undvik` | `""`, `liked`, `avoided` | skickas |
| Utforska-källa i `mobile:trailer` | `utvalt`, `fordig` | `featured`, `for-you` | skickas |
| Komponentvarianter | `fylld`, `glas`, `kontur`, `liten`; Kallor `liten`, `mellan`, `stor` | `filled`, `glass`, `outline`, `small`; `small`, `medium`, `large` | skickas |
| Flik-id, `FlikId` | `hem`, `utforska`, `hyllan`, `historik` | `home`, `explore`, `shelf`, `history` | skickas |

Nyckelformat (strängar som fungerar som id):

| Nu | Nytt | Lagras? |
|---|---|---|
| `film:{media_id}` (Nyss sett) | `movie:{media_id}` | **lagras** (`betyg_hoppa`) |
| `sasong:{show_id}:{säsong}` | `season:{show_id}:{season}` | **lagras** (`betyg_hoppa`) |
| `{typ}:{tmdb_id}`, t.ex. `film:603` (`nyckel_for`) | `{type}:{tmdb_id}`, t.ex. `movie:603` | **lagras** (`ej_intresserad`, `fordig_signaler`, `fordig_visade`) |
| Regex i `HoppaIn`: `^(film:\d+\|sasong:\d+:\d+)$` | `^(movie:\d+\|season:\d+:\d+)$` | – |

### 3.2 `GET /mobile/home` (`Hem` → `Home`)

| Nu | Nytt |
|---|---|
| `nyss_sett` | `just_watched` |
| `nytt` | `new` |
| `fortsatt` | `continue` |
| `redo` | `ready` |
| `kommer` | `upcoming` |
| `ordning` | `order` (värden enligt `HemDel`) |
| `sen_sist` | `last_visit` |
| `kallor` | `services` (`{sonarr: bool, radarr: bool}`) |

`NyssSett` → `JustWatchedItem`:

| Nu | Nytt |
|---|---|
| `nyckel` | `key` |
| `typ` | `type` (`movie`/`season`) |
| `titel` | `title` |
| `ar` | `year` |
| `sasong` | `season` |
| `antal_avsnitt` | `episode_count` |
| `affisch` | `poster` |
| `bakgrund` | `backdrop` |
| `sett` | `watched_at` |
| `betyg_for` | `rating_target` (innehållet är upstream: `media_type`, `media_id`, `tmdb_id`, `tvdb_id`, `season_number`) |

`Fortsatt` → `ContinueItem`:

| Nu | Nytt |
|---|---|
| `typ` | `type` |
| `tmdb_id` | `tmdb_id` |
| `titel` | `title` |
| `affisch` | `poster` |
| `bakgrund` | `backdrop` |
| `senast` | `last_watched_at` |
| `ny` | `is_new` |
| `status` | `status` (värden enligt Leverans) |
| `ladd_procent` | `download_percent` |
| `show_id`, `show_tmdb_id` | oförändrade |
| `avsnitt_titel` | `episode_title` |
| `sasong` | `season` |
| `avsnitt` | `episode` |
| `antal_i_sasong` | `season_episode_count` |
| `avsnitt_kvar` | `episodes_left` |
| `bild` | `image` |
| `sands` (bara backend, oanvänt) | `air_date` |
| `procent` (film, 0–1) | `progress` |
| `kvar_min` | `minutes_left` |

`Redo` → `ReadyItem`: `list_item_id`, `media_id`, `tmdb_id`, `tvdb_id` oförändrade; `typ` → `type`, `titel` → `title`, `ar` → `year`, `affisch` → `poster`, `ny` → `is_new`.

`Nytt` → `NewItem`: `typ` → `type`, `titel` → `title`, `affisch` → `poster`, `text` → `text`, `status` → `status` (Leverans), `procent` → `percent`, `ny` → `is_new`, `datum` → `date`. Bara i backend (följer med i svaret): `sasong` → `season`, `avsnitt` → `episode`, `antal` → `count`; internt `tid` → `time`, `_fil` → `_has_file`, `_laddas` → `_downloading`, `_storlek` → `_size`, `_kvar` → `_left`.

`Kommer` → `UpcomingItem`: `titel` → `title`, `affisch` → `poster`, `datum` → `date`, `sasong` → `season`, `avsnitt` → `episode`, `premiar` → `premiere`, `antal` → `count`.

### 3.3 `POST/DELETE /mobile/rating-queue/skip`

Kropp `HoppaIn` → `SkipIn`: `nyckel` → `key`. Query vid DELETE: `nyckel` → `key`. Svar `{"status": "ok"}` oförändrat.

### 3.4 Kort (`Kort` → `Card`) i Utforska, sök, person, Mer

| Nu | Nytt |
|---|---|
| `typ` | `type` |
| `tmdb_id` | `tmdb_id` |
| `titel` | `title` |
| `ar` | `year` |
| `datum` | `date` |
| `affisch` | `poster` |
| `bakgrund` | `backdrop` |
| `oversikt` | `overview` |
| `varfor` | `reason` |
| `status` | `status` (värden enligt Status) |
| `procent` | `percent` |
| `att_se` | `in_watchlist` |
| `sett` | `watched` |
| `mitt_betyg` | `my_rating` |
| `betyg` | `ratings` (`Externa`) |
| `genrer` | `genres` (TMDB-id) |
| `logo` | `logo` |
| `affisch_textlos` | `textless_poster` |
| `trailer` | `trailer` |
| `trailer_fil` | `trailer_file` |
| `trailer_start` | `trailer_start` |
| `trailer_crop` | `trailer_crop` |
| `liknar` | `similar_to` |
| `omfang` | `extent` |
| `genrer_text` | `genre_names` |
| `fakta` | `facts` |
| `teman` | `themes` |
| `popularitet` (internt, tas bort före svar) | `popularity` |

`Externa` → `ExternalRatings`: `imdb` → `imdb`, `rt` → `rt`, `rt_publik` → `rt_audience`.

### 3.5 `GET /mobile/explore` (`Utforska` → `Explore`)

| Nu | Nytt |
|---|---|
| `utvalda` | `featured` |
| `for_dig` | `for_you` |
| `filmer` | `popular_movies` |
| `serier` | `popular_series` |
| `snart_bio` | `in_cinemas_soon` |
| `nya_serier` | `new_series` |
| `har_froer` | `has_seeds` |
| `hog_totalt` | `stack_total` |
| `styrning` | `stack_controls` |
| `trailer_ljud` | `trailer_sound` |
| `hog_autostart` | `stack_autoplay` |
| internt i `_listor`: `for_dig_pool`, `utesluten` | `for_you_pool`, `excluded` |

`search.ts` läser `filmer`/`serier` ur svaret för förslagen; de blir `popular_movies`/`popular_series`.

### 3.6 Sök, person, titel, Mer

`GET /mobile/search`: `titlar` → `titles` (kort utan `overview`), `personer` → `people`, `personer_forst` → `people_first`. Personträff (`PersonTraff` → `PersonHit`): `id`, `namn` → `name`, `bild` → `image`, `kand_for` → `known_for`, `yrke` → `department`.

`GET /mobile/person/{id}` (`Person`): `id`, `namn` → `name`, `bild` → `image`, `yrke` → `department`, `titlar` → `titles`.

`GET /mobile/title/{type}/{id}` (`Titel` → `Title`):

| Nu | Nytt |
|---|---|
| `typ` | `type` |
| `titel` | `title` |
| `originaltitel` | `original_title` |
| `ar` | `year` |
| `ar_slut` | `end_year` |
| `pagar` | `ongoing` |
| `datum` | `date` |
| `langd` | `runtime` |
| `genrer` | `genres` (namn) |
| `oversikt` | `overview` |
| `affisch` | `poster` |
| `bakgrund` | `backdrop` |
| `regi` | `directors` |
| `skapad_av` | `created_by` |
| `skadespelare` | `cast` |
| `betyg` | `ratings` |
| `tmdb_betyg` | `tmdb_rating` |
| `mitt_betyg` | `my_rating` |
| `status` | `status` |
| `sett` | `watched` |
| `senast_sett` | `last_watched_at` |
| `sasonger` | `seasons` |
| `att_se` | `watchlist` (`{list_id, item_id}`, oförändrade) |

`Sasong` → `Season`: `nummer` → `number`, `namn` → `name`, `ar` → `year`, `antal` → `episode_count`, `sedda` → `watched_count`, `i_jellyfin` → `in_jellyfin`, `mitt_betyg` → `my_rating`, `avsnitt` → `episodes`.

`Avsnitt` → `Episode`: `nummer` → `number`, `titel` → `title`, `datum` → `date`, `sant` → `aired`, `sett` → `watched`, `langd` → `runtime`.

`GET .../more` (`Mer` → `More`): `trailer` → `trailer` (`{youtube, namn → name, klar → ready, hamtas → downloading, start}`), `liknande` → `similar`, `regissor` → `director` (`{namn → name, id, kort → cards}`).

### 3.7 Att se, Inte intresserad, För dig

`POST /mobile/watchlist`, kropp `AttSeIn` → `WatchlistIn`: `typ` → `type`, `tmdb_id`. Svar `{att_se}` → `{in_watchlist}` (både POST och DELETE).

`POST /mobile/not-interested`, kropp `EjIn` → `NotInterestedIn`: `typ` → `type`, `tmdb_id`, `genrer` → `genres`. Svar `{ej_intresserad}` → `{not_interested}`.

`POST /mobile/for-you/signal`, kropp `SignalIn`: `typ` → `type`, `tmdb_id`, `handling` → `action` (värden se 3.1), `titel` → `title`, `genrer` → `genres`. Svar `{signal}` oförändrat.

`POST /mobile/for-you/reset`, svar: `att_se` → `watchlist_removed`, `ej_intresserad` → `not_interested_removed`.

### 3.8 Hyllan och Historik

`GET /mobile/shelf` och `GET /mobile/history/watched`: `{titlar}` → `{titles}`. Post (`HyllPost` → `ShelfItem`):

| Nu | Nytt |
|---|---|
| `typ` | `type` |
| `titel` | `title` |
| `ar` | `year` |
| `affisch` | `poster` |
| `senast_sett` | `last_watched_at` |
| `tillagd` | `added_at` |
| `mitt_betyg` | `my_rating` |
| `i_jellyfin` | `in_jellyfin` |
| `att_se` | `in_watchlist` |
| `att_se_tillagd` | `watchlist_added_at` |
| `betyg` | `ratings` |

`GET /mobile/history` (`Historik` → `History`), query `till` → `until`:

| Nu | Nytt |
|---|---|
| `fran` | `from` |
| `till` | `until` |
| `idag` | `today` |
| `foregaende` | `previous` |
| `nasta` | `next` |
| `dagar` | `days` (`[{datum → date, rader → rows}]`) |
| `kalender` | `calendar` (datum → affisch) |
| `summa` | `totals` (`{filmer → movies, avsnitt → episodes}`) |

Rad (`HistorikRad` → `HistoryRow`): `typ` → `type` (`movie`/`episode`), `titel` → `title`, `affisch` → `poster`, `ar` → `year`, `tid` → `time`, `fran` → `first_time` (tidigaste tiden i en sammanslagen rad), `text`, `mitt_betyg` → `my_rating`. Bara backend (följer med): `serie_id` → `show_id`, `sasong` → `season`, `avsnitt` → `episodes` (lista), `betyg_for` → `rating_target`.

### 3.9 Begäran (`/mobile/requests`)

Panel (`BegaranPanel` → `RequestPanel`):

| Nu | Nytt |
|---|---|
| `konfigurerad` | `configured` |
| `tjanst` | `service` (`Radarr`/`Sonarr`) |
| `finns` | `exists` |
| `status` | `status` (`BegaranStatus` → `RequestStatus`) |
| `profiler` | `profiles` (`[{id, namn → name}]`) |
| `rotmappar` | `root_folders` (`[{sokvag → path, ledigt_gb → free_gb}]`) |
| `forval` | `defaults` (`{profil → profile, rotmapp → root_folder, sasonger → seasons}`) |
| `sasonger` | `seasons` (`[{nummer → number, bevakad → monitored, filer → files, avsnitt → episodes}]`) |

`RequestStatus`: `steg` → `stage`, `procent` → `percent`, `kvar` → `time_left`.

`.../status`: `konfigurerad` → `configured`, `nare` → `reachable`, `status`.

`POST /mobile/requests`, kropp `BegaranIn` → `RequestIn`: `typ` → `type`, `tmdb_id`, `profil` → `profile`, `rotmapp` → `root_folder`, `sasonger` → `seasons` (`all`/`future`/`selected`), `valda` → `selected`. Svar: `ny` → `created`, `status`.

`DELETE`: `{borttagen}` → `{removed}`.

### 3.10 Snabbmenyn (`/mobile/menu`)

`GET`: `att_se` → `in_watchlist`, `betyg` → `my_rating`, `sett` → `watched`, `i_jellyfin` → `in_jellyfin`, `sasonger` → `seasons` (`[{nummer → number, betyg → my_rating}]`), `arr` → `arr`. `arr` (`ArrLage` → `ArrState`): `tjanst` → `service`, `nare` → `reachable`, `far_andra` → `can_change`, `finns` → `exists`, `status`, `har_filer` → `has_files`, `saknade_sasonger` → `missing_seasons`. (TS: `MenyLage` → `MenuState`.)

`POST .../search`: `{soker}` → `{searching}`. `DELETE .../files`: `{borttagen}` → `{removed}`.

### 3.11 Inställningar (`/mobile/settings`)

GET-svar och POST-kropp (`InstallningarIn` → `SettingsIn`, `Installningar` → `Settings`):

| Nu | Nytt |
|---|---|
| `tema` | `theme` |
| `kallor` | `sources` |
| `fordig` | `for_you` (`ForDigVal` → `ForYouPrefs`) |
| `styrning` | `stack_controls` |
| `trailer_ljud` | `trailer_sound` |
| `hog_autostart` | `stack_autoplay` |
| `genrer` (bara GET) | `genres` (`[{id, namn → name}]`) |

`ForYouPrefs` (**lagras**): `gillar` → `liked`, `undvik` → `avoided`, `fran_ar` → `from_year`, `typ` → `type`, `utvalt_takt` → `featured_cadence`. `FORDIG_STD` → `FOR_YOU_DEFAULTS`.

Genre-id (**lagras** i `liked`/`avoided`): `action` → `action`, `aventyr` → `adventure`, `animerat` → `animation`, `komedi` → `comedy`, `kriminal` → `crime`, `dokumentar` → `documentary`, `drama` → `drama`, `familj` → `family`, `fantasy` → `fantasy`, `historia` → `history`, `skrack` → `horror`, `musik` → `music`, `mysterium` → `mystery`, `romantik` → `romance`, `scifi` → `scifi`, `thriller` → `thriller`, `krig` → `war`, `western` → `western`. De svenska visningsnamnen ("Äventyr" …) förblir svenska.

### 3.12 Push

`GET /mobile/push/status`: `publik_nyckel` → `public_key`, `enheter` → `devices` (antal), `hook_vag` → `hook_path`.

`POST /mobile/push/subscribe` (`PrenIn` → `SubscribeIn`: `endpoint`, `keys`) och `/unsubscribe` (`AvIn` → `UnsubscribeIn`: `endpoint`): svar `{enheter}` → `{devices}`.

`POST /mobile/push/test`: `skickade` → `sent`, `svar` → `responses`.

Webhook-svar: `notis` → `notified`, `skickade` → `sent`, `svar` → `responses`.

Push-nyttolast till service workern (`notistext` → `notification_text`): `{titel, text, url}` → `{title, body, url}`. `sw.js` ska läsa `d.title ?? d.titel` och `d.body ?? d.text` under en övergång, eftersom en uppdaterad backend kan nå en iPhone som fortfarande kör den gamla service workern och tvärtom. `url` pekar på `/m/title/{type}/{tmdb}` (förut `/m/titel/...`).

Internt i webhooken (`tolka_hook` → `parse_hook`): `typ` → `type`, `titel` → `title`, `tmdb`, `tvdb`, `avsnitt` → `episodes`.

### 3.13 Trailerfiler

`GET /mobile/trailer-status` (`status()`): `verktyg` → `tool_available`, `mapp_mb` → `folder_mb`, `tak_mb` → `cap_mb`, `trailers` → `trailers`. Rad (`TrailerRad` → `TrailerRow`): `nyckel` → `key`, `namn` → `name`, `lage` → `state` (värden se 3.1), `mb`, `sek` → `seconds`, `fel` → `error`, `nytt_forsok_min` → `retry_in_min`.

`GET /mobile/trailer-state/{key}` (`lage()` → `state()`): `klar` → `ready`, `hamtas` → `downloading`, `start`.

Infofil på disk `{key}.json` (**lagras**): `start`, `crop` oförändrade, `storlek` → `size`.

---

## 4. Lagrat

### 4.1 `user_settings.preferences["mobil"]` → `preferences["mobile"]`

Webhooken slår upp användaren med JSON-sökvägen `preferences["mobil"]["push"]["hemlig"]`; den blir `preferences["mobile"]["push"]["secret"]`.

| Nu | Nytt | Form |
|---|---|---|
| `tema` | `theme` | `cinema`/`streaming`/`scrob` |
| `kallor` | `sources` | lista av `imdb`/`rt`/`audience` |
| `fordig_val` | `for_you_prefs` | `ForYouPrefs` (3.11) |
| `hog_styrning` | `stack_controls` | `both`/`swipe`/`buttons` |
| `trailer_ljud` | `trailer_sound` | bool |
| `hog_autostart` | `stack_autoplay` | bool |
| `betyg_hoppa` | `rating_skipped` | lista av nycklar `movie:{id}` / `season:{show}:{n}` |
| `hem_forra` | `home_previous_visit` | ISO-tid |
| `hem_senast` | `home_last_visit` | ISO-tid |
| `begaran` | `request_defaults` | `{movie: {profile, root_folder}, series: {profile, root_folder, seasons}}` |
| `begart` | `requested` | lista av `{typ → type, tmdb, tvdb}` |
| `push` | `push` | `{vapid: {privat → private, publik → public}, hemlig → secret, enheter → devices: [{endpoint, keys: {p256dh, auth}}]}` |
| `ej_intresserad` | `not_interested` | lista av `{nyckel → key, genrer → genres}` |
| `fordig_signaler` | `for_you_signals` | lista av `{nyckel → key, typ → type, tmdb_id, titel → title, handling → action, genrer → genres, tid → time}` |
| `fordig_visade` | `for_you_shown` | lista av nycklar `{type}:{tmdb_id}` |
| `utvalt` | `featured` | `{nyckel → key, kort → cards}` (cachade kort) |
| `fordig` | `for_you_stack` | `{nyckel → key, kort → cards}` (veckans hög) |
| `fordig_test`, `fordig_testhog` | – | gamla, tas bort (görs redan av `_rensa_testlage`) |

Konstanter: `MAX_HOPPADE` → `MAX_SKIPPED`, `MAX_BEGART` → `MAX_REQUESTED`, `MAX_ENHETER` → `MAX_DEVICES`, `MAX_EJ` → `MAX_NOT_INTERESTED`, `MAX_SIGNALER` → `MAX_SIGNALS`, `MAX_VISADE` → `MAX_SHOWN`, `HOG_FALT` → `STACK_FIELDS`.

### 4.2 Kakor

| Nu | Nytt | Värde |
|---|---|---|
| `mobil_tema` | `mobile_theme` | tema-id (`cinema` …) |
| `mobil_kallor` | `mobile_sources` | `"imdb,rt,audience"` eller `"-"` för inga |
| `scrob_klassisk` | `scrob_classic` | `"1"`; `KLASSISK_COOKIE` → `CLASSIC_COOKIE` |
| `token` | `token` | upstream, oförändrad |

### 4.3 localStorage

| Nu | Nytt | Form |
|---|---|---|
| `mobil:sok:senaste` | `mobile:search:recent` | JSON-lista av söksträngar (oförändrad form) |
| `mobil:hyllan` | `mobile:shelf` | se nedan |

`mobile:shelf` (`Lage` → `ShelfState`): `filter` → `filter`, `sortering` → `sort`, `sortAttse` → `watchlistSort`, `attse` → `watchlistType`, `ejbetyg` → `unratedOnly`. Värden: filter `allt`/`film`/`serie`/`att-se` → `all`/`movie`/`series`/`watchlist`; `watchlistType` `alla`/`film`/`serie` → `all`/`movie`/`series`; sortering `sett` → `watched`, `tillagd` → `added`, `ao` → `title`, `betyg` → `rating`, `ar` → `year`, `attse` → `watchlist-added`, `imdb` → `imdb`, `rt` → `rt`, `publik` → `audience`. Obs: `shelf.ts` läser `dataset[sort]` för `imdb`, `rt`, `audience` och `year`, så de sorteringsnamnen måste vara samma som data-attributen `data-imdb`, `data-rt`, `data-audience`, `data-year` på `GridPoster`.

### 4.4 sessionStorage

Bara under besöket; behöver inte flyttas.

| Nu | Nytt |
|---|---|
| `mobil:scroll:{sökväg}` | `mobile:scroll:{path}` |
| `mobil:inne` | `mobile:in-app` |
| `mobil_oppna_hog` | `mobile:open-stack` |
| `mobil_trailer_ljud` | `mobile:trailer-sound` (`"1"`/`"0"`; Inställningar tar bort den) |

---

## 5. Händelser, data-attribut, CSS, id och formulärnamn

### 5.1 Händelser (CustomEvent på `document`)

| Nu | Nytt | detail |
|---|---|---|
| `mobil:att-se` | `mobile:watchlist` | `{typ → type, tmdb, pa → on}` |
| `mobil:begaran` | `mobile:request` | `{typ → type, tmdb, status}` |
| `mobil:betyg` | `mobile:rating` | `{mediaTyp → mediaType, tmdb, sasong → season, betyg → rating}` |
| `mobil:ej-intresserad` | `mobile:not-interested` | `{typ → type, tmdb, bort → removed}` |
| `mobil:fordig` | `mobile:for-you` | `{aktiv → active}` |
| `mobil:langtryck` | `mobile:long-press` | `{el}` (cancelable) |
| `mobil:titeltrailer` | `mobile:title-trailer` | `{lank → link}` |
| `mobil:trailer` | `mobile:trailer` | `{kalla → source: "featured" \| "for-you"}` |
| `mobil:trailerljud` | `mobile:trailer-sound` | `{pa → on}` |

### 5.2 Data-attribut

Kolumnen "Filer" visar var attributet används (en fil = bara intern, men med för fullständighetens skull). `data-init` och `data-astro-*` är oförändrade.

| Nu | Nytt | Filer / värden |
|---|---|---|
| `data-ambient` | `data-ambient` | Featured |
| `data-ambient-film` | `data-ambient-video` | Featured |
| `data-angra` | `data-undo` | ForYou |
| `data-angra-under` | `data-undo-sub` | QuickMenu |
| `data-antal` | `data-count` | shelf |
| `data-ar` | `data-year` | GridPoster, shelf (sortering) |
| `data-aterstall` | `data-reset` | settings |
| `data-att-se` | `data-watchlist` | knappen (WatchlistButton, QuickMenu) och `"1"`/`"0"` på affischlänkar |
| `data-attse` | `data-watchlist-type` | shelf undernav (`all`/`movie`/`series`) |
| `data-attse-tillagd` | `data-watchlist-added` | GridPoster, shelf |
| `data-autostart` | `data-autoplay` | ForYou |
| `data-avbruten` | `data-stopped` | forYou.ts |
| `data-avbryt` | `data-cancel` | search |
| `data-begar` | `data-request` | RequestButton, QuickMenu, requests.ts |
| `data-begaran-innehall` | `data-request-body` | RequestPanel |
| `data-begaran-namn` | `data-request-name` | RequestPanel |
| `data-begaran-skicka` | `data-request-submit` | RequestPanel |
| `data-begaranpanel` | `data-request-panel` | RequestPanel |
| `data-bekrafta-fraga` | `data-confirm-question` | QuickMenu |
| `data-bekrafta-text` | `data-confirm-text` | QuickMenu |
| `data-besked` | `data-message` | search |
| `data-betyg` | `data-rating` | affischlänkar (mitt betyg), JustWatched-knappar (1–10) |
| `data-betyg-for` | `data-rating-target` | JustWatched (JSON) |
| `data-betygsatt` | `data-rating-button` | RatingButton, QuickMenu-säsonger, rating.ts |
| `data-betygspanel` | `data-rating-panel` | RatingPanel |
| `data-bio` | `data-theater` | Featured (helskärmsdialog) |
| `data-bio-namn` | `data-theater-name` | Featured |
| `data-bio-ruta` | `data-theater-frame` | Featured |
| `data-bortvald` | `data-dismissed` | notInterested.ts |
| `data-bricka` | `data-badge` | GridPoster, quickMenu.ts |
| `data-chip-ikon` | `data-chip-icon` | QuickMenu |
| `data-chip-text` | `data-chip-text` | QuickMenu |
| `data-dolj` | `data-hide` | Continue |
| `data-dra` | `data-draggable` | paneler, dragPanel.ts |
| `data-ej` | `data-can-dismiss` | `"1"`/`"0"` på kort (snabbData, Featured) |
| `data-ejbetyg` | `data-unrated` | shelf |
| `data-etikett` | `data-label` | RequestButton, RatingButton, QuickMenu |
| `data-farg` | `data-color` | settings (tema-radio) |
| `data-fil` | `data-file` | Featured, ForYou, trailer.ts |
| `data-fil-crop` | `data-file-crop` | Featured, ForYou |
| `data-fil-hamtas` | `data-file-downloading` | more.astro, title/trailer.ts |
| `data-fil-klar` | `data-file-ready` | more.astro, title/trailer.ts |
| `data-fil-start` | `data-file-start` | Featured, ForYou, more.astro |
| `data-filter` | `data-filter` | shelf (`all`/`movie`/`series`/`watchlist`) |
| `data-flik` | `data-tab` | TabBar (värden = FlikId) |
| `data-flikrad` | `data-tab-bar` | TabBar |
| `data-fordig` | `data-for-you` | ForYou |
| `data-fordig-val` | `data-for-you-prefs` | settings |
| `data-forslag` | `data-suggestions` | search |
| `data-forslag-lista` | `data-suggestions-list` | search |
| `data-fortsatt` | `data-continue` | Continue |
| `data-genre` | `data-genre` | settings (genre-id) |
| `data-genrer` | `data-genres` | kort, quickMenu, notInterested, forYou |
| `data-handling` | `data-action` | ForYou (`left`/`up`/`right`) |
| `data-har` | `data-in-jellyfin` | `"1"`/`"0"`: GridPoster, snabbData, shelf, quickMenu |
| `data-helskarm` | `data-fullscreen` | Featured |
| `data-hog` | `data-stack` | ForYou |
| `data-hoppa` | `data-skip` | JustWatched |
| `data-href` | `data-href` | quickMenu, history |
| `data-imdb` | `data-imdb` | GridPoster |
| `data-ingang` | `data-entry` | ForYou |
| `data-ingang-rubrik` | `data-entry-title` | ForYou |
| `data-jellyfin` | `data-jellyfin` | QuickMenu-tumme |
| `data-kallor` | `data-sources` | shelf (`<select>`), settings |
| `data-klar` | `data-done` | JustWatched-kort (`"1"`), ForYou |
| `data-klar-text` | `data-done-text` | ForYou |
| `data-klart` | `data-all-done` | home/client.ts |
| `data-kort` | `data-card` | JustWatched, ForYou |
| `data-kvar` | `data-remaining` | ForYou |
| `data-laddar` | `data-loading` | ForYou |
| `data-lage` | `data-state` | StatusIcon (Lage-värden), genrechip (`liked`/`avoided`), shelf `<select>` (`all`/`watchlist`) |
| `data-liknar` | `data-similar-to` | ForYou |
| `data-ljud` | `data-sound` | ljudknapp i Featured och ForYou |
| `data-logo` | `data-logo` | Featured |
| `data-lyssnar` | `data-listening` | requests.ts |
| `data-media-typ` | `data-media-type` | RatingButton (`movie`/`series`) |
| `data-mer` | `data-more` | titelsidan (URL till `.../more`) |
| `data-mer-trailer` | `data-more-trailer` | more.astro |
| `data-n` | `data-n` | shelf |
| `data-namn` | `data-name` | överallt där en titel har ett namn |
| `data-nuvarande` | `data-current` | RatingButton, QuickMenu |
| `data-nyckel` | `data-key` | JustWatched |
| `data-nyss` | `data-just-watched` | JustWatched |
| `data-panel-betyg` | `data-panel-rating` | RatingPanel |
| `data-panel-namn` | `data-panel-name` | RatingPanel |
| `data-panel-ta-bort` | `data-panel-remove` | RatingPanel |
| `data-post` | `data-item` | GridPoster, shelf, history |
| `data-profil` | `data-profile` | requests.ts |
| `data-publik` | `data-audience` | GridPoster |
| `data-push-hook` | `data-push-hook` | settings |
| `data-push-test` | `data-push-test` | settings |
| `data-push-text` | `data-push-text` | settings |
| `data-push-vaxel` | `data-push-toggle` | settings |
| `data-rad` | `data-row` | Continue |
| `data-raknare` | `data-counter` | JustWatched |
| `data-redo` | `data-ready` | forYou.ts |
| `data-rensa` | `data-clear` | search |
| `data-reserv` | `data-fallback` | Featured (logotyp) |
| `data-rotmapp` | `data-root-folder` | requests.ts |
| `data-rt` | `data-rt` | GridPoster |
| `data-ruta` | `data-frame` | ForYou |
| `data-sasong` | `data-season` | RatingButton, QuickMenu, requests.ts |
| `data-sasong-flik` | `data-season-tab` | Seasons |
| `data-sasonger` | `data-seasons` | Seasons |
| `data-sasongsval` | `data-season-choice` | requests.ts (`all`/`future`/`selected`) |
| `data-satt` | `data-set-label` | RatingButton, QuickMenu |
| `data-senaste` | `data-recent` | search |
| `data-senaste-lista` | `data-recent-list` | search |
| `data-sett` | `data-watched` | GridPoster (ISO-tid), snabbData (`"1"`/`"0"`) |
| `data-settfilter` | `data-watched-filter` | history |
| `data-settmanad` | `data-watched-group` | history |
| `data-show-id` | `data-show-id` | Continue |
| `data-snabb` | `data-quick` | alla affischer med snabbmeny |
| `data-snabb-yta` | `data-quick-area` | Rail, theme.css |
| `data-snabbmeny` | `data-quick-menu` | QuickMenu (dialogen) |
| `data-snabb-angra` | `data-quick-undo` | QuickMenu |
| `data-snabb-att-se` | `data-quick-watchlist` | QuickMenu |
| `data-snabb-begar` | `data-quick-request` | QuickMenu |
| `data-snabb-betygrad` | `data-quick-rating-row` | QuickMenu |
| `data-snabb-bild` | `data-quick-image` | QuickMenu |
| `data-snabb-chip` | `data-quick-chip` | QuickMenu |
| `data-snabb-ej` | `data-quick-not-interested` | QuickMenu, notInterested.ts |
| `data-snabb-namn` | `data-quick-name` | QuickMenu |
| `data-snabb-oppna` | `data-quick-open` | QuickMenu |
| `data-snabb-sasong-lista` | `data-quick-season-list` | QuickMenu |
| `data-snabb-sasonger` | `data-quick-seasons` | QuickMenu |
| `data-snabb-satt` | `data-quick-rate` | QuickMenu (1–10) |
| `data-snabb-sok` | `data-quick-search` | QuickMenu |
| `data-snabb-stapel` | `data-quick-bar` | QuickMenu |
| `data-snabb-ta-bort` | `data-quick-remove` | QuickMenu |
| `data-snabb-ta-bort-ja` | `data-quick-remove-yes` | QuickMenu |
| `data-snabb-ta-bort-nej` | `data-quick-remove-no` | QuickMenu |
| `data-snabb-tumme` | `data-quick-thumb` | QuickMenu |
| `data-snabb-under` | `data-quick-subtitle` | QuickMenu |
| `data-snabb-vy` | `data-quick-view` | QuickMenu (`choices`/`confirm`) |
| `data-sok` | `data-search` | sökfält i shelf och search |
| `data-sok-under` | `data-search-sub` | QuickMenu |
| `data-sokrad` | `data-search-bar` | explore |
| `data-sortering` | `data-sort` | shelf |
| `data-spela` | `data-play` | ForYou |
| `data-stang` | `data-close` | ForYou |
| `data-stapel-fyll` | `data-bar-fill` | QuickMenu |
| `data-stapel-kvar` | `data-bar-remaining` | QuickMenu |
| `data-staplar` | `data-bars` | Featured |
| `data-startad` | `data-started` | featured.ts, forYou.ts |
| `data-steg` | `data-stage` | RequestButton, QuickMenu, Featured (`none`/`requested`/`waiting`/`downloading`/`downloaded`) |
| `data-styrning` | `data-controls` | ForYou (`both`/`swipe`/`buttons`) |
| `data-tema` | `data-theme` | `<html>`, theme.css, settings |
| `data-teman` | `data-themes` | settings |
| `data-tillagd` | `data-added` | GridPoster |
| `data-tillbaka` | `data-back` | BackButton |
| `data-titel` | `data-title` | GridPoster (gemener, för sök) |
| `data-tmdb` | `data-tmdb` | överallt |
| `data-tom` | `data-empty-label` | RequestButton, RatingButton, QuickMenu |
| `data-tomt` | `data-empty` | shelf |
| `data-ton` | `data-tone` | QuickMenu (`ok`/`danger`/`active`) |
| `data-totalt` | `data-total` | ForYou |
| `data-traffar` | `data-results` | search |
| `data-trailer` | `data-trailer` | YouTube-nyckel: Featured, ForYou, more.astro |
| `data-trailer-extern` | `data-trailer-external` | TrailerPlayer |
| `data-trailer-ljud` | `data-trailer-sound` | Featured, ForYou |
| `data-trailer-namn` | `data-trailer-name` | TrailerPlayer, more.astro |
| `data-trailer-plats` | `data-trailer-slot` | titelsidan |
| `data-trailer-ruta` | `data-trailer-frame` | TrailerPlayer |
| `data-trailer-val` | `data-trailer-setting` | settings (`trailer_sound`/`stack_autoplay`) |
| `data-trailerspelare` | `data-trailer-player` | TrailerPlayer |
| `data-trailerstatus` | `data-trailer-status` | trailers |
| `data-ts-lista` | `data-ts-list` | trailers |
| `data-ts-summa` | `data-ts-summary` | trailers |
| `data-typ` | `data-type` | överallt (`movie`/`series`) |
| `data-under` | `data-subtitle` | affischer med snabbmeny |
| `data-undernav` | `data-subnav` | shelf |
| `data-utvalda` | `data-featured` | Featured |
| `data-utvalda-sektion` | `data-featured-section` | Featured |
| `data-vagg` | `data-grid` | shelf |
| `data-vantar` | `data-waiting-label` | RequestButton |
| `data-video` | `data-video` | Featured, ForYou |
| `data-vill-spela` | `data-wants-play` | forYou.ts |
| `data-vt` | `data-vt` | Featured |
| `data-ytan` | `data-surface` | ForYou |

`snabbData()` → `quickData()` och `snabb()` → `quick()` i api.ts sätter `data-quick`, `data-type`, `data-tmdb`, `data-name`, `data-subtitle`, `data-watchlist`, `data-genres`, `data-watched`, `data-in-jellyfin`, `data-can-dismiss`, `data-rating`.

### 5.3 CSS-variabler (theme.css och komponenterna)

| Nu | Nytt |
|---|---|
| `--bg`, `--bg-rgb` | oförändrade |
| `--yta` | `--surface` |
| `--yta-2` | `--surface-2` |
| `--linje` | `--line` |
| `--linje-2` | `--line-2` |
| `--text`, `--text-2`, `--text-3` | oförändrade |
| `--text-brod` | `--text-body` |
| `--accent`, `--accent-text` | oförändrade |
| `--bra` | `--good` |
| `--ok` | `--ok` |
| `--fara` | `--danger` |
| `--toast` | `--toast` |
| `--glas` | `--glass` |
| `--rubrik-vikt` | `--heading-weight` |
| `--rubrik-spatie` | `--heading-tracking` |
| `--t-mikro` | `--t-micro` |
| `--t-liten` | `--t-small` |
| `--t-fot` | `--t-footnote` |
| `--t-brod` | `--t-body` |
| `--t-rubrik-s` | `--t-title-s` |
| `--t-rubrik` | `--t-title` |
| `--t-rubrik-l` | `--t-title-l` |
| `--t-display` | `--t-display` |
| `--typ-rubrik` | `--font-heading` |
| `--typ-text` | `--font-text` |
| `--radie-s`, `--radie-m`, `--radie-l` | `--radius-s`, `--radius-m`, `--radius-l` |
| `--radie-kapsel` | `--radius-pill` |
| `--sa-top`, `--sa-bottom`, `--sa-left`, `--sa-right` | oförändrade |
| `--flikrad-h` | `--tab-bar-h` |
| `--sida-x` | `--page-x` |
| `--ease-ut` | `--ease-out` |
| `--pct` | `--pct` (RequestButton, requests.ts) |
| `--dx`, `--dy` | oförändrade (ForYou, forYou.ts) |
| `--hoger`, `--vanster`, `--upp` | `--right`, `--left`, `--up` (ForYou, forYou.ts) |
| `--ikon` | `--icon` (RatingSources, settings) |
| `--kort` | `--card` (Featured) |
| `--antal` | `--count` (settings) |
| `--p-bg`, `--p-yta`, `--p-acc` | `--p-bg`, `--p-surface`, `--p-accent` (settings) |

### 5.4 CSS-klasser som delas mellan filer

Globala i theme.css: `serif` → `serif`, `visuellt-dold` → `visually-hidden`, `vy` → `view`, `toast` → `toast`, `toast-text` → `toast-text`, `toast-knapp` → `toast-button`, `visas` → `shown` (toast och sökraden), `lage-ikon` → `status-icon`, `lage-glyf` → `status-glyph`, `lage-ring` → `status-ring`, `fylld` → `filled`, `ny-prick` → `new-dot`.

Satta från TS och stylade i en komponent:

| Nu | Nytt | Var |
|---|---|---|
| `drar` | `dragging` | Continue, ForYou |
| `kollaps` | `collapsing` | Continue |
| `over` | `front` | Continue (raden som sveps) |
| `ut`, `in` | `out`, `in` | JustWatched |
| `nyss-klart` | `just-watched-done` | JustWatched |
| `bakom1`, `bakom2` | `behind-1`, `behind-2` | ForYou |
| `spelar` | `playing` | Featured, ForYou |
| `beskuren` | `cropped` | Featured, explore/trailer.ts |
| `trailer-ruta` | `trailer-frame` | Featured, featured.ts |
| `trailerfil` | `trailer-file` | explore/trailer.ts |
| `titel-trailerfil` | `title-trailer-file` | title/trailer.ts |
| `kort` | `card` | Featured, featured.ts |
| `aktiv` | `active` | Featured |
| `pa` | `on` | Featured, ForYou, WatchlistButton, QuickMenu |
| `av` | `off` | WatchlistButton m.fl. |
| `ambient`, `film` (på ambient) | `ambient`, `has-video` | Featured |
| `mork` | `dark` | Featured (logotyp) |
| `har_logo` | `has-logo` | Featured |
| `titeltext` | `title-text` | Featured |
| `logo` | `logo` | Featured |
| `direkt` | `instant` | explore (sökraden) |
| `stjarna` | `star` | rating.ts, RatingButton |
| `b-fel`, `b-lage`, `b-rubrik`, `b-sasonger`, `b-tom`, `b-val` | `b-error`, `b-state`, `b-heading`, `b-seasons`, `b-empty`, `b-choices` | requests.ts, RequestPanel |
| `begar-knapp` | `request-button` | RequestButton, Featured (`:global`) |
| `att-se-knapp` | `watchlist-button` | WatchlistButton, titelsidan |
| `fyllning` | `fill` | RequestButton |
| `vagg-post` | `grid-item` | GridPoster |
| `vagg` | `grid` | shelf, history, person |
| `bricka` | `badge` | GridPoster |
| `utan` | `no-image` | Poster, GridPoster, ReadyToWatch |
| `affisch` | `poster` | Poster m.fl. |
| `tumme`, `rund` | `thumb`, `round` | search.ts, search, QuickMenu, history |
| `rad`, `meta`, `t`, `s`, `nr`, `jf` | `row`, `meta`, `t`, `s`, `nr`, `jf` | search.ts och search, history |
| `kalla-ikon` | `source-icon` | RatingSourceIcon |
| `trailer-helskarm`, `th-topp`, `th-namn`, `th-stang`, `th-ruta` | `trailer-fullscreen`, `th-top`, `th-name`, `th-close`, `th-frame` | explore/trailer.ts (eget stilblock, id `trailer-helskarm-stil` → `trailer-fullscreen-style`) |
| `ts-rad`, `ts-namn`, `ts-lage`, `ts-fel`, `ts-sammanfattning`, `ts-lista` | `ts-row`, `ts-name`, `ts-state`, `ts-error`, `ts-summary`, `ts-list` | trailers |
| varianter `fylld`, `glas`, `kontur`, `liten`, `mellan`, `stor` | `filled`, `glass`, `outline`, `small`, `medium`, `large` | knapparna och RatingSources |

Övriga klasser lever bara i en komponents scoped stil; agenten för området väljer engelska namn fritt men följer ordförrådet i avsnitt 6.

### 5.5 Id, ankare, formulärnamn och övergångar

| Nu | Nytt |
|---|---|
| `id="vy"` | `id="view"` |
| `b-kval`, `b-mapp`, `b-sas` | `b-quality`, `b-folder`, `b-seasons-label` |
| `snabb-namn`, `snabb-betyg-rubrik` | `quick-name`, `quick-rating-heading` |
| `nyss-rubrik`, `fraga-{i}` | `just-watched-heading`, `question-{i}` |
| `fortsatt-rubrik`, `nytt-rubrik`, `redo-rubrik`, `kommer-rubrik` | `continue-heading`, `new-heading`, `ready-heading`, `upcoming-heading` |
| `begaran-rubrik`, `betyg-rubrik` | `request-heading`, `rating-heading` |
| `sasong-rubrik`, `flik-s{n}`, `panel-s{n}` | `seasons-heading`, `tab-s{n}`, `panel-s{n}` |
| `trailer-rubrik` (TrailerPlayer och settings) | `trailer-heading` |
| `fordig-rubrik` (ForYou och settings) | `for-you-heading` |
| Rail-id `pop-filmer`, `pop-serier`, `snart-bio`, `nya-serier` | `popular-movies`, `popular-series`, `in-cinemas-soon`, `new-series` |
| Rail-id `mer-liknande`, `mer-regi` | `more-similar`, `more-director` |
| `vagg` (aria-controls) | `grid` |
| `sok`, `forslag-rubrik` | `search`, `suggestions-heading` |
| ankare `#dag-{datum}`, id `r-{datum}` | `#day-{date}`, `h-{date}` |
| `sm-{år}` | `wy-{year}` |
| `tema-rubrik`, `kallor-rubrik`, `notis-rubrik` | `theme-heading`, `sources-heading`, `notifications-heading` |
| radio `name="tema"` | `name="theme"` |
| radio `fran_ar`, `typ`, `utvalt_takt`, `styrning` | `from_year`, `type`, `featured_cadence`, `stack_controls` |
| `transition:name` / `data-vt` `titelbild-{typ}-{id}` | `title-image-{type}-{id}` |
| `transition:persist="flikrad"` | `transition:persist="tab-bar"` |

Query-parametrar på sidor: `/m/hyllan?visa=att-se` → `/m/shelf?show=watchlist`; `/m/historik?vy=sett` → `/m/history?view=watched` (`kalender` → `calendar`); `?till=` → `?until=`; titelsidans `?varfor=` → `?reason=`.

### 5.6 Delade Python-namn (importeras från en annan fil eller ett test)

| Modul | Nu | Nytt |
|---|---|---|
| sources | `procent` | `percent` |
| sources | `ko`, `ko_poster`, `ko_per_tmdb` | `queue`, `queue_records`, `queue_by_tmdb` |
| sources | `sonarr_slappt`, `radarr_slappt` | `sonarr_released`, `radarr_released` |
| sources | `jellyfin_paborjade` | `jellyfin_in_progress` |
| sources | `_CACHE` | `_CACHE` |
| watchlist | `schemalagg` | `schedule_cleanup` |
| watchlist | `serie_klar`, `serie_avslutad`, `sedd_efter` | `series_complete`, `series_ended`, `watched_after` |
| requests | `_arr`, `_far_begara`, `_hamta_post`, `_klient`, `_kolla_typ`, `_rensa_cache`, `_status`, `_tjanst`, `_tvdb_id` | `_arr`, `_require_can_request`, `_fetch_item`, `_client`, `_check_type`, `_clear_caches`, `_status`, `_service_name`, `_tvdb_id` |
| requests | `Arr` (attr `namn`, `profil`, `rot`, `kalla`; metod `skicka`) | `Arr` (`name`, `profile`, `root`, `origin`; `send`) |
| requests | `sasonger_fran_sonarr`, `valda_sasonger`, `bevaka_nya`, `forval`, `profiler_ut`, `rotmappar_ut`, `tid_kvar`, `film_status`, `serie_status` | `seasons_from_sonarr`, `selected_seasons`, `monitor_new_items`, `defaults`, `profiles_out`, `root_folders_out`, `time_left`, `movie_status`, `series_status` |
| home | `_settings`, `_las_mobil`, `_skriv_mobil`, `_las_konfig` | `_settings`, `_read_mobile`, `_write_mobile`, `_read_config` |
| home | `sasong_fardigsand`, `sasong_klar`, `styrning_for` | `season_fully_aired`, `season_complete`, `stack_controls_for` |
| home | `nyckel_film`, `nyckel_sasong`, `sortera_ko`, `kommande`, `sen_sist`, `aktiva`, `film_fortsatt`, `nytt_fran_sonarr`, `nytt_fran_radarr`, `ordna_nytt`, `smart_ordning`, `rensa_kallor`, `_installningar_ut`, `_sla_ihop`, `HoppaIn` | `movie_key`, `season_key`, `sort_queue`, `upcoming`, `last_visit`, `active`, `movies_in_progress`, `new_from_sonarr`, `new_from_radarr`, `order_new`, `smart_order`, `clean_sources`, `_settings_out`, `_dedupe`, `SkipIn` |
| home | `TEMAN`, `KALLOR`, `STYRNINGAR`, `DELAR` | `THEMES`, `SOURCES`, `STACK_CONTROLS`, `SECTIONS` |
| for_you | `GENRE_VAL`, `FORDIG_STD`, `MAX_SIGNALER`, `SMAK_TAK` | `GENRE_CHOICES`, `FOR_YOU_DEFAULTS`, `MAX_SIGNALS`, `TASTE_CAP` |
| for_you | `rensa_val`, `passar`, `gillade_forst`, `period_for`, `nasta_byte`, `val_nyckel`, `vecka_for` | `clean_prefs`, `matches`, `liked_first`, `period_for`, `next_change`, `prefs_key`, `week_for` |
| for_you | `basta_trailer`, `berika_hog`, `sprakkod`, `tmdb_sprak`, `ska_doljas` | `best_trailer`, `enrich_stack`, `language_code`, `tmdb_languages`, `should_hide` |
| for_you | `fakta`, `teman`, `omfang`, `genrer_text`, `genitiv` | `facts`, `themes`, `extent`, `genre_names`, `genitive` |
| for_you | `signal_vikt`, `genre_smak`, `sortera_efter_smak`, `lagg_till_signal`, `signal_froer` | `signal_weight`, `genre_taste`, `sort_by_taste`, `add_signal`, `signal_seeds` |
| shelf | `att_se_kvar`, `pa_hyllan`, `bara_sett`, `satt_betyg`, `avsnitt_text`, `sla_ihop`, `fonster`, `lokal` | `still_in_watchlist`, `on_shelf`, `watched_only`, `set_ratings`, `episode_text`, `merge_rows`, `window`, `local` |
| menu | `har_filer`, `saknade_sasonger` | `has_files`, `missing_seasons` |
| push | `lagg_till_begart`, `hittad_i_begart`, `titelnyckel`, `ny_vapid`, `vapid_rubrik`, `vapid_for`, `kryptera`, `tolka_hook`, `notistext`, `skicka_till`, `skicka_alla`, `MAX_BEGART`, `hook_router` | `add_requested`, `find_requested`, `title_key`, `new_vapid`, `vapid_header`, `vapid_for`, `encrypt`, `parse_hook`, `notification_text`, `send_to`, `send_all`, `MAX_REQUESTED`, `hook_router` |
| trailer_files | `markera`, `forbered`, `hamta_en`, `lage`, `status`, `stada`, `giltig`, `analysera` | `mark`, `prepare`, `fetch_one`, `state`, `status`, `clean_up`, `is_valid`, `analyze` |
| trailer_files | `tolka_crop`, `tolka_storlek`, `tolka_svart`, `valj_start` | `parse_crop`, `parse_size`, `parse_black`, `pick_start` |
| trailer_files | `MAPP`, `YTDLP`, `FFMPEG`, `MAX_BYTES`, `MAX_ALDER`, `HALV_ALDER`, `STANDARD_START` | `FOLDER`, `YTDLP`, `FFMPEG`, `MAX_BYTES`, `MAX_AGE`, `PARTIAL_AGE`, `DEFAULT_START` |
| trailer_files | `_aktuella`, `_pagar`, `_misslyckad`, `_fel`, `_tid`, `_titlar`, `_uppgifter` | `_current`, `_in_progress`, `_failed`, `_errors`, `_durations`, `_title_keys`, `_tasks` |
| explore | `status_for`, `externa_betyg`, `forvarm`, `MAX_BETYG_HAMTNING`, `_hamta_betyg_i_bakgrunden` | `status_for`, `external_ratings_out`, `prewarm`, `MAX_RATING_FETCHES`, `_fetch_ratings_in_background` |
| explore | `kort_fran_tmdb`, `betyg_text`, `blanda_rattvist`, `bra_forslag`, `nyckel_for`, `ovilja`, `sortera_bort_ovilja`, `motivering`, `basta_bild`, `bred_logo`, `regissorens_filmer`, `_minns_visade`, `_rensa_testlage` | `card_from_tmdb`, `rating_text`, `interleave_fairly`, `good_suggestion`, `key_for`, `dislikes`, `sort_out_dislikes`, `reason_for`, `best_image`, `wide_logo`, `director_movies`, `_remember_shown`, `_clear_test_mode` |

### 5.7 Delade TS-namn (export)

| Fil | Nu | Nytt |
|---|---|---|
| api.ts | typer `NyssSett`, `Leverans`, `Fortsatt`, `Redo`, `Nytt`, `Kommer`, `HemDel`, `Hem`, `Typ`, `Status`, `Externa`, `Kort`, `Mer`, `Utforska`, `Person`, `Avsnitt`, `Sasong`, `Titel`, `HyllPost`, `HistorikRad`, `Historik`, `Tema`, `KallaId`, `Styrning`, `ForDigVal`, `Installningar`, `BegaranSteg`, `BegaranStatus`, `SasongsVal`, `BegaranPanel` | `JustWatchedItem`, `Delivery`, `ContinueItem`, `ReadyItem`, `NewItem`, `UpcomingItem`, `HomeSection`, `Home`, `MediaKind`, `Status`, `ExternalRatings`, `Card`, `More`, `Explore`, `Person`, `Episode`, `Season`, `Title`, `ShelfItem`, `HistoryRow`, `History`, `Theme`, `RatingSourceId`, `StackControls`, `ForYouPrefs`, `Settings`, `RequestStage`, `RequestStatus`, `SeasonChoice`, `RequestPanel` |
| api.ts | `hamtaHem`, `hamtaUtforska`, `hamtaPerson`, `hamtaHyllan`, `hamtaSett`, `hamtaHistorik`, `hamtaTitel`, `hamtaMer`, `hamtaInstallningar` | `fetchHome`, `fetchExplore`, `fetchPerson`, `fetchShelf`, `fetchWatched`, `fetchHistory`, `fetchTitle`, `fetchMore`, `fetchSettings` |
| api.ts | `bild`, `titelLank`, `arMobil`, `snabbData`, `snabb` | `image`, `titleLink`, `isMobile`, `quickData`, `quick` |
| api.ts | `TEMAN`, `arTema`, `KALLOR`, `lasKallor`, `kallorKaka` (objektfält `namn`, `beskrivning`, `yta`) | `THEMES`, `isTheme`, `RATING_SOURCES`, `readSources`, `sourcesCookie` (`name`, `description`, `surface`) |
| tabs.ts | `FlikId`, `Flik` (`namn`), `MOBIL_BAS`, `FLIKAR`, `aktivFlik` | `TabId`, `Tab` (`name`), `MOBILE_BASE`, `TABS`, `activeTab` |
| startPage.ts | `KLASSISK_COOKIE`, `mobilStart` | `CLASSIC_COOKIE`, `mobileStart` |
| format.ts | `TIDSZON`, `tolkaUtc`, `narSett`, `dagOchTid`, `nyssSettText`, `avsnittText`, `forlopp`, `kvarText`, `decimal`, `langdText`, `Kalla` (`nyckel`, `namn`, `varde`, `etikett`), `kallor`, `statusText`, `datumText`, `manadRubrik`, `dagRubrik`, `kalenderCeller`, `periodRubrik` | `TIME_ZONE`, `parseUtc`, `whenWatched`, `dayAndTime`, `justWatchedText`, `episodeText`, `progress`, `remainingText`, `decimal`, `runtimeText`, `RatingSource` (`key`, `name`, `value`, `label`), `ratingSources`, `statusText`, `dateText`, `monthHeading`, `dayHeading`, `calendarCells`, `periodHeading` |
| toast.ts | `visaToast`, `dolj` | `showToast`, `hideToast` |
| rating.ts | `sparaBetyg` | `saveRating` |
| requests.ts | `etikett`, `begarFranHog`, `angraBegaran` | `label`, `requestFromStack`, `undoRequest` |
| quickMenu.ts | `iJellyfin`, `chipFor` | `inJellyfin`, `chipFor` |
| explore/trailer.ts | `Kort` (`fil`, `start`, `crop`), `lasKort`, `ljud`, `sattLjud`, `sattLjudknapp`, `spelare`, `Handelser`, `laddaIn`, `spela`, `ager`, `stoppa`, `youtubeSpelare`, `skickaYoutube`, `inbyggdHelskarm`, `helskarm` | `TrailerCard` (`file`, `start`, `crop`), `readCard`, `sound`, `setSound`, `setSoundButton`, `player`, `PlayerEvents`, `load`, `play`, `owns`, `stop`, `youtubePlayer`, `sendYoutube`, `nativeFullscreen`, `fullscreen` |

Komponent-props: `MobileLayout {title, tabBar}`, `PageHeader {title, eyebrow}`, `BackButton {fallback, glass}`, `Poster {card, width, fill}`, `GridPoster {item}`, `StatusIcon {state, percent}`, `RatingSources {ratings, size, max}`, `RatingSourceIcon {source}`, `Placeholder {phase, text}`, `WatchlistButton {type, tmdbId, name, on, variant, class}`, `RequestButton {type, tmdbId, name, status, variant, emptyLabel, waitingLabel, class}`, `RatingButton {mediaType, tmdbId, season, name, current, small, class}`, `Seasons {seasons, tmdbId, name, oldLink}`, `JustWatched {queue}`, `Continue {rows}`, `NewSinceLastVisit {cards}`, `ReadyToWatch {items, alone}`, `ComingSoon {cards}`, `Featured {cards, sound}`, `ForYou {cards, hasSeeds, total, controls, sound, autoplay}`, `Rail {heading, id, cards, subtitle}`.

---

## 6. Gemensamt ordförråd

| Svenska | Engelska |
|---|---|
| affisch | poster |
| affisch utan text | textless poster |
| bakgrund(sbild) | backdrop |
| bild | image |
| betyg (mitt) | rating, my_rating |
| betyg (externa: IMDb, RT) | ratings, external ratings |
| betygskälla, källor (IMDb/Kritiker/Publik) | rating source(s): imdb / rt / audience |
| källor (Sonarr, Radarr, Jellyfin) | sources (modulen), services (i Hem-svaret) |
| betygskö, Nyss sett | rating queue, Just Watched |
| hoppa över | skip |
| säsong / avsnitt | season / episode |
| sänt (avsnitt) | aired |
| film / serie | movie / series |
| titel (verk) | title |
| titelsidan | title page |
| Att se | watchlist (i Att se = in_watchlist) |
| Hyllan | Shelf |
| vägg, rutnät | grid |
| post (i Hyllan) | item |
| Utforska | Explore |
| För dig | For You |
| Utvalt / utvalda | Featured |
| högen | stack |
| ingång (till högen) | entry |
| svep | swipe |
| frö (förslag utgår från) | seed |
| signal, smak | signal, taste |
| motivering ("Eftersom du gav …") | reason |
| liknar | similar to |
| Inte intresserad, bortvald | not interested, dismissed |
| begäran, begära, begärd | request, request, requested |
| hämtas / laddas ner | downloading |
| nedladdad | downloaded |
| väntar (på release) | waiting |
| saknas | missing |
| kö (Radarr/Sonarr) | queue |
| kvalitetsprofil, rotmapp | quality profile, root folder |
| bevakad | monitored |
| förval | defaults |
| Hem | Home |
| Nytt sen sist | New Since Last Visit (`new`) |
| Fortsätt | Continue |
| Redo att se | Ready to Watch (`ready`) |
| Kommer snart | Coming Soon / upcoming |
| premiär | premiere |
| sen sist, förra besöket | last visit |
| ordning | order |
| Historik | History |
| Sett (vy i Historik) | Watched |
| kalender | calendar |
| tidslinje, rad | timeline, row |
| sök, sökrad, träffar | search, search bar, results |
| senaste sökningar | recent searches |
| förslag | suggestions |
| person, yrke, känd för | person, department, known for |
| regissör, regi | director, directors |
| skådespelare | cast |
| Mer (titelsidans nederdel) | More |
| snabbmeny, långtryck | quick menu, long press |
| kort | card |
| ruta | frame (videoyta), box (allmänt) |
| yta (tema) | surface |
| panel, dra-panel | panel, drag panel |
| flik, flikrad | tab, tab bar |
| sidhuvud, överrad | page header, eyebrow |
| tillbaka, reserv | back, fallback |
| knapp, växel | button, toggle |
| etikett | label |
| bricka | badge |
| prick (ny) | dot (new dot) |
| ikon, glyf, ring | icon, glyph, ring |
| stapel, fyllning | bar, fill |
| läge | state (tillstånd) / mode (inställning) |
| steg (begäran) | stage |
| val | choice (en knapp), prefs/settings (sparade val) |
| styrning (högen) | controls |
| takt (Utvalt) | cadence |
| tema | theme |
| Inställningar | Settings |
| trailer, trailerfil | trailer, trailer file |
| spelare | player |
| helskärm | fullscreen |
| bio (helskärmsdialog i Utvalt) | theater |
| ljud | sound |
| autostart | autoplay |
| förvärmning | prewarm |
| beskärning, crop | crop |
| storlek | size |
| nyckel | key |
| hemlighet | secret |
| enhet (push) | device |
| prenumerera / avprenumerera | subscribe / unsubscribe |
| notis | notification |
| toast, Ångra | toast, undo |
| hämta (data) | fetch |
| spara | save |
| visa / dölj | show / hide |
| ta bort | remove |
| återställ | reset |
| städa | clean up |
| berika | enrich |
| gamla Scrob, klassisk | classic Scrob |
| klient (skript i webbläsaren) | client |
| procent (nedladdning) | percent |
| förlopp | progress |
| kvar | left / remaining |
| år, år slut | year, end year |
| datum, tid | date, time |
| längd | runtime |
| omfång (längd eller antal säsonger) | extent |
| översikt, handling | overview |
| fakta, teman | facts, themes |
| genrer | genres |
| antal | count |

---

## 7. Gamla adresser och nycklar som måste fortsätta fungera

### 7.1 Sid-URL:er som omdirigeras (301 eller 308)

Lägg omdirigeringen i `startPage.ts`/middleware-raden eller som små sidor under `pages/m/`. Notiser som redan skickats och bokmärken på hemskärmen pekar på de gamla.

| Gammal | Ny |
|---|---|
| `/m/utforska` | `/m/explore` |
| `/m/hyllan` (även `?visa=att-se`) | `/m/shelf` (`?show=watchlist`) |
| `/m/historik` (`?vy=sett`, `?till=…`) | `/m/history` (`?view=watched`, `?until=…`) |
| `/m/sok` | `/m/search` |
| `/m/installningar` | `/m/settings` |
| `/m/klassisk` | `/m/classic` |
| `/m/titel/film/{id}` | `/m/title/movie/{id}` |
| `/m/titel/serie/{id}` | `/m/title/series/{id}` |
| `/m/titel/{typ}/{id}?varfor=…` | `/m/title/{type}/{id}?reason=…` |
| `/m/titel/{typ}/{id}/mer` | `/m/title/{type}/{id}/more` (bara intern hämtning; omdirigering är valfri) |
| `/mobil.webmanifest` | `/mobile.webmanifest` (valfritt; iOS läser manifestet vid installationen) |

### 7.2 Webhook-alias

`POST /webhooks/mobil-push/{secret}` ska fortsätta ta emot anrop från Radarr och Sonarr och göra exakt samma sak som `POST /webhooks/mobile-push/{secret}`. Hemligheten är densamma (flyttas från `push.hemlig` till `push.secret`, se nedan).

### 7.3 Lagrade nycklar som flyttas en gång

Flytten av preferences görs i backend första gången `preferences["mobile"]` läses (i `_read_mobile`/`_write_mobile`), utan Alembic-migration: finns `preferences["mobil"]` men inte `preferences["mobile"]`, översätt och spara under `"mobile"`, och ta bort `"mobil"`. Webhooken måste hitta användaren även innan flytten skett, så den ska söka på både `["mobile"]["push"]["secret"]` och `["mobil"]["push"]["hemlig"]`.

**`user_settings.preferences["mobil"]` → `["mobile"]`:**

| Gammal nyckel | Ny nyckel | Värden som översätts |
|---|---|---|
| `tema` | `theme` | `biograf` → `cinema` |
| `kallor` | `sources` | `publik` → `audience` |
| `fordig_val` | `for_you_prefs` | `gillar` → `liked`, `undvik` → `avoided`, `fran_ar` → `from_year`, `typ` → `type` (`bada` → `both`, `film` → `movie`, `serie` → `series`), `utvalt_takt` → `featured_cadence` (`dag` → `day`, `vecka` → `week`); genre-id enligt 3.11 |
| `hog_styrning` | `stack_controls` | `bada` → `both`, `svep` → `swipe`, `knappar` → `buttons` |
| `trailer_ljud` | `trailer_sound` | – |
| `hog_autostart` | `stack_autoplay` | – |
| `betyg_hoppa` | `rating_skipped` | `film:` → `movie:`, `sasong:` → `season:` |
| `hem_forra` | `home_previous_visit` | – |
| `hem_senast` | `home_last_visit` | – |
| `begaran` | `request_defaults` | nycklar `film` → `movie`, `serie` → `series`; `profil` → `profile`, `rotmapp` → `root_folder`, `sasonger` → `seasons` (`alla` → `all`, `kommande` → `future`, `valda` → `selected`) |
| `begart` | `requested` | `typ` → `type` (`film` → `movie`, `serie` → `series`); `tmdb`, `tvdb` oförändrade |
| `push.vapid.privat` / `.publik` | `push.vapid.private` / `.public` | – (samma nycklar, annars slutar enheternas prenumerationer fungera) |
| `push.hemlig` | `push.secret` | – (samma hemlighet, annars bryts webhooken i Radarr/Sonarr) |
| `push.enheter` | `push.devices` | – |
| `ej_intresserad` | `not_interested` | `nyckel` → `key` (`film:` → `movie:`, `serie:` → `series:`), `genrer` → `genres` |
| `fordig_signaler` | `for_you_signals` | `nyckel` → `key` (som ovan), `typ` → `type`, `titel` → `title`, `handling` → `action` (`begar` → `request`, `att_se` → `watchlist`, `nej` → `not_interested`), `genrer` → `genres`, `tid` → `time` |
| `fordig_visade` | `for_you_shown` | nycklar `film:` → `movie:`, `serie:` → `series:` |
| `utvalt` | – | tas bort; byggs om vid nästa besök i Utforska (korten har svenska fältnamn) |
| `fordig` | – | tas bort; högen byggs om (nyckeln innehåller gamla värden ändå) |
| `fordig_test`, `fordig_testhog` | – | tas bort |

**Kakor** (flyttas i middleware eller `MobileLayout` vid första sidladdningen; sätt den nya och ta bort den gamla):

| Gammal | Ny | Värden |
|---|---|---|
| `mobil_tema` | `mobile_theme` | `biograf` → `cinema` |
| `mobil_kallor` | `mobile_sources` | `publik` → `audience` (`-` oförändrat) |
| `scrob_klassisk` | `scrob_classic` | – |

**localStorage** (flyttas i klienten första gången, sedan tas den gamla bort):

| Gammal | Ny | Värden |
|---|---|---|
| `mobil:sok:senaste` | `mobile:search:recent` | – |
| `mobil:hyllan` | `mobile:shelf` | fält och värden enligt 4.3 (`sortering` → `sort`, `sortAttse` → `watchlistSort`, `attse` → `watchlistType`, `ejbetyg` → `unratedOnly`; `allt` → `all`, `att-se` → `watchlist`, `alla` → `all`, `film` → `movie`, `serie` → `series`, `sett` → `watched`, `tillagd` → `added`, `ao` → `title`, `betyg` → `rating`, `ar` → `year`, `attse` → `watchlist-added`, `publik` → `audience`) |

**sessionStorage**: inget behöver flyttas (`mobil:scroll:*`, `mobil:inne`, `mobil_oppna_hog`, `mobil_trailer_ljud` gäller bara under besöket).

**På disk**: trailerkatalogen (`data_dir/trailers` eller `MOBILE_TRAILER_DIR`) behåller sina `.mp4`-filer. I `{key}.json` heter fältet `storlek` nu `size`; läsningen ska acceptera `size` och falla tillbaka på `storlek`, eller så tas `.json`-filerna bort så att de mäts om (`prepare` mäter filer som saknar `.json`).

**Service worker**: `sw.js` läser både `title`/`body` och `titel`/`text` i push-nyttolasten tills alla enheter har den nya service workern.
