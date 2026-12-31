"""Independently verify a serialized timeline against its approved contracts.

The file is read from disk as plain JSON and every coordinate is recomputed here from the
``ResolvedTimeline`` and ``MediaManifest``. Nothing is imported from ``cutc.compiler``, so a
defect there cannot hide itself. OpenTimelineIO is used only to confirm that the file loads.

Checks needing speech or editorial evidence are not implemented here.
"""

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

import opentimelineio as otio
from pydantic import ValidationError

from cutc.models import (
    AudioTransition,
    Cadence,
    Contract,
    FrameRate,
    MarkerPlacement,
    MediaManifest,
    ResolvedTimeline,
    SchemaVersion,
    TimelineMarker,
)

SUPPORTED_RATES = ((30, 1), (24, 1), (24000, 1001))
_METADATA_KEY = "cutc"
_MAX_EXACT_FRAME = 2**53
"""Beyond this, OTIO's floating-point values cannot represent every frame."""

# Every field that may carry a value. Others must be null, so that data this module does not
# understand can never pass silently.
_ITEM = {"name", "metadata", "source_range", "effects", "markers", "enabled"}
_FIELDS = {
    "Timeline.1": {"name", "metadata", "global_start_time", "tracks"},
    "Stack.1": _ITEM | {"children"},
    "Track.1": _ITEM | {"children", "kind"},
    "Clip.2": _ITEM | {"media_references", "active_media_reference_key"},
    "ExternalReference.1": {"name", "metadata", "available_range", "target_url"},
    "Transition.1": {"name", "metadata", "transition_type", "in_offset", "out_offset"},
    "Marker.2": {"name", "metadata", "marked_range", "color", "comment"},
    "TimeRange.1": {"start_time", "duration"},
    "RationalTime.1": {"value", "rate"},
}


class FindingCode(StrEnum):
    """Stable identifiers for each kind of hard failure."""

    # Inputs
    INVALID_CONTRACT = "INVALID_CONTRACT"
    MASTER_MISMATCH = "MASTER_MISMATCH"
    UNSUPPORTED_RATE = "UNSUPPORTED_RATE"
    UNSUPPORTED_CADENCE = "UNSUPPORTED_CADENCE"
    UNSUPPORTED_TIMECODE = "UNSUPPORTED_TIMECODE"
    MISSING_AUDIO = "MISSING_AUDIO"
    # Document
    UNREADABLE_OTIO = "UNREADABLE_OTIO"
    MALFORMED_OTIO = "MALFORMED_OTIO"
    UNSUPPORTED_FIELD = "UNSUPPORTED_FIELD"
    UNSUPPORTED_EFFECT = "UNSUPPORTED_EFFECT"
    FOREIGN_METADATA = "FOREIGN_METADATA"
    DISABLED_ITEM = "DISABLED_ITEM"
    UNEXPECTED_TRIM = "UNEXPECTED_TRIM"
    # Identity and timing
    RATE_MISMATCH = "RATE_MISMATCH"
    NON_INTEGER_FRAME = "NON_INTEGER_FRAME"
    TIMELINE_ID_MISMATCH = "TIMELINE_ID_MISMATCH"
    GLOBAL_START_MISMATCH = "GLOBAL_START_MISMATCH"
    PROVENANCE_MISMATCH = "PROVENANCE_MISMATCH"
    # Tracks and clips
    TRACK_LAYOUT_MISMATCH = "TRACK_LAYOUT_MISMATCH"
    RECORD_GAP = "RECORD_GAP"
    UNEXPECTED_ITEM = "UNEXPECTED_ITEM"
    CLIP_COUNT_MISMATCH = "CLIP_COUNT_MISMATCH"
    CLIP_ID_MISMATCH = "CLIP_ID_MISMATCH"
    SOURCE_RANGE_MISMATCH = "SOURCE_RANGE_MISMATCH"
    SOURCE_OUT_OF_BOUNDS = "SOURCE_OUT_OF_BOUNDS"
    AVAILABLE_RANGE_MISMATCH = "AVAILABLE_RANGE_MISMATCH"
    RECORD_RANGE_MISMATCH = "RECORD_RANGE_MISMATCH"
    DURATION_MISMATCH = "DURATION_MISMATCH"
    AV_MISMATCH = "AV_MISMATCH"
    # Media
    MEDIA_URL_MISMATCH = "MEDIA_URL_MISMATCH"
    MEDIA_NOT_READABLE = "MEDIA_NOT_READABLE"
    MEDIA_DIGEST_MISMATCH = "MEDIA_DIGEST_MISMATCH"
    # Transitions
    VIDEO_TRANSITION = "VIDEO_TRANSITION"
    UNEXPECTED_TRANSITION = "UNEXPECTED_TRANSITION"
    MISSING_TRANSITION = "MISSING_TRANSITION"
    TRANSITION_TYPE_MISMATCH = "TRANSITION_TYPE_MISMATCH"
    TRANSITION_OFFSET_MISMATCH = "TRANSITION_OFFSET_MISMATCH"
    TRANSITION_HANDLE_OUT_OF_BOUNDS = "TRANSITION_HANDLE_OUT_OF_BOUNDS"
    # Markers
    CLIP_MARKER = "CLIP_MARKER"
    MARKER_PLACEMENT_MISMATCH = "MARKER_PLACEMENT_MISMATCH"
    MARKER_COUNT_MISMATCH = "MARKER_COUNT_MISMATCH"
    MARKER_NAME_MISMATCH = "MARKER_NAME_MISMATCH"
    MARKER_RANGE_MISMATCH = "MARKER_RANGE_MISMATCH"


