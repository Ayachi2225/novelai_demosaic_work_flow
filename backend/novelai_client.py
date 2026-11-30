from __future__ import annotations

import base64
import io
import math
import zipfile
from typing import Optional, Tuple

import httpx
from PIL import Image

NOVELAI_DEFAULT_BASE_URL = "https://image.novelai.net"
NOVELAI_AUGMENT_PATH = "/ai/augment-image"
OPUS_MAX_PIXELS = 1024 * 1024  # 1,048,576 px


class NovelAIError(RuntimeError):
    pass


def resolve_augment_url(api_base_url: Optional[str]) -> str:
    """
    Resolve the final Colorize API URL.
    Accepts either a base URL (with optional port/prefix, e.g. https://api.example.com:8443)
    or a full endpoint URL already ending with /ai/augment-image.
    """
    base = (api_base_url or "").strip().rstrip("/")
    if not base:
        base = NOVELAI_DEFAULT_BASE_URL
    if base.endswith(NOVELAI_AUGMENT_PATH):
        return base
    return f"{base}{NOVELAI_AUGMENT_PATH}"


def compute_target_dimensions(
    width: int,
    height: int,
    opus_free_limit: bool = True,
) -> Tuple[int, int]:
    """
    Compute NovelAI-compatible dimensions (multiples of 64, min 64).
    If opus_free_limit is True, scale down proportionally so target_w * target_h <= 1024 * 1024.
    """
    w = max(64, int(round(width / 64.0) * 64))
    h = max(64, int(round(height / 64.0) * 64))

    if opus_free_limit and (w * h > OPUS_MAX_PIXELS):
        scale = math.sqrt(OPUS_MAX_PIXELS / float(w * h))
        w = max(64, int(math.floor((w * scale) / 64.0) * 64))
        h = max(64, int(math.floor((h * scale) / 64.0) * 64))
        while w * h > OPUS_MAX_PIXELS:
            if w >= h and w > 64:
                w -= 64
            elif h > 64:
                h -= 64
            else:
                break

    return w, h


def encode_crop_for_novelai(
    crop_image: Image.Image,
    opus_free_limit: bool = True,
) -> Tuple[str, int, int]:
    target_w, target_h = compute_target_dimensions(
        crop_image.width, crop_image.height, opus_free_limit=opus_free_limit
    )
    rgb = crop_image.convert("RGB")
    if rgb.size != (target_w, target_h):
        rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    rgb.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return b64, target_w, target_h


def extract_png_from_zip(raw_bytes: bytes) -> bytes:
    """
    NovelAI /ai/augment-image returns a zip archive containing a PNG image.
    Also tolerate direct PNG bytes in case the backend ever returns raw PNG.
    """
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return raw_bytes

    try:
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            names = zf.namelist()
            if not names:
                raise NovelAIError("NovelAI 返回了空的 ZIP 压缩包")
            png_names = [n for n in names if n.lower().endswith(".png")]
            target_name = png_names[0] if png_names else names[0]
            return zf.read(target_name)
    except zipfile.BadZipFile as exc:
        preview = raw_bytes[:200].decode("utf-8", errors="replace")
        raise NovelAIError(f"无法解析 NovelAI 返回的数据: {preview}") from exc


async def call_colorize(
    crop_image: Image.Image,
    api_token: str,
    prompt: str = "",
    defry: int = 3,
    opus_free_limit: bool = True,
    proxy_url: Optional[str] = None,
    api_base_url: Optional[str] = None,
    timeout_sec: float = 120.0,
) -> Tuple[bytes, int, int]:
    token = api_token.strip()
    if not token:
        raise NovelAIError("未配置 API Token，请在右上角「设置」中填写 Token")

    endpoint_url = resolve_augment_url(api_base_url)

    b64_img, target_w, target_h = encode_crop_for_novelai(
        crop_image, opus_free_limit=opus_free_limit
    )

    payload = {
        "req_type": "colorize",
        "width": target_w,
        "height": target_h,
        "image": b64_img,
        "defry": max(0, min(5, int(defry))),
        "prompt": prompt or "",
    }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/x-zip-compressed, application/octet-stream, */*",
    }

    client_kwargs = {"timeout": timeout_sec}
    if proxy_url and proxy_url.strip():
        client_kwargs["proxy"] = proxy_url.strip()

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            resp = await client.post(
                endpoint_url,
                headers=headers,
                json=payload,
            )
    except httpx.ProxyError as exc:
        raise NovelAIError(f"代理连接失败 ({proxy_url}): {exc}") from exc
    except httpx.RequestError as exc:
        raise NovelAIError(f"请求 NovelAI API 失败: {exc}") from exc

    if resp.status_code == 401:
        raise NovelAIError("NovelAI 鉴权失败 (401)：请检查 Persistent API Token 是否正确")
    if resp.status_code == 402:
        raise NovelAIError("NovelAI 余额/点数不足 (402)：请检查 Anlas 余额或开启 Opus 免费尺寸限制")
    if resp.status_code == 429:
        raise NovelAIError("NovelAI 请求过于频繁 (429)：请适当调大请求间隔秒数")
    if resp.status_code >= 400:
        detail = resp.text[:300]
        raise NovelAIError(f"NovelAI API 错误 ({resp.status_code}): {detail}")

    png_bytes = extract_png_from_zip(resp.content)
    return png_bytes, target_w, target_h
