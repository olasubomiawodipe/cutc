"""Frame geometry, native schema use and determinism of the OTIO compiler."""

import json
from pathlib import Path
from typing import Any

import opentimelineio as otio
import pytest
from hypothesis import given
from hypothesis import strategies as st

from cutc.compiler import (
    CadenceJitterWarning,
    CompileError,
    compile_timeline,
    serialize_timeline,
    write_timeline,
)
from cutc.models import (
    AssetIdentity,
    AudioStream,
    AudioTransition,
    Cadence,
    DisplayGeometry,
    FrameInterval,
    FrameRate,
    MarkerPlacement,
    MarkerType,
    MediaManifest,
    Provenance,
    Rational,
    ResolvedClip,
    ResolvedTimeline,
    SelectionRole,
    TimelineMarker,
    VideoStream,
)
from tests.fixtures.synthetic_media import (
    RATES,
    REFERENCE_CLIPS,
    SOURCE_TIMECODE,
    VARIANTS,
    MasterSpec,
)

MASTER, OTHER, MANIFEST = "a" * 64, "b" * 64, "c" * 64
URI = "file:///Volumes/Pod%20cast/%C3%A9pisode.mov"
THIRTY = RATES[0]
LANDSCAPE = VARIANTS[0]
STACK, TRACK = MarkerPlacement.STACK, MarkerPlacement.TRACK
# 01:00:00:00 counts nominal frames, so 24000/1001 shares 24/1's origin.
ONE_HOUR = {RATES[0]: 108_000, RATES[1]: 86_400, RATES[2]: 86_400}
REFERENCE_SOURCES = tuple((clip.start, clip.end) for clip in REFERENCE_CLIPS.values())
# DESIGN.md section 10: record frame -> source frame.
REFERENCE_FRAMES = {0: 11, 89: 100, 90: 301, 239: 450, 240: 1101, 359: 1220}
MARKERS = (
    TimelineMarker(type=MarkerType.REVIEW, record_frame=0, duration=0, instruction="Opening"),
    TimelineMarker(type=MarkerType.PUNCH_IN, record_frame=89, duration=0, instruction="Push in"),
    TimelineMarker(type=MarkerType.REFRAME, record_frame=90, duration=0, instruction="Crop é"),
    TimelineMarker(type=MarkerType.REVIEW, record_frame=120, duration=30, instruction="Passage"),
    TimelineMarker(type=MarkerType.AUDIO, record_frame=240, duration=0, instruction="Listen"),
    TimelineMarker(type=MarkerType.REVIEW, record_frame=359, duration=0, instruction="Ending"),
)

by_rate = pytest.mark.parametrize("rate", RATES, ids=lambda r: f"{r.numerator}-{r.denominator}")


def make_manifest(
    rate: FrameRate = THIRTY,
    *,
    timecode: str | None = None,
    frame_count: int | None = None,
    cadence: Cadence = Cadence.CFR,
    geometry: DisplayGeometry = LANDSCAPE.geometry,
    audio: bool = True,
    uri: str = URI,
) -> MediaManifest:
    stream = AudioStream(
        stream_index=1,
        sample_rate=48_000,
        channels=2,
        time_base=Rational(numerator=1, denominator=48_000),
        start_pts=0,
    )
    return MediaManifest(
        schema_version=1,
        asset=AssetIdentity(digest=MASTER, uri=uri),
        video=VideoStream(
            stream_index=0,
            geometry=geometry,
            frame_rate=rate,
            time_base=Rational(numerator=1, denominator=24_000),
            start_pts=0,
            frame_count=frame_count or MasterSpec(LANDSCAPE, rate).frame_count,
            cadence=cadence,
            source_timecode=timecode,
        ),
        audio_streams=(stream,) if audio else (),
    )


