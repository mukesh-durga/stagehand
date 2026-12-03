"""Synthetic media for tests: drawn or written here, no third-party files."""

from __future__ import annotations

import io
import struct
import wave
import zlib


def png(width: int = 64, height: int = 48, color: tuple[int, int, int] = (200, 30, 30)) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "PNG")
    return buf.getvalue()


def png_bomb(side: int = 30_000) -> bytes:
    """A tiny PNG that claims side x side pixels (a decompression bomb):
    one IDAT of zeros, compressed, so the file is small."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", side, side, 1, 0, 0, 0, 0)  # 1-bit grayscale
    row = b"\x00" + b"\x00" * ((side + 7) // 8)
    comp = zlib.compressobj(9)
    data = b"".join(comp.compress(row) for _ in range(256)) + comp.flush()
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", data) + chunk(b"IEND", b"")


def text_pdf(pages: list[list[str]]) -> bytes:
    """A minimal valid PDF with a text layer (Helvetica), one page per list."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    pages_id = len(objects) + 1 + 2 * len(pages)  # reserved below
    kids = []
    for lines in pages:
        ops = ["BT", "/F1 12 Tf", "14 TL", "72 720 Td"]
        for line in lines:
            esc = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({esc}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                   b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (pages_id, content, font))
        kids.append(page)
    assert add(b"<< /Type /Pages /Kids [%s] /Count %d >>"
               % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))) == pages_id
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, catalog, xref)
    return bytes(out)


def image_pdf(width: int = 300, height: int = 200) -> bytes:
    """A PDF whose only page is an image (like a scan): no text layer."""
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), (255, 255, 255)).save(buf, "PDF")
    return buf.getvalue()


def wav(seconds: float = 0.5, rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(seconds * rate))
    return buf.getvalue()


def mp3(seconds: float = 2.0) -> bytes:
    """MPEG-1 Layer III, 128 kbit/s, 44.1 kHz frames with silent payloads
    (valid headers; 1152 samples per 417-byte frame)."""
    frames = int(round(seconds * 44100 / 1152))
    frame = b"\xff\xfb\x90\x00" + b"\x00" * (417 - 4)
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + frame * frames


def ogg_opus(seconds: float = 2.0, preskip: int = 312) -> bytes:
    """Two Ogg pages: an OpusHead identification page and a final page whose
    granule position gives the length (CRC not computed; not checked)."""
    import struct

    def page(granule: int, seq: int, payload: bytes, header_type: int) -> bytes:
        return (b"OggS" + bytes([0, header_type]) + struct.pack("<qII", granule, 1, seq) + b"\x00\x00\x00\x00"
                + bytes([1, len(payload)]) + payload)

    head = b"OpusHead" + bytes([1, 1]) + struct.pack("<HI", preskip, 48000) + b"\x00\x00\x00"
    return page(0, 0, head, 2) + page(int(seconds * 48000) + preskip, 1, b"\x00" * 10, 4)
