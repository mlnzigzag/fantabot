# Deploy su Alpine Linux (venv + OpenRC)

Struttura sul server:

```
/home/fantabot/
  .venv/          ambiente Python
  app/            codice (questo repository) + .env
  data/           fantabot.sqlite3, heartbeat, replay/
  logs/           fantabot.log
```

Tutti i comandi sono da **root**, salvo dove indicato con `su - fantabot` o "come `fantabot`".

## 1. Pacchetti e utente

Se l'hai già fatto, salta questo passo.

```sh
apk add python3 py3-pip tzdata
adduser -D -s /bin/sh fantabot
install -d -o fantabot -g fantabot /home/fantabot/app /home/fantabot/data /home/fantabot/logs
```

L'utente `fantabot` non ha password: non si può entrare con lui da SSH o login, solo con `su` da root.

## 2. Codice

Dal PC, copia l'archivio sul server:

```sh
scp fantabot.zip root@SERVER:/tmp/
```

Sul server:

```sh
apk add unzip
su - fantabot
cd ~/app
unzip -o /tmp/fantabot.zip -d /tmp/fb && cp -r /tmp/fb/fantabot/. ~/app/ && rm -rf /tmp/fb
ls        # README.md  fantabot/  docs/  deploy/  tests/ ...
```

Con git, al posto dello zip: `git clone <repo> ~/app`.

## 3. Ambiente Python

Sempre come `fantabot`:

```sh
python3 -m venv ~/.venv          # se non esiste già
. ~/.venv/bin/activate
pip install --upgrade pip
pip install -r ~/app/requirements-dev.txt
cd ~/app && python -m pytest -q          # devono passare tutti
```

## 4. Configurazione

```sh
cp .env.example .env
chmod 600 .env
vi .env          # TELEGRAM_TOKEN, TELEGRAM_CHAT_IDS, ADMIN_CHAT_ID
```

