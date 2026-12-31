"""Real media through the compiler, onto disk and back through the independent verifier."""

import json
from pathlib import Path

import pytest

from cutc.compiler import compile_timeline, write_timeline
from cutc.models import AudioTransition, FrameInterval, MarkerPlacement, MarkerType, TimelineMarker
from cutc.verify import FindingCode, verify_timeline
from tests.fixtures.interop_timelines import master_manifest, resolved_timeline
from tests.fixtures.synthetic_media import RATES, VARIANTS, MasterSpec
from tests.interop.build_timelines import read_media_index
from tests.interop.generate_media import find_tool, generate, run_tool

SPECS = tuple(
    MasterSpec(variant, rate, 2) for variant, rate in zip(VARIANTS[1:], RATES, strict=True)
)


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("integration") / "short masters é"
    generate(output, SPECS)
    return output


@pytest.mark.parametrize("placement", MarkerPlacement)
@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.id)
def test_written_timeline_verifies_against_real_media(
    media_dir: Path, tmp_path: Path, spec: MasterSpec, placement: MarkerPlacement
) -> None:
    index = read_media_index(media_dir)
    entry = next(master for master in index.masters if master.id == spec.id)
    media = media_dir / entry.path
    manifest = master_manifest(entry, media.as_uri())

    # The index does not record time bases, so check the hand-authored ones against the file.
    probe = [find_tool("ffprobe"), "-v", "error", "-show_entries"]
    streams = json.loads(
        run_tool([*probe, "stream=index,codec_type,time_base", "-of", "json", str(media)])
    )["streams"]
    found = {s["codec_type"]: (s["index"], s["time_base"]) for s in streams}
    video, audio = manifest.video, manifest.audio_streams[0]
    assert found["video"] == (video.stream_index, f"1/{video.time_base.denominator}")
    assert found["audio"] == (audio.stream_index, f"1/{audio.time_base.denominator}")

    timeline = resolved_timeline(
        "short",
        manifest,
        body=(FrameInterval(start=2, end=20), FrameInterval(start=25, end=46)),
        transitions=(AudioTransition(join_index=0, in_offset=1, out_offset=1),),
        markers=(
            TimelineMarker(type=MarkerType.REVIEW, record_frame=18, duration=2, instruction="Join"),
        ),
    )
    path = tmp_path / "short.otio"
    write_timeline(compile_timeline(timeline, manifest, marker_placement=placement), path)

    def verify() -> set[FindingCode]:
        report = verify_timeline(
            path, timeline, manifest, marker_placement=placement, verify_media_digest=True
        )
        return {finding.code for finding in report.findings}

    assert verify() == set()
    document = json.loads(path.read_text(encoding="utf-8"))
    document["tracks"]["children"][1]["children"][0]["source_range"]["start_time"]["value"] += 1
    path.write_text(json.dumps(document), encoding="utf-8")
    assert verify() == {FindingCode.SOURCE_RANGE_MISMATCH, FindingCode.AV_MISMATCH}
