"""
System logos for the game browser.

The box publishes each system's logo from its EmulationStation theme, mostly
as SVG, which the Remote cannot show. This turns a logo into a square PNG tile:
the logo centred with a margin, on a light background for a dark logo and a
dark background for a light one, so every logo stays readable.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import io
import logging

import resvg_py
from PIL import Image, UnidentifiedImageError

_LOG = logging.getLogger(__name__)

TILE_SIZE = 512
"""Width and height of the finished tile, in pixels."""

LOGO_SIZE = 416
"""Largest width or height of the logo inside the tile, leaving a margin."""

LIGHT_BACKGROUND = (236, 239, 242, 255)
DARK_BACKGROUND = (28, 32, 38, 255)

LIGHT_LOGO_LUMINANCE = 170
"""Average brightness (0 to 255) above which a logo counts as light."""


def render_logo_tile(data: bytes) -> bytes | None:
    """
    Turn a logo (SVG, PNG or JPEG) into a square PNG tile.

    :return: the PNG, or None when the logo cannot be read
    """
    try:
        logo = Image.open(io.BytesIO(_to_raster(data))).convert("RGBA")
    except (OSError, ValueError, UnidentifiedImageError, RuntimeError) as err:
        _LOG.debug("Could not read a logo: %s", err)
        return None

    logo.thumbnail((LOGO_SIZE, LOGO_SIZE), Image.Resampling.LANCZOS)
    if logo.getbbox() is None:
        return None

    background = DARK_BACKGROUND if _is_light(logo) else LIGHT_BACKGROUND
    tile = Image.new("RGBA", (TILE_SIZE, TILE_SIZE), background)
    tile.alpha_composite(logo, ((TILE_SIZE - logo.width) // 2, (TILE_SIZE - logo.height) // 2))

    output = io.BytesIO()
    tile.convert("RGB").save(output, format="PNG", optimize=True)
    return output.getvalue()


def _to_raster(data: bytes) -> bytes:
    """Render an SVG logo to PNG bytes; pass PNG and JPEG through unchanged."""
    head = data[:512].lstrip().lower()
    if head.startswith((b"<svg", b"<?xml", b"<!--", b"<!doctype svg")):
        svg = data.decode("utf-8", errors="replace")
        # resvg_py is a compiled extension, which pylint cannot look inside.
        return resvg_py.svg_to_bytes(svg_string=svg, width=LOGO_SIZE * 2)  # pylint: disable=no-member
    return data


def _is_light(logo: Image.Image) -> bool:
    """Tell whether a logo's visible pixels are mostly light."""
    grey = logo.convert("LA")
    total = count = 0
    for luminance, alpha in grey.getdata():
        if alpha > 128:
            total += luminance
            count += 1
    return bool(count) and total / count > LIGHT_LOGO_LUMINANCE
