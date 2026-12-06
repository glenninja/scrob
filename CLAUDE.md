# CLAUDE.md – glenninja/scrob (fork, branch `glenn`)

Context for Claude Code. This file exists only in the fork, on `glenn`.
The owner is Jacob (GitHub: glenninja). Write to him in Swedish.

## Hard rules
- **Make changes only in this fork.** Never push to ellite/scrob, open a PR there, or write issues or comments there.
- `main` mirrors upstream ellite/scrob and has no commits of our own. All of our own work goes on **`glenn`** (never name a branch "ahlin").
- Commit as `glenninja <glenninja@users.noreply.github.com>`, for example:
  `git -c user.name="glenninja" -c user.email="glenninja@users.noreply.github.com" commit ...`
- Before every push, `npm run build` and `npm test` must pass in `frontend/` (65 tests today).
- Add no Alembic migrations of our own, because they would conflict with upstream's chain. Store settings in `user_settings.preferences` (JSONB, which upstream does not use) instead.

## Stack
Astro SSR (Node adapter) with Tailwind v4 in `frontend/`, FastAPI, SQLAlchemy and Alembic in `backend/`, and Postgres.
The omnibus image (`Dockerfile.omnibus`) includes an embedded Postgres 17.

## How the fork is built (keep upstream conflicts small)
Our customizations live in fork-only files. Upstream files get only one-line hooks.

| Fork file | Role |
|---|---|
| `frontend/src/styles/glenn.css` | All design passes. Unlayered CSS imported after global.css, so it beats Tailwind. |
| `frontend/src/components/RatingTiles.astro` | Floppy-style rating tiles on title pages (TMDB, IMDb, RT critics, RT audience, your rating) |
| `frontend/src/components/RatingFoot.astro` + `src/lib/glennRatings.ts` | The rating line under posters |
| `frontend/src/components/GlennFootSettings.astro` | Settings → Display: "Ratings under posters", chosen separately for phone and desktop |
| `frontend/src/components/ActiveFilterChips.astro` | Removable filter chips on movies/shows |
| `frontend/src/components/HistorySidebar.astro` | Side panel on History |
| `frontend/src/components/GlennTouch.astro` | Touch: long-press sheet on cards, tap anywhere on a card opens it, the touchstart listener iOS needs for `:active`, back/forward without needless reload (plus scroll restore) |
| `backend/routers/glenn_ratings.py` | `GET /glenn-ratings/map` (cached MDBList values plus `show`) and `GET/PUT /glenn-ratings/foot` (`preferences["glenn_foot"]`) |
| `frontend/public/rating-icons/` | Icons from Floppy (AGPL-3.0, see NOTICE.md) |
| `.github/workflows/glenn-image.yml` | Push to glenn runs the tests, then builds `ghcr.io/glenninja/scrob:glenn-omnibus` (amd64) |

Hooks in upstream files:
- `Base.astro`: `import "../styles/glenn.css"`, plus `import GlennTouch` and `<GlennTouch />` after `</main>`
- `MediaCard.astro`: `<RatingFoot item={item} />`
- `settings.astro`: `<GlennFootSettings />`
- `movies.astro` and `shows.astro`: `<ActiveFilterChips />`
- `HistoryView.astro` (used by /history and the scoped show/season/list history pages): `.glenn-history-layout` plus `<HistorySidebar />`, the panel only on unscoped /history
- `media/[type]/[id].astro`, `show/[id].astro`, `show/tvdb/[id].astro`: `<RatingTiles />`
- `backend/main.py`: `include_router(glenn_ratings.router, prefix="/glenn-ratings")`

glenn.css depends on upstream markup. **Check these selectors after every upstream merge:**
- `[data-card]` and `.aspect-[2/3]`. ActionBar also has `data-card`, so card rules are scoped with `:has(> a > .aspect-[2/3])`.
- CardActionBar: `data-action` (watched/list/collected), `data-state`, `data-watch-pct`, `data-collection-pct`
- `h1.page-title`, `.section-headline`, `main`
- The active tab `a[href^="/collection/"].bg-blue-600`

