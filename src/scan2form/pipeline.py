"""End-to-end orchestrator for the CPU-only Scan2Form pipeline."""

from __future__ import annotations

import gc
import logging
import time
from dataclasses import dataclass
from pathlib import Path

from scan2form.config import PipelineConfig
from scan2form.schema import DocumentIR, TableBlock
from scan2form.stage1_preprocess import load_pages, preprocess_page
from scan2form.stage2_layout import analyze_page_layout
from scan2form.stage2_ocr import RapidOCREngine
from scan2form.stage2_vlm import OllamaVLMRefiner
from scan2form.stage3_style import extract_styles
from scan2form.stage4_excel import generate_xlsx
from scan2form.stage4_word import generate_docx

logger = logging.getLogger("scan2form")


@dataclass
class PipelineOutputs:
    """Paths and IR produced by running the pipeline."""

    doc_ir: DocumentIR
    xlsx_path: Path | None = None
    docx_path: Path | None = None
    ir_path: Path | None = None
    timings_sec: dict[str, float] | None = None


def run_pipeline(
    input_path: Path,
    output_dir: Path,
    fmt: str = "both",
    config: PipelineConfig | None = None,
    save_ir: bool = False,
) -> PipelineOutputs:
    """Run Stage 1 -> Stage 2 -> (Optional VLM) -> Stage 3 -> Stage 4 on `input_path`."""
    cfg = config or PipelineConfig()
    output_dir.mkdir(parents=True, exist_ok=True)
    assets_dir = output_dir / f"{input_path.stem}_assets"

    timings: dict[str, float] = {}
    t0 = time.perf_counter()
    raw_pages = load_pages(input_path, dpi=cfg.dpi)
    timings["load_pages"] = round(time.perf_counter() - t0, 3)

    ocr_engine = RapidOCREngine(lang=cfg.ocr_lang)
    vlm_refiner = OllamaVLMRefiner(cfg) if cfg.use_vlm else None

    doc_ir = DocumentIR(source_path=str(input_path))

    for idx, bgr_img in enumerate(raw_pages):
        t_s1 = time.perf_counter()
        prep = preprocess_page(bgr_img, cfg, page_index=idx)
        timings[f"page_{idx + 1}_stage1"] = round(time.perf_counter() - t_s1, 3)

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

        # Optional Stage 2B: CPU-only local Ollama VLM refinement for low-confidence cells
        if vlm_refiner is not None and vlm_refiner.is_available():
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

        # Release large per-page arrays promptly to keep RAM footprint low
        del prep, bgr_img
        gc.collect()

    ir_path: Path | None = None
    if save_ir:
        ir_path = output_dir / f"{input_path.stem}.ir.json"
        doc_ir.save_json(ir_path)

    xlsx_path: Path | None = None
    docx_path: Path | None = None
    t_s4 = time.perf_counter()
    if fmt in ("xlsx", "both"):
        xlsx_path = generate_xlsx(doc_ir, output_dir / f"{input_path.stem}.xlsx", cfg)
    if fmt in ("docx", "both"):
        docx_path = generate_docx(doc_ir, output_dir / f"{input_path.stem}.docx", cfg)
    timings["stage4_generate"] = round(time.perf_counter() - t_s4, 3)

    logger.info("Pipeline completed in %s", timings)
    return PipelineOutputs(
        doc_ir=doc_ir,
        xlsx_path=xlsx_path,
        docx_path=docx_path,
        ir_path=ir_path,
        timings_sec=timings,
    )
