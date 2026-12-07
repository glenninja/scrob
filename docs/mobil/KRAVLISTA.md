# Scrob Mobil – kravlista

Den här filen är en kopia av kravlistan i Claude Docs från 4 december 2026:
https://claude.ai/artifact/SJzCw3qCiYVJSadT2gz5gS
Dokumentet i Claude Docs är originalet. Om det ändras, uppdatera den här filen.

## Sammanfattning

Scrob Mobil är ett nytt gränssnitt för Scrob, byggt i grenen `mobil` i glenninja/scrob. Det är gjort för en enda användare på iPhone i Safari och ska ersätta både dagens Scrob-gränssnitt och Seerr. Appen ska göra tre saker bra: **visa vad som är värt att se**, **låta mig begära det till Radarr eller Sonarr** och **låta mig betygsätta det jag sett**. Själva tittandet synkas automatiskt från Jellyfin och Infuse.

**Mål**

- Att öppna Utforska ska kännas som en wow-upplevelse, i nivå med en streamingtjänst.
- Seerr behövs inte längre: jag kan hitta, välja kvalitet och säsonger, begära och få notis när det är nedladdat.
- Att betygsätta något jag sett tar under 5 sekunder.
- Allt fungerar med en tumme på iPhone. Datorn behöver inte stödjas.

**Utanför omfånget**

- Flera användare, profiler, delning och sociala funktioner.
- Layout för dator och surfplatta.
- Att markera något som sett manuellt i det dagliga flödet. Det sköts av synken, med ett undantag för sådant som setts någon annanstans.
- Att godkänna andras önskemål, som i Seerr.

## Användare och användningssituation

Det finns en enda användare, Jacob, och han använder appen till 100 % på iPhone i Safari. Han äger också Jellyfin, Radarr och Sonarr, och ingen annan begär något.

| Situation | Vad jag vill få gjort | Del av appen |
| --- | --- | --- |
| Kvällen, i soffan | Hitta något nytt och populärt att se | Utforska |
| Efter en film eller säsong | Sätta ett betyg på några sekunder | Hem |
| När något låter intressant | Begära det med rätt kvalitet och säsonger | Titelsida, Begäran |
| När något har laddats ner | Få en notis och kunna börja titta | Notiser, Hem |
| Ibland | Bläddra i det jag har eller har sett | Hyllan, Historik |

Den viktigaste anledningen att öppna appen är att utforska. Betygsättning kommer i andra hand.

## Principer för design och upplevelse

Varje skärm ska hålla de här sju principerna. De används för att avgöra frågor som kravlistan inte svarar på.

1. **Tummen först.** Det man gör ofta ligger i skärmens nedre halva. Tryckytor är minst 44 × 44 pt.
2. **Fråga bara det en människa kan svara på.** Sett eller inte sett avgörs av synken. Appen frågar om betyg och om vad jag vill se.
3. **Affischerna bär färgen.** Gränssnittet är lugnt och har en accentfärg per tema, som bara används för den viktigaste handlingen.
4. **Utforska ska kännas som en premiär.** Stora bilder, rörelse med omsorg och tydliga skäl till varför något föreslås.
5. **Status syns alltid.** Varje titel visar om den finns i Jellyfin, är begärd, hämtas eller kan begäras.
6. **Allt går att ångra.** Betyg, begäran, "Inte intresserad" och dolda titlar kan ångras direkt i ett meddelande.
7. **Känns som en app, inte en webbsida.** Ingen hover, ingen inzoomning i fält, ingen sidladdning som blinkar. Övergångar sker i samma vy.

## Informationsarkitektur

Appen har fyra flikar i en flytande menyrad längst ner: **Hem** (startfliken), **Utforska**, **Hyllan** och **Historik**. Alla vägar leder till samma titelsida, och därifrån öppnas begäran och betyg som paneler nerifrån.

```
Flikrad:   Hem (start) · Utforska · Hyllan · Historik
              │            │          │         │
              │         Sök (helskärm)│         │
              └────────────┴────┬─────┴─────────┘
                           Titelsida
                          ┌─────┴─────┐
                   Begäranpanel   Betygspanel
                (Radarr/Sonarr)  (1–10, även via långtryck)
```

Inställningar nås via kontoknappen uppe till höger på varje flik. Sök finns överst i Utforska och öppnas i helskärm.

## Funktionella krav

Det finns 49 krav, och vart och ett har ett ID, en prioritet och en markering om det kräver ny backend. **Måste** ingår i första versionen, **Bör** i nästa och **Kan** när det finns tid. Backend-kolumnen anger om Scrob redan har stödet (Nej), har en del av det (Delvis) eller behöver ny kod (Ja).

