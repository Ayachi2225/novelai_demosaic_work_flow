from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Dict, List, Optional

from backend import image_io
from backend.config import BASE_DIR, PROJECTS_DIR, ensure_data_dirs
from backend.models import ImageItem, ProjectData

SUPPORTED_EXTS = image_io.SUPPORTED_EXTS


def project_id_for_dir(input_dir: str) -> str:
    norm = str(Path(input_dir).expanduser().resolve())
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]


def project_dir(project_id: str) -> Path:
    ensure_data_dirs()
    p = PROJECTS_DIR / project_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def candidates_dir(project_id: str, image_id: str, box_id: str) -> Path:
    p = project_dir(project_id) / "candidates" / image_id / box_id
    p.mkdir(parents=True, exist_ok=True)
    return p


def mask_path(project_id: str, image_id: str, box_id: str) -> Path:
    p = project_dir(project_id) / "masks"
    p.mkdir(parents=True, exist_ok=True)
    return p / f"{image_id}_{box_id}.png"


def project_json_path(project_id: str) -> Path:
    return project_dir(project_id) / "project.json"


def save_project(project: ProjectData) -> ProjectData:
    project.updated_at = time.time()
    path = project_json_path(project.id)
    path.write_text(
        json.dumps(project.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return project


def load_project(project_id: str) -> Optional[ProjectData]:
    path = project_json_path(project_id)
    if not path.exists():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    return ProjectData(**raw)


def list_recent_projects() -> List[Dict]:
    ensure_data_dirs()
    items = []
    for p in PROJECTS_DIR.iterdir():
        jp = p / "project.json"
        if jp.exists():
            try:
                raw = json.loads(jp.read_text(encoding="utf-8"))
                items.append(
                    {
                        "id": raw["id"],
                        "name": raw["name"],
                        "input_dir": raw["input_dir"],
                        "output_dir": raw["output_dir"],
                        "image_count": len(raw.get("images", [])),
                        "updated_at": raw.get("updated_at", 0),
                    }
                )
            except Exception:
                continue
    items.sort(key=lambda x: x["updated_at"], reverse=True)
    return items


def resolve_output_dir(input_dir: Path, output_root: Optional[str]) -> str:
    root = Path(output_root or "./output").expanduser()
    if not root.is_absolute():
        root = (BASE_DIR / root).resolve()
    return str(root / input_dir.name)


def resolve_custom_output_dir(output_dir: str) -> str:
    """Resolve a user-picked output folder (used as-is, no sub-folder)."""
    path = Path(output_dir).expanduser()
    if not path.is_absolute():
        path = (BASE_DIR / path).resolve()
    return str(path)


def _scan_files(input_path: Path, recursive: bool) -> List[Path]:
    candidates = input_path.rglob("*") if recursive else input_path.iterdir()
    files: List[Path] = []
    for f in sorted(candidates):
        if not f.is_file() or f.name.startswith("."):
            continue
        if image_io.is_supported_image(f):
            files.append(f)
    return files


def open_or_create_project(
    input_dir_str: str,
    output_root: Optional[str] = None,
    recursive: bool = False,
    output_dir: Optional[str] = None,
) -> ProjectData:
    input_path = Path(input_dir_str).expanduser().resolve()
    if not input_path.exists() or not input_path.is_dir():
        raise FileNotFoundError(f"文件夹不存在: {input_path}")

    pid = project_id_for_dir(str(input_path))
    existing = load_project(pid)
    existing_map: Dict[str, ImageItem] = {}
    if existing:
        existing_map = {img.rel_path: img for img in existing.images}

    files = _scan_files(input_path, recursive)

    images: List[ImageItem] = []
    for f in files:
        rel_path = f.relative_to(input_path).as_posix()
        if rel_path in existing_map:
            item = existing_map[rel_path]
            item.abs_path = str(f)
            images.append(item)
            continue

        meta = image_io.probe_image(f)
        if not meta:
            continue
        fmt, w, h = meta

        img_id = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:10]
        images.append(
            ImageItem(
                id=img_id,
                filename=f.name,
                rel_path=rel_path,
                abs_path=str(f),
                width=w,
                height=h,
                format=fmt,
                ext=f.suffix,
            )
        )

    if output_dir:
        out_dir = resolve_custom_output_dir(output_dir)
    elif existing and existing.output_dir:
        # Preserve a previously customised export folder.
        out_dir = existing.output_dir
    else:
        out_dir = resolve_output_dir(input_path, output_root)
    now = time.time()
    project = ProjectData(
        id=pid,
        name=input_path.name,
        input_dir=str(input_path),
        output_dir=out_dir,
        created_at=existing.created_at if existing else now,
        updated_at=now,
        images=images,
    )
    return save_project(project)
