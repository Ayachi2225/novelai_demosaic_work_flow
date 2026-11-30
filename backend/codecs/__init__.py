"""
Unified codec registry for visual novel / game engine proprietary image formats.

Currently supported with BOTH decoding and lossless re-encoding:
- ``CBG``   : BGI / Ethornell CompressedBG v1 (``CompressedBG___``)
- ``TLG5``  : Kirikiri / KiriKiriZ TLG5.0 (``TLG5.0\\0raw\\x1a``)
- ``TLG0``  : Kirikiri TLG0.0 SDS wrapper around TLG5.0 (preserves trailing tags)
- ``RPGMV`` : RPG Maker MV / MZ encrypted PNG (``.rpgmvp`` / ``.png_``, auto key recovery)
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from PIL import Image

from backend import cbg
from backend.codecs import rpgmv, tlg

CUSTOM_FORMATS = {"CBG", "TLG5", "TLG0", "RPGMV"}


def sniff_custom_format(header: bytes) -> Optional[str]:
    if cbg.is_cbg_header(header):
        return "CBG"
    tlg_fmt = tlg.sniff_tlg_format(header)
    if tlg_fmt in ("TLG5", "TLG0"):
        return tlg_fmt
    if rpgmv.is_rpgmv_header(header):
        return "RPGMV"
    return None


def probe_custom(path: Path, fmt: str) -> Optional[Tuple[str, int, int]]:
    if fmt == "CBG":
        return cbg.probe(path)
    if fmt in ("TLG5", "TLG0"):
        return tlg.probe_tlg(path)
    if fmt == "RPGMV":
        return rpgmv.probe_rpgmv(path)
    return None


def decode_custom(path: Path, fmt: str) -> Image.Image:
    if fmt == "CBG":
        return cbg.decode_cbg(path)
    if fmt in ("TLG5", "TLG0"):
        return tlg.decode_tlg(path)
    if fmt == "RPGMV":
        return rpgmv.decode_rpgmv(path)
    raise ValueError(f"不支持的私有图片格式解码: {fmt}")


def encode_custom(
    image: Image.Image,
    fmt: str,
    dest_path: Path,
    original_path: Optional[Path] = None,
) -> None:
    if fmt == "CBG":
        bpp: Optional[int] = None
        key = 0x12345678
        if original_path is not None:
            try:
                hdr = cbg.read_header(Path(original_path))
                bpp = hdr.bpp
                key = hdr.key
            except Exception:
                pass
        cbg.encode_cbg(image, dest_path, bpp=bpp, key=key)
        return

    if fmt in ("TLG5", "TLG0"):
        tlg.encode_tlg5(image, dest_path, original_path=original_path)
        return

    if fmt == "RPGMV":
        rpgmv.encode_rpgmv(image, dest_path, original_path=original_path)
        return

    raise ValueError(f"不支持的私有图片格式回编码: {fmt}")
