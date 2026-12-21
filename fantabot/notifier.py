"""Invio dei messaggi: Telegram (Bot API) oppure console (replay / prove)."""
from __future__ import annotations

import logging
import time
from zoneinfo import ZoneInfo

from .clock import Clock
from .formatter import to_plain, when_it

log = logging.getLogger(__name__)


class NotifyError(Exception):
    pass


class NotifyPermanentError(NotifyError):
    """Telegram rifiuta la chat in modo definitivo: riprovare non serve."""


class NotifyEditRejected(NotifyError):
    """Il messaggio non si può più modificare (cancellato o non modificabile): riprovare non serve."""


def check_response(status: int, data: dict) -> int | None:
    """Esito di sendMessage: None se riuscito, secondi di attesa se 429, eccezione altrimenti."""
    if data.get("ok"):
        return None
    params = data.get("parameters") or {}
    description = data.get("description") or ""
    if params.get("migrate_to_chat_id"):
        raise NotifyPermanentError(
            f"il gruppo è diventato un supergruppo, il nuovo id è {params['migrate_to_chat_id']}")
    if status == 429 and params.get("retry_after"):
        return int(params["retry_after"])
    if status == 403 or (status == 400 and "chat not found" in description.lower()):
        raise NotifyPermanentError(f"Telegram HTTP {status}: {description} (bot rimosso dal gruppo o chat inesistente)")
    low = description.lower()
    if status == 400 and ("message to edit not found" in low or "message can't be edited" in low):
        raise NotifyEditRejected(f"Telegram HTTP {status}: {description}")
    raise NotifyError(f"Telegram HTTP {status}: {description}")


class TelegramNotifier:
    """Invio e modifica tramite https://api.telegram.org/bot<token>/sendMessage e editMessageText.

    Il bot non legge messaggi né comandi: serve solo che sia membro del gruppo.
    """

    def __init__(self, token: str, timeout: int = 20) -> None:
        from curl_cffi import requests as cffi_requests

        self._session = cffi_requests.Session()
        self._url = f"https://api.telegram.org/bot{token}"
        self._timeout = timeout

    def send(self, chat_id: int, text: str) -> int | None:
        """Invia il messaggio e restituisce il suo message_id (serve per i link ai messaggi)."""
        return (self._post("sendMessage", {"chat_id": chat_id}, text) or {}).get("message_id")

    def edit(self, chat_id: int, msg_id: int, text: str) -> None:
        """Sostituisce il testo di un messaggio già inviato dal bot (senza notifica al gruppo)."""
        self._post("editMessageText", {"chat_id": chat_id, "message_id": msg_id}, text)

    def _post(self, method: str, target: dict, text: str) -> dict | None:
        payload = {**target, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
        for attempt in range(3):
            try:
                resp = self._session.post(f"{self._url}/{method}", json=payload, timeout=self._timeout)
            except Exception as exc:
                # Il messaggio d'errore può contenere l'URL con il token: non lo propaghiamo.
                raise NotifyError(f"errore di rete verso Telegram ({type(exc).__name__})") from None
            try:
                data = resp.json()
            except ValueError:
                raise NotifyError(f"risposta Telegram non valida (HTTP {resp.status_code})") from None
            if (not data.get("ok") and "parse_mode" in payload
                    and "can't parse entities" in (data.get("description") or "").lower()):
                # HTML rifiutato (tag non supportato, escape sbagliato): meglio il testo semplice che niente
                log.warning("Telegram rifiuta l'HTML (%s): reinvio in testo semplice", data.get("description"))
                payload = {k: v for k, v in payload.items() if k != "parse_mode"}
                payload["text"] = to_plain(text)
                continue
            if "message is not modified" in (data.get("description") or "").lower():
                return None  # il testo era già quello
            retry_after = check_response(resp.status_code, data)
            if retry_after is None:
                return data.get("result")
            if attempt == 2:
                raise NotifyError("Telegram HTTP 429: troppe richieste")
            log.warning("Telegram: troppe richieste, attendo %ss", retry_after)
            time.sleep(retry_after + 1)


class ConsoleNotifier:
    """Stampa i messaggi a terminale, con l'ora (simulata) di invio."""

    def __init__(self, clock: Clock, tz: ZoneInfo, strip_html: bool = True) -> None:
        self._clock = clock
        self._tz = tz
        self._strip = strip_html
        self.sent: list[tuple[int, int, str]] = []

    def send(self, chat_id: int, text: str) -> None:
        now = self._clock.now()
        self.sent.append((now, chat_id, text))
        stamp = when_it(now, self._tz)
        body = to_plain(text) if self._strip else text
        print(f"──── [{stamp}] chat {chat_id} ────\n{body}\n", flush=True)

    def edit(self, chat_id: int, msg_id: int, text: str) -> None:
        body = to_plain(text) if self._strip else text
        print(f"──── modifica del messaggio {msg_id}, chat {chat_id} ────\n{body}\n", flush=True)
