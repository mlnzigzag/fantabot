"""Persistenza su SQLite.

Tabelle:
  chats          gruppi Telegram destinatari (multigruppo già previsto)
  fixtures       partite viste dal bot, con stato e istante di fine rilevato
  notifications  messaggi già inviati (o saltati) per chat: garantisce zero doppioni
  meta           chiave/valore (es. ultimo aggiornamento calendario)
  highlights     video degli highlights trovati su YouTube, uno per partita
  events         fatti di servizio per il riepilogo all'admin (errori, uso della riserva, avvii)
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from .models import FINISHED, UNPLAYED, Fixture, season_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS chats (
    chat_id   INTEGER PRIMARY KEY,
    enabled   INTEGER NOT NULL DEFAULT 1,
    added_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS fixtures (
    id               INTEGER PRIMARY KEY,
    round            INTEGER NOT NULL,
    start_ts         INTEGER NOT NULL,
    status           TEXT    NOT NULL,
    home             TEXT    NOT NULL,
    away             TEXT    NOT NULL,
    home_score       INTEGER,
    away_score       INTEGER,
    finished_seen_at INTEGER,
    first_seen_at    INTEGER NOT NULL,
    updated_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_fixtures_round ON fixtures(round);
CREATE INDEX IF NOT EXISTS ix_fixtures_start ON fixtures(start_ts);
CREATE TABLE IF NOT EXISTS notifications (
    chat_id  INTEGER NOT NULL,
    key      TEXT    NOT NULL,
    status   TEXT    NOT NULL,   -- 'sent' | 'skipped'
    at       INTEGER NOT NULL,
    msg_id   INTEGER,            -- message_id Telegram (per i link al messaggio)
    text     TEXT,               -- testo inviato (per aggiungere dopo gli highlights)
    PRIMARY KEY (chat_id, key)
);
CREATE TABLE IF NOT EXISTS meta (
    k  TEXT PRIMARY KEY,
    v  TEXT
);
CREATE TABLE IF NOT EXISTS events (
    at      INTEGER NOT NULL,
    kind    TEXT    NOT NULL,
    detail  TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS ix_events_at ON events(at);
CREATE TABLE IF NOT EXISTS highlights (
    fixture_id  INTEGER PRIMARY KEY,
    url         TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    channel     TEXT    NOT NULL,
    found_at    INTEGER NOT NULL
);
"""

_UNPLAYED_SQL = ",".join(f"'{s}'" for s in sorted(UNPLAYED))


