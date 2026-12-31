"""Shared rational timing types and the strict IR contracts.

Integer frames are authoritative: source frames for cut decisions, record frames for
assembled positions. Seconds exist only as exact rationals and milliseconds only for
inspection and indexing.
"""

from enum import StrEnum
from fractions import Fraction
from itertools import pairwise
from math import gcd
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

HOOK_SECONDS = (10, 20)


def _require_int(value: object) -> object:
    """Close a strict-mode gap: ``Literal`` matches by equality, so 1.0 and True pass as 1."""
    if type(value) is not int:
        raise ValueError("value must be an integer")
    return value


PositiveInt = Annotated[int, Field(gt=0)]
NonNegativeInt = Annotated[int, Field(ge=0)]
Fractional = Annotated[float, Field(ge=0, le=1)]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
"""Lowercase hexadecimal SHA-256."""
Identifier = Annotated[str, StringConstraints(pattern=r"^\S+$")]
Uri = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9+.\-]*:\S")]
Timecode = Annotated[str, StringConstraints(pattern=r"^[0-9]{2}(:[0-9]{2}){2}[:;.][0-9]{2,3}$")]
DisplayRotation = Annotated[Literal[0, 90, 180, 270], BeforeValidator(_require_int)]
"""Clockwise degrees that turn the encoded picture upright."""
SchemaVersion = Annotated[Literal[1], BeforeValidator(_require_int)]


class Contract(BaseModel):
    """Immutable record that forbids unknown fields and implicit coercion."""

    model_config = ConfigDict(frozen=True, extra="forbid", strict=True, allow_inf_nan=False)


# --- Timing ----------------------------------------------------------------------------------


class Rational(Contract):
    """A positive rational held as its unique reduced pair."""

    numerator: PositiveInt
    denominator: PositiveInt

    @model_validator(mode="after")
    def _check_reduced(self) -> Self:
        if gcd(self.numerator, self.denominator) != 1:
            raise ValueError("ratio must be reduced; use from_ratio()")
        return self

    @classmethod
    def from_ratio(cls, numerator: int, denominator: int) -> Self:
        """Reduce an integer pair, leaving invalid input for validation to reject."""
        if type(numerator) is int and type(denominator) is int and denominator > 0:
            divisor = gcd(numerator, denominator)
            numerator, denominator = numerator // divisor, denominator // divisor
        return cls(numerator=numerator, denominator=denominator)

    def as_fraction(self) -> Fraction:
        return Fraction(self.numerator, self.denominator)


class FrameRate(Rational):
    """Exact frames per second."""


class FrameInterval(Contract):
    """A non-empty half-open frame range ``[start, end)``."""

    start: NonNegativeInt
    end: PositiveInt

    @model_validator(mode="after")
    def _check_order(self) -> Self:
        if self.end <= self.start:
            raise ValueError("interval end must be greater than its start")
        return self

    @property
    def duration(self) -> int:
        return self.end - self.start

    def __contains__(self, frame: int) -> bool:
        return self.start <= frame < self.end

    def overlaps(self, other: "FrameInterval") -> bool:
        return self.start < other.end and other.start < self.end

    def intersection(self, other: "FrameInterval") -> "FrameInterval | None":
        if not self.overlaps(other):
            return None
        return FrameInterval(start=max(self.start, other.start), end=min(self.end, other.end))

    def shift(self, offset: int) -> "FrameInterval":
        return FrameInterval(start=self.start + offset, end=self.end + offset)


def t_ms(frame: int, rate: FrameRate) -> int:
    """Map a nonnegative frame boundary to the nearest millisecond, exact halves up.

    For inspection and indexing only: never sum results or derive frames from them.
    """
    if type(frame) is not int:
        raise TypeError("frame must be an integer")
    if frame < 0:
        raise ValueError("frame must be nonnegative")
    return _round_half_up(1000 * frame * rate.denominator, rate.numerator)


def _round_half_up(numerator: int, denominator: int) -> int:
    return (2 * numerator + denominator) // (2 * denominator)


# --- MediaManifest: immutable evidence -------------------------------------------------------


class Orientation(StrEnum):
    LANDSCAPE = "LANDSCAPE"
    PORTRAIT = "PORTRAIT"
    SQUARE = "SQUARE"


