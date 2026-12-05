# TaintYT: Technical Research

**Research date:** 2026-12-05  
**Scope:** task-specific video datasets, moment retrieval, sample-efficient selection, agent integration, related curation systems, and YouTube source access.

## RESULT

TaintYT is a task-directed data pipeline. Its job is to turn a training need into a candidate pool, locate useful moments, preserve evidence about imperfect recordings, collect labels, and produce a dataset whose value can be measured against the training task.

The hard parts are separate problems: finding useful sources, finding moments inside those sources, deciding whether each moment matches the target, and deciding which reviewed examples contribute useful coverage. A title match is only a retrieval signal. A caption match is only a weak temporal cue. Neither is a ground-truth label.

The repository now implements the first retrieval and review loop: task profiles, YouTube search through `yt-dlp`, run-specific metadata snapshots, VTT caption collection, caption and sparse metadata interval proposals, deterministic review-batch selection, SQLite state, and a JSONL review packet. Video acquisition, scene detection, visual embeddings, target-model scoring, semantic deduplication, and Parquet export remain planned stages.

That current adapter is a prototype, not a source path cleared for a released product. It uses automated `yt-dlp` requests for search, metadata, and captions. YouTube's current Terms of Service restrict automated access without prior written permission, subject to a narrow public-search-engine exception; downloading media raises a separate restriction. See section 9.

## 1. Define the target example

A natural-language request needs a typed task profile behind it. The profile should eventually name the model input, output record, target situation, positive cues, confusing cases, modalities, evaluation target, and desired condition coverage.

| Training objective | Minimum supervision | Moment or media requirement |
|---|---|---|
| Clip classification | One or more labels per clip | Enough context to decide whether the situation is present |
| Temporal action localization | Label plus start/end boundaries | Event boundaries, including repeated and ambiguous events |
| Object detection or tracking | Frame or track labels | Boxes, masks, or stable identities over time |
| Video-language tuning | Clip/frame input plus checked answer or instruction | Visual evidence aligned with the text target |
| Transcript or speech training | Time-aligned text and task-specific labels | Speech evidence; this does not cover silent visual events |
| Preference or ranking training | Comparable alternatives and a preference target | Paired examples, not just positive clips |

The example unit controls the entire pipeline. A five-second classification clip, a one-second temporal event, and a frame-level detection record need different proposals, review screens, and exports. Choose one pilot objective before building the downstream training evaluation.

“Train an LLM” is not a complete video task. A text-only language model trained on transcripts or captions learns from text; it does not thereby learn to interpret the source pixels or temporal visual evidence. The request needs to say whether the target model consumes text, audio, sampled frames, video tokens, or video-plus-text, and define the matching record shape. Temporal retrieval needs query plus `[start_ms, end_ms)` labels; video SFT needs a clip/frame policy and checked target text; detection needs frame-indexed boxes or masks.

An agent-facing request contract could therefore include:

```yaml
task:
  objective: <classification | temporal_localization | detection | video_sft | ...>
  target_description: <what counts as a positive example>
  confusing_cases: [<hard negatives or lookalikes>]
  model_input: <text | audio | frames | video | multimodal>
  annotation:
    unit: <clip | event_interval | frame | trajectory>
    fields: [<task-specific labels and timestamps>]
  evaluation:
    metric: <task-specific metric>
    held_out_group: <source video, re-upload cluster, or creator>
    target_or_tolerance: <desired score or non-inferiority margin>
  selection:
    primary_size_unit: <example | event | frame | token>
    preserve: [<required classes, conditions, or source diversity>]
```

This is an illustrative contract, not a settled schema. Its main purpose is to stop an agent from returning a generic “video dataset” when the target model and task need incompatible kinds of records.

## 2. Treat imperfect conditions as data

Separate semantic labels from conditions observed in the source. Blur, compression, low light, occlusion, camera shake, noisy audio, caption mismatch, and timing error should become independent attributes once the relevant analysis stages exist. A low-quality signal should not automatically turn a positive into a negative or cause the source to disappear.

Keep four concepts distinct:

1. **Human label:** positive, negative, ambiguous, or not yet reviewed.
2. **Weak evidence:** caption overlap, metadata match, model score, or other retrieval signal.
3. **Natural condition:** a property observed in the original recording.
4. **Synthetic change:** a derived version with a recorded transformation and seed.

