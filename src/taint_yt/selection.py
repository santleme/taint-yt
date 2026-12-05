from __future__ import annotations

import hashlib
from typing import Any


def select_initial_review_batch(
    candidates: list[dict[str, Any]],
    *,
    batch_size: int,
    max_per_video: int,
    random_audit_fraction: float,
    seed: str,
) -> list[dict[str, Any]]:
    """Pick a deterministic first review batch with relevance, coverage, and audit examples."""
    if batch_size < 1 or max_per_video < 1:
        raise ValueError("batch_size and max_per_video must be positive")
    if not 0 <= random_audit_fraction <= 1:
        raise ValueError("random_audit_fraction must be between 0 and 1")

    by_id = {candidate["candidate_id"]: candidate for candidate in candidates}
    ordered = list(by_id.values())
    audit_budget = min(batch_size, round(batch_size * random_audit_fraction))
    if ordered and random_audit_fraction > 0:
        audit_budget = max(1, audit_budget)
    selected: list[dict[str, Any]] = []
    reasons: dict[str, set[str]] = {}
    per_video: dict[str, int] = {}
    covered_terms: set[str] = set()

    audit_order = sorted(
        ordered,
        key=lambda item: _stable_rank(seed, "audit", item["candidate_id"]),
    )
    for candidate in audit_order:
        if len(selected) >= audit_budget:
            break
        if not _eligible(candidate, per_video, max_per_video):
            continue
        _select(candidate, selected, reasons, per_video, covered_terms, {"random_audit"})

    while len(selected) < batch_size:
        eligible = [
            candidate
            for candidate in ordered
            if candidate["candidate_id"] not in reasons
            and _eligible(candidate, per_video, max_per_video)
        ]
        if not eligible:
            break

        def priority(candidate: dict[str, Any]) -> tuple[int, int, int, float, str]:
            terms = set((candidate.get("relevance") or {}).get("matched_terms", []))
            new_terms = len(terms - covered_terms)
            is_new_video = int(per_video.get(candidate["source_video_id"], 0) == 0)
            confusing_case = int(bool((candidate.get("relevance") or {}).get("confusing_case_match")))
            relevance = float((candidate.get("relevance") or {}).get("raw_score", 0.0))
            tie_break = _stable_rank(seed, "relevance", candidate["candidate_id"])
            return is_new_video, confusing_case, new_terms, relevance, tie_break

        candidate = max(eligible, key=priority)
        terms = set((candidate.get("relevance") or {}).get("matched_terms", []))
        selection_reasons = {"relevance"}
        if (candidate.get("relevance") or {}).get("confusing_case_match"):
            selection_reasons.add("confusing_case_coverage")
        if terms - covered_terms or per_video.get(candidate["source_video_id"], 0) == 0:
            selection_reasons.add("diversity")
        _select(candidate, selected, reasons, per_video, covered_terms, selection_reasons)

    return [
        {
            "candidate_id": candidate["candidate_id"],
            "rank": rank,
            "selection_reasons": sorted(reasons[candidate["candidate_id"]]),
        }
        for rank, candidate in enumerate(selected, start=1)
    ]


def _eligible(candidate: dict[str, Any], per_video: dict[str, int], max_per_video: int) -> bool:
    return per_video.get(candidate["source_video_id"], 0) < max_per_video


def _select(
    candidate: dict[str, Any],
    selected: list[dict[str, Any]],
    reasons: dict[str, set[str]],
    per_video: dict[str, int],
    covered_terms: set[str],
    selection_reasons: set[str],
) -> None:
    candidate_id = candidate["candidate_id"]
    selected.append(candidate)
    reasons[candidate_id] = selection_reasons
    source_video_id = candidate["source_video_id"]
    per_video[source_video_id] = per_video.get(source_video_id, 0) + 1
    covered_terms.update((candidate.get("relevance") or {}).get("matched_terms", []))


def _stable_rank(seed: str, namespace: str, candidate_id: str) -> str:
    return hashlib.sha256(f"{seed}\0{namespace}\0{candidate_id}".encode("utf-8")).hexdigest()