class DB:
    def __init__(self, path: str | Path) -> None:
        path = str(path)
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()
        self._migrate()

    def _migrate(self) -> None:
        """Versione 2: le chiavi dei messaggi di giornata contengono la stagione ("2026/r16:end").

        Le chiavi vecchie ("r16:end") prendono la stagione dall'istante in cui sono state registrate.
        """
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(notifications)")}
        if "msg_id" not in cols:  # versione 3 (0.3.2): message_id dei messaggi inviati
            with self.conn:
                self.conn.execute("ALTER TABLE notifications ADD COLUMN msg_id INTEGER")
        if "text" not in cols:  # versione 4 (0.4.0): testo dei messaggi inviati
            with self.conn:
                self.conn.execute("ALTER TABLE notifications ADD COLUMN text TEXT")
        if int(self.meta_get("schema") or 1) >= 2:
            return
        old = re.compile(r"^r\d+:")
        with self.conn:
            rows = self.conn.execute("SELECT chat_id, key, at FROM notifications").fetchall()
            for r in rows:
                if old.match(r["key"]):
                    self.conn.execute("UPDATE notifications SET key = ? WHERE chat_id = ? AND key = ?",
                                      (f"{season_of(r['at'])}/{r['key']}", r["chat_id"], r["key"]))
            self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES ('schema', '2')")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ chats
    def sync_chats(self, chat_ids: tuple[int, ...] | list[int], now: int) -> None:
        """Allinea la tabella chats alla configurazione: abilita quelle elencate, disabilita le altre."""
        with self.conn:
            for cid in chat_ids:
                self.conn.execute(
                    "INSERT INTO chats(chat_id, enabled, added_at) VALUES (?, 1, ?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET enabled = 1",
                    (cid, now),
                )
            if chat_ids:
                marks = ",".join("?" for _ in chat_ids)
                self.conn.execute(f"UPDATE chats SET enabled = 0 WHERE chat_id NOT IN ({marks})", tuple(chat_ids))
            else:
                self.conn.execute("UPDATE chats SET enabled = 0")

    def enabled_chats(self) -> list[int]:
        return [r["chat_id"] for r in self.conn.execute("SELECT chat_id FROM chats WHERE enabled = 1 ORDER BY chat_id")]

    # ------------------------------------------------------------------ fixtures
    @staticmethod
    def _row_to_fixture(r: sqlite3.Row) -> Fixture:
        return Fixture(
            id=r["id"],
            round=r["round"],
            start_ts=r["start_ts"],
            status=r["status"],
            home=r["home"],
            away=r["away"],
            home_score=r["home_score"],
            away_score=r["away_score"],
            finished_seen_at=r["finished_seen_at"],
        )

    def get_fixture(self, fixture_id: int) -> Fixture | None:
        r = self.conn.execute("SELECT * FROM fixtures WHERE id = ?", (fixture_id,)).fetchone()
        return self._row_to_fixture(r) if r else None

    def upsert_fixture(self, fx: Fixture, now: int) -> bool:
        """Inserisce o aggiorna una partita.

        Restituisce True se la partita è appena passata a "finished" (transizione vista dal bot).
        Una partita già finita alla prima lettura NON genera transizione: così all'avvio
        il bot non manda i resoconti di partite vecchie.
        """
        old = self.get_fixture(fx.id)
        with self.conn:
            if old is None:
                self.conn.execute(
                    "INSERT INTO fixtures(id, round, start_ts, status, home, away, home_score, away_score, "
                    "finished_seen_at, first_seen_at, updated_at) VALUES (?,?,?,?,?,?,?,?,NULL,?,?)",
                    (fx.id, fx.round, fx.start_ts, fx.status, fx.home, fx.away, fx.home_score, fx.away_score, now, now),
                )
                return False
            finished_seen_at = old.finished_seen_at
            transition = old.status != FINISHED and fx.status == FINISHED and finished_seen_at is None
            if transition:
                finished_seen_at = now
            self.conn.execute(
                "UPDATE fixtures SET round=?, start_ts=?, status=?, home=?, away=?, home_score=?, away_score=?, "
                "finished_seen_at=?, updated_at=? WHERE id=?",
                (fx.round, fx.start_ts, fx.status, fx.home, fx.away, fx.home_score, fx.away_score,
                 finished_seen_at, now, fx.id),
            )
            return transition

    def all_fixtures(self) -> list[Fixture]:
        return [self._row_to_fixture(r) for r in self.conn.execute("SELECT * FROM fixtures ORDER BY start_ts, id")]

    def delete_fixture(self, fixture_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM fixtures WHERE id = ?", (fixture_id,))

    def rename_fixture(self, old_id: int, new_id: int) -> None:
        """Cambia l'id di una partita, portando con sé lo stato e i messaggi già registrati (fx{id}:ft).

        Se new_id esiste già, la partita old_id viene eliminata: new_id eredita la fine rilevata
        (se non ne ha una) e i messaggi registrati.
        """
        old_key, new_key = f"fx{old_id}:ft", f"fx{new_id}:ft"
        old = self.get_fixture(old_id)
        with self.conn:
            if old is None:
                return
            if self.conn.execute("SELECT 1 FROM fixtures WHERE id = ?", (new_id,)).fetchone():
                self.conn.execute("UPDATE fixtures SET finished_seen_at = COALESCE(finished_seen_at, ?) WHERE id = ?",
                                  (old.finished_seen_at, new_id))
                self.conn.execute("DELETE FROM fixtures WHERE id = ?", (old_id,))
            else:
                self.conn.execute("UPDATE fixtures SET id = ? WHERE id = ?", (new_id, old_id))
            self.conn.execute("UPDATE OR IGNORE notifications SET key = ? WHERE key = ?", (new_key, old_key))
            self.conn.execute("DELETE FROM notifications WHERE key = ?", (old_key,))
            self.conn.execute("UPDATE OR IGNORE highlights SET fixture_id = ? WHERE fixture_id = ?", (new_id, old_id))
            self.conn.execute("DELETE FROM highlights WHERE fixture_id = ?", (old_id,))

    def fixtures_by_round(self, rnd: int) -> list[Fixture]:
        rows = self.conn.execute("SELECT * FROM fixtures WHERE round = ? ORDER BY start_ts, id", (rnd,))
        return [self._row_to_fixture(r) for r in rows]

    def rounds_between(self, ts_from: int, ts_to: int) -> list[tuple[int, int]]:
        """Coppie (stagione, giornata) con almeno una partita tra ts_from e ts_to."""
        rows = self.conn.execute("SELECT round, start_ts FROM fixtures WHERE start_ts BETWEEN ? AND ?", (ts_from, ts_to))
        return sorted({(season_of(r["start_ts"]), r["round"]) for r in rows})

    def season_round(self, season: int, rnd: int) -> list[Fixture]:
        """Partite di una giornata di una stagione (la stessa giornata delle altre stagioni è esclusa)."""
        return [f for f in self.fixtures_by_round(rnd) if season_of(f.start_ts) == season]

    def open_rounds(self, since_ts: int) -> set[int]:
        """Giornate con partite non ancora finite (comprese rinviate) a partire da since_ts."""
        rows = self.conn.execute(
            "SELECT DISTINCT round FROM fixtures WHERE status != ? AND start_ts >= ?", (FINISHED, since_ts)
        )
        return {r["round"] for r in rows}

    def live_candidates(self, now: int, start_after: int, horizon: int) -> list[Fixture]:
        """Partite iniziate da almeno start_after secondi (e da meno di horizon) ancora non finite."""
        rows = self.conn.execute(
            f"SELECT * FROM fixtures WHERE start_ts <= ? AND start_ts >= ? AND status != ? "
            f"AND status NOT IN ({_UNPLAYED_SQL}) ORDER BY start_ts",
            (now - start_after, now - horizon, FINISHED),
        )
        return [self._row_to_fixture(r) for r in rows]

    # ------------------------------------------------------------------ notifications
    def notif_status(self, chat_id: int, key: str) -> str | None:
        r = self.conn.execute("SELECT status FROM notifications WHERE chat_id = ? AND key = ?", (chat_id, key)).fetchone()
        return r["status"] if r else None

    def notif_at(self, chat_id: int, key: str) -> int | None:
        r = self.conn.execute("SELECT at FROM notifications WHERE chat_id = ? AND key = ?", (chat_id, key)).fetchone()
        return r["at"] if r else None

    def mark(self, chat_id: int, key: str, status: str, now: int, msg_id: int | None = None,
             text: str | None = None) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO notifications(chat_id, key, status, at, msg_id, text) VALUES (?,?,?,?,?,?)",
                (chat_id, key, status, now, msg_id, text),
            )

    def notif_msg_id(self, chat_id: int, key: str) -> int | None:
        r = self.conn.execute("SELECT msg_id FROM notifications WHERE chat_id = ? AND key = ?",
                              (chat_id, key)).fetchone()
        return r["msg_id"] if r else None

    def editable(self, chat_id: int, key: str) -> tuple[int, str] | None:
        """(message_id, testo) di un messaggio inviato, se il bot può ancora modificarlo."""
        r = self.conn.execute("SELECT msg_id, text FROM notifications WHERE chat_id = ? AND key = ? "
                              "AND status = 'sent' AND msg_id IS NOT NULL AND text IS NOT NULL",
                              (chat_id, key)).fetchone()
        return (r["msg_id"], r["text"]) if r else None

    def set_text(self, chat_id: int, key: str, text: str | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE notifications SET text = ? WHERE chat_id = ? AND key = ?", (text, chat_id, key))

    def notifications(self, chat_id: int | None = None) -> list[sqlite3.Row]:
        if chat_id is None:
            return list(self.conn.execute("SELECT * FROM notifications ORDER BY at, rowid"))
        return list(self.conn.execute("SELECT * FROM notifications WHERE chat_id = ? ORDER BY at, rowid", (chat_id,)))

    def sent_between(self, ts_from: int, ts_to: int, exclude_chat: int | None = None) -> dict[str, int]:
        """Conteggio dei messaggi per stato ('sent', 'skipped') nell'intervallo."""
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM notifications WHERE at > ? AND at <= ? AND chat_id IS NOT ? "
            "GROUP BY status", (ts_from, ts_to, exclude_chat))
        return {r["status"]: r["n"] for r in rows}

    # ------------------------------------------------------------------ highlights
    def finished_since(self, ts_from: int) -> list[Fixture]:
        """Partite finite con calcio d'inizio da ts_from in poi."""
        rows = self.conn.execute("SELECT * FROM fixtures WHERE status = ? AND start_ts >= ? ORDER BY start_ts, id",
                                 (FINISHED, ts_from))
        return [self._row_to_fixture(r) for r in rows]

    def highlight(self, fixture_id: int) -> str | None:
        r = self.conn.execute("SELECT url FROM highlights WHERE fixture_id = ?", (fixture_id,)).fetchone()
        return r["url"] if r else None

    def drop_highlights_except(self, channels: list[str]) -> None:
        with self.conn:
            self.conn.execute(f"DELETE FROM highlights WHERE channel NOT IN ({','.join('?' * len(channels))})",
                              tuple(channels))

    def save_highlight(self, fixture_id: int, url: str, title: str, channel: str, now: int) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO highlights(fixture_id, url, title, channel, found_at) "
                              "VALUES (?,?,?,?,?)", (fixture_id, url, title, channel, now))

    # ------------------------------------------------------------------ events
    def log_event(self, at: int, kind: str, detail: str = "") -> None:
        with self.conn:
            self.conn.execute("INSERT INTO events(at, kind, detail) VALUES (?,?,?)", (int(at), kind, detail[:500]))

    def events_between(self, ts_from: int, ts_to: int) -> list[sqlite3.Row]:
        return list(self.conn.execute(
            "SELECT * FROM events WHERE at > ? AND at <= ? ORDER BY at, rowid", (ts_from, ts_to)))

    def last_event(self, kind: str, before: int) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM events WHERE kind = ? AND at <= ? ORDER BY at DESC, rowid DESC LIMIT 1", (kind, before)
        ).fetchone()

    # ------------------------------------------------------------------ meta
    def meta_get(self, key: str) -> str | None:
        r = self.conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return r["v"] if r else None

    def meta_set(self, key: str, value: object) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (key, str(value)))
