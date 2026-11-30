from __future__ import annotations

import asyncio
import base64
import io
import os
import platform
import string
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from backend import image_io
from backend.compositor import (
    composite_image,
    render_preview_bytes,
    save_in_original_format,
)
from backend.config import BASE_DIR, DATA_DIR, ensure_data_dirs, load_settings, save_settings
from backend.job_manager import job_manager
from backend.models import (
    AppSettings,
    ExportRequest,
    GenerateRequest,
    OpenFolderRequest,
    ProjectData,
    SelectCandidateRequest,
    UpdateBoxesRequest,
    UpdateImageStateRequest,
)
from backend.novelai_client import NovelAIError
from backend.project_store import (
    candidates_dir,
    list_recent_projects,
    load_project,
    mask_path,
    open_or_create_project,
    save_project,
)

FRONTEND_DIR = BASE_DIR / "frontend"

app = FastAPI(title="WebWuMa - NovelAI Colorize 去码无缝合成工具")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _serialize_project(project: ProjectData) -> Dict[str, Any]:
    data = project.model_dump()
    counts = {
        "total": len(project.images),
        "unmarked": 0,
        "annotated": 0,
        "skipped": 0,
        "generated": 0,
        "needs_review": 0,
        "approved": 0,
    }
    for img_obj, img_dict in zip(project.images, data["images"]):
        st = img_obj.compute_status()
        img_dict["status"] = st
        counts[st] = counts.get(st, 0) + 1
    data["stats"] = counts
    return data


def _require_project(project_id: str) -> ProjectData:
    project = load_project(project_id)
    if not project:
        raise HTTPException(status_code=404, detail="项目不存在")
    return project


def _require_image(project: ProjectData, image_id: str):
    img = next((i for i in project.images if i.id == image_id), None)
    if not img:
        raise HTTPException(status_code=404, detail="图片不存在")
    return img


# ---------------- Settings ----------------

@app.get("/api/settings")
def api_get_settings():
    return load_settings().model_dump()


@app.put("/api/settings")
def api_save_settings(settings: AppSettings):
    saved = save_settings(settings)
    return saved.model_dump()


# ---------------- Custom Background Image ----------------

def _find_background_file() -> Optional[Path]:
    ensure_data_dirs()
    for p in sorted(DATA_DIR.glob("custom_bg.*")):
        if p.is_file():
            return p
    return None


@app.get("/api/background")
def api_get_background():
    bg = _find_background_file()
    if not bg:
        raise HTTPException(status_code=404, detail="未设置自定义背景")
    asset_path, media_type = image_io.preview_asset(bg)
    return FileResponse(
        asset_path,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/background")
async def api_upload_background(file: UploadFile = File(...)):
    ensure_data_dirs()
    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="上传文件为空")
    if len(raw) > 25 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="背景图片不能超过 25MB")

    fmt = image_io.sniff_format(raw[:32])
    if not fmt:
        raise HTTPException(status_code=400, detail="不支持的图片格式")

    ext_map = {
        "PNG": ".png",
        "JPEG": ".jpg",
        "WEBP": ".webp",
        "GIF": ".gif",
        "BMP": ".bmp",
        "TIFF": ".tiff",
    }
    ext = ext_map.get(fmt, ".png")

    for old in DATA_DIR.glob("custom_bg.*"):
        try:
            old.unlink()
        except OSError:
            pass

    dest = DATA_DIR / f"custom_bg{ext}"
    dest.write_bytes(raw)

    settings = load_settings()
    settings.bg_image_enabled = True
    save_settings(settings)
    return {"ok": True, "bg_image_enabled": True}


@app.delete("/api/background")
def api_delete_background():
    ensure_data_dirs()
    for old in DATA_DIR.glob("custom_bg.*"):
        try:
            old.unlink()
        except OSError:
            pass
    settings = load_settings()
    settings.bg_image_enabled = False
    save_settings(settings)
    return {"ok": True, "bg_image_enabled": False}


# ---------------- Folder Picker & Browser ----------------