def make_timeline(
    rate: FrameRate = THIRTY,
    *,
    sources: tuple[tuple[int, int], ...] = REFERENCE_SOURCES,
    hook: bool = False,
    transitions: tuple[AudioTransition, ...] = (),
    markers: tuple[TimelineMarker, ...] = (),
    digest: str = MASTER,
) -> ResolvedTimeline:
    clips = []
    position = 0
    for index, (start, end) in enumerate(sources):
        record = FrameInterval(start=position, end=position + end - start)
        position = record.end
        clips.append(
            ResolvedClip(
                selection_id=f"s{index}",
                role=SelectionRole.HOOK if hook and index == 0 else SelectionRole.BODY,
                source=FrameInterval(start=start, end=end),
                record=record,
            )
        )
    return ResolvedTimeline(
        schema_version=1,
        timeline_id="reference",
        master_digest=digest,
        frame_rate=rate,
        clips=tuple(clips),
        audio_transitions=transitions,
        markers=markers,
        provenance=Provenance(manifest_digest=MANIFEST),
    )


def dissolve(join: int, in_offset: int, out_offset: int) -> AudioTransition:
    return AudioTransition(join_index=join, in_offset=in_offset, out_offset=out_offset)


def frames(time: Any, rate: FrameRate) -> int:
    """An OTIO time's frame count, requiring the shared rate and a whole value."""
    assert time.rate == rate.numerator / rate.denominator
    assert time.value == int(time.value)
    return int(time.value)


def interval(time_range: Any, rate: FrameRate) -> tuple[int, int]:
    start = frames(time_range.start_time, rate)
    return start, start + frames(time_range.duration, rate)


def read_back(timeline: Any) -> Any:
    return otio.adapters.read_from_string(serialize_timeline(timeline), "otio_json")


def assert_clips_match(track: Any, timeline: ResolvedTimeline, origin: int) -> None:
    """Every clip plays its source frames at its record position, with no gaps."""
    rate = timeline.frame_rate
    clips = [item for item in track if not isinstance(item, otio.schema.Transition)]
    assert all(type(clip) is otio.schema.Clip for clip in clips)
    assert [interval(clip.source_range, rate) for clip in clips] == [
        (clip.source.start + origin, clip.source.end + origin) for clip in timeline.clips
    ]
    assert [interval(clip.range_in_parent(), rate) for clip in clips] == [
        (clip.record.start, clip.record.end) for clip in timeline.clips
    ]
    assert frames(track.duration(), rate) == timeline.frame_count


# --- Frame mapping ---------------------------------------------------------------------------


@by_rate
@pytest.mark.parametrize("timecode", [None, "00:00:00:00", SOURCE_TIMECODE])
def test_reference_sequence_lands_on_exact_source_frames(
    rate: FrameRate, timecode: str | None
) -> None:
    timeline, manifest = make_timeline(rate), make_manifest(rate, timecode=timecode)
    compiled = read_back(compile_timeline(timeline, manifest, marker_placement=STACK))
    origin = ONE_HOUR[rate] if timecode == SOURCE_TIMECODE else 0

    assert [(track.name, track.kind) for track in compiled.tracks] == [
        ("V1", "Video"),
        ("A1", "Audio"),
    ]
    assert frames(compiled.global_start_time, rate) == 0
    assert frames(compiled.duration(), rate) == 360
    for track in compiled.tracks:
        assert_clips_match(track, timeline, origin)
        for clip in track:
            reference = clip.media_reference
            assert type(reference) is otio.schema.ExternalReference
            assert reference.target_url == URI
            assert interval(reference.available_range, rate) == (
                origin,
                origin + manifest.video.frame_count,
            )
        for record_frame, source_frame in REFERENCE_FRAMES.items():
            time = otio.opentime.RationalTime(record_frame, rate.numerator / rate.denominator)
            clip = track.child_at_time(time)
            local = track.transformed_time(time, clip)
            media_start = clip.available_range().start_time
            assert frames(local, rate) - frames(media_start, rate) == source_frame


def test_source_timecode_counts_every_field() -> None:
    manifest = make_manifest(RATES[2], timecode="01:02:03:04")
    compiled = compile_timeline(make_timeline(RATES[2]), manifest, marker_placement=STACK)
    start = compiled.tracks[0][0].available_range().start_time
    assert frames(start, RATES[2]) == 3723 * 24 + 4


