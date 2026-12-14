from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import zlib
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPT_DIR))

from telegram_media import ASSETS_ROOT, PNG_SIGNATURE, REPOSITORY_ROOT, TelegramMediaError, resolve_photo_asset, telegram_lengths  # noqa: E402


BATCH_ASSETS = Path("publishing/assets/telegram_tools_2026-12-14")


def _png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    checksum = zlib.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", checksum)


class TelegramMediaTests(unittest.TestCase):
    def test_campaign_png_assets_are_complete_and_within_upload_limits(self) -> None:
        paths = sorted((REPOSITORY_ROOT / BATCH_ASSETS).glob("*.png"))
        self.assertEqual(len(paths), 10)
        for path in paths:
            relative_path = path.relative_to(REPOSITORY_ROOT).as_posix()
            with self.subTest(path=path.name):
                asset = resolve_photo_asset(relative_path)
                self.assertEqual((asset.width, asset.height), (1200, 896))
                self.assertLessEqual(asset.size, 10_000_000)
                self.assertEqual(asset.sha256, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_sha256_mismatch_is_rejected(self) -> None:
        path = "publishing/assets/telegram_tools_2026-12-14/claude-code.png"
        with self.assertRaisesRegex(TelegramMediaError, "SHA-256 does not match"):
            resolve_photo_asset(path, "0" * 64)

    def test_photo_path_must_stay_under_publishing_assets(self) -> None:
        for value in ("/etc/passwd", "publishing/assets/../../README.md", "README.md"):
            with self.subTest(value=value), self.assertRaises(TelegramMediaError):
                resolve_photo_asset(value)

    def test_corrupt_png_is_rejected_after_the_signature(self) -> None:
        with tempfile.NamedTemporaryFile(dir=ASSETS_ROOT, suffix=".png") as temp_file:
            temp_file.write(PNG_SIGNATURE + b"not-a-png")
            temp_file.flush()
            relative_path = Path(temp_file.name).resolve().relative_to(REPOSITORY_ROOT).as_posix()
            with self.assertRaises(TelegramMediaError):
                resolve_photo_asset(relative_path)

    def test_extreme_png_dimensions_are_rejected_before_decompression(self) -> None:
        width = height = 2**32 - 1
        ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
        png_data = (
            PNG_SIGNATURE
            + _png_chunk(b"IHDR", ihdr)
            + _png_chunk(b"IDAT", zlib.compress(b""))
            + _png_chunk(b"IEND", b"")
        )
        with tempfile.NamedTemporaryFile(dir=ASSETS_ROOT, suffix=".png") as temp_file:
            temp_file.write(png_data)
            temp_file.flush()
            relative_path = Path(temp_file.name).resolve().relative_to(REPOSITORY_ROOT).as_posix()
            with self.assertRaisesRegex(TelegramMediaError, "dimensions exceed"):
                resolve_photo_asset(relative_path)

    def test_symlink_cannot_escape_the_assets_directory(self) -> None:
        target = Path("/etc/hosts")
        if not target.is_file():
            self.skipTest("No outside file is available to exercise symlink containment.")
        with tempfile.TemporaryDirectory(dir=ASSETS_ROOT) as temp_dir:
            link = Path(temp_dir) / "outside.png"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError):
                self.skipTest("The temporary filesystem does not support symlinks.")
            # Pass the symlink itself; resolution must reject its outside target.
            relative_path = link.relative_to(REPOSITORY_ROOT).as_posix()
            with self.assertRaisesRegex(TelegramMediaError, "inside publishing/assets"):
                resolve_photo_asset(relative_path)

    def test_caption_lengths_use_code_points_and_utf16_units(self) -> None:
        self.assertEqual(telegram_lengths("أ🙂"), (2, 3))


if __name__ == "__main__":
    unittest.main()
