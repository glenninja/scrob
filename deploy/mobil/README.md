# scrob-mobil på NAS:en

> Den här instansen ersätts av **Glimta** på port 7360. Se [deploy/glimta](../glimta/README.md) för flytten.

Testcontainern för grenen `mobil`. Den kör `ghcr.io/glenninja/scrob:mobil-omnibus` på port **7350**,
bredvid `scrob` (stabil, rörs inte) och `scrob-test` (grenen `glenn`, port 7340).
Avbilden byggs av `.github/workflows/mobil-image.yml` vid varje push till `mobil`.

Appen ligger på `http://10.1.0.10:7350/m`.

## Första gången: kopia av scrob-test

Databasen är en kopia av `scrob-test` (beslut 2026-12-04). Kopian görs med `pg_dump` och kräver varken sudo eller att `scrob-test` stoppas.
Den skriver över databasen i `scrob-mobil`, så kör den bara när du vill börja om från `scrob-test`.
Installera appen först (nästa avsnitt) och kör sedan:

```sh
export DOCKER_CONFIG=/tmp/.dcfg-ro
F=/tmp/scrob-test.dump; umask 077
docker exec scrob-test pg_dump -h 127.0.0.1 -U scrob -d scrob -Fc > $F
docker exec scrob-mobil psql -h 127.0.0.1 -U scrob -d scrob -qc "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
docker exec -i scrob-mobil pg_restore -h 127.0.0.1 -U scrob -d scrob --no-owner --exit-on-error < $F
rm $F
docker restart scrob-mobil
```

Bara databasen behöver kopieras. `/app/backend/data` innehåller bara bildcache.

Inloggningen är densamma som i `scrob-test`, eftersom användarna följer med i kopian.
Den nya `SECRET_KEY` gör bara att man behöver logga in en gång.

Kopian ärver det som `scrob-test` har: integrationernas tokens är tömda och Jellyfin pekar på `disabled.invalid`.
Det betyder att ingen ny tittarhistorik kommer in förrän Jellyfin kopplas på igen.

## Installera via ZimaOS

1. Öppna [zimaos.yml](zimaos.yml) och byt `SECRET_KEY` mot en ny nyckel från `openssl rand -hex 32`. Spara nyckeln i Bitwarden.
2. Gå till **Appar → + → Installera en anpassad app → Importera** i ZimaOS och klistra in filen. Kontrollera porten 7350 och sökvägarna och installera.
3. Kopiera databasen enligt avsnittet ovan. Innan dess är databasen tom och inloggningen ger 401.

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
