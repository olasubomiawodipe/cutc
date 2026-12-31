"""Compile a resolved timeline into standard OpenTimelineIO.

All geometry is computed here in integer frames. ``_time`` and ``_range`` are the only places
that build OTIO's floating-point times, and nothing does arithmetic on their results.

Checks needing speech or editorial evidence, and any check of the serialized file, belong to
the independent verifier.
"""

import os
import tempfile
import warnings
from enum import StrEnum
from math import ceil
from pathlib import Path

import opentimelineio as otio

from cutc.models import (
    AudioTransition,
    Cadence,
    FrameInterval,
    FrameRate,
    MarkerType,
    MediaManifest,
    ResolvedClip,
    ResolvedTimeline,
    TimelineMarker,
    VideoStream,
)

METADATA_KEY = "cutc"

_MARKER_COLORS = {
    MarkerType.REVIEW: "RED",
    MarkerType.PUNCH_IN: "BLUE",
    MarkerType.REFRAME: "GREEN",
    MarkerType.AUDIO: "YELLOW",
}


class CompileError(ValueError):
    """The timeline cannot be compiled safely against this manifest."""


class CadenceJitterWarning(UserWarning):
    """The master's timestamps deviate from its frame lattice within tolerance."""


class MarkerPlacement(StrEnum):
    """The object that owns timeline markers; Phase 1A qualifies one of these."""

    STACK = "STACK"
    TRACK = "TRACK"
    """The V1 track."""


def compile_timeline(
    timeline: ResolvedTimeline,
    manifest: MediaManifest,
    *,
    marker_placement: MarkerPlacement,
) -> otio.schema.Timeline:
    """Build paired V1/A1 tracks bound to the manifest's master.

    Raises ``CompileError`` if the pair is unsafe to compile and warns with
    ``CadenceJitterWarning`` when the master is ``CFR_JITTER``.
    """
    _check_inputs(timeline, manifest)
    rate = timeline.frame_rate
    origin = _source_origin(manifest.video)

    video = otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)
    audio = otio.schema.Track(name="A1", kind=otio.schema.TrackKind.Audio)
    transitions = {transition.join_index: transition for transition in timeline.audio_transitions}
    for index, clip in enumerate(timeline.clips):
        video.append(_clip(clip, manifest, origin))
        audio.append(_clip(clip, manifest, origin))
        if index in transitions:
            audio.append(_transition(transitions[index], rate))

    result = otio.schema.Timeline(
        name=timeline.timeline_id,
        global_start_time=_time(0, rate),
        metadata={
            METADATA_KEY: {
                "timeline_id": timeline.timeline_id,
                "master_digest": timeline.master_digest,
                "frame_rate": rate.model_dump(mode="json"),
                "provenance": timeline.provenance.model_dump(mode="json"),
            }
        },
    )
    result.tracks.extend([video, audio])
    owner = result.tracks if marker_placement is MarkerPlacement.STACK else video
    owner.markers.extend([_marker(marker, rate) for marker in timeline.markers])
    return result


def serialize_timeline(timeline: otio.schema.Timeline) -> str:
    """Render native OTIO JSON.

    Serializing directly, not through ``otio.adapters``, keeps environment variables and
    plugin hooks from changing the output.
    """
    text: str = otio.core.serialize_json_to_string(timeline, indent=4)
    return text


def write_timeline(timeline: otio.schema.Timeline, path: Path) -> None:
    """Atomically replace ``path``, which must be an ``.otio`` file."""
    if path.suffix != ".otio":
        raise ValueError(f"output must be an .otio file: {path.name}")
    data = serialize_timeline(timeline).encode("utf-8")
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=path.parent) as staging:
        staged = Path(staging) / path.name
        staged.write_bytes(data)
        os.replace(staged, path)


# --- Preconditions ---------------------------------------------------------------------------


