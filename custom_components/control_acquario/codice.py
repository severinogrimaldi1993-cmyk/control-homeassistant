"""Il codice da incollare: indirizzo di Control e chiave insieme (https://indirizzo#control_...)."""

import re
from urllib.parse import urlsplit


def leggi_codice(testo: str) -> tuple[str, str] | None:
    """Ritorna (indirizzo, chiave), o None se il codice non e' valido."""
    pezzi = (testo or "").strip().split("#")
    if len(pezzi) != 2 or not re.fullmatch(r"control_[A-Za-z0-9_-]{40,60}", pezzi[1]):
        return None
    u = urlsplit(pezzi[0])
    if u.scheme != "https" or not u.hostname or u.username or u.path.strip("/") or u.query:
        return None
    return f"https://{u.netloc}", pezzi[1]
