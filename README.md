# FantaBot

Bot Telegram per gruppi di fantacalcio: segue la giornata di **Serie A** e avvisa il gruppo.

| Quando | Messaggio |
|---|---|
| Mattino del giorno della prima partita (07:30) | 📅 la giornata inizia oggi, con la prima partita, l'orario e gli indisponibili (squalificati e infortunati) per squadra |
| 2 ore, 1 ora, 35 minuti prima | ⏰ countdown al primo calcio d'inizio |
| Appena pubblicate, se prima del termine invio formazioni (30 minuti prima della prima partita) | 📋 formazioni ufficiali |
| Primo calcio d'inizio | 🟢 giornata iniziata |
| Fine di ogni partita (+7 minuti) | 🏁 risultato, marcatori con assist, rigori sbagliati, cartellini, cambi |
| Fine dell'ultima partita | 🏁 giornata terminata: risultati, top e flop per fantavoto (voto SofaScore + bonus/malus), partite da recuperare |
| Fine giornata, in privato all'admin | 📊 riepilogo di servizio: messaggi, uso di LiveScore, errori, aggiornamenti |

Con una chiave YouTube, i link agli **highlights ufficiali** (Lega Serie A, Sky Sport, DAZN) vengono aggiunti ai messaggi già inviati appena il video esce: in fondo al resoconto e come icona 🎬 accanto al risultato nella fine giornata. Vedi [docs/configurazione.md](docs/configurazione.md#highlights-su-youtube).

In fondo a ogni messaggio una riga in monospace dice da quale fonte arrivano i dati (`Fonte: SofaScore` o `Fonte: LiveScore`).

Orari e intervalli sono configurabili. Esempi completi in [docs/messaggi.md](docs/messaggi.md).

Il bot invia soltanto: non legge messaggi né risponde a comandi. Basta aggiungerlo al gruppo.

## Come funziona, in breve

- **Dati**: API JSON di SofaScore, interrogata con `curl_cffi`, che si presenta come Chrome anche a livello TLS (curl e httpx vengono bloccati con un 403). Se SofaScore non risponde, il bot passa da solo a **LiveScore** e torna a SofaScore appena possibile, senza messaggi doppi.
- **Ciclo**: ogni 30 secondi il bot decide cosa fare. Rilegge il calendario ogni 3 ore e controlla le partite solo da 100 minuti dopo il calcio d'inizio fino al fischio finale. In una giornata servono poche decine di richieste.
- **Stato**: in SQLite. Ogni messaggio è registrato per chat, quindi dopo un riavvio non ci sono doppioni. Gli avvisi a orario scaduti mentre il bot era spento vengono saltati invece che inviati in ritardo.
- **Multigruppo**: basta elencare più chat id in `TELEGRAM_CHAT_IDS`.

Dettagli in [docs/architettura.md](docs/architettura.md).

## Avvio rapido (sviluppo)

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # compila TELEGRAM_TOKEN e TELEGRAM_CHAT_IDS

python -m pytest                 # test (non serve rete)
python -m fantabot replay tests/data/round_sample.json   # una giornata simulata in pochi secondi
python -m fantabot check         # verifica SofaScore: giornata corrente e successiva
python -m fantabot test-telegram # messaggio di prova nel gruppo
python -m fantabot run           # avvio
```

## Comandi

| Comando | Cosa fa |
|---|---|
| `run` | avvia il bot (è il comando del servizio) |
| `check [--source livescore]` | interroga la fonte e mostra le partite della giornata corrente e della successiva |
| `test-telegram` | invia un messaggio di prova a tutte le chat configurate (e all'admin) |
| `notify-admin TESTO` | invia un avviso a `ADMIN_CHAT_ID` (usato dall'aggiornamento automatico) |
| `preview ID [--round N] [--source livescore]` | stampa il resoconto di una partita reale senza inviarlo |
| `preview-round [--round N] [--source livescore]` | stampa indisponibili, formazioni ufficiali già uscite e fine giornata con top e flop, senza inviarli |
| `repost-round [--round N] [--dry-run]` | rimanda a `ADMIN_CHAT_ID` la fine dell'ultima giornata, con top e flop, link ai resoconti e highlights (`--dry-run` stampa soltanto) |
| `highlights-check` | verifica chiave e canali YouTube e mostra i video trovati per l'ultima giornata |
| `record N` | salva la giornata N (partite, incidenti e formazioni) in `DATA_DIR/replay/` |
| `replay FILE [--telegram] [--speed X]` | riproduce una giornata salvata con orologio simulato |

Opzione globale: `--env PERCORSO` per usare un file di configurazione diverso da `.env`.

## Documentazione

- [docs/architettura.md](docs/architettura.md): componenti, ciclo, regole di invio, casi limite
- [docs/configurazione.md](docs/configurazione.md): tutti i parametri, come trovare token e chat id
- [docs/fonte-dati.md](docs/fonte-dati.md): endpoint SofaScore, mappatura dei campi, come aggiungere un'altra fonte
- [docs/deploy-alpine.md](docs/deploy-alpine.md): installazione su Alpine con venv e OpenRC, log, backup, aggiornamento automatico
- [docs/deploy-docker.md](docs/deploy-docker.md): alternativa con Docker
- [docs/replay-e-test.md](docs/replay-e-test.md): test automatici e prove con giornate registrate
- [docs/messaggi.md](docs/messaggi.md): esempi di tutti i messaggi
- [docs/troubleshooting.md](docs/troubleshooting.md): problemi comuni

## Struttura

```
fantabot/
  __main__.py          riga di comando
  config.py            lettura .env
  highlights.py        video su YouTube: client e abbinamento alle partite
  engine.py            logica: aggiornamento, controllo partite, invio messaggi
  db.py                SQLite
  formatter.py         testi dei messaggi
  notifier.py          Telegram / console
  clock.py             orologio reale e simulato
  models.py            Fixture, Incident
  providers/
    base.py            interfaccia della fonte dati
    sofascore.py       SofaScore + parsing
    livescore.py       LiveScore + parsing (riserva)
    fallback.py        passaggio automatico alla riserva, abbinamento degli id
    replay.py          fonte simulata da file registrato
tests/                 pytest + dati campione
deploy/openrc/         servizio OpenRC
deploy/doas/           permessi per gestire il servizio come utente fantabot
deploy/update.sh       aggiornamento automatico da origin/main (cron)
deploy/logrotate/      rotazione log
Dockerfile, docker-compose.yml
```

## Avvertenza sulla fonte dati

L'API di SofaScore non è pubblica né documentata. Può cambiare senza preavviso o bloccare le richieste. Il bot è costruito per accorgersene: passa a LiveScore, ti avvisa (`ADMIN_CHAT_ID`) e la fonte si può sostituire senza toccare il resto (vedi [docs/fonte-dati.md](docs/fonte-dati.md)). L'uso è per un gruppo privato e con poche richieste.
