"""Generated masters, observed through FFmpeg rather than trusted from their definitions."""

import hashlib
import json
import struct
from dataclasses import replace
from pathlib import Path

import pytest

from cutc.media import resolve_display_geometry
from cutc.models import Orientation, Rational
from tests.fixtures.synthetic_media import (
    LABEL_HEIGHT,
    RATES,
    VARIANTS,
    MasterEntry,
    MasterSpec,
    MediaIndex,
    label_width,
    render_labels,
)
from tests.interop import generate_media
from tests.interop.generate_media import (
    INDEX_NAME,
    GenerationError,
    check_master,
    encode_command,
    filter_graph,
    find_tool,
    generate,
    main,
    parse_display_matrix,
    probe_master,
    rotate_command,
    run_tool,
)

PLAIN, WITH_TIMECODE, PORTRAIT, ROTATED = VARIANTS
# Every rate and every variant once, rather than the full product. Only one master is long
# enough to reach the excluded event at frame 103; the rest stay short to keep the suite fast.
SPECS = (
    MasterSpec(PLAIN, RATES[0], 2),
    MasterSpec(PORTRAIT, RATES[1], 2),
    MasterSpec(WITH_TIMECODE, RATES[2], 5),
    MasterSpec(ROTATED, RATES[2], 2),
)
ROTATED_SPEC = SPECS[3]


@pytest.fixture(scope="module")
def media_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    output = tmp_path_factory.mktemp("interop") / "media"
    generate(output, SPECS)
    return output


def read_index(media_dir: Path) -> MediaIndex:
    return MediaIndex.model_validate_json((media_dir / INDEX_NAME).read_text(encoding="utf-8"))


def entry_for(media_dir: Path, spec: MasterSpec) -> MasterEntry:
    return next(m for m in read_index(media_dir).masters if m.id == spec.id)


def decode_gray(path: Path, filters: str) -> bytes:
    """Decode the upright picture, letting FFmpeg apply any display matrix."""
    return run_tool(
        [
            *(find_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-map", "0:v"),
            *("-vf", f"{filters},format=gray", "-fps_mode", "passthrough"),
            *("-f", "rawvideo", "-"),
        ]
    )


def assert_frame_numbers(path: Path, spec: MasterSpec) -> None:
    box = generate_media.label_box(spec)
    width = label_width(spec)
    decoded = decode_gray(
        path,
        f"crop={box.width}:{box.height}:{box.x}:{box.y},"
        f"scale={width}:{LABEL_HEIGHT}:flags=neighbor",
    )
    assert bytes(255 if value > 127 else 0 for value in decoded) == render_labels(spec)


def observed_flashes(path: Path) -> list[int]:
    levels = decode_gray(path, "crop=64:64:32:32,scale=1:1:flags=area")
    return [frame for frame, level in enumerate(levels) if level > 200]


def observed_impulses(path: Path) -> list[int]:
    """Sample positions where both channels jump to impulse level."""
    pcm = run_tool(
        [
            *(find_tool("ffmpeg"), "-nostdin", "-v", "error", "-i", str(path), "-map", "0:a"),
            *("-f", "s16le", "-"),
        ]
    )
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    loud = [min(pair) > 20_000 for pair in zip(samples[::2], samples[1::2], strict=True)]
    return [i for i, now in enumerate(loud) if now and not loud[i - 1]]


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.id)
def test_master_matches_its_contract(media_dir: Path, spec: MasterSpec) -> None:
    path = media_dir / spec.filename
    entry = entry_for(media_dir, spec)
    probed = probe_master(find_tool("ffprobe"), path)

    assert probed.frame_rate == entry.frame_rate == spec.frame_rate
    assert probed.frame_count == entry.frame_count == spec.frame_count
    assert probed.source_timecode == entry.source_timecode == spec.variant.source_timecode
    assert (probed.audio_codec, probed.sample_rate, probed.channels) == ("pcm_s16le", 48_000, 2)
    assert probed.geometry == entry.geometry == spec.variant.geometry
    assert entry.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.id)
def test_flashes_and_impulses_align(media_dir: Path, spec: MasterSpec) -> None:
    path = media_dir / spec.filename
    events = entry_for(media_dir, spec).sync_events
    assert observed_flashes(path) == [event.frame for event in events]
    assert observed_impulses(path) == [event.audio_sample for event in events]