### Hem

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| H1 | Kortet "Nyss sett" visas överst när en film eller en hel säsong har synkats utan betyg. Där sätter jag betyg 1–10 direkt eller hoppar över. | Måste | Delvis |
| H2 | "Fortsätt" listar serier med nästa avsnitt och hur långt jag kommit. Jag sveper åt vänster för att dölja en serie. | Måste | Nej |
| H3 | "Att se" visas som en rad affischer. | Måste | Nej |
| H4 | "Nytt i Jellyfin" visar det som senast laddats ner via Radarr och Sonarr. | Bör | Ja |
| H5 | "Kommer snart" visar kommande avsnitt och premiärer för serier jag följer, med veckodag. | Bör | Nej |
| H6 | Pågående begäran visas med status och procent. | Bör | Ja |

### Utforska

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| U1 | Överst ligger en stor bild i full bredd med 3–5 utvalda titlar som går att svepa mellan. Varje titel har bakgrundsbild, titel, motivering, IMDb och RT samt knapparna Begär och Att se. | Måste | Delvis |
| U2 | "För dig" ger förslag från min historik och mina betyg, var och en med motivering, till exempel "Liknar Andor". Det är en hög att svepa igenom (se BESLUT 2026-12-07). | Måste | Klar |
| U3 | Det finns rader för "Populärt just nu" med filmer respektive serier. | Måste | Nej |
| U4 | IMDb- och RT-betyg syns på varje kort i Utforska. | Måste | Nej |
| U5 | Varje affisch visar status: I Jellyfin, Hämtas, Begärd eller ingenting. | Måste | Ja |
| U6 | Sök fungerar på titel och person. Träffarna visar status, och senaste sökningar sparas. | Måste | Delvis |
| U7 | Det finns rader för "Snart på bio" och "Nya serier och säsonger". Det som inte släppts kan begäras i förväg. | Bör | Delvis |
| U8 | Chips för genre och stämning, till exempel Thriller, Komedi och Under 2 timmar, filtrerar raderna. | Bör | Delvis |
| U9 | "Inte intresserad" döljer en titel och ger färre liknande förslag. Det går att ångra. | Bör | Ja |
| U10 | Ett filter gör att bara sådant jag inte har eller inte sett visas. | Bör | Delvis |
| U11 | Med "Fråga Scrob" kan jag beskriva i fritext vad jag är sugen på, och en AI svarar med titlar från min smak. | Kan | Ja |

### Titelsida

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| T1 | Överst ligger bakgrundsbilden hela vägen upp under notchen, med affisch, titel, år, längd och genrer. | Måste | Nej |
| T2 | Sidan visar betyg från IMDb, RT kritiker, RT publik och TMDB samt mitt eget betyg. | Måste | Nej |
| T3 | En fast huvudknapp längst ner ändras efter läget: Begär, Hämtas x %, Spela i Infuse eller Sätt betyg. | Måste | Delvis |
| T4 | För serier visas säsonger med förlopp. Avsnitten bockas av av synken och kan inte ändras här, men det finns en länk "Sett någon annanstans?". | Måste | Nej |
| T5 | Det finns en knapp för Att se. | Måste | Nej |
| T6 | Sidan visar handling, regi, skådespelare och en trailerlänk. | Bör | Nej |
| T7 | Det finns rader för liknande titlar och "Mer av regissören". | Bör | Delvis |

### Begäran (ersätter Seerr)

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| B1 | En panel öppnas nerifrån. För film väljer jag kvalitetsprofil, för serie väljer jag säsonger: alla, vissa eller kommande. | Måste | Ja |
| B2 | Kvalitetsprofiler och rotmappar hämtas från Radarr och Sonarr. Mitt senaste val blir förvalt. | Måste | Ja |
| B3 | Status följer stegen Begärd, Väntar på release, Hämtas (procent och tid kvar) och till sist I Jellyfin. | Måste | Ja |
| B4 | Det går att ta bort en begäran som inte har börjat laddas ner. | Bör | Ja |
| B5 | Ett val gör att det jag lägger i Att se också begärs direkt. | Kan | Ja |

### Betyg

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| R1 | Skalan är 1–10 med hela stjärnor. | Måste | Nej |
| R2 | Betyg sätts på filmer och på säsonger eller hela serier, inte på enskilda avsnitt. | Måste | Delvis |
| R3 | Det jag sett men inte betygsatt samlas i en kö som Hem tar upp en titel i taget. | Måste | Delvis |
| R4 | Betyget kan ändras från titelsidan och från långtrycksmenyn. | Måste | Nej |

