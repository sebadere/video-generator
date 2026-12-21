"""Versioned, validated boundaries between agents and deterministic services."""
from datetime import datetime
from math import isclose
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

Tone = Literal["broad", "irreverent"]
Family = Literal["absurd_daily", "impossible_transformation"]
StyleText = Annotated[str, Field(min_length=1, max_length=3000)]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Gemini's schema serializer rejects numeric Literal/const values. Bounds
    # retain the exact integer wire version without relaxing local validation.
    schema_version: int = Field(default=1, strict=True, ge=1, le=1)


class Observation(Contract):
    attribute: str
    value: str
    start_seconds: float | None = Field(default=None, ge=0)
    end_seconds: float | None = Field(default=None, ge=0)
    confidence: float = Field(ge=0, le=1)
    evidence: str


class ReferenceAnalysis(Contract):
    reference_id: str
    coverage: Literal["video", "image", "metadata"]
    ai_origin: Literal["declared", "probable", "unknown"] = "unknown"
    observations: list[Observation] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    summary: str
    hypotheses: list[str] = Field(default_factory=list)


class CaptionStyle(Contract):
    """Bounded raster styling at the fixed 720 × 1280 export resolution."""

    font_family: Literal["sans_bold", "mono_bold"] = "sans_bold"
    font_size: int = Field(default=38, ge=28, le=60)
    stroke_width: int = Field(default=1, ge=1, le=6)
    background: Literal["plate", "none"] = "plate"
    uppercase: bool = False
    max_lines: int = Field(default=4, ge=1, le=4)
    bottom_y: int = Field(default=980, ge=900, le=1040)


class StyleProfile(Contract):
    """Creative constraints only; platform, budget and policy rules remain in code."""

    style_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,79}$")
    version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=120)
    visual_style: str = Field(min_length=1, max_length=3000)
    original_characters: list[StyleText] = Field(min_length=1, max_length=10)
    character_reference_prompt: str = Field(min_length=1, max_length=5000)
    # Omit absent keys so existing style/brand hashes still identify their original image.
    character_reference_sha256: str | None = Field(
        default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda value: value is None)
    direction: list[StyleText] = Field(default_factory=list, max_length=30)
    quality_checks: list[StyleText] = Field(default_factory=list, max_length=20)
    source_reference_urls: list[HttpUrl] = Field(default_factory=list, max_length=20)
    evidence_notes: list[StyleText] = Field(default_factory=list, max_length=30)
    caption_style: CaptionStyle = Field(default_factory=CaptionStyle)


class CreativeBrief(Contract):
    title: str
    premise: str
    tone: Tone
    family: Family
    hook_variant: Literal["calibration", "A", "B"] = "calibration"
    hook: str
    punchline: str
    reference_ids: list[str] = Field(default_factory=list)
    hypothesis: str
    original_characters: list[str]
    style: str = "Surrealismo 3D, colores vivos, personajes originales consistentes"


class Scene(Contract):
    index: int = Field(ge=0)
    duration_seconds: int = Field(ge=3, le=15)
    visual_prompt: str
    audio_prompt: str
    caption: str = Field(default="", max_length=220)


