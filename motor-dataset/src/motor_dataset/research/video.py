"""Metadados de páginas de vídeo via yt-dlp (extra ``video``); nunca baixa vídeo.

Cada página passa por robots.txt/TDM antes de o yt-dlp tocá-la, e cada faixa de
legenda antes de ser lida. Legendas VTT são lidas pelo ``Fetcher`` do projeto,
com limite de tamanho, e servem apenas para propor intervalos relevantes.

Limitação: as requisições internas do yt-dlp (APIs do site, redirecionamentos e
a própria busca) não passam pela guarda SSRF, pela verificação de conformidade
nem pelo controle de ritmo. Em ambientes hostis use um proxy de saída.

Todo metadado devolvido pelo site é tratado como não confiável.
"""

from __future__ import annotations

import html
import math
import re
import unicodedata
from dataclasses import dataclass
from itertools import islice
from urllib.parse import urlsplit

from ..models import Candidate
from .compliance import ComplianceChecker
from .sources import SourceError

MAX_VTT_BYTES = 2_000_000
MAX_CUES = 20_000
MAX_CUE_CHARS = 2_000
MAX_URL_CHARS = 8_192
MAX_TITLE_CHARS = 500
MAX_SNIPPET_CHARS = 2_000
MAX_LANGUAGES = 300
MAX_TRACKS_PER_LANGUAGE = 20
MAX_FORMATS = 2_000
MAX_DIMENSION = 100_000
MAX_DURATION_S = 10_000_000
MAX_CAPTION_ATTEMPTS = 3

PADDING_S = 5.0
MERGE_GAP_S = 2.5
MAX_WINDOW_S = 30.0
FALLBACK_WINDOW_S = 20.0
FALLBACK_SPACING_S = 60.0
FALLBACK_SOURCE = "fallback:espacado"

INSTALL_HINT = "yt-dlp não está instalado; instale o extra com `pip install 'motor-dataset[video]'`"

_LANGUAGE = re.compile(r"[A-Za-z0-9_-]{1,35}")
_SEARCH_PREFIX = re.compile(r"[a-z]{1,20}search(date)?")
_STAMP = r"(?:(\d{1,5}):)?([0-5]\d):([0-5]\d)[.,](\d{3})"
_TIMING = re.compile(rf"{_STAMP}[ \t]+-->[ \t]+{_STAMP}(?!\d)")
_TAGS = re.compile(r"<[^<>]*>")
_SEPARATORS = re.compile(r"[^\w]+")
_STOPWORDS = frozenset(
    "an and are as at be by for from in is it of on or the to with "
    "ao aos as com da das de do dos em na nas no nos os ou para pela pelo por que se sem um uma".split()
)


@dataclass(frozen=True)
class _Track:
    language: str
    origin: str  # "manual" ou "automatica"
    url: str


@dataclass(frozen=True)
class _Video:
    url: str
    title: str
    snippet: str
    duration_s: float | None
    width: int | None
    height: int | None
    license: str | None
    tracks: tuple[_Track, ...]


