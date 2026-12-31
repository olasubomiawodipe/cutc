"""Rotation evidence normalization and rotation-aware display geometry."""

from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from cutc.media import normalize_display_rotation, resolve_display_geometry
from cutc.models import DisplayGeometry, DisplayRotation, Orientation, Rational

ONE = 1 << 16
W = 1 << 30
SQUARE = Rational(numerator=1, denominator=1)

# FFmpeg fixed-point matrices keyed by the clockwise turn that displays them upright.
MATRICES: dict[DisplayRotation, tuple[int, ...]] = {
    0: (ONE, 0, 0, 0, ONE, 0, 0, 0, W),
    90: (0, ONE, 0, -ONE, 0, 0, 0, 0, W),  # ffprobe reports "rotation of -90.00 degrees"
    180: (-ONE, 0, 0, 0, -ONE, 0, 0, 0, W),
    270: (0, -ONE, 0, ONE, 0, 0, 0, 0, W),  # ffprobe reports "rotation of 90.00 degrees"
}

rotations: st.SearchStrategy[DisplayRotation] = st.sampled_from(list(MATRICES))
dimensions = st.integers(min_value=1, max_value=16384)
aspects = st.builds(
    Rational.from_ratio,
    st.integers(min_value=100, max_value=400),
    st.integers(min_value=100, max_value=400),
)


@pytest.mark.parametrize(("expected", "matrix"), MATRICES.items())
def test_matrix_normalizes_to_clockwise(expected: int, matrix: tuple[int, ...]) -> None:
    assert normalize_display_rotation(matrix, None) == expected


def test_matrix_translation_is_ignored() -> None:
    phone = (0, ONE, 0, -ONE, 0, 0, 1080 * ONE, 0, W)
    assert normalize_display_rotation(phone, None) == 90


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("0", 0),
        ("90", 90),
        ("+90", 90),
        ("-90", 270),
        ("180", 180),
        ("-180", 180),
        ("270", 270),
        ("360", 0),
        ("450", 90),
        ("-450", 270),
    ],
)
def test_legacy_tag_normalizes_modulo_360(tag: str, expected: int) -> None:
    assert normalize_display_rotation(None, tag) == expected


def test_no_evidence_means_no_rotation() -> None:
    assert normalize_display_rotation(None, None) == 0


def test_matrix_takes_precedence_and_rotation_is_applied_once() -> None:
    assert normalize_display_rotation(MATRICES[90], "90") == 90
    assert normalize_display_rotation(MATRICES[0], "90") == 0


@pytest.mark.parametrize(
    "matrix",
    [
        (),
        MATRICES[0][:8],
        (0,) * 9,
        (-ONE, 0, 0, 0, ONE, 0, 0, 0, W),  # horizontal mirror
        (ONE, 0, 0, 0, -ONE, 0, 0, 0, W),  # vertical mirror
        (0, ONE, 0, ONE, 0, 0, 0, 0, W),  # transpose
        (46341, 46341, 0, -46341, 46341, 0, 0, 0, W),  # 45 degrees
        (2 * ONE, 0, 0, 0, 2 * ONE, 0, 0, 0, W),  # scaled
        (ONE, 0, 1, 0, ONE, 0, 0, 0, W),  # projective
        (ONE, 0, 0, 0, ONE, 0, 0, 0, ONE),  # wrong homogeneous scale
    ],
)
def test_unsupported_matrices_are_rejected_without_tag_fallback(matrix: tuple[int, ...]) -> None:
    with pytest.raises(ValueError, match="display matrix"):
        normalize_display_rotation(matrix, "90")


@pytest.mark.parametrize("tag", ["", "45", "91", "90.5", "nan", "inf", "ninety", "9_0", "٩٠"])
def test_unsupported_tags_are_rejected(tag: str) -> None:
    with pytest.raises(ValueError, match="rotate tag"):
        normalize_display_rotation(None, tag)


@pytest.mark.parametrize(
    ("encoded", "rotation", "display", "orientation"),
    [
        ((1920, 1080), 0, (1920, 1080), Orientation.LANDSCAPE),
        ((1920, 1080), 90, (1080, 1920), Orientation.PORTRAIT),
        ((3840, 2160), 270, (2160, 3840), Orientation.PORTRAIT),
        ((1080, 1920), 0, (1080, 1920), Orientation.PORTRAIT),
        ((1920, 1080), 180, (1920, 1080), Orientation.LANDSCAPE),
        ((1080, 1080), 90, (1080, 1080), Orientation.SQUARE),
    ],
)
def test_design_geometry_table(
    encoded: tuple[int, int],
    rotation: DisplayRotation,
    display: tuple[int, int],
    orientation: Orientation,
) -> None:
    geometry = resolve_display_geometry(*encoded, SQUARE, display_matrix=MATRICES[rotation])
    assert (geometry.encoded_width, geometry.encoded_height) == encoded
    assert (geometry.display_width, geometry.display_height) == display
    assert geometry.display_rotation == rotation
    assert geometry.orientation is orientation


