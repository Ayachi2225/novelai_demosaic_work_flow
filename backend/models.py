from __future__ import annotations

from typing import Dict, List, Literal, Optional
from pydantic import BaseModel, Field


ImageStatus = Literal[
    "unmarked",
    "annotated",
    "skipped",
    "generated",
    "needs_review",
    "approved",
]

BlendMode = Literal["feather", "color_match_feather", "poisson"]
MaskShape = Literal["ellipse", "rectangle"]


class AppSettings(BaseModel):
    api_base_url: str = "https://image.novelai.net"
    api_token: str = ""
    proxy_url: str = ""
    default_prompt: str = "uncensored"
    default_defry: int = Field(default=3, ge=0, le=5)
    default_num_candidates: int = Field(default=4, ge=1, le=12)
    opus_free_limit: bool = True
    request_delay_sec: float = Field(default=1.0, ge=0.0, le=30.0)
    default_blend_mode: BlendMode = "feather"
    default_mask_shape: MaskShape = "ellipse"
    default_feather_px: int = Field(default=16, ge=0, le=120)
    output_root: str = "./output"
    bg_image_enabled: bool = False
    bg_opacity: float = Field(default=0.35, ge=0.0, le=1.0)
    bg_blur_px: int = Field(default=4, ge=0, le=30)


class CandidateItem(BaseModel):
    id: str
    filename: str
    prompt: str = ""
    defry: int = 3
    created_at: float
    width: int = 0
    height: int = 0


class BoxItem(BaseModel):
    id: str
    x: int
    y: int
    w: int
    h: int
    prompt: Optional[str] = None
    defry: Optional[int] = None
    blend_mode: BlendMode = "feather"
    mask_shape: MaskShape = "ellipse"
    feather_px: int = Field(default=16, ge=0, le=120)
    has_custom_mask: bool = False
    candidates: List[CandidateItem] = Field(default_factory=list)
    selected_candidate_id: Optional[str] = None


class ImageItem(BaseModel):
    id: str
    filename: str
    rel_path: str
    abs_path: str
    width: int
    height: int
    format: str  # e.g. PNG, JPEG, WEBP
    ext: str     # e.g. .png, .jpg
    skipped: bool = False
    review_state: Literal["none", "needs_review", "approved"] = "none"
    review_note: str = ""
    boxes: List[BoxItem] = Field(default_factory=list)
    exported: bool = False

    def compute_status(self) -> ImageStatus:
        if self.skipped:
            return "skipped"
        if self.review_state == "approved":
            return "approved"
        if self.review_state == "needs_review":
            return "needs_review"
        if not self.boxes:
            return "unmarked"
        if all(len(b.candidates) > 0 for b in self.boxes):
            return "generated"
        return "annotated"


class ProjectData(BaseModel):
    id: str
    name: str
    input_dir: str
    output_dir: str
    created_at: float
    updated_at: float
    images: List[ImageItem] = Field(default_factory=list)


class OpenFolderRequest(BaseModel):
    input_dir: str
    output_root: Optional[str] = None
    output_dir: Optional[str] = None
    recursive: bool = False


class UpdateBoxesRequest(BaseModel):
    boxes: List[BoxItem]


class UpdateImageStateRequest(BaseModel):
    skipped: Optional[bool] = None
    review_state: Optional[Literal["none", "needs_review", "approved"]] = None
    review_note: Optional[str] = None


class SelectCandidateRequest(BaseModel):
    box_id: str
    candidate_id: Optional[str] = None
    blend_mode: Optional[BlendMode] = None
    mask_shape: Optional[MaskShape] = None
    feather_px: Optional[int] = None


class GenerateRequest(BaseModel):
    image_ids: Optional[List[str]] = None
    box_id: Optional[str] = None
    num_candidates: Optional[int] = None
    prompt: Optional[str] = None
    defry: Optional[int] = None
    append: bool = False
    only_missing: bool = True


class ExportRequest(BaseModel):
    mode: Literal["approved_only", "all_selected"] = "approved_only"
    output_dir: Optional[str] = None


class JobStatus(BaseModel):
    job_id: str
    running: bool
    cancelled: bool = False
    total_tasks: int = 0
    completed_tasks: int = 0
    failed_tasks: int = 0
    current_label: str = ""
    errors: List[str] = Field(default_factory=list)
    started_at: float = 0.0
    finished_at: Optional[float] = None