class VideoMetadataProvider:
    """Páginas de vídeo explícitas e/ou busca por prefixo do yt-dlp (ex.: ``ytsearch``).

    ``checker`` é obrigatório e deve usar um ``Fetcher`` com a guarda SSRF ativa;
    o mesmo ``Fetcher`` lê as legendas. URLs recusadas ou ilegíveis ficam em
    ``skipped`` como pares ``(url, motivo)``.
    """

    name = "video"

    def __init__(
        self,
        checker: ComplianceChecker,
        urls: tuple[str, ...] | list[str] = (),
        search_prefix: str | None = None,
        languages: tuple[str, ...] | list[str] = ("pt", "en"),
        max_segments: int = 20,
        timeout: float = 15.0,
    ):
        if checker is None:
            raise ValueError("checker é obrigatório: a página é verificada antes do yt-dlp")
        if isinstance(urls, str) or isinstance(languages, str):
            raise ValueError("urls e languages devem ser listas")
        if not urls and not search_prefix:
            raise ValueError("informe URLs de vídeo ou um prefixo de busca")
        if search_prefix is not None and not _SEARCH_PREFIX.fullmatch(search_prefix):
            raise ValueError(f"prefixo de busca inválido: {search_prefix!r}")
        if max_segments < 1:
            raise ValueError("max_segments deve ser positivo")
        self.checker = checker
        self.urls = tuple(urls)
        self.search_prefix = search_prefix
        self.languages = tuple(languages)
        self.max_segments = max_segments
        self.timeout = timeout
        self.skipped: list[tuple[str, str]] = []
        self._videos: dict[str, _Video | None] = {}
        self._captions: dict[str, list[tuple[float, float, str]]] = {}

    def search(self, query: str, modality: str, limit: int) -> list[Candidate]:
        if modality != "video" or limit < 1:
            return []
        youtube_dl = _youtube_dl()
        found: dict[str, Candidate] = {}
        for url in self.urls:
            if len(found) >= limit:
                if (url, "limite_por_consulta") not in self.skipped:
                    self._skip(url, "limite_por_consulta")
                continue
            self._add(found, youtube_dl, url, query)
        if self.search_prefix and len(found) < limit:
            for url in self._search_urls(youtube_dl, query, limit):
                if len(found) >= limit:
                    break
                self._add(found, youtube_dl, url, query)
        return list(found.values())

    def _add(self, found: dict[str, Candidate], youtube_dl, url: str, query: str) -> None:
        if url not in self._videos:
            self._videos[url] = self._inspect(youtube_dl, url)
        video = self._videos[url]
        if video is None or video.url in found:
            return
        segments = self._segments(video, query)
        found[video.url] = Candidate(
            url=video.url,
            modality="video",
            source_provider=self.name,
            query=query,
            title=video.title,
            snippet=video.snippet,
            width=video.width,
            height=video.height,
            duration_s=video.duration_s,
            license=video.license,
            segments=segments,
            caption_languages=tuple(sorted({track.language for track in video.tracks})),
        )

    def _extract(self, youtube_dl, target: str, entries: int = 0) -> tuple[object, list]:
        """``process=False`` impede o yt-dlp de seguir para URLs ainda não verificadas."""
        options = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist",
            "noplaylist": True,
            "cachedir": False,
            "ignore_no_formats_error": True,
            "socket_timeout": self.timeout,
            "http_headers": {"User-Agent": self.checker.user_agent},
        }
        with youtube_dl(options) as ydl:
            info = ydl.extract_info(target, download=False, process=False)
            listed: list = []
            if entries and isinstance(info, dict):
                # O gerador de resultados é consumido com o yt-dlp ainda aberto.
                listed = list(islice(info.get("entries") or (), entries))
        return info, listed

    def _search_urls(self, youtube_dl, query: str, limit: int) -> list[str]:
        try:
            _, entries = self._extract(youtube_dl, f"{self.search_prefix}{limit}:{query}", limit)
        except Exception as error:  # o yt-dlp levanta tipos variados
            raise SourceError(f"a busca do yt-dlp falhou: {str(error)[:300]}") from error
        urls: dict[str, None] = {}
        for entry in entries:
            if isinstance(entry, dict):
                url = _web_url(entry.get("webpage_url")) or _web_url(entry.get("url"))
                if url:
                    urls[url] = None
        return list(urls)

    def _inspect(self, youtube_dl, url: str) -> _Video | None:
        if not _web_url(url):
            return self._skip(url, "url_invalida")
        result = self.checker.check(url, "video")
        if result.reasons or not result.final_url:
            return self._skip(url, ",".join(result.reasons) or "nao_aprovada")
        try:
            info, _ = self._extract(youtube_dl, result.final_url)
        except Exception as error:  # o yt-dlp levanta tipos variados
            return self._skip(url, f"falha_do_yt_dlp: {str(error)[:300]}")
        if not isinstance(info, dict) or info.get("_type", "video") != "video":
            return self._skip(url, "nao_e_um_video_unico")
        width, height = _resolution(info)
        return _Video(
            # ``webpage_url`` vem do site; só a URL verificada é confiável.
            url=result.final_url,
            title=_clean(info.get("title"), MAX_TITLE_CHARS),
            snippet=_clean(info.get("description"), MAX_SNIPPET_CHARS),
            duration_s=_duration(info.get("duration")),
            width=width,
            height=height,
            license=_clean(info.get("license"), MAX_TITLE_CHARS) or None,
            tracks=_tracks(info),
        )

    def _skip(self, url: str, reason: str) -> None:
        # Texto de terceiros pode conter surrogates, que impediriam gravar o manifesto.
        self.skipped.append(tuple(value.encode("utf-8", "replace").decode() for value in (url, reason)))
        return None

    def _segments(self, video: _Video, query: str) -> tuple[tuple[float, float, str], ...]:
        terms = _tokens(query)
        if terms:
            for track in _select(video.tracks, self.languages)[:MAX_CAPTION_ATTEMPTS]:
                found = caption_intervals(self._cues(track), terms, video.duration_s, self.max_segments)
                if found:
                    source = f"legenda:{track.language}:{track.origin}"
                    return tuple((start, end, source) for start, end in found)
        return tuple(
            (start, end, FALLBACK_SOURCE) for start, end in spaced_windows(video.duration_s, self.max_segments)
        )

    def _cues(self, track: _Track) -> list[tuple[float, float, str]]:
        if track.url not in self._captions:
            self._captions[track.url] = self._fetch_cues(track.url)
        return self._captions[track.url]

    def _fetch_cues(self, url: str) -> list[tuple[float, float, str]]:
        reason, response = self.checker.fetch_approved(url, "text", MAX_VTT_BYTES + 1)
        if response is None:
            self._skip(url, reason)
            return []
        if len(response.body) > MAX_VTT_BYTES:
            self._skip(url, "legenda_grande_demais")
            return []
        return parse_vtt(response.body.decode("utf-8-sig", "replace"))


