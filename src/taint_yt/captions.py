from __future__ import annotations

import html
import re
from dataclasses import asdict, dataclass
from pathlib import Path


_STAMP = r"(?:(?P<{prefix}_hours>\d+):)?(?P<{prefix}_minutes>\d{2}):(?P<{prefix}_seconds>\d{2})[.,](?P<{prefix}_millis>\d{3})"
_TIMING = re.compile(
    rf"^{_STAMP.format(prefix='start')}\s+-->\s+{_STAMP.format(prefix='end')}(?:\s+.*)?$"
)
_TAGS = re.compile(r"<[^>]*>")
_WHITESPACE = re.compile(r"\s+")
_WORD = re.compile(r"[^\w]+", flags=re.UNICODE)


@dataclass(frozen=True, slots=True)
class CaptionCue:
    start_ms: int
    end_ms: int
    text: str
    language: str
    origin: str

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def parse_webvtt(path: str | Path, *, language: str, origin: str) -> list[CaptionCue]:
    """Parse WebVTT cues into clean timed text while preserving cue timing."""
    lines = Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines()
    cues: list[CaptionCue] = []
    index = 0
    while index < len(lines):
        timing_match = _TIMING.match(lines[index].strip())
        if not timing_match:
            index += 1
            continue
        start_ms = _timestamp_ms(timing_match, "start")
        end_ms = _timestamp_ms(timing_match, "end")
        index += 1
        text_lines: list[str] = []
        while index < len(lines) and lines[index].strip():
            text_lines.append(lines[index])
            index += 1
        text = _clean_text(" ".join(text_lines))
        if text and end_ms > start_ms:
            cues.append(
                CaptionCue(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    text=text,
                    language=language,
                    origin=origin,
                )
            )
        index += 1
    return _remove_rolling_repeats(cues) if origin == "automatic" else _deduplicate_adjacent(cues)


def _timestamp_ms(match: re.Match[str], prefix: str) -> int:
    hours = int(match.group(f"{prefix}_hours") or 0)
    minutes = int(match.group(f"{prefix}_minutes"))
    seconds = int(match.group(f"{prefix}_seconds"))
    millis = int(match.group(f"{prefix}_millis"))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def _clean_text(value: str) -> str:
    value = html.unescape(_TAGS.sub(" ", value))
    return _WHITESPACE.sub(" ", value).strip()


def _deduplicate_adjacent(cues: list[CaptionCue]) -> list[CaptionCue]:
    result: list[CaptionCue] = []
    for cue in cues:
        if result and _normalize_words(result[-1].text) == _normalize_words(cue.text):
            previous = result[-1]
            result[-1] = CaptionCue(
                start_ms=previous.start_ms,
                end_ms=max(previous.end_ms, cue.end_ms),
                text=previous.text,
                language=previous.language,
                origin=previous.origin,
            )
        else:
            result.append(cue)
    return result


def _remove_rolling_repeats(cues: list[CaptionCue]) -> list[CaptionCue]:
    result: list[CaptionCue] = []
    previous_tokens: list[str] = []
    for cue in cues:
        current_tokens = _normalize_words(cue.text).split()
        if not current_tokens:
            continue
        overlap = 0
        max_overlap = min(len(previous_tokens), len(current_tokens), 30)
        for size in range(max_overlap, 0, -1):
            if previous_tokens[-size:] == current_tokens[:size]:
                overlap = size
                break
        new_tokens = current_tokens[overlap:]
        if not new_tokens and result:
            previous = result[-1]
            result[-1] = CaptionCue(
                start_ms=previous.start_ms,
                end_ms=max(previous.end_ms, cue.end_ms),
                text=previous.text,
                language=previous.language,
                origin=previous.origin,
            )
        elif new_tokens:
            text = " ".join(new_tokens) if overlap else cue.text
            result.append(
                CaptionCue(
                    start_ms=cue.start_ms,
                    end_ms=cue.end_ms,
                    text=text,
                    language=cue.language,
                    origin=cue.origin,
                )
            )
        previous_tokens = current_tokens
    return result


def _normalize_words(value: str) -> str:
    value = value.casefold()
    value = _WORD.sub(" ", value)
    return _WHITESPACE.sub(" ", value).strip()
