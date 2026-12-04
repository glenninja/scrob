# scrob-mobil på NAS:en

Testcontainern för grenen `mobil`. Den kör `ghcr.io/glenninja/scrob:mobil-omnibus` på port **7350**,
bredvid `scrob` (stabil, rörs inte) och `scrob-test` (grenen `glenn`, port 7340).
Avbilden byggs av `.github/workflows/mobil-image.yml` vid varje push till `mobil`.

Appen ligger på `http://10.1.0.10:7350/m`.

## Första gången: kopia av scrob-test

Databasen är en kopia av `scrob-test` (beslut 2026-12-04). Kopian görs innan `scrob-mobil` startar första gången.
`scrob-test` stoppas under tiden som kopieringen pågår, några sekunder.

```sh
# 1. Se var scrob-test har sina data (raderna för /app/backend/data och /app/postgres/data)
docker inspect scrob-test --format '{{range .Mounts}}{{.Source}} -> {{.Destination}}{{println}}{{end}}'

# 2. Kopiera, med sökvägarna från steg 1 i stället för <...>
sudo mkdir -p /DATA/AppData/scrob-mobil
docker stop scrob-test
sudo cp -a <data-sökväg> /DATA/AppData/scrob-mobil/data
sudo cp -a <postgres-sökväg> /DATA/AppData/scrob-mobil/postgres
docker start scrob-test

# 3. Installera appen, se nästa avsnitt
```

Inloggningen är densamma som i `scrob-test`, eftersom användarna följer med i kopian.
Den nya `SECRET_KEY` gör bara att man behöver logga in en gång.

Kopian ärver det som `scrob-test` har: integrationernas tokens är tömda och Jellyfin pekar på `disabled.invalid`.
Det betyder att ingen ny tittarhistorik kommer in förrän Jellyfin kopplas på igen.

## Installera via ZimaOS

1. Gör kopian ovan först. Annars startar appen med en tom databas.
2. Öppna [zimaos.yml](zimaos.yml) och byt `SECRET_KEY` mot en ny nyckel från `openssl rand -hex 32`. Spara nyckeln i Bitwarden.
3. Gå till **Appar → + → Installera en anpassad app → Importera** i ZimaOS och klistra in filen. Kontrollera porten 7350 och sökvägarna och installera.

Det finns också [docker-compose.yml](docker-compose.yml) för den som hellre kör `docker compose` direkt. Där ligger nyckeln i en `.env` bredvid filen.
Välj ett av sätten, inte båda.

## Uppdatera

```sh
docker pull ghcr.io/glenninja/scrob:mobil-omnibus && \
sudo docker compose -f "$(docker inspect scrob-mobil --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}')" up -d
```

Kommandot hittar compose-filen själv, eftersom ZimaOS lägger den under `/var/lib/casaos/apps/<app-id>/`.

## På iPhone

Öppna `/m` i Safari, tryck på Dela och välj **Lägg till på hemskärmen**. Appen öppnas då i helskärm med egen ikon och startskärm.
Pushnotiser (fas 2) kräver HTTPS med giltigt certifikat, så då behövs en egen domän via Caddy.