@pytest.mark.parametrize(
    ("tag", "display", "aspect"), [(None, (1920, 1080), (16, 9)), ("90", (1080, 1920), (9, 16))]
)
def test_non_square_pixels_scale_width_before_rotation(
    tag: str | None, display: tuple[int, int], aspect: tuple[int, int]
) -> None:
    sar = Rational(numerator=4, denominator=3)
    geometry = resolve_display_geometry(1440, 1080, sar, rotate_tag=tag)
    assert (geometry.display_width, geometry.display_height) == display
    assert geometry.display_aspect_ratio == Rational.from_ratio(*aspect)


@pytest.mark.parametrize(("width", "expected"), [(1, 2), (3, 5), (4, 6)])
def test_scaled_width_rounds_halves_up(width: int, expected: int) -> None:
    sar = Rational(numerator=3, denominator=2)
    assert DisplayGeometry.from_encoded(width, 10, sar, 0).display_width == expected


@pytest.mark.parametrize(
    ("encoded", "sar", "upright"),
    [
        ((1, 1), (100, 201), (1, 1)),  # 0.4975 rounds to zero without the minimum
        ((1, 10), (1, 3), (1, 10)),
        ((3, 1), (1, 100), (1, 1)),
        ((1, 1), (201, 100), (2, 1)),  # height is never scaled, so it stays one pixel
        ((1, 1), (1, 2), (1, 1)),  # an exact half already rounds up
    ],
)
@pytest.mark.parametrize("rotation", list(MATRICES))
def test_display_dimensions_never_round_to_zero(
    encoded: tuple[int, int],
    sar: tuple[int, int],
    upright: tuple[int, int],
    rotation: DisplayRotation,
) -> None:
    geometry = DisplayGeometry.from_encoded(*encoded, Rational.from_ratio(*sar), rotation)
    turned = rotation in (90, 270)
    expected = upright[::-1] if turned else upright
    assert (geometry.display_width, geometry.display_height) == expected
    # The minimum applies to pixels only; the recorded aspect stays exact.
    aspect = Fraction(*encoded) * Fraction(*sar)
    assert geometry.display_aspect_ratio.as_fraction() == (1 / aspect if turned else aspect)


def test_inconsistent_geometry_is_rejected() -> None:
    payload = DisplayGeometry.from_encoded(1920, 1080, SQUARE, 90).model_dump()
    for change in (
        {"display_width": 1920, "display_height": 1080},
        {"display_rotation": 0},
        {"display_aspect_ratio": Rational(numerator=16, denominator=9)},
    ):
        with pytest.raises(ValidationError, match="display geometry"):
            DisplayGeometry.model_validate(payload | change)


@pytest.mark.parametrize(
    "rotation", [45, -90, 360, "90", None, False, True, 0.0, 90.0, 180.0, 270.0]
)
def test_geometry_accepts_only_canonical_rotation(rotation: object) -> None:
    payload = DisplayGeometry.from_encoded(1080, 1080, SQUARE, 0).model_dump()
    with pytest.raises(ValidationError):
        DisplayGeometry.model_validate(payload | {"display_rotation": rotation})


@pytest.mark.parametrize("rotation", [False, True, 0.0, 90.0, 180.0, 270.0])
def test_display_rotation_type_itself_rejects_booleans_and_floats(rotation: object) -> None:
    adapter: TypeAdapter[int] = TypeAdapter(DisplayRotation)
    assert adapter.validate_python(90, strict=True) == 90
    with pytest.raises(ValidationError, match="must be an integer"):
        adapter.validate_python(rotation, strict=True)


@given(rotations, st.integers(min_value=-1000, max_value=1000))
def test_tag_and_matrix_agree_for_every_full_turn(rotation: DisplayRotation, turns: int) -> None:
    tag = str(rotation + 360 * turns)
    assert normalize_display_rotation(None, tag) == rotation
    assert normalize_display_rotation(MATRICES[rotation], None) == rotation


@given(dimensions, dimensions, aspects, rotations)
def test_rotation_geometry_invariants(
    width: int, height: int, sar: Rational, rotation: DisplayRotation
) -> None:
    upright = DisplayGeometry.from_encoded(width, height, sar, 0)
    turned = DisplayGeometry.from_encoded(width, height, sar, rotation)
    size = (upright.display_width, upright.display_height)
    aspect = upright.display_aspect_ratio.as_fraction()
    assert aspect == Fraction(width, height) * sar.as_fraction()
    if rotation in (90, 270):
        assert (turned.display_height, turned.display_width) == size
        assert turned.display_aspect_ratio.as_fraction() == 1 / aspect
    else:
        assert (turned.display_width, turned.display_height) == size
        assert turned.display_aspect_ratio.as_fraction() == aspect
    assert DisplayGeometry.model_validate_json(turned.model_dump_json()) == turned