@by_rate
def test_hook_may_repeat_body_material(rate: FrameRate) -> None:
    timeline = make_timeline(rate, sources=((600, 900), (11, 101), (301, 1000)), hook=True)
    manifest = make_manifest(rate, timecode=SOURCE_TIMECODE)
    compiled = compile_timeline(timeline, manifest, marker_placement=STACK)
    for track in compiled.tracks:
        assert_clips_match(track, timeline, ONE_HOUR[rate])
        assert [clip.metadata["cutc"]["role"] for clip in track] == ["HOOK", "BODY", "BODY"]


def test_clip_may_use_the_whole_master() -> None:
    timeline, manifest = make_timeline(sources=((0, 1800),)), make_manifest()
    compiled = compile_timeline(timeline, manifest, marker_placement=STACK)
    clip = compiled.tracks[0][0]
    assert clip.source_range == clip.media_reference.available_range


@pytest.mark.parametrize("variant", VARIANTS, ids=lambda variant: variant.name)
def test_orientation_never_changes_the_output(variant: Any) -> None:
    """Rotation stays with the master; the timeline carries no transform for it."""
    outputs = {
        serialize_timeline(
            compile_timeline(
                make_timeline(),
                make_manifest(geometry=geometry, timecode=SOURCE_TIMECODE),
                marker_placement=STACK,
            )
        )
        for geometry in (LANDSCAPE.geometry, variant.geometry)
    }
    assert len(outputs) == 1


@st.composite
def sequences(draw: st.DrawFn) -> tuple[ResolvedTimeline, MediaManifest]:
    """Chronological clips with legal dissolves in a master ending at the last handle."""
    rate = draw(st.sampled_from(RATES))
    steps = draw(
        st.lists(st.tuples(st.integers(2, 5_000), st.integers(4, 5_000)), min_size=1, max_size=20)
    )
    sources, position = [], 0
    for gap, duration in steps:
        sources.append((position + gap, position + gap + duration))
        position += gap + duration
    offsets = st.tuples(st.integers(0, 2), st.integers(0, 2))
    transitions = tuple(
        dissolve(join, *pair) for join in range(len(sources) - 1) if sum(pair := draw(offsets)) > 0
    )
    timecode = draw(st.sampled_from([None, SOURCE_TIMECODE]))
    return (
        make_timeline(rate, sources=tuple(sources), transitions=transitions),
        make_manifest(rate, frame_count=position, timecode=timecode),
    )


@given(sequences())
def test_geometry_survives_serialization(pair: tuple[ResolvedTimeline, MediaManifest]) -> None:
    timeline, manifest = pair
    rate = timeline.frame_rate
    compiled = compile_timeline(timeline, manifest, marker_placement=STACK)
    restored = read_back(compiled)
    assert restored.is_equivalent_to(compiled)
    assert serialize_timeline(restored) == serialize_timeline(compiled)

    video, audio = restored.tracks
    origin = ONE_HOUR[rate] if manifest.video.source_timecode else 0
    assert_clips_match(video, timeline, origin)
    assert_clips_match(audio, timeline, origin)
    assert all(isinstance(item, otio.schema.Clip) for item in video)
    assert [
        (frames(item.in_offset, rate), frames(item.out_offset, rate))
        for item in audio
        if isinstance(item, otio.schema.Transition)
    ] == [(item.in_offset, item.out_offset) for item in timeline.audio_transitions]


# --- Transitions -----------------------------------------------------------------------------


@by_rate
@pytest.mark.parametrize("offsets", [(1, 1), (1, 2), (2, 2)], ids=["XF2", "XF3", "XF4"])
def test_dissolves_are_audio_only(rate: FrameRate, offsets: tuple[int, int]) -> None:
    timeline = make_timeline(rate, transitions=(dissolve(1, *offsets),))
    manifest = make_manifest(rate, timecode=SOURCE_TIMECODE)
    compiled = read_back(compile_timeline(timeline, manifest, marker_placement=STACK))
    control = compile_timeline(make_timeline(rate), manifest, marker_placement=STACK)
    video, audio = compiled.tracks

    assert video.is_equivalent_to(control.tracks[0])
    assert [type(item) for item in audio] == [
        otio.schema.Clip,
        otio.schema.Clip,
        otio.schema.Transition,
        otio.schema.Clip,
    ]
    assert audio[2].transition_type == "SMPTE_Dissolve"
    assert (frames(audio[2].in_offset, rate), frames(audio[2].out_offset, rate)) == offsets
    assert_clips_match(audio, timeline, ONE_HOUR[rate])
    assert frames(compiled.duration(), rate) == 360