### Hyllan

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| Y1 | Hyllan är ett rutnät med små affischer, 4 per rad, utan text under. | Måste | Nej |
| Y2 | Filtren är Allt, Filmer, Serier och Att se. Sorteringen är Senast sedda, Senast tillagda, A–Ö och Mitt betyg. | Måste | Nej |
| Y3 | Mitt betyg visas som en liten bricka på affischen. | Bör | Nej |
| Y4 | Långtryck öppnar en snabbmeny med Betyg, Att se och Öppna. | Bör | Nej |

### Historik

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| D1 | Historiken är en tidslinje grupperad per dag, där avsnitt sedda i rad slås ihop till en rad. | Måste | Nej |
| D2 | En månadskalender visar en affisch för varje dag jag tittat. | Bör | Nej |
| D3 | Statistik visas per månad och år: timmar, antal avsnitt och filmer, och mest sett. | Kan | Nej |
| D4 | Det finns ett årsbokslut i stil med "Wrapped". | Kan | Delvis |

### Notiser

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| N1 | En pushnotis kommer när något jag begärt eller lagt i Att se finns i Jellyfin. Om jag trycker öppnas titeln. | Måste | Ja |
| N2 | En pushnotis kommer när ett nytt avsnitt av en serie jag följer har laddats ner. | Bör | Ja |
| N3 | Varje notistyp kan slås av och på, och det går att ställa in tysta timmar. | Bör | Ja |
| N4 | Om jag vill kan jag få en påminnelse om att betygsätta, högst en gång per kväll. | Kan | Ja |

### Inställningar

| ID | Krav | Prio | Backend |
| --- | --- | --- | --- |
| S1 | Anslutningarna till Jellyfin, MDBList, Radarr, Sonarr och TMDB visas med status och en knapp för att testa dem. | Måste | Delvis |
| S2 | Det går att välja mellan minst tre teman. | Bör | Nej |
| S3 | Det finns standardval för kvalitet och säsonger vid begäran. | Bör | Ja |
| S4 | En knapp startar synk från Jellyfin direkt. | Kan | Delvis |

## Integrationer

Jellyfin, MDBList och TMDB finns redan i Scrob. Radarr, Sonarr, push-notiser och AI är nya och står för det mesta av backend-arbetet.

| System | Används till | Hur | Finns i Scrob |
| --- | --- | --- | --- |
| Jellyfin | Vad jag sett, förlopp, "Nytt i Jellyfin" | Befintlig synk | Ja |
| MDBList | IMDb, RT kritiker, RT publik | Befintlig cache av externa betyg | Ja |
| TMDB | Metadata, bilder, populärt, kommande, liknande, sök | Befintligt API | Ja |
| Radarr | Kvalitetsprofiler, lägga till film, nedladdningsstatus | Radarrs API (v3) med API-nyckel, plus webhook vid import | Nej |
| Sonarr | Kvalitetsprofiler, lägga till serie och säsonger, status | Sonarrs API (v3) med API-nyckel, plus webhook vid import | Nej |
| Push | Notiser när något är nedladdat | Web Push från backend. På iPhone fungerar det bara när appen är tillagd på hemskärmen (iOS 16.4 eller senare). | Nej |
| AI | "Fråga Scrob" och bättre motiveringar | Ett språkmodell-API med egen nyckel. Bara titlar och betyg skickas, aldrig kontouppgifter. | Nej |

Kedjan för notiser ser ut så här: Radarr eller Sonarr skickar en webhook när en fil importerats. Backend matchar den mot min begäran eller min Att se-lista och skickar en pushnotis som öppnar titeln. All ny backend ska ligga i egna filer, som i dagens fork, för att undvika konflikter med upstream.

## Icke-funktionella krav

Appen mäts mot Safari på en riktig iPhone, inte mot en dator med smalt fönster.

| ID | Krav | Prio |
| --- | --- | --- |
| Q1 | Appen fungerar i Safari på iPhone med iOS 17 eller senare och i stående läge. Liggande läge får se enklare ut. | Måste |
| Q2 | Appen kan läggas på hemskärmen och öppnas i helskärm med egen ikon och startskärm. Den respekterar safe areas kring notch och hemindikator. | Måste |
| Q3 | Utforska visar innehåll inom 1,5 sekunder på 4G. Bilder laddas progressivt, och skelettvyer visas medan de laddas. | Måste |
| Q4 | Flikbyte och tillbakagång sker utan synlig sidladdning, och scrollpositionen sparas per flik. | Måste |
| Q5 | Tryckytor är minst 44 pt, textfält har minst 16 px text och ingen effekt bygger på hover. | Måste |
| Q6 | Gester följer fingret: svep, långtryck och paneler som dras ner för att stängas. | Bör |
| Q7 | All text är på svenska. Titlar visas på originalspråk och svensk titel används om den finns. | Måste |
| Q8 | Text har kontrast på minst 4,5:1, och appen fungerar med VoiceOver och större textstorlek. | Bör |
| Q9 | Rörelse respekterar "Minska rörelse" i iOS. | Måste |
| Q10 | Allt byggs i grenen `mobil` i glenninja/scrob, och den stabila Scrob-instansen kan köras parallellt med samma Jellyfin, Radarr och Sonarr. | Måste |
| Q11 | Sidor jag redan besökt kan visas från cache utan nät, med en tydlig markering att de inte är aktuella. | Kan |

