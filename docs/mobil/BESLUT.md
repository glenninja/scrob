# Scrob Mobil – beslut

Beslut som tagits under bygget. Kravlistan står i [KRAVLISTA.md](KRAVLISTA.md).

| Datum | Beslut | Varför |
| --- | --- | --- |
| 2026-12-04 | Mobilappen byggs i samma Astro-app under `/m`, med egen layout (`frontend/src/mobil/`) och egna sidor (`frontend/src/pages/m/`). Ny backend läggs i `backend/routers/mobil_*.py`. | Inloggning, `/api/proxy` och `src/lib/api.ts` återanvänds, och konflikterna med upstream blir få. |
| 2026-12-04 | Flikbyten sker med Astros `ClientRouter`, och flikraden ligger kvar mellan sidorna. Scrollläget sparas per flik. | Det ger byten utan sidladdning (Q4) utan något SPA-ramverk. |
| 2026-12-04 | Testcontainern `scrob-mobil` körs på port 7350 med en kopia av databasen från `scrob-test`. | Riktig data att testa Hem mot, utan att röra `scrob` eller `scrob-test`. |
| 2026-12-04 | "Nyss sett" frågar bara om det som setts klart den senaste veckan. | Annars fylls kön av gammal historik som aldrig fått betyg. |
| 2026-12-04 | Biograf använder Instrument Serif i rubriker, och den ligger i appen. Brödtexten använder systemets typsnitt (SF Pro på iPhone). | Inga anrop till Google Fonts. SF är skarpast på iPhone och behöver inte laddas. |
