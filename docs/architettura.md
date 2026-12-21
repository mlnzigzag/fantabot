# Architettura

## Componenti

```
            ┌──────────────┐   current_round / round_fixtures / incidents
            │   Provider   │◄────────────────────────────────────────┐
            │ (SofaScore,  │                                         │
            │  Replay)     │                                         │
            └──────────────┘                                         │
                                                                     │
 RealClock / SimClock ──► Engine.tick() ──► DB (SQLite) ◄────────────┤
                             │                                       │
                             ├──► formatter ──► Notifier (Telegram / console)
                             └──► heartbeat (DATA_DIR/heartbeat)
```

| Modulo | Ruolo |
|---|---|
| `engine.py` | Tutta la logica. Un metodo `tick()` richiamato ogni `TICK_SECONDS`. |
| `providers/` | Fonti dati. Restituiscono `Fixture` e `Incident` (in `models.py`), indipendenti dalla fonte. |
| `db.py` | Partite viste, messaggi inviati, chat, meta. |
| `formatter.py` | Testi HTML per Telegram. Nessuna logica di invio. |
| `notifier.py` | `TelegramNotifier` (Bot API `sendMessage`) e `ConsoleNotifier` (replay). |
| `clock.py` | `RealClock` in produzione, `SimClock` per replay e test: l'engine non usa mai `time.time()` direttamente. |

## Il ciclo (`Engine.tick`)

Ogni tick fa tre cose, in quest'ordine.

### 1. Aggiornamento calendario (`_maybe_refresh`)

Ogni `REFRESH_INTERVAL` minuti (default 180):

1. chiede alla fonte la **giornata corrente** `N`;
2. legge le partite delle giornate `N-1`, `N`, `N+1` e di tutte le giornate degli ultimi 60 giorni che hanno ancora partite non finite (rinviate, recuperi);
3. le salva nel DB (`upsert_fixture`).

L'istante dell'ultimo aggiornamento è in `meta.last_refresh`, quindi sopravvive ai riavvii.

### 2. Controllo partite in corso (`_maybe_poll`)

Ogni `POLL_INTERVAL` minuti (default 2), **solo se** esiste almeno una partita:

- iniziata da almeno `POLL_START_AFTER` minuti (default 100),
- iniziata da meno di 24 ore,
- non finita e non rinviata.

In quel caso rilegge le giornate di quelle partite: una sola richiesta restituisce lo stato di tutte le 10 partite di una giornata. Fuori dalle finestre di gioco il bot non fa richieste, se non l'aggiornamento periodico del calendario.

**Rilevamento fine partita.** Quando una partita già nota passa a `finished`, il DB registra `finished_seen_at = adesso`. Se invece la partita è già finita la prima volta che il bot la vede (primo avvio, giornate vecchie), `finished_seen_at` resta vuoto: così il bot non manda resoconti di partite giocate prima della sua accensione.

### 3. Invio messaggi (`_process`)

Per ogni giornata con partite tra 7 giorni fa e 2 giorni da oggi, il bot costruisce un `RoundPlan`:

- **primo calcio d'inizio**: il più presto tra le partite non rinviate;
- **regular**: partite giocabili entro `RECOVERY_DAYS` (default 4) dal primo calcio d'inizio, cioè il weekend della giornata;
- **deferred**: rinviate, annullate, o recuperi fissati più avanti.

Poi calcola i messaggi dovuti e il loro orario.