@app.get("/api/pick-folder")
async def api_pick_folder(purpose: str = Query(default="input")):
    """Open native OS folder picker dialog (macOS / Windows / Linux) and return selected path."""
    sys_name = platform.system()
    title = "选择输出文件夹" if purpose == "output" else "选择包含待处理图片的本地文件夹"

    def _pick_macos() -> str:
        res = subprocess.run(
            [
                "osascript",
                "-e",
                f'POSIX path of (choose folder with prompt "{title}")',
            ],
            capture_output=True,
            text=True,
        )
        return res.stdout.strip() if res.returncode == 0 else ""

    def _pick_tkinter() -> str:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        folder = filedialog.askdirectory(title=title)
        root.destroy()
        return folder or ""

    def _pick_windows() -> str:
        try:
            return _pick_tkinter()
        except Exception:
            ps_script = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                f"$f.Description = '{title}'; "
                "if ($f.ShowDialog() -eq 'OK') { [Console]::Out.Write($f.SelectedPath) }"
            )
            res = subprocess.run(
                ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
                capture_output=True,
                text=True,
            )
            return res.stdout.strip() if res.returncode == 0 else ""

    def _pick_linux() -> str:
        try:
            res = subprocess.run(
                ["zenity", "--file-selection", "--directory", f"--title={title}"],
                capture_output=True,
                text=True,
            )
            if res.returncode == 0:
                return res.stdout.strip()
        except FileNotFoundError:
            pass
        try:
            return _pick_tkinter()
        except Exception:
            return ""

    if sys_name == "Darwin":
        chosen = await asyncio.to_thread(_pick_macos)
    elif sys_name == "Windows":
        chosen = await asyncio.to_thread(_pick_windows)
    else:
        chosen = await asyncio.to_thread(_pick_linux)

    return {"path": chosen}


@app.get("/api/browse-dirs")
def api_browse_dirs(path: str = Query(default="~")):
    is_win = platform.system() == "Windows"

    if is_win and path == "__DRIVES__":
        drives: List[Dict[str, str]] = []
        for letter in string.ascii_uppercase:
            dp = Path(f"{letter}:\\")
            if dp.exists():
                drives.append({"name": f"{letter}:\\", "path": str(dp)})
        return {"current": "此电脑 (磁盘列表)", "parent": None, "dirs": drives}

    target = Path(path).expanduser()
    if not target.exists() or not target.is_dir():
        target = Path.home()
    target = target.resolve()

    if target.parent != target:
        parent: Optional[str] = str(target.parent)
    elif is_win:
        parent = "__DRIVES__"
    else:
        parent = None

    subdirs: List[Dict[str, str]] = []
    try:
        for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir() and not entry.name.startswith("."):
                subdirs.append({"name": entry.name, "path": str(entry)})
    except PermissionError:
        pass
    return {"current": str(target), "parent": parent, "dirs": subdirs}


class OpenPathRequest(BaseModel):
    path: str


@app.post("/api/open-output-folder")
def api_open_output_folder(req: OpenPathRequest):
    p = Path(req.path).expanduser().resolve()
    p.mkdir(parents=True, exist_ok=True)
    sys_name = platform.system()
    if sys_name == "Darwin":
        subprocess.Popen(["open", str(p)])
    elif sys_name == "Windows":
        if hasattr(os, "startfile"):
            os.startfile(str(p))
        else:
            subprocess.Popen(["explorer", str(p)])
    else:
        subprocess.Popen(["xdg-open", str(p)])
    return {"ok": True, "path": str(p)}


# ---------------- Projects ----------------

@app.get("/api/projects")
def api_list_projects():
    return {"projects": list_recent_projects()}


@app.post("/api/projects/open")
def api_open_project(req: OpenFolderRequest):
    settings = load_settings()
    try:
        project = open_or_create_project(
            input_dir_str=req.input_dir,
            output_root=req.output_root or settings.output_root,
            recursive=req.recursive,
            output_dir=req.output_dir,
        )
    except FileNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _serialize_project(project)