Come trovare token e chat id: [configurazione.md](configurazione.md#creare-il-bot-e-trovare-i-chat-id).

Verifiche:

```sh
python -m fantabot check            # SofaScore raggiungibile, giornata corrente
python -m fantabot test-telegram    # messaggio di prova nel gruppo
python -m fantabot replay tests/data/round_sample.json   # prova completa a terminale
exit                                # torna root
```

## 5. Servizio OpenRC

Da root:

```sh
cp /home/fantabot/app/deploy/openrc/fantabot /etc/init.d/fantabot
chmod +x /etc/init.d/fantabot
rc-update add fantabot default
rc-service fantabot start
rc-service fantabot status
tail -f /home/fantabot/logs/fantabot.log
```

Al primo avvio nel log compare:

```
... INFO fantabot: FantaBot 0.2.4 avviato: chat [-100...], ciclo ogni 30s
... INFO fantabot.providers.sofascore: Stagione rilevata automaticamente: 95836
... INFO fantabot.engine: Calendario aggiornato (giornata corrente 16, giornate lette [15, 16, 17])
```

Il servizio:

- gira come `fantabot`, nella cartella `~/app`;
- viene riavviato da `supervise-daemon` 10 secondi dopo un crash;
- parte al boot, dopo la rete;
- non parte se manca `~/app/.env`.

Comandi utili:

```sh
rc-service fantabot restart     # dopo modifiche a .env o al codice
rc-service fantabot stop
rc-status | grep fantabot
```

### Gestire il servizio come `fantabot`

Con `doas` l'utente `fantabot` può avviare, fermare, riavviare e controllare il servizio senza passare da root. Serve anche all'aggiornamento automatico (sezione 9). Da root:

```sh
apk add doas
install -m 0400 /home/fantabot/app/deploy/doas/fantabot.conf /etc/doas.d/fantabot.conf
doas -C /etc/doas.d/fantabot.conf && echo ok
```

Poi, come `fantabot`:

```sh
doas rc-service fantabot restart     # anche start, stop, status
```

Sono permessi solo questi quattro comandi, senza password e con esattamente questi argomenti. Qualsiasi altro comando con `doas` viene rifiutato.

## 6. Rotazione dei log

```sh
apk add logrotate
cp /home/fantabot/app/deploy/logrotate/fantabot /etc/logrotate.d/fantabot
rc-update add crond default && rc-service crond start   # logrotate gira da /etc/periodic/daily
logrotate -d /etc/logrotate.d/fantabot                  # prova a secco
```

La configurazione ruota i log ogni settimana, ne tiene 8 compressi e usa `copytruncate`, così non serve riavviare il servizio.

## 7. Backup

Il database è piccolo (pochi KB per stagione). Per una copia coerente anche a bot acceso:

```sh
apk add sqlite
sqlite3 /home/fantabot/data/fantabot.sqlite3 ".backup '/root/backup/fantabot-$(date +%F).sqlite3'"
```

Perdere il database non è grave. Al riavvio il bot riparte pulito: non rimanda nulla di vecchio, ma potrebbe ripetere un countdown della giornata in corso, se è ancora nella tolleranza.

Va invece salvato il file `.env`, perché contiene il token.

## 8. Monitoraggio

Il bot scrive l'ora corrente in `/home/fantabot/data/heartbeat` a ogni ciclo, cioè ogni 30 secondi. Un controllo semplice da cron:

```sh
# /etc/periodic/15min/fantabot-check  (chmod +x)
#!/bin/sh
f=/home/fantabot/data/heartbeat
[ -n "$(find "$f" -mmin -5 2>/dev/null)" ] || rc-service fantabot restart
```

Con `ADMIN_CHAT_ID` impostato ricevi su Telegram gli avvisi di problemi con la fonte dati.

## 9. Aggiornare il codice

### Automatico

`deploy/update.sh`, lanciato da cron come `fantabot`, controlla ogni 5 minuti se su `origin/main` c'è un commit nuovo. Se c'è:

1. lo scarica, solo se è un fast-forward e non ci sono modifiche locali ai file del repository;
2. reinstalla le dipendenze se `requirements*.txt` è cambiato;
3. lancia i test: se falliscono torna al commit precedente e non riprova quel commit finché non ne arriva uno nuovo;
4. riavvia il servizio con `doas rc-service fantabot restart`.

Al riavvio il bot manda a `ADMIN_CHAT_ID` "Aggiornato da 0.2.0 a 0.2.1". Gli aggiornamenti scartati e i riavvii falliti arrivano allo stesso modo. Se un aggiornamento cambia `deploy/openrc/`, `deploy/doas/` o `deploy/logrotate/`, arriva un avviso: quei file sono installati in `/etc` e vanno ricopiati a mano da root (sezioni 5 e 6). Il registro completo è in `~/logs/update.log`.

Prerequisiti:

- `doas` configurato (sezione 5);
- `git fetch` funzionante come `fantabot` senza interazione: chiave SSH senza passphrase o repository pubblico;
- `crond` attivo (sezione 6).

Installazione, come `fantabot`:

```sh
chmod +x ~/app/deploy/update.sh
~/app/deploy/update.sh; echo "exit $?"; tail ~/logs/update.log     # prova a mano
( crontab -l 2>/dev/null | grep -v deploy/update.sh; echo "*/5 * * * * /home/fantabot/app/deploy/update.sh" ) | crontab -
crontab -l
```

Per sospendere gli aggiornamenti, togli la riga con `crontab -e`. Per riprovare un commit scartato, cancella `~/data/update-failed`.

### Manuale

Come `fantabot`:

```sh
cd ~/app && git pull --ff-only
. ~/.venv/bin/activate && pip install -r requirements-dev.txt && python -m pytest -q
doas rc-service fantabot restart
```

Lo `.env` non viene toccato, perché non è nel repository. Il database è compatibile tra versioni: le tabelle mancanti vengono create all'avvio.

## 10. Disinstallare

```sh
rc-service fantabot stop
rc-update del fantabot default
rm /etc/init.d/fantabot /etc/logrotate.d/fantabot
deluser --remove-home fantabot
```
