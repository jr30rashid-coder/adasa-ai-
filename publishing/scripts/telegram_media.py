#!/usr/bin/env python3
"""Safe local media validation shared by Telegram draft and queue validators."""

from __future__ import annotations

import hashlib
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
ASSETS_ROOT = (REPOSITORY_ROOT / "publishing" / "assets").resolve()
MAX_PHOTO_BYTES = 10_000_000
MAX_CAPTION_CHARS = 1024
MAX_PHOTO_DIMENSION_SUM = 10_000
MAX_PHOTO_ASPECT_RATIO = 20
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
JPEG_SOF_MARKERS = {
    0xC0,
    0xC1,
    0xC2,
    0xC3,
    0xC5,
    0xC6,
    0xC7,
    0xC9,
    0xCA,
    0xCB,
    0xCD,
    0xCE,
    0xCF,
}


class TelegramMediaError(ValueError):
    """Safe-to-display invalid photo or caption details."""


@dataclass(frozen=True)
class PhotoAsset:
    path: Path
    mime_type: str
    size: int
    width: int
    height: int
    sha256: str


def telegram_lengths(text: str) -> tuple[int, int]:
    """Return Unicode code points and UTF-16 code units, never UTF-8 bytes."""
    return len(text), len(text.encode("utf-16-le")) // 2


