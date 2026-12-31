"""The independent verifier accepts compiled timelines and catches single defects on disk."""

import ast
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

import cutc.verify
from cutc.compiler import compile_timeline, write_timeline
from cutc.models import (
    Cadence,
    FrameRate,
    MarkerPlacement,
    MediaManifest,
    ResolvedTimeline,
)
from cutc.verify import FindingCode as Code
from cutc.verify import VerificationReport, verify_timeline
from tests.fixtures.synthetic_media import RATES, SOURCE_TIMECODE
from tests.unit.test_compiler import (
    MARKERS,
    OTHER,
    STACK,
    TRACK,
    by_rate,
    dissolve,
    make_manifest,
    make_timeline,
    sequences,
)

FILM = RATES[2]
ORIGIN = 86_400
Document = dict[str, Any]
Mutation = Callable[[Document], object]


@pytest.fixture
def master(tmp_path: Path) -> Path:
    path = tmp_path / "master é 1.mov"
    path.write_bytes(b"media")
    return path


def compiled(
    path: Path,
    timeline: ResolvedTimeline,
    manifest: MediaManifest,
    placement: MarkerPlacement = STACK,
) -> Path:
    write_timeline(compile_timeline(timeline, manifest, marker_placement=placement), path)
    return path


def codes(report: VerificationReport) -> set[Code]:
    return {finding.code for finding in report.findings}


# --- Valid files -----------------------------------------------------------------------------


@by_rate
@pytest.mark.parametrize("timecode", [None, SOURCE_TIMECODE, "01:02:03:04"])
@pytest.mark.parametrize("placement", MarkerPlacement)
def test_compiled_files_pass(
    tmp_path: Path, master: Path, rate: FrameRate, timecode: str | None, placement: MarkerPlacement
) -> None:
    timeline = make_timeline(
        rate,
        sources=((1101, 1401), (11, 101), (301, 451), (1101, 1221)),
        hook=True,
        transitions=(dissolve(0, 1, 1), dissolve(1, 1, 2), dissolve(2, 2, 2)),
        markers=MARKERS,
    )
    manifest = make_manifest(rate, timecode=timecode, uri=master.as_uri())
    path = compiled(tmp_path / "cut.otio", timeline, manifest, placement)
    report = verify_timeline(path, timeline, manifest, marker_placement=placement)
    assert report.findings == ()
    assert report.passed
    assert (report.media_checked, report.media_digest_checked) == (True, False)


@given(pair=sequences(), placement=st.sampled_from(MarkerPlacement))
def test_every_legal_sequence_passes(
    tmp_path_factory: pytest.TempPathFactory,
    pair: tuple[ResolvedTimeline, MediaManifest],
    placement: MarkerPlacement,
) -> None:
    path = compiled(tmp_path_factory.getbasetemp() / "property.otio", *pair, placement)
    report = verify_timeline(path, *pair, marker_placement=placement, check_media=False)
    assert report.findings == ()


# --- One defect at a time --------------------------------------------------------------------


def track(document: Document, index: int) -> Any:
    return document["tracks"]["children"][index]


def item(document: Document, track_index: int, index: int) -> Any:
    return track(document, track_index)["children"][index]


def reference(clip: Any) -> Any:
    return clip["media_references"]["DEFAULT_MEDIA"]


def nudge(time: Any, frames: float) -> None:
    time["value"] += frames


def on_both(document: Document, change: Callable[[Any], object]) -> None:
    """Apply a change to clip s2 on V1 and A1, so that the pair still agrees."""
    change(item(document, 0, 2))
    change(item(document, 1, 3))


def every_rate(document: Any, rate: float) -> None:
    if isinstance(document, dict):
        if document.get("OTIO_SCHEMA") == "RationalTime.1":
            document["rate"] = rate
        for child in document.values():
            every_rate(child, rate)
    elif isinstance(document, list):
        for child in document:
            every_rate(child, rate)


def drop_origin(document: Document) -> None:
    """Address media from zero, as if the source timecode had been ignored."""
    for index in (0, 1):
        for child in track(document, index)["children"]:
            if child["OTIO_SCHEMA"] == "Clip.2":
                nudge(child["source_range"]["start_time"], -ORIGIN)
                nudge(reference(child)["available_range"]["start_time"], -ORIGIN)