def parse_vtt(content: str) -> list[tuple[float, float, str]]:
    """Cues ``(início_s, fim_s, texto)``; blocos malformados são ignorados."""
    cues: list[tuple[float, float, str]] = []
    lines = iter(content.splitlines())
    for line in lines:
        match = _TIMING.match(line.strip())
        if not match:
            continue
        start, end = _seconds(match.groups()[:4]), _seconds(match.groups()[4:])
        parts: list[str] = []
        size = 0
        for text in lines:
            if not text.strip():
                break
            if size < MAX_CUE_CHARS:
                parts.append(text[: MAX_CUE_CHARS - size])
                size += len(parts[-1])
        text = " ".join(html.unescape(_TAGS.sub(" ", " ".join(parts))).split())
        if text and end > start:
            cues.append((start, end, text))
            if len(cues) >= MAX_CUES:
                break
    return cues


def caption_intervals(
    cues: list[tuple[float, float, str]],
    terms: set[str],
    duration_s: float | None,
    max_segments: int,
) -> list[tuple[float, float]]:
    """Janelas em torno das cues que citam termos da consulta, em ordem cronológica."""
    windows: list[tuple[float, float, set[str]]] = []
    for start, end, text in sorted(cues):
        matched = terms & _tokens(text)
        if not matched:
            continue
        begin = max(0.0, start - PADDING_S)
        finish = min(end + PADDING_S, begin + MAX_WINDOW_S)
        if duration_s is not None:
            finish = min(finish, duration_s)
        if finish <= begin:
            continue
        if windows:
            first, last, previous = windows[-1]
            merged = max(last, finish)
            if begin - last <= MERGE_GAP_S and merged - first <= MAX_WINDOW_S:
                windows[-1] = (first, merged, previous | matched)
                continue
        windows.append((begin, finish, matched))
    best = sorted(windows, key=lambda window: (-len(window[2]), window[0]))[:max_segments]
    return sorted((start, end) for start, end, _ in best)


