"""EXIF orientation: how to turn the stored picture to display it.

Phones and photo editors often store the pixels sideways and write the turn
into the EXIF Orientation tag. A browser applies it to the original, but
anything the app renders itself (thumbnails, previews) and the dimensions the
grid sorts and filters on have to apply it too.
"""

from PIL import Image, ImageOps

ORIENTATION_TAG = 0x0112

# Everything but 1 says the stored pixels are not the displayed ones.
_ORIENTED = {2, 3, 4, 5, 6, 7, 8}

# A quarter turn or a mirror across a diagonal exchanges width and height.
_SWAPPED_SIDES = {5, 6, 7, 8}


def orientation_tag(image: Image.Image) -> int:
    """The EXIF Orientation tag, or 1 (upright, the default) when the file
    has none, or the tag cannot be read."""
    try:
        return int(image.getexif().get(ORIENTATION_TAG, 1))
    except Exception:
        return 1


def upright(image: Image.Image) -> Image.Image:
    """The image turned as its Orientation tag says: a transposed copy when
    it has one, and the image itself otherwise. A copy in that case would
    hold the decoded pixels twice."""
    if orientation_tag(image) in _ORIENTED:
        turned = ImageOps.exif_transpose(image)
        return image if turned is None else turned
    return image


def display_size(image: Image.Image) -> tuple[int, int]:
    """The width and height of the displayed picture: the sides exchange
    for the quarter turns."""
    width, height = image.size
    if orientation_tag(image) in _SWAPPED_SIDES:
        return height, width
    return width, height
