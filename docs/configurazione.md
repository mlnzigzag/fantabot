# Configurazione

La configurazione si legge dal file `.env` nella cartella da cui si avvia il bot (`/home/fantabot/app` nel servizio) e dalle variabili d'ambiente. **Le variabili d'ambiente prevalgono sul file.** Si può indicare un altro file con `python -m fantabot --env /percorso/file run`.

Partire da `.env.example`.

## Telegram

| Variabile | Default | Descrizione |
|---|---|---|
| `TELEGRAM_TOKEN` | — (obbligatorio per `run`) | Token del bot da @BotFather. |
| `TELEGRAM_CHAT_IDS` | — (obbligatorio per `run`) | Id dei gruppi, separati da virgola. Quelli dei gruppi sono negativi, es. `-1001234567890`. |
| `ADMIN_CHAT_ID` | vuoto | Chat (di solito la tua chat privata con il bot) che riceve gli avvisi di malfunzionamento della fonte dati. Vuoto = nessun avviso. |

### Creare il bot e trovare i chat id

1. Su Telegram, scrivi a **@BotFather** → `/newbot` → scegli nome e username → copia il token in `TELEGRAM_TOKEN`.
2. Aggiungi il bot al gruppo di fantacalcio. Non servono permessi da amministratore.
3. Nel gruppo, scrivi un comando rivolto al bot, ad esempio `/start@NomeDelTuoBot`. Con la privacy mode attiva, che è il default, il bot vede solo i comandi a lui diretti.
4. Dal VPS:
   ```sh
   read -s TOKEN    # incolla il token
   curl -s "https://api.telegram.org/bot$TOKEN/getUpdates" | jq '.result[].message.chat | {id, title, type}'
   ```
   L'`id` con `type: "supergroup"` o `"group"` va in `TELEGRAM_CHAT_IDS`.
5. Per `ADMIN_CHAT_ID`: scrivi `/start` al bot in privato, rilancia `getUpdates` e prendi l'`id` con `type: "private"`.
6. Verifica: `python -m fantabot test-telegram`.

Se `getUpdates` restituisce un risultato vuoto, scrivi di nuovo il comando nel gruppo e riprova: gli update restano disponibili solo per 24 ore.

## Generale

