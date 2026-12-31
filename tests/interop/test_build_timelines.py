"""The qualification builder, run against placeholder masters of the real length."""

import hashlib
import json
from pathlib import Path

import opentimelineio as otio
import pytest

from cutc.models import FrameInterval, MarkerPlacement
from tests.fixtures.interop_timelines import RELINK_PATH, TimelineIndex, frame_timecode
from tests.fixtures.synthetic_media import (
    RATES,
    REFERENCE_CLIPS,
    MasterEntry,
    MediaIndex,
    audio_layout,
    master_specs,
    sync_events,
)
from tests.interop import build_timelines
from tests.interop.build_timelines import INDEX_NAME, BuildError, build, main
from tests.interop.generate_media import INDEX_NAME as MEDIA_INDEX_NAME
from tests.interop.generate_media import render_index


@pytest.fixture
def media_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "media"
    directory.mkdir()
    masters = []
    for spec in master_specs():
        content = spec.id.encode()
        (directory / spec.filename).write_bytes(content)
        masters.append(
            MasterEntry(
                id=spec.id,
                path=spec.filename,
                sha256=hashlib.sha256(content).hexdigest(),
                frame_rate=spec.frame_rate,
                frame_count=spec.frame_count,
                geometry=spec.variant.geometry,
                orientation=spec.variant.geometry.orientation,
                display_matrix=None,
                source_timecode=spec.variant.source_timecode,
                sync_events=sync_events(spec),
                audio=audio_layout(spec),
            )
        )
    index = MediaIndex(
        schema_version=1,
        ffmpeg_version="placeholder",
        reference_clips=REFERENCE_CLIPS,
        masters=tuple(masters),
    )
    (directory / MEDIA_INDEX_NAME).write_text(render_index(index), encoding="utf-8")
    return directory


def test_build_covers_the_qualification_matrix(media_dir: Path, tmp_path: Path) -> None:
    output = tmp_path / "timelines"
    index = build(media_dir, output)
    text = (output / INDEX_NAME).read_text(encoding="utf-8")
    assert TimelineIndex.model_validate_json(text) == index
    assert {path.name for path in output.glob("*.otio")} == {t.path for t in index.timelines}
    by_id = {timeline.id: timeline for timeline in index.timelines}
    assert len(by_id) == len(index.timelines) == 31

    for rate in RATES:
        suffix = f"{rate.numerator}-{rate.denominator}"
        timelines = [timeline for timeline in index.timelines if timeline.frame_rate == rate]
        checks = {check for timeline in timelines for check in timeline.checks}
        # A13 needs the real podcast master; A14 does not depend on the rate.
        assert checks - {"A14"} == {f"A{n:02}" for n in range(1, 16)} - {"A13", "A14"}
        for master, size, origin in (
            ("landscape", (1920, 1080), 0),
            ("landscape-tc", (1920, 1080), 3600 * round(rate.as_fraction())),
            ("portrait", (1080, 1920), 3600 * round(rate.as_fraction())),
            ("portrait-rotated", (1080, 1920), 3600 * round(rate.as_fraction())),
        ):
            reference = by_id[f"reference_{master}_{suffix}"]
            assert (reference.display_width, reference.display_height) == size
            assert reference.source_origin_frame == origin
            assert reference.record_frames == 360
            # DESIGN.md section 10.
            assert {f.record_frame: f.source_frame for f in reference.checkpoints} == {
                **{0: 11, 89: 100, 90: 301},
                **{239: 450, 240: 1101, 359: 1220},
            }
            assert [(f.record_frame, f.source_frame) for f in reference.sync_events] == [
                *((4, 15), (164, 375), (300, 1161))
            ]
        for name, offsets in (("xf2", (1, 1)), ("xf3", (1, 2)), ("xf4", (2, 2))):
            joins = by_id[f"{name}_landscape_{suffix}"].transitions
            assert [(j.cut_record_frame, j.in_offset, j.out_offset) for j in joins] == [
                *((90, *offsets), (240, *offsets))
            ]
        for placement in MarkerPlacement:
            timeline = by_id[f"markers-{placement.lower()}_landscape_{suffix}"]
            assert timeline.marker_placement is placement
            assert [(m.record_frame, m.duration) for m in timeline.markers] == [
                *((0, 0), (89, 0), (90, 0), (120, 30), (240, 0), (359, 0))
            ]
        cold_open = by_id[f"cold-open_landscape_{suffix}"]
        assert cold_open.record_frames == 660
        assert cold_open.clips[0].source == FrameInterval(start=1101, end=1401)

    durations = [
        by_id[f"reference_landscape_{r.numerator}-{r.denominator}"].duration_seconds.as_fraction()
        for r in RATES
    ]
    assert [float(value) for value in durations] == [12.0, 15.0, 15.015]


def test_dissolve_handles_stay_clear_of_excluded_impulses(media_dir: Path, tmp_path: Path) -> None:
    index = build(media_dir, tmp_path / "timelines")
    for timeline in index.timelines:
        for transition in timeline.transitions:
            before = next(c for c in timeline.clips if c.record.end == transition.cut_record_frame)
            after = timeline.clips[timeline.clips.index(before) + 1]
            heard = {
                *range(before.source.end, before.source.end + transition.out_offset),
                *range(after.source.start - transition.in_offset, after.source.start),
            }
            assert not heard & {15, 103, 298, 375, 1161}


def test_relink_case_references_a_real_unicode_copy(media_dir: Path, tmp_path: Path) -> None:
    output = tmp_path / "timelines"
    build(media_dir, output)
    copy = output / RELINK_PATH
    assert copy.read_bytes() == (media_dir / "landscape_30-1.mov").read_bytes()
    timeline = otio.adapters.read_from_file(str(output / "relink_landscape_30-1.otio"))
    url = timeline.tracks[0][0].media_reference.target_url
    assert url == copy.resolve().as_uri()
    assert "%20" in url
    assert "%C3%A9" in url


def test_replaced_media_fails_loudly(
    media_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "timelines"
    arguments = ["--media-dir", str(media_dir), "--output-dir", str(output)]
    assert main(arguments) == 0
    (media_dir / "portrait_24-1.mov").write_bytes(b"replaced")
    assert main(arguments) == 1
    error = capsys.readouterr().err
    assert "reference_portrait_24-1.otio failed verification" in error
    assert "MEDIA_DIGEST_MISMATCH" in error
    assert not (output / INDEX_NAME).exists()


def test_unusable_media_is_reported(media_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(BuildError, match="generate_media"):
        build(tmp_path / "nowhere", tmp_path / "timelines")
    path = media_dir / MEDIA_INDEX_NAME
    document = json.loads(path.read_text(encoding="utf-8"))
    document["masters"] = document["masters"][1:]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(BuildError, match="no master 'landscape_30-1'"):
        build(media_dir, tmp_path / "timelines")


def test_default_output_is_ignored_by_git() -> None:
    root = Path(__file__).resolve().parents[2]
    assert "projects/" in (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert build_timelines.DEFAULT_OUTPUT_DIR.relative_to(root).parts[0] == "projects"


def test_timecode_uses_the_nominal_rate() -> None:
    assert [frame_timecode(359, rate) for rate in RATES] == [
        *("00:00:11:29", "00:00:14:23", "00:00:14:23")
    ]
