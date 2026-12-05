# Architecture

## Design recommendation

Use a simple task profile behind an agent-callable interface as the main product surface. Claude, Codex, and similar tools should be able to call TaintYT as a focused data capability. MCP or an equivalent native integration is a candidate; the exact protocol remains open. Keep the execution graph internal, with the CLI available for local setup and development. A profile describes the target situation, search scope, modalities, review budget, and data-condition policy; the runner decides which stages apply and records their inputs and outputs.

The intended programmatic surface is `run(profile)`, `review_queue(run_id)`, and `export(run_id, view)`. The current CLI supports `collect`, `runs`, and `review`; the Python queue/export methods are still planned.

The caller does not need to choose model-loading order, manage GPU memory, calculate cache keys, or find the next incomplete stage. A later profile can turn stages on or off without exposing a user-authored DAG in the first release.

## Deep modules and seams

### `TaskProfile`

Small declarative description of the target situation and curation objective. It validates missing target cues, confusing cases, modalities, and resource limits before a run begins.

### `Curator`

The main deep module. Its interface is `run(profile)`, `review_queue(run_id)`, and `export(run_id, view)`. Internally it plans and executes stages, tracks retries, retains evidence, and returns a structured report with partial progress and failures.

### `RunStore`

Owns durable state and stage-cache correctness. SQLite is the first adapter. Its interface stores runs, stage attempts, source videos, candidate intervals, decisions, and artifact references. It does not own the media bytes.

### `ArtifactStore`

Owns content-addressed files, checksums, atomic commit, and retention. The first adapter is the local filesystem. A stage result becomes reusable only after its output is validated and committed.

### Stage adapters

Adapters implement internal stage contracts for discovery, captions/transcription, media acquisition, scene proposals, quality signals, embedding, target-model scoring, deduplication, and export. They return evidence and artifacts; the orchestrator records them.

The current source seam has a YouTube adapter for search, metadata, and VTT captions. Explicit IDs and a local-file adapter remain planned. Keep discovery, metadata, caption retrieval, and media acquisition behind separate adapter contracts so each step can be retried and replaced independently. The model seam is designed to host CPU implementations and real inference adapters. SQLite and local files are the current persistence choices; a remote database or object store would add indirection without an initial caller need.

## Pipeline

1. **Validate task.** Normalize profile fields and compute a stable task fingerprint.
2. **Discover sources.** Search by terms or accept explicit video references; deduplicate by stable source ID.
3. **Collect lightweight evidence.** Store metadata, available captions, language, and duration. Preserve the raw caption file and normalized timed segments separately.
4. **Propose intervals.** The current version uses caption overlap, then sparse evenly spaced metadata fallback windows when captions do not propose a moment. Chapter extraction and visual sampling are planned. A missing transcript is a branch, not an automatic rejection.
5. **Acquire and inspect media.** Download only for candidates that need visual inspection, at a configured resolution and disk budget. Generate shot-change proposals and quality observations. Treat static content, blur, darkness, and low motion as recorded signals before making any exclusion decision.
6. **Coarse visual scoring.** Encode sampled frames and compare them with target and confusing-case descriptions. Keep raw similarity scores with model identity and revision; calibrate acceptance thresholds from reviewed examples.
7. **Review.** The current selector creates a first batch from caption/metadata relevance, confusing-case matches, source coverage, per-video caps, and a random sample of proposed candidates. The CLI records positive, negative, hard-negative, and ambiguous labels. Timestamp correction and adjudication remain planned.
8. **Active selection.** Once a target model exists, add its uncertainty and observed failures. Keep uncertainty, relevance, and human label confidence separate.
9. **Deduplicate and export.** Reduce repeated content within and across videos, select the requested set, cut clips, and write a versioned manifest.

Scene boundaries are useful proposals, not semantic event boundaries. The scene detector reports visual transitions; the target event may begin and end inside one shot. For temporal actions, use multiple samples across an interval or a video model after the coarse filter.

## Resumption and storage

SQLite is the source of truth for run state. Parquet is a versioned export for analysis. Embedding vectors live in immutable files or Parquet shards, while FAISS stores a rebuildable index and a stable vector-ID mapping.

Each stage cache key includes:

- input artifact fingerprints;
- stage name and implementation revision;
- normalized stage configuration;
- model ID and revision where applicable;
- task fingerprint when the result depends on the target description.

Stage attempts have `PENDING`, `RUNNING`, `SUCCEEDED`, `FAILED`, `INTERRUPTED`, or `SKIPPED` state. A successful empty result means the stage ran and found zero candidates. It is distinct from a failure. Failure on one source or interval does not erase completed evidence for others.

Artifacts are first written to a temporary path, validated, hashed, and atomically moved to their final path. Temporary raw media can be released after every enabled dependent stage has committed. If an interrupted stage still needs the source, retain it within the configured disk budget or reacquire it on retry. Final clips, evidence, and provenance follow the task profile's retention settings.

The first runner is single-process and local. Stage-level batching keeps one large model resident at a time: CPU preparation first, visual embeddings next, target-model scoring afterward, and a VLM refinement pass only for selected uncertain intervals.

## Selection policy

The initial batch uses relevance plus coverage and a small audit sample. It does not use target-model entropy before the target model has meaningful reviewed labels. Later batches may combine:

- target-model uncertainty;
- semantic diversity;
- verified hard negatives;
- underrepresented conditions and subgroups;
- a random sample from the candidate pool to inspect proposal quality. Estimating missed retrievals requires separate random time windows that do not depend on the candidate generator.

Keep the first 60/25/15 proposal as a configurable experiment after a pilot. Record both the requested allocation and the realized batch composition so the user can see whether the policy actually achieved it.

## Prior art and reuse

- [youtube-corpus](https://github.com/moritzbrantner/youtube-corpus) is a close architectural reference for resumable local ingestion, timed transcript evidence, temporary media, review-first sources, and hash-rich exports.
- [PySceneDetect](https://www.scenedetect.com/api/) provides shot-transition proposals and scene splitting.
- [FiftyOne Brain](https://docs.voxel51.com/brain/index.html) offers dataset inspection patterns for similarity, uniqueness, representativeness, and model hardness.
- [Lightly sampling](https://docs.lightly.ai/studio/workflows/sampling/) documents diverse, typical, outlier, and deduplication strategies, including video sequences.
- [NVIDIA NeMo Curator video deduplication](https://docs.nvidia.com/nemo/curator/curate-video/process-data/dedup) is a reference for clip embeddings, Parquet, clustering, and duplicate ranking at larger scale.

TaintYT's first custom value is the target-situation profile, the review/evidence loop, and the separation of label status from natural or synthetic data conditions.
