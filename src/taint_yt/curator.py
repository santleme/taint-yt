from __future__ import annotations

import hashlib
import json
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from filelock import FileLock, Timeout

from taint_yt.artifacts import ArtifactStore
from taint_yt.captions import CaptionCue, parse_webvtt
from taint_yt.intervals import propose_caption_intervals, propose_sparse_metadata_intervals
from taint_yt.models import TaskProfile, VideoMetadata
from taint_yt.selection import select_initial_review_batch
from taint_yt.source.youtube import YouTubeSource
from taint_yt.state import RunStore, StageClaim
from taint_yt.task import task_fingerprint


@dataclass(slots=True)
class RunReport:
    run_id: str
    status: str
    source_video_count: int
    caption_track_count: int
    caption_cue_count: int
    candidate_count: int
    review_batch_count: int
    review_packet_path: Path | None
    errors: list[dict[str, str]] = field(default_factory=list)


class Curator:
    """Task-level orchestration for resumable source discovery and review candidates."""

    def __init__(
        self,
        *,
        source: YouTubeSource,
        state: RunStore,
        artifacts: ArtifactStore,
        staging_root: str | Path,
    ) -> None:
        self.source = source
        self.state = state
        self.artifacts = artifacts
        self.staging_root = Path(staging_root)
        self.staging_root.mkdir(parents=True, exist_ok=True)

    def run(
        self,
        profile: TaskProfile,
        *,
        resume_run_id: str | None = None,
        on_run_started: Callable[[str], None] | None = None,
    ) -> RunReport:
        if resume_run_id is None:
            run_id = self.state.create_run(
                task_id=profile.task_id,
                task_fingerprint=task_fingerprint(profile),
                profile=profile.model_dump(mode="json"),
            )
        else:
            run_id = resume_run_id
        if on_run_started is not None:
            on_run_started(run_id)

        lock_path = self.state.path.parent / ".locks" / f"{run_id}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(str(lock_path), timeout=0):
                return self._run_locked(profile, run_id, is_resume=resume_run_id is not None)
        except Timeout as error:
            raise RuntimeError(f"Run {run_id} is already active in another process") from error

    def _run_locked(self, profile: TaskProfile, run_id: str, *, is_resume: bool) -> RunReport:
        profile_hash = task_fingerprint(profile)
        if is_resume:
            existing = self.state.get_run(run_id)
            if existing is None:
                raise ValueError(f"Unknown run_id: {run_id}")
            if existing["task_fingerprint"] != profile_hash:
                raise ValueError("The task profile does not match the profile used to create this run")
            if existing["status"] != "running":
                self.state.reopen_run(run_id)
            self.state.recover_interrupted(run_id)

        errors: list[dict[str, str]] = []
        videos, discovery_queries = self._discover(run_id, profile, profile_hash, errors)
        caption_track_count = 0
        caption_cue_count = 0

        for video in videos:
            self.state.add_source_video(
                run_id=run_id,
                source_video_id=video.source_video_id,
                canonical_url=video.canonical_url,
                metadata=video.model_dump(mode="json"),
                discovery={"queries": discovery_queries.get(video.source_video_id, [])},
            )
            try:
                video = self._metadata(run_id, video)
                self.state.add_source_video(
                    run_id=run_id,
                    source_video_id=video.source_video_id,
                    canonical_url=video.canonical_url,
                    metadata=video.model_dump(mode="json"),
                    discovery={"queries": discovery_queries.get(video.source_video_id, [])},
                )
            except Exception as error:
                errors.append(
                    {"stage": "metadata", "source_video_id": video.source_video_id, "error": str(error)}
                )
                # Keep the search result as a weak source record; sparse windows may still be reviewable.

            if not self._within_duration_range(video, profile):
                continue

            try:
                tracks, track_cues = self._captions(run_id, video, profile)
                caption_track_count += len(tracks)
                caption_cue_count += sum(len(cues) for cues in track_cues.values())
            except Exception as error:
                errors.append(
                    {"stage": "captions", "source_video_id": video.source_video_id, "error": str(error)}
                )
                track_cues = {}
                tracks = []

            try:
                self._candidates(run_id, video, profile, tracks, track_cues, profile_hash)
            except Exception as error:
                errors.append(
                    {
                        "stage": "candidate_intervals",
                        "source_video_id": video.source_video_id,
                        "error": str(error),
                    }
                )

        try:
            batch_id = self._initial_review_batch(run_id, profile, profile_hash)
            packet = self._review_packet(run_id, profile_hash)
        except Exception as error:
            errors.append({"stage": "review_packet", "source_video_id": "", "error": str(error)})
            packet = None
            batch_id = self.state.latest_selection_batch(run_id, purpose="initial_review")

        candidate_count = len(self.state.list_candidates(run_id))
        review_batch_count = (
            len(self.state.list_batch_candidates(run_id, batch_id)) if batch_id is not None else 0
        )
        status = "completed" if not errors else "partial"
        if not videos and errors:
            status = "failed"
        self.state.finish_run(run_id, status=status)
        return RunReport(
            run_id=run_id,
            status=status,
            source_video_count=len(videos),
            caption_track_count=caption_track_count,
            caption_cue_count=caption_cue_count,
            candidate_count=candidate_count,
            review_batch_count=review_batch_count,
            review_packet_path=packet,
            errors=errors,
        )

    def refresh_review_packet(self, run_id: str) -> Path:
        """Rebuild the review packet from current labels under the run lock."""
        existing = self.state.get_run(run_id)
        if existing is None:
            raise ValueError(f"Unknown run_id: {run_id}")
        lock_path = self.state.path.parent / ".locks" / f"{run_id}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with FileLock(str(lock_path), timeout=0):
                return self._review_packet(run_id, existing["task_fingerprint"])
        except Timeout as error:
            raise RuntimeError(f"Run {run_id} is already active in another process") from error

    def record_review(self, **decision: Any) -> str:
        """Append one review decision while excluding concurrent writes to the same run."""
        run_id = decision["run_id"]
        lock_path = self.state.path.parent / ".locks" / f"{run_id}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with FileLock(str(lock_path)):
            return self.state.record_review(**decision)

    def _discover(
        self,
        run_id: str,
        profile: TaskProfile,
        profile_hash: str,
        errors: list[dict[str, str]],
    ) -> tuple[list[VideoMetadata], dict[str, list[str]]]:
        query_results: list[tuple[str, list[VideoMetadata]]] = []
        max_result_count = 0
        for query in profile.search.queries:
            config = {"query": query, "limit": profile.search.max_videos}
            claim = self._claim(
                run_id=run_id,
                stage_key=f"discover:{_fingerprint({'query': query})[:16]}",
                stage_version=f"youtube-discovery-v1/yt-dlp-{self.source.revision}",
                input_fingerprint=_fingerprint({"query": query}),
                config_fingerprint=_fingerprint({"profile": profile_hash, **config}),
            )
            if claim.reused:
                output = claim.output or {}
            else:
                try:
                    results = self.source.search(query, limit=profile.search.max_videos)
                    output = {"videos": [item.model_dump(mode="json") for item in results]}
                    self.state.complete_stage(claim, output=output)
                except Exception as error:
                    self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
                    errors.append({"stage": "discovery", "source_video_id": query, "error": str(error)})
                    continue

            videos = [VideoMetadata.model_validate(raw) for raw in output.get("videos", [])]
            query_results.append((query, videos))
            max_result_count = max(max_result_count, len(videos))

        found: dict[str, VideoMetadata] = {}
        discovery_queries: dict[str, list[str]] = {}
        # Interleave results so one broad query cannot consume the entire source budget.
        for index in range(max_result_count):
            for query, query_videos in query_results:
                if index >= len(query_videos):
                    continue
                video = query_videos[index]
                if video.source_video_id in found:
                    if query not in discovery_queries[video.source_video_id]:
                        discovery_queries[video.source_video_id].append(query)
                elif len(found) < profile.search.max_videos:
                    found[video.source_video_id] = video
                    discovery_queries[video.source_video_id] = [query]
            if len(found) >= profile.search.max_videos:
                break
        return list(found.values()), discovery_queries

    def _metadata(self, run_id: str, discovered: VideoMetadata) -> VideoMetadata:
        input_fingerprint = _fingerprint({"source_video_id": discovered.source_video_id})
        config_fingerprint = _fingerprint({"yt_dlp_revision": self.source.revision})
        claim = self._claim(
            run_id=run_id,
            stage_key=f"metadata:{discovered.source_video_id}",
            stage_version=f"youtube-metadata-v1/yt-dlp-{self.source.revision}",
            input_fingerprint=input_fingerprint,
            config_fingerprint=config_fingerprint,
        )
        if claim.reused:
            return VideoMetadata.model_validate(claim.output["video"])
        try:
            video = self.source.metadata(discovered.source_video_id)
            self.state.complete_stage(claim, output={"video": video.model_dump(mode="json")})
            return video
        except Exception as error:
            self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
            raise

    def _captions(
        self,
        run_id: str,
        video: VideoMetadata,
        profile: TaskProfile,
    ) -> tuple[list[dict[str, Any]], dict[str, list[CaptionCue]]]:
        input_fingerprint = _fingerprint(
            {
                "source_video_id": video.source_video_id,
                "manual_languages": video.manual_caption_languages,
                "automatic_languages": video.automatic_caption_languages,
            }
        )
        config = {
            "caption_languages": profile.search.caption_languages,
            "caption_parser": "webvtt-v1",
        }
        claim = self._claim(
            run_id=run_id,
            stage_key=f"captions:{video.source_video_id}",
            stage_version=f"youtube-captions-v2-vtt-only/yt-dlp-{self.source.revision}",
            input_fingerprint=input_fingerprint,
            config_fingerprint=_fingerprint(config),
        )
        if claim.reused:
            output = claim.output or {"tracks": []}
        else:
            output: dict[str, Any] = {"tracks": []}
            artifact_records: list[dict[str, Any]] = []
            try:
                with tempfile.TemporaryDirectory(prefix="taint-captions-", dir=self.staging_root) as temp_dir:
                    tracks = self.source.download_captions(
                        video,
                        languages=profile.search.caption_languages,
                        staging_root=temp_dir,
                    )
                    for track in tracks:
                        cues = parse_webvtt(track.path, language=track.language, origin=track.origin)
                        raw_ref = self.artifacts.put_file(
                            role="captions-raw",
                            source=track.path,
                            media_type="text/vtt",
                        )
                        cue_ref = self.artifacts.put_json(
                            role="captions-normalized",
                            value=[cue.to_dict() for cue in cues],
                        )
                        output["tracks"].append(
                            {
                                "language": track.language,
                                "origin": track.origin,
                                "cue_count": len(cues),
                                "raw_artifact": raw_ref,
                                "cues_artifact": cue_ref,
                            }
                        )
                        artifact_records.extend([raw_ref, cue_ref])
                self.state.complete_stage(claim, output=output, artifacts=artifact_records)
            except Exception as error:
                self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
                raise

        track_cues: dict[str, list[CaptionCue]] = {}
        for track in output.get("tracks", []):
            cue_values = self.artifacts.read_json(track["cues_artifact"])
            track_cues[f"{track['language']}:{track['origin']}"] = [
                CaptionCue(**cue) for cue in cue_values
            ]
        return output.get("tracks", []), track_cues

    def _candidates(
        self,
        run_id: str,
        video: VideoMetadata,
        profile: TaskProfile,
        tracks: list[dict[str, Any]],
        track_cues: dict[str, list[CaptionCue]],
        profile_hash: str,
    ) -> None:
        cues = [cue for language_cues in track_cues.values() for cue in language_cues]
        cues_fingerprint = _fingerprint(
            {
                "tracks": [
                    {
                        "language": track["language"],
                        "origin": track["origin"],
                        "sha256": track["cues_artifact"]["sha256"],
                    }
                    for track in tracks
                ],
                "duration_seconds": video.duration_seconds,
                "title": video.title,
                "description": video.description,
            }
        )
        config = {
            "profile_fingerprint": profile_hash,
            "padding_ms": 5000,
            "merge_gap_ms": 2500,
            "max_interval_ms": 30000,
        }
        claim = self._claim(
            run_id=run_id,
            stage_key=f"candidate-intervals:{video.source_video_id}",
            stage_version="candidate-interval-proposals-v2",
            input_fingerprint=cues_fingerprint,
            config_fingerprint=_fingerprint(config),
        )
        if claim.reused:
            return
        try:
            candidates: list[dict[str, Any]] = []
            for language_cues in track_cues.values():
                candidates.extend(
                    propose_caption_intervals(
                        source_video_id=video.source_video_id,
                        cues=language_cues,
                        task=profile,
                        duration_seconds=video.duration_seconds,
                    )
                )
            deduplicated: dict[tuple[int, int], dict[str, Any]] = {}
            for candidate in candidates:
                key = (candidate["start_ms"], candidate["end_ms"])
                if key not in deduplicated:
                    deduplicated[key] = candidate
                else:
                    current = deduplicated[key]
                    current["evidence"].extend(candidate["evidence"])
                    current["relevance"]["matched_terms"] = sorted(
                        set(current["relevance"]["matched_terms"])
                        | set(candidate["relevance"]["matched_terms"])
                    )
                    current["relevance"]["raw_score"] = max(
                        current["relevance"]["raw_score"], candidate["relevance"]["raw_score"]
                    )
            candidates = list(deduplicated.values())
            if not candidates:
                candidates = propose_sparse_metadata_intervals(
                    source_video_id=video.source_video_id,
                    title=video.title,
                    description=video.description,
                    task=profile,
                    duration_seconds=video.duration_seconds,
                )
            for candidate in candidates:
                self.state.record_candidate(
                    run_id=run_id,
                    candidate_id=candidate["candidate_id"],
                    source_video_id=candidate["source_video_id"],
                    start_ms=candidate["start_ms"],
                    end_ms=candidate["end_ms"],
                    evidence=candidate["evidence"],
                    quality_flags=candidate["quality_flags"],
                    selection_reasons=candidate["selection_reasons"],
                    relevance=candidate["relevance"],
                )
            self.state.complete_stage(claim, output={"candidate_count": len(candidates)})
        except Exception as error:
            if not claim.reused:
                self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
            raise

    def _initial_review_batch(self, run_id: str, profile: TaskProfile, profile_hash: str) -> str:
        candidates = [
            candidate
            for candidate in self.state.list_candidates(run_id)
            if candidate["review_status"] in {"pending", "adjudication_needed"}
        ]
        if not candidates:
            existing_batch = self.state.latest_selection_batch(run_id, purpose="initial_review")
            if existing_batch is not None:
                return existing_batch
        policy = profile.selection.model_dump(mode="json")
        selection_version = "initial-review-selection-v2"
        inputs = [
            {
                "candidate_id": candidate["candidate_id"],
                "source_video_id": candidate["source_video_id"],
                "relevance": candidate["relevance"],
            }
            for candidate in candidates
        ]
        claim = self._claim(
            run_id=run_id,
            stage_key="select-initial-review",
            stage_version=selection_version,
            input_fingerprint=_fingerprint(inputs),
            config_fingerprint=_fingerprint({"profile": profile_hash, "policy": policy}),
        )
        if claim.reused:
            return str((claim.output or {})["batch_id"])

        try:
            selected = select_initial_review_batch(
                candidates=candidates,
                batch_size=profile.selection.first_review_batch_size,
                max_per_video=profile.selection.max_intervals_per_video,
                random_audit_fraction=profile.selection.random_audit_fraction,
                seed=profile_hash,
            )
            batch_id = "batch_" + _fingerprint(
                {
                    "run_id": run_id,
                    "purpose": "initial_review",
                    "selector_revision": selection_version,
                    "profile": profile_hash,
                    "inputs": inputs,
                    "policy": policy,
                }
            )[:24]
            self.state.save_selection_batch(
                batch_id=batch_id,
                run_id=run_id,
                purpose="initial_review",
                policy=policy,
                candidates=selected,
            )
            self.state.complete_stage(
                claim,
                output={"batch_id": batch_id, "candidate_count": len(selected)},
            )
            return batch_id
        except Exception as error:
            self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
            raise

    def _review_packet(self, run_id: str, profile_hash: str) -> Path:
        batch_id = self.state.latest_selection_batch(run_id, purpose="initial_review")
        if batch_id is None:
            run = self.state.get_run(run_id)
            if run is None:
                raise ValueError(f"Unknown run_id: {run_id}")
            profile = TaskProfile.model_validate(run["profile"])
            batch_id = self._initial_review_batch(run_id, profile, profile_hash)
        candidates = self.state.list_batch_candidates(run_id, batch_id)
        input_fingerprint = _fingerprint(
            [
                {
                    "candidate_id": candidate["candidate_id"],
                    "label": candidate["label"],
                    "label_origin": candidate["label_origin"],
                    "review_status": candidate["review_status"],
                    "evidence": candidate["evidence"],
                    "quality_flags": candidate["quality_flags"],
                    "selection_reasons": candidate["selection_reasons"],
                    "batch_rank": candidate["batch_rank"],
                    "batch_selection_reasons": candidate["batch_selection_reasons"],
                    "relevance": candidate["relevance"],
                    "uncertainty": candidate["uncertainty"],
                    "metadata": candidate["source_metadata"],
                    "discovery": candidate["discovery"],
                    "start_ms": candidate["start_ms"],
                    "end_ms": candidate["end_ms"],
                }
                for candidate in candidates
            ]
        )
        claim = self._claim(
            run_id=run_id,
            stage_key="review-packet",
            stage_version="review-packet-jsonl-v2",
            input_fingerprint=input_fingerprint,
            config_fingerprint=profile_hash,
        )
        if claim.reused:
            if not claim.artifacts:
                raise RuntimeError("Cached review packet has no artifact reference")
            return self.artifacts.root / claim.artifacts[0]["path"]

        try:
            rows = []
            for candidate in candidates:
                metadata = candidate["source_metadata"]
                seconds = candidate["start_ms"] // 1000
                source_url = candidate["canonical_url"]
                separator = "&" if "?" in source_url else "?"
                rows.append(
                    {
                        "candidate_id": candidate["candidate_id"],
                        "source_video_id": candidate["source_video_id"],
                        "title": metadata.get("title", ""),
                        "discovery": candidate["discovery"],
                        "source_url": source_url,
                        "source_url_at_start": f"{source_url}{separator}t={seconds}s",
                        "start_ms": candidate["start_ms"],
                        "end_ms": candidate["end_ms"],
                        "label": candidate["label"],
                        "review_status": candidate["review_status"],
                        "label_origin": candidate["label_origin"],
                        "batch_id": batch_id,
                        "batch_rank": candidate["batch_rank"],
                        "batch_selection_reasons": candidate["batch_selection_reasons"],
                        "evidence": candidate["evidence"],
                        "quality_flags": candidate["quality_flags"],
                        "selection_reasons": candidate["selection_reasons"],
                        "relevance": candidate["relevance"],
                        "uncertainty": candidate["uncertainty"],
                    }
                )
            content = "".join(
                json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
                for row in rows
            ).encode("utf-8")
            packet_ref = self.artifacts.put_bytes(
                role="review-packets",
                content=content,
                suffix=".jsonl",
                media_type="application/x-ndjson",
            )
            self.state.complete_stage(
                claim,
                output={"candidate_count": len(rows), "artifact": packet_ref},
                artifacts=[packet_ref],
            )
        except Exception as error:
            self.state.fail_stage(claim, error={"type": type(error).__name__, "message": str(error)})
            raise
        return self.artifacts.root / packet_ref["path"]

    def _claim(self, **kwargs: Any) -> StageClaim:
        claim = self.state.claim_stage(**kwargs)
        if claim.reused and any(not self.artifacts.verify(item) for item in claim.artifacts):
            self.state.invalidate_stage_cache(claim.cache_key)
            claim = self.state.claim_stage(**kwargs)
        return claim

    @staticmethod
    def _within_duration_range(video: VideoMetadata, profile: TaskProfile) -> bool:
        duration = video.duration_seconds
        if duration is None:
            return True
        if profile.search.min_duration_seconds is not None:
            if duration < profile.search.min_duration_seconds:
                return False
        if profile.search.max_duration_seconds is not None:
            if duration > profile.search.max_duration_seconds:
                return False
        return True


def _fingerprint(value: Any) -> str:
    canonical = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
