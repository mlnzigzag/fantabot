# Messaggi

Esempi reali generati dalla modalità replay con il campione dei test (`python -m fantabot replay tests/data/round_sample.json`) e la configurazione di default. Su Telegram titoli e nomi delle squadre sono in **grassetto** e le squadre nelle righe dei cartellini in *corsivo*. I cambi sono in un riquadro richiudibile: chiuso mostra le prime righe, si apre con un tocco.

Le righe `──── [...] ────` sono aggiunte dal replay: indicano l'ora simulata d'invio e la chat, e non fanno parte del messaggio.

```
──── [ven 11/12 07:30] chat 0 ────
📅 Oggi inizia la 15ª giornata
Prima partita: Udinese – Frosinone alle 20:45

──── [ven 11/12 18:45] chat 0 ────
⏰ Tra 2 ore inizia la 15ª giornata
Prima partita: Udinese – Frosinone alle 20:45

──── [ven 11/12 19:45] chat 0 ────
⏰ Tra 1 ora inizia la 15ª giornata
Prima partita: Udinese – Frosinone alle 20:45

──── [ven 11/12 20:10] chat 0 ────
⏰ Tra 35 minuti inizia la 15ª giornata
Prima partita: Udinese – Frosinone alle 20:45

──── [ven 11/12 20:45] chat 0 ────
🟢 15ª giornata iniziata!
In campo: Udinese – Frosinone

──── [ven 11/12 22:48] chat 0 ────
🏁 Udinese 2–3 Frosinone
15ª giornata · finale

⚽ Udinese
• J. Abankwah 32'
• N. Zaniolo 75' (ass. M. Vojvoda)

⚽ Frosinone
• F. Ghedjemis 3' (ass. A. Zerbin)
• R. Schmid 10' (ass. F. Ghedjemis)
• I. Monterisi 90+3' (ass. G. Calò)

🟨 Udinese: J. Abankwah 81', N. Zaniolo 85'
🟨 Frosinone: I. Monterisi 42', G. Bracaglia 50', G. Cittadini 56', O. Fayed 66', P. Masini 90+7'

🔄 Cambi
Udinese
62' L. Jovanović ⇄ H. Kamara
82' J. Arizala ⇄ J. Abankwah
86' G. Vinciati ⇄ N. Zaniolo
86' L. Miller ⇄ S. Lovrić
Frosinone
59' O. Fayed ⇄ G. Cittadini
71' A. Raimondo ⇄ T. Bobček
71' S. Fini ⇄ A. Zerbin
90+5' F. Grillitsch ⇄ F. Ghedjemis
90+5' G. Calvani ⇄ R. Schmid

──── [dom 13/12 14:33] chat 0 ────
🏁 Lazio 2–1 Roma
15ª giornata · finale

⚽ Lazio
• T. Castellanos 64'
• M. Zaccagni 88' (ass. M. Guendouzi)

⚽ Roma
• A. Dovbyk 20'

🟥 Roma: R. Kolo Muani 5'

──── [dom 13/12 17:03] chat 0 ────
🏁 Inter 3–3 Torino
15ª giornata · finale

⚽ Inter
• M. Thuram 5' (ass. F. Dimarco)
• L. Martínez 30' (ass. N. Barella)
• P. Sučić 90+4' (rig.)

⚽ Torino
• D. Zapata 12'
• C. Kabasele 41' (aut.)
• N. Vlašić 70' (ass. C. Adams)

❌ Rigori sbagliati
Torino: C. Adams 78' (parato)

🟥 Torino: P. Comuzzo 84' (doppio giallo)
🟨 Torino: P. Comuzzo 60'

🔄 Cambi
Inter
55' F. P. Esposito ⇄ M. Thuram (infortunio)

──── [dom 13/12 17:03] chat 0 ────
🏁 15ª giornata terminata

Udinese 2–3 Frosinone
Lazio 2–1 Roma
Inter 3–3 Torino

⏳ Da recuperare
Juventus – Monza (rinviata)
```

## Regole di composizione

