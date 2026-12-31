"""Synthetic master definitions: event placement, coordinates, samples and labels."""

import struct
from fractions import Fraction
from itertools import pairwise

import pytest

from cutc.models import FrameRate, Orientation, t_ms
from tests.fixtures.synthetic_media import (
    IMPULSE_PEAK,
    IMPULSE_SAMPLES,
    RATES,
    REFERENCE_CLIPS,
    SOURCE_TIMECODE,
    VARIANTS,
    MasterSpec,
    audio_layout,
    label_width,
    master_specs,
    render_label,
    render_labels,
    render_pcm,
    sync_events,
)

LANDSCAPE = VARIANTS[0]
WIDEST_HANDLE = 2  # XF4 reads two frames past either side of a join.

by_rate = pytest.mark.parametrize("rate", RATES, ids=lambda r: f"{r.numerator}-{r.denominator}")


def stereo_sample(pcm: bytes, index: int) -> tuple[int, int]:
    left, right = struct.unpack_from("<2h", pcm, index * 4)
    return left, right


def test_matrix_covers_every_rate_and_variant() -> None:
    specs = master_specs()
    assert len({spec.id for spec in specs}) == len(specs) == 12
    for rate in RATES:
        variants = [spec.variant for spec in specs if spec.frame_rate == rate]
        assert [(v.geometry.orientation, v.rotation, v.source_timecode) for v in variants] == [
            (Orientation.LANDSCAPE, 0, None),
            (Orientation.LANDSCAPE, 0, SOURCE_TIMECODE),
            (Orientation.PORTRAIT, 0, SOURCE_TIMECODE),
            (Orientation.PORTRAIT, 90, SOURCE_TIMECODE),
        ]


@pytest.mark.parametrize(
    ("rate", "frames", "duration", "samples_per_frame"),
    [
        (RATES[0], 1800, Fraction(60), 1600),
        (RATES[1], 1440, Fraction(60), 2000),
        (RATES[2], 1440, Fraction(6006, 100), 2002),
    ],
)
def test_master_lengths_are_exact(
    rate: FrameRate, frames: int, duration: Fraction, samples_per_frame: int
) -> None:
    spec = MasterSpec(LANDSCAPE, rate)
    assert spec.frame_count == frames
    assert frames / rate.as_fraction() == duration
    assert spec.samples_per_frame == samples_per_frame


@by_rate
def test_events_use_the_same_source_frames_at_every_rate(rate: FrameRate) -> None:
    spec = MasterSpec(LANDSCAPE, rate)
    events = sync_events(spec)
    assert [(e.frame, e.reference_clip) for e in events] == [
        (15, "A"),
        (103, None),
        (298, None),
        (375, "B"),
        (1161, "C"),
        (spec.frame_count - 15, None),
    ]
    for event in events:
        assert event.t_ms == t_ms(event.frame, rate)
        assert Fraction(event.audio_sample, 48_000) == event.frame / rate.as_fraction()


def test_ntsc_event_coordinates() -> None:
    events = sync_events(MasterSpec(LANDSCAPE, RATES[2]))
    assert [e.t_ms for e in events] == [626, 4296, 12429, 15641, 48423, 59434]


def test_excluded_impulses_stay_outside_transition_handles() -> None:
    excluded = [e.frame for e in sync_events(master_specs()[0]) if e.reference_clip is None]
    for clip in REFERENCE_CLIPS.values():
        handles = range(clip.start - WIDEST_HANDLE, clip.end + WIDEST_HANDLE)
        assert not set(excluded) & set(handles)
    assert REFERENCE_CLIPS["A"].end + WIDEST_HANDLE in excluded
    assert REFERENCE_CLIPS["B"].start - WIDEST_HANDLE - 1 in excluded


@by_rate
def test_impulses_are_sample_exact_and_nothing_else_is_loud(rate: FrameRate) -> None:
    spec = MasterSpec(LANDSCAPE, rate)
    pcm = render_pcm(spec)
    assert len(pcm) == spec.frame_count * spec.samples_per_frame * 4
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    loud = [i for i, value in enumerate(samples) if abs(value) > 2000]
    assert loud == [
        2 * event.audio_sample + i
        for event in sync_events(spec)
        for i in range(2 * IMPULSE_SAMPLES)
    ]
    assert {samples[i] for i in loud} == {IMPULSE_PEAK}


@by_rate
def test_reference_joins_flip_polarity_at_unequal_levels(rate: FrameRate) -> None:
    spec = MasterSpec(LANDSCAPE, rate)
    pcm = render_pcm(spec)
    boundaries = {
        frame: stereo_sample(pcm, frame * spec.samples_per_frame) for frame in (101, 301, 451, 1101)
    }
    assert boundaries == {
        101: (600, 600),
        301: (-1200, -1200),
        451: (-1200, -1200),
        1101: (300, 300),
    }
    assert [(s.frames.start, s.signed_peak) for s in audio_layout(spec).room_tone] == [
        (0, 600),
        (201, -1200),
        (776, 300),
    ]


def test_channels_carry_different_tones() -> None:
    spec = master_specs()[0]
    pcm = render_pcm(spec)
    window = [stereo_sample(pcm, i) for i in range(4800)]
    for channel, hertz in ((0, 160), (1, 480)):
        signs = [sample[channel] > 0 for sample in window]
        rises = sum(b and not a for a, b in pairwise(signs))
        assert abs(rises - hertz // 10) <= 1


def test_labels_are_distinct_and_fixed_width() -> None:
    spec = MasterSpec(LANDSCAPE, RATES[0])
    size = label_width(spec) * 9
    labels = render_labels(spec)
    frames = {labels[i : i + size] for i in range(0, len(labels), size)}
    assert len(frames) == spec.frame_count
    assert labels[1101 * size : 1102 * size] == render_label(1101, 4)
    with pytest.raises(ValueError, match="does not fit"):
        render_label(1000, 3)


@pytest.mark.parametrize("seconds", [-1, 0, 1, 601])
def test_unsupported_lengths_are_rejected(seconds: int) -> None:
    with pytest.raises(ValueError, match="seconds must be between"):
        MasterSpec(LANDSCAPE, RATES[0], seconds)
