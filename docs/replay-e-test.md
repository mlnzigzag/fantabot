# Test e modalità replay

## Test automatici

```sh
pip install -r requirements-dev.txt
python -m pytest -q
```

Non serve rete: i test usano `tests/data/round_sample.json` e un orologio simulato.

| File | Cosa verifica |
|---|---|
| `test_parsing.py` | Conversione dei JSON SofaScore: ordinamento, minuti di recupero, assist, rigori, autogol, doppio giallo, cartellini annullati e allo staff, cambi per infortunio, VAR ignorato. |
| `test_formatter.py` | Testi: sezioni, ordine, opzioni, escape HTML, durate in italiano, fine giornata con recuperi. |
| `test_engine.py` | Sequenza e orari dei messaggi di una giornata completa; multigruppo; countdown personalizzati; avvio a metà giornata, a giornata finita, durante una partita; riavvio senza doppioni; blocco della fonte; errori Telegram. |

### Il campione

`tests/data/round_sample.json` si rigenera con `python tests/make_sample.py`. Contiene:

- **Udinese–Frosinone 2–3**: dati reali della 15ª giornata 26/27;
- **Lazio–Roma 2–1** e **Inter–Torino 3–3**: costruite con casi reali visti in altre partite (rosso diretto, rigore segnato, autogol, rigore parato, doppio giallo, allenatore espulso, cambio per infortunio, cartellino annullato, VAR);
- **Juventus–Monza**: rinviata.

## Modalità replay

Riproduce una giornata come se stesse accadendo, con un orologio simulato che parte alla mezzanotte del giorno della prima partita.

```sh
python -m fantabot replay tests/data/round_sample.json
```

Ogni messaggio viene stampato con l'ora simulata d'invio:

```
──── [Fri 11/12 07:30] chat 0 ────
📅 Oggi inizia la 15ª giornata
Prima partita: Udinese – Frosinone alle 20:45
...
Replay terminato: 9 messaggi inviati, 0 saltati
```

Il replay usa un database in memoria: non tocca quello di produzione. Le partite durano 115 minuti simulati, poi passano allo stato registrato.

Opzioni:

| Opzione | Effetto |
|---|---|
| `--telegram` | Invia davvero i messaggi alle chat di `TELEGRAM_CHAT_IDS`: utile per vedere la resa su Telegram. Conviene usare un gruppo di prova, ad esempio impostando la variabile per un solo comando: `TELEGRAM_CHAT_IDS=-100... python -m fantabot replay ...` |
| `--speed X` | Velocità rispetto al tempo reale, ad esempio `--speed 600` = 10 minuti simulati al secondo. Default 0 = il più veloce possibile. |
| `--step S` | Secondi simulati per ciclo (default 60). |

Tutte le variabili di configurazione valgono anche nel replay, ad esempio:

```sh
PRE_KICKOFF_OFFSETS=90,30 MORNING_TIME=09:00 python -m fantabot replay tests/data/round_sample.json
```

## Registrare una giornata reale

```sh
python -m fantabot record 15
# Salvato data/replay/serie_a_95836_g15.json (10 partite, 10 con incidenti)
python -m fantabot replay data/replay/serie_a_95836_g15.json
```

`record` fa una richiesta per la giornata e una per ogni partita finita, con un secondo di pausa tra l'una e l'altra (`--pause`).

## Vedere un resoconto reale

```sh
python -m fantabot preview 16285120 --round 15
python -m fantabot preview 16285120 --round 15 --html   # con i tag inviati a Telegram
```