| Chiave | Orario | Tolleranza |
|---|---|---|
| `{S}/r{N}:morning` | `MORNING_TIME` del giorno del primo calcio d'inizio | `NOTIFY_GRACE_MIN` |
| `{S}/r{N}:pre{M}` | primo calcio d'inizio − M minuti, per ogni M in `PRE_KICKOFF_OFFSETS` | `NOTIFY_GRACE_MIN` |
| `{S}/r{N}:kickoff` | primo calcio d'inizio | `NOTIFY_GRACE_MIN` |
| `fx{ID}:ft` | `finished_seen_at` + `FT_PUBLISH_DELAY` | 6 ore |
| `{S}/r{N}:lu{ID}` | formazioni ufficiali appena pubblicate, solo prima del termine (`LINEUPS_DEADLINE` minuti prima del primo calcio d'inizio) | — |
| `{S}/r{N}:end` | quando tutte le partite *regular* sono finite e i loro resoconti sono usciti | — |
| `{S}/r{N}:admin` | subito dopo `end`, solo alla chat `ADMIN_CHAT_ID` | — |

`{S}` è l'anno d'inizio della stagione (2026 per la 26/27; il cambio è il 1° luglio). Senza la stagione nella chiave, la 1ª giornata di una stagione nuova risulterebbe già notificata da quella precedente. Per lo stesso motivo una giornata considera solo le partite della propria stagione. Le chiavi registrate fino alla 0.2.1 (`r{N}:...`) vengono convertite all'avvio.

### Regole di invio (`_dispatch`)

- Ogni messaggio ha una **chiave** e viene registrato in `notifications` per **ogni chat**, con stato `sent` o `skipped`. Un messaggio registrato non si ripete mai.
- Prima dell'orario dovuto non succede nulla.
- Se l'orario è passato da più della tolleranza (bot spento, server riavviato), il messaggio viene **saltato** e registrato come `skipped`. Un "mancano 2 ore" arrivato con 3 ore di ritardo confonderebbe solo.
- Il resoconto di fine partita ha una tolleranza di 6 ore: è meglio riceverlo in ritardo che non riceverlo.
- Se Telegram non risponde, il messaggio non viene registrato e si riprova al tick successivo.
- Un countdown che cadrebbe prima del messaggio del mattino (es. −14 ore) non viene inviato.

### Fine giornata

`{S}/r{N}:end` parte quando:

1. tutte le partite *regular* sono `finished`;
2. per ogni partita con fine rilevata, il resoconto è già stato inviato o saltato;
3. per quella chat almeno un resoconto è stato davvero **inviato**. Se il bot non ha seguito nessuna partita (primo avvio a giornata conclusa), la fine giornata viene saltata.

Il messaggio riporta i risultati, top e flop per fantavoto e l'elenco **Da recuperare**: partite rinviate o annullate, e recuperi con data.

Top e flop vogliono voti e incidenti della stessa fonte, perché i giocatori si abbinano per nome (`fantavoto.py`). Se i voti mancano (SofaScore giù, LiveScore non li ha) il bot riprova ogni 5 minuti; passati 30 minuti dall'ultimo resoconto manda la fine giornata senza top e flop.

Subito dopo la fine giornata parte il riepilogo per l'admin, costruito dalla tabella `events`: avvii, aggiornamenti, uso della riserva, errori della fonte e di Telegram, chat non raggiungibili. Copre il periodo dal riepilogo precedente.

Il testo della fine giornata è composto per ogni chat: ogni risultato è un link al resoconto della partita in quella chat (`https://t.me/c/...`), costruito dal `message_id` che Telegram restituisce all'invio e che il bot salva in `notifications.msg_id`. Telegram dà questi link solo per supergruppi e canali.

### Highlights (`highlights.py`)

Con `YOUTUBE_API_KEY`, ogni `HIGHLIGHTS_INTERVAL` minuti il bot legge gli ultimi caricamenti dei canali configurati e cerca le partite finite nelle ultime `HIGHLIGHTS_HOURS` ore che non hanno ancora un video. Un video è valido se è uscito dopo il calcio d'inizio, il titolo contiene "highlights" o "sintesi", la squadra di casa precede subito quella in trasferta e il risultato, se c'è, è quello giusto. Un video bloccato in Italia (`regionRestriction`) viene scartato. Sono esclusi Primavera, femminile e short.

Il video finisce nella tabella `highlights`; poi il bot modifica (`editMessageText`) il resoconto e la fine giornata già inviati, partendo dal testo salvato in `notifications.text`. I messaggi inviati prima della 0.4.0 non hanno il testo salvato e non vengono modificati. Una modifica fallita si riprova al controllo successivo, tranne se il messaggio è stato cancellato. I messaggi che escono dopo il video lo contengono già. Un errore di YouTube non blocca gli altri messaggi.

### Riga della fonte

Ogni messaggio finisce con `Fonte: SofaScore` o `Fonte: LiveScore` in monospace: la fonte dell'ultima risposta usata per comporlo (incidenti per i resoconti, formazioni per mattino e formazioni, calendario per countdown e inizio).

Un recupero giocato settimane dopo riceve comunque il suo resoconto di fine partita, perché il controllo partite include le giornate con partite aperte.

## Fonte dati e errori

La fonte è `FallbackProvider`: SofaScore, con LiveScore come riserva se SofaScore fallisce. Gli id restano quelli SofaScore anche quando i dati arrivano da LiveScore. Dettagli in [fonte-dati.md](fonte-dati.md#fonte-di-riserva-livescore).

Ogni chiamata alla fonte passa da `Engine._call`. Con la riserva attiva, un errore arriva qui solo se falliscono entrambe:

- **errore** (rete, HTTP 403/429/5xx, JSON non valido): il bot si ferma per 1, 2, 4, 8… minuti, fino a un massimo di 30;
- **dal terzo errore consecutivo**: avviso a `ADMIN_CHAT_ID`, se impostato;
- **alla prima risposta buona**: azzera il contatore e manda "di nuovo raggiungibile".

Se il resoconto di una partita non si può comporre perché gli incidenti non arrivano, si riprova ai tick successivi, entro le 6 ore di tolleranza.

## Idempotenza e riavvii

Lo stato che conta è tutto in SQLite: partite, `finished_seen_at`, messaggi inviati e `last_refresh`. Le uniche cose in memoria sono l'istante dell'ultimo controllo partite e lo stato del backoff, che si azzerano al riavvio senza conseguenze: al massimo il bot fa una richiesta in più.

`SIGTERM` e `SIGINT` (stop del servizio) interrompono il ciclo in modo pulito entro un secondo.

## Casi limite gestiti

| Caso | Comportamento |
|---|---|
| Orario di una partita spostato | Il calendario si riaggiorna ogni 3 ore. Gli avvisi non ancora inviati seguono il nuovo orario. |
| Partita rinviata | Esce dalle *regular* e non blocca la fine giornata. Compare in "Da recuperare". |
| Recupero fissato settimane dopo | È *deferred* per la sua giornata, ma riceve comunque il resoconto quando viene giocato. |
| Partita sospesa (`interrupted` o altri stati non finali) | Il bot continua a controllarla fino a 24 ore dal calcio d'inizio. La fine giornata aspetta. |
| Bot avviato a metà giornata | Gli avvisi già scaduti vengono saltati, le partite in corso vengono seguite, quelle già finite no. |
| Due partite contemporanee come prime della giornata | I messaggi le elencano entrambe. |
| Cartellino annullato (`rescinded`) | Ignorato. |
| Cartellino all'allenatore | Nascosto, a meno di `SHOW_STAFF_CARDS=true`. |

## Multigruppo

`TELEGRAM_CHAT_IDS` accetta più id. A ogni avvio la tabella `chats` viene allineata: gli id elencati vengono abilitati, gli altri disabilitati. I dati si scaricano una volta sola e lo stato dei messaggi è tenuto per chat. Un gruppo aggiunto a metà giornata riceve i messaggi da quel momento in poi.

Un'eventuale registrazione dinamica dei gruppi, ad esempio con un comando `/attiva`, richiederebbe solo di leggere gli update di Telegram e scrivere in `chats`: il resto non cambia.
