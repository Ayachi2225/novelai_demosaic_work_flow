from __future__ import annotations

import io
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

from backend import codecs, image_io
from backend.models import BoxItem, ImageItem
from backend.project_store import candidates_dir, mask_path


def _make_rect_feather_mask(w: int, h: int, feather_px: int) -> np.ndarray:
    """
    Create a smooth [0.0, 1.0] float32 rectangular feather mask of shape (h, w)
    using a cosine ramp along all four edges.
    """
    if feather_px <= 0:
        return np.ones((h, w), dtype=np.float32)

    fx = min(feather_px, max(1, w // 2))
    fy = min(feather_px, max(1, h // 2))

    x_ramp = np.ones(w, dtype=np.float32)
    if fx > 0:
        t = np.linspace(0.0, 1.0, fx, endpoint=False, dtype=np.float32)
        ramp = 0.5 - 0.5 * np.cos(np.pi * t)
        x_ramp[:fx] = ramp
        x_ramp[w - fx :] = ramp[::-1]

    y_ramp = np.ones(h, dtype=np.float32)
    if fy > 0:
        t = np.linspace(0.0, 1.0, fy, endpoint=False, dtype=np.float32)
        ramp = 0.5 - 0.5 * np.cos(np.pi * t)
        y_ramp[:fy] = ramp
        y_ramp[h - fy :] = ramp[::-1]

    return np.outer(y_ramp, x_ramp).astype(np.float32)


def _make_ellipse_feather_mask(w: int, h: int, feather_px: int) -> np.ndarray:
    """
    Create a smooth [0.0, 1.0] float32 elliptical feather mask inscribed in (w, h).
    Corners stay 0.0 (pure original pixels), transitioning via a cosine ramp over
    `feather_px` pixels inward from the ellipse perimeter.
    """
    rx = max(1.0, w / 2.0)
    ry = max(1.0, h / 2.0)
    ys, xs = np.ogrid[:h, :w]
    dx = (xs.astype(np.float32) + 0.5) - rx
    dy = (ys.astype(np.float32) + 0.5) - ry

    r_outer = np.sqrt((dx / rx) ** 2 + (dy / ry) ** 2)

    if feather_px <= 0:
        return (r_outer <= 1.0).astype(np.float32)

    rx_in = max(1e-3, rx - float(feather_px))
    ry_in = max(1e-3, ry - float(feather_px))
    r_inner = np.sqrt((dx / rx_in) ** 2 + (dy / ry_in) ** 2)

    mask = np.zeros((h, w), dtype=np.float32)
    inside_core = r_inner <= 1.0
    mask[inside_core] = 1.0

    band = (~inside_core) & (r_outer < 1.0)
    if np.any(band):
        ro = r_outer[band]
        ri = np.maximum(r_inner[band], 1e-6)
        denom = np.maximum(1.0 - (ro / ri), 1e-6)
        t = np.clip((1.0 - ro) / denom, 0.0, 1.0)
        mask[band] = 0.5 - 0.5 * np.cos(np.pi * t)

    return mask


def _make_feather_mask(
    w: int, h: int, feather_px: int, mask_shape: str = "ellipse"
) -> np.ndarray:
    if mask_shape == "rectangle":
        return _make_rect_feather_mask(w, h, feather_px)
    return _make_ellipse_feather_mask(w, h, feather_px)


def _load_user_mask(
    project_id: str, image_id: str, box: BoxItem, w: int, h: int
) -> Optional[np.ndarray]:
    mp = mask_path(project_id, image_id, box.id)
    if not mp.exists():
        return None
    try:
        with Image.open(mp) as m:
            m_gray = m.convert("L")
            if m_gray.size != (w, h):
                m_gray = m_gray.resize((w, h), Image.Resampling.BILINEAR)
            arr = np.asarray(m_gray, dtype=np.float32) / 255.0
            # Light blur so brush/eraser strokes blend softly
            arr = cv2.GaussianBlur(arr, (0, 0), sigmaX=1.5, sigmaY=1.5)
            return np.clip(arr, 0.0, 1.0)
    except Exception:
        return None


def _color_match_border(
    cand_rgb: np.ndarray, orig_rgb: np.ndarray, border_px: int = 12
) -> np.ndarray:
    """
    Match per-channel mean/std of candidate to original using the border ring
    of the crop box, avoiding harsh tone shifts on anime/CG skin tones.
    """
    h, w, _ = cand_rgb.shape
    b = max(2, min(border_px, w // 4, h // 4))

    ring = np.zeros((h, w), dtype=bool)
    ring[:b, :] = True
    ring[-b:, :] = True
    ring[:, :b] = True
    ring[:, -b:] = True

    cand_f = cand_rgb.astype(np.float32)
    orig_f = orig_rgb.astype(np.float32)
    out = cand_f.copy()

    for c in range(3):
        src_vals = cand_f[:, :, c][ring]
        dst_vals = orig_f[:, :, c][ring]
        src_mean, src_std = float(src_vals.mean()), float(src_vals.std())
        dst_mean, dst_std = float(dst_vals.mean()), float(dst_vals.std())

        if src_std < 1e-3:
            scale = 1.0
        else:
            scale = np.clip(dst_std / src_std, 0.75, 1.35)

        matched = (cand_f[:, :, c] - src_mean) * scale + dst_mean
        # Blend 70% matched + 30% original candidate to keep natural contrast
        out[:, :, c] = 0.7 * matched + 0.3 * cand_f[:, :, c]

    return np.clip(out, 0, 255).astype(np.uint8)


def _poisson_blend_box(
    base_rgb: np.ndarray,
    cand_rgb: np.ndarray,
    x: int,
    y: int,
    w: int,
    h: int,
    alpha_mask: np.ndarray,
) -> np.ndarray:
    """
    Safely perform OpenCV Poisson seamlessClone on a padded ROI, then soften
    with alpha_mask so edge feathering and brush eraser edits remain respected.
    """
    img_h, img_w, _ = base_rgb.shape
    pad = max(16, min(48, max(w, h) // 4))

    rx1 = max(0, x - pad)
    ry1 = max(0, y - pad)
    rx2 = min(img_w, x + w + pad)
    ry2 = min(img_h, y + h + pad)

    roi_dst = base_rgb[ry1:ry2, rx1:rx2].copy()
    roi_h, roi_w, _ = roi_dst.shape

    local_x = x - rx1
    local_y = y - ry1

    # Ensure at least 2px margin inside ROI for seamlessClone stability
    m_x1 = max(2, local_x)
    m_y1 = max(2, local_y)
    m_x2 = min(roi_w - 2, local_x + w)
    m_y2 = min(roi_h - 2, local_y + h)

    if m_x2 <= m_x1 + 4 or m_y2 <= m_y1 + 4:
        # Fallback to feather if box is right against image border and too small
        orig_patch = base_rgb[y : y + h, x : x + w].astype(np.float32)
        a = alpha_mask[:, :, None]
        blended = cand_rgb.astype(np.float32) * a + orig_patch * (1.0 - a)
        return np.clip(blended, 0, 255).astype(np.uint8)

    # Build source canvas of same size as ROI
    roi_src = roi_dst.copy()
    roi_src[local_y : local_y + h, local_x : local_x + w] = cand_rgb

    # Binary mask inside safe inner region where alpha_mask > 0.05
    bin_mask = np.zeros((roi_h, roi_w), dtype=np.uint8)
    sub_alpha = (alpha_mask > 0.05).astype(np.uint8) * 255
    bin_mask[local_y : local_y + h, local_x : local_x + w] = sub_alpha
    bin_mask[:m_y1, :] = 0
    bin_mask[m_y2:, :] = 0
    bin_mask[:, :m_x1] = 0
    bin_mask[:, m_x2:] = 0

    ys, xs = np.where(bin_mask > 0)
    if len(xs) < 16:
        return base_rgb[y : y + h, x : x + w].copy()

    cx = int((xs.min() + xs.max()) // 2)
    cy = int((ys.min() + ys.max()) // 2)

    try:
        src_bgr = cv2.cvtColor(roi_src, cv2.COLOR_RGB2BGR)
        dst_bgr = cv2.cvtColor(roi_dst, cv2.COLOR_RGB2BGR)
        cloned_bgr = cv2.seamlessClone(
            src_bgr, dst_bgr, bin_mask, (cx, cy), cv2.NORMAL_CLONE
        )
        cloned_rgb = cv2.cvtColor(cloned_bgr, cv2.COLOR_BGR2RGB)
        cloned_patch = cloned_rgb[local_y : local_y + h, local_x : local_x + w]
    except cv2.error:
        cloned_patch = cand_rgb

    orig_patch = base_rgb[y : y + h, x : x + w].astype(np.float32)
    a = alpha_mask[:, :, None]
    out = cloned_patch.astype(np.float32) * a + orig_patch * (1.0 - a)
    return np.clip(out, 0, 255).astype(np.uint8)


def composite_image(
    project_id: str,
    image_item: ImageItem,
    only_box_id: Optional[str] = None,
) -> Tuple[Image.Image, bool]:
    """
    Composite selected candidates onto the original image.
    Returns (PIL.Image, has_any_applied_candidate).
    """
    with image_io.open_image(image_item.abs_path) as orig_pil:
        orig_mode = orig_pil.mode
        has_alpha = orig_mode in ("RGBA", "LA") or (
            orig_mode == "P" and "transparency" in orig_pil.info
        )

        if has_alpha:
            rgba = orig_pil.convert("RGBA")
            alpha_channel = rgba.getchannel("A")
            base_rgb = np.asarray(rgba.convert("RGB"), dtype=np.uint8).copy()
        else:
            alpha_channel = None
            base_rgb = np.asarray(orig_pil.convert("RGB"), dtype=np.uint8).copy()

    img_h, img_w, _ = base_rgb.shape
    applied = False

    for box in image_item.boxes:
        if only_box_id and box.id != only_box_id:
            continue
        if not box.selected_candidate_id:
            continue

        cand_meta = next(
            (c for c in box.candidates if c.id == box.selected_candidate_id), None
        )
        if not cand_meta:
            continue

        cand_file = candidates_dir(project_id, image_item.id, box.id) / cand_meta.filename
        if not cand_file.exists():
            continue

        x = max(0, min(img_w - 1, int(box.x)))
        y = max(0, min(img_h - 1, int(box.y)))
        w = max(1, min(img_w - x, int(box.w)))
        h = max(1, min(img_h - y, int(box.h)))

        with Image.open(cand_file) as cim:
            cand_pil = cim.convert("RGB")
            if cand_pil.size != (w, h):
                cand_pil = cand_pil.resize((w, h), Image.Resampling.LANCZOS)
            cand_rgb = np.asarray(cand_pil, dtype=np.uint8)

        feather_mask = _make_feather_mask(
            w, h, box.feather_px, mask_shape=box.mask_shape
        )
        user_mask = _load_user_mask(project_id, image_item.id, box, w, h)
        if user_mask is not None:
            alpha_mask = feather_mask * user_mask
        else:
            alpha_mask = feather_mask

        orig_patch = base_rgb[y : y + h, x : x + w]

        if box.blend_mode == "poisson":
            blended_patch = _poisson_blend_box(
                base_rgb, cand_rgb, x, y, w, h, alpha_mask
            )
        elif box.blend_mode == "color_match_feather":
            matched = _color_match_border(
                cand_rgb, orig_patch, border_px=max(8, box.feather_px)
            )
            a = alpha_mask[:, :, None]
            blended_patch = np.clip(
                matched.astype(np.float32) * a + orig_patch.astype(np.float32) * (1.0 - a),
                0,
                255,
            ).astype(np.uint8)
        else:
            # Default: feather
            a = alpha_mask[:, :, None]
            blended_patch = np.clip(
                cand_rgb.astype(np.float32) * a + orig_patch.astype(np.float32) * (1.0 - a),
                0,
                255,
            ).astype(np.uint8)

        base_rgb[y : y + h, x : x + w] = blended_patch
        applied = True

    out_img = Image.fromarray(base_rgb, mode="RGB")
    if alpha_channel is not None:
        out_img = out_img.convert("RGBA")
        out_img.putalpha(alpha_channel)

    return out_img, applied


def render_preview_bytes(
    project_id: str,
    image_item: ImageItem,
    max_dim: Optional[int] = None,
) -> bytes:
    out_img, _ = composite_image(project_id, image_item)
    if max_dim and max(out_img.width, out_img.height) > max_dim:
        out_img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    out_img.save(buf, format="PNG")
    return buf.getvalue()


def save_in_original_format(
    composited: Image.Image,
    original_path: str,
    dest_path: Path,
) -> None:
    """
    Save the composited image strictly preserving the original image format and filename
    (including extensionless files and supported proprietary engine formats).
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    orig_p = Path(original_path)

    # 1. Proprietary engine formats with native lossless re-encoders (CBG / TLG5 / TLG0 / RPGMV)
    custom_fmt = image_io.custom_format_of(orig_p)
    if custom_fmt:
        codecs.encode_custom(composited, custom_fmt, dest_path, original_path=orig_p)
        return

    ext = dest_path.suffix.lower()

    icc_profile = None
    exif_bytes = None
    orig_format = None
    try:
        sniffed = image_io.sniff_format(image_io._read_magic(orig_p))
        with image_io.open_image(orig_p) as orig:
            orig_format = (orig.format or sniffed or "").upper() or None
            icc_profile = orig.info.get("icc_profile")
            exif_bytes = orig.info.get("exif")
    except Exception:
        pass

    save_kwargs = {}
    if icc_profile:
        save_kwargs["icc_profile"] = icc_profile

    # 2. Standard formats: prefer destination extension when present,
    #    otherwise fall back to original sniffed/detected format (keeping
    #    extensionless filenames intact for repacking).
    if ext in (".jpg", ".jpeg") or (not ext and orig_format == "JPEG"):
        rgb = composited.convert("RGB")
        if exif_bytes and orig_format == "JPEG":
            save_kwargs["exif"] = exif_bytes
        rgb.save(dest_path, format="JPEG", quality=95, subsampling=0, **save_kwargs)
    elif ext == ".webp" or (not ext and orig_format == "WEBP"):
        if exif_bytes and orig_format == "WEBP":
            save_kwargs["exif"] = exif_bytes
        composited.save(dest_path, format="WEBP", quality=95, method=4, **save_kwargs)
    elif ext == ".bmp" or (not ext and orig_format == "BMP"):
        composited.convert("RGB").save(dest_path, format="BMP")
    elif ext in (".tif", ".tiff") or (not ext and orig_format == "TIFF"):
        composited.save(dest_path, format="TIFF", **save_kwargs)
    elif ext == ".gif" or (not ext and orig_format == "GIF"):
        composited.save(dest_path, format="GIF")
    elif ext == ".tga" or (not ext and orig_format == "TGA"):
        composited.save(dest_path, format="TGA")
    else:
        # Default PNG (lossless, preserves RGBA if present)
        composited.save(dest_path, format="PNG", **save_kwargs)