class DisplayGeometry(Contract):
    """Encoded raster and the upright picture it displays as.

    Non-square pixels scale the encoded width before rotation, rounded half up to at least
    one pixel. The display aspect ratio stays exact.
    """

    encoded_width: PositiveInt
    encoded_height: PositiveInt
    sample_aspect_ratio: Rational
    display_rotation: DisplayRotation
    display_width: PositiveInt
    display_height: PositiveInt
    display_aspect_ratio: Rational

    @model_validator(mode="after")
    def _check_derived(self) -> Self:
        recorded = (self.display_width, self.display_height, self.display_aspect_ratio)
        derived = _derive_display(
            self.encoded_width,
            self.encoded_height,
            self.sample_aspect_ratio,
            self.display_rotation,
        )
        if recorded != derived:
            raise ValueError("display geometry disagrees with its encoded geometry and rotation")
        return self

    @classmethod
    def from_encoded(
        cls,
        encoded_width: int,
        encoded_height: int,
        sample_aspect_ratio: Rational,
        display_rotation: DisplayRotation,
    ) -> Self:
        width, height, aspect = _derive_display(
            encoded_width, encoded_height, sample_aspect_ratio, display_rotation
        )
        return cls(
            encoded_width=encoded_width,
            encoded_height=encoded_height,
            sample_aspect_ratio=sample_aspect_ratio,
            display_rotation=display_rotation,
            display_width=width,
            display_height=height,
            display_aspect_ratio=aspect,
        )

    @property
    def orientation(self) -> Orientation:
        if self.display_width == self.display_height:
            return Orientation.SQUARE
        if self.display_width > self.display_height:
            return Orientation.LANDSCAPE
        return Orientation.PORTRAIT


def _derive_display(
    encoded_width: int, encoded_height: int, sar: Rational, rotation: DisplayRotation
) -> tuple[int, int, Rational]:
    scaled = encoded_width * sar.numerator
    width = max(1, _round_half_up(scaled, sar.denominator))
    aspect = Rational.from_ratio(scaled, encoded_height * sar.denominator)
    if rotation in (90, 270):
        inverse = Rational(numerator=aspect.denominator, denominator=aspect.numerator)
        return encoded_height, width, inverse
    return width, encoded_height, aspect


class Cadence(StrEnum):
    """Only ``CFR`` and ``CFR_JITTER`` may compile without a conform."""

    CFR = "CFR"
    CFR_JITTER = "CFR_JITTER"
    VFR = "VFR"
    AMBIGUOUS = "AMBIGUOUS"


class ChannelLayout(StrEnum):
    CORRELATED = "CORRELATED"
    INDEPENDENT_SPEECH = "INDEPENDENT_SPEECH"
    NEAR_SILENT_CHANNEL = "NEAR_SILENT_CHANNEL"
    NEGATIVE_CORRELATION = "NEGATIVE_CORRELATION"
    AMBIGUOUS = "AMBIGUOUS"


class ChannelDiagnostics(Contract):
    """Stereo evidence aggregated over sampled speech-active windows."""

    layout: ChannelLayout
    windows_sampled: PositiveInt
    correlation: Annotated[float, Field(ge=-1, le=1)] | None
    """Null when undefined, as for a digitally silent channel."""
    left_rms: Annotated[float, Field(ge=0)]
    right_rms: Annotated[float, Field(ge=0)]
    left_active_fraction: Fractional
    right_active_fraction: Fractional


class AssetIdentity(Contract):
    """Content digest plus the location it is currently bound to."""

    digest: Digest
    uri: Uri


class VideoStream(Contract):
    stream_index: NonNegativeInt
    geometry: DisplayGeometry
    frame_rate: FrameRate
    time_base: Rational
    start_pts: int
    """Presentation origin in ``time_base`` ticks."""
    frame_count: PositiveInt
    cadence: Cadence
    source_timecode: Timecode | None = None


class AudioStream(Contract):
    stream_index: NonNegativeInt
    sample_rate: PositiveInt
    channels: PositiveInt
    time_base: Rational
    start_pts: int
    """Audio origin in ``time_base`` ticks."""
    diagnostics: ChannelDiagnostics | None = None

    @model_validator(mode="after")
    def _check_diagnostics(self) -> Self:
        if self.diagnostics is not None and self.channels != 2:
            raise ValueError("channel diagnostics describe stereo streams only")
        return self


class MappedAsset(Contract):
    """Timing of an asset related to the master by a conform or proxy encode."""

    digest: Digest
    frame_rate: FrameRate
    time_base: Rational
    start_pts: int
    frame_count: PositiveInt


class MediaManifest(Contract):
    """Physical and temporal evidence about one active master."""

    schema_version: SchemaVersion
    asset: AssetIdentity
    video: VideoStream
    audio_streams: tuple[AudioStream, ...]
    """Empty for a silent recording; the verifier enforces V0's embedded-audio requirement."""
    conform_source: MappedAsset | None = None
    """The original recording, when ``asset`` is a CFR conform of it."""
    proxy: MappedAsset | None = None

    @model_validator(mode="after")
    def _check_streams(self) -> Self:
        indexes = [self.video.stream_index, *(s.stream_index for s in self.audio_streams)]
        if len(set(indexes)) != len(indexes):
            raise ValueError("stream indexes must be unique")
        return self

    @model_validator(mode="after")
    def _check_mapped_assets(self) -> Self:
        for mapped in (self.conform_source, self.proxy):
            if mapped is not None and mapped.digest == self.asset.digest:
                raise ValueError("a mapped asset must be distinct from the master")
        if self.proxy is not None and (self.proxy.frame_rate, self.proxy.frame_count) != (
            self.video.frame_rate,
            self.video.frame_count,
        ):
            raise ValueError("proxy frame rate and count must match the master")
        return self


