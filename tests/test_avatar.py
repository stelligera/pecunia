"""Tests of the structural avatar PNG check (`pecunia.avatar`).

Run from the repository root (see docs/TESTING.md):
    .\\.venv\\Scripts\\python.exe -B -E -s -m unittest tests.test_avatar -v

Every PNG is synthetic and built here with `struct` and `zlib` (no image library). `png()` produces the same shape
as the PNG files Chromium produces for the avatar (IHDR, one or more IDAT, IEND); keyword arguments add or alter single
chunks.
The check never decodes pixels, so these tests prove structure only, never that an image renders.
"""

from __future__ import annotations

import struct
import unittest
import zlib

from pecunia.avatar import AVATAR_MAX_BYTES, check_avatar_png
from pecunia.storage import StorageError

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def chunk(kind: bytes, body: bytes = b"", *, crc: int | None = None) -> bytes:
    crc = zlib.crc32(kind + body) if crc is None else crc
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", crc)


def ihdr(width: int = 4, height: int = 3, bit_depth: int = 8, colour_type: int = 6, compression: int = 0,
         filter_method: int = 0, interlace: int = 0) -> bytes:
    return chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, bit_depth, colour_type, compression, filter_method,
                                      interlace))


def image_data(width: int, height: int, colour_type: int) -> bytes:
    """Compressed rows: filter byte 0, then one byte per sample (never decoded by the check, but well formed)."""
    row = b"\x00" + bytes(index % 256 for index in range(width * CHANNELS[colour_type]))
    return zlib.compress(row * height)


