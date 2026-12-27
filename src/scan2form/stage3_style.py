"""Stage 3: OpenCV-based visual style extraction (colors, borders, fonts, alignment, stamps)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from scan2form.config import PipelineConfig
from scan2form.schema import (
    BBox,
    BorderSide,
    CellBorders,
    CellStyle,
    GraphicBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
)
from scan2form.stage1_preprocess import write_image_unicode


def _bgr_to_hex(bgr: np.ndarray | tuple[int, int, int]) -> str:
    b, g, r = int(bgr[0]), int(bgr[1]), int(bgr[2])
    b = max(0, min(255, b))
    g = max(0, min(255, g))
    r = max(0, min(255, r))
    return f"{r:02X}{g:02X}{b:02X}"


def _sample_cell_colors(
    color_img: np.ndarray,
    bbox: BBox,
) -> tuple[str | None, str]:
    """Sample cell background color (None if white) and text ink color."""
    h, w = color_img.shape[:2]
    inset = 4
    x1 = max(0, int(round(bbox.x1)) + inset)
    y1 = max(0, int(round(bbox.y1)) + inset)
    x2 = min(w, int(round(bbox.x2)) - inset)
    y2 = min(h, int(round(bbox.y2)) - inset)
    if x2 <= x1 + 2 or y2 <= y1 + 2:
        return None, "000000"

    roi = color_img[y1:y2, x1:x2]
    gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)

    # Background pixels are the brighter ~75% of the cell interior
    bg_thresh = float(np.percentile(gray, 60))
    bg_mask = gray >= max(bg_thresh - 10.0, 0.0)
    bg_pixels = roi[bg_mask]
    if len(bg_pixels) == 0:
        return None, "000000"

    bg_median = np.median(bg_pixels, axis=0)
    # Treat near-white paper as no fill
    if bg_median[0] >= 240 and bg_median[1] >= 240 and bg_median[2] >= 240:
        bg_hex: str | None = None
    else:
        bg_hex = _bgr_to_hex(bg_median)

    # Ink pixels are significantly darker than background
    bg_lum = float(np.mean(bg_median))
    ink_mask = gray < max(40.0, bg_lum - 45.0)
    ink_pixels = roi[ink_mask]
    if len(ink_pixels) >= 12:
        text_median = np.median(ink_pixels, axis=0)
        text_hex = _bgr_to_hex(text_median)
    else:
        text_hex = "000000"

    return bg_hex, text_hex


def _measure_border_side(
    binary_img: np.ndarray,
    color_img: np.ndarray,
    bbox: BBox,
    side: str,
) -> BorderSide:
    """Detect whether a border exists on `side` ('top'|'bottom'|'left'|'right') and its style."""
    h, w = binary_img.shape[:2]
    band = 5
    x1, y1, x2, y2 = int(round(bbox.x1)), int(round(bbox.y1)), int(round(bbox.x2)), int(round(bbox.y2))

    if side == "top":
        sx1, sy1, sx2, sy2 = max(0, x1 + 2), max(0, y1 - band), min(w, x2 - 2), min(h, y1 + band + 1)
        axis = 0  # collapse vertically -> coverage along x
    elif side == "bottom":
        sx1, sy1, sx2, sy2 = max(0, x1 + 2), max(0, y2 - band), min(w, x2 - 2), min(h, y2 + band + 1)
        axis = 0
    elif side == "left":
        sx1, sy1, sx2, sy2 = max(0, x1 - band), max(0, y1 + 2), min(w, x1 + band + 1), min(h, y2 - 2)
        axis = 1  # collapse horizontally -> coverage along y
    elif side == "right":
        sx1, sy1, sx2, sy2 = max(0, x2 - band), max(0, y1 + 2), min(w, x2 + band + 1), min(h, y2 - 2)
        axis = 1
    else:
        raise ValueError(f"Unknown border side: {side}")

    if sx2 <= sx1 + 2 or sy2 <= sy1 + 2:
        return BorderSide(present=False, style="none")

    strip_bin = binary_img[sy1:sy2, sx1:sx2]
    ink = (strip_bin < 128).astype(np.uint8)
    # Per-column (or per-row) presence of ink
    along = ink.max(axis=axis)
    coverage = float(np.mean(along))

    if coverage < 0.45:
        return BorderSide(present=False, style="none")

    # Estimate thickness: median count of ink pixels perpendicular to the line where ink is present
    perp_counts = ink.sum(axis=axis)
    active_counts = perp_counts[perp_counts > 0]
    width_px = float(np.median(active_counts)) if len(active_counts) > 0 else 1.0

    # Detect dashed pattern: many transitions along the line with moderate coverage
    transitions = int(np.sum(np.abs(np.diff(along.astype(np.int8)))))
    if 0.45 <= coverage <= 0.80 and transitions >= 6:
        style = "dashed"
    elif width_px <= 2.5:
        style = "thin"
    elif width_px <= 5.0:
        style = "medium"
    else:
        style = "thick"

    strip_color = color_img[sy1:sy2, sx1:sx2]
    ink_bgr = strip_color[ink > 0]
    color_hex = _bgr_to_hex(np.median(ink_bgr, axis=0)) if len(ink_bgr) > 0 else "000000"

    return BorderSide(
        present=True,
        style=style,  # type: ignore[arg-type]
        width_px=round(width_px, 2),
        color_hex=color_hex,
    )


def _estimate_font_pt_and_bold(
    binary_img: np.ndarray,
    text_bboxes: list[BBox],
    dpi: int,
    fallback_pt: float = 10.0,
) -> tuple[float, bool]:
    """Estimate font size in pt and boldness from OCR line boxes."""
    if not text_bboxes:
        return fallback_pt, False

    heights = [b.height for b in text_bboxes if b.height > 2]
    if not heights:
        return fallback_pt, False

    median_h = float(np.median(heights))
    # Empirical scale factor: OCR box height includes ascenders/descenders + slight padding
    raw_pt = (median_h * 72.0 / float(dpi)) * 0.72
    font_pt = max(7.0, min(28.0, round(raw_pt * 2.0) / 2.0))

    # Estimate boldness via ink density inside text boxes
    h_img, w_img = binary_img.shape[:2]
    densities: list[float] = []
    for b in text_bboxes:
        x1, y1 = max(0, int(b.x1)), max(0, int(b.y1))
        x2, y2 = min(w_img, int(b.x2)), min(h_img, int(b.y2))
        if x2 > x1 + 2 and y2 > y1 + 2:
            patch = binary_img[y1:y2, x1:x2]
            densities.append(float(np.mean(patch < 128)))
    is_bold = bool(densities and float(np.median(densities)) >= 0.28)
    return font_pt, is_bold


def _estimate_alignment(cell_bbox: BBox, text_bboxes: list[BBox]) -> tuple[str, str]:
    """Estimate horizontal ('left'|'center'|'right') and vertical ('top'|'center'|'bottom') alignment."""
    if not text_bboxes or cell_bbox.width <= 0 or cell_bbox.height <= 0:
        return "left", "center"

    tx1 = min(b.x1 for b in text_bboxes)
    ty1 = min(b.y1 for b in text_bboxes)
    tx2 = max(b.x2 for b in text_bboxes)
    ty2 = max(b.y2 for b in text_bboxes)

    left_gap = max(0.0, tx1 - cell_bbox.x1)
    right_gap = max(0.0, cell_bbox.x2 - tx2)
    horiz_span = left_gap + right_gap
    if horiz_span > 6.0:
        ratio = left_gap / horiz_span
        if ratio > 0.65:
            h_align = "right"
        elif 0.35 <= ratio <= 0.65:
            h_align = "center"
        else:
            h_align = "left"
    else:
        h_align = "left"

    top_gap = max(0.0, ty1 - cell_bbox.y1)
    bottom_gap = max(0.0, cell_bbox.y2 - ty2)
    vert_span = top_gap + bottom_gap
    if vert_span > 6.0:
        v_ratio = top_gap / vert_span
        if v_ratio < 0.28:
            v_align = "top"
        elif v_ratio > 0.72:
            v_align = "bottom"
        else:
            v_align = "center"
    else:
        v_align = "center"

    return h_align, v_align


def _export_transparent_graphic(
    color_img: np.ndarray,
    bbox: BBox,
    output_path: Path,
) -> Path:
    """Crop a graphic (stamp/logo/signature), remove white paper background, and save PNG."""
    h, w = color_img.shape[:2]
    x1 = max(0, int(round(bbox.x1)))
    y1 = max(0, int(round(bbox.y1)))
    x2 = min(w, int(round(bbox.x2)))
    y2 = min(h, int(round(bbox.y2)))
    crop = color_img[y1:y2, x1:x2]

    bgra = cv2.cvtColor(crop, cv2.COLOR_BGR2BGRA)
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
    min_channel = np.min(crop, axis=2)
    # Near-white and low-saturation pixels become transparent
    is_paper = (min_channel > 210) & (hsv[:, :, 1] < 35)
    alpha = np.where(is_paper, 0, 255).astype(np.uint8)
    # Lightly smooth alpha edge
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)
    bgra[:, :, 3] = alpha

    write_image_unicode(output_path, bgra)
    return output_path


def extract_styles(
    page_ir: PageIR,
    color_img: np.ndarray,
    binary_img: np.ndarray,
    cell_line_boxes: dict[tuple[str, int, int], list[BBox]],
    paragraph_line_boxes: dict[str, list[BBox]],
    output_assets_dir: Path | None,
    config: PipelineConfig,
) -> PageIR:
    """Populate visual style fields on all tables, paragraphs, and graphics in `page_ir`."""
    for elem in page_ir.elements:
        if isinstance(elem, TableBlock):
            for cell in elem.cells:
                bg_hex, text_hex = _sample_cell_colors(color_img, cell.bbox)
                borders = CellBorders(
                    top=_measure_border_side(binary_img, color_img, cell.bbox, "top"),
                    bottom=_measure_border_side(binary_img, color_img, cell.bbox, "bottom"),
                    left=_measure_border_side(binary_img, color_img, cell.bbox, "left"),
                    right=_measure_border_side(binary_img, color_img, cell.bbox, "right"),
                )
                line_boxes = cell_line_boxes.get((elem.block_id, cell.row, cell.col), [])
                font_pt, is_bold = _estimate_font_pt_and_bold(binary_img, line_boxes, page_ir.dpi)
                h_align, v_align = _estimate_alignment(cell.bbox, line_boxes)

                # If cell has shaded background and short header-like text, bias toward bold
                if bg_hex is not None and len(cell.text) <= 20 and cell.row <= 2:
                    is_bold = True

                cell.style = CellStyle(
                    bg_color_hex=bg_hex,
                    text_color_hex=text_hex,
                    font_name=config.default_font_name,
                    font_size_pt=font_pt,
                    bold=is_bold,
                    h_align=h_align,  # type: ignore[arg-type]
                    v_align=v_align,  # type: ignore[arg-type]
                    borders=borders,
                )

        elif isinstance(elem, ParagraphBlock):
            _, text_hex = _sample_cell_colors(color_img, elem.bbox)
            line_boxes = paragraph_line_boxes.get(elem.block_id, [elem.bbox])
            font_pt, is_bold = _estimate_font_pt_and_bold(binary_img, line_boxes, page_ir.dpi, fallback_pt=11.0)
            elem.text_color_hex = text_hex
            elem.font_name = config.default_font_name
            elem.font_size_pt = font_pt
            elem.bold = is_bold or elem.is_heading

        elif isinstance(elem, GraphicBlock) and output_assets_dir is not None:
            asset_path = output_assets_dir / f"page_{page_ir.page_index + 1}_{elem.block_id}.png"
            _export_transparent_graphic(color_img, elem.bbox, asset_path)
            elem.image_path = str(asset_path)

    return page_ir