@app.get("/api/projects/{project_id}")
def api_get_project(project_id: str):
    project = _require_project(project_id)
    return _serialize_project(project)


# ---------------- Images & Previews ----------------

@app.get("/api/projects/{project_id}/images/{image_id}/original")
def api_get_original(project_id: str, image_id: str):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    p = Path(img.abs_path)
    if not p.exists():
        raise HTTPException(status_code=404, detail="原图文件已被移动或删除")
    try:
        asset, media_type = image_io.preview_asset(p)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"无法解码原图: {exc}") from exc
    return FileResponse(asset, media_type=media_type)


@app.get("/api/projects/{project_id}/images/{image_id}/thumb")
def api_get_thumb(project_id: str, image_id: str, size: int = 220):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    p = Path(img.abs_path)
    if not p.exists():
        raise HTTPException(status_code=404, detail="原图不存在")
    try:
        with image_io.open_image(p) as im:
            im_copy = im.convert("RGB")
            im_copy.thumbnail((size, size), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im_copy.save(buf, format="JPEG", quality=82)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"无法解码缩略图: {exc}") from exc
    return Response(
        content=buf.getvalue(),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/api/projects/{project_id}/images/{image_id}/composite")
def api_get_composite(
    project_id: str,
    image_id: str,
    max_dim: Optional[int] = Query(default=None, ge=128, le=8192),
):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    png_bytes = render_preview_bytes(project_id, img, max_dim=max_dim)
    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/projects/{project_id}/images/{image_id}/candidates/{box_id}/{filename}")
def api_get_candidate(
    project_id: str, image_id: str, box_id: str, filename: str
):
    cpath = candidates_dir(project_id, image_id, box_id) / filename
    if not cpath.exists():
        raise HTTPException(status_code=404, detail="候选图不存在")
    return FileResponse(cpath, media_type="image/png")


# ---------------- Annotations & Review State ----------------

@app.put("/api/projects/{project_id}/images/{image_id}/boxes")
def api_update_boxes(
    project_id: str, image_id: str, req: UpdateBoxesRequest
):
    project = _require_project(project_id)
    img = _require_image(project, image_id)

    old_map = {b.id: b for b in img.boxes}
    merged_boxes = []
    for new_b in req.boxes:
        old_b = old_map.get(new_b.id)
        if old_b:
            # Preserve existing candidates & selection if box coordinates did not change
            geom_same = (
                old_b.x == new_b.x
                and old_b.y == new_b.y
                and old_b.w == new_b.w
                and old_b.h == new_b.h
            )
            if geom_same and not new_b.candidates:
                new_b.candidates = old_b.candidates
                new_b.selected_candidate_id = old_b.selected_candidate_id
                new_b.has_custom_mask = old_b.has_custom_mask
        merged_boxes.append(new_b)

    img.boxes = merged_boxes
    if img.boxes and img.skipped:
        img.skipped = False
    save_project(project)
    return _serialize_project(project)


@app.patch("/api/projects/{project_id}/images/{image_id}/state")
def api_update_image_state(
    project_id: str, image_id: str, req: UpdateImageStateRequest
):
    project = _require_project(project_id)
    img = _require_image(project, image_id)

    if req.skipped is not None:
        img.skipped = req.skipped
        if req.skipped:
            img.review_state = "none"
    if req.review_state is not None:
        img.review_state = req.review_state
    if req.review_note is not None:
        img.review_note = req.review_note

    save_project(project)
    return _serialize_project(project)


@app.post("/api/projects/{project_id}/images/{image_id}/select")
def api_select_candidate(
    project_id: str, image_id: str, req: SelectCandidateRequest
):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    box = next((b for b in img.boxes if b.id == req.box_id), None)
    if not box:
        raise HTTPException(status_code=404, detail="框选区域不存在")

    if req.candidate_id is not None:
        box.selected_candidate_id = req.candidate_id or None
    if req.blend_mode is not None:
        box.blend_mode = req.blend_mode
    if req.mask_shape is not None:
        box.mask_shape = req.mask_shape
    if req.feather_px is not None:
        box.feather_px = max(0, min(120, int(req.feather_px)))

    save_project(project)
    return _serialize_project(project)


# ---------------- Custom Brush/Eraser Mask ----------------

class MaskUploadRequest(BaseModel):
    data_url: str


@app.get("/api/projects/{project_id}/images/{image_id}/masks/{box_id}")
def api_get_mask(project_id: str, image_id: str, box_id: str):
    mp = mask_path(project_id, image_id, box_id)
    if not mp.exists():
        raise HTTPException(status_code=404, detail="无自定义蒙版")
    return FileResponse(mp, media_type="image/png", headers={"Cache-Control": "no-store"})


@app.put("/api/projects/{project_id}/images/{image_id}/masks/{box_id}")
def api_save_mask(
    project_id: str, image_id: str, box_id: str, req: MaskUploadRequest
):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    box = next((b for b in img.boxes if b.id == box_id), None)
    if not box:
        raise HTTPException(status_code=404, detail="框选区域不存在")

    raw = req.data_url
    if "," in raw:
        raw = raw.split(",", 1)[1]
    try:
        png_bytes = base64.b64decode(raw)
        with Image.open(io.BytesIO(png_bytes)) as m:
            gray = m.convert("L")
            mp = mask_path(project_id, image_id, box_id)
            gray.save(mp, format="PNG")
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"蒙版图像无效: {exc}") from exc

    box.has_custom_mask = True
    save_project(project)
    return {"ok": True}