def insert_gap(document: Document) -> None:
    clip = item(document, 0, 1)
    gap = {key: clip[key] for key in ("metadata", "effects", "markers", "enabled")}
    gap |= {"OTIO_SCHEMA": "Gap.1", "name": "", "source_range": clip["source_range"]}
    track(document, 0)["children"].insert(1, gap)


def move_marker(document: Document) -> None:
    item(document, 0, 0)["markers"].append(document["tracks"]["markers"].pop())


def move_markers_to_track(document: Document) -> None:
    track(document, 0)["markers"] = document["tracks"]["markers"]
    document["tracks"]["markers"] = []


def nest_track(document: Document) -> None:
    track(document, 0)["children"][0] = {
        **document["tracks"],
        "markers": [],
        "children": [],
    }


WARP = {
    "OTIO_SCHEMA": "LinearTimeWarp.1",
    "metadata": {},
    "name": "",
    "effect_name": "LinearTimeWarp",
    "enabled": True,
    "time_scalar": 1.0,
}

# The document holds clips s0, s1, s2 on V1 and s0, dissolve, s1, s2 on A1.
MUTATIONS: dict[str, tuple[Mutation, set[Code]]] = {
    # Rates and frame values
    "one rounded rate": (
        lambda d: item(d, 0, 0)["source_range"]["start_time"].update(rate=23.976),
        {Code.RATE_MISMATCH},
    ),
    "24 for 24000/1001": (lambda d: every_rate(d, 24.0), {Code.RATE_MISMATCH}),
    "provenance rate": (
        lambda d: d["metadata"]["cutc"]["frame_rate"].update(numerator=24, denominator=1),
        {Code.PROVENANCE_MISMATCH},
    ),
    "provenance type": (
        lambda d: d["metadata"]["cutc"]["frame_rate"].update(numerator=24000.0),
        {Code.PROVENANCE_MISMATCH},
    ),
    "fractional frame": (
        lambda d: on_both(d, lambda c: nudge(c["source_range"]["start_time"], 0.5)),
        {Code.NON_INTEGER_FRAME},
    ),
    "nonzero global start": (
        lambda d: nudge(d["global_start_time"], 1),
        {Code.GLOBAL_START_MISMATCH},
    ),
    "absent global start": (
        lambda d: d.update(global_start_time=None),
        {Code.MALFORMED_OTIO},
    ),
    # Clip geometry
    "shifted clip": (
        lambda d: on_both(d, lambda c: nudge(c["source_range"]["start_time"], 1)),
        {Code.SOURCE_RANGE_MISMATCH},
    ),
    "desynchronized audio": (
        lambda d: nudge(item(d, 1, 3)["source_range"]["start_time"], 1),
        {Code.SOURCE_RANGE_MISMATCH, Code.AV_MISMATCH},
    ),
    "longer last clip": (
        lambda d: on_both(d, lambda c: nudge(c["source_range"]["duration"], 1)),
        {Code.SOURCE_RANGE_MISMATCH, Code.RECORD_RANGE_MISMATCH, Code.DURATION_MISMATCH},
    ),
    "source past the master": (
        lambda d: on_both(d, lambda c: nudge(c["source_range"]["start_time"], 1000)),
        {Code.SOURCE_RANGE_MISMATCH, Code.SOURCE_OUT_OF_BOUNDS},
    ),
    "swapped clips": (
        lambda d: track(d, 0)["children"].reverse(),
        {
            Code.CLIP_ID_MISMATCH,
            Code.SOURCE_RANGE_MISMATCH,
            Code.RECORD_RANGE_MISMATCH,
            Code.PROVENANCE_MISMATCH,
            Code.AV_MISMATCH,
        },
    ),
    "dropped last clip": (
        lambda d: track(d, 0)["children"].pop(),
        {Code.CLIP_COUNT_MISMATCH, Code.DURATION_MISMATCH},
    ),
    "gap": (insert_gap, {Code.RECORD_GAP}),
    "renamed clip": (
        lambda d: on_both(d, lambda c: c.update(name="other")),
        {Code.CLIP_ID_MISMATCH},
    ),
    "clip provenance": (
        lambda d: item(d, 0, 0)["metadata"]["cutc"].update(role="HOOK"),
        {Code.PROVENANCE_MISMATCH},
    ),
    # Media
    "ignored source timecode": (
        drop_origin,
        {
            Code.SOURCE_RANGE_MISMATCH,
            Code.SOURCE_OUT_OF_BOUNDS,
            Code.AVAILABLE_RANGE_MISMATCH,
            Code.TRANSITION_HANDLE_OUT_OF_BOUNDS,
        },
    ),
    "available range origin": (
        lambda d: on_both(d, lambda c: nudge(reference(c)["available_range"]["start_time"], 1)),
        {Code.AVAILABLE_RANGE_MISMATCH},
    ),
    "available range length": (
        lambda d: on_both(d, lambda c: nudge(reference(c)["available_range"]["duration"], -1)),
        {Code.AVAILABLE_RANGE_MISMATCH},
    ),
    "missing media": (
        lambda d: on_both(d, lambda c: reference(c).update(target_url="file:///none/gone.mov")),
        {Code.MEDIA_URL_MISMATCH, Code.MEDIA_NOT_READABLE},
    ),
    "asset digest": (
        lambda d: on_both(d, lambda c: reference(c)["metadata"]["cutc"].update(asset_digest=OTHER)),
        {Code.PROVENANCE_MISMATCH},
    ),
    "second media reference": (
        lambda d: on_both(
            d, lambda c: c["media_references"].update(proxy=c["media_references"]["DEFAULT_MEDIA"])
        ),
        {Code.MALFORMED_OTIO},
    ),
    # Transitions
    "dissolve on V1": (
        lambda d: track(d, 0)["children"].insert(1, item(d, 1, 1)),
        {Code.VIDEO_TRANSITION},
    ),
    "handle past the master": (
        lambda d: nudge(item(d, 1, 1)["out_offset"], 1400),
        {Code.TRANSITION_OFFSET_MISMATCH, Code.TRANSITION_HANDLE_OUT_OF_BOUNDS},
    ),
    "handle before the master": (
        lambda d: nudge(item(d, 1, 1)["in_offset"], 301),
        {Code.TRANSITION_OFFSET_MISMATCH, Code.TRANSITION_HANDLE_OUT_OF_BOUNDS},
    ),
    "offset by one": (
        lambda d: nudge(item(d, 1, 1)["in_offset"], 1),
        {Code.TRANSITION_OFFSET_MISMATCH},
    ),
    "custom transition": (
        lambda d: item(d, 1, 1).update(transition_type="Custom_Transition"),
        {Code.TRANSITION_TYPE_MISMATCH},
    ),
    "removed transition": (
        lambda d: track(d, 1)["children"].pop(1),
        {Code.MISSING_TRANSITION},
    ),
    "unapproved transition": (
        lambda d: track(d, 1)["children"].insert(3, item(d, 1, 1)),
        {Code.UNEXPECTED_TRANSITION},
    ),
    "leading transition": (
        lambda d: track(d, 1)["children"].insert(0, item(d, 1, 1)),
        {Code.UNEXPECTED_TRANSITION},
    ),
    # Markers
    "marker on a clip": (move_marker, {Code.CLIP_MARKER, Code.MARKER_COUNT_MISMATCH}),
    "markers on the wrong owner": (
        move_markers_to_track,
        {Code.MARKER_PLACEMENT_MISMATCH, Code.MARKER_COUNT_MISMATCH},
    ),
    "moved marker": (
        lambda d: nudge(d["tracks"]["markers"][1]["marked_range"]["start_time"], 1),
        {Code.MARKER_RANGE_MISMATCH},
    ),
    "shortened marker": (
        lambda d: nudge(d["tracks"]["markers"][3]["marked_range"]["duration"], -1),
        {Code.MARKER_RANGE_MISMATCH},
    ),
    "marker without its instruction": (
        lambda d: d["tracks"]["markers"][0].update(name="REVIEW"),
        {Code.MARKER_NAME_MISMATCH},
    ),
    # Portability
    "time warp": (
        lambda d: item(d, 0, 0)["effects"].append(WARP),
        {Code.UNSUPPORTED_EFFECT},
    ),
    "track effect": (
        lambda d: track(d, 1)["effects"].append(WARP),
        {Code.UNSUPPORTED_EFFECT},
    ),
    "vendor metadata": (
        lambda d: item(d, 0, 0)["metadata"].update(Resolve_OTIO={"Zoom": 2}),
        {Code.FOREIGN_METADATA},
    ),
    "vendor field": (
        lambda d: item(d, 0, 0).update(transform={"scale": 2}),
        {Code.UNSUPPORTED_FIELD},
    ),
    "disabled clip": (
        lambda d: item(d, 0, 0).update(enabled=False),
        {Code.DISABLED_ITEM},
    ),
    "trimmed track": (
        lambda d: track(d, 0).update(source_range=item(d, 0, 0)["source_range"]),
        {Code.UNEXPECTED_TRIM},
    ),
    "nested stack": (
        nest_track,
        {
            Code.UNEXPECTED_ITEM,
            Code.CLIP_COUNT_MISMATCH,
            Code.CLIP_ID_MISMATCH,
            Code.SOURCE_RANGE_MISMATCH,
            Code.PROVENANCE_MISMATCH,
            Code.AV_MISMATCH,
        },
    ),
    "track kind": (
        lambda d: track(d, 1).update(kind="Subtitle"),
        {Code.TRACK_LAYOUT_MISMATCH, Code.VIDEO_TRANSITION},
    ),
    "third track": (
        lambda d: d["tracks"]["children"].append({**track(d, 1), "name": "A2"}),
        {Code.TRACK_LAYOUT_MISMATCH},
    ),
    "renamed timeline": (
        lambda d: d.update(name="other"),
        {Code.TIMELINE_ID_MISMATCH},
    ),
}