class Finding(Contract):
    """One hard failure."""

    code: FindingCode
    message: str
    location: str
    """A path in the serialized document, or the name of the offending input."""


class VerificationReport(Contract):
    """The result for one deliverable; any finding blocks its delivery."""

    schema_version: SchemaVersion = 1
    timeline_id: str
    marker_placement: MarkerPlacement
    media_checked: bool
    """Whether the referenced master had to open as a local file."""
    media_digest_checked: bool
    """Whether the master's bytes were hashed, rather than only its recorded digest compared."""
    findings: tuple[Finding, ...]

    @property
    def passed(self) -> bool:
        return not self.findings


def verify_timeline(
    path: Path,
    timeline: ResolvedTimeline,
    manifest: MediaManifest,
    *,
    marker_placement: MarkerPlacement,
    check_media: bool = True,
    verify_media_digest: bool = False,
) -> VerificationReport:
    """Reopen ``path`` and report every difference from the approved timeline and manifest.

    Defects, including an unreadable file, become findings rather than exceptions. Only
    contradictory options raise.
    """
    if verify_media_digest and not check_media:
        raise ValueError("verify_media_digest requires check_media")
    findings = _Findings()
    if _check_contracts(timeline, manifest, findings):
        origin = _check_inputs(timeline, manifest, findings)
        document = _load(path, findings)
        if document is not None:
            read = _Reader(timeline.frame_rate, findings).timeline(document)
            if read is not None:
                _Comparison(timeline, manifest, marker_placement, origin, findings).run(read)
                if check_media:
                    _check_media(read, manifest, verify_media_digest, findings)
    return VerificationReport(
        timeline_id=timeline.timeline_id,
        marker_placement=marker_placement,
        media_checked=check_media,
        media_digest_checked=verify_media_digest,
        findings=tuple(findings.items),
    )


@dataclass
class _Findings:
    items: list[Finding] = field(default_factory=list)

    def add(self, code: FindingCode, location: str, message: str) -> None:
        # Quoted file content may hold lone surrogates, which a report cannot serialize.
        message, location = (
            text.encode("utf-8", "backslashreplace").decode("utf-8") for text in (message, location)
        )
        self.items.append(Finding(code=code, message=message, location=location))


# --- Inputs ----------------------------------------------------------------------------------


def _check_contracts(
    timeline: ResolvedTimeline, manifest: MediaManifest, findings: _Findings
) -> bool:
    """Re-run contract validation, which ``model_copy`` and ``model_construct`` bypass.

    The contracts own body chronology, the single-hook exemption and contiguous records.
    """
    valid = True
    for name, contract in (("timeline", timeline), ("manifest", manifest)):
        try:
            type(contract).model_validate(contract.model_dump(warnings=False))
        except ValidationError as error:
            valid = False
            for detail in error.errors(include_url=False, include_input=False):
                location = ".".join([name, *(str(part) for part in detail["loc"])])
                findings.add(FindingCode.INVALID_CONTRACT, location, detail["msg"])
    return valid


