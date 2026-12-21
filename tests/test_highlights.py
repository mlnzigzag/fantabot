"""Highlights su YouTube: riconoscimento dei titoli, modifica dei messaggi, comandi."""
import sys
import types
from dataclasses import replace
from datetime import datetime

import pytest

from fantabot import __main__ as cli
from fantabot import formatter as fmt
from fantabot.clock import SimClock
from fantabot.db import DB
from fantabot.engine import Engine, RoundPlan
from fantabot.highlights import HighlightsError, Video, YouTubeClient, find, matches
from fantabot.models import Fixture
from fantabot.notifier import NotifyEditRejected, NotifyError, TelegramNotifier, check_response
from fantabot.providers.replay import ReplayProvider

T0 = 1_797_000_000
CHAT = -1005862062904


def _fx(home="Inter", away="Torino", hs=3, as_=3, **kw):
    return Fixture(**{**dict(id=1, round=16, start_ts=T0, status="finished", home=home, away=away,
                             home_score=hs, away_score=as_), **kw})


def _v(title, ts=T0 + 18000, channel="@seriea", vid="abc"):
    return Video(vid, title, ts, channel)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    """Nessuna richiesta vera (e curl_cffi non necessario per questi test)."""
    fake = types.SimpleNamespace(requests=types.SimpleNamespace(Session=lambda *a, **k: None))
    monkeypatch.setitem(sys.modules, "curl_cffi", fake)


# ---------------------------------------------------------------- riconoscimento
@pytest.mark.parametrize("title", [
    "INTER-TORINO 3-3 | HIGHLIGHTS | Serie A 2026/27",
    "INTER-TORINO | EXTENDED HIGHLIGHTS | SERIE A 2026/27",
    "Inter-Torino 3-3: gol e highlights",
    "Inter 3-3 Torino, highlights",
    "FC Inter vs Torino FC - Highlights",
])
def test_matches(title):
    assert matches(_fx(), _v(title))


@pytest.mark.parametrize("title", [
    "TORINO-INTER 3-3 | HIGHLIGHTS",                      # casa e trasferta invertite
    "INTER-TORINO 2-0 | HIGHLIGHTS",                      # altro risultato
    "INTER-TORINO 3-3 | HIGHLIGHTS | Primavera",
    "Inter-Torino 3-3, le parole di Chivu",
    "Highlights: Inter-Roma e Milan-Torino",
])
def test_not_matches(title):
    assert not matches(_fx(), _v(title))


def test_match_before_kickoff_aliases_and_accents():
    assert not matches(_fx(), _v("INTER-TORINO | HIGHLIGHTS", ts=T0 - 1))
    assert matches(_fx("Hellas Verona", "Juventus", 0, 1), _v("Verona-Juve 0-1: gol e highlights"))
    assert matches(_fx("Milan", "Atalanta", 3, 2), _v("Milan-Atalanta 3-2: gol e highlights"))


def test_find_prefers_channel_order():
    vids = [_v("Inter-Torino highlights", channel="@skysport", vid="sky"), _v("Inter-Torino highlights", vid="lega")]
    assert find(_fx(), vids, ["@seriea", "@skysport"]).video_id == "lega"
    assert find(_fx(), vids, ["@skysport", "@seriea"]).video_id == "sky"


# ---------------------------------------------------------------- client
class _Resp:
    def __init__(self, data, status=200):
        self._data, self.status_code = data, status

    def json(self):
        return self._data


class _Session:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params, headers))
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def _items(*videos, token=None):
    data = {"items": [{"snippet": {"title": t, "publishedAt": "2020-01-01T00:00:00Z"},
                       "contentDetails": {"videoId": i, "videoPublishedAt": when}} for i, t, when in videos]}
    return _Resp({**data, "nextPageToken": token} if token else data)


