"""Definitions of the Phase 1A qualification timelines (DESIGN.md section 10).

Everything here is pure: hand-authored manifests, resolved timelines and the observations to
expect in Resolve. ``tests.interop.build_timelines`` compiles and verifies them on disk.
"""

import hashlib
import math
from collections.abc import Iterator
from dataclasses import dataclass

from cutc.models import (
    AssetIdentity,
    AudioStream,
    AudioTransition,
    Cadence,
    Contract,
    Digest,
    DisplayGeometry,
    FrameInterval,
    FrameRate,
    Identifier,
    MarkerPlacement,
    MarkerType,
    MediaManifest,
    NonNegativeInt,
    PositiveInt,
    Provenance,
    Rational,
    ResolvedClip,
    ResolvedTimeline,
    SchemaVersion,
    SelectionRole,
    Timecode,
    TimelineMarker,
    VideoStream,
)
from tests.fixtures.phase1a_media import RATES, REFERENCE_CLIPS, MasterEntry

RELINK_PATH = "relink é test/landscape master é.mov"
"""A copy whose directory and filename contain spaces and Unicode (check A14)."""
HOOK = FrameInterval(start=1101, end=1401)
"""300 frames: 10 to 12.5 seconds at every rate. It repeats all of reference clip C."""
DISSOLVES = {"xf2": (1, 1), "xf3": (1, 2), "xf4": (2, 2)}
MARKERS = tuple(
    TimelineMarker(type=kind, record_frame=frame, duration=duration, instruction=instruction)
    for kind, frame, duration, instruction in (
        (MarkerType.REVIEW, 0, 0, "First frame"),
        (MarkerType.PUNCH_IN, 89, 0, "Last frame of clip A"),
        (MarkerType.REFRAME, 90, 0, "First frame of clip B"),
        (MarkerType.REVIEW, 120, 30, "Thirty-frame passage"),
        (MarkerType.AUDIO, 240, 0, "First frame of clip C"),
        (MarkerType.REVIEW, 359, 0, "Last frame"),
    )
)
# FFmpeg's MOV video timescales, which the media index does not record.
_VIDEO_TIMESCALES = dict(zip(RATES, (15_360, 12_288, 24_000), strict=True))


@dataclass(frozen=True)
class QualificationCase:
    """One timeline to import, and the DESIGN.md checks it provides evidence for."""

    master_id: str
    timeline: ResolvedTimeline
    marker_placement: MarkerPlacement
    checks: tuple[str, ...]
    media_path: str | None = None
    """Overrides the master's location, relative to the timeline directory."""


# --- Expected observations -------------------------------------------------------------------


class ExpectedClip(Contract):
    selection_id: Identifier
    source: FrameInterval
    record: FrameInterval


class ExpectedFrame(Contract):
    """The burned-in source frame number visible at a record frame."""

    record_frame: NonNegativeInt
    record_timecode: Timecode
    """Relative to a timeline that starts at 00:00:00:00."""
    source_frame: NonNegativeInt


class ExpectedMarker(Contract):
    name: str
    record_frame: NonNegativeInt
    record_timecode: Timecode
    duration: NonNegativeInt


class ExpectedTransition(Contract):
    cut_record_frame: PositiveInt
    in_offset: NonNegativeInt
    out_offset: NonNegativeInt


class ExpectedTimeline(Contract):
    id: Identifier
    path: str
    """Relative to the directory holding the index."""
    checks: tuple[str, ...]
    master_id: Identifier
    media_uri: str
    media_sha256: Digest
    frame_rate: FrameRate
    display_width: PositiveInt
    display_height: PositiveInt
    source_timecode: Timecode | None
    source_origin_frame: NonNegativeInt
    """The media coordinate of source frame zero."""
    record_frames: PositiveInt
    duration_seconds: Rational
    marker_placement: MarkerPlacement | None
    """Null when the timeline has no markers."""
    clips: tuple[ExpectedClip, ...]
    checkpoints: tuple[ExpectedFrame, ...]
    """The first and last frame of every clip."""
    sync_events: tuple[ExpectedFrame, ...]
    """Every record frame with a white flash and an impulse; there must be no others."""
    transitions: tuple[ExpectedTransition, ...]
    markers: tuple[ExpectedMarker, ...]


