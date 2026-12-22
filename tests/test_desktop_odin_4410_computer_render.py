"""Odin 4.41.0's tests/test_computer_render.py: the cases his 4.37.0 to 4.41.0 changed or added."""

import random
from fractions import Fraction
from io import BytesIO

import pytest

from src.computer import render
from src.computer.geometry import SourceGeometry
from src.computer.vision import (
    BOX_RASTER_VERSION,
    MAX_PNG_BYTES,
    FrameCrop,
    frame_summary,
    observation_image,
)


def source(width, height):
    return SourceGeometry("source_1", 2, 3, width, height)


def rendered(pixels, geometry, **kwargs):
    return render.render_frame(
        pixels, geometry, observation_id="obs_1", session_id="session_1",
        generation=1, captured_monotonic_ns=1234, **kwargs,
    )


def decode(result):
    image_module = pytest.importorskip("PIL.Image")
    with image_module.open(BytesIO(result.png)) as image:
        image.load()
        return image.copy()


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
@pytest.mark.parametrize("mode", ["RGB", "RGBA"])
def test_every_pixel_matches_box_after_crop_and_rotation_with_exact_center_geometry(rotation, mode):
    image_module = pytest.importorskip("PIL.Image")
    width, height = 19, 13
    colors = [tuple((x * 11, y * 17, (x + y) * 7, 50 + x + y)[:len(mode)])
              for y in range(height) for x in range(width)]
    pixels = bytes(channel for color in colors for channel in color)
    result = rendered(pixels, source(width, height), mode=mode, rotation=rotation,
                      crop=FrameCrop(3, 2, 13, 9), max_size=(8, 8))
    m = result.metadata
    # Odd dimensions force half-up rounding and unequal effective axis ratios.
    assert (m.width, m.height) == ((8, 6) if rotation in (0, 180) else (6, 8))
    assert m.raster_version == BOX_RASTER_VERSION == "box-v1"
    assert frame_summary(observation_image(result.png, m))["raster_version"] == "box-v1"
    with (
        image_module.frombytes(mode, (width, height), pixels) as full,
        full.crop((3, 2, 16, 11)) as crop,
        crop.rotate(-rotation, expand=True) as rotated,
        rotated.resize((m.width, m.height), image_module.Resampling.BOX) as expected,
        decode(result) as image,
    ):
        assert image.tobytes() == expected.tobytes()
        center_pixels = []
        for y in range(m.height):
            for x in range(m.width):
                rx = Fraction((2 * x + 1) * rotated.width, 2 * m.width)
                ry = Fraction((2 * y + 1) * rotated.height, 2 * m.height)
                local_x, local_y = {
                    0: (rx, ry), 90: (ry, 9 - rx),
                    180: (13 - rx, 9 - ry), 270: (13 - ry, rx),
                }[rotation]
                center = (x + Fraction(1, 2), y + Fraction(1, 2))
                sx, sy = m.delivered_to_source.map_point(*center)
                assert (sx, sy) == (3 + local_x, 2 + local_y)
                assert m.delivered_to_source.inverse().map_point(sx, sy) == center
                center_pixels.extend(colors[int(sy) * width + int(sx)])
        # A regression to sampling the exact mapped center has different colors
        # in every rotation and mode, even though its click transform is valid.
        assert image.tobytes() != bytes(center_pixels)
    observation_image(result.png, m)


def test_random_rgba_png_forces_bounded_further_downsampling():
    image_module = pytest.importorskip("PIL.Image")
    pixels = random.Random(741).randbytes(2000 * 1000 * 4)
    result = rendered(pixels, source(2000, 1000), mode="RGBA", max_size=(2000, 1000))
    assert 1 < result.encode_attempts <= render.MAX_ENCODE_ATTEMPTS
    assert len(result.png) <= MAX_PNG_BYTES
    assert result.metadata.width * result.metadata.height < 2_000_000
    with (
        decode(result) as image,
        image_module.frombytes("RGBA", (2000, 1000), pixels) as original,
        original.resize(image.size, image_module.Resampling.BOX) as direct,
        original.resize(image.size, image_module.Resampling.NEAREST) as nearest,
    ):
        assert image.tobytes() == direct.tobytes()
        assert image.tobytes() != nearest.tobytes()
    assert result.metadata.delivered_to_source.map_point(
        result.metadata.width, result.metadata.height
    ) == (2000, 1000)
    observation_image(result.png, result.metadata)


def test_pillow_decodes_only_requested_crop_from_strided_original(monkeypatch):
    image_module = pytest.importorskip("PIL.Image")
    original = image_module.frombytes
    pixels = b"abc" * 1920 * 1080
    crop = FrameCrop(117, 53, 1340, 820)
    seen = []

    def bounded(mode, size, data, *args, **kwargs):
        seen.append(size)
        assert isinstance(data, memoryview) and data.obj is pixels
        assert args == ("raw", "RGB", 1920 * 3, 1) and not kwargs
        assert len(data) == ((crop.height - 1) * 1920 + crop.width) * 3
        return original(mode, size, data, *args, **kwargs)

    monkeypatch.setattr(image_module, "frombytes", bounded)
    result = rendered(pixels, source(1920, 1080), mode="RGB", crop=crop, max_size=(200, 200))
    # Neither a full-source allocation nor the old pre-sampled delivered raster.
    assert seen == [(1340, 820)]
    assert (result.metadata.width, result.metadata.height) == (200, 122)
    with decode(result) as image:
        assert image.tobytes() == b"abc" * 200 * 122