def test_client_paginates_caches_and_hides_key():
    db = DB(":memory:")
    yt = YouTubeClient("SECRET", ("@seriea",), cache=db)
    yt._session = s = _Session(
        _Resp({"items": [{"contentDetails": {"relatedPlaylists": {"uploads": "UUx"}}}]}),
        _items(("a", "A", "2026-12-20T20:00:00Z"), token="p2"),
        _items(("b", "B", "2026-12-01T20:00:00Z"), token="p3"))
    since = int(datetime(2026, 12, 10).timestamp())
    assert [v.video_id for v in yt.recent_videos(since)] == ["a", "b"]  # si ferma sotto since
    assert s.calls[2][1]["pageToken"] == "p2"
    assert all("SECRET" not in f"{url}{params}" for url, params, _ in s.calls)
    assert db.meta_get("yt_uploads:@seriea") == "UUx"

    yt._session = _Session(_Resp({"error": {"message": "bad SECRET"}}, 400))
    with pytest.raises(HighlightsError) as exc:
        yt.recent_videos()
    assert "SECRET" not in str(exc.value)
    yt._session = _Session(OSError("SECRET"))
    with pytest.raises(HighlightsError) as exc:
        yt.recent_videos()
    assert "SECRET" not in str(exc.value)


def test_viewable_in_italy():
    yt = YouTubeClient("K", ("@skysport",))
    rules = {"a": {}, "b": {"regionRestriction": {"blocked": ["IT", "FR"]}},
             "c": {"regionRestriction": {"allowed": ["IT"]}}, "d": {"regionRestriction": {"allowed": ["US"]}}}
    yt._session = _Session(_Resp({"items": [{"id": k, "contentDetails": r} for k, r in rules.items()]}))
    assert [v.video_id for v in yt.viewable([_v("x", vid=i) for i in "abcde"])] == ["a", "c"]  # e: rimosso
    assert yt.viewable([]) == []


# ---------------------------------------------------------------- testi
def test_with_highlight_before_source():
    text = fmt.with_source("🏁 resoconto", "SofaScore")
    assert fmt.with_highlight(text, "https://y/1") == (
        '🏁 resoconto\n\n🎬 <a href="https://y/1">Highlights</a>\n\n<code>Fonte: SofaScore</code>')
    assert fmt.with_highlight("x", "u") == 'x\n\n🎬 <a href="u">Highlights</a>'


def test_round_highlight_same_as_rendered(cfg):
    a, b = _fx(), _fx("Roma", "Lazio", 1, 0, id=2)
    links = {1: "https://t.me/c/1/2"}
    text = fmt.round_end(16, [a, b], [], cfg.tz, links=links)
    for videos in ({1: "https://y/1"}, {2: "https://y/2"}):
        fx = a if 1 in videos else b
        assert fmt.with_round_highlight(text, fx, videos[fx.id]) == fmt.round_end(
            16, [a, b], [], cfg.tz, links=links, videos=videos)


# ---------------------------------------------------------------- engine
class Tg:
    def __init__(self):
        self.messages, self.edits, self.fail = {}, 0, None

    def send(self, chat, text):
        self.messages[len(self.messages) + 1] = text
        return len(self.messages)

    def edit(self, chat, msg_id, text):
        if self.fail:
            raise self.fail
        self.edits += 1
        self.messages[msg_id] = text


class FakeYT:
    channels = ["@seriea"]
    blocked = ()

    def __init__(self):
        self.videos, self.calls, self.error = [], 0, None

    def channel_videos(self, handle, since=None):
        return self.videos

    def viewable(self, videos):
        return [v for v in videos if v.video_id not in self.blocked]

    def recent_videos(self, since=None):
        self.calls += 1
        if self.error:
            raise self.error
        return self.videos


