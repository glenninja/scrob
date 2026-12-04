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

# 3. Lägg compose-filen och .env på plats och starta
sudo cp docker-compose.yml /DATA/AppData/scrob-mobil/docker-compose.yml
echo "SCROB_MOBIL_SECRET_KEY=$(openssl rand -hex 32)" | sudo tee /DATA/AppData/scrob-mobil/.env
sudo chmod 600 /DATA/AppData/scrob-mobil/.env
docker pull ghcr.io/glenninja/scrob:mobil-omnibus
sudo docker compose -f /DATA/AppData/scrob-mobil/docker-compose.yml up -d
```

Inloggningen är densamma som i `scrob-test`, eftersom användarna följer med i kopian.
Den nya `SECRET_KEY` gör bara att man behöver logga in en gång.

Kopian ärver det som `scrob-test` har: integrationernas tokens är tömda och Jellyfin pekar på `disabled.invalid`.
Det betyder att ingen ny tittarhistorik kommer in förrän Jellyfin kopplas på igen.

## Uppdatera

```sh
docker pull ghcr.io/glenninja/scrob:mobil-omnibus && \
sudo docker compose -f /DATA/AppData/scrob-mobil/docker-compose.yml up -d
```

## På iPhone

Öppna `/m` i Safari, tryck på Dela och välj **Lägg till på hemskärmen**. Appen öppnas då i helskärm med egen ikon och startskärm.
Pushnotiser (fas 2) kräver HTTPS med giltigt certifikat, så då behövs en egen domän via Caddy.