**Prima del calcio d'inizio**
- Se più partite iniziano insieme come prime della giornata, il messaggio le elenca tutte: "Prime partite: A – B, C – D alle 15:00".
- Le durate sono scritte in italiano: "2 ore", "1 ora", "35 minuti", "1 ora e 30 minuti".

**Resoconto di fine partita**, blocchi in quest'ordine. I blocchi vuoti non compaiono, tranne i gol: se non ce ne sono, il messaggio dice "⚽ Nessun gol".

| Blocco | Contenuto |
|---|---|
| ⚽ *Squadra* | un marcatore per riga, in ordine di primo gol. Più gol dello stesso giocatore stanno sulla stessa riga, ognuno con le sue note: "• L. Martínez 50' (ass. N. Barella), 89' (rig.)". Note: "(rig.)" su rigore, "(aut.)" autogol, "(ass. X)" assist. |
| ❌ Rigori sbagliati | "(parato)", "(fuori)", "(palo)", "(traversa)" |
| 🟥 *Squadra*: | rosso diretto e "(doppio giallo)" |
| 🟨 *Squadra*: | solo i gialli. Chi viene espulso per doppio giallo compare con il primo giallo qui e con l'espulsione sopra. |
| 🔄 Cambi | riquadro richiudibile, un cambio per riga: "46' M. Koné ⇄ M. de Roon" (prima chi entra, poi chi esce), "(infortunio)" se il cambio è per infortunio. Chi esce senza che entri nessuno (es. infortunio a cambi esauriti): "82' D. Bîrligea (uscito per infortunio, senza sostituto)". Si disattiva con `SHOW_SUBSTITUTIONS=false`. |

- **Telegram rifiuta la formattazione** (caso raro, per esempio un client o un'API che non riconosce il riquadro): il messaggio viene reinviato in testo semplice, senza grassetti né riquadro, invece di andare perso.
- **Minuti**: `90+3'` per il recupero. I cartellini a chi non era in campo sono segnati "(dalla panchina)", per esempio un giocatore già sostituito che protesta. SofaScore non dà il minuto di questi cartellini e di quelli allo staff: in quel caso il minuto non compare.
- **Ordine**: eventi in ordine cronologico, divisi per squadra (prima la squadra di casa).
- **Cartellini annullati** (`rescinded`): non compaiono.
- **Cartellini all'allenatore**: compaiono solo con `SHOW_STAFF_CARDS=true`, segnati con "(all.)".
- **Nomi**: `PLAYER_NAMES=short` → "N. Zaniolo"; `full` → "Nicolò Zaniolo".

**Fine giornata**
- Risultati di tutte le partite giocate nel weekend della giornata.
- "Da recuperare": partite rinviate o annullate, e recuperi già fissati con la loro data ("recupero 14/01 alle 18:30").

**Avvisi all'admin** (`ADMIN_CHAT_ID`):
- `⚠️ FantaBot — Aggiornato da 0.2.0 a 0.2.1.` all'avvio dopo un aggiornamento;
- `⚠️ FantaBot — Aggiornamento a abc1234 non applicato: test falliti ...` da `deploy/update.sh`;
- `⚠️ FantaBot — Aggiornato a abc1234: sono cambiati file da reinstallare a mano da root: deploy/openrc/fantabot` da `deploy/update.sh`;
- `⚠️ FantaBot — Non riesco a scrivere nella chat -123: il gruppo è diventato un supergruppo, il nuovo id è -100... ` una volta sola, poi il bot smette di scrivere a quella chat fino al riavvio;
- `⚠️ FantaBot — SofaScore non risponde (HTTP 403 su ...). Uso LiveScore.` dal secondo errore consecutivo di SofaScore;
- `⚠️ FantaBot — SofaScore di nuovo raggiungibile, torno a usarlo.` quando SofaScore torna;
- `⚠️ FantaBot — Fonte dati non raggiungibile: HTTP 403 su ... Continuo a riprovare.` al terzo errore consecutivo, se non risponde nemmeno LiveScore (o la riserva è disattivata);
- `⚠️ FantaBot — Fonte dati di nuovo raggiungibile.` quando torna a funzionare.

I testi sono tutti in `fantabot/formatter.py`.
