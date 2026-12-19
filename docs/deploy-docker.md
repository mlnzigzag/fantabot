# Deploy con Docker (alternativa)

Il deploy principale è con venv e OpenRC ([deploy-alpine.md](deploy-alpine.md)). Docker è utile per farlo girare su un'altra macchina, o se `curl_cffi` dovesse dare problemi con musl su Alpine. L'immagine usa `python:3.12-slim`, basata su Debian.

## Installare Docker su Alpine

```sh
apk add docker docker-cli-compose
rc-update add docker default
rc-service docker start
```

## Avvio

Nella cartella del repository:

```sh
cp .env.example .env && chmod 600 .env && vi .env
mkdir -p data
docker compose build
docker compose run --rm fantabot python -m fantabot check
docker compose run --rm fantabot python -m fantabot test-telegram
docker compose up -d
docker compose logs -f
```

- `DATA_DIR` è fissato a `/data` nel container e montato su `./data`. Il valore nel `.env` viene ignorato.
- Il container gira come utente non root (uid 10001). Se `./data` non è scrivibile: `chown 10001 data`.
- `restart: unless-stopped` lo riavvia dopo crash e reboot.
- `HEALTHCHECK` segna il container come `unhealthy` se l'heartbeat è più vecchio di 5 minuti (`docker ps`).

## Aggiornare

```sh
docker compose down
# aggiorna i file del repository
docker compose build && docker compose up -d
```

## Replay in Docker

```sh
docker compose run --rm -v "$PWD/tests:/app/tests" fantabot \
  python -m fantabot replay tests/data/round_sample.json
```
