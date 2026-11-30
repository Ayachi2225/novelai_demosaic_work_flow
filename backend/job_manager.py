from __future__ import annotations

import asyncio
import time
import uuid
from typing import Dict, List, Optional, Tuple

from backend import image_io
from backend.config import load_settings
from backend.models import CandidateItem, GenerateRequest, JobStatus
from backend.novelai_client import NovelAIError, call_colorize
from backend.project_store import candidates_dir, load_project, save_project


class JobManager:
    def __init__(self) -> None:
        self._current_job: Optional[JobStatus] = None
        self._task: Optional[asyncio.Task] = None
        self._cancel_event: asyncio.Event = asyncio.Event()

    def get_status(self) -> Optional[JobStatus]:
        return self._current_job

    def is_running(self) -> bool:
        return self._current_job is not None and self._current_job.running

    def cancel(self) -> Optional[JobStatus]:
        if self._current_job and self._current_job.running:
            self._cancel_event.set()
            self._current_job.cancelled = True
        return self._current_job

    async def start_generation(
        self, project_id: str, req: GenerateRequest
    ) -> JobStatus:
        if self.is_running():
            raise RuntimeError("当前已有正在运行的生成任务，请等待完成或先取消")

        project = load_project(project_id)
        if not project:
            raise FileNotFoundError("项目不存在")

        settings = load_settings()
        if not settings.api_token.strip():
            raise NovelAIError("请先在「设置」中填写 NovelAI Persistent API Token")

        num_candidates = req.num_candidates or settings.default_num_candidates

        # Build work queue: list of (image_id, box_id, prompt, defry, count, append)
        work_items: List[Tuple[str, str, str, int, int, bool]] = []
        target_img_ids = set(req.image_ids) if req.image_ids else None

        for img in project.images:
            if img.skipped:
                continue
            if target_img_ids is not None and img.id not in target_img_ids:
                continue
            if not img.boxes:
                continue

            for box in img.boxes:
                if req.box_id and box.id != req.box_id:
                    continue
                if req.only_missing and not req.append and len(box.candidates) > 0:
                    continue

                effective_prompt = (
                    req.prompt
                    if req.prompt is not None
                    else (box.prompt if box.prompt is not None else settings.default_prompt)
                )
                effective_defry = (
                    req.defry
                    if req.defry is not None
                    else (box.defry if box.defry is not None else settings.default_defry)
                )
                work_items.append(
                    (
                        img.id,
                        box.id,
                        effective_prompt,
                        effective_defry,
                        num_candidates,
                        req.append,
                    )
                )

        if not work_items:
            raise ValueError("没有需要生成的框选区域（请先画框，或关闭「仅生成未生成的框」）")

        total_calls = sum(item[4] for item in work_items)
        job = JobStatus(
            job_id=uuid.uuid4().hex[:10],
            running=True,
            cancelled=False,
            total_tasks=total_calls,
            completed_tasks=0,
            failed_tasks=0,
            current_label="准备开始...",
            errors=[],
            started_at=time.time(),
        )
        self._current_job = job
        self._cancel_event = asyncio.Event()
        self._task = asyncio.create_task(
            self._run_worker(project_id, work_items, job)
        )
        return job

    async def _run_worker(
        self,
        project_id: str,
        work_items: List[Tuple[str, str, str, int, int, bool]],
        job: JobStatus,
    ) -> None:
        settings = load_settings()
        try:
            for img_id, box_id, prompt, defry, count, append in work_items:
                if self._cancel_event.is_set():
                    break

                project = load_project(project_id)
                if not project:
                    break
                img_item = next((i for i in project.images if i.id == img_id), None)
                if not img_item:
                    continue
                box_item = next((b for b in img_item.boxes if b.id == box_id), None)
                if not box_item:
                    continue

                # If not appending, clear previous candidates for this box
                if not append:
                    box_item.candidates = []
                    box_item.selected_candidate_id = None
                    save_project(project)

                # Load and crop original image once per box
                try:
                    with image_io.open_image(img_item.abs_path) as orig:
                        x1 = max(0, min(orig.width - 1, box_item.x))
                        y1 = max(0, min(orig.height - 1, box_item.y))
                        x2 = max(x1 + 1, min(orig.width, box_item.x + box_item.w))
                        y2 = max(y1 + 1, min(orig.height, box_item.y + box_item.h))
                        crop_img = orig.crop((x1, y1, x2, y2)).copy()
                except Exception as exc:
                    job.failed_tasks += count
                    job.errors.append(f"{img_item.filename}: 读取原图失败 ({exc})")
                    continue

                cdir = candidates_dir(project_id, img_id, box_id)

                for idx in range(count):
                    if self._cancel_event.is_set():
                        break

                    job.current_label = (
                        f"{img_item.filename} [{box_id}] 第 {idx + 1}/{count} 张"
                    )
                    try:
                        png_bytes, out_w, out_h = await call_colorize(
                            crop_image=crop_img,
                            api_token=settings.api_token,
                            prompt=prompt,
                            defry=defry,
                            opus_free_limit=settings.opus_free_limit,
                            proxy_url=settings.proxy_url,
                            api_base_url=settings.api_base_url,
                        )
                        cand_id = uuid.uuid4().hex[:8]
                        cand_filename = f"{cand_id}.png"
                        (cdir / cand_filename).write_bytes(png_bytes)

                        # Reload project before mutating to avoid clobbering concurrent UI edits
                        project = load_project(project_id)
                        if project:
                            cur_img = next(
                                (i for i in project.images if i.id == img_id), None
                            )
                            if cur_img:
                                cur_box = next(
                                    (b for b in cur_img.boxes if b.id == box_id), None
                                )
                                if cur_box:
                                    cur_box.candidates.append(
                                        CandidateItem(
                                            id=cand_id,
                                            filename=cand_filename,
                                            prompt=prompt,
                                            defry=defry,
                                            created_at=time.time(),
                                            width=out_w,
                                            height=out_h,
                                        )
                                    )
                                    if not cur_box.selected_candidate_id:
                                        cur_box.selected_candidate_id = cand_id
                                    # Reset needs_review back to none so it shows up as generated/ready for review
                                    if cur_img.review_state == "needs_review":
                                        cur_img.review_state = "none"
                                    save_project(project)

                        job.completed_tasks += 1
                    except Exception as exc:
                        job.failed_tasks += 1
                        job.errors.append(
                            f"{img_item.filename} #{idx + 1}: {exc}"
                        )

                    if (
                        settings.request_delay_sec > 0
                        and not self._cancel_event.is_set()
                    ):
                        await asyncio.sleep(settings.request_delay_sec)
        finally:
            job.running = False
            job.finished_at = time.time()
            job.current_label = "已取消" if job.cancelled else "已完成"


job_manager = JobManager()