def spaced_windows(duration_s: float | None, max_segments: int) -> list[tuple[float, float]]:
    """Janelas igualmente espaçadas, cerca de uma por minuto, quando falta evidência."""
    if duration_s is None or duration_s <= 0:
        return []
    length = min(duration_s, FALLBACK_WINDOW_S)
    count = min(max_segments, max(1, math.ceil(duration_s / FALLBACK_SPACING_S)))
    last = duration_s - length
    starts = [last / 2] if count == 1 else [index * last / (count - 1) for index in range(count)]
    return [(start, min(duration_s, start + length)) for start in starts]


def _youtube_dl():
    try:
        from yt_dlp import YoutubeDL
    except ImportError as error:
        raise SourceError(INSTALL_HINT) from error
    return YoutubeDL


def _seconds(groups: tuple) -> float:
    hours, minutes, seconds, millis = (int(value or 0) for value in groups)
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _tokens(text: str) -> set[str]:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(char for char in decomposed if not unicodedata.combining(char))
    return {token for token in _SEPARATORS.split(plain) if len(token) > 1} - _STOPWORDS


def _clean(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value[:limit].encode("utf-8", "replace").decode("utf-8")


def _web_url(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > MAX_URL_CHARS:
        return None
    try:
        value.encode("utf-8")
        parts = urlsplit(value)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and "@" not in parts.netloc
        parts.port  # porta inválida levanta ValueError
    except ValueError:
        return None
    return value if valid else None


def _duration(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # A comparação também recusa NaN, infinitos e inteiros gigantes.
    return float(value) if 0 < value <= MAX_DURATION_S else None


def _dimension(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not (1 <= value <= MAX_DIMENSION) or value != int(value):
        return None
    return int(value)


def _resolution(info: dict) -> tuple[int | None, int | None]:
    """Maior resolução entre o próprio item e os formatos anunciados."""
    formats = info.get("formats")
    items = [info, *(formats[:MAX_FORMATS] if isinstance(formats, list) else [])]
    sizes = [
        (width, height)
        for item in items
        if isinstance(item, dict)
        and (width := _dimension(item.get("width")))
        and (height := _dimension(item.get("height")))
    ]
    return max(sizes, key=lambda size: size[0] * size[1]) if sizes else (None, None)


def _tracks(info: dict) -> tuple[_Track, ...]:
    """Faixas VTT; as manuais vêm antes das automáticas."""
    tracks: list[_Track] = []
    for key, origin in (("subtitles", "manual"), ("automatic_captions", "automatica")):
        available = info.get(key)
        if not isinstance(available, dict):
            continue
        for language, formats in islice(available.items(), MAX_LANGUAGES):
            if not (isinstance(language, str) and _LANGUAGE.fullmatch(language) and isinstance(formats, list)):
                continue
            for item in formats[:MAX_TRACKS_PER_LANGUAGE]:
                if isinstance(item, dict) and item.get("ext") == "vtt" and (url := _web_url(item.get("url"))):
                    tracks.append(_Track(language, origin, url))
                    break
    return tuple(tracks)


def _select(tracks: tuple[_Track, ...], languages: tuple[str, ...]) -> list[_Track]:
    """Por idioma pedido (exato antes do regional), com a faixa manual primeiro."""
    selected: dict[str, _Track] = {}
    for requested in (language.casefold() for language in languages):
        matches = [
            track
            for track in tracks
            if track.language.casefold() == requested or track.language.casefold().startswith(f"{requested}-")
        ]
        matches.sort(key=lambda t: (t.origin != "manual", t.language.casefold() != requested, t.language))
        for track in matches[:1]:
            selected[track.url] = track
    return list(selected.values())
