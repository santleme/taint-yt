from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import yaml

from taint_yt.models import TaskProfile


def load_task(path: str | Path) -> TaskProfile:
    task_path = Path(path)
    raw: Any = yaml.safe_load(task_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"Task profile must be a YAML mapping: {task_path}")
    return TaskProfile.model_validate(raw)


def task_fingerprint(profile: TaskProfile) -> str:
    payload = json.dumps(
        profile.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()