# --- ResolvedTimeline: executable decisions --------------------------------------------------


class SelectionRole(StrEnum):
    HOOK = "HOOK"
    BODY = "BODY"


class MarkerType(StrEnum):
    REVIEW = "REVIEW"
    PUNCH_IN = "PUNCH_IN"
    REFRAME = "REFRAME"
    AUDIO = "AUDIO"


class MarkerPlacement(StrEnum):
    """The object that owns timeline markers; Resolve qualification selects one."""

    STACK = "STACK"
    TRACK = "TRACK"
    """The V1 track."""


class ResolvedClip(Contract):
    """A selection's master source frames and their place in the record."""

    selection_id: Identifier
    role: SelectionRole
    source: FrameInterval
    record: FrameInterval

    @model_validator(mode="after")
    def _check_duration(self) -> Self:
        if self.source.duration != self.record.duration:
            raise ValueError("source and record duration must match")
        return self


class AudioTransition(Contract):
    """An approved audio dissolve across the join after clip ``join_index``.

    The incoming clip supplies ``in_offset`` pre-cut frames and the outgoing clip
    supplies ``out_offset`` post-cut frames. A hard cut is the absence of a transition.
    """

    join_index: NonNegativeInt
    in_offset: NonNegativeInt
    out_offset: NonNegativeInt

    @model_validator(mode="after")
    def _check_length(self) -> Self:
        if self.in_offset + self.out_offset == 0:
            raise ValueError("omit the transition to express a hard cut")
        return self


class TimelineMarker(Contract):
    """A timeline-level cue; zero duration marks a single point."""

    type: MarkerType
    record_frame: NonNegativeInt
    duration: NonNegativeInt
    instruction: Annotated[str, StringConstraints(pattern=r"\S")]


class Provenance(Contract):
    """Artifacts this timeline was resolved from.

    Hand-authored timelines have no plan or critique. Verification results live in the
    separate verify sidecar.
    """

    manifest_digest: Digest
    plan_digest: Digest | None = None
    critique_digest: Digest | None = None


class ResolvedTimeline(Contract):
    """Executable frame geometry for one deliverable.

    Checks needing the manifest, such as available media bounds, belong to the verifier.
    """

    schema_version: SchemaVersion
    timeline_id: Identifier
    master_digest: Digest
    frame_rate: FrameRate
    clips: Annotated[tuple[ResolvedClip, ...], Field(min_length=1)]
    audio_transitions: tuple[AudioTransition, ...] = ()
    markers: tuple[TimelineMarker, ...] = ()
    provenance: Provenance

    @property
    def frame_count(self) -> int:
        return sum(clip.source.duration for clip in self.clips)

    @model_validator(mode="after")
    def _check_record(self) -> Self:
        position = 0
        for clip in self.clips:
            if clip.record.start != position:
                raise ValueError("record intervals must be contiguous from frame zero")
            position = clip.record.end
        return self

    @model_validator(mode="after")
    def _check_selection_order(self) -> Self:
        body = self.clips
        if body[0].role is SelectionRole.HOOK:
            hook, body = body[0], body[1:]
            scaled = hook.source.duration * self.frame_rate.denominator
            low, high = (seconds * self.frame_rate.numerator for seconds in HOOK_SECONDS)
            if not low <= scaled <= high:
                raise ValueError("hook must run 10-20 seconds")
        if not body or any(clip.role is SelectionRole.HOOK for clip in body):
            raise ValueError("only one leading hook may precede a non-empty body")
        if any(after.source.start < before.source.end for before, after in pairwise(body)):
            raise ValueError("body source intervals must be chronological and non-overlapping")
        return self

    @model_validator(mode="after")
    def _check_transitions(self) -> Self:
        joins = [transition.join_index for transition in self.audio_transitions]
        if any(after <= before for before, after in pairwise(joins)):
            raise ValueError("transitions must be ordered with at most one per join")
        if joins and joins[-1] >= len(self.clips) - 1:
            raise ValueError("transition names a join that does not exist")
        used = [0] * len(self.clips)
        for transition in self.audio_transitions:
            incoming = self.clips[transition.join_index + 1]
            if transition.in_offset > incoming.source.start:
                raise ValueError("incoming pre-roll starts before the source")
            used[transition.join_index] += transition.in_offset
            used[transition.join_index + 1] += transition.out_offset
        if any(
            frames > clip.record.duration for frames, clip in zip(used, self.clips, strict=True)
        ):
            raise ValueError("transitions must fit their clips without overlapping")
        return self

    @model_validator(mode="after")
    def _check_markers(self) -> Self:
        total = self.frame_count
        for marker in self.markers:
            if marker.record_frame >= total or marker.record_frame + marker.duration > total:
                raise ValueError("marker lies outside the record")
        return self
