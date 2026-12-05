"""Provedores de descoberta. Retornam metadados; nunca baixam mídia."""

from __future__ import annotations

import json
import re
from dataclasses import fields
from pathlib import Path
from typing import Protocol
from urllib.parse import urlencode, urljoin, urlsplit

from ..models import Candidate
from .http import Fetcher, FetchError

MAX_SEARCH_BYTES = 5_000_000
_CATEGORIES = {"text": "general", "image": "images", "video": "videos"}


class SourceError(RuntimeError):
    """O provedor não pôde ser consultado ou devolveu dados inválidos."""


class SourceProvider(Protocol):
    def search(self, query: str, modality: str, limit: int) -> list[Candidate]: ...


def parse_duration(value: object) -> float | None:
    """Aceita segundos ou ``[hh:]mm:ss``."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if 0 <= value < 1e9 else None
    if not isinstance(value, str) or not re.fullmatch(r"\d{1,6}(:\d{1,2}){0,2}(\.\d+)?", value.strip()):
        return None
    seconds = 0.0
    for part in value.strip().split(":"):
        seconds = seconds * 60 + float(part)
    return seconds


def parse_resolution(value: object) -> tuple[int | None, int | None]:
    match = re.search(r"(\d{1,6})\s*[x×]\s*(\d{1,6})", str(value or ""))
    return (int(match[1]), int(match[2])) if match else (None, None)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


class SearxngProvider:
    """Instância SearXNG com o formato JSON habilitado."""

    name = "searxng"

    def __init__(self, base_url: str, fetcher: Fetcher):
        self.base_url = base_url.rstrip("/") + "/"
        self.fetcher = fetcher

    def search(self, query: str, modality: str, limit: int) -> list[Candidate]:
        found: list[Candidate] = []
        seen: set[str] = set()
        page = 1
        while len(found) < limit and page <= 10:
            added = 0
            try:
                items = self._page(query, modality, page)
            except (SourceError, FetchError):
                if page == 1:
                    raise
                break  # mantém o que as páginas anteriores devolveram
            for item in items:
                candidate = self._candidate(item, query, modality)
                if candidate and candidate.url not in seen:
                    seen.add(candidate.url)
                    found.append(candidate)
                    added += 1
            if not added:
                break
            page += 1
        return found[:limit]

    def _page(self, query: str, modality: str, page: int) -> list:
        parameters = urlencode(
            {"q": query, "format": "json", "categories": _CATEGORIES[modality], "pageno": page}
        )
        response = self.fetcher.request("GET", f"{self.base_url}search?{parameters}", MAX_SEARCH_BYTES)
        if response.status != 200:
            raise SourceError(f"SearXNG respondeu {response.status} (o formato JSON está habilitado?)")
        try:
            results = json.loads(response.body)["results"]
        except (ValueError, KeyError, TypeError, RecursionError) as error:
            raise SourceError("resposta do SearXNG não é o JSON esperado") from error
        if not isinstance(results, list):
            raise SourceError("resposta do SearXNG não é o JSON esperado")
        return results

    def _candidate(self, item: object, query: str, modality: str) -> Candidate | None:
        if not isinstance(item, dict):
            return None
        url = _text(item.get("img_src" if modality == "image" else "url")).strip()
        if not url:
            return None
        # "//host/arquivo" não deve herdar o http de uma instância local.
        if url.startswith("//"):
            url = f"https:{url}"
        duration = item.get("length")
        if duration in (None, ""):
            duration = item.get("duration")
        try:
            url = urljoin(self.base_url, url)
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname:
                return None
            width, height = parse_resolution(item.get("resolution"))
            return Candidate(
                url=url,
                modality=modality,
                source_provider=self.name,
                query=query,
                title=_text(item.get("title")),
                snippet=_text(item.get("content")),
                width=width,
                height=height,
                duration_s=parse_duration(duration),
                license=_text(item.get("license")) or None,
            )
        except ValueError:
            return None


class JsonlProvider:
    """Índice local ou exportação de índice público: um candidato JSON por linha.

    Linhas com ``query`` só respondem àquela consulta.
    """

    name = "jsonl"

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def search(self, query: str, modality: str, limit: int) -> list[Candidate]:
        allowed = {item.name for item in fields(Candidate)}
        found: list[Candidate] = []
        try:
            # Só "\n" separa registros: U+2028 é válido dentro de uma string JSON.
            lines = self.path.read_text(encoding="utf-8-sig").split("\n")
        except (OSError, UnicodeError) as error:
            raise SourceError(f"não foi possível ler {self.path}: {error}") from error
        for number, line in enumerate(lines, start=1):
            if not line.strip() or len(found) >= limit:
                continue
            try:
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("cada linha deve ser um objeto JSON")
                unknown = set(data) - allowed
                if unknown:
                    raise ValueError(f"campos desconhecidos: {sorted(unknown)}")
                data.setdefault("source_provider", self.name)
                candidate = Candidate(**{**data, "query": data.get("query") or query})
            except (ValueError, TypeError, RecursionError) as error:
                raise SourceError(f"{self.path}, linha {number}: {error}") from error
            if candidate.modality == modality and candidate.query == query:
                found.append(candidate)
        return found
