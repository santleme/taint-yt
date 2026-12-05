# Data contract

The target manifest describes observations and decisions without collapsing them into one “bucket”. A clip may be a confirmed positive, a hard negative for another target, low resolution, and selected for uncertainty at the same time. The current SQLite candidate projection is a subset of this target contract; the last section lists what is implemented now.

## Entities

| Entity | Identity | Purpose |
|---|---|---|
| Task profile | `task_id` + profile fingerprint | Defines target situation, search scope, modalities, and selection policy |
| Run | `run_id` | One execution against one profile revision |
| Source video | platform/source ID | Stores canonical URL, source metadata, duration, channel, and fingerprints |
| Stage attempt | `attempt_id` + cache key | Records stage, inputs, versions, status, warnings, and outputs |
| Candidate interval | `candidate_id` | A half-open time range `[start_ms, end_ms)` on one source video |
| Evidence item | Candidate-scoped JSON record | A caption span, metadata fallback reason, sampled frame, OCR result, score, or reviewer note supporting a candidate |
| Review decision | `review_id` | Append-only human judgment, corrected time range, rationale, and reviewer confidence |
| Artifact | Content `artifact_id` + run-scoped `artifact_ref_id` | Media, sampled frame, embedding shard, or exported manifest |
| Selection record | `batch_id` + candidate rank | Why a candidate entered a review batch or dataset export |

## Candidate fields

```text
candidate_id              stable ID derived from source ID and integer time range
source_video_id           source identity; also a grouping key for data splits
start_ms / end_ms          integer, half-open interval; end_ms must exceed start_ms
evidence[]                 inline source evidence; future model outputs add producer revisions
relevance                  current lexical heuristic or future model score with score semantics
uncertainty                planned raw value, method, and target-model revision
label                      positive | negative | ambiguous | unlabeled
label_origin               human | weak_metadata | weak_caption | model
review_status              pending | reviewed | corrected | adjudication_needed
quality_flags[]            current visual_uninspected flag on metadata fallbacks; future blur/dark/static signals
observed_conditions[]      planned natural conditions observed in the source interval
selection_reasons[]        relevance, confusing-case coverage, diversity, hard_negative, random_audit
artifact_id                planned exported clip artifact
```

Scores retain their semantics. An embedding similarity is a ranking signal unless calibrated on reviewed task examples; it is not automatically a probability. Model uncertainty and reviewer confidence are different fields.

## Natural and synthetic conditions

Natural conditions are facts observed in the source or an analysis of it. Synthetic perturbations are derived artifacts and must carry:

```text
parent_artifact_id
transformation_name and version
parameters and severity
random_seed, when applicable
resulting artifact SHA-256
```

Synthetic variants inherit the semantic label only when the transformation preserves the target situation. Otherwise the label needs review. A synthetic variant stays grouped with its parent for dataset splitting.

## Provenance and splits

The current database stores run-specific metadata snapshots, inline caption/metadata evidence, lexical relevance signals, stage attempts, append-only review decisions, selection batches, and artifact references. Caption evidence stores its origin separately (`manual` or `automatic`) and keeps source time spans. Stage attempts include stage and implementation revision, input/config fingerprints, timestamps, and status. Model-scored evidence, automated condition observations, effective corrected intervals, and exported manifest lineage will extend this contract as those stages are implemented.

Split groups are source videos at minimum. When videos from the same channel, event, or re-upload cluster are strongly related, the broader group should stay in one split. Clip-level random splitting is disallowed because neighboring or duplicated intervals can leak across train and evaluation.

## Export formats

- **SQLite:** canonical run state, candidate projections, append-only reviews, selection batches, and stage cache.
- **JSONL review packet:** implemented portable review queue with video URL/time links, evidence, current labels, selection rank, and decision fields.
- **Parquet manifest and clip files:** planned export containing typed intervals, labels, observed conditions, selection reasons, artifact references, and checksums.

Every export includes `manifest_schema_version`, `task_fingerprint`, `run_id`, and the exact stage/model revisions that contributed to its rows.
