"""
Pure-Python decoder and lossless encoder for Kirikiri / KiriKiriZ TLG5 images
(including TLG0.0 SDS wrapper with trailing tag metadata preservation).

Reference specification: Kirikiri2 / KiriKiriZ ``TVPLoadTLG5`` (BSD/zlib).
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Optional, Tuple

import numpy as np
from PIL import Image

TLG0_MAGIC = b"TLG0.0\x00sds\x1a"
TLG5_MAGIC = b"TLG5.0\x00raw\x1a"
TLG6_MAGIC = b"TLG6.0\x00raw\x1a"


class TlgError(ValueError):
    pass


def is_tlg_header(header: bytes) -> bool:
    return (
        header[:11] == TLG5_MAGIC
        or header[:11] == TLG0_MAGIC
        or header[:11] == TLG6_MAGIC
    )


def sniff_tlg_format(header: bytes) -> Optional[str]:
    if header[:11] == TLG5_MAGIC:
        return "TLG5"
    if header[:11] == TLG0_MAGIC:
        return "TLG0"
    if header[:11] == TLG6_MAGIC:
        return "TLG6"
    return None


def _unwrap_tlg0(raw: bytes) -> Tuple[bytes, bytes, bool]:
    """
    If ``raw`` is a TLG0.0 SDS wrapper, return (inner_tlg_bytes, trailing_tags, True).
    Otherwise return (raw, b"", False).
    """
    if raw[:11] != TLG0_MAGIC:
        return raw, b"", False
    if len(raw) < 15:
        raise TlgError("TLG0.0 头部不完整")
    (raw_len,) = struct.unpack_from("<I", raw, 11)
    end = 15 + raw_len
    if end > len(raw):
        raise TlgError("TLG0.0 内部数据长度无效")
    return raw[15:end], raw[end:], True


def _lzss_decompress(
    src: bytes,
    out_len: int,
    text: bytearray,
    r: int,
) -> Tuple[bytes, int]:
    """Kirikiri TVPTLG5DecompressSlide."""
    out = bytearray(out_len)
    out_pos = 0
    in_pos = 0
    in_len = len(src)
    flags = 0

    while in_pos < in_len and out_pos < out_len:
        if (flags & 0x100) == 0:
            flags = src[in_pos] | 0xFF00
            in_pos += 1
        if flags & 1:
            if in_pos + 1 >= in_len:
                break
            lo = src[in_pos]
            hi = src[in_pos + 1]
            in_pos += 2
            mpos = lo | ((hi & 0x0F) << 8)
            mlen = (hi >> 4) + 3
            if mlen == 18 and in_pos < in_len:
                mlen += src[in_pos]
                in_pos += 1
            for _ in range(mlen):
                if out_pos >= out_len:
                    break
                c = text[mpos]
                mpos = (mpos + 1) & 0xFFF
                out[out_pos] = c
                out_pos += 1
                text[r] = c
                r = (r + 1) & 0xFFF
        else:
            if in_pos >= in_len:
                break
            c = src[in_pos]
            in_pos += 1
            out[out_pos] = c
            out_pos += 1
            text[r] = c
            r = (r + 1) & 0xFFF
        flags >>= 1

    return bytes(out), r


def probe_tlg(path: Path) -> Optional[Tuple[str, int, int]]:
    try:
        with open(path, "rb") as fh:
            head = fh.read(48)
    except OSError:
        return None

    is_sds = False
    if head[:11] == TLG0_MAGIC:
        is_sds = True
        if len(head) < 35:
            return None
        inner = head[15:]
    else:
        inner = head

    if inner[:11] == TLG5_MAGIC and len(inner) >= 24:
        colors = inner[11]
        width, height, _ = struct.unpack_from("<III", inner, 12)
        if colors in (1, 3, 4) and width > 0 and height > 0:
            return ("TLG0" if is_sds else "TLG5", width, height)

    if inner[:11] == TLG6_MAGIC and len(inner) >= 24:
        # TLG6: 11 magic + 1 colors + 1 data_flags + 1 color_type + 1 external_golomb + 4 width + 4 height
        width, height = struct.unpack_from("<II", inner, 15)
        if width > 0 and height > 0:
            return ("TLG6", width, height)

    return None


def decode_tlg(path: Path) -> Image.Image:
    """Decode a TLG5.0 (or TLG0.0-wrapped TLG5.0) image into a PIL Image."""
    raw = Path(path).read_bytes()
    inner, _, _ = _unwrap_tlg0(raw)

    if inner[:11] == TLG6_MAGIC:
        raise TlgError("暂不支持 TLG6.0 解码（仅支持 TLG5.0 / TLG0.0-TLG5）")
    if inner[:11] != TLG5_MAGIC or len(inner) < 24:
        raise TlgError("不是有效的 TLG5.0 图片")

    colors = inner[11]
    width, height, blockheight = struct.unpack_from("<III", inner, 12)
    if colors not in (1, 3, 4) or width <= 0 or height <= 0 or blockheight <= 0:
        raise TlgError("TLG5.0 头部参数无效")

    block_count = (height - 1) // blockheight + 1
    pos = 24 + 4 * block_count
    if pos > len(inner):
        raise TlgError("TLG5.0 块索引表不完整")

    out_arr = np.zeros((height, width, colors), dtype=np.uint8)
    prev_line = np.zeros((width, colors), dtype=np.uint8)

    text = bytearray(4096)
    r = 0

    for y_blk in range(0, height, blockheight):
        lines = min(blockheight, height - y_blk)
        plane_len = width * lines
        planes = []
        for _ in range(colors):
            if pos + 5 > len(inner):
                raise TlgError("TLG5.0 通道数据不完整")
            mark = inner[pos]
            (csize,) = struct.unpack_from("<I", inner, pos + 1)
            pos += 5
            if pos + csize > len(inner):
                raise TlgError("TLG5.0 通道数据截断")
            chunk = inner[pos : pos + csize]
            pos += csize

            if mark == 0:
                plane_bytes, r = _lzss_decompress(chunk, plane_len, text, r)
            else:
                plane_bytes = chunk[:plane_len]
                if len(plane_bytes) < plane_len:
                    plane_bytes = plane_bytes + b"\x00" * (plane_len - len(plane_bytes))

            planes.append(
                np.frombuffer(plane_bytes, dtype=np.uint8).reshape(lines, width)
            )

        for row in range(lines):
            y = y_blk + row
            if colors == 1:
                v = np.cumsum(planes[0][row].astype(np.uint16)) & 0xFF
                cur = ((prev_line[:, 0].astype(np.uint16) + v) & 0xFF).astype(np.uint8)
                out_arr[y, :, 0] = cur
                prev_line[:, 0] = cur
            else:
                g = planes[1][row].astype(np.uint16)
                b = (planes[0][row].astype(np.uint16) + g) & 0xFF
                r_ch = (planes[2][row].astype(np.uint16) + g) & 0xFF

                pb = np.cumsum(b) & 0xFF
                pg = np.cumsum(g) & 0xFF
                pr = np.cumsum(r_ch) & 0xFF

                cur_b = ((prev_line[:, 0].astype(np.uint16) + pb) & 0xFF).astype(np.uint8)
                cur_g = ((prev_line[:, 1].astype(np.uint16) + pg) & 0xFF).astype(np.uint8)
                cur_r = ((prev_line[:, 2].astype(np.uint16) + pr) & 0xFF).astype(np.uint8)

                out_arr[y, :, 0] = cur_b
                out_arr[y, :, 1] = cur_g
                out_arr[y, :, 2] = cur_r
                prev_line[:, 0] = cur_b
                prev_line[:, 1] = cur_g
                prev_line[:, 2] = cur_r

                if colors == 4:
                    pa = np.cumsum(planes[3][row].astype(np.uint16)) & 0xFF
                    cur_a = ((prev_line[:, 3].astype(np.uint16) + pa) & 0xFF).astype(np.uint8)
                    out_arr[y, :, 3] = cur_a
                    prev_line[:, 3] = cur_a

    if colors == 1:
        return Image.fromarray(out_arr[:, :, 0], mode="L")
    if colors == 3:
        return Image.fromarray(out_arr[:, :, ::-1].copy(), mode="RGB")
    return Image.fromarray(out_arr[:, :, [2, 1, 0, 3]].copy(), mode="RGBA")


def encode_tlg5(
    image: Image.Image,
    dest_path: Path,
    original_path: Optional[Path] = None,
) -> None:
    """
    Losslessly encode a PIL Image into Kirikiri TLG5.0 (or TLG0.0-wrapped TLG5.0
    if ``original_path`` used the TLG0.0 SDS wrapper, preserving trailing tags).
    """
    wrap_tlg0 = False
    trailing_tags = b""
    colors: Optional[int] = None
    blockheight = 4

    if original_path is not None:
        try:
            orig_raw = Path(original_path).read_bytes()
            inner, trailing_tags, wrap_tlg0 = _unwrap_tlg0(orig_raw)
            if inner[:11] == TLG5_MAGIC and len(inner) >= 24:
                c = inner[11]
                _, _, bh = struct.unpack_from("<III", inner, 12)
                if c in (1, 3, 4):
                    colors = c
                if 1 <= bh <= 64:
                    blockheight = bh
        except Exception:
            pass

    if colors is None:
        if image.mode == "L":
            colors = 1
        elif image.mode in ("RGBA", "LA"):
            colors = 4
        else:
            colors = 3

    width, height = image.size
    if colors == 1:
        arr = np.asarray(image.convert("L"), dtype=np.uint8)[:, :, None]
    elif colors == 3:
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        arr = np.ascontiguousarray(rgb[:, :, ::-1])  # BGR
    else:
        rgba = np.asarray(image.convert("RGBA"), dtype=np.uint8)
        arr = np.ascontiguousarray(rgba[:, :, [2, 1, 0, 3]])  # BGRA

    # Vertical diff: prev row is 0 for y=0
    prev = np.zeros_like(arr)
    if height > 1:
        prev[1:] = arr[:-1]
    vdiff = ((arr.astype(np.int16) - prev.astype(np.int16)) & 0xFF).astype(np.int16)

    # Horizontal diff: left pixel is 0 for x=0
    left = np.zeros_like(vdiff)
    if width > 1:
        left[:, 1:] = vdiff[:, :-1]
    hdiff = ((vdiff - left) & 0xFF).astype(np.int16)

    # Green-channel decorrelation for RGB/RGBA
    if colors >= 3:
        g_plane = hdiff[:, :, 1]
        b_plane = (hdiff[:, :, 0] - g_plane) & 0xFF
        r_plane = (hdiff[:, :, 2] - g_plane) & 0xFF
        planes_full = [
            b_plane.astype(np.uint8),
            g_plane.astype(np.uint8),
            r_plane.astype(np.uint8),
        ]
        if colors == 4:
            planes_full.append(hdiff[:, :, 3].astype(np.uint8))
    else:
        planes_full = [hdiff[:, :, 0].astype(np.uint8)]

    blocks_data = []
    block_sizes = []
    for y_blk in range(0, height, blockheight):
        y_end = min(height, y_blk + blockheight)
        blk = bytearray()
        for p in planes_full:
            raw_plane = np.ascontiguousarray(p[y_blk:y_end]).tobytes()
            # mark = 1 (raw uncompressed, 100% compliant with Kirikiri TVPLoadTLG5)
            blk.append(1)
            blk.extend(struct.pack("<I", len(raw_plane)))
            blk.extend(raw_plane)
        blocks_data.append(bytes(blk))
        block_sizes.append(len(blk))

    tlg5_buf = bytearray()
    tlg5_buf.extend(TLG5_MAGIC)
    tlg5_buf.append(colors)
    tlg5_buf.extend(struct.pack("<III", width, height, blockheight))
    for sz in block_sizes:
        tlg5_buf.extend(struct.pack("<I", sz))
    for b in blocks_data:
        tlg5_buf.extend(b)

    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with open(dest, "wb") as fh:
        if wrap_tlg0:
            fh.write(TLG0_MAGIC)
            fh.write(struct.pack("<I", len(tlg5_buf)))
            fh.write(tlg5_buf)
            fh.write(trailing_tags)
        else:
            fh.write(tlg5_buf)
