from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from taint_yt.captions import CaptionCue
from taint_yt.identifiers import candidate_id
from taint_yt.models import TaskProfile


_TOKEN = re.compile(r"[^\w]+", flags=re.UNICODE)
_STOPWORDS = {
    "a", "an", "and", "as", "at", "be", "by", "de", "do", "da", "das", "dos",
    "e", "em", "for", "from", "in", "is", "na", "nas", "no", "nos", "of", "on",
    "or", "os", "para", "por", "the", "to", "um", "uma", "with", "while", "when",
    "que", "um", "uma", "ao", "aos", "se", "com", "sem", "sobre", "entre", "pela",
    "pelo", "pessoas", "person", "people", "nearby", "same", "one", "more",
}


@dataclass(slots=True)
class _Window:
    start_ms: int
    end_ms: int
    evidence: list[dict[str, Any]] = field(default_factory=list)
    matched_terms: set[str] = field(default_factory=set)
    overlap_scores: list[float] = field(default_factory=list)
    confusing_case_match: bool = False
    confusing_case_terms: set[str] = field(default_factory=set)


def propose_caption_intervals(
    *,
    source_video_id: str,
    cues: list[CaptionCue],
    task: TaskProfile,
    duration_seconds: float | None,
    padding_ms: int = 5000,
    merge_gap_ms: int = 2500,
    max_interval_ms: int = 30000,
) -> list[dict[str, Any]]:
    """Propose high-recall time windows from caption overlap with task cues."""
    if not cues:
        return []
    target_text = " ".join(
        [task.target.description, *task.target.positive_cues, *task.search.queries]
    )
    positive_tokens = _content_tokens(target_text)
    confusing_tokens = (
        set().union(*(_content_tokens(case) for case in task.target.confusing_cases))
        if task.target.confusing_cases
        else set()
    )
    if not positive_tokens and not confusing_tokens:
        return []
    duration_ms = int(duration_seconds * 1000) if duration_seconds is not None else None
    windows: list[_Window] = []
    for cue in cues:
        cue_tokens = _content_tokens(cue.text)
        positive_matches = cue_tokens & positive_tokens
        confusing_matches = cue_tokens & confusing_tokens
        matched = positive_matches | confusing_matches
        if not matched:
            continue
        distinctive_confusing_matches = confusing_matches - positive_matches
        start_ms = max(0, cue.start_ms - padding_ms)
        end_ms = cue.end_ms + padding_ms
        if duration_ms is not None:
            end_ms = min(end_ms, duration_ms)
        if end_ms <= start_ms:
            continue
        score = len(matched) / max(1, len(cue_tokens))
        evidence = {
            "kind": "caption_overlap",
            "language": cue.language,
            "origin": cue.origin,
            "cue_start_ms": cue.start_ms,
            "cue_end_ms": cue.end_ms,
            "text": cue.text,
            "matched_terms": sorted(matched),
            "positive_matched_terms": sorted(positive_matches),
            "confusing_case_matched_terms": sorted(confusing_matches),
        }
        if (
            windows
            and start_ms - windows[-1].end_ms <= merge_gap_ms
            and end_ms - windows[-1].start_ms <= max_interval_ms
        ):
            current = windows[-1]
            current.end_ms = max(current.end_ms, end_ms)
            current.evidence.append(evidence)
            current.matched_terms.update(matched)
            current.overlap_scores.append(score)
            current.confusing_case_match |= bool(distinctive_confusing_matches)
            current.confusing_case_terms.update(distinctive_confusing_matches)
        else:
            windows.append(
                _Window(
                    start_ms=start_ms,
                    end_ms=end_ms,
                    evidence=[evidence],
                    matched_terms=set(matched),
                    overlap_scores=[score],
                    confusing_case_match=bool(distinctive_confusing_matches),
                    confusing_case_terms=set(distinctive_confusing_matches),
                )
            )

    candidates: list[dict[str, Any]] = []
    for window in windows:
        candidates.append(
            {
                "candidate_id": candidate_id(source_video_id, window.start_ms, window.end_ms),
                "source_video_id": source_video_id,
                "start_ms": window.start_ms,
                "end_ms": window.end_ms,
                "evidence": window.evidence,
                "quality_flags": [],
                "selection_reasons": ["relevance"],
                "relevance": {
                    "score_kind": "lexical_overlap_heuristic",
                    "raw_score": round(sum(window.overlap_scores) / len(window.overlap_scores), 6),
                    "matched_terms": sorted(window.matched_terms),
                    "confusing_case_match": window.confusing_case_match,
                    "confusing_case_terms": sorted(window.confusing_case_terms),
                },
            }
        )
    return candidates