@app.delete("/api/projects/{project_id}/images/{image_id}/masks/{box_id}")
def api_reset_mask(project_id: str, image_id: str, box_id: str):
    project = _require_project(project_id)
    img = _require_image(project, image_id)
    box = next((b for b in img.boxes if b.id == box_id), None)
    if not box:
        raise HTTPException(status_code=404, detail="框选区域不存在")

    mp = mask_path(project_id, image_id, box_id)
    if mp.exists():
        mp.unlink()
    box.has_custom_mask = False
    save_project(project)
    return {"ok": True}


# ---------------- Generation Jobs ----------------

@app.post("/api/projects/{project_id}/generate")
async def api_start_generate(project_id: str, req: GenerateRequest):
    try:
        job = await job_manager.start_generation(project_id, req)
        return job.model_dump()
    except (NovelAIError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/jobs/current")
def api_get_job():
    st = job_manager.get_status()
    return st.model_dump() if st else {"running": False}


@app.post("/api/jobs/cancel")
def api_cancel_job():
    st = job_manager.cancel()
    return st.model_dump() if st else {"running": False}


# ---------------- Export ----------------

@app.post("/api/projects/{project_id}/export")
def api_export_project(project_id: str, req: ExportRequest):
    project = _require_project(project_id)
    out_dir = Path(req.output_dir or project.output_dir).expanduser().resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if req.output_dir:
        project.output_dir = str(out_dir)

    exported_files: List[str] = []
    skipped_count = 0
    unready_count = 0
    errors: List[str] = []

    for img in project.images:
        # Strictly do NOT export skipped images
        if img.skipped:
            skipped_count += 1
            continue

        if req.mode == "approved_only" and img.review_state != "approved":
            unready_count += 1
            continue

        has_selected = any(b.selected_candidate_id for b in img.boxes)
        if not has_selected:
            unready_count += 1
            continue

        try:
            composited, applied = composite_image(project_id, img)
            if not applied:
                unready_count += 1
                continue
            dest_rel = image_io.export_rel_path(img.rel_path)
            dest = out_dir / dest_rel
            save_in_original_format(composited, img.abs_path, dest)
            img.exported = True
            exported_files.append(dest_rel.as_posix())
        except Exception as exc:
            errors.append(f"{img.filename}: {exc}")

    save_project(project)
    return {
        "output_dir": str(out_dir),
        "exported_count": len(exported_files),
        "exported_files": exported_files,
        "skipped_count": skipped_count,
        "unready_count": unready_count,
        "errors": errors,
    }


# ---------------- Static Frontend ----------------

if FRONTEND_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
