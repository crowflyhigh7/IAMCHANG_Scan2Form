"""Stage 2A: CPU-only RapidOCR wrapper for Korean, English, and numeric recognition."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

from scan2form.schema import BBox


@dataclass
class OCRLine:
    """Single detected text line with bounding box and confidence."""

    bbox: BBox
    text: str
    confidence: float


class RapidOCREngine:
    """Thin wrapper around RapidOCR configured for CPU-only execution."""

    def __init__(self, lang: str = "korean") -> None:
        self.lang = lang.lower()
        params: dict[str, object] = {
            "Det.limit_type": "max",
            "Det.limit_side_len": 960,
        }
        if self.lang == "korean":
            params.update({
                "Rec.lang_type": LangRec.KOREAN,
                "Rec.ocr_version": OCRVersion.PPOCRV5,
                "Rec.model_type": ModelType.MOBILE,
            })
        elif self.lang == "en":
            params["Rec.lang_type"] = LangRec.EN
        elif self.lang == "ch":
            params["Rec.lang_type"] = LangRec.CH
        self._engine = RapidOCR(params=params)

    def recognize(self, image: np.ndarray) -> list[OCRLine]:
        """Run OCR on a grayscale or BGR numpy image and return normalized OCRLines."""
        res = self._engine(image)
        if res is None or res.boxes is None or res.txts is None:
            return []

        boxes = res.boxes
        txts = res.txts
        scores = res.scores if res.scores is not None else [1.0] * len(txts)

        lines: list[OCRLine] = []
        for poly, txt, score in zip(boxes, txts, scores):
            text_clean = str(txt).strip()
            if not text_clean:
                continue
            pts = np.asarray(poly, dtype=np.float32)
            x1 = float(np.min(pts[:, 0]))
            y1 = float(np.min(pts[:, 1]))
            x2 = float(np.max(pts[:, 0]))
            y2 = float(np.max(pts[:, 1]))
            lines.append(
                OCRLine(
                    bbox=BBox(x1=x1, y1=y1, x2=x2, y2=y2),
                    text=text_clean,
                    confidence=float(score),
                )
            )
        return lines

    def recognize_crop(self, gray_crop: np.ndarray, pad: int = 24) -> list[OCRLine]:
        """Run OCR on a small cropped cell image with white border padding."""
        if gray_crop.size == 0:
            return []
        padded = cv2.copyMakeBorder(
            gray_crop,
            pad,
            pad,
            pad,
            pad,
            borderType=cv2.BORDER_CONSTANT,
            value=255,
        )
        lines = self.recognize(padded)
        adjusted: list[OCRLine] = []
        for ln in lines:
            adjusted.append(
                OCRLine(
                    bbox=BBox(
                        x1=max(0.0, ln.bbox.x1 - pad),
                        y1=max(0.0, ln.bbox.y1 - pad),
                        x2=max(0.0, ln.bbox.x2 - pad),
                        y2=max(0.0, ln.bbox.y2 - pad),
                    ),
                    text=ln.text,
                    confidence=ln.confidence,
                )
            )
        return adjusted
