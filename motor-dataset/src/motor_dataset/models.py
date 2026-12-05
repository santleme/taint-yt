"""Tipos compartilhados entre pesquisa e manifesto."""

from __future__ import annotations

from dataclasses import dataclass

MODALITIES = ("text", "image", "video")


@dataclass(frozen=True)
class Candidate:
    """Fonte descoberta; contém apenas metadados, nunca o conteúdo."""

    url: str
    modality: str
    source_provider: str
    query: str = ""
    title: str = ""
    snippet: str = ""
    mime_type: str | None = None
    size_bytes: int | None = None
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    license: str | None = None
    # Intervalos propostos ``(início_s, fim_s, origem)`` e idiomas de legenda.
    segments: tuple[tuple[float, float, str], ...] = ()
    caption_languages: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        self._normalize_sequences()
        for name in ("url", "modality", "source_provider", "query", "title", "snippet", "mime_type", "license"):
            value = getattr(self, name)
            if value is None and name in ("mime_type", "license"):
                continue
            if not isinstance(value, str):
                raise ValueError(f"{name} deve ser texto")
            value.encode("utf-8")  # recusa surrogates isolados
        for name in ("size_bytes", "width", "height", "duration_s"):
            value = getattr(self, name)
            kinds = (int, float) if name == "duration_s" else (int,)
            if value is not None and (isinstance(value, bool) or not isinstance(value, kinds)):
                raise ValueError(f"{name} deve ser numérico")
        if self.modality not in MODALITIES:
            raise ValueError(f"modalidade inválida: {self.modality!r}")
        if not self.url:
            raise ValueError("candidato sem URL")
        for name in ("size_bytes", "width", "height", "duration_s"):
            value = getattr(self, name)
            if value is not None and not 0 <= value < 2**53:
                raise ValueError(f"{name} fora do intervalo")

    def _normalize_sequences(self) -> None:
        """Aceita listas (JSONL) e guarda tuplas imutáveis e validadas."""
        if not isinstance(self.segments, (list, tuple)) or not isinstance(self.caption_languages, (list, tuple)):
            raise ValueError("segments e caption_languages devem ser listas")
        segments = []
        for item in self.segments:
            if not isinstance(item, (list, tuple)) or len(item) != 3:
                raise ValueError("cada segmento é (início_s, fim_s, origem)")
            start, end, source = item
            numbers = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, end))
            if not (numbers and 0 <= start < end < 2**53 and isinstance(source, str)):
                raise ValueError("segmento inválido")
            source.encode("utf-8")
            segments.append((float(start), float(end), source))
        for language in self.caption_languages:
            if not isinstance(language, str):
                raise ValueError("idioma de legenda deve ser texto")
            language.encode("utf-8")
        object.__setattr__(self, "segments", tuple(segments))
        object.__setattr__(self, "caption_languages", tuple(self.caption_languages))
