"""Strictness, invariants and JSON fidelity of the primary IR contracts."""

import json
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, ValidationError

from cutc.models import (
    AssetIdentity,
    AudioStream,
    AudioTransition,
    Cadence,
    ChannelDiagnostics,
    ChannelLayout,
    DisplayGeometry,
    FrameInterval,
    FrameRate,
    MappedAsset,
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

MASTER, OTHER, MANIFEST = "a" * 64, "b" * 64, "c" * 64
THIRTY = FrameRate(numerator=30, denominator=1)
VIDEO_TICK = Rational(numerator=1, denominator=15360)
AUDIO_TICK = Rational(numerator=1, denominator=48000)


def span(start: int, end: int) -> FrameInterval:
    return FrameInterval(start=start, end=end)


def make_manifest() -> MediaManifest:
    return MediaManifest(
        schema_version=1,
        asset=AssetIdentity(digest=MASTER, uri="file:///Volumes/Pod%20cast/épisode.mov"),
        video=VideoStream(
            stream_index=0,
            geometry=DisplayGeometry.from_encoded(
                1920, 1080, Rational(numerator=1, denominator=1), 90
            ),
            frame_rate=THIRTY,
            time_base=VIDEO_TICK,
            start_pts=-512,
            frame_count=1800,
            cadence=Cadence.CFR,
            source_timecode="01:00:00:00",
        ),
        audio_streams=(
            AudioStream(
                stream_index=1,
                sample_rate=48000,
                channels=2,
                time_base=AUDIO_TICK,
                start_pts=-1024,
                diagnostics=ChannelDiagnostics(
                    layout=ChannelLayout.CORRELATED,
                    windows_sampled=12,
                    correlation=0.98,
                    left_rms=0.1,
                    right_rms=0.11,
                    left_active_fraction=0.75,
                    right_active_fraction=0.7,
                ),
            ),
        ),
        proxy=MappedAsset(
            digest=OTHER, frame_rate=THIRTY, time_base=VIDEO_TICK, start_pts=0, frame_count=1800
        ),
    )


def make_timeline() -> ResolvedTimeline:
    """The DESIGN.md section 10 reference sequence."""
    sources = (span(11, 101), span(301, 451), span(1101, 1221))
    records = (span(0, 90), span(90, 240), span(240, 360))
    return ResolvedTimeline(
        schema_version=1,
        timeline_id="reference",
        master_digest=MASTER,
        frame_rate=THIRTY,
        clips=tuple(
            ResolvedClip(selection_id=name, role=SelectionRole.BODY, source=source, record=record)
            for name, source, record in zip("ABC", sources, records, strict=True)
        ),
        audio_transitions=(AudioTransition(join_index=0, in_offset=1, out_offset=2),),
        markers=(
            TimelineMarker(
                type=MarkerType.REVIEW, record_frame=359, duration=0, instruction="Check ending"
            ),
            TimelineMarker(
                type=MarkerType.PUNCH_IN, record_frame=120, duration=30, instruction="Push in"
            ),
        ),
        provenance=Provenance(manifest_digest=MANIFEST),
    )


CONTRACTS: list[Callable[[], MediaManifest | ResolvedTimeline]] = [make_manifest, make_timeline]


def nodes(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], Any]]:
    """Every (path, value) in a JSON document, including the root."""
    items = (
        value.items()
        if isinstance(value, dict)
        else enumerate(value)
        if isinstance(value, list)
        else ()
    )
    return [(path, value)] + [n for key, child in items for n in nodes(child, (*path, key))]


def replaced(document: Any, path: tuple[Any, ...], value: Any) -> str:
    clone = json.loads(json.dumps(document))
    target = clone
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    return json.dumps(clone)