def test_outgoing_handle_may_reach_the_last_frame() -> None:
    timeline = make_timeline(
        sources=((1000, 1400), (11, 101)), hook=True, transitions=(dissolve(0, 1, 2),)
    )
    compile_timeline(timeline, make_manifest(frame_count=1402), marker_placement=STACK)
    with pytest.raises(CompileError, match="join 0 needs 2 frames after clip s0"):
        compile_timeline(timeline, make_manifest(frame_count=1401), marker_placement=STACK)


# --- Markers ---------------------------------------------------------------------------------


@by_rate
@pytest.mark.parametrize("placement", MarkerPlacement)
def test_markers_keep_record_positions(rate: FrameRate, placement: MarkerPlacement) -> None:
    timeline = make_timeline(rate, markers=MARKERS)
    manifest = make_manifest(rate, timecode=SOURCE_TIMECODE)
    compiled = read_back(compile_timeline(timeline, manifest, marker_placement=placement))
    stack = compiled.tracks
    owner, others = (stack, [*stack]) if placement is STACK else (stack[0], [stack, stack[1]])

    assert all(not other.markers for other in others)
    assert all(not clip.markers for clip in compiled.find_clips())
    assert all(type(marker) is otio.schema.Marker for marker in owner.markers)
    assert [(marker.name, *interval(marker.marked_range, rate)) for marker in owner.markers] == [
        ("REVIEW: Opening", 0, 0),
        ("PUNCH_IN: Push in", 89, 89),
        ("REFRAME: Crop é", 90, 90),
        ("REVIEW: Passage", 120, 150),
        ("AUDIO: Listen", 240, 240),
        ("REVIEW: Ending", 359, 359),
    ]
    assert json.loads(serialize_timeline(owner.markers[3]))["metadata"]["cutc"] == {
        "type": "REVIEW",
        "record_frame": 120,
        "duration": 30,
        "instruction": "Passage",
    }


# --- Provenance and portability --------------------------------------------------------------


def full_document() -> dict[str, Any]:
    timeline = make_timeline(RATES[2], markers=MARKERS, transitions=(dissolve(0, 1, 1),))
    manifest = make_manifest(RATES[2], timecode=SOURCE_TIMECODE)
    document: dict[str, Any] = json.loads(
        serialize_timeline(compile_timeline(timeline, manifest, marker_placement=STACK))
    )
    return document


def test_metadata_records_exact_provenance() -> None:
    document = full_document()
    assert document["metadata"] == {
        "cutc": {
            "timeline_id": "reference",
            "master_digest": MASTER,
            "frame_rate": {"numerator": 24000, "denominator": 1001},
            "provenance": {
                "manifest_digest": MANIFEST,
                "plan_digest": None,
                "critique_digest": None,
            },
        }
    }
    clip = document["tracks"]["children"][0]["children"][1]
    assert clip["metadata"] == {
        "cutc": {
            "selection_id": "s1",
            "role": "BODY",
            "source": {"start": 301, "end": 451},
            "record": {"start": 90, "end": 240},
        }
    }
    assert clip["media_references"]["DEFAULT_MEDIA"]["metadata"] == {
        "cutc": {"asset_digest": MASTER, "source_timecode": SOURCE_TIMECODE}
    }


def test_only_portable_schemas_are_emitted() -> None:
    schemas, metadata_keys, effects = set(), set(), []

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            if "OTIO_SCHEMA" in node:
                schemas.add(node["OTIO_SCHEMA"].partition(".")[0])
                metadata_keys.update(node.get("metadata", {}))
                effects.extend(node.get("effects", []))
            for child in node.values():
                visit(child)
        elif isinstance(node, list):
            for child in node:
                visit(child)

    visit(full_document())
    assert schemas == {
        *("Timeline", "Stack", "Track", "Clip", "ExternalReference", "Transition", "Marker"),
        *("RationalTime", "TimeRange"),
    }
    assert metadata_keys == {"cutc"}
    assert effects == []


