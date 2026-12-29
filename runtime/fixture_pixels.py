"""Decode the fixture's cropped test markers from a hardware capture. No OS trigger uses this."""
from dataclasses import dataclass
import struct
import zlib

TARGET = (34, 168, 84)
ORACLE = (222, 36, 180)
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


@dataclass(frozen=True)
class Pixels:
    width: int
    height: int
    channels: int
    rows: tuple[bytes, ...]

    def color(self, x, y):
        return tuple(self.rows[y][x * self.channels:x * self.channels + 3])


def paeth(a, b, c):
    p = a + b - c
    da, db, dc = abs(p - a), abs(p - b), abs(p - c)
    if da <= db and da <= dc:
        return a
    return b if db <= dc else c


def decode(frame):
    import time
    import observation
    md, data = frame
    md["hostDecodeStartNs"] = time.monotonic_ns()
    try:
        observation.check_image(md, data)
        if md["encoding"] == "png":
            return _decode_png(data)
        w, h = md["width"], md["height"]
        if md["encoding"] == "webp_lossless":
            from io import BytesIO
            from PIL import Image
            with Image.open(BytesIO(data), formats=["WEBP"]) as image:
                data = image.convert("RGBA").tobytes()
        stride = w * 4
        return Pixels(w, h, 4, tuple(data[i:i+stride] for i in range(0, len(data), stride)))
    finally:
        md["hostDecodeEndNs"] = time.monotonic_ns()


def _decode_png(png):
    if not png.startswith(PNG_MAGIC):
        raise ValueError("Expected a PNG")
    offset, compressed, image_size = 8, bytearray(), None
    ended = False
    while offset + 12 <= len(png):
        length, kind = struct.unpack_from(">I4s", png, offset)
        if offset + 12 + length > len(png):
            raise ValueError("Truncated PNG chunk")
        payload = png[offset + 8:offset + 8 + length]
        offset += length + 12
        if kind == b"IHDR" and length == 13:
            width, height, depth, color, compression, filters, interlace = struct.unpack(
                ">IIBBBBB", payload)
            if not (0 < width <= 1920 and 0 < height <= 1920 and depth == 8
                    and color in (2, 6) and compression == filters == interlace == 0):
                raise ValueError("Expected non-interlaced 8-bit RGB or RGBA")
            image_size = width, height, 3 if color == 2 else 4
        elif kind == b"IDAT":
            compressed.extend(payload)
        elif kind == b"IEND":
            ended = True
            break
    if not ended or image_size is None:
        raise ValueError("Incomplete PNG")
    width, height, channels = image_size
    stride = width * channels
    decompressor = zlib.decompressobj()
    expected = (stride + 1) * height
    raw = decompressor.decompress(compressed, expected + 1)
    if not decompressor.eof or len(raw) != expected:
        raise ValueError("Unexpected decompressed PNG size")
    rows = []
    prev = bytes(stride)
    for offset in range(0, len(raw), stride + 1):
        kind = raw[offset]
        row = bytearray(raw[offset + 1:offset + 1 + stride])
        if kind == 1:
            for i in range(channels, stride):
                row[i] = (row[i] + row[i - channels]) & 255
        elif kind == 2:
            row = bytearray((a + b) & 255 for a, b in zip(row, prev))
        elif kind in (3, 4):
            for i in range(stride):
                a = row[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                predictor = (a + b) // 2 if kind == 3 else paeth(a, b, c)
                row[i] = (row[i] + predictor) & 255
        elif kind != 0:
            raise ValueError("Unknown PNG row filter")
        prev = bytes(row)
        rows.append(prev)
    return Pixels(width, height, channels, tuple(rows))


def matches(color, expected):
    return all(abs(a - b) <= 8 for a, b in zip(color, expected))


def target_center(pixels):
    # The fixture paints a solid marker only inside the target hit area.
    centers = [(x, y) for y in range(16, pixels.height, 8)
               for x in range(16, pixels.width, 8) if matches(pixels.color(x, y), TARGET)]
    if not centers:
        raise ValueError("Fixture target not visible")
    return tuple(round(sum(axis) / len(axis)) for axis in zip(*centers))


def state_code(pixels):
    # The marker starts with a 12-pixel wide magenta sync cell and 16 10-pixel bits.
    for y in range(4, min(pixels.height - 8, 240), 4):
        for x in range(0, min(pixels.width - 173, 96)):
            if not matches(pixels.color(x, y), ORACLE):
                continue
            if x > 0 and matches(pixels.color(x - 1, y), ORACLE):
                continue
            if not matches(pixels.color(x + 11, y), ORACLE):
                continue
            code = 0
            for bit in range(16):
                color = pixels.color(x + 17 + 10 * bit, y)
                if matches(color, (255, 255, 255)):
                    code |= 1 << bit
                elif not matches(color, (0, 0, 0)):
                    break
            else:
                return code
    raise ValueError("Fixture state marker not visible")
