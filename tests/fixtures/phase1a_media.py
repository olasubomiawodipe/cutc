"""Definitions of the Phase 1A synthetic masters (DESIGN.md section 10).

Everything here is pure: frame positions, label rasters, PCM samples and the index schema.
``tests.interop.generate_media`` turns these definitions into files with FFmpeg.

Events use the same source frame numbers at every rate, like the reference clips. Frames
103 and 298 sit just outside the widest (XF4) handles of the A/B join, so a dissolve that
reads too far picks up an impulse from excluded material.
"""

import math
import struct
from array import array
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field

from cutc.models import (
    Contract,
    Digest,
    DisplayGeometry,
    DisplayRotation,
    FrameInterval,
    FrameRate,
    Identifier,
    NonNegativeInt,
    Orientation,
    PositiveInt,
    Rational,
    SchemaVersion,
    Timecode,
    t_ms,
)

DEFAULT_SECONDS = 60
MIN_SECONDS = 2  # Keeps the first and final events distinct at every rate.
MAX_SECONDS = 600  # Keeps the frame label within the portrait width.
SOURCE_TIMECODE = "01:00:00:00"
SQUARE_PIXELS = Rational(numerator=1, denominator=1)

RATES = (
    FrameRate(numerator=30, denominator=1),
    FrameRate(numerator=24, denominator=1),
    FrameRate(numerator=24000, denominator=1001),
)

REFERENCE_CLIPS = {
    "A": FrameInterval(start=11, end=101),
    "B": FrameInterval(start=301, end=451),
    "C": FrameInterval(start=1101, end=1221),
}
EVENT_FRAMES = (15, 103, 298, 375, 1161)
FINAL_EVENT_FROM_END = 15

SAMPLE_RATE = 48_000
CHANNELS = 2
IMPULSE_SAMPLES = 48
IMPULSE_PEAK = 28_000
# Tone periods in samples (160 Hz and 480 Hz) identify the channels. Both divide the length
# of clip B at every rate, so a tone anchored at B's start is also at its peak at B's end.
TONE_PERIODS = (300, 100)
_TONE_BLOCK = 300
# (first frame, signed peak, anchor frame). Each tone reaches its signed peak at its anchor,
# so both reference joins flip polarity from peak to peak at unequal levels.
ROOM_TONE = ((0, 600, 101), (201, -1200, 301), (776, 300, 1101))


@dataclass(frozen=True)
class Variant:
    """One encoded raster, rotation and source-timecode combination."""

    name: str
    encoded_width: int
    encoded_height: int
    rotation: DisplayRotation
    source_timecode: str | None

    @property
    def geometry(self) -> DisplayGeometry:
        return DisplayGeometry.from_encoded(
            self.encoded_width, self.encoded_height, SQUARE_PIXELS, self.rotation
        )


VARIANTS = (
    Variant("landscape", 1920, 1080, 0, None),
    Variant("landscape-tc", 1920, 1080, 0, SOURCE_TIMECODE),
    Variant("portrait", 1080, 1920, 0, SOURCE_TIMECODE),
    Variant("portrait-rotated", 1920, 1080, 90, SOURCE_TIMECODE),
)


@dataclass(frozen=True)
class MasterSpec:
    variant: Variant
    frame_rate: FrameRate
    seconds: int = DEFAULT_SECONDS

    def __post_init__(self) -> None:
        if not MIN_SECONDS <= self.seconds <= MAX_SECONDS:
            raise ValueError(f"seconds must be between {MIN_SECONDS} and {MAX_SECONDS}")

    @property
    def id(self) -> str:
        rate = self.frame_rate
        return f"{self.variant.name}_{rate.numerator}-{rate.denominator}"

    @property
    def filename(self) -> str:
        return f"{self.id}.mov"

    @property
    def frame_count(self) -> int:
        """Whole seconds of nominal timecode; 24000/1001 runs 0.1% longer in real time."""
        return self.seconds * math.ceil(self.frame_rate.as_fraction())

    @property
    def samples_per_frame(self) -> int:
        """Whole at every qualified rate, so frame boundaries are sample-exact."""
        samples = SAMPLE_RATE / self.frame_rate.as_fraction()
        if samples.denominator != 1:
            raise ValueError("frame rate does not align with the audio sample rate")
        return samples.numerator


def master_specs(seconds: int = DEFAULT_SECONDS) -> tuple[MasterSpec, ...]:
    return tuple(MasterSpec(variant, rate, seconds) for rate in RATES for variant in VARIANTS)


# --- Index schema ----------------------------------------------------------------------------


class SyncEvent(Contract):
    """A one-frame white flash and an audio impulse that start together."""

    frame: NonNegativeInt
    t_ms: NonNegativeInt
    audio_sample: NonNegativeInt
    reference_clip: str | None
    """The reference clip that retains this frame; null in excluded material."""


class RoomToneSegment(Contract):
    """Constant room tone; every segment after the first starts with a discontinuity."""

    frames: FrameInterval
    start_t_ms: NonNegativeInt
    start_audio_sample: NonNegativeInt
    signed_peak: int
    """16-bit amplitude; the sign is the tone's polarity at the reference joins."""


class AudioLayout(Contract):
    sample_rate: PositiveInt
    channels: PositiveInt
    samples_per_frame: PositiveInt
    left_tone_hz: PositiveInt
    right_tone_hz: PositiveInt
    impulse_samples: PositiveInt
    impulse_peak: PositiveInt
    room_tone: tuple[RoomToneSegment, ...]


