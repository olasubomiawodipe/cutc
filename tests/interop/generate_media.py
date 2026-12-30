"""Generate and check the Phase 1A synthetic masters.

Run from the repository root::

    python -m tests.interop.generate_media [--output-dir DIR] [--seconds N]

Writes one MOV (H.264, 48 kHz stereo PCM) per master plus ``media_index.json``. The index is
written last, and only after every file has been probed and matches its definition.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from cutc.media import resolve_display_geometry
from cutc.models import DisplayGeometry, FrameRate, Rational
from tests.fixtures.phase1a_media import (
    CHANNELS,
    DEFAULT_SECONDS,
    LABEL_HEIGHT,
    LABEL_SCALE,
    REFERENCE_CLIPS,
    SAMPLE_RATE,
    MasterEntry,
    MasterSpec,
    MediaIndex,
    audio_layout,
    label_width,
    master_specs,
    render_labels,
    render_pcm,
    sync_events,
)

DEFAULT_OUTPUT_DIR = Path(__file__).resolve().parents[2] / "projects" / "phase1a" / "media"
INDEX_NAME = "media_index.json"
TOOL_TIMEOUT_SECONDS = 600


class GenerationError(RuntimeError):
    """A media tool is unusable or a generated file contradicts its definition."""


# --- FFmpeg commands -------------------------------------------------------------------------


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    width: int
    height: int


def label_box(spec: MasterSpec) -> Box:
    """Where the frame number sits in the upright picture."""
    geometry = spec.variant.geometry
    width, height = label_width(spec) * LABEL_SCALE, LABEL_HEIGHT * LABEL_SCALE
    return Box((geometry.display_width - width) // 2, geometry.display_height // 4, width, height)


def filter_graph(spec: MasterSpec) -> str:
    """Compose the upright picture, then turn it into the encoded raster."""
    geometry = spec.variant.geometry
    size = f"{geometry.display_width}x{geometry.display_height}"
    rate = f"{spec.frame_rate.numerator}/{spec.frame_rate.denominator}"
    box = label_box(spec)
    flash = "+".join(f"eq(n,{event.frame})" for event in sync_events(spec))
    # Only quarter-turn metadata is used: undo the clockwise turn a player will apply.
    turn = {0: "", 90: "transpose=cclock,"}[geometry.display_rotation]
    return ";".join(
        (
            # The edge border makes any cropping visible.
            f"color=c=0x404040:s={size}:r={rate},format=yuv420p,"
            "drawbox=x=0:y=0:w=iw:h=ih:color=0xC0C0C0:t=8[base]",
            f"color=c=0xA0A0A0:s=64x160:r={rate},format=yuv420p[bar]",
            f"[0:v]scale={box.width}:{box.height}:flags=neighbor,format=yuv420p[label]",
            "[base][bar]overlay=x='mod(n*8,W)':y=H*3/4:eval=frame,"
            f"drawbox=x=0:y=0:w=iw:h=ih:color=white:t=fill:enable='{flash}'[scene]",
            f"[scene][label]overlay=x={box.x}:y={box.y}:shortest=1,{turn}setsar=1,"
            "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709[v]",
        )
    )


def _container_options(spec: MasterSpec) -> list[str]:
    timecode = spec.variant.source_timecode
    return [
        *("-map_metadata", "-1", "-fflags", "+bitexact"),
        *(["-timecode", timecode] if timecode else []),
        *("-f", "mov"),
    ]


def encode_command(
    ffmpeg: str, spec: MasterSpec, labels: Path, pcm: Path, output: Path
) -> list[str]:
    rate = f"{spec.frame_rate.numerator}/{spec.frame_rate.denominator}"
    return [
        *(ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"),
        *("-f", "rawvideo", "-pixel_format", "gray"),
        *("-video_size", f"{label_width(spec)}x{LABEL_HEIGHT}", "-framerate", rate),
        *("-i", str(labels)),
        *("-f", "s16le", "-ar", str(SAMPLE_RATE), "-ac", str(CHANNELS), "-i", str(pcm)),
        *("-filter_complex", filter_graph(spec), "-map", "[v]", "-map", "1:a"),
        *("-frames:v", str(spec.frame_count)),
        # A fixed thread count keeps x264 output independent of the host's core count.
        *("-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-threads", "4"),
        *("-bf", "0", "-g", "24", "-pix_fmt", "yuv420p", "-flags:v", "+bitexact"),
        *("-color_range", "tv", "-colorspace", "bt709"),
        *("-color_primaries", "bt709", "-color_trc", "bt709"),
        *("-c:a", "pcm_s16le"),
        *_container_options(spec),
        str(output),
    ]


def rotate_command(ffmpeg: str, spec: MasterSpec, source: Path, output: Path) -> list[str]:
    """Attach a display matrix without re-encoding; FFmpeg's angle is counterclockwise."""
    return [
        *(ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-y"),
        *("-display_rotation:v:0", str(-spec.variant.rotation), "-i", str(source)),
        *("-map", "0:v:0", "-map", "0:a:0", "-c", "copy"),
        *_container_options(spec),
        str(output),
    ]


def find_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise GenerationError(f"{name} not found on PATH; install FFmpeg")
    return path


def run_tool(command: Sequence[str]) -> bytes:
    # FFREPORT would make FFmpeg write a log file into the working directory.
    env = {key: value for key, value in os.environ.items() if key != "FFREPORT"}
    name = Path(command[0]).name
    try:
        result = subprocess.run(
            list(command),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=TOOL_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise GenerationError(f"{name} could not complete ({type(error).__name__})") from error
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()[-2000:]
        raise GenerationError(f"{name} failed with exit status {result.returncode}: {detail}")
    return result.stdout


# --- Probing ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProbedMaster:
    frame_rate: FrameRate
    frame_count: int
    geometry: DisplayGeometry
    display_matrix: tuple[int, ...] | None
    source_timecode: str | None
    audio_codec: str
    sample_rate: int
    channels: int
    audio_samples: int


def _ratio(text: str) -> tuple[int, int]:
    numerator, _, denominator = text.replace(":", "/").partition("/")
    return int(numerator), int(denominator)


def parse_display_matrix(text: str) -> tuple[int, ...]:
    """Read ffprobe's dump: three lines of ``offset: a b u``."""
    rows = [line.partition(":")[2] for line in text.strip().splitlines()]
    return tuple(int(value) for row in rows for value in row.split())


def _single(streams: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    matches = [stream for stream in streams if stream["codec_type"] == kind]
    if len(matches) != 1:
        raise GenerationError(f"expected one {kind} stream, found {len(matches)}")
    return matches[0]


def probe_master(ffprobe: str, path: Path) -> ProbedMaster:
    """Read a master's evidence, requiring an exact constant-rate timestamp lattice."""
    output = run_tool(
        [
            *(ffprobe, "-v", "error", "-show_streams", "-show_packets"),
            *("-show_entries", "packet=stream_index,pts", "-of", "json", str(path)),
        ]
    )
    data = json.loads(output)
    video, audio = (_single(data["streams"], kind) for kind in ("video", "audio"))
    rate = FrameRate.from_ratio(*_ratio(video["r_frame_rate"]))
    if FrameRate.from_ratio(*_ratio(video["avg_frame_rate"])) != rate:
        raise GenerationError(f"{path.name}: nominal and average frame rates differ")
    if video["start_pts"] != 0 or audio["start_pts"] != 0:
        raise GenerationError(f"{path.name}: streams do not start together at zero")

    pts = [p["pts"] for p in data["packets"] if p["stream_index"] == video["index"]]
    ticks = 1 / (rate.as_fraction() * Fraction(*_ratio(video["time_base"])))
    if any(value != index * ticks for index, value in enumerate(pts)):
        raise GenerationError(f"{path.name}: video timestamps are not constant-rate")

    matrices = [
        parse_display_matrix(side["displaymatrix"])
        for side in video.get("side_data_list", [])
        if "displaymatrix" in side
    ]
    matrix = matrices[0] if matrices else None
    tags = video.get("tags", {})
    return ProbedMaster(
        frame_rate=rate,
        frame_count=len(pts),
        geometry=resolve_display_geometry(
            video["width"],
            video["height"],
            Rational.from_ratio(*_ratio(video["sample_aspect_ratio"])),
            display_matrix=matrix,
            rotate_tag=tags.get("rotate"),
        ),
        display_matrix=matrix,
        source_timecode=tags.get("timecode"),
        audio_codec=audio["codec_name"],
        sample_rate=int(audio["sample_rate"]),
        channels=audio["channels"],
        audio_samples=int(audio["duration_ts"]),
    )


def check_master(spec: MasterSpec, probed: ProbedMaster) -> None:
    expected = ProbedMaster(
        frame_rate=spec.frame_rate,
        frame_count=spec.frame_count,
        geometry=spec.variant.geometry,
        display_matrix=probed.display_matrix,  # Proven through the resolved geometry.
        source_timecode=spec.variant.source_timecode,
        audio_codec="pcm_s16le",
        sample_rate=SAMPLE_RATE,
        channels=CHANNELS,
        audio_samples=spec.frame_count * spec.samples_per_frame,
    )
    if probed != expected:
        raise GenerationError(f"{spec.filename}: probed {probed}, expected {expected}")
    if spec.variant.rotation and probed.display_matrix is None:
        raise GenerationError(f"{spec.filename}: rotation is not carried by a display matrix")


# --- Generation ------------------------------------------------------------------------------


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def generate_master(ffmpeg: str, ffprobe: str, spec: MasterSpec, output_dir: Path) -> MasterEntry:
    with tempfile.TemporaryDirectory(prefix=".staging-", dir=output_dir) as staging:
        work = Path(staging)
        labels, pcm, encoded = work / "labels.gray", work / "audio.pcm", work / "encoded.mov"
        labels.write_bytes(render_labels(spec))
        pcm.write_bytes(render_pcm(spec))
        run_tool(encode_command(ffmpeg, spec, labels, pcm, encoded))
        finished = encoded
        if spec.variant.rotation:
            finished = work / "rotated.mov"
            run_tool(rotate_command(ffmpeg, spec, encoded, finished))
        probed = probe_master(ffprobe, finished)
        check_master(spec, probed)
        digest = _sha256(finished)
        finished.replace(output_dir / spec.filename)
    return MasterEntry(
        id=spec.id,
        path=spec.filename,
        sha256=digest,
        frame_rate=probed.frame_rate,
        frame_count=probed.frame_count,
        geometry=probed.geometry,
        orientation=probed.geometry.orientation,
        display_matrix=probed.display_matrix,
        source_timecode=probed.source_timecode,
        sync_events=sync_events(spec),
        audio=audio_layout(spec),
    )


def render_index(index: MediaIndex) -> str:
    return json.dumps(index.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"


def generate(output_dir: Path, specs: Sequence[MasterSpec]) -> MediaIndex:
    """Write every master, then the index that vouches for them."""
    ffmpeg, ffprobe = find_tool("ffmpeg"), find_tool("ffprobe")
    version = run_tool([ffmpeg, "-version"]).decode("utf-8", errors="replace").split()[2]
    output_dir.mkdir(parents=True, exist_ok=True)
    index_path = output_dir / INDEX_NAME
    index_path.unlink(missing_ok=True)  # A failed run must not leave a stale index behind.
    index = MediaIndex(
        schema_version=1,
        ffmpeg_version=version,
        reference_clips=REFERENCE_CLIPS,
        masters=tuple(generate_master(ffmpeg, ffprobe, spec, output_dir) for spec in specs),
    )
    index_path.write_text(render_index(index), encoding="utf-8")
    return index


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.interop.generate_media",
        description="Generate the Phase 1A synthetic masters and their index.",
        allow_abbrev=False,
    )
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--seconds",
        type=int,
        default=DEFAULT_SECONDS,
        help="nominal length of each master (default: %(default)s)",
    )
    arguments = parser.parse_args(argv)
    try:
        specs = master_specs(arguments.seconds)
    except ValueError as error:
        parser.error(str(error))
    try:
        index = generate(arguments.output_dir, specs)
    except GenerationError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for master in index.masters:
        print(f"{master.path}: {master.frame_count} frames, sha256 {master.sha256}")
    print(f"Wrote {arguments.output_dir / INDEX_NAME}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