### Teman

Appen får tre teman som jag väljer mellan i Inställningar. Alla tre är mörka och skiljer sig i känsla, typsnitt och accentfärg. Ett visuellt exempel av varje tas fram innan bygget börjar.

| Tema | Känsla | Bakgrund | Accent | Typsnitt |
| --- | --- | --- | --- | --- |
| Biograf | Filmisk och personlig, som prototypen | Varm svart | Bärnsten | Serif i rubriker, sans i text |
| Streaming | Glansig och bildtung, som Apple TV-appen | Blåsvart med glaseffekt | Vit | Systemtypsnittet (SF) |
| Scrob | Nära dagens Scrob, men mobilanpassad | Neutral svart | Lila från loggan | Inter |

## Prioritering och faser

Hem byggs först, eftersom det är startfliken och ska formas efter mina behov medan jag använder den. Utforska och begäran kommer direkt efter och gör att Seerr kan stängas av. Varje fas används i vardagen innan nästa påbörjas.

| Fas | Innehåll | Krav | Grind efter fasen |
| --- | --- | --- | --- |
| 0 · Grund | Grenen `mobil`, appskal för hemskärmen, flikrad, navigering utan sidladdning | Q1, Q2, Q4, Q5, Q7, Q9, Q10 | – |
| 1 · Hem | Hem med betygsfrågan, Fortsätt och Att se, formad efter mina behov | H1–H3, R1–R4, S1, Q3 | Hem används dagligen |
| 2 · Utforska och begäran | Utforska, sök, titelsida, begäranpanel, Radarr, Sonarr, pushnotis | U1–U6, T1–T5, B1–B3, N1 | Seerr kan stängas av |
| 3 · Hyllan, Historik, finputs | Hyllan, Historik och Bör-krav: chips, tre teman, gester | Y1–Y4, D1–D2, H4–H6, U7–U10, T6–T7, B4, N2–N3, S2–S3, Q6, Q8 | – |
| 4 · AI och extra | Fråga Scrob, statistik, årsbokslut och övriga Kan-krav | U11, B5, D3–D4, N4, S4, Q11 | – |

Faserna har inga datum än. Varje grind passeras först när jag har använt appen en vecka utan att behöva det gamla verktyget.

## Öppna frågor och risker

Inget hindrar längre att bygget börjar. Grenen och startfliken är bestämda, och resten kan avgöras under arbetet.

**Beslut**

- **En ny gren i glenninja/scrob.** Grenen heter `mobil` och utgår från `main`. Den lever bredvid `glenn`, som fortsätter driva dagens testinstans, och får en egen testavbild.
- **Appen öppnar på Hem.** Hem är också det som byggs först, och den formas efter mina behov medan jag använder den.

**Öppna frågor**

- [ ] **Hur ska Hem och Utforska se ut?** Visuella exempel av båda, i alla tre teman, tas fram i designarbetet.
- [ ] **Kan "Spela i Infuse" öppna rätt titel direkt?** Det måste testas om Infuse kan djuplänkas till ett objekt i Jellyfin. Annars öppnar knappen bara Infuse.
- [ ] **Vilken AI-tjänst och vilken kostnad är okej** för "Fråga Scrob"? Det kan vänta till fas 4.
- [ ] **Nås Radarr och Sonarr från Scrob-containern** på NAS:en? De måste ligga i samma Docker-nätverk eller nås via IP.

**Risker**

| Risk | Konsekvens | Åtgärd |
| --- | --- | --- |
| Pushnotiser kräver hemskärmsapp och HTTPS med giltigt certifikat | N1 fungerar inte via lokal IP | Exponera appen via en egen domän med certifikat, och lägg den på hemskärmen |
| Upstream ändrar Scrobs backend | Integrationen eller synken går sönder vid uppdatering | All ny kod i egna filer och regelbunden synk mot upstream, som i dagens fork |
| Ett helt nytt gränssnitt blir ett stort projekt | Inget blir klart | Bygg i faser och använd fas 1 dagligen innan fas 2 påbörjas |
| Rekommendationer från TMDB känns generiska | Utforska ger ingen wow-känsla | Väg in mina betyg, visa motivering och lägg till AI i fas 4 |
