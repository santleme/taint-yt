from __future__ import annotations

import hashlib


def candidate_id(source_video_id: str, start_ms: int, end_ms: int) -> str:
    """Return a stable ID for a half-open source-video interval."""
    if not source_video_id:
        raise ValueError("source_video_id cannot be empty")
    if start_ms < 0 or end_ms <= start_ms:
        raise ValueError("candidate interval requires 0 <= start_ms < end_ms")
    identity = f"{source_video_id}\0{start_ms}\0{end_ms}".encode("utf-8")
    return f"clip_{hashlib.sha256(identity).hexdigest()[:24]}"
