"""Pontuação preliminar, calculada apenas sobre metadados."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from ..models import Candidate

OPEN_LICENSES = ("cc0", "cc-by", "cc-by-sa", "mit", "apache-2.0", "public-domain", "odc-by", "odbl")
_TRACKING = ("utm_", "fbclid", "gclid")
# Desconto em ``score_preliminary`` por caso confuso distinto encontrado.
CONFUSING_PENALTY = 0.25


def canonical_url(url: str) -> str:
    """Chave de deduplicação: sem fragmento, porta padrão ou rastreadores."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return url.strip()
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if port is not None and port == {"http": 80, "https": 443}.get(scheme):
        netloc = netloc.rsplit(":", 1)[0]
    query = parts.query
    pairs = parse_qsl(query, keep_blank_values=True)
    kept = [pair for pair in pairs if not pair[0].lower().startswith(_TRACKING)]
    if len(kept) != len(pairs):
        query = urlencode(kept)
    return urlunsplit((scheme, netloc, parts.path or "/", query, ""))


def normalize_license(value: str | None) -> str | None:
    """``"CC BY 4.0"`` e ``"cc-by-2.0-fr"`` viram ``"cc-by"``."""
    if not value or not value.strip():
        return None
    text = re.sub(r"[\s_]+", "-", value.strip().lower())
    # Versão e porte de jurisdição ("cc-by-2.0-fr") são descartados.
    return re.sub(r"^(cc-[a-z-]+?|cc0|odbl|odc-by)-\d+(\.\d+)?(-(?!(?:nc|nd|sa)$)[a-z]{2,3})?$", r"\1", text)


def _tokens(text: str) -> set[str]:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return {token for token in re.findall(r"[a-z0-9]+", plain) if len(token) > 2}


def words(text: str) -> str:
    """Palavras sem acentos nem caixa, cercadas por espaços."""
    decomposed = unicodedata.normalize("NFKD", text)
    plain = "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()
    return f" {' '.join(re.findall(r'[^\W_]+', plain))} "


def confusing_matches(candidate: Candidate, cases: tuple[str, ...]) -> list[str]:
    """Casos confusos (negativos difíceis) presentes no título, trecho ou URL.

    Cada caso é um termo ou uma expressão, comparado por palavras inteiras, na
    ordem, sem distinguir acentos nem caixa; a pontuação entre palavras é
    ignorada. Uma expressão não atravessa campos.
    """
    fields = [words(text) for text in (candidate.title, candidate.snippet, unquote(candidate.url))]
    found: dict[str, str] = {}
    for case in cases:
        pattern = words(case)
        if pattern.strip() and any(pattern in text for text in fields):
            found.setdefault(pattern, case)
    return list(found.values())


def score(candidate: Candidate, confusing_cases: tuple[str, ...] = ()) -> dict[str, float]:
    """``score_preliminary`` = 0,6 relevância + 0,25 licença + 0,15 metadados,
    menos ``CONFUSING_PENALTY`` por caso confuso distinto, nunca abaixo de zero.
    """
    wanted = _tokens(candidate.query)
    seen = _tokens(f"{candidate.title} {candidate.snippet} {candidate.url}")
    relevance = len(wanted & seen) / len(wanted) if wanted else 0.0
    license_name = normalize_license(candidate.license)
    license_score = 1.0 if license_name in OPEN_LICENSES else 0.3 if license_name else 0.0
    expected = {
        "text": (candidate.title, candidate.snippet),
        "image": (candidate.title, candidate.width, candidate.height),
        "video": (candidate.title, candidate.duration_s, candidate.width, candidate.height),
    }[candidate.modality]
    completeness = sum(value not in (None, "") for value in expected) / len(expected)
    return {
        "score_relevance": relevance,
        "score_license": license_score,
        "score_metadata": completeness,
        "score_preliminary": max(
            0.0,
            0.6 * relevance + 0.25 * license_score + 0.15 * completeness
            - CONFUSING_PENALTY * len(confusing_matches(candidate, confusing_cases)),
        ),
    }