@pytest.mark.parametrize("name", MUTATIONS)
def test_each_defect_is_caught(tmp_path: Path, master: Path, name: str) -> None:
    timeline = make_timeline(FILM, transitions=(dissolve(0, 1, 1),), markers=MARKERS)
    manifest = make_manifest(FILM, timecode=SOURCE_TIMECODE, uri=master.as_uri())
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    assert verify_timeline(path, timeline, manifest, marker_placement=STACK).passed

    mutate, expected = MUTATIONS[name]
    document = json.loads(path.read_text(encoding="utf-8"))
    mutate(document)
    path.write_text(json.dumps(document), encoding="utf-8")
    report = verify_timeline(path, timeline, manifest, marker_placement=STACK)
    assert not report.passed
    assert codes(report) == expected
    assert all(finding.message and finding.location for finding in report.findings)


def test_findings_name_the_exact_place(tmp_path: Path) -> None:
    timeline, manifest = make_timeline(), make_manifest()
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    document = json.loads(path.read_text(encoding="utf-8"))
    nudge(item(document, 1, 1)["source_range"]["start_time"], 1)
    path.write_text(json.dumps(document), encoding="utf-8")
    report = verify_timeline(path, timeline, manifest, marker_placement=STACK, check_media=False)
    assert report.model_dump(mode="json")["findings"][0] == {
        "code": "SOURCE_RANGE_MISMATCH",
        "message": "expected [301, 451), found [302, 452)",
        "location": "tracks.children[1].children[1].source_range",
    }
    assert VerificationReport.model_validate_json(report.model_dump_json()) == report