@pytest.mark.parametrize("make", CONTRACTS)
def test_json_round_trip_is_exact_and_deterministic(
    make: Callable[[], MediaManifest | ResolvedTimeline],
) -> None:
    contract = make()
    text = contract.model_dump_json()
    restored = type(contract).model_validate_json(text)
    assert restored == contract
    assert restored.model_dump_json() == text == make().model_dump_json()
    assert type(contract).model_validate(contract.model_dump()) == contract


@pytest.mark.parametrize("make", CONTRACTS)
def test_every_nested_object_rejects_unknown_fields(
    make: Callable[[], MediaManifest | ResolvedTimeline],
) -> None:
    contract = make()
    document = json.loads(contract.model_dump_json())
    objects = [path for path, value in nodes(document) if isinstance(value, dict)]
    assert len(objects) > 5
    for path in objects:
        with pytest.raises(ValidationError, match="extra_forbidden"):
            type(contract).model_validate_json(replaced(document, (*path, "surprise"), 1))


@pytest.mark.parametrize("make", CONTRACTS)
def test_every_integer_rejects_floats_strings_and_booleans(
    make: Callable[[], MediaManifest | ResolvedTimeline],
) -> None:
    contract = make()
    document = json.loads(contract.model_dump_json())
    integers = [(path, value) for path, value in nodes(document) if type(value) is int]
    assert len(integers) > 10
    for path, value in integers:
        for bad in (float(value), str(value), bool(value)):
            with pytest.raises(ValidationError):
                type(contract).model_validate_json(replaced(document, path, bad))


def test_python_input_rejects_floats_and_mutable_lists() -> None:
    timeline = make_timeline().model_dump()
    with pytest.raises(ValidationError):
        ResolvedTimeline.model_validate(timeline | {"schema_version": 1.0})
    with pytest.raises(ValidationError):
        ResolvedTimeline.model_validate(timeline | {"clips": list(timeline["clips"])})


@pytest.mark.parametrize(
    ("record", "name"),
    [
        (make_manifest(), "schema_version"),
        (make_manifest().video, "frame_count"),
        (make_manifest().video.geometry, "display_width"),
        (make_timeline(), "clips"),
        (make_timeline().clips[0].source, "end"),
        (THIRTY, "numerator"),
    ],
)
def test_records_are_immutable(record: BaseModel, name: str) -> None:
    with pytest.raises(ValidationError, match="frozen"):
        setattr(record, name, getattr(record, name))


@pytest.mark.parametrize("make", CONTRACTS)
@pytest.mark.parametrize("change", [{"schema_version": 2}, {"schema_version": None}, {}])
def test_schema_version_is_explicit(
    make: Callable[[], MediaManifest | ResolvedTimeline], change: dict[str, object]
) -> None:
    contract = make()
    payload = contract.model_dump(exclude={"schema_version"})
    with pytest.raises(ValidationError):
        type(contract).model_validate(payload | change)


def test_evidence_and_decisions_stay_separate() -> None:
    shared = set(MediaManifest.model_fields) & set(ResolvedTimeline.model_fields)
    assert shared == {"schema_version"}


# --- MediaManifest ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "digest", ["", "a" * 63, "a" * 65, "A" * 64, "g" * 64, "a" * 64 + "\n", "sha256:" + "a" * 64]
)
def test_digest_must_be_lowercase_sha256(digest: str) -> None:
    with pytest.raises(ValidationError):
        AssetIdentity(digest=digest, uri="file:///m.mov")


@pytest.mark.parametrize("uri", ["", "master.mov", "/abs/master.mov", "file:"])
def test_asset_reference_must_be_a_uri(uri: str) -> None:
    with pytest.raises(ValidationError):
        AssetIdentity(digest=MASTER, uri=uri)


