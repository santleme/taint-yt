# Roadmap

## Phase 0 — project foundation

- Define task-profile and candidate data contracts.
- Persist runs and stage attempts in SQLite.
- Validate profiles and show a planned stage sequence in the CLI.
- Document cache identity, evidence provenance, and data-condition semantics.

## Phase 1 — retrieval and review pilot

- [x] Add a YouTube search and metadata adapter.
- [ ] Add explicit video IDs and a local-video adapter.
- [x] Collect metadata and available captions without requiring a vision model.
- [x] Propose caption-based intervals, with sparse metadata fallback windows.
- [x] Create a reproducible review batch and JSONL review packet.
- [x] Provide a CLI review workflow and persist decisions immediately.
- Measure candidate recall on a small manually reviewed set before tuning filters.

## Phase 2 — low-cost visual triage

- Add a local-video adapter for repeatable development fixtures.
- Add candidate media acquisition at capped resolution and enforce the configured disk budget.
- Add FFprobe metadata, shot-change proposals, frame sampling, and quality flags.
- Add SigLIP or CLIP embeddings and coarse text-to-frame ranking.
- Keep thresholds configurable and calibrate them using reviewed examples.

## Phase 3 — active curation

- Add a target-model adapter and compute uncertainty only after meaningful seed labels exist.
- Add diversity, verified hard-negative, and random-audit selection.
- Add semantic deduplication and source-grouped split assignment.
- Add versioned Parquet export and an optional FiftyOne inspection adapter.

## Phase 4 — controlled robustness data

- Add opt-in synthetic perturbations with parent-child provenance and fixed seeds.
- Compare clean, naturally imperfect, weakly labeled, and synthetically transformed subsets.
- Add metrics for condition coverage, label agreement, missed positives, duplicate rate, and model performance by condition.

## First vertical slice

The first vertical slice now covers search through human review: task validation, persistent run creation, resumable discovery, per-run metadata snapshots, caption ingestion, candidate intervals, deterministic batch selection, JSONL packet generation, and label persistence. The next slice should add media acquisition, scene proposals, and CPU quality checks. GPU embeddings and semantic ranking should wait until this path can be inspected end to end.
