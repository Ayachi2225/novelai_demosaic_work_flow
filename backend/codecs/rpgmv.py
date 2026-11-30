"""
Pure-Python decoder and lossless re-encoder for RPG Maker MV / MZ encrypted
PNG images (``.rpgmvp`` / ``.png_``).

RPG Maker MV/MZ prepends a 16-byte ``RPGMV`` header and XORs the first 16 bytes
of the PNG stream with a 16-byte encryption key. Because every valid PNG begins
with the fixed 16-byte signature+IHDR prefix, the key can be recovered directly
from the source file and reused verbatim when re-encoding.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Optional, Tuple

from PIL import Image

RPGMV_MAGIC = b"RPGMV\x00\x00\x00"
RPGMV_HEADER_LEN = 16
PNG_PREFIX_16 = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"


class RpgmvError(ValueError):
    pass


def is_rpgmv_header(header: bytes) -> bool:
    return len(header) >= len(RPGMV_MAGIC) and header[: len(RPGMV_MAGIC)] == RPGMV_MAGIC


def _recover_key_and_header(raw: bytes) -> Tuple[bytes, bytes]:
    if len(raw) < 32 or not is_rpgmv_header(raw):
        raise RpgmvError("不是有效的 RPG Maker MV/MZ 加密图片")
    file_header = raw[:RPGMV_HEADER_LEN]
    enc_prefix = raw[RPGMV_HEADER_LEN : RPGMV_HEADER_LEN + 16]
    key = bytes(a ^ b for a, b in zip(enc_prefix, PNG_PREFIX_16))
    return file_header, key


def decode_rpgmv_bytes(raw: bytes) -> bytes:
    """Decrypt an RPGMV/PNG_ buffer into standard PNG bytes."""
    if len(raw) < 32 or not is_rpgmv_header(raw):
        raise RpgmvError("不是有效的 RPG Maker MV/MZ 加密图片")
    return PNG_PREFIX_16 + raw[RPGMV_HEADER_LEN + 16 :]


def probe_rpgmv(path: Path) -> Optional[Tuple[str, int, int]]:
    try:
        raw = Path(path).read_bytes()
        png_bytes = decode_rpgmv_bytes(raw)
        with Image.open(io.BytesIO(png_bytes)) as im:
            return ("RPGMV", im.width, im.height)
    except Exception:
        return None


def decode_rpgmv(path: Path) -> Image.Image:
    raw = Path(path).read_bytes()
    png_bytes = decode_rpgmv_bytes(raw)
    with Image.open(io.BytesIO(png_bytes)) as im:
        return im.copy()


def encode_rpgmv(
    image: Image.Image,
    dest_path: Path,
    original_path: Optional[Path] = None,
) -> None:
    """Re-encode a PIL Image as RPGMV/PNG_ using the original header & XOR key."""
    if original_path is None:
        raise RpgmvError("回编码 RPGMV 需要原文件以提取 16 字节密钥头")

    orig_raw = Path(original_path).read_bytes()
    file_header, key = _recover_key_and_header(orig_raw)

    buf = io.BytesIO()
    image.save(buf, format="PNG")
    png_bytes = buf.getvalue()
    if len(png_bytes) < 16 or png_bytes[:16] != PNG_PREFIX_16:
        raise RpgmvError("生成的 PNG 头部异常，无法加密为 RPGMV")

    enc_prefix = bytes(a ^ b for a, b in zip(png_bytes[:16], key))

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:
        fh.write(file_header)
        fh.write(enc_prefix)
        fh.write(png_bytes[16:])