@pytest.mark.parametrize(
    "change",
    [
        {"frame_count": 0},
        {"stream_index": -1},
        {"source_timecode": "1:00:00:00"},
        {"cadence": "UNKNOWN"},
        {"frame_rate": {"numerator": 60, "denominator": 2}},
    ],
)
def test_invalid_video_evidence_is_rejected(change: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        VideoStream.model_validate(make_manifest().video.model_dump() | change)


@pytest.mark.parametrize("cadence", list(Cadence))
def test_manifest_records_every_cadence_classification(cadence: Cadence) -> None:
    video = make_manifest().video.model_dump() | {"cadence": cadence}
    assert VideoStream.model_validate(video).cadence is cadence


def test_manifest_records_a_silent_recording_explicitly() -> None:
    payload = make_manifest().model_dump()
    silent = MediaManifest.model_validate(payload | {"audio_streams": ()})
    assert MediaManifest.model_validate_json(silent.model_dump_json()) == silent
    del payload["audio_streams"]
    with pytest.raises(ValidationError, match="missing"):
        MediaManifest.model_validate(payload)


def test_stream_indexes_are_unique() -> None:
    payload = make_manifest().model_dump()
    stream = payload["audio_streams"][0]
    for streams in ((stream, stream), (stream | {"stream_index": 0},)):
        with pytest.raises(ValidationError, match="stream indexes"):
            MediaManifest.model_validate(payload | {"audio_streams": streams})


def test_channel_diagnostics_apply_only_to_stereo() -> None:
    payload = make_manifest().audio_streams[0].model_dump() | {"channels": 1}
    with pytest.raises(ValidationError, match="stereo"):
        AudioStream.model_validate(payload)
    assert AudioStream.model_validate(payload | {"diagnostics": None}).diagnostics is None


@pytest.mark.parametrize(
    "change",
    [
        {"correlation": 1.01},
        {"correlation": float("nan")},
        {"left_rms": -0.1},
        {"right_rms": float("inf")},
        {"left_active_fraction": 1.5},
        {"windows_sampled": 0},
    ],
)
def test_invalid_channel_measurements_are_rejected(change: dict[str, object]) -> None:
    diagnostics = make_manifest().audio_streams[0].diagnostics
    assert diagnostics is not None
    with pytest.raises(ValidationError):
        ChannelDiagnostics.model_validate(diagnostics.model_dump() | change)


@pytest.mark.parametrize(
    "change",
    [{"frame_count": 1799}, {"frame_rate": FrameRate(numerator=24, denominator=1)}],
)
def test_proxy_must_match_master_frames(change: dict[str, object]) -> None:
    payload = make_manifest().model_dump()
    with pytest.raises(ValidationError, match="proxy"):
        MediaManifest.model_validate(payload | {"proxy": payload["proxy"] | change})


@pytest.mark.parametrize("field", ["proxy", "conform_source"])
def test_mapped_assets_are_distinct_from_the_master(field: str) -> None:
    payload = make_manifest().model_dump()
    mapped = payload["proxy"] | {"digest": MASTER}
    with pytest.raises(ValidationError, match="distinct"):
        MediaManifest.model_validate(payload | {field: mapped})


def test_conform_source_may_differ_in_rate_and_length() -> None:
    payload = make_manifest().model_dump()
    source = payload["proxy"] | {
        "frame_rate": FrameRate(numerator=30000, denominator=1001),
        "frame_count": 1790,
    }
    manifest = MediaManifest.model_validate(payload | {"conform_source": source})
    assert manifest.conform_source is not None


# --- ResolvedTimeline ------------------------------------------------------------------------


def rebuild(**changes: object) -> ResolvedTimeline:
    return ResolvedTimeline.model_validate(make_timeline().model_dump() | changes)


def cut(*sources: tuple[int, int], hook: bool = False) -> tuple[ResolvedClip, ...]:
    clips: list[ResolvedClip] = []
    position = 0
    for index, (start, end) in enumerate(sources):
        role = SelectionRole.HOOK if hook and index == 0 else SelectionRole.BODY
        record = span(position, position + end - start)
        clips.append(
            ResolvedClip(selection_id="s", role=role, source=span(start, end), record=record)
        )
        position = record.end
    return tuple(clips)


def test_reference_sequence_has_360_frames() -> None:
    assert make_timeline().frame_count == 360


def test_clip_durations_must_match() -> None:
    with pytest.raises(ValidationError, match="duration"):
        ResolvedClip(
            selection_id="A", role=SelectionRole.BODY, source=span(0, 10), record=span(0, 11)
        )


@pytest.mark.parametrize("selection_id", ["", " ", "a b"])
def test_identifiers_cannot_be_blank(selection_id: str) -> None:
    with pytest.raises(ValidationError):
        ResolvedClip(
            selection_id=selection_id,
            role=SelectionRole.BODY,
            source=span(0, 10),
            record=span(0, 10),
        )


def test_timeline_requires_a_clip() -> None:
    with pytest.raises(ValidationError):
        rebuild(clips=(), audio_transitions=(), markers=())


@pytest.mark.parametrize("offset", [1, -1])
def test_records_must_be_contiguous_from_zero(offset: int) -> None:
    first, second = cut((0, 10), (20, 30))
    moved = second.model_copy(update={"record": second.record.shift(offset)})
    with pytest.raises(ValidationError, match="contiguous"):
        rebuild(clips=(first, moved), audio_transitions=(), markers=())
    late = first.model_copy(update={"record": first.record.shift(1)})
    with pytest.raises(ValidationError, match="contiguous"):
        rebuild(clips=(late,), audio_transitions=(), markers=())


def test_body_sources_are_chronological_and_disjoint() -> None:
    rebuild(clips=cut((0, 10), (10, 20)), audio_transitions=(), markers=())
    for sources in (((20, 30), (0, 10)), ((0, 10), (9, 20)), ((0, 10), (0, 10))):
        with pytest.raises(ValidationError, match="chronological"):
            rebuild(clips=cut(*sources), audio_transitions=(), markers=())


@pytest.mark.parametrize("frames", [300, 450, 600])
def test_leading_hook_may_repeat_body_material(frames: int) -> None:
    clips = cut((1000, 1000 + frames), (0, 5000), hook=True)
    timeline = rebuild(clips=clips, audio_transitions=(), markers=())
    assert timeline.frame_count == 5000 + frames


@pytest.mark.parametrize("frames", [299, 601])
def test_hook_must_run_10_to_20_seconds(frames: int) -> None:
    with pytest.raises(ValidationError, match="10-20 seconds"):
        rebuild(
            clips=cut((1000, 1000 + frames), (0, 5000), hook=True),
            audio_transitions=(),
            markers=(),
        )


def test_hook_limits_are_exact_at_fractional_rates() -> None:
    # 10 s is 239.76 frames and 20 s is 479.52 frames at 24000/1001.
    rate = FrameRate(numerator=24000, denominator=1001)
    for frames, valid in ((239, False), (240, True), (479, True), (480, False)):
        changes: dict[str, object] = {
            "frame_rate": rate,
            "clips": cut((0, frames), (0, 5000), hook=True),
            "audio_transitions": (),
            "markers": (),
        }
        if valid:
            rebuild(**changes)
        else:
            with pytest.raises(ValidationError, match="10-20 seconds"):
                rebuild(**changes)


def test_only_one_leading_hook_before_a_body() -> None:
    hook, body = cut((1000, 1300), (0, 300), hook=True)
    late_hook = body.model_copy(update={"role": SelectionRole.HOOK})
    leading_body = hook.model_copy(update={"role": SelectionRole.BODY})
    for clips in ((hook,), (hook, late_hook), (leading_body, late_hook)):
        with pytest.raises(ValidationError, match="hook"):
            rebuild(clips=clips, audio_transitions=(), markers=())


def test_transition_offsets_cannot_both_be_zero() -> None:
    with pytest.raises(ValidationError, match="hard cut"):
        AudioTransition(join_index=0, in_offset=0, out_offset=0)


@pytest.mark.parametrize("joins", [(2,), (0, 0), (1, 0)])
def test_transitions_name_existing_joins_once_in_order(joins: tuple[int, ...]) -> None:
    transitions = tuple(AudioTransition(join_index=j, in_offset=1, out_offset=1) for j in joins)
    with pytest.raises(ValidationError, match="join"):
        rebuild(audio_transitions=transitions)


def test_incoming_pre_roll_must_exist_in_the_source() -> None:
    clips = cut((1000, 1300), (1, 400), hook=True)
    ok = AudioTransition(join_index=0, in_offset=1, out_offset=1)
    rebuild(clips=clips, audio_transitions=(ok,), markers=())
    with pytest.raises(ValidationError, match="pre-roll"):
        rebuild(
            clips=clips,
            audio_transitions=(ok.model_copy(update={"in_offset": 2}),),
            markers=(),
        )


def test_transitions_must_fit_and_not_overlap_on_a_short_clip() -> None:
    clips = cut((10, 20), (30, 33), (40, 50))
    first = AudioTransition(join_index=0, in_offset=1, out_offset=2)
    second = AudioTransition(join_index=1, in_offset=1, out_offset=1)
    rebuild(clips=clips, audio_transitions=(first, second), markers=())
    wider = second.model_copy(update={"in_offset": 2})
    with pytest.raises(ValidationError, match="fit"):
        rebuild(clips=clips, audio_transitions=(first, wider), markers=())
    with pytest.raises(ValidationError, match="fit"):
        rebuild(
            clips=clips,
            audio_transitions=(first.model_copy(update={"in_offset": 11}),),
            markers=(),
        )


@pytest.mark.parametrize(
    ("frame", "duration", "valid"),
    [(0, 0, True), (359, 0, True), (359, 1, True), (360, 0, False), (359, 2, False)],
)
def test_markers_stay_within_the_record(frame: int, duration: int, valid: bool) -> None:
    marker = TimelineMarker(
        type=MarkerType.AUDIO, record_frame=frame, duration=duration, instruction="Listen"
    )
    if valid:
        assert rebuild(markers=(marker,)).markers == (marker,)
    else:
        with pytest.raises(ValidationError, match="marker"):
            rebuild(markers=(marker,))


@pytest.mark.parametrize("instruction", ["", "  \n"])
def test_marker_instruction_is_readable(instruction: str) -> None:
    with pytest.raises(ValidationError):
        TimelineMarker(type=MarkerType.REVIEW, record_frame=0, duration=0, instruction=instruction)


def test_provenance_pins_the_manifest_and_optional_reviewed_artifacts() -> None:
    assert make_timeline().provenance.plan_digest is None
    Provenance(manifest_digest=MANIFEST, plan_digest=OTHER, critique_digest=MASTER)
    with pytest.raises(ValidationError):
        Provenance.model_validate({"plan_digest": OTHER})


# --- Generated round trips -------------------------------------------------------------------

counts = st.integers(min_value=1, max_value=2**70)
ticks = st.integers(min_value=-(2**70), max_value=2**70)
digests = st.text(alphabet="0123456789abcdef", min_size=64, max_size=64)
ratios = st.builds(Rational.from_ratio, counts, counts)
frame_rates = st.builds(FrameRate.from_ratio, counts, counts)
unit = st.floats(min_value=0, max_value=1)
diagnostics = st.builds(
    ChannelDiagnostics,
    layout=st.sampled_from(ChannelLayout),
    windows_sampled=counts,
    correlation=st.none() | st.floats(min_value=-1, max_value=1),
    left_rms=st.floats(min_value=0, allow_infinity=False),
    right_rms=st.floats(min_value=0, allow_infinity=False),
    left_active_fraction=unit,
    right_active_fraction=unit,
)


@st.composite
def manifests(draw: st.DrawFn) -> MediaManifest:
    master, proxy, source = draw(st.lists(digests, min_size=3, max_size=3, unique=True))
    rate, frame_count = draw(frame_rates), draw(counts)
    mapped = st.builds(
        MappedAsset,
        digest=st.just(source),
        frame_rate=frame_rates,
        time_base=ratios,
        start_pts=ticks,
        frame_count=counts,
    )
    proxies = st.builds(
        MappedAsset,
        digest=st.just(proxy),
        frame_rate=st.just(rate),
        time_base=ratios,
        start_pts=ticks,
        frame_count=st.just(frame_count),
    )
    geometry = DisplayGeometry.from_encoded(
        draw(counts),
        draw(counts),
        Rational.from_ratio(draw(st.integers(1, 9)), 1),
        draw(st.sampled_from((0, 90, 180, 270))),
    )
    return MediaManifest(
        schema_version=1,
        asset=AssetIdentity(digest=master, uri="file:///" + draw(st.text())),
        video=VideoStream(
            stream_index=0,
            geometry=geometry,
            frame_rate=rate,
            time_base=draw(ratios),
            start_pts=draw(ticks),
            frame_count=frame_count,
            cadence=draw(st.sampled_from(Cadence)),
            source_timecode=draw(st.none() | st.just("00:59:59;29")),
        ),
        audio_streams=tuple(
            AudioStream(
                stream_index=index,
                sample_rate=draw(counts),
                channels=2,
                time_base=draw(ratios),
                start_pts=draw(ticks),
                diagnostics=draw(st.none() | diagnostics),
            )
            for index in range(1, draw(st.integers(0, 3)) + 1)
        ),
        conform_source=draw(st.none() | mapped),
        proxy=draw(st.none() | proxies),
    )


@st.composite
def timelines(draw: st.DrawFn) -> ResolvedTimeline:
    sources: list[tuple[int, int]] = []
    position = 2
    for gap, length in draw(
        st.lists(st.tuples(st.integers(0, 10**6), st.integers(4, 10**6)), min_size=1, max_size=8)
    ):
        sources.append((position + gap, position + gap + length))
        position = sources[-1][1]
    hook = draw(st.booleans())
    if hook:
        start = draw(st.integers(2, 10**6))
        sources.insert(0, (start, start + draw(st.integers(300, 600))))
    clips = cut(*sources, hook=hook)
    offsets = st.sampled_from([(1, 1), (1, 2), (2, 2)])
    joins = draw(st.sets(st.integers(0, len(clips) - 2))) if len(clips) > 1 else set()
    total = clips[-1].record.end
    markers = []
    for frame in draw(st.lists(st.integers(0, total - 1), max_size=4)):
        markers.append(
            TimelineMarker(
                type=draw(st.sampled_from(MarkerType)),
                record_frame=frame,
                duration=draw(st.integers(0, total - frame)),
                instruction="!" + draw(st.text()),
            )
        )
    return ResolvedTimeline(
        schema_version=1,
        timeline_id="t",
        master_digest=draw(digests),
        frame_rate=THIRTY,
        clips=clips,
        audio_transitions=tuple(
            AudioTransition(join_index=join, in_offset=pre, out_offset=post)
            for join in sorted(joins)
            for pre, post in [draw(offsets)]
        ),
        markers=tuple(markers),
        provenance=Provenance(
            manifest_digest=draw(digests),
            plan_digest=draw(st.none() | digests),
            critique_digest=draw(st.none() | digests),
        ),
    )


@given(manifests())
def test_manifest_round_trip_fidelity(manifest: MediaManifest) -> None:
    text = manifest.model_dump_json()
    restored = MediaManifest.model_validate_json(text)
    assert restored == manifest
    assert restored.model_dump_json() == text


@given(timelines())
def test_timeline_round_trip_fidelity_and_conservation(timeline: ResolvedTimeline) -> None:
    text = timeline.model_dump_json()
    restored = ResolvedTimeline.model_validate_json(text)
    assert restored == timeline
    assert restored.model_dump_json() == text
    assert restored.frame_count == sum(clip.source.duration for clip in timeline.clips)
