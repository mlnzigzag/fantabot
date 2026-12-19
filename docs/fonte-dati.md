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
| `card` senza `player`, con `manager` | card, `staff=True` | es. allenatore, `time: -5` = prima del fischio d'inizio |
| `inGamePenalty` / `missed` | missed_penalty | `description`: "Saved" → parato, "Off target" → fuori |
| `substitution` / `regular` o `injury` | sub | `playerIn` entra, `playerOut` esce |
| `period`, `injuryTime`, `varDecision` | ignorati | |

**Minuto**: `time` più `addedTime` per il recupero, mostrato come `90+3'`. Il valore `addedTime: 999` indica la fine di un tempo e vale solo per gli eventi `period`.

Questa mappatura è stata verificata il 19/12/2026 sugli incidenti reali delle giornate 13–15 della Serie A 26/27.

**Da verificare alla prima occasione**: negli autogol, `isHome` dovrebbe indicare la squadra che **beneficia** del gol, coerente con `homeScore`/`awayScore` dell'incidente. Se in un resoconto reale un autogol compare sotto la squadra sbagliata, va invertito `is_home` per `ownGoal` in `providers/sofascore.py::parse_incidents`.

## Provare a mano

```sh
. ~/.venv/bin/activate
cd ~/app
python -m fantabot check                 # giornata corrente e successiva
python -m fantabot preview 16285124 --round 15   # resoconto di una partita reale
python -m fantabot record 15             # salva la giornata per il replay
```

## Se SofaScore cambia o blocca

Sintomi: nei log compaiono `HTTP 403`, `HTTP 429` o `risposta /rounds senza currentRound`, e dal terzo errore arriva l'avviso all'admin.

1. `pip install -U curl_cffi`: le nuove versioni seguono le impronte delle ultime versioni di Chrome.
2. Prova altri profili: `SOFASCORE_IMPERSONATE=chrome131`, `safari`, `edge` (elenco nella documentazione di curl_cffi).
3. Se il formato JSON è cambiato, aggiorna `parse_event` e `parse_incidents` e salva un nuovo campione con `record` per i test.

## Aggiungere un'altra fonte

Una fonte è una classe con tre metodi (vedi `providers/base.py`):

```python
class MiaFonte:
    def current_round(self) -> int: ...
    def round_fixtures(self, rnd: int) -> list[Fixture]: ...
    def incidents(self, event_id: int) -> list[Incident]: ...
```

Errori di rete e blocchi devono sollevare `ProviderError` o `ProviderBlocked`: l'engine gestisce da sé backoff e avvisi. Poi va collegata in `__main__.py::_sofascore`, ad esempio con una variabile `PROVIDER=livescore`.

Gli `id` delle partite devono restare stabili nel tempo, perché le chiavi dei messaggi (`fx{id}:ft`) dipendono da loro. Cambiare fonte a giornata in corso può quindi causare un resoconto doppio.

**LiveScore** è un candidato naturale: `prod-public-api.livescore.com` ha risposto `200` dal server senza Cloudflare. Restano da individuare gli endpoint per il calendario della giornata e gli incidenti della singola partita.