def test_requested_placement_is_enforced(tmp_path: Path) -> None:
    timeline, manifest = make_timeline(markers=MARKERS), make_manifest()
    for used, requested in ((STACK, TRACK), (TRACK, STACK)):
        path = compiled(tmp_path / "cut.otio", timeline, manifest, used)
        report = verify_timeline(
            path, timeline, manifest, marker_placement=requested, check_media=False
        )
        assert codes(report) == {Code.MARKER_PLACEMENT_MISMATCH, Code.MARKER_COUNT_MISMATCH}


# --- Inputs ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        (make_manifest(audio=False), {Code.MISSING_AUDIO}),
        (make_manifest(cadence=Cadence.VFR), {Code.UNSUPPORTED_CADENCE}),
        (make_manifest(cadence=Cadence.AMBIGUOUS), {Code.UNSUPPORTED_CADENCE}),
        (make_manifest(cadence=Cadence.CFR_JITTER), set()),
        (make_manifest(RATES[1], frame_count=1800), {Code.RATE_MISMATCH}),
        (
            make_manifest(timecode="01:00:00;00"),
            {Code.UNSUPPORTED_TIMECODE, Code.PROVENANCE_MISMATCH},
        ),
        (
            make_manifest(timecode="01:00:00:30"),
            {Code.UNSUPPORTED_TIMECODE, Code.PROVENANCE_MISMATCH},
        ),
        (
            make_manifest(frame_count=1220),
            {Code.AVAILABLE_RANGE_MISMATCH, Code.SOURCE_OUT_OF_BOUNDS},
        ),
    ],
)
def test_unsafe_manifests_are_rejected(
    tmp_path: Path, manifest: MediaManifest, expected: set[Code]
) -> None:
    """The file was compiled from a sound manifest; only the approved evidence differs."""
    timeline = make_timeline()
    path = compiled(tmp_path / "cut.otio", timeline, make_manifest())
    report = verify_timeline(path, timeline, manifest, marker_placement=STACK, check_media=False)
    assert codes(report) == expected


