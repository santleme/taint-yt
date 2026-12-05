# TaintYT

TaintYT is an open-source tool in development for turning YouTube videos into task-specific training datasets. AI agents will be able to call it to find relevant videos, understand where a situation occurs, and assemble useful segments into a clean, tested, traceable package. Its long-term goal is to find the smallest dataset that preserves the desired training result.

The intended end-to-end workflow is review-first:

1. Describe a target situation and its confusing lookalikes in a task profile.
2. Discover source videos and collect metadata and available captions.
3. Propose candidate time intervals and inspect low-resolution visual evidence.
4. Rank candidates for review, preserve natural quality conditions, and record human decisions.
5. After reviewed examples exist, use target-model uncertainty and embedding diversity to form later batches.
6. Export selected clips with a versioned Parquet manifest.

The current implementation is Python-first and runs locally. SQLite is the durable run state, media and model artifacts live in files, Parquet is an export format, and any vector index is rebuildable. Expensive models are loaded only for the stage that needs them.

## Current state

The current vertical slice can search YouTube through `yt-dlp`, snapshot metadata per run, collect available VTT captions, propose candidate intervals, choose a deterministic review batch, and persist human decisions. Runs and stage outputs are recorded in SQLite; content-addressed artifacts live on disk. Visual inspection, model scoring, clip cutting, and Parquet export are still planned.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,media]'
taint-yt validate-task config/task.example.yaml
taint-yt plan config/task.example.yaml
taint-yt init-state data/state.sqlite3
taint-yt collect config/task.example.yaml
```

`collect` is the first functional vertical slice: it discovers videos, reads metadata and available captions, proposes candidate intervals, and writes a JSONL review packet. Resume an interrupted run with `taint-yt collect --resume <run-id>`; the saved task profile is used automatically.

List recent run IDs with `taint-yt runs`, then review a run with `taint-yt review <run-id>`. Each decision is saved to SQLite immediately, and the JSONL packet is regenerated from the current review state. After a batch is reviewed, `collect --resume <run-id>` makes the next batch from the remaining pending candidates. When captions do not identify any moments, the collector proposes sparse, evenly spaced windows for visual spot-checking; those windows are explicitly marked as uninspected metadata fallbacks.

The implemented collector does not download video or score frames yet. See the [roadmap](docs/roadmap.md) for the next stages.

See the [vision](VISION.md), [product brief](docs/product-brief.md), [technical research](docs/technical-research.md), [architecture](docs/architecture.md), [data contract](docs/data-contract.md), and [roadmap](docs/roadmap.md).
