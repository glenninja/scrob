# Scrob Mobil – beslut

Beslut som tagits under bygget. Kravlistan står i [KRAVLISTA.md](KRAVLISTA.md).

| Datum | Beslut | Varför |
| --- | --- | --- |
| 2026-12-04 | Mobilappen byggs i samma Astro-app under `/m`, med egen layout (`frontend/src/mobil/`) och egna sidor (`frontend/src/pages/m/`). Ny backend läggs i `backend/routers/mobil_*.py`. | Inloggning, `/api/proxy` och `src/lib/api.ts` återanvänds, och konflikterna med upstream blir få. |
| 2026-12-04 | Flikbyten sker med Astros `ClientRouter`, och flikraden ligger kvar mellan sidorna. Scrollläget sparas per flik. | Det ger byten utan sidladdning (Q4) utan något SPA-ramverk. |
| 2026-12-04 | Testcontainern `scrob-mobil` körs på port 7350 med en kopia av databasen från `scrob-test`. | Riktig data att testa Hem mot, utan att röra `scrob` eller `scrob-test`. |
| 2026-12-04 | "Nyss sett" frågar bara om det som setts klart den senaste veckan. | Annars fylls kön av gammal historik som aldrig fått betyg. |
| 2026-12-04 | Biograf använder Instrument Serif i rubriker, och den ligger i appen. Brödtexten använder systemets typsnitt (SF Pro på iPhone). | Inga anrop till Google Fonts. SF är skarpast på iPhone och behöver inte laddas. |
| 2026-12-04 | Fas 2 byggs i två steg. Först Utforska, sök och titelsidan. Begäran (B1–B3) och pushnotisen (N1) kommer i ett eget steg. | `scrob-mobil` når inte Radarr och Sonarr (de ligger bara på nätet `sso`), och push kräver HTTPS med en egen domän. |
| 2026-12-04 | "För dig" bygger på TMDB:s förslag för mina sex senaste titlar med betyg 8 eller mer, med motiveringen "Eftersom du gav X 9". Förslag med färre än 100 röster eller snitt under 6,5 visas inte, och inte heller sådant jag sett eller betygsatt. | Kravet U2 vill ha motivering från mina betyg. Utan gränsen kom okända och svaga titlar med. |
| 2026-12-04 | IMDb och RT på korten i Utforska kommer från cachen. Det som saknas hämtas i bakgrunden, högst 12 titlar per laddning. Bara de utvalda överst väntar på färska värden. | MDBList tillåter 1 000 anrop per dygn, och Utforska ska visas inom 1,5 sekunder (Q3). |
| 2026-12-04 | Sök visar personer först bara när TMDB själv rankar en person högst. Okända namn som råkar matcha visas inte. | Annars hamnade "Aggy Dune" före filmen Dune. |
| 2026-12-04 | Hyllan visar under Allt det jag sett eller har i Jellyfin. Att se är ett eget filter. Filter och sortering sker i telefonen och sparas där. | Hyllan är det jag har; Att se är det jag vill ha. Med allt i ett svar (cirka 850 titlar, 0,13 s) blir filterbyten omedelbara. |
| 2026-12-04 | Fas 3 byggs utan H6, B4, S3 och N2–N3. | De bygger på begäran (Radarr/Sonarr) och push, som väntar. |
| 2026-12-04 | Hem får Nytt i Jellyfin (osett, avsnitt per serie ihop) och Kommer snart (första kommande avsnittet per serie, 60 dagar). Kommer snart läser bara kalenderns cache. | Hem ska aldrig vänta på TMDB; kalendern värms i bakgrunden. |
| 2026-12-04 | Utforska: "Nya serier" är serier med premiär de senaste 90 dagarna, inte "on the air". | On the air gav mest såpor och långkörare (Simpsons, NCIS). Nya säsonger av det jag följer syns redan på Hem. |
| 2026-12-04 | Chips filtrerar raderna i telefonen på TMDB-genrer. "Under 2 timmar" finns inte. | Listorna från TMDB saknar speltid; att hämta den per titel kostar ett anrop per kort. |
| 2026-12-04 | Inte intresserad sparas i user_settings.preferences (mobil.ej_intresserad, högst 500) och flyttar förslag i genrer jag valt bort minst två gånger sist i raderna. | Ger "färre liknande" utan migration och utan att gömma hela genrer. |
| 2026-12-04 | Titelsidans trailer, liknande titlar och "Mer av regissören" hämtas efter att sidan visats. | Sidan ska visas direkt; de tre TMDB-anropen tar runt en halv sekund. |
| 2026-12-04 | Temat sparas i user_settings.preferences (mobil.tema) och kopieras till cookien mobil_tema, som MobilLayout läser. | Sidan ritas i rätt tema direkt från servern, utan att blinka och utan ett extra anrop per sida. |
| 2026-12-04 | Paneler (betyg, snabbmeny) stängs när de dras ner mer än 90 px, eller snabbt. | Q6. Samma gräns som iOS egna paneler ungefär; ett kort drag glider tillbaka. |
| 2026-12-04 | Hem görs om efter Jacobs svar: betygsfrågan alltid överst, sedan Nytt sen sist, Fortsätt, Redo att se och Kommer snart i smart ordning (delen med flest nya saker sedan förra besöket först, annars den ordningen). Inga förslag och ingen statistik på Hem. | Fortsätt med 16 rader gav inget. Man följer oftast 1–2 serier och 0–1 film; Hem ska svara på vad som är nytt och vad jag är mitt i. |
| 2026-12-04 | Fortsätt visar bara det jag sett de senaste 14 dagarna, och påbörjade filmer med tid kvar. Den senaste får ett stort kort. Det som legat still försvinner av sig självt och kommer tillbaka när jag ser något. | Jacobs svar. Tid kvar hämtas direkt från Jellyfins Fortsätt titta, eftersom Scrob bara får den via webhooks, som nästan inte skickas i dag. |
| 2026-12-04 | Nytt sen sist visar det som släppts de senaste 14 dagarna av det jag bevakar i Sonarr och Radarr, med status Laddas ner eller Saknas tills det finns. Utan Sonarr/Radarr: nya avsnitt i Jellyfin av serier jag sett, och filmer ur Att se. Sonarr och Radarr läses bara, med 4 s tidsgräns och en minuts cache. | Jacobs svar. Läsning räcker för Hem; begäran väntar fortfarande. |
| 2026-12-04 | "Nytt" betyder nytt sedan förra besöket på Hem. Besök inom 30 minuter räknas som samma besök. Tiden sparas i preferences (mobil.hem_senast, mobil.hem_forra). | Som Netflix och Apple TV; halvtimmen gör att pricken inte försvinner när man går in på en titel och tillbaka. |
| 2026-12-04 | Att se på Hem blir Redo att se: bara det som finns i Jellyfin. Hela listan finns på Hyllan (länken öppnar Hyllan med Att se vald). Kommer snart visar bara den närmaste veckan. | Jacobs svar. |
