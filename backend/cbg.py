"""
Minimal pure-Python decoder for BGI/Ethornell "CompressedBG" images (v1).

The format is used by visual novel engines such as BGI/Ethornell and is
commonly found as extensionless files starting with ``CompressedBG___``.

Header layout (little-endian, 0x30 bytes):

    0x00  16s  magic "CompressedBG___\\0"
    0x10  u16  width
    0x12  u16  height
    0x14  u32  bits per pixel (8 / 16 / 24 / 32)
    0x18  u32  unused
    0x1C  u32  unused
    0x20  u32  intermediate (zero-RLE packed) length
    0x24  u32  key
    0x28  u32  encrypted table length
    0x2C  u8   checksum
    0x2D  u8   xor checksum
    0x2E  u16  version (1 = CBG v1)
    0x30  ...  encrypted Huffman weight table, then Huffman bit stream

Decoding algorithm follows the reference implementation in GARbro
(ArcFormats/Ethornell/ImageCBG.cs, MIT licensed).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

import numpy as np
from PIL import Image

CBG_MAGIC = b"CompressedBG___"
HEADER_SIZE = 0x30
_U32 = 0xFFFFFFFF


class CbgError(ValueError):
    pass


@dataclass
class CbgHeader:
    width: int
    height: int
    bpp: int
    intermediate_length: int
    key: int
    enc_length: int
    checksum: int
    check_xor: int
    version: int


def is_cbg_header(header: bytes) -> bool:
    return header[: len(CBG_MAGIC)] == CBG_MAGIC


def is_cbg_file(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return is_cbg_header(fh.read(len(CBG_MAGIC)))
    except OSError:
        return False


def parse_header(raw: bytes) -> CbgHeader:
    if len(raw) < HEADER_SIZE or not is_cbg_header(raw):
        raise CbgError("不是 CompressedBG 图片")
    width, height, bpp = struct.unpack_from("<HHI", raw, 0x10)
    intermediate_length, key, enc_length = struct.unpack_from("<III", raw, 0x20)
    checksum = raw[0x2C]
    check_xor = raw[0x2D]
    (version,) = struct.unpack_from("<H", raw, 0x2E)
    if width <= 0 or height <= 0:
        raise CbgError("CompressedBG 图片尺寸无效")
    if bpp not in (8, 16, 24, 32):
        raise CbgError(f"不支持的 CompressedBG 位深: {bpp}")
    return CbgHeader(
        width=width,
        height=height,
        bpp=bpp,
        intermediate_length=intermediate_length,
        key=key,
        enc_length=enc_length,
        checksum=checksum,
        check_xor=check_xor,
        version=version,
    )


def read_header(path: Path) -> CbgHeader:
    with open(path, "rb") as fh:
        return parse_header(fh.read(HEADER_SIZE))


def _update_key(key: int) -> Tuple[int, int]:
    """Advance the BGI key generator; returns (new_key, key_byte)."""
    v0 = (20021 * (key & 0xFFFF)) & _U32
    v1 = key >> 16  # magic is 0 for CBG
    v1 = (v1 * 20021 + key * 346) & _U32
    v1 = (v1 + (v0 >> 16)) & 0xFFFF
    key = ((v1 << 16) + (v0 & 0xFFFF) + 1) & _U32
    return key, v1 & 0xFF


def _read_integer(data: bytes, pos: int) -> Tuple[int, int]:
    """Read a 7-bits-per-byte LSB-first varint. Returns (-1, pos) on EOF."""
    value = 0
    shift = 0
    while True:
        if pos >= len(data) or shift >= 32:
            return -1, pos
        code = data[pos]
        pos += 1
        value |= (code & 0x7F) << shift
        shift += 7
        if not (code & 0x80):
            return value, pos


class _HuffmanTree:
    __slots__ = ("left", "right", "is_parent")

    def __init__(self, weights: List[int]) -> None:
        left: List[int] = []
        right: List[int] = []
        is_parent: List[bool] = []
        valid: List[bool] = []
        weight: List[int] = []

        for w in weights:
            valid.append(w != 0)
            is_parent.append(False)
            left.append(-1)
            right.append(-1)
            weight.append(w)

        root_weight = sum(weights)
        while True:
            total = 0
            children = [-1, -1]
            for idx in range(2):
                min_weight = _U32
                child = -1
                for n in range(len(valid)):
                    if valid[n] and weight[n] < min_weight:
                        min_weight = weight[n]
                        child = n
                if child == -1:
                    continue
                valid[child] = False
                total = (total + weight[child]) & _U32
                children[idx] = child

            left.append(children[0])
            right.append(children[1])
            is_parent.append(True)
            valid.append(True)
            weight.append(total)
            if total >= root_weight:
                break

        self.left = left
        self.right = right
        self.is_parent = is_parent


def _huffman_decompress(
    data: bytes, offset: int, tree: _HuffmanTree, out_len: int
) -> bytes:
    left = tree.left
    right = tree.right
    is_parent = tree.is_parent
    root = len(left) - 1
    out = bytearray(out_len)

    pos = offset
    buf = 0
    nbits = 0
    size = len(data)
    for i in range(out_len):
        node = root
        while is_parent[node]:
            if nbits == 0:
                if pos >= size:
                    raise CbgError("CompressedBG 压缩数据不完整")
                buf = data[pos]
                pos += 1
                nbits = 8
            bit = (buf >> 7) & 1
            buf = (buf << 1) & 0xFF
            nbits -= 1
            node = right[node] if bit else left[node]
            if node < 0:
                raise CbgError("CompressedBG Huffman 树无效")
        out[i] = node
    return bytes(out)


def _unpack_zeros(packed: bytes, out_len: int) -> bytearray:
    out = bytearray(out_len)
    dst = 0
    src = 0
    dec_zero = 0
    while dst < out_len:
        code_length = 0
        count = 0
        while True:
            if src >= len(packed):
                return out
            code = packed[src]
            src += 1
            count |= (code & 0x7F) << code_length
            code_length += 7
            if not (code & 0x80):
                break
        if dst + count > out_len:
            break
        if dec_zero == 0:
            if src + count > len(packed):
                break
            out[dst : dst + count] = packed[src : src + count]
            src += count
        dec_zero ^= 1
        dst += count
    return out


def _reverse_average_sampling(data: bytearray, width: int, height: int, ps: int) -> None:
    stride = width * ps
    # First row: each pixel adds the previous pixel.
    for x in range(ps, stride):
        data[x] = (data[x] + data[x - ps]) & 0xFF
    # Remaining rows: first pixel adds the pixel above; others add the average
    # of left and above (integer division, matching the reference decoder).
    for y in range(1, height):
        base = y * stride
        prev = base - stride
        for p in range(ps):
            data[base + p] = (data[base + p] + data[prev + p]) & 0xFF
        for x in range(ps, stride):
            data[base + x] = (
                data[base + x] + ((data[base + x - ps] + data[prev + x]) >> 1)
            ) & 0xFF


def _pixels_to_image(pixels: bytearray, width: int, height: int, bpp: int) -> Image.Image:
    if bpp == 8:
        arr = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width)
        return Image.fromarray(arr, mode="L")
    if bpp == 16:
        arr = np.frombuffer(pixels, dtype="<u2").reshape(height, width)
        b = ((arr & 0x1F) << 3).astype(np.uint8)
        g = (((arr >> 5) & 0x3F) << 2).astype(np.uint8)
        r = (((arr >> 11) & 0x1F) << 3).astype(np.uint8)
        return Image.fromarray(np.dstack((r, g, b)), mode="RGB")
    if bpp == 24:
        arr = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 3)
        return Image.fromarray(arr[:, :, ::-1].copy(), mode="RGB")
    arr = np.frombuffer(pixels, dtype=np.uint8).reshape(height, width, 4)
    return Image.fromarray(arr[:, :, [2, 1, 0, 3]].copy(), mode="RGBA")


def decode_cbg(path: Path) -> Image.Image:
    """Decode a CompressedBG v1 image into a PIL image."""
    raw = Path(path).read_bytes()
    header = parse_header(raw)
    if header.version >= 2:
        raise CbgError("暂不支持 CompressedBG v2 图片")
    if header.enc_length < 0 or HEADER_SIZE + header.enc_length > len(raw):
        raise CbgError("CompressedBG 头部数据不完整")

    enc = raw[HEADER_SIZE : HEADER_SIZE + header.enc_length]
    decrypted = bytearray(len(enc))
    key = header.key
    checksum = 0
    check_xor = 0
    for i, byte in enumerate(enc):
        key, key_byte = _update_key(key)
        value = (byte - key_byte) & 0xFF
        decrypted[i] = value
        checksum = (checksum + value) & 0xFF
        check_xor ^= value
    if checksum != header.checksum or check_xor != header.check_xor:
        raise CbgError("CompressedBG 数据校验失败（文件可能已损坏）")

    weights: List[int] = []
    pos = 0
    for _ in range(0x100):
        value, pos = _read_integer(decrypted, pos)
        if value < 0:
            raise CbgError("CompressedBG Huffman 权重表无效")
        weights.append(value)
    tree = _HuffmanTree(weights)

    huffman_offset = HEADER_SIZE + header.enc_length
    packed = _huffman_decompress(
        raw, huffman_offset, tree, header.intermediate_length
    )

    ps = header.bpp // 8
    out_len = header.width * header.height * ps
    pixels = _unpack_zeros(packed, out_len)
    _reverse_average_sampling(pixels, header.width, header.height, ps)
    return _pixels_to_image(pixels, header.width, header.height, header.bpp)


def probe(path: Path) -> Optional[Tuple[str, int, int]]:
    """Return (format, width, height) if this is a CBG file, else None."""
    try:
        header = read_header(path)
    except (CbgError, OSError, struct.error):
        return None
    if header.version >= 2:
        return ("CBG2", header.width, header.height)
    return ("CBG", header.width, header.height)
