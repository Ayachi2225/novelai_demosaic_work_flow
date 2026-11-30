"""Image loading helpers shared by the backend.

Adds content-based detection for extensionless images and transparent
decoding/caching for game-engine proprietary formats Pillow cannot read
by itself (CBG, TLG5/TLG0, RPGMV/PNG_).
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import threading
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image

from backend import codecs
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
    ".tga",
    ".cbg",
    ".tlg",
    ".rpgmvp",
    ".png_",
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
    ".tga": "TGA",
    ".cbg": "CBG",
    ".tlg": "TLG5",
    ".rpgmvp": "RPGMV",
    ".png_": "RPGMV",
}


def sniff_format(header: bytes) -> Optional[str]:
    """Guess an image format from its magic bytes."""
    custom_fmt = codecs.sniff_custom_format(header)
    if custom_fmt:
        return custom_fmt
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
    if fmt in codecs.CUSTOM_FORMATS:
        return codecs.probe_custom(path, fmt)

    try:
        with Image.open(path) as im:
            actual = (im.format or fmt or _EXT_FORMATS.get(path.suffix.lower(), "")).upper()
            return (actual, im.width, im.height)
    except Exception:
        return None


# ---------------- Proprietary format decoded PNG cache ----------------

_cache_lock = threading.Lock()


def _cache_dir() -> Path:
    path = DATA_DIR / "cache" / "decoded"
    path.mkdir(parents=True, exist_ok=True)
    return path


def decoded_png_cache(path: Path, fmt: str) -> Path:
    """Decode a proprietary engine image to a cached lossless PNG and return its path."""
    path = Path(path)
    stat = path.stat()
    key_src = f"{fmt}|{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")
    key = hashlib.sha1(key_src).hexdigest()
    dest = _cache_dir() / f"{key}.png"
    if dest.exists():
        return dest

    with _cache_lock:
        if dest.exists():
            return dest
        image = codecs.decode_custom(path, fmt)
        try:
            tmp = dest.with_name(f"{dest.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            image.save(tmp, format="PNG")
            os.replace(tmp, dest)
        finally:
            image.close()
    return dest


def custom_format_of(path: Path) -> Optional[str]:
    return codecs.sniff_custom_format(_read_magic(Path(path)))


def is_cbg_image(path: Path) -> bool:
    return custom_format_of(path) == "CBG"


def open_image(path: Path) -> Image.Image:
    """Pillow-compatible opener that transparently handles proprietary engine formats."""
    path = Path(path)
    custom_fmt = custom_format_of(path)
    if custom_fmt:
        return Image.open(decoded_png_cache(path, custom_fmt))
    return Image.open(path)


def preview_asset(path: Path) -> Tuple[Path, str]:
    """Return a browser-readable file path and media type for the image."""
    path = Path(path)
    custom_fmt = custom_format_of(path)
    if custom_fmt:
        return decoded_png_cache(path, custom_fmt), "image/png"

    # TGA is not natively displayed by browsers; serve via PNG cache if needed
    if path.suffix.lower() == ".tga":
        stat = path.stat()
        key = hashlib.sha1(
            f"TGA|{path.resolve()}|{stat.st_mtime_ns}|{stat.st_size}".encode("utf-8")
        ).hexdigest()
        dest = _cache_dir() / f"{key}.png"
        if not dest.exists():
            with _cache_lock:
                if not dest.exists():
                    with Image.open(path) as im:
                        tmp = dest.with_name(f"{dest.name}.{os.getpid()}.tmp")
                        im.save(tmp, format="PNG")
                        os.replace(tmp, dest)
        return dest, "image/png"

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
    """Output path for an image, strictly preserving the original filename (including extensionless files)."""
    return Path(rel_path)