def _png_expected_bytes(width: int, height: int, bit_depth: int, color_type: int, interlace: int) -> int:
    channels_by_type = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    valid_bit_depths = {
        0: {1, 2, 4, 8, 16},
        2: {8, 16},
        3: {1, 2, 4, 8},
        4: {8, 16},
        6: {8, 16},
    }
    if color_type not in channels_by_type or bit_depth not in valid_bit_depths[color_type]:
        raise TelegramMediaError("photo_path has an unsupported PNG bit depth or color type.")

    channels = channels_by_type[color_type]

    def pass_bytes(pass_width: int, pass_height: int) -> int:
        if pass_width <= 0 or pass_height <= 0:
            return 0
        row_bytes = (pass_width * channels * bit_depth + 7) // 8
        return pass_height * (row_bytes + 1)  # one PNG filter byte per row

    if interlace == 0:
        return pass_bytes(width, height)
    if interlace != 1:
        raise TelegramMediaError("photo_path has an invalid PNG interlace method.")

    adam7 = (
        (0, 0, 8, 8),
        (4, 0, 8, 8),
        (0, 4, 4, 8),
        (2, 0, 4, 4),
        (0, 2, 2, 4),
        (1, 0, 2, 2),
        (0, 1, 1, 2),
    )
    expected = 0
    for start_x, start_y, step_x, step_y in adam7:
        pass_width = max(0, (width - start_x + step_x - 1) // step_x)
        pass_height = max(0, (height - start_y + step_y - 1) // step_y)
        expected += pass_bytes(pass_width, pass_height)
    return expected


def _png_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 33 or data[:8] != PNG_SIGNATURE:
        raise TelegramMediaError("photo_path must contain a valid PNG image.")

    offset = 8
    width = height = 0
    bit_depth = color_type = interlace = -1
    saw_ihdr = False
    saw_idat = False
    idat_chunks: list[bytes] = []
    saw_iend = False

    while offset < len(data):
        if offset + 12 > len(data):
            raise TelegramMediaError("photo_path contains a truncated PNG chunk.")
        length = struct.unpack_from(">I", data, offset)[0]
        chunk_end = offset + 12 + length
        if chunk_end > len(data):
            raise TelegramMediaError("photo_path contains a truncated PNG chunk.")

        chunk_type = data[offset + 4 : offset + 8]
        chunk_data = data[offset + 8 : offset + 8 + length]
        expected_crc = struct.unpack_from(">I", data, offset + 8 + length)[0]
        actual_crc = zlib.crc32(chunk_type)
        actual_crc = zlib.crc32(chunk_data, actual_crc) & 0xFFFFFFFF
        if actual_crc != expected_crc:
            raise TelegramMediaError("photo_path contains a PNG chunk with an invalid checksum.")

        if not saw_ihdr:
            if chunk_type != b"IHDR" or length != 13:
                raise TelegramMediaError("photo_path has an invalid PNG header.")
            width, height, bit_depth, color_type, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunk_data)
            if compression != 0 or filtering != 0:
                raise TelegramMediaError("photo_path uses an unsupported PNG compression or filter method.")
            saw_ihdr = True
        elif chunk_type == b"IHDR":
            raise TelegramMediaError("photo_path contains a duplicate PNG header.")
        elif chunk_type == b"IDAT":
            if saw_iend:
                raise TelegramMediaError("photo_path contains image data after the PNG end marker.")
            saw_idat = True
            idat_chunks.append(chunk_data)
        elif chunk_type == b"IEND":
            if length != 0 or not saw_idat:
                raise TelegramMediaError("photo_path has an invalid PNG end marker.")
            saw_iend = True
            offset = chunk_end
            break
        elif chunk_type in {b"acTL", b"fcTL", b"fdAT"}:
            raise TelegramMediaError("animated PNG files are not accepted as static Telegram photos.")

        offset = chunk_end

    if not saw_ihdr or not saw_iend or offset != len(data):
        raise TelegramMediaError("photo_path is incomplete or contains trailing data after the PNG image.")
    if width <= 0 or height <= 0:
        raise TelegramMediaError("photo_path must have non-zero image dimensions.")
    if width + height > MAX_PHOTO_DIMENSION_SUM or max(width / height, height / width) > MAX_PHOTO_ASPECT_RATIO:
        raise TelegramMediaError("image dimensions exceed Telegram photo constraints.")

    expected_raw_bytes = _png_expected_bytes(width, height, bit_depth, color_type, interlace)
    compressed = b"".join(idat_chunks)
    if not compressed:
        raise TelegramMediaError("photo_path contains no PNG image data.")

    decoder = zlib.decompressobj()
    try:
        decoded = decoder.decompress(compressed, expected_raw_bytes + 1)
        if len(decoded) > expected_raw_bytes or decoder.unconsumed_tail:
            raise TelegramMediaError("photo_path expands beyond its declared PNG dimensions.")
        decoded += decoder.flush()
    except zlib.error:
        raise TelegramMediaError("photo_path contains invalid compressed PNG image data.") from None

    if not decoder.eof or decoder.unused_data or len(decoded) != expected_raw_bytes:
        raise TelegramMediaError("photo_path contains incomplete or malformed PNG image data.")
    return width, height


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    if len(data) < 4 or data[:2] != b"\xff\xd8" or not data.endswith(b"\xff\xd9"):
        raise TelegramMediaError("photo_path must contain a complete JPEG image.")

    offset = 2
    while offset < len(data) - 2:
        if data[offset] != 0xFF:
            raise TelegramMediaError("photo_path has an invalid JPEG marker sequence.")
        while offset < len(data) and data[offset] == 0xFF:
            offset += 1
        if offset >= len(data):
            break

        marker = data[offset]
        offset += 1
        if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
            continue
        if marker == 0xDA:  # Start of compressed scan data.
            break
        if offset + 2 > len(data):
            break

        segment_length = int.from_bytes(data[offset : offset + 2], "big")
        if segment_length < 2 or offset + segment_length > len(data):
            break
        if marker in JPEG_SOF_MARKERS:
            if segment_length < 7:
                break
            height = int.from_bytes(data[offset + 3 : offset + 5], "big")
            width = int.from_bytes(data[offset + 5 : offset + 7], "big")
            return width, height
        offset += segment_length

    raise TelegramMediaError("photo_path is missing JPEG dimensions.")


def resolve_photo_asset(value: object, expected_sha256: object = None) -> PhotoAsset:
    """Resolve and validate a PNG/JPEG under publishing/assets/ for Telegram upload."""
    if not isinstance(value, str) or not value.strip():
        raise TelegramMediaError("must be a non-empty relative path under publishing/assets/.")

    reference = Path(value)
    if reference.is_absolute() or ".." in reference.parts:
        raise TelegramMediaError("must be a relative path under publishing/assets/.")

    try:
        target = (REPOSITORY_ROOT / reference).resolve(strict=True)
        target.relative_to(ASSETS_ROOT)
    except (OSError, RuntimeError, ValueError):
        raise TelegramMediaError("must point to an existing file inside publishing/assets/.") from None

    if not target.is_file():
        raise TelegramMediaError("must point to an existing regular file inside publishing/assets/.")

    extension = target.suffix.lower()
    if extension not in {".png", ".jpg", ".jpeg"}:
        raise TelegramMediaError("must use a .png, .jpg, or .jpeg image file.")

    try:
        size = target.stat().st_size
    except OSError:
        raise TelegramMediaError("could not read the photo file metadata.") from None
    if size <= 0 or size > MAX_PHOTO_BYTES:
        raise TelegramMediaError(f"must be between 1 and {MAX_PHOTO_BYTES:,} bytes for direct Telegram upload.")

    try:
        data = target.read_bytes()
    except OSError:
        raise TelegramMediaError("could not read the photo file.") from None
    if len(data) != size:
        raise TelegramMediaError("changed while being read; retry validation before sending.")

    if data.startswith(PNG_SIGNATURE):
        if extension != ".png":
            raise TelegramMediaError("file extension does not match the PNG content.")
        mime_type = "image/png"
        width, height = _png_dimensions(data)
    elif data.startswith(b"\xff\xd8"):
        if extension not in {".jpg", ".jpeg"}:
            raise TelegramMediaError("file extension does not match the JPEG content.")
        mime_type = "image/jpeg"
        width, height = _jpeg_dimensions(data)
    else:
        raise TelegramMediaError("must contain PNG or JPEG image data.")

    if width <= 0 or height <= 0:
        raise TelegramMediaError("must have non-zero image dimensions.")
    if width + height > MAX_PHOTO_DIMENSION_SUM or max(width / height, height / width) > MAX_PHOTO_ASPECT_RATIO:
        raise TelegramMediaError("image dimensions exceed Telegram photo constraints.")

    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not SHA256_RE.fullmatch(expected_sha256):
            raise TelegramMediaError("photo_sha256 must be a lowercase SHA-256 digest.")
        if digest != expected_sha256:
            raise TelegramMediaError("photo file SHA-256 does not match photo_sha256.")

    return PhotoAsset(
        path=target,
        mime_type=mime_type,
        size=size,
        width=width,
        height=height,
        sha256=digest,
    )