## Design decisions Jacob has made (follow them)
- **Main use is Safari on iPhone.** Optimize for mobile first.
- Cards are poster-only. On desktop/tablet, action buttons are round overlays in the bottom-right corner; active ones always show, inactive ones only on hover.
- **Phones (A + D):** only small 18 px status icons in the top-right corner, not tappable (a tap opens the title; actions via the long-press sheet). A partly watched show gets a thin green progress bar on the poster's bottom edge instead of a "45 %" badge (`--glenn-watch`, set by GlennTouch.astro).
- My Collection hides the Collected badge (revealed on hover with a mouse only; never on touch). A partly collected show keeps its percentage.
- **Ratings under the poster sit on a plain line with no card or frame** (based on board M, style E1). Missing sources are hidden, your rating shows on the right (★, blue), and the sort source is highlighted. The user picks which sources show in Settings. TMDB fills in when none of the chosen sources has a value.
- **No `:hover` rule may show or hide anything outside `@media (hover: hover) and (pointer: fine)`.** On iOS it turns the first tap into a hover, so a title needs two taps.
- One tap anywhere on a card opens the title. A long press opens a sheet with Watched / Lists / Collection / Open (it clicks the card's own buttons). Badges on the poster stay as status.
- **No text selection on touch** (app feel): `user-select: none` on `html` under `(hover: none)`, form fields re-enabled with `text`. Long press is for the card sheet.
- Touch targets at least 44 px tall (invisible ring around the poster buttons on touch tablets).
- Phones get three columns in card grids. The large page title is hidden on Explore and Collection. Titles wrap to two lines. Form fields are 16px so Safari does not zoom. There is no sticky hover on touch.
- Rating tiles on title pages are inspired by Floppy (dannyvfilms/Floppy) and use its icons.
- Motion: ease-out curves, honor reduced motion, hover only on real pointers.

## Test instance on the NAS (ZimaOS, 10.1.0.10)
- Stable: container `scrob` (bellamy/scrob:latest-omnibus) with external `scrob-db`. **Do not touch it.**
- Test: container `scrob-test`, port 7340, image `ghcr.io/glenninja/scrob:glenn-omnibus`, its own embedded DB (a copy of the stable one).
- Update after a green CI run (`docker restart` is NOT enough):
  `docker pull ghcr.io/glenninja/scrob:glenn-omnibus && sudo docker compose -f /var/lib/casaos/apps/custom__tlqhrrbu/docker-compose.yml up -d`
- The upstream workflow "Branch build" (docker.yml) always fails in the fork and can be ignored or disabled.

## Updating from upstream
1. Fetch upstream: `git remote add upstream https://github.com/ellite/scrob` (read only).
2. Fast-forward `main` to upstream and push it to origin.
3. Merge `main` into `glenn`. On a conflict, keep upstream's change and add our hook back.
4. Check the glenn.css selectors listed above, then run build and tests, then push.
5. If a conflict cannot be solved safely, push nothing and put the work on `glenn-sync-<date>` instead.

## Visual checks locally
- Run `npx astro dev --port <n> --host 127.0.0.1` in `frontend/`. It sometimes fails to start; use a new port and try again.
- A mock backend is needed for logged-in pages. The backend address is `BACKEND_PORT`, and the cookie `token=x` makes you logged in.
  Comments must return `[]` and recommendations `{"results":[]}`.
- Make temporary pages as `src/pages/zz-preview-*.astro` and **delete them before you commit**.
- Take screenshots with Playwright at 390px (`is_mobile`, `has_touch`) and at 1280px.

## Ideas offered but not started (ask first)
- PWA/standalone from the home screen and safe areas (notch, home indicator)
- Filters as a bottom sheet on mobile, and swiping between Explore and My Collection
- "Continue S2E10" button
- Rating feet on JS-rendered cards (Trending, Next Up on Home)
- A `DESIGN.md` for the design rules, and the emilkowalski/skills skills (mobile-native, break-ui, learn-taste)
- A weekly scheduled task that syncs from upstream
