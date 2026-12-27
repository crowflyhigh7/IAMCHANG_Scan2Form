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
        res = self._engine(image, use_det=True, use_cls=True, use_rec=True)
        boxes = getattr(res, "boxes", None)
        txts = getattr(res, "txts", None)
        if res is None or boxes is None or txts is None:
            return []

        scores = getattr(res, "scores", None)
        if scores is None:
            scores = [1.0] * len(txts)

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

    def recognize_cell_bands(
        self,
        enhanced_gray: np.ndarray,
        binary_img: np.ndarray,
        cell_bbox: BBox,
        inset: int = 7,
    ) -> list[OCRLine]:
        """Bypass DBNet and run rec-only OCR on horizontal ink bands inside a small bordered cell."""
        h_img, w_img = binary_img.shape[:2]
        x1 = max(0, int(round(cell_bbox.x1)) + inset)
        y1 = max(0, int(round(cell_bbox.y1)) + inset)
        x2 = min(w_img, int(round(cell_bbox.x2)) - inset)
        y2 = min(h_img, int(round(cell_bbox.y2)) - inset)
        if x2 <= x1 + 8 or y2 <= y1 + 8:
            return []

        patch_b = binary_img[y1:y2, x1:x2]
        row_has = (patch_b < 128).any(axis=1)
        bands: list[tuple[int, int]] = []
        in_band = False
        start = 0
        for i, has_ink in enumerate(row_has):
            if has_ink and not in_band:
                start = i
                in_band = True
            elif not has_ink and in_band:
                if bands and start - bands[-1][1] <= 12:
                    bands[-1] = (bands[-1][0], i)
                else:
                    bands.append((start, i))
                in_band = False
        if in_band:
            if bands and start - bands[-1][1] <= 12:
                bands[-1] = (bands[-1][0], len(row_has))
            else:
                bands.append((start, len(row_has)))

        lines: list[OCRLine] = []
        pw = x2 - x1
        ph = y2 - y1
        for by1, by2 in bands:
            if by2 - by1 < 12:
                continue
            sub_b = patch_b[by1:by2, :]
            if int(np.sum(sub_b < 128)) < 25:
                continue
            _, sxs = np.where(sub_b < 128)
            if len(sxs) == 0:
                continue
            bx1 = max(0, int(sxs.min()) - 6)
            bx2 = min(pw, int(sxs.max()) + 7)
            ry1 = max(0, by1 - 4)
            ry2 = min(ph, by2 + 4)

            crop = enhanced_gray[y1 + ry1 : y1 + ry2, x1 + bx1 : x1 + bx2]
            if crop.size == 0:
                continue
            padded = cv2.copyMakeBorder(crop, 8, 8, 12, 12, cv2.BORDER_CONSTANT, value=255)
            res = self._engine(padded, use_det=False, use_cls=False, use_rec=True)
            if res and res.txts:
                txt = str(res.txts[0]).strip()
                score = float(res.scores[0]) if res.scores else 0.8
                if txt and score >= 0.55:
                    lines.append(
                        OCRLine(
                            bbox=BBox(
                                x1=float(x1 + bx1),
                                y1=float(y1 + ry1),
                                x2=float(x1 + bx2),
                                y2=float(y1 + ry2),
                            ),
                            text=txt,
                            confidence=score,
                        )
                    )
        return lines
