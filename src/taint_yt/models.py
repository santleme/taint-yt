from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Modality(StrEnum):
    VISUAL = "visual"
    SPEECH = "speech"
    ON_SCREEN_TEXT = "on_screen_text"


class NaturalCondition(StrEnum):
    LOW_RESOLUTION = "low_resolution"
    COMPRESSION = "compression"
    MOTION_BLUR = "motion_blur"
    OCCLUSION = "occlusion"
    CAMERA_SHAKE = "camera_shake"
    LOW_LIGHT = "low_light"
    OVEREXPOSURE = "overexposure"
    STATIC_SCENE = "static_scene"
    NOISY_AUDIO = "noisy_audio"
    MISSING_AUDIO = "missing_audio"
    CAPTION_MISMATCH = "caption_mismatch"
    CAPTION_TIMING_ERROR = "caption_timing_error"


class Label(StrEnum):
    POSITIVE = "positive"
    NEGATIVE = "negative"
    AMBIGUOUS = "ambiguous"
    UNLABELED = "unlabeled"


class LabelOrigin(StrEnum):
    HUMAN = "human"
    WEAK_METADATA = "weak_metadata"
    WEAK_CAPTION = "weak_caption"
    MODEL = "model"


class ReviewStatus(StrEnum):
    PENDING = "pending"
    REVIEWED = "reviewed"
    CORRECTED = "corrected"
    ADJUDICATION_NEEDED = "adjudication_needed"


class SelectionReason(StrEnum):
    RELEVANCE = "relevance"
    UNCERTAINTY = "uncertainty"
    DIVERSITY = "diversity"
    HARD_NEGATIVE = "hard_negative"
    CONDITION_COVERAGE = "condition_coverage"
    CONFUSING_CASE_COVERAGE = "confusing_case_coverage"
    RANDOM_AUDIT = "random_audit"


class TargetSituation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=8)
    positive_cues: list[str] = Field(default_factory=list)
    confusing_cases: list[str] = Field(default_factory=list)
    modalities: list[Modality] = Field(default_factory=lambda: [Modality.VISUAL])


class VideoMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_video_id: str
    canonical_url: str
    title: str
    description: str = ""
    duration_seconds: float | None = Field(default=None, ge=0)
    channel_id: str | None = None
    channel_name: str | None = None
    upload_date: str | None = None
    language: str | None = None
    manual_caption_languages: list[str] = Field(default_factory=list)
    automatic_caption_languages: list[str] = Field(default_factory=list)


class SearchProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    queries: list[str] = Field(min_length=1)
    caption_languages: list[str] = Field(default_factory=lambda: ["pt", "en"])
    max_videos: int = Field(default=100, ge=1)
    min_duration_seconds: int | None = Field(default=None, ge=0)
    max_duration_seconds: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def duration_range_is_valid(self) -> SearchProfile:
        if (
            self.min_duration_seconds is not None
            and self.max_duration_seconds is not None
            and self.max_duration_seconds <= self.min_duration_seconds
        ):
            raise ValueError("max_duration_seconds must exceed min_duration_seconds")
        if any(not query.strip() for query in self.queries):
            raise ValueError("queries cannot contain empty strings")
        if any(not language.strip() for language in self.caption_languages):
            raise ValueError("caption_languages cannot contain empty strings")
        return self


class SelectionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_review_batch_size: int = Field(default=40, ge=1)
    max_intervals_per_video: int = Field(default=5, ge=1)
    random_audit_fraction: float = Field(default=0.1, ge=0, le=1)


class SyntheticPerturbationProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    families: list[str] = Field(default_factory=list)
    seed: int = 0


class DataConditionProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    natural_policy: Literal["record", "prefer", "exclude"] = "record"
    observed_conditions: list[NaturalCondition] = Field(default_factory=list)
    synthetic_perturbations: SyntheticPerturbationProfile = Field(
        default_factory=SyntheticPerturbationProfile
    )


class TaskProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: Literal[1] = 1
    task_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")
    target: TargetSituation
    search: SearchProfile
    selection: SelectionProfile = Field(default_factory=SelectionProfile)
    data_conditions: DataConditionProfile = Field(default_factory=DataConditionProfile)

    @model_validator(mode="after")
    def target_has_cues(self) -> TaskProfile:
        if not self.target.positive_cues:
            raise ValueError("target.positive_cues must include at least one observable cue")
        if not self.target.modalities:
            raise ValueError("target.modalities must include at least one modality")
        return self


class CandidateInterval(BaseModel):
    model_config = ConfigDict(extra="forbid")

    candidate_id: str
    source_video_id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def interval_has_positive_duration(self) -> CandidateInterval:
        if self.end_ms <= self.start_ms:
            raise ValueError("candidate intervals are half-open and require end_ms > start_ms")
        return self


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    SKIPPED = "skipped"