class TimelineIndex(Contract):
    schema_version: SchemaVersion
    opentimelineio_version: str
    timelines: tuple[ExpectedTimeline, ...]
    """Every listed file passed independent verification, including its media digest."""


# --- Contracts -------------------------------------------------------------------------------


def master_manifest(entry: MasterEntry, uri: str) -> MediaManifest:
    """The manifest ingest would record; the generator proved zero origins and constant rate."""
    return MediaManifest(
        schema_version=1,
        asset=AssetIdentity(digest=entry.sha256, uri=uri),
        video=VideoStream(
            stream_index=0,
            geometry=entry.geometry,
            frame_rate=entry.frame_rate,
            time_base=Rational(numerator=1, denominator=_VIDEO_TIMESCALES[entry.frame_rate]),
            start_pts=0,
            frame_count=entry.frame_count,
            cadence=Cadence.CFR,
            source_timecode=entry.source_timecode,
        ),
        audio_streams=(
            AudioStream(
                stream_index=1,
                sample_rate=entry.audio.sample_rate,
                channels=entry.audio.channels,
                time_base=Rational(numerator=1, denominator=entry.audio.sample_rate),
                start_pts=0,
            ),
        ),
    )


def resolved_timeline(
    timeline_id: str,
    manifest: MediaManifest,
    *,
    hook: FrameInterval | None = None,
    body: tuple[FrameInterval, ...] = tuple(REFERENCE_CLIPS.values()),
    transitions: tuple[AudioTransition, ...] = (),
    markers: tuple[TimelineMarker, ...] = (),
) -> ResolvedTimeline:
    """Lay the hook and body end to end from record frame zero."""
    clips = []
    position = 0
    for index, source in enumerate((*([hook] if hook else []), *body)):
        is_hook = hook is not None and index == 0
        clips.append(
            ResolvedClip(
                selection_id="hook" if is_hook else f"clip-{index + (hook is None)}",
                role=SelectionRole.HOOK if is_hook else SelectionRole.BODY,
                source=source,
                record=FrameInterval(start=position, end=position + source.duration),
            )
        )
        position += source.duration
    # Provenance needs a digest, but the canonical manifest bytes are not defined until
    # Phase 1B. This one is only stable enough to tie the qualification files together.
    digest = hashlib.sha256(manifest.model_dump_json().encode()).hexdigest()
    return ResolvedTimeline(
        schema_version=1,
        timeline_id=timeline_id,
        master_digest=manifest.asset.digest,
        frame_rate=manifest.video.frame_rate,
        clips=tuple(clips),
        audio_transitions=transitions,
        markers=markers,
        provenance=Provenance(manifest_digest=digest),
    )


