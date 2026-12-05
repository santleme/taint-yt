# Product brief

## Purpose

TaintYT turns a model-training need into a task-specific dataset sourced from YouTube. An AI agent should be able to call the tool to find relevant videos, locate the useful time-bounded segments, and assemble a clean, tested, reviewable package with source evidence and data-condition information.

The project is useful before a task model exists. The current first batch is formed from caption overlap, metadata fallback, source diversity, confusing-case matches, and a random sample from proposed candidates. Visual relevance is planned, not yet implemented. After a reviewer labels examples and a target model exists, later batches can use uncertainty and failure-case signals.

## What “imperfect data” means here

The dataset distinguishes four things that are often accidentally mixed together:

1. **Natural conditions:** qualities already present in the source, such as blur, compression, low light, occlusion, camera shake, noisy audio, or mismatched captions.
2. **Weak evidence:** machine-generated captions, metadata matches, or model scores that suggest a candidate without confirming its label.
3. **Ambiguous judgment:** a human reviewer cannot determine the label from the available clip or evidence.
4. **Synthetic perturbation:** a controlled transformation created by the pipeline, such as added blur or compression. This is disabled in the first version and must retain a link to the clean parent artifact if enabled later.

Natural conditions are measured and retained as attributes. Weak evidence is not promoted to a human-confirmed label. Ambiguous examples remain available for review or robustness analysis. Synthetic perturbations form derived artifacts with their own recipe and seed.

The current version stores weak caption and metadata evidence and records human labels. Automated detection of natural visual/audio conditions and synthetic perturbation generation are later stages.

## First user and job

The first user is the project creator, who trains LLMs and other models and encounters gaps in available datasets. The intended experience is that a person asks an AI agent such as Claude or Codex for training data, and that agent calls TaintYT as a specialized tool. The job is:

> “Given the data my model needs, find the relevant YouTube videos, identify the useful segments, and return the smallest clean, tested dataset that achieves the training result I want.”

## First release outcomes

- A task profile can be validated before downloading anything.
- A run records each stage and can reuse completed outputs after a restart.
- Candidate intervals include source identity, time range, evidence, scores, and quality observations.
- Review decisions are append-only and distinguish positive, negative, ambiguous, and unlabeled.
- Every exported clip can be traced to a source interval and a stage/model configuration.
- Source videos are grouped for train/validation/test splitting so adjacent clips from one source do not leak across splits.

## Product decisions still open

- Which concrete training task should be the first real pilot?
- How will “the same training result” be measured, and what evidence supports a claim that a dataset is sufficiently small?
- Which agent integration and dataset formats should be supported first?
- Which modalities matter for the first target: visual content, speech, on-screen text, or a combination?
- Which source adapters and media formats should the first export support?

These decisions belong in task profiles and selection policy, not in hard-coded pipeline behavior.