def test_approved_handles_must_fit_the_master(tmp_path: Path) -> None:
    timeline = make_timeline(
        sources=((1000, 1400), (11, 101)), hook=True, transitions=(dissolve(0, 1, 2),)
    )
    path = compiled(tmp_path / "cut.otio", timeline, make_manifest(frame_count=1402))
    for frame_count, expected in (
        (1402, set()),
        (1401, {Code.AVAILABLE_RANGE_MISMATCH, Code.TRANSITION_HANDLE_OUT_OF_BOUNDS}),
    ):
        manifest = make_manifest(frame_count=frame_count)
        report = verify_timeline(
            path, timeline, manifest, marker_placement=STACK, check_media=False
        )
        assert codes(report) == expected


def test_another_master_is_rejected(tmp_path: Path) -> None:
    path = compiled(tmp_path / "cut.otio", make_timeline(), make_manifest())
    report = verify_timeline(
        path,
        make_timeline(digest=OTHER),
        make_manifest(),
        marker_placement=STACK,
        check_media=False,
    )
    assert codes(report) == {Code.MASTER_MISMATCH, Code.PROVENANCE_MISMATCH}


def test_unqualified_rates_are_rejected(tmp_path: Path) -> None:
    rate = FrameRate(numerator=25, denominator=1)
    timeline, manifest = make_timeline(rate), make_manifest(rate)
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    report = verify_timeline(path, timeline, manifest, marker_placement=STACK, check_media=False)
    assert codes(report) == {Code.UNSUPPORTED_RATE}


def test_contracts_are_revalidated(tmp_path: Path) -> None:
    """``model_copy`` skips validation, so an overlapping body can reach the verifier."""
    timeline, manifest = make_timeline(), make_manifest()
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    first, second, third = timeline.clips
    overlap = second.model_copy(update={"source": second.source.shift(-250)})
    broken = timeline.model_copy(update={"clips": (first, overlap, third)})
    report = verify_timeline(path, broken, manifest, marker_placement=STACK, check_media=False)
    assert codes(report) == {Code.INVALID_CONTRACT}
    assert "chronological" in report.findings[0].message


# --- Files -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (b"", {Code.UNREADABLE_OTIO}),
        (b"\xff", {Code.UNREADABLE_OTIO}),
        (b'{"OTIO_SCHEMA": "Timeline.1", "name": NaN}', {Code.UNREADABLE_OTIO}),
        (b'{"name": "a", "name": "b"}', {Code.UNREADABLE_OTIO}),
        (b"[" * 100_000, {Code.UNREADABLE_OTIO}),
        (b'{"OTIO_SCHEMA": "SerializableCollection.1"}', {Code.MALFORMED_OTIO}),
        (b'{"OTIO_SCHEMA": "Timeline.1", "tracks": null}', {Code.MALFORMED_OTIO}),
    ],
    ids=["empty", "not UTF-8", "NaN", "repeated key", "deep", "other schema", "no tracks"],
)
def test_malformed_files_are_findings(tmp_path: Path, content: bytes, expected: set[Code]) -> None:
    path = tmp_path / "cut.otio"
    path.write_bytes(content)
    report = verify_timeline(path, make_timeline(), make_manifest(), marker_placement=STACK)
    assert expected <= codes(report)