def propose_sparse_metadata_intervals(
    *,
    source_video_id: str,
    title: str,
    description: str,
    task: TaskProfile,
    duration_seconds: float | None,
    max_windows: int = 20,
    window_ms: int = 20_000,
) -> list[dict[str, Any]]:
    """Create sparse review windows when timed speech evidence is unavailable or unhelpful."""
    if duration_seconds is None or duration_seconds <= 0:
        return []
    if max_windows < 1 or window_ms < 1:
        raise ValueError("max_windows and window_ms must be positive")

    duration_ms = max(1, int(duration_seconds * 1000))
    actual_window_ms = min(duration_ms, window_ms)
    window_count = min(max_windows, max(1, (duration_ms + 59_999) // 60_000))
    last_start_ms = duration_ms - actual_window_ms
    if window_count == 1:
        starts = [last_start_ms // 2]
    else:
        starts = [round(index * last_start_ms / (window_count - 1)) for index in range(window_count)]

    target_tokens = _content_tokens(
        " ".join([task.target.description, *task.target.positive_cues, *task.search.queries])
    )
    confusing_tokens = (
        set().union(*(_content_tokens(case) for case in task.target.confusing_cases))
        if task.target.confusing_cases
        else set()
    )
    metadata_tokens = _content_tokens(f"{title} {description}")
    positive_matches = target_tokens & metadata_tokens
    confusing_matches = confusing_tokens & metadata_tokens
    matched_terms = sorted(positive_matches | confusing_matches)
    distinctive_confusing_matches = confusing_matches - positive_matches
    raw_score = round(len(matched_terms) / max(1, len(target_tokens | confusing_tokens)), 6)
    excerpt = description.strip().replace("\n", " ")[:400]
    candidates = []
    for index, start_ms in enumerate(starts, start=1):
        end_ms = min(duration_ms, start_ms + actual_window_ms)
        candidates.append(
            {
                "candidate_id": candidate_id(source_video_id, start_ms, end_ms),
                "source_video_id": source_video_id,
                "start_ms": start_ms,
                "end_ms": end_ms,
                "evidence": [
                    {
                        "kind": "sparse_metadata_fallback",
                        "method": "evenly_spaced_windows",
                        "window_index": index,
                        "window_count": len(starts),
                        "title": title,
                        "description_excerpt": excerpt,
                        "metadata_matched_terms": matched_terms,
                        "confusing_case_matched_terms": sorted(distinctive_confusing_matches),
                    }
                ],
                "quality_flags": ["visual_uninspected"],
                "selection_reasons": ["metadata_fallback"],
                "relevance": {
                    "score_kind": "metadata_overlap_heuristic",
                    "raw_score": raw_score,
                    "matched_terms": matched_terms,
                    "confusing_case_match": bool(distinctive_confusing_matches),
                    "confusing_case_terms": sorted(distinctive_confusing_matches),
                    "calibrated": False,
                },
            }
        )
    return candidates


def _content_tokens(text: str) -> set[str]:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    unaccented = "".join(char for char in decomposed if not unicodedata.combining(char))
    tokens = {token for token in _TOKEN.split(unaccented) if len(token) > 2}
    return tokens - _STOPWORDS
