"""FantaBot — notifiche Telegram sulla giornata di Serie A per gruppi di fantacalcio."""
from pathlib import Path

# Versione unica nel file VERSION alla radice del progetto.
try:
    __version__ = (Path(__file__).resolve().parent.parent / "VERSION").read_text(encoding="utf-8").strip()
except OSError:
    __version__ = "sconosciuta"
