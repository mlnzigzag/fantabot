# Risoluzione problemi

Per prima cosa guarda il log:

```sh
tail -n 100 /home/fantabot/logs/fantabot.log
```

Per più dettagli imposta `LOG_LEVEL=DEBUG` nel `.env` e riavvia il servizio.

## Il servizio non parte

| Messaggio | Causa / soluzione |
|---|---|
| `Manca /home/fantabot/app/.env` | Crea il file: `cp .env.example .env`. |
| `Errore di configurazione: TELEGRAM_TOKEN non impostato` | Compila il token nel `.env`. |
| `Errore di configurazione: ... HH:MM` / `numero intero` | Valore scritto male nel `.env`, es. `MORNING_TIME=7.30` invece di `07:30`. |
| `Fuso orario 'Europe/Rome' non trovato` | `apk add tzdata` oppure `pip install tzdata`. |
| `ModuleNotFoundError: curl_cffi` | Il servizio usa `~/.venv`: `su - fantabot`, `. ~/.venv/bin/activate`, `pip install -r ~/app/requirements.txt`. |
| `rc-service fantabot status` → `crashed` | Lancia a mano per vedere l'errore: `su - fantabot -c 'cd ~/app && ~/.venv/bin/python -m fantabot run'`. |

## SofaScore

| Sintomo | Causa / soluzione |
|---|---|
| `Fonte dati: HTTP 403 su ...` | Cloudflare blocca. 1) `pip install -U curl_cffi` e riavvia. 2) Prova un altro profilo: `SOFASCORE_IMPERSONATE=chrome131`, `edge`, `safari`. 3) Controlla dal browser di casa che il sito funzioni. Vedi [fonte-dati.md](fonte-dati.md#se-sofascore-cambia-o-blocca). |
| `HTTP 429` | Troppe richieste. Il bot rallenta da solo. Se capita spesso, aumenta `POLL_INTERVAL` (es. 3) e `REFRESH_INTERVAL`. |
| `risposta /rounds senza currentRound` | Formato cambiato, oppure stagione finita o non ancora iniziata. Prova `python -m fantabot check`. |
| `impossibile determinare la stagione corrente` | Imposta `SOFASCORE_SEASON_ID` a mano (id dalla risposta di `/unique-tournament/23/seasons`). |
| `curl: (6)` / `(7)` / `(28)` | Rete o DNS del server: `ping www.sofascore.com`. |

A inizio stagione, quando SofaScore pubblica la nuova stagione, il bot la rileva da solo se `SOFASCORE_SEASON_ID` è vuoto. La stagione viene ricontrollata a ogni aggiornamento del calendario (ogni 3 ore), senza riavvii. Se l'avevi impostata a mano, aggiornala.

## Telegram

| Sintomo | Causa / soluzione |
|---|---|
| `Telegram HTTP 401: Unauthorized` | Token sbagliato o revocato. |
| `Telegram HTTP 400: Bad Request: chat not found` | Chat id sbagliato, o bot non presente nel gruppo. |
| `Telegram HTTP 403: Forbidden: bot was kicked` | Il bot è stato rimosso dal gruppo. |
| `Bad Request: group chat was upgraded to a supergroup chat` | Il gruppo è diventato supergruppo e l'id è cambiato. Recupera il nuovo id con `getUpdates` (vedi [configurazione.md](configurazione.md#creare-il-bot-e-trovare-i-chat-id)) e aggiorna `TELEGRAM_CHAT_IDS`. |
| `Bad Request: can't parse entities` | Testo HTML non valido. Non dovrebbe succedere perché i nomi vengono protetti con escape: segnalalo con la riga del log. |

Prova rapida: `python -m fantabot test-telegram`.

Se l'invio fallisce, il messaggio non viene registrato e si ritenta a ogni ciclo, cioè ogni 30 secondi, finché non scade la tolleranza: `NOTIFY_GRACE_MIN` per gli avvisi a orario, 6 ore per i resoconti.

Fanno eccezione gli errori che non si risolvono riprovando: gruppo diventato supergruppo, bot rimosso, chat inesistente. In questi casi il bot smette di scrivere a quella chat fino al prossimo riavvio e manda un solo avviso a `ADMIN_CHAT_ID`, con il nuovo id se Telegram lo indica.

## Messaggi mancanti o inattesi

| Sintomo | Spiegazione |
|---|---|
| Nel log `Messaggio r16:pre120 saltato: scaduto da N minuti` | Il bot era spento o non raggiungeva Telegram all'orario previsto. È voluto: niente countdown in ritardo. |
| Nessun resoconto per partite finite prima dell'avvio | Voluto: il bot manda resoconti solo per le partite che ha visto finire. |
| "Giornata terminata" non arriva | Manca il resoconto di almeno una partita, oppure una partita è ancora in uno stato non finale (es. sospesa). Controlla con `python -m fantabot check`. |
| Autogol sotto la squadra sbagliata | Vedi la nota in [fonte-dati.md](fonte-dati.md#incidenti): va invertito `is_home` per `ownGoal`. |
| Countdown non inviati | Cadrebbero prima di `MORNING_TIME`, oppure `PRE_KICKOFF_OFFSETS` è vuoto. |

## Ispezionare il database

```sh
apk add sqlite
sqlite3 /home/fantabot/data/fantabot.sqlite3
```

```sql
-- partite della giornata 16
SELECT id, datetime(start_ts,'unixepoch','localtime') AS inizio, status, home, away,
       home_score, away_score, datetime(finished_seen_at,'unixepoch','localtime') AS fine_vista
FROM fixtures WHERE round = 16 ORDER BY start_ts;

-- messaggi inviati o saltati di recente
SELECT chat_id, key, status, datetime(at,'unixepoch','localtime') FROM notifications ORDER BY at DESC LIMIT 30;

-- forzare un nuovo invio (es. per una prova): cancella la riga
DELETE FROM notifications WHERE key = 'fx16285120:ft';
```

Modificare il database a bot acceso va bene: ogni operazione è una transazione breve.

## Il bot è vivo?

```sh
rc-service fantabot status
date -d @"$(cat /home/fantabot/data/heartbeat)"   # ultimo ciclo (BusyBox: date -d @TIMESTAMP)
```

Un heartbeat più vecchio di un minuto indica che il ciclo è bloccato: riavvia il servizio e controlla il log.
