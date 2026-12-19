"""Persistenza su SQLite.

Tabelle:
  chats          gruppi Telegram destinatari (multigruppo già previsto)
  fixtures       partite viste dal bot, con stato e istante di fine rilevato
  notifications  messaggi già inviati (o saltati) per chat: garantisce zero doppioni
  meta           chiave/valore (es. ultimo aggiornamento calendario)
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from .models import FINISHED, UNPLAYED, Fixture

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
    PRIMARY KEY (chat_id, key)
);
CREATE TABLE IF NOT EXISTS meta (
    k  TEXT PRIMARY KEY,
    v  TEXT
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

    def fixtures_by_round(self, rnd: int) -> list[Fixture]:
        rows = self.conn.execute("SELECT * FROM fixtures WHERE round = ? ORDER BY start_ts, id", (rnd,))
        return [self._row_to_fixture(r) for r in rows]

    def rounds_between(self, ts_from: int, ts_to: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT DISTINCT round FROM fixtures WHERE start_ts BETWEEN ? AND ? ORDER BY round", (ts_from, ts_to)
        )
        return [r["round"] for r in rows]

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

    def mark(self, chat_id: int, key: str, status: str, now: int) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO notifications(chat_id, key, status, at) VALUES (?,?,?,?)",
                (chat_id, key, status, now),
            )

    def notifications(self, chat_id: int | None = None) -> list[sqlite3.Row]:
        if chat_id is None:
            return list(self.conn.execute("SELECT * FROM notifications ORDER BY at, key"))
        return list(self.conn.execute("SELECT * FROM notifications WHERE chat_id = ? ORDER BY at, key", (chat_id,)))

    # ------------------------------------------------------------------ meta
    def meta_get(self, key: str) -> str | None:
        r = self.conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return r["v"] if r else None

    def meta_set(self, key: str, value: object) -> None:
        with self.conn:
            self.conn.execute("INSERT OR REPLACE INTO meta(k, v) VALUES (?, ?)", (key, str(value)))