def qualification_cases(manifests: dict[str, MediaManifest]) -> Iterator[QualificationCase]:
    """The Phase 1A matrix over manifests keyed by master ID.

    Each case varies one thing from the plain reference sequence at its rate.
    """
    stack = MarkerPlacement.STACK
    for rate in RATES:
        suffix = f"{rate.numerator}-{rate.denominator}"
        geometry_checks = ("A01", "A02", "A03", "A04", "A05", "A06", "A15")
        for variant in ("landscape", "landscape-tc", "portrait", "portrait-rotated"):
            master_id = f"{variant}_{suffix}"
            manifest = manifests[master_id]
            has_timecode = manifest.video.source_timecode is not None
            yield QualificationCase(
                master_id,
                resolved_timeline(f"reference_{master_id}", manifest),
                stack,
                geometry_checks + (("A07",) if has_timecode else ()),
            )
        master_id = f"landscape_{suffix}"
        manifest = manifests[master_id]
        for name, (in_offset, out_offset) in DISSOLVES.items():
            joins = tuple(
                AudioTransition(join_index=join, in_offset=in_offset, out_offset=out_offset)
                for join in range(len(REFERENCE_CLIPS) - 1)
            )
            timeline = resolved_timeline(f"{name}_{master_id}", manifest, transitions=joins)
            yield QualificationCase(master_id, timeline, stack, ("A03", "A06", "A11"))
        for placement in MarkerPlacement:
            name = f"markers-{placement.lower()}_{master_id}"
            timeline = resolved_timeline(name, manifest, markers=MARKERS)
            yield QualificationCase(master_id, timeline, placement, ("A08", "A09", "A10"))
        timeline = resolved_timeline(f"cold-open_{master_id}", manifest, hook=HOOK)
        yield QualificationCase(master_id, timeline, stack, ("A02", "A06", "A12"))
    # Path handling does not depend on the rate.
    master_id = "landscape_30-1"
    timeline = resolved_timeline(f"relink_{master_id}", manifests[master_id])
    yield QualificationCase(master_id, timeline, stack, ("A01", "A02", "A14"), RELINK_PATH)


# --- Expectations ----------------------------------------------------------------------------


def _nominal_rate(rate: FrameRate) -> int:
    return math.ceil(rate.as_fraction())


def frame_timecode(frame: int, rate: FrameRate) -> str:
    """Non-drop timecode for a frame count."""
    seconds, frames = divmod(frame, _nominal_rate(rate))
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}:{frames:02}"


def _source_origin(timecode: str | None, rate: FrameRate) -> int:
    if timecode is None:
        return 0
    hours, minutes, seconds, frames = map(int, timecode.split(":"))
    return (hours * 3600 + minutes * 60 + seconds) * _nominal_rate(rate) + frames


def expected_timeline(
    case: QualificationCase, entry: MasterEntry, manifest: MediaManifest, path: str
) -> ExpectedTimeline:
    timeline, rate = case.timeline, case.timeline.frame_rate
    geometry: DisplayGeometry = entry.geometry

    def visible(record_frame: int, source_frame: int) -> ExpectedFrame:
        return ExpectedFrame(
            record_frame=record_frame,
            record_timecode=frame_timecode(record_frame, rate),
            source_frame=source_frame,
        )

    return ExpectedTimeline(
        id=timeline.timeline_id,
        path=path,
        checks=case.checks,
        master_id=entry.id,
        media_uri=manifest.asset.uri,
        media_sha256=entry.sha256,
        frame_rate=rate,
        display_width=geometry.display_width,
        display_height=geometry.display_height,
        source_timecode=entry.source_timecode,
        source_origin_frame=_source_origin(entry.source_timecode, rate),
        record_frames=timeline.frame_count,
        duration_seconds=Rational.from_ratio(
            timeline.frame_count * rate.denominator, rate.numerator
        ),
        marker_placement=case.marker_placement if timeline.markers else None,
        clips=tuple(
            ExpectedClip(selection_id=clip.selection_id, source=clip.source, record=clip.record)
            for clip in timeline.clips
        ),
        checkpoints=tuple(
            visible(*pair)
            for clip in timeline.clips
            for pair in (
                (clip.record.start, clip.source.start),
                (clip.record.end - 1, clip.source.end - 1),
            )
        ),
        sync_events=tuple(
            visible(clip.record.start + event.frame - clip.source.start, event.frame)
            for clip in timeline.clips
            for event in entry.sync_events
            if event.frame in clip.source
        ),
        transitions=tuple(
            ExpectedTransition(
                cut_record_frame=timeline.clips[transition.join_index].record.end,
                in_offset=transition.in_offset,
                out_offset=transition.out_offset,
            )
            for transition in timeline.audio_transitions
        ),
        markers=tuple(
            ExpectedMarker(
                name=f"{marker.type}: {marker.instruction}",
                record_frame=marker.record_frame,
                record_timecode=frame_timecode(marker.record_frame, rate),
                duration=marker.duration,
            )
            for marker in timeline.markers
        ),
    )
