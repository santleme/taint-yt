from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from taint_yt.identifiers import candidate_id as make_candidate_id


class StageAlreadyRunningError(RuntimeError):
    """Raised when the same stage cache key is already being produced."""


@dataclass(frozen=True, slots=True)
class StageClaim:
    cache_key: str
    attempt_id: str | None
    reused: bool
    output: dict[str, Any] | None = None
    artifacts: tuple[dict[str, Any], ...] = ()


class RunStore:
    """SQLite-backed run state and content/config-addressed stage cache."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            if version > 2:
                raise RuntimeError(f"Database schema {version} is newer than this program")
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL,
                    task_fingerprint TEXT NOT NULL,
                    profile_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );

                CREATE TABLE IF NOT EXISTS source_videos (
                    source_video_id TEXT PRIMARY KEY,
                    canonical_url TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_sources (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    source_video_id TEXT NOT NULL REFERENCES source_videos(source_video_id),
                    discovery_json TEXT NOT NULL DEFAULT '{}',
                    metadata_snapshot_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'discovered',
                    PRIMARY KEY (run_id, source_video_id)
                );

                CREATE TABLE IF NOT EXISTS stage_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    stage_key TEXT NOT NULL,
                    stage_version TEXT NOT NULL,
                    cache_key TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    output_json TEXT,
                    error_json TEXT
                );
                CREATE INDEX IF NOT EXISTS stage_attempts_run_status
                    ON stage_attempts(run_id, status);
                CREATE INDEX IF NOT EXISTS stage_attempts_cache_status
                    ON stage_attempts(cache_key, status);

                CREATE TABLE IF NOT EXISTS stage_cache (
                    cache_key TEXT PRIMARY KEY,
                    stage_key TEXT NOT NULL,
                    stage_version TEXT NOT NULL,
                    output_json TEXT NOT NULL,
                    artifacts_json TEXT NOT NULL DEFAULT '[]',
                    completed_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS candidate_intervals (
                    candidate_id TEXT PRIMARY KEY,
                    source_video_id TEXT NOT NULL REFERENCES source_videos(source_video_id),
                    start_ms INTEGER NOT NULL CHECK (start_ms >= 0),
                    end_ms INTEGER NOT NULL CHECK (end_ms > start_ms),
                    created_at TEXT NOT NULL,
                    UNIQUE (source_video_id, start_ms, end_ms)
                );

                CREATE TABLE IF NOT EXISTS run_candidates (
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    candidate_id TEXT NOT NULL REFERENCES candidate_intervals(candidate_id),
                    label TEXT NOT NULL DEFAULT 'unlabeled',
                    label_origin TEXT,
                    review_status TEXT NOT NULL DEFAULT 'pending',
                    evidence_json TEXT NOT NULL DEFAULT '[]',
                    quality_flags_json TEXT NOT NULL DEFAULT '[]',
                    selection_reasons_json TEXT NOT NULL DEFAULT '[]',
                    relevance_json TEXT,
                    uncertainty_json TEXT,
                    PRIMARY KEY (run_id, candidate_id)
                );
                CREATE INDEX IF NOT EXISTS run_candidates_review
                    ON run_candidates(run_id, review_status, label);

                CREATE TABLE IF NOT EXISTS selection_batches (
                    batch_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    purpose TEXT NOT NULL,
                    policy_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (batch_id, run_id)
                );

                CREATE TABLE IF NOT EXISTS batch_candidates (
                    batch_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    rank INTEGER NOT NULL CHECK (rank > 0),
                    selection_reasons_json TEXT NOT NULL,
                    PRIMARY KEY (batch_id, candidate_id),
                    UNIQUE (batch_id, rank),
                    FOREIGN KEY (batch_id, run_id)
                        REFERENCES selection_batches(batch_id, run_id) ON DELETE CASCADE,
                    FOREIGN KEY (run_id, candidate_id)
                        REFERENCES run_candidates(run_id, candidate_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS reviews (
                    review_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    label TEXT NOT NULL,
                    label_origin TEXT NOT NULL,
                    reviewer TEXT,
                    rationale TEXT,
                    corrected_start_ms INTEGER,
                    corrected_end_ms INTEGER,
                    reviewer_confidence REAL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (run_id, candidate_id)
                        REFERENCES run_candidates(run_id, candidate_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    attempt_id TEXT REFERENCES stage_attempts(attempt_id),
                    role TEXT NOT NULL,
                    path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
                    media_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (run_id, path, sha256)
                );

                CREATE TABLE IF NOT EXISTS artifact_refs (
                    artifact_ref_id TEXT PRIMARY KEY,
                    artifact_id TEXT NOT NULL,
                    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
                    attempt_id TEXT REFERENCES stage_attempts(attempt_id),
                    role TEXT NOT NULL,
                    path TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
                    media_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE (run_id, role, path, sha256)
                );

                """
            )
            run_source_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(run_sources)")
            }
            if "metadata_snapshot_json" not in run_source_columns:
                connection.execute(
                    "ALTER TABLE run_sources ADD COLUMN metadata_snapshot_json TEXT NOT NULL DEFAULT '{}'"
                )

            # Preserve the old content ID while adding a run/role/path association ID.
            if version < 2:
                connection.execute(
                    """UPDATE run_sources SET metadata_snapshot_json = (
                           SELECT metadata_json FROM source_videos
                           WHERE source_videos.source_video_id = run_sources.source_video_id
                       ) WHERE metadata_snapshot_json = '{}'"""
                )
                old_artifacts = connection.execute("SELECT * FROM artifacts").fetchall()
                for artifact in old_artifacts:
                    ref_id = _artifact_ref_id(
                        artifact["run_id"], artifact["role"], artifact["path"], artifact["sha256"]
                    )
                    connection.execute(
                        """INSERT OR IGNORE INTO artifact_refs
                           (artifact_ref_id, artifact_id, run_id, attempt_id, role, path, sha256,
                            size_bytes, media_type, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            ref_id,
                            artifact["artifact_id"],
                            artifact["run_id"],
                            artifact["attempt_id"],
                            artifact["role"],
                            artifact["path"],
                            artifact["sha256"],
                            artifact["size_bytes"],
                            artifact["media_type"],
                            artifact["created_at"],
                        ),
                    )
            connection.execute("PRAGMA user_version = 2")

    def create_run(
        self,
        *,
        task_id: str,
        task_fingerprint: str,
        profile: dict[str, Any],
    ) -> str:
        run_id = str(uuid.uuid4())
        with self._connect() as connection:
            connection.execute(
                """INSERT INTO runs
                   (run_id, task_id, task_fingerprint, profile_json, status, created_at)
                   VALUES (?, ?, ?, ?, 'running', ?)""",
                (run_id, task_id, task_fingerprint, _json(profile), _now()),
            )
        return run_id

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as connection:
            row = connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["profile"] = json.loads(result.pop("profile_json"))
        return result

    def list_runs(self, *, status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        if limit < 1:
            raise ValueError("limit must be positive")
        query = "SELECT run_id, task_id, task_fingerprint, status, created_at, completed_at FROM runs"
        params: tuple[Any, ...] = ()
        if status is not None:
            query += " WHERE status = ?"
            params = (status,)
        query += " ORDER BY created_at DESC LIMIT ?"
        params += (limit,)
        with self._connect() as connection:
            rows = connection.execute(query, params).fetchall()
        return [dict(row) for row in rows]

    def finish_run(self, run_id: str, *, status: str) -> None:
        if status not in {"completed", "partial", "failed"}:
            raise ValueError(f"Unsupported run status: {status}")
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE runs SET status = ?, completed_at = ?
                   WHERE run_id = ? AND status = 'running'""",
                (status, _now(), run_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"Run {run_id} is missing or is no longer active")

    def reopen_run(self, run_id: str) -> None:
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE runs SET status = 'running', completed_at = NULL
                   WHERE run_id = ? AND status IN ('completed', 'partial', 'failed')""",
                (run_id,),
            )
            if cursor.rowcount != 1:
                raise RuntimeError(f"Run {run_id} is missing or already active")

    def claim_stage(
        self,
        *,
        run_id: str,
        stage_key: str,
        stage_version: str,
        input_fingerprint: str,
        config_fingerprint: str,
    ) -> StageClaim:
        cache_key = _fingerprint(
            {
                "run_id": run_id,
                "stage_key": stage_key,
                "stage_version": stage_version,
                "input_fingerprint": input_fingerprint,
                "config_fingerprint": config_fingerprint,
            }
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cached = connection.execute(
                "SELECT output_json, artifacts_json FROM stage_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if cached is not None:
                connection.commit()
                return StageClaim(
                    cache_key=cache_key,
                    attempt_id=None,
                    reused=True,
                    output=json.loads(cached["output_json"]),
                    artifacts=tuple(json.loads(cached["artifacts_json"])),
                )

            active = connection.execute(
                "SELECT attempt_id FROM stage_attempts WHERE cache_key = ? AND status = 'running'",
                (cache_key,),
            ).fetchone()
            if active is not None:
                connection.rollback()
                raise StageAlreadyRunningError(
                    f"Stage {stage_key!r} is already running as {active['attempt_id']}"
                )

            attempt_id = str(uuid.uuid4())
            connection.execute(
                """INSERT INTO stage_attempts
                   (attempt_id, run_id, stage_key, stage_version, cache_key, status, started_at)
                   VALUES (?, ?, ?, ?, ?, 'running', ?)""",
                (attempt_id, run_id, stage_key, stage_version, cache_key, _now()),
            )
            connection.commit()
        return StageClaim(cache_key=cache_key, attempt_id=attempt_id, reused=False)

    def invalidate_stage_cache(self, cache_key: str) -> None:
        """Remove a cache entry whose referenced artifacts failed validation."""
        with self._connect() as connection:
            connection.execute("DELETE FROM stage_cache WHERE cache_key = ?", (cache_key,))

    def complete_stage(
        self,
        claim: StageClaim,
        *,
        output: dict[str, Any],
        artifacts: list[dict[str, Any]] | None = None,
    ) -> None:
        if claim.reused or claim.attempt_id is None:
            raise ValueError("A cached stage claim cannot be completed again")
        now = _now()
        artifact_records = artifacts or []
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            attempt = connection.execute(
                """SELECT run_id, stage_key, stage_version, status
                   FROM stage_attempts WHERE attempt_id = ?""",
                (claim.attempt_id,),
            ).fetchone()
            if attempt is None or attempt["status"] != "running":
                connection.rollback()
                raise RuntimeError("Stage attempt is missing or is no longer running")
            output_json = _json(output)
            connection.execute(
                """UPDATE stage_attempts SET status = 'succeeded', finished_at = ?, output_json = ?
                   WHERE attempt_id = ?""",
                (now, output_json, claim.attempt_id),
            )
            connection.execute(
                """INSERT OR REPLACE INTO stage_cache
                   (cache_key, stage_key, stage_version, output_json, artifacts_json, completed_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    claim.cache_key,
                    attempt["stage_key"],
                    attempt["stage_version"],
                    output_json,
                    _json(artifact_records),
                    now,
                ),
            )
            for artifact in artifact_records:
                artifact_ref_id = _artifact_ref_id(
                    attempt["run_id"], artifact["role"], artifact["path"], artifact["sha256"]
                )
                connection.execute(
                    """INSERT OR IGNORE INTO artifact_refs
                       (artifact_ref_id, artifact_id, run_id, attempt_id, role, path, sha256,
                        size_bytes, media_type, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        artifact_ref_id,
                        artifact["artifact_id"],
                        attempt["run_id"],
                        claim.attempt_id,
                        artifact["role"],
                        artifact["path"],
                        artifact["sha256"],
                        artifact["size_bytes"],
                        artifact["media_type"],
                        now,
                    ),
                )
                connection.execute(
                    """INSERT OR IGNORE INTO artifacts
                       (artifact_id, run_id, attempt_id, role, path, sha256, size_bytes,
                        media_type, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        artifact["artifact_id"],
                        attempt["run_id"],
                        claim.attempt_id,
                        artifact["role"],
                        artifact["path"],
                        artifact["sha256"],
                        artifact["size_bytes"],
                        artifact["media_type"],
                        now,
                    ),
                )
            connection.commit()

    def fail_stage(self, claim: StageClaim, *, error: dict[str, Any]) -> None:
        if claim.reused or claim.attempt_id is None:
            raise ValueError("A cached stage claim cannot be failed")
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE stage_attempts SET status = 'failed', finished_at = ?, error_json = ?
                   WHERE attempt_id = ? AND status = 'running'""",
                (_now(), _json(error), claim.attempt_id),
            )
            if cursor.rowcount != 1:
                raise RuntimeError("Stage attempt is missing or is no longer running")

    def mark_interrupted(self, attempt_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """UPDATE stage_attempts SET status = 'interrupted', finished_at = ?
                   WHERE attempt_id = ? AND status = 'running'""",
                (_now(), attempt_id),
            )

    def recover_interrupted(self, run_id: str) -> int:
        """Mark leftover attempts interrupted before resuming one local run."""
        with self._connect() as connection:
            cursor = connection.execute(
                """UPDATE stage_attempts SET status = 'interrupted', finished_at = ?
                   WHERE run_id = ? AND status = 'running'""",
                (_now(), run_id),
            )
            return cursor.rowcount

    def add_source_video(
        self,
        *,
        run_id: str,
        source_video_id: str,
        canonical_url: str,
        metadata: dict[str, Any] | None = None,
        discovery: dict[str, Any] | None = None,
    ) -> None:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO source_videos
                   (source_video_id, canonical_url, metadata_json, first_seen_at, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(source_video_id) DO UPDATE SET
                     canonical_url = excluded.canonical_url,
                     metadata_json = excluded.metadata_json,
                     updated_at = excluded.updated_at""",
                (source_video_id, canonical_url, _json(metadata or {}), now, now),
            )
            connection.execute(
                """INSERT INTO run_sources
                   (run_id, source_video_id, discovery_json, metadata_snapshot_json)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(run_id, source_video_id) DO UPDATE SET
                     discovery_json = excluded.discovery_json,
                     metadata_snapshot_json = excluded.metadata_snapshot_json""",
                (run_id, source_video_id, _json(discovery or {}), _json(metadata or {})),
            )
            connection.commit()

    def record_candidate(
        self,
        *,
        run_id: str,
        candidate_id: str,
        source_video_id: str,
        start_ms: int,
        end_ms: int,
        evidence: list[dict[str, Any]] | None = None,
        quality_flags: list[str] | None = None,
        selection_reasons: list[str] | None = None,
        relevance: dict[str, Any] | None = None,
        uncertainty: dict[str, Any] | None = None,
    ) -> None:
        if start_ms < 0 or end_ms <= start_ms:
            raise ValueError("Candidate intervals require 0 <= start_ms < end_ms")
        expected_id = make_candidate_id(source_video_id, start_ms, end_ms)
        if candidate_id != expected_id:
            raise ValueError(f"candidate_id must be the stable interval ID {expected_id!r}")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """SELECT source_video_id, start_ms, end_ms FROM candidate_intervals
                   WHERE candidate_id = ?""",
                (candidate_id,),
            ).fetchone()
            if existing is not None and (
                existing["source_video_id"] != source_video_id
                or existing["start_ms"] != start_ms
                or existing["end_ms"] != end_ms
            ):
                connection.rollback()
                raise RuntimeError("Candidate ID already points to a different interval")
            prior_candidate = connection.execute(
                """SELECT selection_reasons_json FROM run_candidates
                   WHERE run_id = ? AND candidate_id = ?""",
                (run_id, candidate_id),
            ).fetchone()
            reasons = list(selection_reasons or [])
            if prior_candidate is not None:
                prior_reasons = json.loads(prior_candidate["selection_reasons_json"])
                if "hard_negative" in prior_reasons and "hard_negative" not in reasons:
                    reasons.append("hard_negative")
            connection.execute(
                """INSERT INTO candidate_intervals
                   (candidate_id, source_video_id, start_ms, end_ms, created_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(candidate_id) DO NOTHING""",
                (candidate_id, source_video_id, start_ms, end_ms, _now()),
            )
            connection.execute(
                """INSERT INTO run_candidates
                   (run_id, candidate_id, evidence_json, quality_flags_json,
                    selection_reasons_json, relevance_json, uncertainty_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(run_id, candidate_id) DO UPDATE SET
                     evidence_json = excluded.evidence_json,
                     quality_flags_json = excluded.quality_flags_json,
                     selection_reasons_json = excluded.selection_reasons_json,
                     relevance_json = excluded.relevance_json,
                     uncertainty_json = excluded.uncertainty_json""",
                (
                    run_id,
                    candidate_id,
                    _json(evidence or []),
                    _json(quality_flags or []),
                    _json(reasons),
                    _json(relevance) if relevance is not None else None,
                    _json(uncertainty) if uncertainty is not None else None,
                ),
            )
            connection.commit()

    def record_review(
        self,
        *,
        run_id: str,
        candidate_id: str,
        label: str,
        label_origin: str = "human",
        reviewer: str | None = None,
        rationale: str | None = None,
        corrected_start_ms: int | None = None,
        corrected_end_ms: int | None = None,
        reviewer_confidence: float | None = None,
        hard_negative: bool = False,
    ) -> str:
        if label not in {"positive", "negative", "ambiguous", "unlabeled"}:
            raise ValueError(f"Unsupported label: {label}")
        if label_origin not in {"human", "weak_metadata", "weak_caption", "model"}:
            raise ValueError(f"Unsupported label origin: {label_origin}")
        if (corrected_start_ms is None) != (corrected_end_ms is None):
            raise ValueError("Corrected intervals require both start and end timestamps")
        if (
            corrected_start_ms is not None
            and corrected_end_ms is not None
            and (corrected_start_ms < 0 or corrected_end_ms <= corrected_start_ms)
        ):
            raise ValueError("Corrected intervals require 0 <= start_ms < end_ms")
        if reviewer_confidence is not None and not 0 <= reviewer_confidence <= 1:
            raise ValueError("reviewer_confidence must be between 0 and 1")
        if hard_negative and label != "negative":
            raise ValueError("hard_negative can only be recorded for a negative label")
        review_id = str(uuid.uuid4())
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            candidate = connection.execute(
                """SELECT selection_reasons_json FROM run_candidates
                   WHERE run_id = ? AND candidate_id = ?""",
                (run_id, candidate_id),
            ).fetchone()
            if candidate is None:
                connection.rollback()
                raise ValueError(f"Candidate {candidate_id!r} is not part of run {run_id!r}")
            selection_reasons = json.loads(candidate["selection_reasons_json"])
            if hard_negative and "hard_negative" not in selection_reasons:
                selection_reasons.append("hard_negative")
            elif not hard_negative and "hard_negative" in selection_reasons:
                selection_reasons.remove("hard_negative")
            connection.execute(
                """INSERT INTO reviews
                   (review_id, run_id, candidate_id, label, label_origin, reviewer, rationale,
                    corrected_start_ms, corrected_end_ms, reviewer_confidence, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    review_id,
                    run_id,
                    candidate_id,
                    label,
                    label_origin,
                    reviewer,
                    rationale,
                    corrected_start_ms,
                    corrected_end_ms,
                    reviewer_confidence,
                    _now(),
                ),
            )
            review_status = "corrected" if corrected_start_ms is not None else "reviewed"
            connection.execute(
                """UPDATE run_candidates SET label = ?, label_origin = ?,
                   review_status = ?, selection_reasons_json = ?
                   WHERE run_id = ? AND candidate_id = ?""",
                (label, label_origin, review_status, _json(selection_reasons), run_id, candidate_id),
            )
            connection.commit()
        return review_id

    def list_candidates(self, run_id: str) -> list[dict[str, Any]]:
        return self._list_candidates(run_id)

    def list_batch_candidates(self, run_id: str, batch_id: str) -> list[dict[str, Any]]:
        return self._list_candidates(run_id, batch_id=batch_id)

    def save_selection_batch(
        self,
        *,
        batch_id: str,
        run_id: str,
        purpose: str,
        policy: dict[str, Any],
        candidates: list[dict[str, Any]],
    ) -> None:
        now = _now()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(
                """INSERT INTO selection_batches (batch_id, run_id, purpose, policy_json, created_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(batch_id) DO UPDATE SET
                     purpose = excluded.purpose, policy_json = excluded.policy_json""",
                (batch_id, run_id, purpose, _json(policy), now),
            )
            connection.execute("DELETE FROM batch_candidates WHERE batch_id = ?", (batch_id,))
            connection.executemany(
                """INSERT INTO batch_candidates
                   (batch_id, run_id, candidate_id, rank, selection_reasons_json)
                   VALUES (?, ?, ?, ?, ?)""",
                [
                    (
                        batch_id,
                        run_id,
                        candidate["candidate_id"],
                        candidate["rank"],
                        _json(candidate["selection_reasons"]),
                    )
                    for candidate in candidates
                ],
            )
            connection.commit()

    def latest_selection_batch(self, run_id: str, *, purpose: str) -> str | None:
        with self._connect() as connection:
            row = connection.execute(
                """SELECT batch_id FROM selection_batches
                   WHERE run_id = ? AND purpose = ? ORDER BY created_at DESC LIMIT 1""",
                (run_id, purpose),
            ).fetchone()
        return row["batch_id"] if row else None

    def _list_candidates(self, run_id: str, *, batch_id: str | None = None) -> list[dict[str, Any]]:
        batch_join = ""
        batch_fields = "NULL AS batch_rank, NULL AS batch_reasons_json"
        params: tuple[Any, ...] = (run_id,)
        if batch_id is not None:
            batch_join = """JOIN batch_candidates AS bc
                              ON bc.run_id = rc.run_id AND bc.candidate_id = rc.candidate_id
                              AND bc.batch_id = ?"""
            batch_fields = "bc.rank AS batch_rank, bc.selection_reasons_json AS batch_reasons_json"
            params = (batch_id, run_id)
        with self._connect() as connection:
            rows = connection.execute(
                f"""SELECT ci.candidate_id, ci.source_video_id, ci.start_ms, ci.end_ms,
                          rs.metadata_snapshot_json AS metadata_json, rs.discovery_json,
                          rc.label, rc.label_origin,
                          rc.review_status, rc.evidence_json, rc.quality_flags_json,
                          rc.selection_reasons_json, rc.relevance_json, rc.uncertainty_json,
                          {batch_fields}
                   FROM run_candidates AS rc
                   JOIN candidate_intervals AS ci ON ci.candidate_id = rc.candidate_id
                   JOIN run_sources AS rs ON rs.source_video_id = ci.source_video_id
                                          AND rs.run_id = rc.run_id
                   {batch_join}
                   WHERE rc.run_id = ?
                   ORDER BY batch_rank IS NULL, batch_rank, ci.source_video_id, ci.start_ms""",
                params,
            ).fetchall()
        candidates = []
        for row in rows:
            candidate = dict(row)
            candidate["source_metadata"] = json.loads(candidate.pop("metadata_json"))
            candidate["discovery"] = json.loads(candidate.pop("discovery_json"))
            candidate["canonical_url"] = candidate["source_metadata"].get("canonical_url", "")
            candidate["batch_rank"] = candidate["batch_rank"]
            batch_reasons_json = candidate.pop("batch_reasons_json")
            candidate["batch_selection_reasons"] = (
                json.loads(batch_reasons_json) if batch_reasons_json is not None else []
            )
            for field in (
                "evidence_json",
                "quality_flags_json",
                "selection_reasons_json",
                "relevance_json",
                "uncertainty_json",
            ):
                raw = candidate.pop(field)
                name = field.removesuffix("_json")
                candidate[name] = json.loads(raw) if raw is not None else None
            candidates.append(candidate)
        return candidates

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        try:
            yield connection
        finally:
            connection.close()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _fingerprint(value: dict[str, Any]) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _artifact_ref_id(run_id: str, role: str, path: str, sha256: str) -> str:
    return "aref_" + _fingerprint(
        {"run_id": run_id, "role": role, "path": path, "sha256": sha256}
    )[:24]
