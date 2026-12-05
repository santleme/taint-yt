from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any


class ArtifactStore:
    """Content-addressed local artifact storage with atomic file commits."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def put_bytes(self, *, role: str, content: bytes, suffix: str, media_type: str) -> dict[str, Any]:
        if not role or "/" in role or "\\" in role or role in {".", ".."}:
            raise ValueError("role must be a single safe path component")
        if suffix and (not suffix.startswith(".") or "/" in suffix or "\\" in suffix):
            raise ValueError("suffix must be an optional file extension")

        digest = hashlib.sha256(content).hexdigest()
        relative_path = Path(role) / digest[:2] / f"{digest}{suffix}"
        final_path = self.root / relative_path
        final_path.parent.mkdir(parents=True, exist_ok=True)
        if final_path.exists():
            if _sha256_file(final_path) != digest:
                raise RuntimeError(f"Content-addressed artifact has unexpected bytes: {final_path}")
        else:
            temporary_path = final_path.with_name(f".{final_path.name}.{uuid.uuid4().hex}.part")
            try:
                with temporary_path.open("xb") as file:
                    file.write(content)
                    file.flush()
                    os.fsync(file.fileno())
                os.replace(temporary_path, final_path)
            finally:
                temporary_path.unlink(missing_ok=True)

        return {
            "artifact_id": f"art_{digest[:24]}",
            "role": role,
            "path": relative_path.as_posix(),
            "sha256": digest,
            "size_bytes": len(content),
            "media_type": media_type,
        }

    def put_file(self, *, role: str, source: str | Path, media_type: str) -> dict[str, Any]:
        source_path = Path(source)
        return self.put_bytes(
            role=role,
            content=source_path.read_bytes(),
            suffix=source_path.suffix.lower(),
            media_type=media_type,
        )

    def put_json(self, *, role: str, value: Any) -> dict[str, Any]:
        payload = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return self.put_bytes(
            role=role,
            content=payload,
            suffix=".json",
            media_type="application/json",
        )

    def read_json(self, artifact: dict[str, Any]) -> Any:
        path = self.root / artifact["path"]
        if not path.is_file():
            raise FileNotFoundError(f"Artifact is missing: {path}")
        actual_hash = _sha256_file(path)
        if actual_hash != artifact["sha256"]:
            raise RuntimeError(f"Artifact checksum mismatch: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    def verify(self, artifact: dict[str, Any]) -> bool:
        path = self.root / artifact["path"]
        return path.is_file() and _sha256_file(path) == artifact["sha256"]


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