@pytest.fixture
def played(cfg, sample_path):
    """Giornata d'esempio giocata fino in fondo, senza video."""
    clock = SimClock(0)
    provider = ReplayProvider(sample_path, clock, "short")
    fixtures = provider.fixtures_final()
    first, last = min(f.start_ts for f in fixtures), max(f.start_ts for f in fixtures)
    db, tg, yt = DB(":memory:"), Tg(), FakeYT()
    db.sync_chats([CHAT], 0)
    engine = Engine(replace(cfg, show_lineups=False), db, provider, tg, clock, youtube=yt)
    clock.advance(first - 86400)
    while clock.now() < last + 3 * 3600:
        engine.tick()
        clock.advance(300)
    assert db.editable(CHAT, "2026/r15:end")
    return engine, db, tg, yt, clock


def _video_for(fx):
    return Video(f"v{fx.id}", f"{fx.home}-{fx.away} | HIGHLIGHTS", fx.start_ts + 9000, "@seriea")


def _next(engine, clock):
    clock.advance(engine.cfg.highlights_interval * 60)
    engine.tick()


def test_highlights_edit_sent_messages(played):
    engine, db, tg, yt, clock = played
    fx = db.finished_since(clock.now() - 48 * 3600)[-1]
    yt.videos = [_video_for(fx)]
    sent = len(tg.messages)
    _next(engine, clock)
    url = f"https://www.youtube.com/watch?v=v{fx.id}"
    report = tg.messages[db.notif_msg_id(CHAT, f"fx{fx.id}:ft")]
    end = tg.messages[db.notif_msg_id(CHAT, "2026/r15:end")]
    assert f'🎬 <a href="{url}">Highlights</a>\n\n<code>Fonte' in report
    assert f'{fmt.score_line(fx)}</a> <a href="{url}">🎬</a>\n' in end
    assert len(tg.messages) == sent and tg.edits == 2
    _next(engine, clock)  # niente modifiche ripetute
    assert tg.edits == 2


def test_channel_removed_replaces_link(played):
    engine, db, tg, yt, clock = played
    fx = db.finished_since(clock.now() - 48 * 3600)[-1]
    yt.videos = [_video_for(fx)]
    _next(engine, clock)
    yt.channels = ["@skysport"]
    yt.videos = [replace(_video_for(fx), video_id="sky", channel="@skysport")]
    engine = Engine(engine.cfg, db, engine.provider, tg, clock, youtube=yt)  # riavvio
    _next(engine, clock)
    for key, n in ((f"fx{fx.id}:ft", 1), ("2026/r15:end", 1)):
        text = tg.messages[db.notif_msg_id(CHAT, key)]
        assert text.count("youtube.com") == n and "watch?v=sky" in text


def test_blocked_video_is_ignored(played):
    engine, db, tg, yt, clock = played
    fx = db.finished_since(clock.now() - 48 * 3600)[-1]
    yt.videos, yt.blocked = [_video_for(fx)], (f"v{fx.id}",)
    _next(engine, clock)
    assert db.highlight(fx.id) is None and tg.edits == 0


def test_edit_failures(played):
    engine, db, tg, yt, clock = played
    fx = db.finished_since(clock.now() - 48 * 3600)[-1]
    yt.videos = [_video_for(fx)]
    tg.fail = NotifyError("rete")
    _next(engine, clock)
    assert db.highlight(fx.id) and tg.edits == 0
    tg.fail = None
    _next(engine, clock)  # si riprova
    assert tg.edits == 2


def test_edit_rejected_is_not_retried(played):
    engine, db, tg, yt, clock = played
    fx = db.finished_since(clock.now() - 48 * 3600)[-1]
    yt.videos = [_video_for(fx)]
    tg.fail = NotifyEditRejected("cancellato")
    _next(engine, clock)
    assert db.editable(CHAT, f"fx{fx.id}:ft") is None
    tg.fail = None
    _next(engine, clock)
    assert tg.edits == 0