# --- Determinism and output ------------------------------------------------------------------


def test_serialization_is_deterministic(monkeypatch: pytest.MonkeyPatch) -> None:
    def render() -> tuple[str, Any]:
        compiled = compile_timeline(
            make_timeline(markers=MARKERS, transitions=(dissolve(0, 1, 2),)),
            make_manifest(timecode=SOURCE_TIMECODE),
            marker_placement=TRACK,
        )
        return serialize_timeline(compiled), compiled

    text, compiled = render()
    assert otio.adapters.write_to_string(compiled, "otio_json") == text
    # OTIO's adapter would honor this and downgrade the output's schemas.
    monkeypatch.setenv("OTIO_DEFAULT_TARGET_VERSION_FAMILY_LABEL", "OTIO_CORE:0.14.0")
    assert render()[0] == text


def test_rebinding_the_master_changes_only_its_url() -> None:
    moved = "file:///Volumes/New/master.mov"
    original, rebound = (
        serialize_timeline(
            compile_timeline(make_timeline(), make_manifest(uri=uri), marker_placement=STACK)
        )
        for uri in (URI, moved)
    )
    assert original != rebound
    assert original.replace(URI, moved) == rebound


def test_write_replaces_the_file_and_leaves_nothing_else(tmp_path: Path) -> None:
    compiled = compile_timeline(
        make_timeline(markers=MARKERS), make_manifest(), marker_placement=STACK
    )
    path = tmp_path / "épisode one.otio"
    path.write_text("stale")
    write_timeline(compiled, path)
    assert path.read_bytes() == serialize_timeline(compiled).encode("utf-8")
    assert otio.adapters.read_from_file(str(path)).is_equivalent_to(compiled)
    assert list(tmp_path.iterdir()) == [path]


def test_write_refuses_to_replace_media(tmp_path: Path) -> None:
    master = tmp_path / "master.mov"
    master.write_bytes(b"media")
    compiled = compile_timeline(make_timeline(), make_manifest(), marker_placement=STACK)
    with pytest.raises(ValueError, match=r"must be an \.otio file"):
        write_timeline(compiled, master)
    assert master.read_bytes() == b"media"


# --- Rejection -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("timeline", "manifest", "message"),
    [
        (make_timeline(digest=OTHER), make_manifest(), "different masters"),
        (make_timeline(RATES[1]), make_manifest(RATES[2]), "24/1 differs from .* 24000/1001"),
        (make_timeline(), make_manifest(cadence=Cadence.VFR), "VFR cadence"),
        (make_timeline(), make_manifest(cadence=Cadence.AMBIGUOUS), "AMBIGUOUS cadence"),
        (make_timeline(), make_manifest(audio=False), "no embedded audio"),
        (make_timeline(), make_manifest(frame_count=1220), "clip s2 ends at source frame 1221"),
        (make_timeline(), make_manifest(timecode="01:00:00;00"), "drop-frame"),
        (make_timeline(), make_manifest(timecode="01:00:00:30"), "invalid at 30/1 fps"),
        (make_timeline(), make_manifest(timecode="01:60:00:00"), "invalid at 30/1 fps"),
    ],
)
def test_unsafe_pairs_are_rejected(
    timeline: ResolvedTimeline, manifest: MediaManifest, message: str
) -> None:
    with pytest.raises(CompileError, match=message):
        compile_timeline(timeline, manifest, marker_placement=STACK)


def test_jitter_compiles_with_a_warning() -> None:
    clean = compile_timeline(make_timeline(), make_manifest(), marker_placement=STACK)
    with pytest.warns(CadenceJitterWarning):
        jittered = compile_timeline(
            make_timeline(), make_manifest(cadence=Cadence.CFR_JITTER), marker_placement=STACK
        )
    assert serialize_timeline(jittered) == serialize_timeline(clean)