For now, the project stores caption/metadata evidence and human labels. Visual and audio condition detection and synthetic variants are later stages. The proposed 60/25/15 split between uncertain positives, diverse examples, and hard negatives is a pilot hypothesis, not a default truth; first measure what a simple review batch actually contains.

## 3. Related systems and reusable ideas

| Project | Useful overlap | What TaintYT can borrow |
|---|---|---|
| [Ambient](https://goambient.ai/) | Agent-oriented video analysis, timestamp-grounded output, clips, dataset curation, and YouTube/local/S3 inputs | A reference for tool interfaces and user-supplied video workflows. TaintYT's product hypothesis is intent-first discovery across many sources plus task-specific selection. |
| [youtube-corpus](https://github.com/moritzbrantner/youtube-corpus) | Resumable ingestion, timed transcripts, temporary media, clip/keyframe outputs, hashes, and stage provenance | Run recovery, artifact identity, and reproducible local processing patterns. |
| [NVIDIA NeMo Curator](https://docs.nvidia.com/nemo/curator/v26.04/curate-video) | Video splitting, embeddings, filtering, semantic deduplication, and large-scale export | Scalable stage boundaries and video deduplication approaches for a later volume-heavy phase. |
| [FiftyOne](https://docs.voxel51.com/user_guide/using_datasets.html) | Dataset inspection, similarity, temporal labels, and frame support | An optional visual review adapter; SQLite remains the run-state source of truth. |
| [PySceneDetect](https://www.scenedetect.com/api/) | Shot-transition proposals and scene splitting | CPU-friendly proposal boundaries, while semantic event boundaries remain a separate inference task. |
| [Lightly sampling](https://docs.lightly.ai/studio/workflows/sampling/) | Diversity, typical/outlier sampling, and deduplication | Candidate-pool coverage and selection baselines after embeddings exist. |
| [video2dataset for FiftyOne](https://github.com/Parva101/video2dataset) | Frame extraction from supplied videos, with timestamps and source metadata | Uniform, scene-change, and hybrid sampling as alternatives for sparse frame proposals. |

These tools cover much of the media processing and dataset-inspection machinery. TaintYT should use mature libraries for those stages and focus its own design on the task profile, evidence ledger, review loop, and selection policy.

## 4. Retrieval and temporal grounding

Use a coarse-to-fine pipeline:

1. Search several query variants and interleave results so one broad query does not use the whole source budget.
2. Store metadata and caption tracks as evidence; keep caption origin and time spans.
3. Propose caption-overlap windows. When captions do not find a moment, create sparse windows so visual-only targets still reach a reviewer.
4. Use scene changes to organize frame sampling, not as semantic event boundaries. A target action can start or finish inside a shot.
5. Use cheap frame embeddings for relevance and diversity before loading a larger target model or VLM.
6. Refine timestamps only for selected candidates and retain the exact evidence that led to the decision.

Caption and metadata matching are retrieval heuristics. They are useful for narrowing a pool but need recall evaluation on a manually reviewed sample. For moment retrieval, report recall at temporal-IoU thresholds and boundary error. For clip classification, report the task's precision/recall or accuracy. Do not compress different target tasks into one generic video-understanding score.

QVHighlights formalizes query-to-moment retrieval with human-written queries, relevant moments, and saliency ratings, making it a useful reference for temporal evaluation. [QVHighlights / Moment-DETR](https://arxiv.org/abs/2107.09609)

## 5. Selection and the “smallest dataset” goal

Let `D` be the discovered candidate pool, `S` a selected subset, `A` a fixed training recipe, and `E` a held-out evaluation set. A defensible compactness experiment is:

```text
minimize size(S)
subject to score(train(M, A, S), E) >= target_score
and required class/condition coverage is preserved
and train/test sources do not leak across splits
```

This claim is relative to the discovered pool and the chosen training setup. Report example count together with duration, sampled frames/tokens, storage, and processing cost.

Freeze the target checkpoint, training recipe, preprocessing, and metric. If the reference is training on all of `D`, define an acceptable non-inferiority margin `δ`; alternatively, specify an absolute target score. Keep the final test set out of selector ranking and threshold tuning. Split by source video and re-upload cluster; use creator-disjoint evaluation when the goal is generalization across creators. Train a coarse size sweep, repeat near-threshold subsets with multiple seeds, and report uncertainty on the score. Since learning curves can be noisy and non-monotonic, the result is the smallest observed set for this model, pool, metric, split, and tolerance—not a global minimum.

Start with deterministic baselines: random selection, relevance-only ranking, relevance plus coverage/diversity, and a deduplicated version of each. Once a reviewed seed and target model exist, compare uncertainty or influence-based selection. Keep review-queue selection distinct from final training-subset selection: uncertainty can help choose examples for labeling without proving that those examples are the best training set.

| Method family | Appropriate role | Limitation |
|---|---|---|
| Random/relevance | Required simple baselines | Can over-select duplicates or one source/condition |
| Coverage/coreset (for example greedy `k`-center) | Represent embedding-space diversity | Feature coverage is a proxy for training utility; classic core-set work targets active image labeling, not this video objective. [Sener & Savarese, ICLR 2018](https://arxiv.org/abs/1708.00489) |
| Semantic deduplication | Remove re-uploads, crops, and repeated moments | Similarity thresholds can merge different labels or useful conditions |
| Uncertainty sampling | Choose examples for the next human review batch | Labeling value does not automatically imply final training value |
| Gradient/influence (LESS-style) | Rank against a fixed target task/model | Requires target examples, model features, and compute; LLM results do not establish video benefit |

Hold the candidate pool, training procedure, and downstream tasks fixed when comparing selectors, as in [DataComp](https://arxiv.org/abs/2304.14108). The newer [DataPrep-Bench](https://arxiv.org/abs/2607.20465) also evaluates data construction and quality through downstream training, but remains an emerging benchmark rather than a universal standard.

Research supports task-specific selection in some settings, but not a universal compression ratio. LESS reports useful LLM fine-tuning results from a small selected subset; “Long Is More” found a simple length baseline outperforming more complex selectors on its evaluated tasks. These results argue for strong baselines and downstream evaluation, not for importing their percentages into video curation. [LESS, ICML 2024](https://proceedings.mlr.press/v235/xia24c.html), [Long Is More for Alignment, ICML 2024](https://proceedings.mlr.press/v235/zhao24b.html)

Random audit currently means sampling from proposed candidates. It does not estimate events missed by source retrieval or interval proposals. To estimate that recall, the future pipeline needs random time windows sampled independently of the caption/metadata candidate generator.

## 6. Data and execution architecture

Use SQLite as the canonical record of runs, source snapshots, candidates, review history, selection batches, stage attempts, and artifact references. Keep large immutable artifacts in content-addressed files. Export a typed Parquet manifest once the candidate and review contracts stabilize; treat FAISS as a rebuildable index over embeddings, never as the only copy of vector identity.

A stage cache key should include the input fingerprints, stage implementation revision, normalized configuration, model revision where applicable, and task fingerprint when the output depends on the task. Commit artifacts atomically and mark the stage successful only after its durable output is recorded. A local run lock should protect recovery so a second process cannot mark a live stage interrupted.

Process by stage and batch: CPU discovery and metadata first, CPU scene/quality triage next, one GPU model at a time for embedding and target scoring, then a smaller VLM pass for selected intervals. This keeps VRAM use predictable and avoids loading SigLIP, the target model, and a VLM together.

A strong dataset test suite needs four gates: (1) artifact integrity—files decode, hashes/schema match, and timestamps fit source duration; (2) annotation integrity—labels conform to the task and reviewed boundary/label error stays within a declared threshold; (3) dataset integrity—duplicates, class/condition coverage, and source leakage are checked; and (4) training utility—a fixed recipe meets the declared held-out target. Only the final gate supports the claim that a compact dataset preserves the desired result.

## 7. Agent interface

MCP is a good candidate for a small typed surface such as `plan_dataset`, `start_dataset_run`, `get_run`, `review_examples`, and `export_dataset`. Keep the execution graph internal; the agent should provide a task profile and inspect progress, not hand-author stage dependencies. A CLI remains useful for local development and batch use. [MCP tools](https://github.com/modelcontextprotocol/modelcontextprotocol/blob/main/docs/specification/2026-07-28/server/tools.mdx), [Agent Skills](https://agentskills.io/home)

## 8. Recommended implementation order

1. Measure candidate quality on a small pilot while validating an approved YouTube access method for the current adapter.
2. Add a local-media adapter and build visual stages with media the user owns or is authorized to process. Add YouTube media acquisition only after an approved delivery and export path exists.
3. Add a replaceable SigLIP/CLIP embedder and calibrated text-to-frame ranking.
4. Add a target-model adapter and uncertainty only after reviewed seed labels exist.
5. Add semantic deduplication, source-grouped splitting, and Parquet/clip export.
6. Add optional synthetic perturbations and inspect robustness by natural and synthetic conditions.
7. Expose the stable operations through MCP after the local API settles.

## 9. YouTube source access is a product-critical dependency

The current `YouTubeSource` uses `yt-dlp` for search, metadata, and VTT caption acquisition. YouTube's Terms of Service restrict automated access (including scrapers), except public search engines operating under `robots.txt` or access with YouTube's prior written permission. They also restrict downloading or otherwise using content outside features authorized by the Service or prior written permission from YouTube and, where applicable, rights holders. Therefore the current retrieval adapter is not automatically an approved production approach. [YouTube Terms of Service](https://www.youtube.com/t/terms)

An official Data API adapter would not by itself resolve the source workflow:

| Operation | What official docs provide | Open constraint |
|---|---|---|
| Search public videos | `search.list`, up to 50 results/page; default quota is 100 search calls/day per project, with each page request charged. | Not an unlimited search corpus; API rules govern combination, retention, and derived data. |
| Check training opt-in | `videoTrainability.get` is public and needs no key, authentication, or quota; returns `All`, `None`, or permitted company names. | Permission metadata only, not video bytes. `None` combines not-permitted/default-off with inaccessible/not-found. |
| Download captions | `captions.download` exists for authorized tracks. | Caller needs permission to edit those captions; not a public-caption endpoint. |
| Obtain video bytes | YouTube says it may share eligible videos with a third-party company when all applicable rights holders allow that company. | No general video download operation is documented in the Data API. The API policy separately restricts copying/storing audiovisual content without prior written approval; opt-in does not document TaintYT's delivery or dataset redistribution route. |
| Retain or aggregate API data | Limited temporary storage of non-authorized API Data is allowed under specified terms. | Policies limit storage to 30 days before refresh/delete, restrict aggregation across different content owners, and restrict deriving new data from API Data. The application to TaintYT's persistent multi-channel catalog, rankings, and AI-generated annotations needs direct review. |

The creator's third-party training setting is off by default, depends on applicable rights holders, and can take up to seven days to appear in the API. It concerns model-training permission; it is separate from automated platform access, API-data retention, media acquisition, and export rights. A standalone open-source project also needs to clarify which company/operator identity the training permission would cover. [Third-party training rules](https://support.google.com/youtube/answer/15509945), [`videoTrainability.get`](https://developers.google.com/youtube/data/reference/rest/v3/videoTrainability/get), [API developer policies](https://developers.google.com/youtube/terms/developer-policies), [policy compliance guide](https://developers.google.com/youtube/terms/developer-policies-guide), [caption download requirements](https://developers.google.com/youtube/data/reference/rest/v3/captions/download), [search quota](https://developers.google.com/youtube/data/determine_quota_cost)

Videos can contain identifiable people. YouTube's Terms separately address collection of information that might identify a person, including faces. Keep person-identity fields out of the default dataset contract and validate consent/authorization for tasks that require identifying people. [YouTube Terms of Service](https://www.youtube.com/t/terms)

**Recommended source design:** keep discovery, training-permission checks, API-data retention, media acquisition, and export as separate contracts. Record retrieval time and enforce applicable refresh/deletion rules; do not assume a run snapshot is permanent. Use user-owned or otherwise authorized local media for the technical pilot. Before relying on broad YouTube discovery, persistent cross-channel curation, or YouTube-sourced clips, request YouTube's API compliance review for the precise flow and confirm an approved media-delivery path. The compliance guide recommends an audit when developers are unsure whether a use case is allowed. This section maps public terms; it is not legal advice.

Ambient is substantial adjacent work: its public docs describe YouTube/local/S3 input, an MCP video-analysis tool, timestamp-grounded output, clips, and video dataset curation. TaintYT's possible distinction is intent-first discovery across many candidate videos and demonstrating the smallest useful subset through downstream evaluation. This remains a hypothesis, not a moat. [Ambient](https://goambient.ai/), [Ambient repository](https://github.com/ambient-intelligence-hq/ambient)

## Current repository status

Implemented: task validation; prototype YouTube search, metadata, and caption adapter; resumable SQLite stages; content-addressed caption artifacts; caption and metadata interval proposals; confusing-case matching; deterministic review-batch selection; CLI run listing and human review. The automated YouTube source path is not validated for production access or retention.

Planned: local-video adapter; video download and decode; scene and quality stages; visual embeddings; target-model uncertainty; FAISS deduplication; corrected-time review UI; Parquet export; FiftyOne inspection; MCP server.

## PROVENANCE

Sources were reviewed on 2026-12-05: peer-reviewed papers from PMLR/NeurIPS; YouTube API, Terms, and compliance documentation; MCP and Hugging Face documentation; and project documentation for Ambient, NVIDIA NeMo Curator, FiftyOne, Lightly, PySceneDetect, youtube-corpus, and video2dataset. Product comparisons use public documentation and are not exhaustive market research.

## REPORTED_STATUS

Technical synthesis is complete. The retrieval/review loop exists, but the automated YouTube access path, API-data use, and media delivery are not established for a released product. Local prototyping with authorized media remains viable. Ambient already overlaps with agent video understanding and dataset curation; TaintYT's proposed discovery and minimality difference needs validation.

## EVIDENCE

| Claim | Status | Confidence | Limitation |
|---|---|---:|---|
| Task-specific selectors can preserve or improve results in some experiments. | Supported, context-dependent | High for cited LLM experiments; moderate transfer to video | No universal compression ratio or video result. |
| Moment retrieval is a separate temporal-grounding task. | Supported | High | QVHighlights is a fixed benchmark, not YouTube discovery. |
| YouTube provides a public model-training permission signal. | Confirmed | High | It is metadata, not a media-delivery API. |
| Current `yt-dlp` access is approved for production. | Not established | High that public ToS restricts automated access without permission; project approval unknown | No approval evidence was supplied. |
| Official API permits durable cross-owner curation and derived labels for TaintYT. | Open; compliance review needed | High that policies contain aggregation/retention limits; low for this use-case interpretation | Public docs do not clearly resolve this workflow. |
| Ambient overlaps with YouTube input, MCP video analysis, clips, and dataset curation. | Confirmed in public docs | High | Not exhaustive of competitors or hidden capabilities. |
| MCP is suitable for agent-callable operations. | Supported | High | Client transports and async support vary by host. |

## GAPS

- Approved YouTube automated access, company identity for training opt-in, and a media delivery/export agreement.
- Whether cross-owner API data can be retained/combined and used in AI-derived candidate rankings or annotations.
- First task/model input, annotation contract, evaluation metric, tolerance, and primary example-count unit.
- Retrieval recall, temporal-boundary accuracy, annotation error, and training utility on an authorized pilot pool.
- Whether cross-video discovery and measured compactness distinguish TaintYT from Ambient in practice.

## BLOCKERS

The current source adapter uses automated `yt-dlp` requests, and the reviewed Terms restrict automated access absent prior written permission (except the stated search-engine case). A general approved media-download/export path was not found, and official API policy leaves cross-owner aggregation, retention, and derived-data use unresolved. These block claims of a production-ready arbitrary-YouTube-to-dataset pipeline, but do not block local prototyping on authorized media.

## CONFIDENCE

Overall confidence is **moderate-high** for task decomposition, empirical evaluation design, and the text of current public platform policies. Confidence is lower for how YouTube would classify this exact workflow without a compliance review and for TaintYT's competitive differentiation.

## NEXT_ACTIONS

1. Request YouTube compliance review for the current source adapter and intended cross-owner search, retention, derived annotations, and media export; confirm an approved delivery route.
2. Add a local-media adapter for repeatable visual processing while that review is pending.
3. Choose one task and model-input modality; predefine annotation schema, held-out source split, metric, and tolerance.
4. Measure retrieval recall and temporal grounding separately; compare random, relevance, diversity, and dedup selectors with fixed training runs and multiple seeds.
5. Compare against Ambient's public workflow before claiming differentiation; add MCP after the local API settles.

## ARTIFACTS

- [Vision](../VISION.md)
- [Architecture](architecture.md)
- [Data contract](data-contract.md)
- [Roadmap](roadmap.md)
- [Product brief](product-brief.md)

## CLAIM_BOUNDARIES

- This memo maps public documentation; it is not legal advice or a copyright determination for any jurisdiction.
- Training opt-in, platform access, API-data handling, media acquisition, processing, and redistribution are separate permissions.
- Data-selection findings apply only to the cited models, pools, objectives, and evaluation setups.
- “Smallest” is bounded to a candidate pool, model/training recipe, metric, split, coverage rule, tolerance, and count unit.
- Product comparisons reflect public documents reviewed on 2026-12-05, not exhaustive market research.