| Variabile | Default | Descrizione |
|---|---|---|
| `TZ` | `Europe/Rome` | Fuso orario per gli orari dei messaggi e per `MORNING_TIME`. Richiede `tzdata`, già incluso nei requisiti. |
| `DATA_DIR` | `data` | Cartella per database, heartbeat e giornate registrate. In produzione: `/home/fantabot/data`. |
| `DB_PATH` | `DATA_DIR/fantabot.sqlite3` | Percorso del database SQLite. |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR`. |
| `TICK_SECONDS` | `30` | Ogni quanti secondi il bot fa un ciclo (minimo 5). Non influisce sul numero di richieste a SofaScore. |

## Fonte dati

| Variabile | Default | Descrizione |
|---|---|---|
| `SOFASCORE_TOURNAMENT_ID` | `23` | Id del torneo su SofaScore. 23 = Serie A. |
| `SOFASCORE_SEASON_ID` | vuoto | Vuoto = prima stagione dell'elenco, cioè la corrente (26/27 = `95836`), ricontrollata a ogni aggiornamento del calendario: il passaggio alla stagione nuova è automatico. Va impostato solo per forzarne una. |
| `SOFASCORE_IMPERSONATE` | `chrome` | Profilo browser imitato da `curl_cffi`. `chrome` usa l'ultima versione supportata dalla libreria installata. Si aggiorna con `pip install -U curl_cffi`. |
| `HTTP_TIMEOUT` | `20` | Secondi per richiesta, verso SofaScore, LiveScore e Telegram. |
| `FALLBACK_SOURCE` | `livescore` | Fonte di riserva quando SofaScore non risponde. `none` = nessuna riserva. Vedi [fonte-dati.md](fonte-dati.md#fonte-di-riserva-livescore). |
| `LIVESCORE_COMPETITION` | `italy/serie-a` | Torneo su LiveScore, nel formato `paese/torneo` dell'URL. |

## Avvisi prima della giornata

| Variabile | Default | Descrizione |
|---|---|---|
| `MORNING_TIME` | `07:30` | Ora del messaggio del mattino, nel giorno della prima partita. |
| `PRE_KICKOFF_OFFSETS` | `120,60,35` | Minuti prima del primo calcio d'inizio. Ordine indifferente, duplicati ignorati. Vuoto = nessun countdown. |
| `NOTIFY_GRACE_MIN` | `15` | Un avviso a orario scaduto da più di questi minuti viene saltato. Vale per mattino, countdown e inizio giornata. |

Un countdown che cadrebbe prima di `MORNING_TIME` non viene inviato.

## Fine partita e controllo

| Variabile | Default | Descrizione |
|---|---|---|
| `FT_PUBLISH_DELAY` | `7` | Minuti di attesa dopo il fischio finale. Nei primi minuti SofaScore corregge spesso marcatori e assist. |
| `POLL_INTERVAL` | `2` | Minuti tra un controllo e l'altro delle partite in corso. |
| `POLL_START_AFTER` | `100` | Minuti dopo il calcio d'inizio da cui iniziare i controlli. Una partita dura circa 110–115 minuti. |
| `REFRESH_INTERVAL` | `180` | Minuti tra un aggiornamento del calendario e l'altro (minimo 5). |
| `RECOVERY_DAYS` | `4` | Partite fissate oltre questi giorni dal primo calcio d'inizio della giornata sono trattate come recuperi: non bloccano la fine giornata. |

Il resoconto arriva quindi tra `FT_PUBLISH_DELAY` e `FT_PUBLISH_DELAY + POLL_INTERVAL` minuti dopo il fischio finale.

**Richieste a SofaScore**, ordine di grandezza per un giorno con 4 fasce orarie: 8 per gli aggiornamenti del calendario, 4–6 controlli per fascia e 1 richiesta di incidenti per partita. In tutto 30–40 richieste al giorno, più quelle per formazioni, indisponibili (1 per partita al mattino) e top e flop (2 per partita a fine giornata).

## Contenuto dei messaggi

| Variabile | Default | Descrizione |
|---|---|---|
| `SHOW_SUBSTITUTIONS` | `true` | Mostra il riquadro dei cambi. |
| `SHOW_STAFF_CARDS` | `false` | Mostra i cartellini ad allenatori e staff, segnati con "(all.)". |
| `PLAYER_NAMES` | `short` | `short` → "N. Zaniolo", `full` → "Nicolò Zaniolo". |
| `SHOW_SOURCE` | `true` | Riga in monospace in fondo ai messaggi con la fonte dei dati: `Fonte: SofaScore` o `Fonte: LiveScore`. |
| `SHOW_ABSENTEES` | `true` | Squalificati e infortunati per squadra nel messaggio del mattino. |

## Formazioni ufficiali

| Variabile | Default | Descrizione |
|---|---|---|
| `SHOW_LINEUPS` | `true` | Invia le formazioni ufficiali, un messaggio per partita. |
| `LINEUPS_DEADLINE` | `30` | Termine invio formazioni, in minuti prima della **prima** partita della giornata. Si inviano solo le formazioni pubblicate prima del termine: in pratica quelle delle partite d'apertura. |

Le formazioni escono circa 60 minuti prima di ogni partita. Il bot le controlla ogni 3 minuti, da 90 minuti prima del calcio d'inizio fino al termine: 10–15 richieste per partita d'apertura.

## Top e flop

| Variabile | Default | Descrizione |
|---|---|---|
| `TOP_FLOP_COUNT` | `3` | Giocatori per lista nel messaggio di fine giornata. `0` disattiva. |
| `BONUS_MALUS` | vuoto | Valori dei bonus/malus da cambiare, es. `gol=3,assist=0.5`. Le voci non indicate restano al default. |

La classifica è per **fantavoto** = voto SofaScore arrotondato al mezzo punto (8,8 → 9, 8,2 → 8, 9,3 → 9,5) + bonus/malus. Default:

| Voce | Valore | Note |
|---|---|---|
| `gol` | +3 | anche su rigore |
| `assist` | +1 | |
| `ammonizione` | −0.5 | |
| `espulsione` | −1 | rosso diretto o doppio giallo; assorbe l'ammonizione |
| `autogol` | −2 | |
| `rigore_sbagliato` | −3 | |
| `rigore_parato` | +3 | al portiere |
| `gol_subito` | −1 | al portiere, per ogni gol subito mentre era in campo |
| `porta_inviolata` | +1 | al portiere rimasto in campo tutta la partita senza subire gol |

Entrano in classifica solo i giocatori con un voto SofaScore (SofaScore non vota chi gioca pochi minuti). LiveScore non ha voti: se a fine giornata SofaScore non risponde, il bot aspetta fino a 30 minuti e poi manda la fine giornata senza top e flop. Servono 2 richieste per partita.

## Highlights su YouTube

| Variabile | Default | Descrizione |
|---|---|---|
| `YOUTUBE_API_KEY` | vuoto | Chiave della YouTube Data API v3. Vuota = highlights disattivati. |
| `YOUTUBE_CHANNELS` | `@skysport,@daznit` | Canali in cui cercare, in ordine di preferenza: handle `@...` o id `UC...`. I video bloccati in Italia vengono scartati: per questo il canale della Lega (`@seriea`) non è tra i default. |
| `HIGHLIGHTS_INTERVAL` | `10` | Minuti tra una ricerca e l'altra (minimo 5). Si cerca solo se manca il video di una partita finita. |
| `HIGHLIGHTS_HOURS` | `48` | Ore dal calcio d'inizio dopo le quali si smette di cercare. |

Come creare la chiave (gratuita):

1. [console.cloud.google.com](https://console.cloud.google.com): nuovo progetto, es. `fantabot`.
2. **API e servizi → Libreria → YouTube Data API v3 → Abilita**.
3. **API e servizi → Credenziali → Crea credenziali → Chiave API**; in *Restrizioni API* lascia solo YouTube Data API v3.
4. Metti la chiave nel `.env` del server, riavvia il servizio e controlla con `python -m fantabot highlights-check`.

La quota gratuita è di 10.000 unità al giorno. Ogni ricerca costa di norma 1 unità per canale: con i valori di default si resta sotto le 500 al giorno.

## Admin

| Variabile | Default | Descrizione |
|---|---|---|
| `ADMIN_SUMMARY` | `true` | A fine giornata manda a `ADMIN_CHAT_ID` un riepilogo di servizio dall'ultimo riepilogo: messaggi inviati, uso di LiveScore, errori della fonte e di Telegram, chat non raggiungibili, aggiornamenti, riavvii. |

## Modifiche a caldo

Il bot legge la configurazione solo all'avvio. Dopo una modifica al `.env`:

```sh
rc-service fantabot restart
```

Il riavvio è sicuro: nessun messaggio viene ripetuto.
