"""Exact rates, half-open frame intervals and the shared ``t_ms`` convention."""

from fractions import Fraction
from math import gcd

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from cutc.models import FrameInterval, FrameRate, Rational, t_ms

NTSC_FILM = FrameRate(numerator=24000, denominator=1001)
QUALIFIED_RATES = (
    FrameRate(numerator=30, denominator=1),
    FrameRate(numerator=24, denominator=1),
    NTSC_FILM,
)

positive = st.integers(min_value=1, max_value=10**12)
frames = st.integers(min_value=0, max_value=10**12)
rates = st.builds(FrameRate.from_ratio, positive, positive)


@st.composite
def intervals(draw: st.DrawFn, limit: int = 1000) -> FrameInterval:
    start = draw(st.integers(min_value=0, max_value=limit))
    return FrameInterval(start=start, end=start + draw(st.integers(min_value=1, max_value=limit)))


@pytest.mark.parametrize(
    ("ratio", "reduced"),
    [((30, 1), (30, 1)), ((60, 2), (30, 1)), ((24000, 1001), (24000, 1001)), ((50, 100), (1, 2))],
)
def test_from_ratio_reduces(ratio: tuple[int, int], reduced: tuple[int, int]) -> None:
    rate = FrameRate.from_ratio(*ratio)
    assert (rate.numerator, rate.denominator) == reduced


@pytest.mark.parametrize(
    ("numerator", "denominator"),
    [
        (0, 1),
        (1, 0),
        (0, 0),
        (-30, 1),
        (30, -1),
        (-30, -1),
        (29.97, 1),
        (30.0, 1),
        (30, 1.0),
        (float("inf"), 1),
        (float("nan"), 1),
        (True, 1),
        ("30", 1),
        (None, 1),
    ],
)
def test_invalid_rates_are_rejected(numerator: object, denominator: object) -> None:
    with pytest.raises(ValidationError):
        FrameRate.model_validate({"numerator": numerator, "denominator": denominator})
    with pytest.raises(ValidationError):
        FrameRate.from_ratio(numerator, denominator)  # type: ignore[arg-type]


def test_unreduced_pair_is_not_a_canonical_rate() -> None:
    with pytest.raises(ValidationError, match="reduced"):
        FrameRate(numerator=60, denominator=2)


@given(positive, positive, st.integers(min_value=1, max_value=10**6))
def test_reduction_is_canonical_and_value_preserving(p: int, q: int, scale: int) -> None:
    rate = FrameRate.from_ratio(p, q)
    assert gcd(rate.numerator, rate.denominator) == 1
    assert rate.as_fraction() == Fraction(p, q)
    assert FrameRate.from_ratio(p * scale, q * scale) == rate
    assert FrameRate.from_ratio(rate.numerator, rate.denominator) == rate


@given(rates)
def test_rate_json_round_trip(rate: FrameRate) -> None:
    assert FrameRate.model_validate_json(rate.model_dump_json()) == rate


def test_from_ratio_preserves_the_concrete_type() -> None:
    assert type(FrameRate.from_ratio(30, 1)) is FrameRate
    assert type(Rational.from_ratio(1, 90000)) is Rational


def test_interval_is_half_open() -> None:
    interval = FrameInterval(start=11, end=101)
    assert interval.duration == 90
    assert 10 not in interval
    assert 11 in interval
    assert 100 in interval
    assert 101 not in interval


@pytest.mark.parametrize(
    ("start", "end"),
    [(-1, 5), (5, 5), (6, 5), (0.0, 5), (0, 5.0), (0, float("inf")), (False, 5), ("0", 5)],
)
def test_invalid_intervals_are_rejected(start: object, end: object) -> None:
    with pytest.raises(ValidationError):
        FrameInterval.model_validate({"start": start, "end": end})


def test_adjacent_intervals_share_no_frame() -> None:
    left, right = FrameInterval(start=0, end=90), FrameInterval(start=90, end=240)
    assert not left.overlaps(right)
    assert left.intersection(right) is None


def test_shift_cannot_leave_the_nonnegative_axis() -> None:
    assert FrameInterval(start=5, end=8).shift(-5) == FrameInterval(start=0, end=3)
    with pytest.raises(ValidationError):
        FrameInterval(start=5, end=8).shift(-6)


@given(intervals(), intervals())
def test_intersection_matches_shared_frames(a: FrameInterval, b: FrameInterval) -> None:
    shared = set(range(a.start, a.end)) & set(range(b.start, b.end))
    overlap = a.intersection(b)
    assert overlap == b.intersection(a)
    assert a.overlaps(b) is b.overlaps(a) is bool(shared)
    assert (set() if overlap is None else set(range(overlap.start, overlap.end))) == shared


@given(intervals(), st.integers(min_value=0, max_value=10**12))
def test_shift_preserves_duration_and_inverts(interval: FrameInterval, offset: int) -> None:
    moved = interval.shift(offset)
    assert moved.duration == interval.duration == len(range(interval.start, interval.end))
    assert moved.shift(-offset) == interval


@pytest.mark.parametrize(
    ("frame", "rate", "expected"),
    [
        (0, NTSC_FILM, 0),
        (12, NTSC_FILM, 501),  # 500.5 ms exactly: the DESIGN.md tie example.
        (24000, NTSC_FILM, 1_001_000),
        (1, FrameRate(numerator=30, denominator=1), 33),
        (2, FrameRate(numerator=30, denominator=1), 67),
        (1, FrameRate(numerator=2000, denominator=1), 1),  # 0.5 ms
        (3, FrameRate(numerator=2000, denominator=1), 2),  # 1.5 ms
        (5, FrameRate(numerator=2000, denominator=1), 3),  # 2.5 ms: half up, not half even
        (360, FrameRate(numerator=30, denominator=1), 12_000),
        (360, FrameRate(numerator=24, denominator=1), 15_000),
        (360, NTSC_FILM, 15_015),
    ],
)
def test_t_ms_examples(frame: int, rate: FrameRate, expected: int) -> None:
    assert t_ms(frame, rate) == expected


def test_t_ms_rejects_negative_frames() -> None:
    with pytest.raises(ValueError, match="nonnegative"):
        t_ms(-1, NTSC_FILM)


@pytest.mark.parametrize("frame", [1.0, True, "1", None, Fraction(1, 2)])
def test_t_ms_rejects_non_integer_frames(frame: object) -> None:
    with pytest.raises(TypeError, match="integer"):
        t_ms(frame, NTSC_FILM)  # type: ignore[arg-type]


@given(frames, rates)
def test_t_ms_is_the_nearest_millisecond_with_halves_up(frame: int, rate: FrameRate) -> None:
    exact = 1000 * frame / rate.as_fraction()
    error = t_ms(frame, rate) - exact
    assert Fraction(-1, 2) < error <= Fraction(1, 2)


@given(frames, frames, rates)
def test_t_ms_is_monotonic_and_deterministic(a: int, b: int, rate: FrameRate) -> None:
    low, high = sorted((a, b))
    assert t_ms(low, rate) <= t_ms(high, rate)
    assert t_ms(low, rate) == t_ms(low, FrameRate.model_validate_json(rate.model_dump_json()))


@given(st.integers(min_value=0, max_value=10**9), st.sampled_from(QUALIFIED_RATES))
def test_t_ms_has_no_drift_over_whole_cycles(cycles: int, rate: FrameRate) -> None:
    assert t_ms(cycles * rate.numerator, rate) == cycles * rate.denominator * 1000