@pytest.mark.parametrize("spec", SPECS, ids=lambda s: s.id)
def test_burned_in_numbers_are_zero_based_and_upright(media_dir: Path, spec: MasterSpec) -> None:
    assert_frame_numbers(media_dir / spec.filename, spec)


def test_rotated_master_is_encoded_landscape_with_a_display_matrix(media_dir: Path) -> None:
    entry = entry_for(media_dir, ROTATED_SPEC)
    assert entry.display_matrix is not None
    geometry = resolve_display_geometry(
        1920, 1080, Rational(numerator=1, denominator=1), display_matrix=entry.display_matrix
    )
    assert geometry == entry.geometry
    assert geometry.display_rotation == 90
    assert (geometry.display_width, geometry.display_height) == (1080, 1920)
    assert entry.orientation is Orientation.PORTRAIT


def test_regeneration_is_byte_identical(media_dir: Path, tmp_path: Path) -> None:
    generate(tmp_path, (ROTATED_SPEC,))
    assert entry_for(tmp_path, ROTATED_SPEC) == entry_for(media_dir, ROTATED_SPEC)


def test_index_is_portable_and_leaves_no_staging_files(media_dir: Path) -> None:
    text = (media_dir / INDEX_NAME).read_text(encoding="utf-8")
    assert str(media_dir) not in text
    assert generate_media.render_index(read_index(media_dir)) == text
    masters = json.loads(text)["masters"]
    assert {p.name for p in media_dir.iterdir()} == {INDEX_NAME, *(m["path"] for m in masters)}


def test_contract_mismatch_is_rejected(media_dir: Path) -> None:
    probed = probe_master(find_tool("ffprobe"), media_dir / ROTATED_SPEC.filename)
    check_master(ROTATED_SPEC, probed)
    for changed in (
        replace(probed, frame_count=probed.frame_count - 1),
        replace(probed, source_timecode=None),
        replace(probed, geometry=PLAIN.geometry),
        replace(probed, display_matrix=None),
    ):
        with pytest.raises(GenerationError):
            check_master(ROTATED_SPEC, changed)


def test_commands_carry_exact_rates_and_timecode() -> None:
    paths = (Path("labels.gray"), Path("audio.pcm"), Path("out.mov"))
    command = encode_command("ffmpeg", ROTATED_SPEC, *paths)
    assert command[command.index("-framerate") + 1] == "24000/1001"
    assert command[command.index("-frames:v") + 1] == "48"
    assert command[command.index("-timecode") + 1] == "01:00:00:00"
    assert "-timecode" not in encode_command("ffmpeg", SPECS[0], *paths)
    assert "drawtext" not in filter_graph(ROTATED_SPEC)

    rotate = rotate_command("ffmpeg", ROTATED_SPEC, paths[0], paths[2])
    assert rotate[rotate.index("-display_rotation:v:0") + 1] == "-90"
    assert rotate[rotate.index("-c") + 1] == "copy"


def test_flash_filter_names_every_event() -> None:
    graph = filter_graph(MasterSpec(PLAIN, RATES[0]))
    assert "eq(n,15)+eq(n,103)+eq(n,298)+eq(n,375)+eq(n,1161)+eq(n,1785)" in graph


def test_display_matrix_dump_is_parsed() -> None:
    dump = "\n00000000:   0  65536  0\n00000001:  -65536  0  0\n00000002:  0  0  1073741824\n"
    assert parse_display_matrix(dump) == (0, 65536, 0, -65536, 0, 0, 0, 0, 1073741824)


def test_missing_ffmpeg_is_reported(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert main(["--output-dir", str(tmp_path), "--seconds", "2"]) == 1
    assert "ffmpeg not found on PATH" in capsys.readouterr().err


def test_failed_run_leaves_no_index(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / INDEX_NAME).write_text("stale", encoding="utf-8")

    def fail(*_: object) -> None:
        raise GenerationError("mismatch")

    monkeypatch.setattr(generate_media, "generate_master", fail)
    with pytest.raises(GenerationError, match="mismatch"):
        generate(tmp_path, SPECS[:1])
    assert list(tmp_path.iterdir()) == []
