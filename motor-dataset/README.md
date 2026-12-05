# motor-dataset

Standalone, manifest-driven research stage for multimodal web datasets (text,
image, video). It does not change or import `taint_yt`.

It discovers candidates (SearXNG, JSONL index, optional yt-dlp metadata), checks
robots.txt and TDM opt-outs, estimates a download budget and writes an approved /
rejected manifest in Parquet. Download and compilation stages are not implemented.

```bash
cd motor-dataset
uv venv && uv pip install -e '.[dev]'
.venv/bin/python -m pytest
```

Full documentation (Portuguese): [docs/arquitetura.md](docs/arquitetura.md).
