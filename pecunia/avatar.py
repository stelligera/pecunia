"""Structural check of a profile avatar PNG. One pure function, no file access.

The browser re-encodes the user's photo into a small PNG; the engine still trusts nothing it receives and
accepts only a PNG with this exact shape:

- 1 byte to 2 MiB (2,097,152 bytes), checked before anything else is done with the data;
- the PNG signature, then chunks whose declared length fits inside the data and whose CRC-32 is correct;
- IHDR first and only once (13 bytes): width and height 1-512 each (not necessarily square), bit depth 8,
  colour type 0, 2, 3, 4 or 6, compression 0, filter 0, interlace 0 or 1 (the only values the PNG standard defines);
- only the chunk types in ALLOWED_CHUNKS. Text and metadata chunks (eXIf, tEXt, iTXt, zTXt) are refused wherever
  they are, and so is every other chunk, private or public (iCCP, gAMA, pHYs, tIME...): none of them is needed to show
  an avatar, and several can carry arbitrary data. The avatar PNGs Chromium produces contain only IHDR, IDAT and IEND;
- PLTE only for a palette image (colour type 3), where it is required; tRNS only in the form the colour type allows;
  both before the image data;
- at least one IDAT, all IDAT chunks consecutive, then IEND (empty) as the very last bytes.

What this does NOT prove: the compressed image data is not inflated and no pixel is decoded, so a structurally valid
file may still fail to render (the GUI then shows the initials), and nothing here can rule out hidden information in
the pixels. The check never repairs or re-encodes: a file is accepted exactly as given, or refused.
"""

from __future__ import annotations

import struct
import zlib

from pecunia.storage import StorageError

AVATAR_MAX_BYTES = 2 * 1024 * 1024
AVATAR_MAX_SIDE = 512
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
ALLOWED_CHUNKS = {b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"}
METADATA_CHUNKS = {b"eXIf", b"tEXt", b"iTXt", b"zTXt"}  # refused like any other extra chunk, named in the message
COLOUR_TYPES = {0, 2, 3, 4, 6}  # grey, RGB, palette, grey + alpha, RGBA; 1 and 5 do not exist
MAX_CHUNK_LENGTH = 2**31 - 1  # PNG standard limit for the length field


def check_avatar_png(data: object) -> bytes:
    """Return `data` as immutable bytes if it is an acceptable avatar PNG; otherwise raise
    `StorageError("profile.avatar_invalid")`. The message names the rule, never the content.

    Callers write the returned bytes: a bytearray could change after the check, the returned copy cannot.
    """
    if not isinstance(data, (bytes, bytearray)):
        _refuse("the avatar must be binary PNG data")
    if not 0 < len(data) <= AVATAR_MAX_BYTES:  # before any parsing or copying
        _refuse("the avatar must be between 1 byte and 2 MiB")
    data = bytes(data)
    if not data.startswith(PNG_SIGNATURE):
        _refuse("the avatar is not a PNG file")
    view = memoryview(data)  # chunk slices below are views: nothing is allocated from a declared length
    position = len(PNG_SIGNATURE)
    colour_type = None
    palette_entries = 0
    seen: list[bytes] = []
    while True:
        if position + 8 > len(data):
            _refuse("a chunk header is truncated or IEND is missing")
        length, kind = struct.unpack_from(">I4s", data, position)
        if length > MAX_CHUNK_LENGTH or position + 12 + length > len(data):
            _refuse("a chunk is truncated")
        body = view[position + 8:position + 8 + length]
        (stored_crc,) = struct.unpack_from(">I", data, position + 8 + length)
        if zlib.crc32(view[position + 4:position + 8 + length]) != stored_crc:  # CRC covers type and data
            _refuse("a chunk has a wrong CRC")
        position += 12 + length

        if kind in METADATA_CHUNKS:
            _refuse(f"metadata chunk {kind.decode('ascii')} is not allowed")
        if kind not in ALLOWED_CHUNKS:
            _refuse("the PNG contains a chunk type that is not allowed")
        if not seen and kind != b"IHDR":
            _refuse("IHDR must be the first chunk")
        if kind == b"IHDR":
            if seen:
                _refuse("IHDR must appear only once")
            colour_type = _check_header(body)
        # Only PLTE and tRNS may stand between IHDR and IDAT, and both are refused after the image data: so the IDAT
        # chunks are necessarily consecutive and only IEND can follow them.
        elif kind == b"PLTE":
            palette_entries = _check_palette(body, colour_type, seen)
        elif kind == b"tRNS":
            _check_transparency(body, colour_type, palette_entries, seen)
        elif kind == b"IEND":
            if length != 0:
                _refuse("IEND must be empty")
            if b"IDAT" not in seen:
                _refuse("the image data (IDAT) is missing")
            if colour_type == 3 and b"PLTE" not in seen:
                _refuse("a palette image needs a PLTE chunk")
            if position != len(data):
                _refuse("bytes follow the IEND chunk")
            return data
        seen.append(kind)


def _check_header(body: memoryview) -> int:
    """IHDR fields; returns the colour type."""
    if len(body) != 13:
        _refuse("IHDR must be 13 bytes long")
    width, height, bit_depth, colour_type, compression, filter_method, interlace = struct.unpack(">IIBBBBB", body)
    if not (1 <= width <= AVATAR_MAX_SIDE and 1 <= height <= AVATAR_MAX_SIDE):
        _refuse("width and height must be 1 to 512 pixels")
    if bit_depth != 8:
        _refuse("the bit depth must be 8")
    if colour_type not in COLOUR_TYPES:
        _refuse("the colour type is not allowed")
    if compression != 0 or filter_method != 0 or interlace not in (0, 1):
        _refuse("compression, filter or interlace method is not a PNG standard value")
    return colour_type


def _check_palette(body: memoryview, colour_type: int, seen: list[bytes]) -> int:
    """PLTE: palette images only (elsewhere it would be an optional colour hint able to carry 768 free bytes),
    once, before tRNS and IDAT, 1-256 RGB entries. Returns the number of entries."""
    if colour_type != 3:
        _refuse("PLTE is allowed only in a palette image")
    if b"PLTE" in seen or b"tRNS" in seen or b"IDAT" in seen:
        _refuse("PLTE must appear once, before tRNS and the image data")
    if len(body) == 0 or len(body) % 3 != 0 or len(body) > 256 * 3:
        _refuse("PLTE must hold 1 to 256 RGB entries")
    return len(body) // 3


def _check_transparency(body: memoryview, colour_type: int, palette_entries: int, seen: list[bytes]) -> None:
    """tRNS in the form of the PNG standard for 8-bit images: one 16-bit grey value (0-255), one 16-bit RGB triple
    (0-255 each), or 1 alpha byte per palette entry at most. Not allowed when the image already has an alpha
    channel (colour types 4 and 6)."""
    if b"tRNS" in seen or b"IDAT" in seen:
        _refuse("tRNS must appear once, before the image data")
    if colour_type == 0:
        valid = len(body) == 2 and body[0] == 0
    elif colour_type == 2:
        valid = len(body) == 6 and body[0] == body[2] == body[4] == 0
    elif colour_type == 3:
        valid = b"PLTE" in seen and 1 <= len(body) <= palette_entries
    else:
        valid = False
    if not valid:
        _refuse("tRNS does not match the colour type")


def _refuse(reason: str) -> None:
    raise StorageError("profile.avatar_invalid", f"The avatar image is not accepted: {reason}.")
