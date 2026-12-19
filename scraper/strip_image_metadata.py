#!/usr/bin/env python3
"""Remove every piece of identifying metadata from public images.

The editor publishes anonymously for safety. Phone photos carry GPS
coordinates, the phone model, the time the picture was taken and sometimes the
owner's name; editing apps add their own tags. On 19 Dec 2026 an audit found an
iPhone photo on the site with GPS coordinates in it, and asked for all such data
to be stripped from every photo.

What is removed, losslessly (the picture itself is never re-encoded):
  * JPEG: EXIF (GPS, camera, owner, dates, thumbnail), XMP, IPTC/Photoshop,
    comments and every other application segment. Kept: JFIF header, the ICC
    colour profile (colour accuracy only) and the Adobe marker (needed to
    decode CMYK files).
  * PNG: text chunks (tEXt/zTXt/iTXt), eXIf and tIME.
  * WebP: EXIF and XMP chunks.

A JPEG whose EXIF says "rotate me" would turn sideways once that tag is gone,
so only those files are re-encoded once, upright, at high quality.

Credits and licences live in assets/img/cards/credits.json and on the article
page, not in the file, so nothing a reader is owed is lost.

Usage:
  python scraper/strip_image_metadata.py            # strip every tracked image
  python scraper/strip_image_metadata.py --check    # list files still carrying metadata, exit 1 if any
"""
from __future__ import annotations

import argparse
import io
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}

_JPEG_KEEP_APP = {0xE0: b"JFIF\x00", 0xE2: b"ICC_PROFILE\x00", 0xEE: b"Adobe"}
_PNG_DROP = {b"tEXt", b"zTXt", b"iTXt", b"eXIf", b"tIME"}
_WEBP_DROP = {b"EXIF", b"XMP "}


def _jpeg_orientation(data: bytes) -> int:
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        return 1


def _strip_jpeg(data: bytes) -> bytes:
    if not data.startswith(b"\xff\xd8"):
        return data
    if _jpeg_orientation(data) not in (0, 1):
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as im:
            upright = ImageOps.exif_transpose(im)
            upright.load()
            icc = im.info.get("icc_profile")
        out = io.BytesIO()
        kwargs = {"quality": 92, "optimize": True}
        if icc:
            kwargs["icc_profile"] = icc
        upright.convert("RGB").save(out, "JPEG", **kwargs)
        return _strip_jpeg(out.getvalue())
    out = bytearray(b"\xff\xd8")
    i = 2
    n = len(data)
    while i < n:
        if data[i] != 0xFF:
            return data  # not a marker where one should be: leave the file alone
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            return data
        marker = data[i]
        i += 1
        if marker == 0xDA:  # start of scan: the rest is image data
            out += b"\xff\xda" + data[i:]
            return bytes(out)
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            out += bytes((0xFF, marker))
            continue
        if marker == 0xD9:
            out += b"\xff\xd9"
            return bytes(out)
        if i + 2 > n:
            return data
        length = struct.unpack(">H", data[i:i + 2])[0]
        segment = data[i + 2:i + length]
        drop = False
        if marker == 0xFE:  # comment
            drop = True
        elif 0xE0 <= marker <= 0xEF:
            prefix = _JPEG_KEEP_APP.get(marker)
            drop = not (prefix and segment.startswith(prefix))
        if not drop:
            out += bytes((0xFF, marker)) + data[i:i + length]
        i += length
    return data


def _strip_png(data: bytes) -> bytes:
    sig = b"\x89PNG\r\n\x1a\n"
    if not data.startswith(sig):
        return data
    out = bytearray(sig)
    i = 8
    while i + 8 <= len(data):
        length = struct.unpack(">I", data[i:i + 4])[0]
        kind = data[i + 4:i + 8]
        end = i + 12 + length
        if end > len(data):
            return data
        if kind not in _PNG_DROP:
            out += data[i:end]
        i = end
        if kind == b"IEND":
            break
    return bytes(out)


def _strip_webp(data: bytes) -> bytes:
    if not (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return data
    chunks = bytearray()
    i = 12
    while i + 8 <= len(data):
        kind = data[i:i + 4]
        size = struct.unpack("<I", data[i + 4:i + 8])[0]
        end = i + 8 + size + (size & 1)
        if end > len(data) + 1:
            return data
        chunk = bytearray(data[i:min(end, len(data))])
        if kind == b"VP8X" and len(chunk) >= 9:
            chunk[8] &= ~(0x08 | 0x04) & 0xFF  # clear the EXIF and XMP flags
        if kind not in _WEBP_DROP:
            chunks += chunk
        i = end
    return b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WEBP" + bytes(chunks)


def strip_bytes(data: bytes, suffix: str) -> bytes:
    """Return the image with identifying metadata removed (unchanged if not an image we handle)."""
    # Go by the file's contents, not its name: a PNG saved as .jpg still
    # carried the editor's name in its XMP (found 19 Dec 2026).
    if data.startswith(b"\xff\xd8"):
        suffix = ".jpg"
    elif data.startswith(b"\x89PNG"):
        suffix = ".png"
    elif data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        suffix = ".webp"
    else:
        return data
    try:
        if suffix in (".jpg", ".jpeg"):
            return _strip_jpeg(data)
        if suffix == ".png":
            return _strip_png(data)
        if suffix == ".webp":
            return _strip_webp(data)
    except Exception:
        return data
    return data


def has_metadata(data: bytes, suffix: str) -> bool:
    return strip_bytes(data, suffix) != data


def tracked_images(root: Path = ROOT) -> list[Path]:
    try:
        names = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"], capture_output=True, check=True
        ).stdout.decode("utf-8", "replace").split("\0")
        paths = [root / n for n in names if n]
    except Exception:
        paths = [p for p in root.rglob("*") if ".git" not in p.parts]
    return sorted(p for p in paths if p.is_file() and p.suffix.lower() in SUFFIXES)


def strip_all(root: Path = ROOT, *, check: bool = False) -> list[str]:
    changed: list[str] = []
    for path in tracked_images(root):
        data = path.read_bytes()
        clean = strip_bytes(data, path.suffix)
        if clean == data:
            continue
        changed.append(path.relative_to(root).as_posix())
        if not check:
            path.write_bytes(clean)
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", default=str(ROOT))
    args = parser.parse_args()
    changed = strip_all(Path(args.root), check=args.check)
    verb = "carry" if args.check else "stripped of"
    print(f"{len(changed)} image(s) {verb} identifying metadata.")
    for rel in changed[:50]:
        print(f"  {rel}")
    return 1 if (args.check and changed) else 0


if __name__ == "__main__":
    raise SystemExit(main())
