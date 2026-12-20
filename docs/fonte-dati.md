# Fonte dati: SofaScore

## Perché SofaScore e perché curl_cffi

Le alternative valutate:

- **API-Football**: il piano gratuito non copre la stagione in corso (risposta "Free plans do not have access to this season, try from 2022 to 2024").
- **football-data.org**: nel piano gratuito mancano marcatori, cartellini e sostituzioni.

SofaScore espone un'API JSON, la stessa che usa il suo sito, con tutti i dati che servono. Sta però dietro **Cloudflare**, che rifiuta con `403` i client riconoscibili dall'impronta TLS, come curl, httpx o requests, **anche** con user agent e header da browser.

`curl_cffi` con `impersonate="chrome"` riproduce la stretta di mano TLS di Chrome. Con questa libreria le richieste passano dal server Alpine di casa. Non serve un browser headless.

Base URL: `https://www.sofascore.com/api/v1`

## Endpoint usati

| Endpoint | Uso |
|---|---|
| `/unique-tournament/23/seasons` | Elenco stagioni. La prima è la corrente: `{"name": "Serie A 26/27", "id": 95836}`. |
| `/unique-tournament/23/season/{s}/rounds` | `currentRound.round` = giornata corrente. |
| `/unique-tournament/23/season/{s}/events/round/{n}` | Le 10 partite della giornata, con stato e risultato. |
| `/event/{id}/incidents` | Gol, cartellini, rigori, cambi, VAR, fine tempi. |
| `/event/{id}/lineups` | Formazioni (probabili, poi ufficiali), voti e statistiche, indisponibili. |

### Evento (partita)

| Campo SofaScore | `Fixture` | Note |
|---|---|---|
| `id` | `id` | |
| `roundInfo.round` | `round` | |
| `startTimestamp` | `start_ts` | epoch UTC in secondi |
| `status.type` | `status` | `notstarted`, `inprogress`, `finished`, `postponed`, `canceled`, … |
| `homeTeam.shortName` (oppure `name`) | `home` | es. "Roma" invece di "AS Roma" |
| `homeScore.current` | `home_score` | assente prima dell'inizio |

### Incidenti

Arrivano in ordine **cronologico inverso**: il bot li riordina.

| `incidentType` / `incidentClass` | `Incident` | Campi |
|---|---|---|
| `goal` / `regular` | goal, `regular` | `player` marcatore, `assist1` assist |
| `goal` / `penalty` | goal, `penalty` → "(rig.)" | |
| `goal` / `ownGoal` | goal, `own` → "(aut.)" | elencato sotto la squadra indicata da `isHome` |
| `card` / `yellow` | card, ammonito | `rescinded: true` → ignorato |
| `card` / `red` | card, espulso | |
| `card` / `yellowRed` | card, espulso "(doppio giallo)" | |
| `card` senza `player`, con `manager` | card, `staff=True` | es. allenatore |
| `card` con `time: -5` | minuto ignoto; con `player`: `bench=True` | dato a chi è fuori dal campo (panchina, già sostituito). Verificato: Bernabé in Sassuolo–Parma e Abate in Inter–Torino hanno -5 su SofaScore e 72' e 62' su LiveScore |
| `inGamePenalty` / `missed` | missed_penalty | `description`: "Saved" → parato, "Off target" → fuori |
| `substitution` / `regular` o `injury` | sub | `playerIn` entra, `playerOut` esce |
| `period`, `injuryTime`, `varDecision` | ignorati | |

**Minuto**: `time` più `addedTime` per il recupero, mostrato come `90+3'`. Il valore `addedTime: 999` indica la fine di un tempo e vale solo per gli eventi `period`.

Questa mappatura è stata verificata il 19/12/2026 sugli incidenti reali delle giornate 13–15 della Serie A 26/27.

Negli autogol `isHome` indica la squadra che **beneficia** del gol (verificato su Milan–Frosinone, 12ª giornata: autogol di Calvani con `isHome: true`).

### Formazioni

`home` e `away`, verificati il 20/12/2026 sulle giornate 15–17 (top e flop della 16ª controllati con `preview-round`):