class CaptionCue(Contract):
    """Literal caption timings relative to the edited shot, after speed changes."""

    text: str = Field(min_length=1, max_length=220)
    start_seconds: float = Field(ge=0, allow_inf_nan=False)
    end_seconds: float = Field(gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def positive_interval(self):
        if self.end_seconds <= self.start_seconds:
            raise ValueError("Caption end must follow its start")
        return self


class EditShot(Contract):
    """One unique source range; output order is the order of edit_shots."""

    source_scene_index: int = Field(ge=0, strict=True)
    source_start_seconds: float = Field(ge=0, allow_inf_nan=False)
    source_end_seconds: float = Field(gt=0, allow_inf_nan=False)
    playback_rate: float = Field(default=1.0, ge=1, le=1.35, allow_inf_nan=False)
    framing: Literal["full", "punch_in"] = "full"
    caption_cues: list[CaptionCue] = Field(default_factory=list, max_length=6)

    @property
    def output_duration_seconds(self) -> float:
        return (self.source_end_seconds - self.source_start_seconds) / self.playback_rate

    @model_validator(mode="after")
    def valid_shot(self):
        duration = self.output_duration_seconds
        if duration < 0.4 and not isclose(duration, 0.4, abs_tol=1e-9):
            raise ValueError("Each edited shot must last at least 0.4 output seconds")
        cues = sorted(self.caption_cues, key=lambda cue: cue.start_seconds)
        for index, cue in enumerate(cues):
            if cue.end_seconds > duration + 1e-9:
                raise ValueError("Caption timing exceeds edited shot duration")
            if index and cue.start_seconds < cues[index - 1].end_seconds - 1e-9:
                raise ValueError("Caption cues cannot overlap")
        return self


class Storyboard(Contract):
    brief: CreativeBrief
    character_prompt: str
    scenes: list[Scene] = Field(min_length=1, max_length=5)
    caption: str = Field(max_length=2200)
    edit_shots: list[EditShot] = Field(default_factory=list, max_length=24)

    @property
    def output_duration_seconds(self) -> float:
        return sum(shot.output_duration_seconds for shot in self.edit_shots) if self.edit_shots else sum(
            scene.duration_seconds for scene in self.scenes
        )

    @model_validator(mode="after")
    def valid_timeline(self):
        if not 10 - 1e-9 <= self.output_duration_seconds <= 20 + 1e-9:
            raise ValueError("Total duration must be between 10 and 20 seconds")
        if [s.index for s in self.scenes] != list(range(len(self.scenes))):
            raise ValueError("Scene indexes must be contiguous and start at zero")
        intervals: dict[int, list[tuple[float, float]]] = {}
        for shot in self.edit_shots:
            if shot.source_scene_index >= len(self.scenes):
                raise ValueError("Edited shot references an unknown scene")
            if shot.source_end_seconds > self.scenes[shot.source_scene_index].duration_seconds:
                raise ValueError("Edited shot exceeds its source scene duration")
            intervals.setdefault(shot.source_scene_index, []).append(
                (shot.source_start_seconds, shot.source_end_seconds)
            )
        for ranges in intervals.values():
            ordered = sorted(ranges)
            if any(current[0] < previous[1] - 1e-9 for previous, current in zip(ordered, ordered[1:])):
                raise ValueError("Edited source ranges cannot overlap or repeat")
        return self


class PolicyReport(Contract):
    allowed: bool
    unambiguous: bool
    original: bool
    reasons: list[str] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.allowed and self.unambiguous and self.original


class QualityReport(Contract):
    hook_clarity: int = Field(ge=1, le=5)
    punchline_clarity: int = Field(ge=1, le=5)
    visual_coherence: int = Field(ge=1, le=5)
    audiovisual_execution: int = Field(ge=1, le=5)
    policy: PolicyReport
    technical_passed: bool
    reasons: list[str] = Field(default_factory=list)
    repair_scene_indexes: list[int] = Field(default_factory=list)

    @property
    def passed(self) -> bool:
        return self.policy.passed and self.technical_passed and min(
            self.hook_clarity, self.punchline_clarity,
            self.visual_coherence, self.audiovisual_execution,
        ) >= 4


class Publication(Contract):
    original_id: str
    platform: Literal["instagram", "tiktok", "demo"]
    account_id: str
    external_id: str | None = None
    container_id: str | None = None
    status: Literal["pending", "submitted", "published", "unknown", "blocked", "failed"]
    published_at: datetime | None = None


class MetricSnapshot(Contract):
    original_id: str
    platform: str
    account_id: str
    publication_id: str
    published_at: datetime
    observed_at: datetime
    target_hours: int
    provider_as_of: datetime | None = None
    reach: int | None = Field(default=None, ge=0)
    shares: int | None = Field(default=None, ge=0)
    views: int | None = Field(default=None, ge=0)
    average_watch_seconds: float | None = Field(default=None, ge=0)
    duration_seconds: float | None = Field(default=None, gt=0)
    followers: int | None = Field(default=None, ge=0)
    missing_reasons: dict[str, str] = Field(default_factory=dict)
    metric_definition_version: str = "v1"
    simulated: bool = False