def png(width: int = 4, height: int = 3, colour_type: int = 6, *, before_idat: list[bytes] = (), idat_parts: int = 2,
        after_idat: list[bytes] = (), header: bytes | None = None, end: bytes | None = None, interlace: int = 0) -> bytes:
    """A synthetic PNG: IHDR, extra chunks, the image data split into `idat_parts` IDAT chunks, extra chunks, IEND."""
    data = image_data(width, height, colour_type)
    size = -(-len(data) // idat_parts)
    idats = b"".join(chunk(b"IDAT", data[i:i + size]) for i in range(0, len(data), size))
    return (SIGNATURE + (header or ihdr(width, height, colour_type=colour_type, interlace=interlace))
            + b"".join(before_idat) + idats + b"".join(after_idat) + (chunk(b"IEND") if end is None else end))


def png_of_size(size: int) -> bytes:
    """A valid PNG of exactly `size` bytes: empty IDAT chunks (12 bytes each, legal PNG) fill the gap; the width is
    chosen so that the gap is a multiple of 12."""
    for width in range(1, 100):
        base = png(width, 16, idat_parts=1)
        gap = size - len(base)
        if gap >= 0 and gap % 12 == 0:
            return base[:-12] + chunk(b"IDAT") * (gap // 12) + base[-12:]
    raise AssertionError("no width gives a gap that is a multiple of 12")


PALETTE = chunk(b"PLTE", bytes(range(12)))  # 4 RGB entries


class AvatarPngTestCase(unittest.TestCase):
    def assertAccepted(self, data: bytes) -> None:
        self.assertEqual(check_avatar_png(data), bytes(data))

    def assertRefused(self, data: object, reason: str) -> StorageError:
        with self.assertRaises(StorageError) as caught:
            check_avatar_png(data)
        self.assertEqual(caught.exception.code, "profile.avatar_invalid")
        self.assertIn(reason, str(caught.exception))
        return caught.exception


class AcceptedImages(AvatarPngTestCase):
    def test_every_allowed_colour_type_and_transparency_form(self) -> None:
        cases = {
            "grey": png(colour_type=0),
            "grey + tRNS": png(colour_type=0, before_idat=[chunk(b"tRNS", b"\x00\x05")]),
            "RGB": png(colour_type=2),
            "RGB + tRNS": png(colour_type=2, before_idat=[chunk(b"tRNS", b"\x00\x01\x00\x02\x00\xff")]),
            "palette": png(colour_type=3, before_idat=[PALETTE]),
            "palette + tRNS": png(colour_type=3, before_idat=[PALETTE, chunk(b"tRNS", b"\x00\x80\xff\x10")]),
            "grey + alpha": png(colour_type=4),
            "RGBA (Chromium avatar shape)": png(colour_type=6),
            "interlaced": png(interlace=1),
            "one IDAT": png(idat_parts=1),
            "five IDAT": png(idat_parts=5),
            "an empty IDAT after the data": SIGNATURE + ihdr() + chunk(b"IDAT", image_data(4, 3, 6)) + chunk(b"IDAT")
                                            + chunk(b"IEND"),
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.assertAccepted(data)

    def test_sizes_from_one_pixel_to_512_rectangles_included(self) -> None:
        for width, height in ((1, 1), (512, 512), (512, 1), (1, 512), (300, 200), (150, 512), (512, 3)):
            with self.subTest(f"{width}x{height}"):
                self.assertAccepted(png(width, height))

    def test_exactly_two_mib_is_accepted_and_one_byte_more_is_not(self) -> None:
        exact = png_of_size(AVATAR_MAX_BYTES)
        self.assertEqual(len(exact), AVATAR_MAX_BYTES)
        self.assertAccepted(exact)
        self.assertRefused(exact + b"\x00", "between 1 byte and 2 MiB")  # the size is checked before the structure

    def test_a_bytearray_is_copied_into_immutable_bytes(self) -> None:
        source = bytearray(png())
        result = check_avatar_png(source)
        self.assertIsInstance(result, bytes)
        source[20] ^= 0xFF  # changing the caller's buffer afterwards cannot change what was checked
        self.assertEqual(result, png())


class RefusedInput(AvatarPngTestCase):
    def test_wrong_types_empty_and_oversized_input(self) -> None:
        for value in ("text", None, 5, [1, 2], memoryview(png())):
            with self.subTest(type(value).__name__):
                self.assertRefused(value, "binary PNG data")
        self.assertRefused(b"", "between 1 byte and 2 MiB")
        self.assertRefused(b"\x89PNG" + b"\x00" * AVATAR_MAX_BYTES, "between 1 byte and 2 MiB")

    def test_jpeg_gif_and_damaged_signatures(self) -> None:
        jpeg = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
        for label, data in {"JPEG": jpeg, "GIF": b"GIF89a" + b"\x00" * 20, "signature only half": SIGNATURE[:4],
                            "wrong byte": b"\x89PNG\r\n\x1a\x0b" + png()[8:]}.items():
            with self.subTest(label):
                self.assertRefused(data, "not a PNG file")
        self.assertRefused(SIGNATURE, "truncated or IEND is missing")

    def test_header_rules(self) -> None:
        cases = {
            "IHDR not first": (SIGNATURE + chunk(b"IDAT", b"x") + ihdr() + chunk(b"IEND"), "IHDR must be the first"),
            "IHDR twice": (png(before_idat=[ihdr()]), "only once"),
            "IHDR 12 bytes": (png(header=chunk(b"IHDR", ihdr()[8:20])), "13 bytes"),
            "IHDR 14 bytes": (png(header=chunk(b"IHDR", ihdr()[8:21] + b"\x00")), "13 bytes"),
            "width 0": (png(header=ihdr(width=0)), "1 to 512"),
            "height 0": (png(header=ihdr(height=0)), "1 to 512"),
            "width 513": (png(header=ihdr(width=513)), "1 to 512"),
            "height 513": (png(header=ihdr(height=513)), "1 to 512"),
            "16-bit": (png(header=ihdr(bit_depth=16)), "bit depth must be 8"),
            "1-bit": (png(header=ihdr(bit_depth=1, colour_type=0)), "bit depth must be 8"),
            "colour type 1": (png(header=ihdr(colour_type=1)), "colour type"),
            "colour type 5": (png(header=ihdr(colour_type=5)), "colour type"),
            "colour type 7": (png(header=ihdr(colour_type=7)), "colour type"),
            "compression 1": (png(header=ihdr(compression=1)), "standard value"),
            "filter 1": (png(header=ihdr(filter_method=1)), "standard value"),
            "interlace 2": (png(header=ihdr(interlace=2)), "standard value"),
        }
        for label, (data, reason) in cases.items():
            with self.subTest(label):
                self.assertRefused(data, reason)

    def test_crc_lengths_truncation_and_end_of_file(self) -> None:
        good = png()
        ihdr_crc_at = 8 + 8 + 13
        cases = {
            "CRC of IHDR": (good[:ihdr_crc_at] + bytes([good[ihdr_crc_at] ^ 1]) + good[ihdr_crc_at + 1:], "wrong CRC"),
            "CRC of IDAT": (SIGNATURE + ihdr() + chunk(b"IDAT", image_data(4, 3, 6), crc=0) + chunk(b"IEND"),
                            "wrong CRC"),
            "CRC of IEND": (good[:-4] + b"\x00\x00\x00\x00", "wrong CRC"),
            "IDAT data byte changed": (good[:42] + bytes([good[42] ^ 0x55]) + good[43:], "wrong CRC"),
            "truncated chunk header": (good[:8 + 25 + 5], "truncated or IEND is missing"),
            "truncated chunk data": (good[:-20], "truncated"),
            "IEND missing": (good[:-12], "truncated or IEND is missing"),
            "length larger than the data": (good[:-12] + struct.pack(">I", 1000) + b"IEND" + b"\x00" * 4, "truncated"),
            "length beyond the PNG limit": (good[:-12] + struct.pack(">I", 0xFFFFFFF0) + b"IEND" + b"\x00" * 4,
                                            "truncated"),
            "IEND not empty": (good[:-12] + chunk(b"IEND", b"\x00"), "IEND must be empty"),
            "no IDAT": (SIGNATURE + ihdr() + chunk(b"IEND"), "IDAT) is missing"),
            "bytes after IEND": (good + b"\x00", "bytes follow the IEND"),
            "a second PNG after IEND": (good + good, "bytes follow the IEND"),
        }
        for label, (data, reason) in cases.items():
            with self.subTest(label):
                self.assertRefused(data, reason)

    def test_metadata_chunks_are_refused_alone_and_anywhere(self) -> None:
        payload = b"Comment\x00private text 1234"
        for kind in (b"eXIf", b"tEXt", b"iTXt", b"zTXt"):
            for where in ("before IDAT", "after IDAT"):
                with self.subTest(f"{kind.decode()} {where}"):
                    extra = [chunk(kind, payload)]
                    data = png(before_idat=extra) if where == "before IDAT" else png(after_idat=extra)
                    error = self.assertRefused(data, f"metadata chunk {kind.decode()}")
                    self.assertNotIn("private text", str(error))

    def test_every_other_chunk_type_is_refused(self) -> None:
        kinds = [b"iCCP", b"gAMA", b"cHRM", b"sRGB", b"sBIT", b"pHYs", b"tIME", b"bKGD", b"hIST", b"sPLT", b"cICP",
                 b"mDCV", b"cLLI", b"acTL", b"fcTL", b"fdAT", b"prVt", b"ABCD", b"\x00\x00\x00\x00", b"vpAg"]
        for kind in kinds:
            with self.subTest(repr(kind)):
                self.assertRefused(png(before_idat=[chunk(kind, b"\x00\x00\x00\x01")]), "chunk type that is not allowed")

    def test_palette_rules(self) -> None:
        cases = {
            "palette image without PLTE": (png(colour_type=3), "needs a PLTE"),
            "PLTE in RGB": (png(colour_type=2, before_idat=[PALETTE]), "only in a palette image"),
            "PLTE in RGBA": (png(colour_type=6, before_idat=[PALETTE]), "only in a palette image"),
            "PLTE in grey": (png(colour_type=0, before_idat=[PALETTE]), "only in a palette image"),
            "PLTE after IDAT": (png(colour_type=3, after_idat=[PALETTE]), "before tRNS and the image data"),
            "PLTE twice": (png(colour_type=3, before_idat=[PALETTE, PALETTE]), "before tRNS and the image data"),
            "PLTE after tRNS": (png(colour_type=3, before_idat=[chunk(b"tRNS", b"\x00"), PALETTE]), "tRNS does not match"),
            "PLTE empty": (png(colour_type=3, before_idat=[chunk(b"PLTE")]), "1 to 256 RGB entries"),
            "PLTE not a multiple of 3": (png(colour_type=3, before_idat=[chunk(b"PLTE", b"\x00" * 4)]), "1 to 256 RGB"),
            "PLTE of 257 entries": (png(colour_type=3, before_idat=[chunk(b"PLTE", b"\x00" * 771)]), "1 to 256 RGB"),
        }
        for label, (data, reason) in cases.items():
            with self.subTest(label):
                self.assertRefused(data, reason)
        self.assertAccepted(png(colour_type=3, before_idat=[chunk(b"PLTE", b"\x01" * 768)]))

    def test_transparency_rules(self) -> None:
        cases = {
            "tRNS with alpha (grey + alpha)": png(colour_type=4, before_idat=[chunk(b"tRNS", b"\x00\x05")]),
            "tRNS with alpha (RGBA)": png(colour_type=6, before_idat=[chunk(b"tRNS", b"\x00\x05")]),
            "grey tRNS of 1 byte": png(colour_type=0, before_idat=[chunk(b"tRNS", b"\x05")]),
            "grey tRNS above 255": png(colour_type=0, before_idat=[chunk(b"tRNS", b"\x01\x00")]),
            "RGB tRNS of 2 bytes": png(colour_type=2, before_idat=[chunk(b"tRNS", b"\x00\x05")]),
            "RGB tRNS above 255": png(colour_type=2, before_idat=[chunk(b"tRNS", b"\x00\x01\x01\x00\x00\x02")]),
            "palette tRNS before PLTE": png(colour_type=3, before_idat=[chunk(b"tRNS", b"\x80"), PALETTE]),
            "palette tRNS longer than the palette": png(colour_type=3, before_idat=[PALETTE, chunk(b"tRNS", b"\x80" * 5)]),
            "palette tRNS empty": png(colour_type=3, before_idat=[PALETTE, chunk(b"tRNS")]),
        }
        for label, data in cases.items():
            with self.subTest(label):
                self.assertRefused(data, "tRNS does not match")
        twice = png(colour_type=0, before_idat=[chunk(b"tRNS", b"\x00\x05"), chunk(b"tRNS", b"\x00\x05")])
        self.assertRefused(twice, "tRNS must appear once")
        after = png(colour_type=0, after_idat=[chunk(b"tRNS", b"\x00\x05")])
        self.assertRefused(after, "tRNS must appear once")
        between = SIGNATURE + ihdr(colour_type=0) + chunk(b"IDAT", b"x") + chunk(b"tRNS", b"\x00\x05") + chunk(
            b"IDAT", b"y") + chunk(b"IEND")
        self.assertRefused(between, "tRNS must appear once")  # also proves that IDAT chunks must be consecutive


if __name__ == "__main__":
    unittest.main()