| Campo | `Lineups` / `TeamLineup` | Note |
|---|---|---|
| `confirmed` | `confirmed` | `false` prima dell'ufficialità: i giocatori sono quelli **probabili** e il bot non li invia |
| `formation` | `formation` | es. `"3-5-2"` |
| `players[]` | `players` | nell'ordine dello schieramento: portiere, poi reparto per reparto |
| `players[].position` | `position` | `G`, `D`, `M`, `F` |
| `players[].substitute` | `substitute` | panchina |
| `players[].statistics.rating` | `rating` | solo a partita giocata; assente per chi ha giocato pochi minuti |
| `statistics.minutesPlayed`, `goalsConceded`, `penaltySave` | `minutes`, `goals_conceded`, `penalty_saves` | usati per il fantavoto del portiere |
| `missingPlayers[]` | `missing` | `type: "missing"`; `reason`: 1 infortunio, 11 squalifica per somma di ammonizioni, 4 scelta del club (non mostrato); `description` es. `"Thigh Injury"`, `"yellow_card_accumulation_suspension"` |

Gli indisponibili ci sono già giorni prima della partita, anche quando le formazioni non sono ufficiali.

## Provare a mano

```sh
. ~/.venv/bin/activate
cd ~/app
python -m fantabot check                 # giornata corrente e successiva
python -m fantabot preview 16285124 --round 15   # resoconto di una partita reale
python -m fantabot record 15             # salva la giornata per il replay
```

## Se SofaScore cambia o blocca

Sintomi: nei log compaiono `HTTP 403`, `HTTP 429` o `risposta /rounds senza currentRound`. Con la riserva attiva (`FALLBACK_SOURCE=livescore`, default) il bot passa da solo a LiveScore e avvisa l'admin (vedi sotto). Senza riserva, dal terzo errore arriva l'avviso "Fonte dati non raggiungibile".

1. `pip install -U curl_cffi`: le nuove versioni seguono le impronte delle ultime versioni di Chrome.
2. Prova altri profili: `SOFASCORE_IMPERSONATE=chrome131`, `safari`, `edge` (elenco nella documentazione di curl_cffi).
3. Se il formato JSON è cambiato, aggiorna `parse_event` e `parse_incidents` e salva un nuovo campione con `record` per i test.

# Fonte di riserva: LiveScore

Se una chiamata a SofaScore fallisce, la stessa richiesta va a LiveScore (`providers/fallback.py`). SofaScore resta in pausa per 1, 2, 4… minuti (al massimo 30) e poi viene riprovato. Dal secondo errore consecutivo il passaggio viene segnalato a `ADMIN_CHAT_ID`, e così il ritorno:

- `⚠️ FantaBot — SofaScore non risponde (HTTP 403 su ...). Uso LiveScore.`
- `⚠️ FantaBot — SofaScore di nuovo raggiungibile, torno a usarlo.`

L'avviso "Fonte dati non raggiungibile" arriva solo se falliscono entrambe.

Base URL: `https://prod-public-api.livescore.com/v1/api/app`. Non serve imitare un browser: risponde anche a curl.

| Endpoint | Uso |
|---|---|
| `/stage/soccer/italy/serie-a/0?MD=1` | Tutte le 380 partite della stagione, con giornata (`ErnInf`), orario, stato e risultato. Una richiesta, tenuta in cache 60 secondi. |
| `/incidents/soccer/{Eid}?locale=en` | Gol, assist, rigori, cartellini. |
| `/lineups/soccer/{Eid}?locale=en` | Cambi (sezione `Subs`): negli incidenti non ci sono. Se non risponde, il resoconto esce senza cambi. |

L'ultimo numero di `/stage/...` è lo scarto dall'UTC: con `0` il campo `Esd` (`AAAAMMGGhhmmss`) è in UTC.

### Abbinamento con SofaScore

Gli id LiveScore sono diversi da quelli SofaScore, e le chiavi dei messaggi (`fx{id}:ft`) dipendono dall'id. Ogni partita LiveScore viene quindi abbinata a quella già nel database tramite la coppia **casa–trasferta**, che in un campionato è unica per stagione, e ne prende id, giornata e nomi. Così un passaggio di fonte a giornata in corso non produce doppioni.

I nomi si confrontano senza sigle e anni (`AS Roma` = `Roma`, `AC Milan` = `Milan`, `Como 1907` = `Como`: `team_key` in `providers/livescore.py`).

Una partita mai letta da SofaScore riceve l'id LiveScore **negativo**. Quando SofaScore torna e la restituisce, la partita provvisoria prende l'id SofaScore insieme allo stato e ai messaggi già registrati: un resoconto in attesa parte comunque, e chi l'ha già ricevuto non lo riceve di nuovo.

### Partite

