"""EXIF orientation: the picture is stored sideways, displayed upright."""

from pathlib import Path

import pytest
from PIL import Image

from tests.helpers import oriented_jpeg
from thalimage.core.orientation import display_size, upright


def test_a_file_without_an_orientation_tag_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "plain.jpg"
    Image.new("RGB", (40, 20), "red").save(path, format="JPEG")

    with Image.open(path) as img:
        # Not even a copy: the decoded pixels are not held twice.
        assert upright(img) is img
        assert display_size(img) == (40, 20)


@pytest.mark.parametrize("orientation", [5, 6, 7, 8])
def test_a_quarter_turn_swaps_the_displayed_sides(tmp_path: Path, orientation: int) -> None:
    path = tmp_path / f"turned-{orientation}.jpg"
    oriented_jpeg(path, orientation=orientation)

    with Image.open(path) as img:
        assert display_size(img) == (20, 40)
        turned = upright(img)
        assert turned is not img
        assert turned.size == (20, 40)


@pytest.mark.parametrize("orientation", [2, 3, 4])
def test_flips_and_a_half_turn_keep_the_sides(tmp_path: Path, orientation: int) -> None:
    path = tmp_path / f"flipped-{orientation}.jpg"
    oriented_jpeg(path, orientation=orientation)

    with Image.open(path) as img:
        assert display_size(img) == (40, 20)
        assert upright(img).size == (40, 20)
