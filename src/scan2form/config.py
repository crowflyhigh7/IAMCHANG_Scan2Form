"""Pipeline configuration for Scan2Form."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass
class PipelineConfig:
    """Configuration for the 4-stage CPU-only Scan2Form pipeline."""

    dpi: int = 300
    deskew: bool = True
    denoise: bool = True
    ocr_lang: str = "korean"  # "korean", "en", "ch"
    column_snap_tolerance_mm: float = 2.5
    default_font_name: str = "맑은 고딕"
    use_vlm: bool = False
    vlm_base_url: str = "http://localhost:11434"
    vlm_model: str = "qwen2.5vl:3b"
    vlm_confidence_threshold: float = 0.75
    debug_dir: Path | None = None