| Campo LiveScore | `Fixture` | Note |
|---|---|---|
| `Eid` | `id` | sostituito dall'id SofaScore se abbinata |
| `ErnInf` | `round` | a volte vale `"Regular Season"`: la giornata si deduce da quella in cui mancano entrambe le squadre |
| `Esd` | `start_ts` | |
| `Eps` / `Esid` | `status` | `NS`/1 → notstarted, `FT`/6 → finished, `Postp.` → postponed, `Canc.` → canceled, minuto o `HT` → inprogress |
| `T1[0].Nm`, `T2[0].Nm` | `home`, `away` | |
| `Tr1`, `Tr2` | `home_score`, `away_score` | |

La **giornata corrente** non è nella risposta: è la prima giornata la cui data mediana non è passata da più di 36 ore.

### Incidenti

Raggruppati per tempo (`Incs["1"]`, `Incs["2"]`). Un gol con assist è un gruppo con un `Incs` interno. `Nm`: 1 casa, 2 trasferta. Minuto: `Min` più `MinEx`.

| `IT` | `Incident` | Note |
|---|---|---|
| 36 | goal, `regular` | |
| 37 | goal, `penalty` | |
| 39 | goal, `own` | `Nm` = squadra che beneficia (Milan–Frosinone, Juventus–Monza) |
| 63 | assist del gol nello stesso gruppo | |
| 38 | missed_penalty | senza esito: non dice se parato o fuori (`IR` vale al più `"VAR"`) |
| 43 | card, `yellow` | `NoP: true` = dato a chi non era in campo: `PosA: 10` è l'allenatore (`staff`), altrimenti un giocatore in panchina (`bench`) |
| 44 | card, `yellowRed` | |
| 45 | card, `red` | |
| 62 | ignorato | gol annullato dal VAR (`IR: "no_goal"`) |
| `Subs`: 5 / 4 | sub | 5 entra, 4 esce, collegati da `IDo` |

### Formazioni

`/lineups/soccer/{id}`: `Lu[]` con `Tnb` 1 casa, 2 trasferta.

| Campo | Note |
|---|---|
| `Ps[]` | giocatori: `Fn`, `Ln`, `Pos` (1 portiere, 2 difensore, 3 centrocampista, 4 attaccante, 10 allenatore). Prima dell'ufficialità contiene **solo l'allenatore** |
| `Ps[].Fp` | `"linea:posto"`, solo per i titolari: dà l'ordine dello schieramento |
| `Fo[]` | modulo, es. `[3, 5, 2]` |
| `IS[]` | indisponibili: `Rs` motivo (`"Thigh injury"`, `"Unknown"`), `Rt` 4 infortunio o malattia, `Rt` 2 squalifica (`"Yellow card accumulation suspension"`) |

LiveScore **non ha voti**: con LiveScore il fantavoto non si calcola.

La squadra di un gol si ricava dalla variazione del punteggio `Sc`, quindi anche gli autogol finiscono sotto la squadra che ne beneficia. I codici non riconosciuti finiscono nel log (`incidente con codice IT ... ignorato`).

Differenze verificate con SofaScore il 19/12/2026 (Frosinone–Lazio, Inter–Torino): stessi marcatori, minuti, cartellini e cambi. LiveScore però a volte **non riporta l'assist** (Inter–Torino: Adams 8' e Barella 14') non distingue i cambi per infortunio e non dice se un rigore sbagliato è stato parato o è finito fuori.

### Provare a mano

```sh
python -m fantabot check --source livescore            # id abbinati a quelli SofaScore del database
python -m fantabot preview 16285129 --round 16 --source livescore
```

Gli id di `check --source livescore` devono coincidere con quelli di `check`. Un id negativo indica una partita non abbinata: di solito un nome di squadra da aggiungere a `TEAM_DISPLAY` in `providers/livescore.py`.

## Aggiungere un'altra fonte

Una fonte è una classe con questi metodi (vedi `providers/base.py`):

```python
class MiaFonte:
    name = "MiaFonte"  # compare nella riga "Fonte: ..." dei messaggi
    def current_round(self) -> int: ...
    def round_fixtures(self, rnd: int) -> list[Fixture]: ...
    def incidents(self, event_id: int) -> list[Incident]: ...
    def lineups(self, event_id: int) -> Lineups | None: ...  # facoltativo: formazioni, voti, indisponibili
```

Senza `lineups` il bot funziona lo stesso, senza formazioni, indisponibili e top e flop.

Errori di rete e blocchi devono sollevare `ProviderError` o `ProviderBlocked`. Per usarla come riserva serve anche `find_event_id(home, away)`, come in `LiveScoreProvider`, e va collegata in `__main__.py::_provider`.
