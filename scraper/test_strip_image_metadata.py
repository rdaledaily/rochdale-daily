"""Photos must leave no GPS, camera or owner data behind (editor is anonymous)."""
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from PIL import Image  # noqa: E402
from strip_image_metadata import strip_bytes  # noqa: E402


def _jpeg_with_exif(orientation=1):
    im = Image.new("RGB", (40, 20), (200, 30, 30))
    ex = Image.Exif()
    ex[0x0110] = "iPhone 16e"      # camera model
    ex[0x013B] = "Owner Name"      # artist
    ex[0x0112] = orientation
    ex.get_ifd(0x8825)[2] = (53.0, 36.0, 59.75)  # GPS latitude
    out = io.BytesIO()
    im.save(out, "JPEG", exif=ex.tobytes(), quality=95)
    return out.getvalue()


def test_jpeg_metadata_removed_pixels_kept():
    raw = _jpeg_with_exif()
    clean = strip_bytes(raw, ".jpg")
    assert b"iPhone" in raw and b"iPhone" not in clean and b"Owner Name" not in clean
    with Image.open(io.BytesIO(clean)) as im:
        assert not im.getexif()
        assert im.size == (40, 20)
    with Image.open(io.BytesIO(raw)) as a, Image.open(io.BytesIO(clean)) as b:
        assert a.tobytes() == b.tobytes()  # lossless
    assert strip_bytes(clean, ".jpg") == clean  # idempotent


def test_rotated_jpeg_stays_upright():
    clean = strip_bytes(_jpeg_with_exif(orientation=6), ".jpg")
    with Image.open(io.BytesIO(clean)) as im:
        assert not im.getexif().get(0x0112)
        assert im.size == (20, 40)


def test_png_text_and_webp_exif_removed():
    from PIL import PngImagePlugin
    info = PngImagePlugin.PngInfo(); info.add_text("Author", "Owner Name")
    out = io.BytesIO(); Image.new("RGB", (8, 8)).save(out, "PNG", pnginfo=info)
    assert b"Owner Name" not in strip_bytes(out.getvalue(), ".png")
    ex = Image.Exif(); ex[0x013B] = "Owner Name"
    out = io.BytesIO(); Image.new("RGB", (8, 8)).save(out, "WEBP", exif=ex.tobytes())
    clean = strip_bytes(out.getvalue(), ".webp")
    assert b"Owner Name" in out.getvalue() and b"Owner Name" not in clean
    Image.open(io.BytesIO(clean)).load()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
