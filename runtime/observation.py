"""Protocol 7 creation options and lightweight image validation."""
import argparse
import re
import struct

PNG = b"\x89PNG\r\n\x1a\n"
MAX_IMAGE = 16 * 1024 * 1024
EXT = {"png": ".png", "webp_lossless": ".webp", "rgba8888": ".rgba"}


def validate(timeout, encoding):
    if type(timeout) is not int or not 1 <= timeout <= 2147483647:
        raise ValueError("Invalid observation timeout")
    if not isinstance(encoding, str) or encoding not in EXT:
        raise ValueError("Invalid encoding")


def milliseconds(value):
    if not re.fullmatch("[0-9]+", value):
        raise ValueError("Expected decimal milliseconds")
    validate(int(value), "png")
    return int(value)


class Once(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        key = "_specified_" + self.dest
        if getattr(namespace, key, False):
            raise argparse.ArgumentError(self, "duplicate option")
        setattr(namespace, key, True)
        setattr(namespace, self.dest, values)


def options(parser):
    parser.allow_abbrev = False
    parser.add_argument("--encoding", action=Once, choices=EXT, default="png")
    parser.add_argument("--observation-timeout-ms", action=Once, type=milliseconds, default=5000)


def selected(args):
    return dict(encoding=args.encoding, observation_timeout_ms=args.observation_timeout_ms)


def path(directory, md):
    return directory / (md["generation"] + "-" + md["observationId"] + EXT[md["encoding"]])


def webp_size(data):
    if (data[:4] != b"RIFF" or data[8:12] != b"WEBP"
            or int.from_bytes(data[4:8], "little") != len(data) - 8):
        raise ValueError("Invalid WebP container")
    pos, canvas, size = 12, None, None
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("Truncated chunk")
        tag, count = struct.unpack_from("<4sI", data, pos)
        start = pos + 8
        pos = start + count + (count & 1)
        if pos > len(data) or tag in (b"VP8 ", b"ANIM", b"ANMF", b"ALPH"):
            raise ValueError("Expected static lossless WebP")
        if tag == b"VP8X":
            if start != 20 or count != 10 or data[start] & 2:
                raise ValueError("Invalid VP8X")
            canvas = tuple(1 + int.from_bytes(data[i:i+3], "little")
                           for i in (start+4, start+7))
        if tag == b"VP8L":
            if size or count <= 5 or data[start] != 47:
                raise ValueError("Invalid VP8L")
            bits = struct.unpack_from("<I", data, start+1)[0]
            if bits >> 29:
                raise ValueError("Unknown VP8L version")
            size = (1 + (bits & 16383), 1 + ((bits >> 14) & 16383))
    if not size or (canvas and canvas != size):
        raise ValueError("Missing or inconsistent VP8L")
    return size


def check_image(md, data):
    w, h = md.get("width"), md.get("height")
    encoding = md.get("encoding")
    validate(md.get("observationTimeoutMs"), encoding)
    if (type(w) is not int or type(h) is not int or min(w, h) <= 0
            or max(w*h*4, len(data)) > MAX_IMAGE):
        raise ValueError("Invalid image size")
    if encoding == "rgba8888":
        valid = len(data) == w*h*4
    elif encoding == "png":
        valid = (data.startswith(PNG + b"\0\0\0\rIHDR")
                 and data[16:24] == struct.pack(">II", w, h)
                 and data.endswith(b"\0\0\0\0IEND\xaeB\x60\x82"))
    else:
        valid = webp_size(data) == (w, h)
    if not valid:
        raise ValueError("Observation format or dimensions disagree")