def test_youtube_error_does_not_stop_bot(played):
    engine, db, tg, yt, clock = played
    yt.error = HighlightsError("HTTP 403 quota")
    _next(engine, clock)
    assert db.last_event("highlight_error", clock.now())["detail"] == "HTTP 403 quota"
    assert "🎬 Highlights trovati: 0 (errori di YouTube: 1)" in engine._summary_lines(clock.now() - 60, clock.now())


def test_stops_after_window(played):
    engine, db, tg, yt, clock = played
    clock.advance(49 * 3600)
    before = yt.calls
    engine._maybe_highlights(clock.now())
    assert yt.calls == before


def test_known_highlight_is_in_new_messages(played):
    engine, db, tg, yt, clock = played
    fixtures = db.season_round(2026, 15)
    fx = next(f for f in fixtures if f.status == "finished")
    db.save_highlight(fx.id, "https://y/1", "t", "@seriea", 1)
    assert '<a href="https://y/1">Highlights</a>' in engine._render_report(fx, clock.now())
    plan = RoundPlan.build(fixtures, engine.cfg.recovery_days)
    assert '<a href="https://y/1">🎬</a>' in engine.round_end_text(15, plan, CHAT)


def test_rename_fixture_moves_highlight():
    db = DB(":memory:")
    db.upsert_fixture(_fx(id=-5), 1)
    db.save_highlight(-5, "u", "t", "c", 1)
    db.rename_fixture(-5, 7)
    assert db.highlight(7) == "u" and db.highlight(-5) is None


# ---------------------------------------------------------------- Telegram
def test_telegram_edit():
    class S:
        calls = []

        def post(self, url, json=None, timeout=None):
            self.calls.append((url, json))
            return _Resp({"ok": False, "description": "Bad Request: message is not modified: ..."}, 400)

    n = TelegramNotifier.__new__(TelegramNotifier)
    n._session, n._url, n._timeout = S(), "x", 1
    n.edit(1, 2, "t")
    assert S.calls[0][0] == "x/editMessageText" and S.calls[0][1]["message_id"] == 2
    with pytest.raises(NotifyEditRejected):
        check_response(400, {"ok": False, "description": "Bad Request: message to edit not found"})


# ---------------------------------------------------------------- comandi
def test_repost_round(cfg, sample_path, tmp_path, monkeypatch, capsys):
    fixtures = [f for f in ReplayProvider(sample_path, SimClock(0), "short").fixtures_final()]
    last = max(f.start_ts for f in fixtures)
    cfg = replace(cfg, db_path=tmp_path / "x.db", admin_chat_id=42, chat_ids=(CHAT,), telegram_token="t")
    db = DB(cfg.db_path)
    for f in fixtures:
        db.upsert_fixture(f, 1)
        db.mark(CHAT, f"fx{f.id}:ft", "sent", 1, 100)
    clock = SimClock(last + 86400)
    yt, out = FakeYT(), []
    yt.videos = [_video_for(f) for f in fixtures if f.status == "finished"]
    monkeypatch.setattr(cli, "RealClock", lambda: clock)
    monkeypatch.setattr(cli, "_youtube", lambda *a: yt)
    monkeypatch.setattr(cli, "_sofascore", lambda c: ReplayProvider(sample_path, clock, "short"))
    monkeypatch.setattr(cli.time, "sleep", lambda s: None)
    monkeypatch.setattr(TelegramNotifier, "send", lambda self, chat, text: out.append((chat, text)))
    monkeypatch.setattr(cli, "load_config", lambda *a, **k: cfg)
    assert cli.main(["repost-round"]) == 0
    chat, text = out[0]
    assert chat == 42 and "15ª giornata terminata" in text and "🔝" in text and "https://t.me/c/5862062904/100" in text
    assert text.count("🎬") == len(yt.videos)
    assert cli.main(["repost-round", "--dry-run"]) == 0 and len(out) == 1
    capsys.readouterr()
    assert cli.main(["highlights-check"]) == 0
    assert "nessun video" not in capsys.readouterr().out
    assert cli.main(["repost-round", "--round", "3"]) == 1