def _check_inputs(timeline: ResolvedTimeline, manifest: MediaManifest) -> None:
    video = manifest.video
    if timeline.master_digest != manifest.asset.digest:
        raise CompileError("timeline and manifest describe different masters")
    if timeline.frame_rate != video.frame_rate:
        raise CompileError(
            f"timeline rate {_ratio(timeline.frame_rate)} differs from "
            f"master rate {_ratio(video.frame_rate)}"
        )
    if video.cadence not in (Cadence.CFR, Cadence.CFR_JITTER):
        raise CompileError(f"{video.cadence} cadence requires a CFR conform before compilation")
    if not manifest.audio_streams:
        raise CompileError("master has no embedded audio")

    for clip in timeline.clips:
        if clip.source.end > video.frame_count:
            raise CompileError(
                f"clip {clip.selection_id} ends at source frame {clip.source.end}, "
                f"beyond the master's {video.frame_count} frames"
            )
    # The timeline contract already guarantees that incoming pre-roll exists.
    for transition in timeline.audio_transitions:
        outgoing = timeline.clips[transition.join_index]
        if outgoing.source.end + transition.out_offset > video.frame_count:
            raise CompileError(
                f"transition at join {transition.join_index} needs {transition.out_offset} "
                f"frames after clip {outgoing.selection_id}, beyond the end of the master"
            )

    if video.cadence is Cadence.CFR_JITTER:
        warnings.warn(
            "master has bounded timestamp jitter; compiling at its probed rate",
            CadenceJitterWarning,
            stacklevel=3,
        )


def _ratio(rate: FrameRate) -> str:
    return f"{rate.numerator}/{rate.denominator}"


def _source_origin(video: VideoStream) -> int:
    """The media coordinate of source frame zero: its timecode as a non-drop frame count."""
    timecode = video.source_timecode
    if timecode is None:
        return 0
    if not timecode.replace(":", "").isdigit():
        raise CompileError(f"drop-frame source timecode {timecode} is not supported")
    hours, minutes, seconds, frames = (int(field) for field in timecode.split(":"))
    nominal = ceil(video.frame_rate.as_fraction())
    if hours >= 24 or minutes >= 60 or seconds >= 60 or frames >= nominal:
        raise CompileError(
            f"source timecode {timecode} is invalid at {_ratio(video.frame_rate)} fps"
        )
    return ((hours * 60 + minutes) * 60 + seconds) * nominal + frames


# --- OTIO construction -----------------------------------------------------------------------


def _time(frames: int, rate: FrameRate) -> otio.opentime.RationalTime:
    return otio.opentime.RationalTime(frames, rate.numerator / rate.denominator)


def _range(start: int, duration: int, rate: FrameRate) -> otio.opentime.TimeRange:
    return otio.opentime.TimeRange(_time(start, rate), _time(duration, rate))


def _clip(clip: ResolvedClip, manifest: MediaManifest, origin: int) -> otio.schema.Clip:
    video = manifest.video
    available = FrameInterval(start=0, end=video.frame_count).shift(origin)
    source = clip.source.shift(origin)
    return otio.schema.Clip(
        name=clip.selection_id,
        media_reference=otio.schema.ExternalReference(
            target_url=manifest.asset.uri,
            available_range=_range(available.start, available.duration, video.frame_rate),
            metadata={
                METADATA_KEY: {
                    "asset_digest": manifest.asset.digest,
                    "source_timecode": video.source_timecode,
                }
            },
        ),
        source_range=_range(source.start, source.duration, video.frame_rate),
        # Source and record frames here are zero-based, unlike the media coordinates above.
        metadata={METADATA_KEY: clip.model_dump(mode="json")},
    )


def _transition(transition: AudioTransition, rate: FrameRate) -> otio.schema.Transition:
    return otio.schema.Transition(
        transition_type=otio.schema.TransitionTypes.SMPTE_Dissolve,
        in_offset=_time(transition.in_offset, rate),
        out_offset=_time(transition.out_offset, rate),
        metadata={METADATA_KEY: transition.model_dump(mode="json")},
    )


def _marker(marker: TimelineMarker, rate: FrameRate) -> otio.schema.Marker:
    return otio.schema.Marker(
        # Importers may drop notes and colors, so the name alone must carry the cue.
        name=f"{marker.type}: {marker.instruction}",
        marked_range=_range(marker.record_frame, marker.duration, rate),
        color=_MARKER_COLORS[marker.type],
        metadata={METADATA_KEY: marker.model_dump(mode="json")},
    )
