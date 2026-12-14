# Glimta på NAS:en

Glimta är det nya namnet på Scrob Mobil. Containern `glimta` kör `ghcr.io/glenninja/glimta:latest` på port **7360**,
bredvid `scrob` (stabil, rörs inte) och `scrob-test` (grenen `glenn`, port 7340).
Avbilden byggs av `.github/workflows/mobil-image.yml` vid varje push till `mobil`.

Appen ligger på `http://10.1.0.10:7360/m`.

Under flytten byggs också den gamla avbilden `ghcr.io/glenninja/scrob:mobil-omnibus`, så `scrob-mobil` (port 7350) fungerar som förut
tills du stänger av den. Båda avbilderna innehåller samma kod.

## Flytta från scrob-mobil

Allt som Glimta minns ligger i databasen: inloggningen, betygen, historiken, Att se, tjänsterna och nycklarna för notiser.
Databasen heter fortfarande `scrob` inuti containern. Därför räcker det att kopiera den.

### 1. Installera Glimta

1. Öppna [zimaos.yml](zimaos.yml) och byt `SECRET_KEY` mot en ny nyckel från `openssl rand -hex 32`. Spara nyckeln i Bitwarden.
   Nyckeln används bara till inloggningen, så en ny nyckel gör bara att du loggar in en gång till.
2. Gå till **Appar → + → Installera en anpassad app → Importera** i ZimaOS och klistra in filen. Kontrollera porten 7360 och sökvägarna och installera.

Det finns också [docker-compose.yml](docker-compose.yml) för den som hellre kör `docker compose` direkt. Där ligger nyckeln i en `.env` bredvid filen.
Välj ett av sätten, inte båda.

### 2. Kopiera databasen

Kopian görs med `pg_dump` och kräver varken sudo eller att `scrob-mobil` stoppas.
Den skriver över databasen i `glimta`, så kör den bara när du vill börja om från `scrob-mobil`.

```sh
export DOCKER_CONFIG=/tmp/.dcfg-ro
F=/tmp/glimta.dump; umask 077
docker exec scrob-mobil pg_dump -h 127.0.0.1 -U scrob -d scrob -Fc > $F
docker exec glimta psql -h 127.0.0.1 -U scrob -d scrob -qc "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
docker exec -i glimta pg_restore -h 127.0.0.1 -U scrob -d scrob --no-owner --exit-on-error < $F
rm $F
docker restart glimta
```

Trailrarna som redan har laddats ner kan följa med, men det behövs inte, eftersom de hämtas igen när de behövs:

```sh
sudo cp -a /DATA/AppData/scrob-mobil/data/trailers /DATA/AppData/glimta/data/
```

### 3. Logga in

Öppna `http://10.1.0.10:7360/m` i Safari och logga in med samma användarnamn och lösenord som förut.

### 4. Peka om webhookarna

Adresserna är desamma som förut, utom porten, som blir 7360 i stället för 7350.

- **Jellyfin:** Kontrollpanelen → Tillägg → Webhook. Byt porten i adressen till 7360 och spara.
  Hela adressen finns också under **Inställningar → Tjänster → Jellyfin → Kopiera webhook-adress** i Glimta.
- **Radarr och Sonarr:** Settings → Connect → webhooken för notiser. Byt porten till 7360, tryck på Test och spara.
  Adressen finns också under **Inställningar → Notiser** i Glimta.

Om du når appen via en egen domän i Caddy pekar du i stället domänen mot port 7360. Då ändras inte adresserna.

### 5. På iPhone

1. Ta bort den gamla Scrob-ikonen från hemskärmen.
2. Öppna Glimtas adress i Safari, tryck på Dela och välj **Lägg till på hemskärmen**. Den nya ikonen är ett G.
3. Öppna appen från hemskärmen och slå på notiser igen under **Inställningar → Notiser**.

Notiser kräver HTTPS med giltigt certifikat, alltså en egen domän via Caddy.

### 6. Stäng av scrob-mobil

När allt fungerar i Glimta stoppar du `scrob-mobil` i ZimaOS. Låt mappen `/DATA/AppData/scrob-mobil` ligga kvar ett tag.
När du är säker avinstallerar du appen och tar bort mappen.
Säg till, så tar jag också bort den gamla avbilden ur arbetsflödet.

## Uppdatera

```sh
docker pull ghcr.io/glenninja/glimta:latest && \
sudo docker compose -f "$(docker inspect glimta --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}')" up -d
```

Kommandot hittar compose-filen själv, eftersom ZimaOS lägger den under `/var/lib/casaos/apps/<app-id>/`.

## Om avbilden inte går att hämta

Första gången GitHub skapar paketet `glimta` kan det bli privat. Om `docker pull` svarar `denied` öppnar du
**github.com/glenninja → Packages → glimta → Package settings** och väljer **Change visibility → Public**.