def _check_inputs(
    timeline: ResolvedTimeline, manifest: MediaManifest, findings: _Findings
) -> int | None:
    """Check V0 policy on the inputs and return the media coordinate of source frame zero."""
    video = manifest.video
    rate = (timeline.frame_rate.numerator, timeline.frame_rate.denominator)
    if timeline.master_digest != manifest.asset.digest:
        findings.add(
            FindingCode.MASTER_MISMATCH,
            "timeline.master_digest",
            "timeline and manifest describe different masters",
        )
    if rate not in SUPPORTED_RATES:
        findings.add(
            FindingCode.UNSUPPORTED_RATE,
            "timeline.frame_rate",
            f"{rate[0]}/{rate[1]} is not a qualified frame rate",
        )
    if timeline.frame_rate != video.frame_rate:
        findings.add(
            FindingCode.RATE_MISMATCH,
            "manifest.video.frame_rate",
            f"timeline runs at {rate[0]}/{rate[1]}, master at "
            f"{video.frame_rate.numerator}/{video.frame_rate.denominator}",
        )
    if video.cadence not in (Cadence.CFR, Cadence.CFR_JITTER):
        findings.add(
            FindingCode.UNSUPPORTED_CADENCE,
            "manifest.video.cadence",
            f"{video.cadence} cadence requires a CFR conform",
        )
    if not manifest.audio_streams:
        findings.add(
            FindingCode.MISSING_AUDIO, "manifest.audio_streams", "master has no embedded audio"
        )
    if video.source_timecode is None:
        return 0
    origin = _timecode_frames(video.source_timecode, video.frame_rate)
    if origin is None:
        findings.add(
            FindingCode.UNSUPPORTED_TIMECODE,
            "manifest.video.source_timecode",
            f"{video.source_timecode} is not valid non-drop timecode at this rate",
        )
    return origin


