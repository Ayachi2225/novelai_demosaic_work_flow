"""Image loading helpers shared by the backend.

Adds content-based detection for extensionless images (notably BGI/Ethornell
``CompressedBG`` files) and transparent decoding/caching for formats Pillow
cannot read by itself.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import threading
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image

from backend import cbg
from backend.config import DATA_DIR

SUPPORTED_EXTS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".bmp",
    ".tif",
    ".tiff",
    ".gif",
}

_EXT_FORMATS = {
    ".png": "PNG",
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".webp": "WEBP",
    ".bmp": "BMP",
    ".tif": "TIFF",
    ".tiff": "TIFF",
    ".gif": "GIF",
    ".cbg": "CBG",
}


def sniff_format(header: bytes) -> Optional[str]:
    """Guess an image format from its magic bytes."""
    if cbg.is_cbg_header(header):
        return "CBG"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if header.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "GIF"
    if header.startswith(b"BM"):
        return "BMP"
    if header.startswith((b"II*\x00", b"MM\x00*")):
        return "TIFF"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "WEBP"
    return None


def _read_magic(path: Path, size: int = 32) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(size)
    except OSError:
        return b""


def is_supported_image(path: Path) -> bool:
    """True when the file is a supported image, regardless of extension."""
    if path.suffix.lower() in SUPPORTED_EXTS:
        return True
    return sniff_format(_read_magic(path)) is not None


def probe_image(path: Path) -> Optional[Tuple[str, int, int]]:
    """Return (format, width, height) or None when the file is not readable."""
    fmt = sniff_format(_read_magic(path))
    if fmt == "CBG":
        info = cbg.probe(path)
        return info

    try:
        with Image.open(path) as im:
            actual = (im.format or fmt or _EXT_FORMATS.get(path.suffix.lower(), "")).upper()
            return (actual, im.width, im.height)
    except Exception:
        return None


# ---------------- CompressedBG cache ----------------

_cache_lock = threading.Lock()


def _cache_dir() -> Path:
    path = DATA_DIR / "cache" / "cbg"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cbg_png_cache(path: Path) -> Path:
    """Decode a CBG file to a cached PNG (lossless) and return its path."""
    path = Path(path)
    stat = path.stat()
    key_src = f"{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")
    key = hashlib.sha1(key_src).hexdigest()
    dest = _cache_dir() / f"{key}.png"
    if dest.exists():
        return dest

    with _cache_lock:
        if dest.exists():
            return dest
        image = cbg.decode_cbg(path)
        try:
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            image.save(tmp, format="PNG")
            os.replace(tmp, dest)
        finally:
            image.close()
    return dest


def is_cbg_image(path: Path) -> bool:
    return cbg.is_cbg_file(Path(path))


def open_image(path: Path) -> Image.Image:
    """Pillow-compatible opener that transparently handles CBG files."""
    path = Path(path)
    if is_cbg_image(path):
        return Image.open(cbg_png_cache(path))
    return Image.open(path)


def preview_asset(path: Path) -> Tuple[Path, str]:
    """Return a browser-readable file path and media type for the image."""
    path = Path(path)
    if is_cbg_image(path):
        return cbg_png_cache(path), "image/png"

    media_type = mimetypes.guess_type(path.name)[0]
    if not media_type or not media_type.startswith("image/"):
        fmt = sniff_format(_read_magic(path)) or _EXT_FORMATS.get(path.suffix.lower())
        media_type = {
            "PNG": "image/png",
            "JPEG": "image/jpeg",
            "GIF": "image/gif",
            "BMP": "image/bmp",
            "TIFF": "image/tiff",
            "WEBP": "image/webp",
        }.get(fmt or "", "application/octet-stream")
    return path, media_type


def export_rel_path(rel_path: str) -> Path:
    """Output path for an image, adding .png to extensionless sources."""
    path = Path(rel_path)
    if not path.suffix:
        path = path.with_name(path.name + ".png")
    return path
