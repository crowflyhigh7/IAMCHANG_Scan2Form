"""Stage 2B (Optional): Local Ollama VLM refiner for low-confidence cells and checkboxes.

Strictly optional (disabled by default) and forced to CPU-only (`num_gpu: 0`).
Zero external API calls.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass

import cv2
import httpx
import numpy as np

from scan2form.config import PipelineConfig
from scan2form.schema import BBox


@dataclass
class VLMRefinement:
    """Result from local VLM cell refinement."""

    text: str
    used: bool = False


class OllamaVLMRefiner:
    """Optional local Ollama VLM client (e.g., qwen2.5vl:3b on CPU)."""

    def __init__(self, config: PipelineConfig) -> None:
        self.config = config
        self._available: bool | None = None

    def is_available(self) -> bool:
        """Check once whether local Ollama server is reachable."""
        if not self.config.use_vlm:
            return False
        if self._available is not None:
            return self._available
        try:
            with httpx.Client(timeout=2.0) as client:
                resp = client.get(f"{self.config.vlm_base_url.rstrip('/')}/api/tags")
                self._available = resp.status_code == 200
        except Exception:
            self._available = False
        return self._available

    def refine_cell(
        self,
        color_img: np.ndarray,
        bbox: BBox,
        ocr_text: str,
        is_checkbox_candidate: bool = False,
    ) -> VLMRefinement:
        """Ask local Ollama VLM to read a cropped cell image on CPU."""
        if not self.is_available():
            return VLMRefinement(text=ocr_text, used=False)

        h, w = color_img.shape[:2]
        pad = 6
        x1 = max(0, int(bbox.x1) - pad)
        y1 = max(0, int(bbox.y1) - pad)
        x2 = min(w, int(bbox.x2) + pad)
        y2 = min(h, int(bbox.y2) + pad)
        if x2 <= x1 or y2 <= y1:
            return VLMRefinement(text=ocr_text, used=False)

        crop = color_img[y1:y2, x1:x2]
        ok, buf = cv2.imencode(".png", crop)
        if not ok:
            return VLMRefinement(text=ocr_text, used=False)

        img_b64 = base64.b64encode(buf.tobytes()).decode("ascii")
        if is_checkbox_candidate:
            prompt = (
                "이 이미지 안의 체크박스 상태(☑ 또는 ☐)와 텍스트만 정확히 한 줄로 출력하세요. "
                "설명이나 부가 문장은 쓰지 마세요."
            )
        else:
            prompt = (
                "이 표 셀 이미지의 한글, 숫자, 금액 텍스트만 정확히 그대로 출력하세요. "
                f"(기존 OCR 참고: {ocr_text!r}) 설명 없이 텍스트만 출력하세요."
            )

        payload = {
            "model": self.config.vlm_model,
            "prompt": prompt,
            "images": [img_b64],
            "stream": False,
            "options": {
                "num_gpu": 0,
                "temperature": 0.0,
            },
        }
        try:
            with httpx.Client(timeout=45.0) as client:
                resp = client.post(
                    f"{self.config.vlm_base_url.rstrip('/')}/api/generate",
                    json=payload,
                )
                resp.raise_for_status()
                data = resp.json()
                refined = (data.get("response") or "").strip()
                if refined:
                    return VLMRefinement(text=refined, used=True)
        except (httpx.HTTPError, json.JSONDecodeError, ValueError):
            pass
        return VLMRefinement(text=ocr_text, used=False)