def test_absent_file_is_a_finding(tmp_path: Path) -> None:
    report = verify_timeline(
        tmp_path / "cut.otio", make_timeline(), make_manifest(), marker_placement=STACK
    )
    assert codes(report) == {Code.UNREADABLE_OTIO}


def test_any_replaced_value_is_reported_without_raising(tmp_path: Path) -> None:
    """Every value in the document is load-bearing, apart from marker color and comment."""
    timeline = make_timeline(transitions=(dissolve(0, 1, 1),), markers=MARKERS[:1])
    manifest = make_manifest()
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    text = path.read_text(encoding="utf-8")

    def places(node: Any, prefix: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        pairs = list(node.items() if isinstance(node, dict) else enumerate(node))
        found = [(*prefix, key) for key, _ in pairs]
        for key, child in pairs:
            if isinstance(child, dict | list):
                found += places(child, (*prefix, key))
        return found

    # Track names, IDs and coordinates are compared. These carry no timeline meaning.
    ignored = {"color", "comment"}
    survivors = set()
    for place in places(json.loads(text)):
        document = json.loads(text)
        node = document
        for key in place[:-1]:
            node = node[key]
        node[place[-1]] = "\ud800"  # A lone surrogate must not break the report either.
        path.write_text(json.dumps(document), encoding="utf-8")
        report = verify_timeline(
            path, timeline, manifest, marker_placement=STACK, check_media=False
        )
        report.model_dump_json()
        if report.passed:
            survivors.add(place)
    unnamed = {place for place in survivors if place[-1] == "name"}
    assert {place[-1] for place in survivors - unnamed} <= ignored
    # The stack, transitions and media references have no approved name to compare.
    assert all(place[-2] in ("tracks", "DEFAULT_MEDIA", 1) for place in unnamed)


# --- Media -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "uri",
    [
        "https://example.com/master.mov",
        "file://server/share/master.mov",
        "file:///none/gone.mov",
        "file:///etc",
        "file:relative.mov",
        "file:///master%00.mov",
        "file:///master%FF.mov",
        "file:///master.mov#1",
    ],
)
def test_master_must_be_a_readable_local_file(tmp_path: Path, uri: str) -> None:
    timeline, manifest = make_timeline(), make_manifest(uri=uri)
    path = compiled(tmp_path / "cut.otio", timeline, manifest)
    report = verify_timeline(path, timeline, manifest, marker_placement=STACK)
    assert [finding.code for finding in report.findings] == [Code.MEDIA_NOT_READABLE]
    skipped = verify_timeline(path, timeline, manifest, marker_placement=STACK, check_media=False)
    assert skipped.passed
    assert not skipped.media_checked


def test_media_digest_is_checked_on_request(tmp_path: Path, master: Path) -> None:
    digest = hashlib.sha256(master.read_bytes()).hexdigest()
    base = make_manifest(uri=master.as_uri())
    manifest = base.model_copy(update={"asset": base.asset.model_copy(update={"digest": digest})})
    timeline = make_timeline(digest=digest)
    path = compiled(tmp_path / "cut.otio", timeline, manifest)

    def verify(**options: bool) -> VerificationReport:
        return verify_timeline(path, timeline, manifest, marker_placement=STACK, **options)

    report = verify(verify_media_digest=True)
    assert report.passed
    assert report.media_digest_checked

    master.write_bytes(b"replaced")
    assert verify().passed
    assert codes(verify(verify_media_digest=True)) == {Code.MEDIA_DIGEST_MISMATCH}
    with pytest.raises(ValueError, match="requires check_media"):
        verify(check_media=False, verify_media_digest=True)


# --- Independence ----------------------------------------------------------------------------


def test_verifier_does_not_use_the_compiler() -> None:
    tree = ast.parse(Path(cutc.verify.__file__).read_text(encoding="utf-8"))
    imported = {
        name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for name in (
            [alias.name for alias in node.names]
            if isinstance(node, ast.Import)
            else [node.module or "", *(f"{node.module}.{alias.name}" for alias in node.names)]
        )
    }
    assert {name for name in imported if name.startswith("cutc")} == {
        "cutc.models",
        *(name for name in imported if name.startswith("cutc.models.")),
    }