class MasterEntry(Contract):
    id: Identifier
    path: str
    """Relative to the directory holding the index."""
    sha256: Digest
    frame_rate: FrameRate
    frame_count: PositiveInt
    geometry: DisplayGeometry
    orientation: Orientation
    display_matrix: Annotated[tuple[int, ...], Field(min_length=9, max_length=9)] | None
    """FFmpeg fixed-point matrix as probed; null when the file carries none."""
    source_timecode: Timecode | None
    first_displayed_frame: Literal[0] = 0
    """Burned-in numbers are source-relative and ignore the source timecode."""
    sync_events: tuple[SyncEvent, ...]
    audio: AudioLayout


class MediaIndex(Contract):
    schema_version: SchemaVersion
    ffmpeg_version: str
    """Digests are reproducible only with the same FFmpeg and encoder build."""
    reference_clips: dict[str, FrameInterval]
    masters: tuple[MasterEntry, ...]


# --- Events and audio ------------------------------------------------------------------------


def sync_events(spec: MasterSpec) -> tuple[SyncEvent, ...]:
    """Frozen events that fit the master, plus one shortly before its end."""
    frames = {frame for frame in EVENT_FRAMES if frame < spec.frame_count}
    frames.add(spec.frame_count - FINAL_EVENT_FROM_END)
    return tuple(
        SyncEvent(
            frame=frame,
            t_ms=t_ms(frame, spec.frame_rate),
            audio_sample=frame * spec.samples_per_frame,
            reference_clip=next(
                (name for name, clip in REFERENCE_CLIPS.items() if frame in clip), None
            ),
        )
        for frame in sorted(frames)
    )


def audio_layout(spec: MasterSpec) -> AudioLayout:
    ends = [start for start, _, _ in ROOM_TONE[1:]] + [spec.frame_count]
    left, right = (SAMPLE_RATE // period for period in TONE_PERIODS)
    return AudioLayout(
        sample_rate=SAMPLE_RATE,
        channels=CHANNELS,
        samples_per_frame=spec.samples_per_frame,
        left_tone_hz=left,
        right_tone_hz=right,
        impulse_samples=IMPULSE_SAMPLES,
        impulse_peak=IMPULSE_PEAK,
        room_tone=tuple(
            RoomToneSegment(
                frames=FrameInterval(start=start, end=min(end, spec.frame_count)),
                start_t_ms=t_ms(start, spec.frame_rate),
                start_audio_sample=start * spec.samples_per_frame,
                signed_peak=peak,
            )
            for (start, peak, _), end in zip(ROOM_TONE, ends, strict=True)
            if start < spec.frame_count
        ),
    )


def render_pcm(spec: MasterSpec) -> bytes:
    """Interleaved little-endian 16-bit stereo, exactly as long as the video."""
    per_frame = spec.samples_per_frame
    pcm = bytearray()
    for segment, (_, peak, anchor) in zip(audio_layout(spec).room_tone, ROOM_TONE, strict=False):
        offset = segment.start_audio_sample - anchor * per_frame
        block = array(
            "h",
            (
                round(peak * math.cos(2 * math.pi * ((offset + i) % period) / period))
                for i in range(_TONE_BLOCK)
                for period in TONE_PERIODS
            ),
        )
        packed = struct.pack(f"<{len(block)}h", *block)
        size = segment.frames.duration * per_frame * 2 * CHANNELS
        pcm += (packed * (size // len(packed) + 1))[:size]
    impulse = struct.pack("<h", IMPULSE_PEAK) * (CHANNELS * IMPULSE_SAMPLES)
    for event in sync_events(spec):
        start = event.audio_sample * 2 * CHANNELS
        pcm[start : start + len(impulse)] = impulse
    return bytes(pcm)


# --- Frame labels ----------------------------------------------------------------------------

# 5x7 glyphs, one row per string. Drawn here because stock FFmpeg builds may lack `drawtext`
# and fonts differ between hosts.
_GLYPHS = {
    "0": (" ### ", "#   #", "#  ##", "# # #", "##  #", "#   #", " ### "),
    "1": ("  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", " ### "),
    "2": (" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"),
    "3": ("#####", "   # ", "  #  ", "   # ", "    #", "#   #", " ### "),
    "4": ("   # ", "  ## ", " # # ", "#  # ", "#####", "   # ", "   # "),
    "5": ("#####", "#    ", "#### ", "    #", "    #", "#   #", " ### "),
    "6": ("  ## ", " #   ", "#    ", "#### ", "#   #", "#   #", " ### "),
    "7": ("#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "),
    "8": (" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "),
    "9": (" ### ", "#   #", "#   #", " ####", "    #", "   # ", " ##  "),
}
LABEL_HEIGHT = 9
LABEL_SCALE = 32


def label_digits(spec: MasterSpec) -> int:
    return len(str(spec.frame_count - 1))


def label_width(spec: MasterSpec) -> int:
    return 6 * label_digits(spec) + 1


def render_label(frame: int, digits: int) -> bytes:
    """One 8-bit gray raster: the right-aligned frame number with a one-pixel margin."""
    text = str(frame).rjust(digits)
    if len(text) != digits:
        raise ValueError("frame number does not fit its label")
    margin = " " * (6 * digits + 1)
    rows = [
        " " + " ".join(_GLYPHS[c][row] if c != " " else " " * 5 for c in text) + " "
        for row in range(7)
    ]
    return bytes(255 if pixel == "#" else 0 for pixel in "".join([margin, *rows, margin]))


def render_labels(spec: MasterSpec) -> bytes:
    digits = label_digits(spec)
    return b"".join(render_label(frame, digits) for frame in range(spec.frame_count))