def _timecode_frames(timecode: str, rate: FrameRate) -> int | None:
    """Count non-drop frames; ``24000/1001`` counts 24 per timecode second."""
    match = re.fullmatch(r"(\d\d):([0-5]\d):([0-5]\d):(\d{2,3})", timecode)
    if match is None:
        return None
    hours, minutes, seconds, frames = map(int, match.groups())
    per_second = -(-rate.numerator // rate.denominator)
    if hours > 23 or frames >= per_second:
        return None
    return hours * 3600 * per_second + minutes * 60 * per_second + seconds * per_second + frames


# --- Reading ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Span:
    start: int
    duration: int

    @property
    def end(self) -> int:
        return self.start + self.duration

    def __str__(self) -> str:
        return f"[{self.start}, {self.end})"


@dataclass(frozen=True)
class _ReadMarker:
    location: str
    name: Any
    span: _Span | None
    metadata: Any


@dataclass(frozen=True)
class _ReadClip:
    location: str
    name: Any
    source: _Span | None
    available: _Span | None
    target_url: Any
    metadata: Any
    media_location: str
    media_metadata: Any


@dataclass(frozen=True)
class _ReadTransition:
    location: str
    join_index: int
    """The number of clips before it, minus one."""
    kind: Any
    in_offset: int | None
    out_offset: int | None
    metadata: Any


@dataclass(frozen=True)
class _ReadTrack:
    location: str
    name: Any
    kind: Any
    clips: list[_ReadClip]
    transitions: list[_ReadTransition]
    markers: list[_ReadMarker]
    complete: bool
    """False when an unreadable child leaves later record positions unknown."""


@dataclass(frozen=True)
class _ReadTimeline:
    name: Any
    metadata: Any
    global_start: int | None
    tracks: list[_ReadTrack]
    markers: list[_ReadMarker]


def _reject_constant(text: str) -> None:
    raise ValueError(f"{text} is not a finite number")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("an object repeats a key")
    return result


def _load(path: Path, findings: _Findings) -> Any:
    try:
        text = path.read_bytes().decode("utf-8")
        document = json.loads(
            text, parse_constant=_reject_constant, object_pairs_hook=_unique_object
        )
    except (OSError, ValueError, RecursionError) as error:
        findings.add(FindingCode.UNREADABLE_OTIO, "$", f"cannot read timeline: {error}")
        return None
    try:
        otio.core.deserialize_json_from_string(text)
    except Exception as error:  # The bindings document no common base class.
        findings.add(FindingCode.UNREADABLE_OTIO, "$", f"OpenTimelineIO cannot load it: {error}")
    return document


class _Reader:
    """Turn JSON into plain integers, reporting anything outside the portable subset."""

    def __init__(self, rate: FrameRate, findings: _Findings) -> None:
        self._rate = rate.numerator / rate.denominator
        self._add = findings.add

    def timeline(self, node: Any) -> _ReadTimeline | None:
        root = self._object(node, "Timeline.1", "$")
        if root is None:
            return None
        location = "tracks"
        stack = self._object(root.get("tracks"), "Stack.1", location)
        if stack is None:
            return None
        self._untrimmed(stack, location)
        return _ReadTimeline(
            name=root.get("name"),
            metadata=self._metadata(root, "$"),
            global_start=self._frame(root.get("global_start_time"), "global_start_time"),
            tracks=[
                track
                for index, child in enumerate(self._list(stack, "children", location))
                if (track := self._track(child, f"{location}.children[{index}]")) is not None
            ],
            markers=self._markers(stack, location),
        )

    def _track(self, node: Any, location: str) -> _ReadTrack | None:
        track = self._object(node, "Track.1", location, FindingCode.TRACK_LAYOUT_MISMATCH)
        if track is None:
            return None
        self._untrimmed(track, location)
        clips: list[_ReadClip] = []
        transitions: list[_ReadTransition] = []
        complete = True
        for index, child in enumerate(self._list(track, "children", location)):
            where = f"{location}.children[{index}]"
            schema = child.get("OTIO_SCHEMA") if isinstance(child, dict) else None
            if schema == "Transition.1":
                transitions.append(self._transition(child, where, len(clips) - 1))
            elif schema == "Clip.2":
                clips.append(self._clip(child, where))
            else:
                complete = False
                gap = isinstance(schema, str) and schema.startswith("Gap.")
                code = FindingCode.RECORD_GAP if gap else FindingCode.UNEXPECTED_ITEM
                self._add(code, where, f"track contains {schema}, not a clip or transition")
        return _ReadTrack(
            location=location,
            name=track.get("name"),
            kind=track.get("kind"),
            clips=clips,
            transitions=transitions,
            markers=self._markers(track, location),
            complete=complete,
        )

    def _clip(self, node: Any, location: str) -> _ReadClip:
        clip = self._object(node, "Clip.2", location) or {}
        for marker in self._list(clip, "markers", location):
            name = marker.get("name") if isinstance(marker, dict) else marker
            self._add(
                FindingCode.CLIP_MARKER, f"{location}.markers", f"{name!r} is attached to a clip"
            )
        where = f"{location}.media_references"
        references = clip.get("media_references")
        key = clip.get("active_media_reference_key")
        reference: dict[str, Any] = {}
        if not isinstance(references, dict) or [*references] != [key]:
            self._add(
                FindingCode.MALFORMED_OTIO, where, "clip must have exactly one, active reference"
            )
        if isinstance(references, dict) and isinstance(key, str) and key in references:
            where = f"{where}.{key}"
            reference = self._object(references[key], "ExternalReference.1", where) or {}
        return _ReadClip(
            location=location,
            name=clip.get("name"),
            source=self._span(clip.get("source_range"), f"{location}.source_range"),
            available=self._span(reference.get("available_range"), f"{where}.available_range"),
            target_url=reference.get("target_url"),
            metadata=self._metadata(clip, location),
            media_location=where,
            media_metadata=self._metadata(reference, where),
        )

    def _transition(self, node: Any, location: str, join_index: int) -> _ReadTransition:
        transition = self._object(node, "Transition.1", location) or {}
        return _ReadTransition(
            location=location,
            join_index=join_index,
            kind=transition.get("transition_type"),
            in_offset=self._frame(transition.get("in_offset"), f"{location}.in_offset"),
            out_offset=self._frame(transition.get("out_offset"), f"{location}.out_offset"),
            metadata=self._metadata(transition, location),
        )

    def _markers(self, owner: dict[str, Any], location: str) -> list[_ReadMarker]:
        result = []
        for index, node in enumerate(self._list(owner, "markers", location)):
            where = f"{location}.markers[{index}]"
            marker = self._object(node, "Marker.2", where)
            if marker is not None:
                result.append(
                    _ReadMarker(
                        location=where,
                        name=marker.get("name"),
                        span=self._span(marker.get("marked_range"), f"{where}.marked_range"),
                        metadata=self._metadata(marker, where),
                    )
                )
        return result

    def _object(
        self,
        node: Any,
        schema: str,
        location: str,
        code: FindingCode = FindingCode.MALFORMED_OTIO,
    ) -> dict[str, Any] | None:
        found = node.get("OTIO_SCHEMA") if isinstance(node, dict) else None
        if not isinstance(node, dict) or found != schema:
            self._add(code, location, f"expected {schema}, found {found or type(node).__name__}")
            return None
        for name in sorted(node.keys() - _FIELDS[schema] - {"OTIO_SCHEMA"}):
            if node[name] is not None:
                self._add(
                    FindingCode.UNSUPPORTED_FIELD, f"{location}.{name}", f"{schema} sets {name}"
                )
        if "effects" in _FIELDS[schema]:
            for index, effect in enumerate(self._list(node, "effects", location)):
                name = effect.get("OTIO_SCHEMA") if isinstance(effect, dict) else effect
                self._add(
                    FindingCode.UNSUPPORTED_EFFECT,
                    f"{location}.effects[{index}]",
                    f"{name} is not portable",
                )
        if "enabled" in _FIELDS[schema] and node.get("enabled") is not True:
            self._add(FindingCode.DISABLED_ITEM, f"{location}.enabled", "item must be enabled")
        return node

    def _list(self, node: dict[str, Any], name: str, location: str) -> list[Any]:
        value = node.get(name, [])
        if isinstance(value, list):
            return value
        self._add(FindingCode.MALFORMED_OTIO, f"{location}.{name}", "expected a list")
        return []

    def _metadata(self, node: dict[str, Any], location: str) -> Any:
        """Return cutc's own metadata, reporting any other producer's."""
        metadata = node.get("metadata", {})
        if not isinstance(metadata, dict):
            self._add(FindingCode.MALFORMED_OTIO, f"{location}.metadata", "expected an object")
            return None
        for key in sorted(metadata.keys() - {_METADATA_KEY}):
            self._add(
                FindingCode.FOREIGN_METADATA, f"{location}.metadata", f"unexpected key {key!r}"
            )
        return metadata.get(_METADATA_KEY)

    def _untrimmed(self, node: dict[str, Any], location: str) -> None:
        # Containers carry no provenance of their own, so this also covers their metadata.
        if self._metadata(node, location) is not None:
            self._add(
                FindingCode.PROVENANCE_MISMATCH, f"{location}.metadata", "unexpected provenance"
            )
        if node.get("source_range") is not None:
            self._add(
                FindingCode.UNEXPECTED_TRIM, f"{location}.source_range", "container is trimmed"
            )

    def _span(self, node: Any, location: str) -> _Span | None:
        time_range = self._object(node, "TimeRange.1", location)
        if time_range is None:
            return None
        start = self._frame(time_range.get("start_time"), f"{location}.start_time")
        duration = self._frame(time_range.get("duration"), f"{location}.duration")
        if start is None or duration is None:
            return None
        return _Span(start, duration)

    def _frame(self, node: Any, location: str) -> int | None:
        """Read a whole frame count. A wrong rate is reported but keeps the count usable."""
        time = self._object(node, "RationalTime.1", location)
        if time is None:
            return None
        rate, value = time.get("rate"), time.get("value")
        if type(rate) not in (int, float) or rate != self._rate:
            self._add(
                FindingCode.RATE_MISMATCH,
                f"{location}.rate",
                f"expected {self._rate!r}, found {rate!r}",
            )
        if type(value) is int and abs(value) <= _MAX_EXACT_FRAME:
            return value
        if type(value) is float and value.is_integer() and abs(value) <= _MAX_EXACT_FRAME:
            return int(value)
        self._add(
            FindingCode.NON_INTEGER_FRAME,
            f"{location}.value",
            f"{value!r} is not an exact frame count",
        )
        return None


# --- Comparison ------------------------------------------------------------------------------


def _canonical(value: Any) -> str:
    """Distinguish values that Python treats as equal, such as 1, 1.0 and true."""
    return json.dumps(value, sort_keys=True)


class _Comparison:
    """Compare what the file says with coordinates recomputed from the approved inputs."""

    def __init__(
        self,
        timeline: ResolvedTimeline,
        manifest: MediaManifest,
        placement: MarkerPlacement,
        origin: int | None,
        findings: _Findings,
    ) -> None:
        self._timeline = timeline
        self._manifest = manifest
        self._placement = placement
        self._origin = origin
        """None when the source timecode is unusable; media coordinates are then unknown."""
        self._add = findings.add

    def run(self, read: _ReadTimeline) -> None:
        timeline = self._timeline
        if read.name != timeline.timeline_id:
            self._add(
                FindingCode.TIMELINE_ID_MISMATCH,
                "name",
                f"expected {timeline.timeline_id!r}, found {read.name!r}",
            )
        if read.global_start not in (0, None):  # An unreadable value is already reported.
            self._add(
                FindingCode.GLOBAL_START_MISMATCH,
                "global_start_time",
                f"record must start at frame 0, found {read.global_start}",
            )
        rate = timeline.frame_rate
        self._provenance(
            read.metadata,
            {
                "timeline_id": timeline.timeline_id,
                "master_digest": timeline.master_digest,
                "frame_rate": {"numerator": rate.numerator, "denominator": rate.denominator},
                "provenance": timeline.provenance.model_dump(mode="json"),
            },
            "$",
        )
        layout = [(track.name, track.kind) for track in read.tracks]
        if layout != [("V1", "Video"), ("A1", "Audio")]:
            self._add(
                FindingCode.TRACK_LAYOUT_MISMATCH,
                "tracks",
                f"expected one V1 video and one A1 audio track, found {layout}",
            )
        for track in read.tracks:
            self._clips(track)
            self._transitions(track)
        videos = [track for track in read.tracks if track.kind == "Video"]
        audios = [track for track in read.tracks if track.kind == "Audio"]
        if videos and audios:
            self._pairs(videos[0], audios[0])
        self._markers(read)

    def _provenance(self, found: Any, expected: dict[str, Any], location: str) -> None:
        if _canonical(found) != _canonical(expected):
            self._add(
                FindingCode.PROVENANCE_MISMATCH,
                f"{location}.metadata.{_METADATA_KEY}",
                f"expected {_canonical(expected)}, found {_canonical(found)}",
            )

    def _clips(self, track: _ReadTrack) -> None:
        expected = self._timeline.clips
        if len(track.clips) != len(expected):
            self._add(
                FindingCode.CLIP_COUNT_MISMATCH,
                track.location,
                f"expected {len(expected)} clips, found {len(track.clips)}",
            )
        video = self._manifest.video
        position: int | None = 0 if track.complete else None
        for clip, approved in zip(track.clips, expected, strict=False):
            if clip.name != approved.selection_id:
                self._add(
                    FindingCode.CLIP_ID_MISMATCH,
                    f"{clip.location}.name",
                    f"expected {approved.selection_id!r}, found {clip.name!r}",
                )
            self._provenance(
                clip.metadata,
                {
                    "selection_id": approved.selection_id,
                    "role": approved.role.value,
                    "source": {"start": approved.source.start, "end": approved.source.end},
                    "record": {"start": approved.record.start, "end": approved.record.end},
                },
                clip.location,
            )
            if position is not None and clip.source is not None:
                record = _Span(position, clip.source.duration)
                position = record.end
                if (record.start, record.end) != (approved.record.start, approved.record.end):
                    self._add(
                        FindingCode.RECORD_RANGE_MISMATCH,
                        clip.location,
                        f"clip {approved.selection_id} plays at record {record}, expected "
                        f"[{approved.record.start}, {approved.record.end})",
                    )
            else:
                position = None
            if self._origin is not None:
                source = _Span(self._origin + approved.source.start, approved.source.duration)
                if clip.source is not None and clip.source != source:
                    self._add(
                        FindingCode.SOURCE_RANGE_MISMATCH,
                        f"{clip.location}.source_range",
                        f"expected {source}, found {clip.source}",
                    )
        for clip in track.clips:
            self._media(clip)
        total = sum(approved.source.duration for approved in expected)
        durations = [clip.source.duration for clip in track.clips if clip.source is not None]
        readable = track.complete and len(durations) == len(track.clips)
        if readable and sum(durations) != total:
            self._add(
                FindingCode.DURATION_MISMATCH,
                track.location,
                f"expected {total} record frames, found {sum(durations)}",
            )
        if self._origin is None:
            return
        for clip in track.clips:
            if clip.source is not None and not (
                clip.source.start >= self._origin
                and clip.source.end - self._origin <= video.frame_count
            ):
                self._add(
                    FindingCode.SOURCE_OUT_OF_BOUNDS,
                    f"{clip.location}.source_range",
                    f"{clip.source} leaves the master's {video.frame_count} frames "
                    f"starting at {self._origin}",
                )

    def _media(self, clip: _ReadClip) -> None:
        asset, video = self._manifest.asset, self._manifest.video
        where = clip.media_location
        if clip.target_url != asset.uri:
            self._add(
                FindingCode.MEDIA_URL_MISMATCH,
                f"{where}.target_url",
                f"expected {asset.uri!r}, found {clip.target_url!r}",
            )
        self._provenance(
            clip.media_metadata,
            {"asset_digest": asset.digest, "source_timecode": video.source_timecode},
            where,
        )
        if self._origin is not None and clip.available is not None:
            available = _Span(self._origin, video.frame_count)
            if clip.available != available:
                self._add(
                    FindingCode.AVAILABLE_RANGE_MISMATCH,
                    f"{where}.available_range",
                    f"expected {available}, found {clip.available}",
                )

    def _pairs(self, video: _ReadTrack, audio: _ReadTrack) -> None:
        for picture, sound in zip(video.clips, audio.clips, strict=False):
            differing = [
                name
                for name in ("name", "source", "available", "target_url")
                if getattr(picture, name) != getattr(sound, name)
            ]
            if differing:
                self._add(
                    FindingCode.AV_MISMATCH,
                    sound.location,
                    f"audio differs from {picture.location} in {', '.join(differing)}",
                )

    def _transitions(self, track: _ReadTrack) -> None:
        if track.kind != "Audio":
            for transition in track.transitions:
                self._add(
                    FindingCode.VIDEO_TRANSITION,
                    transition.location,
                    "video joins must be hard cuts",
                )
            return
        pending = {approved.join_index: approved for approved in self._timeline.audio_transitions}
        for transition in track.transitions:
            approved = pending.pop(transition.join_index, None)
            if approved is None:
                self._add(
                    FindingCode.UNEXPECTED_TRANSITION,
                    transition.location,
                    f"no transition is approved after clip {transition.join_index}",
                )
            else:
                self._transition(transition, approved)
            self._handles(transition, track.clips)
        for join_index in pending:
            self._add(
                FindingCode.MISSING_TRANSITION,
                track.location,
                f"the approved transition after clip {join_index} is absent",
            )

    def _transition(self, transition: _ReadTransition, approved: AudioTransition) -> None:
        if transition.kind != "SMPTE_Dissolve":
            self._add(
                FindingCode.TRANSITION_TYPE_MISMATCH,
                f"{transition.location}.transition_type",
                f"expected 'SMPTE_Dissolve', found {transition.kind!r}",
            )
        self._provenance(
            transition.metadata,
            {
                "join_index": approved.join_index,
                "in_offset": approved.in_offset,
                "out_offset": approved.out_offset,
            },
            transition.location,
        )
        for name in ("in_offset", "out_offset"):
            found, wanted = getattr(transition, name), getattr(approved, name)
            if found not in (wanted, None):
                self._add(
                    FindingCode.TRANSITION_OFFSET_MISMATCH,
                    f"{transition.location}.{name}",
                    f"expected {wanted} frames, found {found}",
                )

    def _handles(self, transition: _ReadTransition, clips: Sequence[_ReadClip]) -> None:
        """The outgoing clip plays past its cut and the incoming one starts before its own."""
        index = transition.join_index
        if self._origin is None or not 0 <= index < len(clips) - 1:
            return
        outgoing, incoming = clips[index].source, clips[index + 1].source
        last = self._origin + self._manifest.video.frame_count
        if (
            incoming is not None
            and transition.in_offset is not None
            and incoming.start - transition.in_offset < self._origin
        ):
            self._add(
                FindingCode.TRANSITION_HANDLE_OUT_OF_BOUNDS,
                f"{transition.location}.in_offset",
                f"pre-roll of {transition.in_offset} frames starts before the master",
            )
        if (
            outgoing is not None
            and transition.out_offset is not None
            and outgoing.end + transition.out_offset > last
        ):
            self._add(
                FindingCode.TRANSITION_HANDLE_OUT_OF_BOUNDS,
                f"{transition.location}.out_offset",
                f"post-roll of {transition.out_offset} frames runs past the master",
            )

    def _markers(self, read: _ReadTimeline) -> None:
        on_track = self._placement is MarkerPlacement.TRACK
        owned: list[_ReadMarker] = [] if on_track else read.markers
        misplaced = [*read.markers] if on_track else []
        for index, track in enumerate(read.tracks):
            if on_track and index == 0:
                owned = track.markers
            else:
                misplaced += track.markers
        for marker in misplaced:
            self._add(
                FindingCode.MARKER_PLACEMENT_MISMATCH,
                marker.location,
                f"{marker.name!r} is not on the requested {self._placement} owner",
            )
        expected = self._timeline.markers
        if len(owned) != len(expected):
            self._add(
                FindingCode.MARKER_COUNT_MISMATCH,
                "tracks.children[0]" if on_track else "tracks",
                f"expected {len(expected)} markers on the {self._placement} owner, "
                f"found {len(owned)}",
            )
            return
        for marker, approved in zip(owned, expected, strict=True):
            self._marker(marker, approved)

    def _marker(self, marker: _ReadMarker, approved: TimelineMarker) -> None:
        name = approved.type.value + ": " + approved.instruction
        if marker.name != name:
            self._add(
                FindingCode.MARKER_NAME_MISMATCH,
                f"{marker.location}.name",
                f"expected {name!r}, found {marker.name!r}",
            )
        span = _Span(approved.record_frame, approved.duration)
        if marker.span is not None and marker.span != span:
            self._add(
                FindingCode.MARKER_RANGE_MISMATCH,
                f"{marker.location}.marked_range",
                f"expected {span}, found {marker.span}",
            )
        self._provenance(
            marker.metadata,
            {
                "type": approved.type.value,
                "record_frame": approved.record_frame,
                "duration": approved.duration,
                "instruction": approved.instruction,
            },
            marker.location,
        )


# --- Media -----------------------------------------------------------------------------------


def _check_media(
    read: _ReadTimeline, manifest: MediaManifest, verify_digest: bool, findings: _Findings
) -> None:
    """Open each distinct master the file references, exactly as an importer would."""
    locations: dict[str, str] = {}
    for track in read.tracks:
        for clip in track.clips:
            if isinstance(clip.target_url, str):
                locations.setdefault(clip.target_url, f"{clip.media_location}.target_url")
    for url, location in locations.items():
        try:
            path = _local_path(url)
            if not path.is_file():
                raise ValueError("no regular file exists there")
            with path.open("rb") as stream:
                stream.read(1)
                stream.seek(0)
                digest = hashlib.file_digest(stream, "sha256").hexdigest() if verify_digest else ""
        except (OSError, ValueError) as error:
            findings.add(FindingCode.MEDIA_NOT_READABLE, location, f"cannot read {url!r}: {error}")
            continue
        if verify_digest and digest != manifest.asset.digest:
            findings.add(
                FindingCode.MEDIA_DIGEST_MISMATCH,
                location,
                f"expected SHA-256 {manifest.asset.digest}, found {digest}",
            )


def _local_path(url: str) -> Path:
    parts = urlsplit(url)
    if parts.scheme != "file" or parts.netloc not in ("", "localhost"):
        raise ValueError("the master must be a local file URI")
    if parts.query or parts.fragment:
        raise ValueError("'?' and '#' must be percent-encoded in a file URI")
    path = Path(unquote(parts.path, errors="strict"))
    if not path.is_absolute():
        raise ValueError("a file URI must hold an absolute path")
    return path
