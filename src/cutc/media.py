"""Rotation evidence and display geometry.

FFmpeg's two rotation sources disagree on sign: a display matrix is reported as a
counterclockwise angle, the legacy ``rotate`` tag as a clockwise one. Both normalize here
to the clockwise turn that displays the encoded picture upright.
"""

import re
from collections.abc import Sequence

from cutc.models import DisplayGeometry, DisplayRotation, Rational

_ONE = 1 << 16  # 16.16 fixed point
_W = 1 << 30  # 2.30 fixed point

# Linear part (a, b, c, d) of FFmpeg's row-major [a b u / c d v / x y w] matrix.
_QUARTER_TURNS: dict[tuple[int, int, int, int], DisplayRotation] = {
    (_ONE, 0, 0, _ONE): 0,
    (0, _ONE, -_ONE, 0): 90,
    (-_ONE, 0, 0, -_ONE): 180,
    (0, -_ONE, _ONE, 0): 270,
}
_CANONICAL: dict[int, DisplayRotation] = {0: 0, 90: 90, 180: 180, 270: 270}


def _rotation_from_matrix(matrix: Sequence[int]) -> DisplayRotation:
    if len(matrix) != 9:
        raise ValueError("display matrix must have nine fixed-point entries")
    a, b, u, c, d, v, _x, _y, w = matrix
    rotation = _QUARTER_TURNS.get((a, b, c, d))
    if rotation is None or (u, v, w) != (0, 0, _W):
        raise ValueError("display matrix must be an unmirrored, unscaled quarter-turn")
    return rotation


def _rotation_from_tag(tag: str) -> DisplayRotation:
    if re.fullmatch(r"[+-]?[0-9]+", tag):
        rotation = _CANONICAL.get(int(tag) % 360)
        if rotation is not None:
            return rotation
    raise ValueError("rotate tag must be a whole number of quarter-turns in degrees")


def normalize_display_rotation(
    display_matrix: Sequence[int] | None, rotate_tag: str | None
) -> DisplayRotation:
    """Choose one rotation source: the matrix if present, else the tag, else none.

    An unsupported matrix is an error rather than a reason to trust the tag.
    """
    if display_matrix is not None:
        return _rotation_from_matrix(display_matrix)
    if rotate_tag is not None:
        return _rotation_from_tag(rotate_tag)
    return 0


def resolve_display_geometry(
    encoded_width: int,
    encoded_height: int,
    sample_aspect_ratio: Rational,
    *,
    display_matrix: Sequence[int] | None = None,
    rotate_tag: str | None = None,
) -> DisplayGeometry:
    """Apply the normalized rotation exactly once to encoded dimensions."""
    rotation = normalize_display_rotation(display_matrix, rotate_tag)
    return DisplayGeometry.from_encoded(
        encoded_width, encoded_height, sample_aspect_ratio, rotation
    )
