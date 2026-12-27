"""Background job queue and IR edit/regeneration manager for Scan2Form web app."""

from __future__ import annotations

import gc
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2

from scan2form.config import PipelineConfig
from scan2form.schema import DocumentIR, ParagraphBlock, TableBlock
from scan2form.stage1_preprocess import load_pages, preprocess_page, write_image_unicode
from scan2form.stage2_layout import analyze_page_layout, classify_data_type
from scan2form.stage2_ocr import RapidOCREngine
from scan2form.stage2_vlm import OllamaVLMRefiner
from scan2form.stage3_style import extract_styles
from scan2form.stage4_excel import generate_xlsx
from scan2form.stage4_word import generate_docx


@dataclass
class JobRecord:
    """State and outputs of a single conversion job."""

    job_id: str
    filename: str
    input_path: Path
    work_dir: Path
    config: PipelineConfig
    output_format: str = "both"
    status: str = "queued"  # queued | processing | completed | failed
    stage: str = "대기 중"
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    timings_sec: dict[str, float] = field(default_factory=dict)
    page_count: int = 0
    xlsx_path: Path | None = None
    docx_path: Path | None = None
    ir_path: Path | None = None
    doc_ir: DocumentIR | None = None


class JobManager:
    """Single-worker CPU-safe job queue for Scan2Form."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = base_dir or Path("data/jobs")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, JobRecord] = {}
        self._lock = threading.Lock()
        # Single worker protects 16GB RAM CPU-only machines from concurrent OOM
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scan2form-worker")
        self._ocr_engines: dict[str, RapidOCREngine] = {}

    def _get_ocr(self, lang: str) -> RapidOCREngine:
        if lang not in self._ocr_engines:
            self._ocr_engines[lang] = RapidOCREngine(lang=lang)
        return self._ocr_engines[lang]

    def submit_job(
        self,
        filename: str,
        content: bytes,
        config: PipelineConfig,
        output_format: str = "both",
    ) -> JobRecord:
        """Persist uploaded bytes and enqueue conversion job."""
        job_id = uuid.uuid4().hex[:12]
        work_dir = self.base_dir / job_id
        work_dir.mkdir(parents=True, exist_ok=True)
        input_path = work_dir / filename
        input_path.write_bytes(content)

        record = JobRecord(
            job_id=job_id,
            filename=filename,
            input_path=input_path,
            work_dir=work_dir,
            config=config,
            output_format=output_format,
        )
        with self._lock:
            self._jobs[job_id] = record

        self._executor.submit(self._run_job, job_id)
        return record

    def get_job(self, job_id: str) -> JobRecord | None:
        with self._lock:
            return self._jobs.get(job_id)

    def _save_preview(self, color_img, out_path: Path, max_width: int = 1400) -> None:
        h, w = color_img.shape[:2]
        if w > max_width:
            scale = max_width / float(w)
            resized = cv2.resize(color_img, (max_width, int(round(h * scale))), interpolation=cv2.INTER_AREA)
        else:
            resized = color_img
        write_image_unicode(out_path, resized)

    def _run_job(self, job_id: str) -> None:
        job = self.get_job(job_id)
        if job is None:
            return

        job.status = "processing"
        job.stage = "1단계: 이미지 로드 및 전처리 중"
        cfg = job.config
        assets_dir = job.work_dir / "assets"
        previews_dir = job.work_dir / "previews"
        timings: dict[str, float] = {}

        try:
            t0 = time.perf_counter()
            raw_pages = load_pages(job.input_path, dpi=cfg.dpi)
            timings["load_pages"] = round(time.perf_counter() - t0, 3)
            job.page_count = len(raw_pages)

            ocr_engine = self._get_ocr(cfg.ocr_lang)
            vlm_refiner = OllamaVLMRefiner(cfg) if cfg.use_vlm else None
            doc_ir = DocumentIR(source_path=str(job.input_path))

            for idx, bgr_img in enumerate(raw_pages):
                job.stage = f"{idx + 1}/{len(raw_pages)} 페이지 전처리 중"
                t_s1 = time.perf_counter()
                prep = preprocess_page(bgr_img, cfg, page_index=idx)
                self._save_preview(prep.color_img, previews_dir / f"page_{idx + 1}_preview.png")
                timings[f"page_{idx + 1}_stage1"] = round(time.perf_counter() - t_s1, 3)

                job.stage = f"{idx + 1}/{len(raw_pages)} 페이지 OCR 및 표 구조 분석 중"
                t_s2 = time.perf_counter()
                ocr_lines = ocr_engine.recognize(prep.enhanced_gray)
                layout = analyze_page_layout(
                    page_index=idx,
                    color_img=prep.color_img,
                    binary_img=prep.binary_img,
                    ocr_lines=ocr_lines,
                    config=cfg,
                    ocr_engine=ocr_engine,
                    enhanced_gray=prep.enhanced_gray,
                )
                timings[f"page_{idx + 1}_stage2"] = round(time.perf_counter() - t_s2, 3)

                if vlm_refiner is not None and vlm_refiner.is_available():
                    job.stage = f"{idx + 1}/{len(raw_pages)} 페이지 로컬 VLM 보정 중"
                    t_vlm = time.perf_counter()
                    for elem in layout.page_ir.elements:
                        if isinstance(elem, TableBlock):
                            for cell in elem.cells:
                                is_cb = any(ch in cell.text for ch in ("□", "☐", "☑", "■"))
                                if cell.confidence < cfg.vlm_confidence_threshold or is_cb:
                                    res = vlm_refiner.refine_cell(
                                        prep.color_img,
                                        cell.bbox,
                                        cell.text,
                                        is_checkbox_candidate=is_cb,
                                    )
                                    if res.used:
                                        cell.text = res.text
                    timings[f"page_{idx + 1}_stage2b_vlm"] = round(time.perf_counter() - t_vlm, 3)

                job.stage = f"{idx + 1}/{len(raw_pages)} 페이지 시각 스타일 추출 중"
                t_s3 = time.perf_counter()
                page_ir = extract_styles(
                    page_ir=layout.page_ir,
                    color_img=prep.color_img,
                    binary_img=prep.binary_img,
                    cell_line_boxes=layout.cell_line_boxes,
                    paragraph_line_boxes=layout.paragraph_line_boxes,
                    output_assets_dir=assets_dir,
                    config=cfg,
                )
                timings[f"page_{idx + 1}_stage3"] = round(time.perf_counter() - t_s3, 3)
                doc_ir.pages.append(page_ir)

                del prep, bgr_img
                gc.collect()

            job.stage = "4단계: 오피스 파일 생성 중"
            t_s4 = time.perf_counter()
            stem = Path(job.filename).stem
            ir_path = job.work_dir / f"{stem}.ir.json"
            doc_ir.save_json(ir_path)

            xlsx_path: Path | None = None
            docx_path: Path | None = None
            if job.output_format in ("xlsx", "both"):
                xlsx_path = job.work_dir / f"{stem}.xlsx"
                generate_xlsx(doc_ir, xlsx_path, cfg)
            if job.output_format in ("docx", "both"):
                docx_path = job.work_dir / f"{stem}.docx"
                generate_docx(doc_ir, docx_path, cfg)
            timings["stage4_generate"] = round(time.perf_counter() - t_s4, 3)

            job.doc_ir = doc_ir
            job.ir_path = ir_path
            job.xlsx_path = xlsx_path
            job.docx_path = docx_path
            job.timings_sec = timings
            job.stage = "변환 완료"
            job.status = "completed"
        except Exception as exc:
            job.status = "failed"
            job.stage = "오류 발생"
            job.error = str(exc)

    def apply_edits_and_regenerate(self, job_id: str, edits: list[dict[str, Any]]) -> JobRecord:
        """Apply inline text edits from the review UI and regenerate .xlsx / .docx."""
        job = self.get_job(job_id)
        if job is None or job.doc_ir is None:
            raise KeyError(f"Job not found or not completed: {job_id}")

        with self._lock:
            for edit in edits:
                p_idx = int(edit.get("page_index", 0))
                if not (0 <= p_idx < len(job.doc_ir.pages)):
                    continue
                page = job.doc_ir.pages[p_idx]
                block_id = str(edit.get("block_id", ""))
                new_text = str(edit.get("text", ""))

                for elem in page.elements:
                    if elem.block_id != block_id:
                        continue
                    if isinstance(elem, TableBlock) and "row" in edit and "col" in edit:
                        r, c = int(edit["row"]), int(edit["col"])
                        for cell in elem.cells:
                            if cell.row == r and cell.col == c:
                                cell.text = new_text
                                cell.data_type = classify_data_type(new_text)  # type: ignore[assignment]
                                break
                    elif isinstance(elem, ParagraphBlock):
                        elem.text = new_text

            if job.ir_path is not None:
                job.doc_ir.save_json(job.ir_path)
            if job.xlsx_path is not None:
                generate_xlsx(job.doc_ir, job.xlsx_path, job.config)
            if job.docx_path is not None:
                generate_docx(job.doc_ir, job.docx_path, job.config)

        return job
