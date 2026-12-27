"""Stage 2C: OpenCV morphological table/merge detection, stamp detection, and layout assembly."""

from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np

from scan2form.config import PipelineConfig
from scan2form.schema import (
    BBox,
    GraphicBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TableCell,
    px_to_mm,
)
from scan2form.stage2_ocr import OCRLine, RapidOCREngine

_DATE_RE = re.compile(r"^\d{4}[-./년]\s*\d{1,2}[-./월]\s*\d{1,2}일?$")
_CURRENCY_RE = re.compile(r"^[₩$€¥]?\s*[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?\s*원?$|^[₩$€¥]\s*[+-]?\d+(?:\.\d+)?$|\d+원$")
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


@dataclass
class LayoutResult:
    """Intermediate layout output before Stage 3 styling."""

    page_ir: PageIR
    cell_line_boxes: dict[tuple[str, int, int], list[BBox]]
    paragraph_line_boxes: dict[str, list[BBox]]


def classify_data_type(text: str) -> str:
    """Classify cell text into 'currency', 'number', 'date', or 'text'."""
    cleaned = text.strip()
    if not cleaned or "\n" in cleaned:
        return "text"
    if _DATE_RE.match(cleaned):
        return "date"
    if _CURRENCY_RE.match(cleaned):
        return "currency"
    if _NUMBER_RE.match(cleaned):
        return "number"
    return "text"


def _cluster_positions(positions: np.ndarray, tol_px: int) -> list[int]:
    """Cluster 1D sorted pixel coordinates within `tol_px` into representative edge positions."""
    if len(positions) == 0:
        return []
    pts = np.sort(positions.astype(np.int32))
    clusters: list[list[int]] = [[int(pts[0])]]
    for p in pts[1:]:
        if int(p) - clusters[-1][-1] <= tol_px:
            clusters[-1].append(int(p))
        else:
            clusters.append([int(p)])
    return [int(round(sum(c) / len(c))) for c in clusters]


def _extract_grid_lines(binary_img: np.ndarray) -> tuple[np.ndarray, np.ndarray, int, int]:
    """Extract horizontal and vertical ruling line masks (255 = line) from binary_img (0=ink, 255=bg)."""
    h, w = binary_img.shape[:2]
    inv = np.where(binary_img < 128, np.uint8(255), np.uint8(0))

    kw = max(70, w // 25)
    kh = max(70, h // 42)

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, kh))

    h_lines = cv2.dilate(cv2.erode(inv, h_kernel, iterations=1), h_kernel, iterations=1)
    v_lines = cv2.dilate(cv2.erode(inv, v_kernel, iterations=1), v_kernel, iterations=1)
    return h_lines, v_lines, kw, kh


def _has_segment_ink(line_mask: np.ndarray, x1: int, y1: int, x2: int, y2: int, band: int = 4) -> bool:
    """Return True if a horizontal or vertical ruling segment has >= 45% ink coverage."""
    h, w = line_mask.shape[:2]
    sx1 = max(0, min(x1, x2) - band)
    sx2 = min(w, max(x1, x2) + band + 1)
    sy1 = max(0, min(y1, y2) - band)
    sy2 = min(h, max(y1, y2) + band + 1)
    if sx2 <= sx1 + 2 or sy2 <= sy1 + 2:
        return False

    patch = line_mask[sy1:sy2, sx1:sx2] > 0
    # Determine orientation from span
    if (x2 - x1) >= (y2 - y1):
        # Horizontal segment: collapse vertically
        cov = float(np.mean(patch.max(axis=0)))
    else:
        # Vertical segment: collapse horizontally
        cov = float(np.mean(patch.max(axis=1)))
    return cov >= 0.45


def _detect_tables(
    binary_img: np.ndarray,
    dpi: int,
) -> list[tuple[TableBlock, np.ndarray, np.ndarray]]:
    """Detect bordered tables and their merged cell grid via OpenCV morphological lines."""
    h_lines, v_lines, kw, kh = _extract_grid_lines(binary_img)
    grid = cv2.bitwise_or(h_lines, v_lines)
    # Connect tiny corner gaps so each table forms one connected component
    close_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    closed = cv2.dilate(grid, close_kernel, iterations=1)

    inter_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (9, 9))
    h_dil = cv2.dilate(h_lines, inter_kernel, iterations=1)
    v_dil = cv2.dilate(v_lines, inter_kernel, iterations=1)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tol_px = max(10, dpi // 25)
    seg_band = max(6, tol_px // 2)
    tables: list[tuple[TableBlock, np.ndarray, np.ndarray]] = []

    raw_regions: list[tuple[int, int, int, int]] = []
    for cnt in contours:
        x, y, w, h = cv2.boundingRect(cnt)
        if w < 60 or h < 40:
            continue
        raw_regions.append((x, y, x + w, y + h))

    # Sort top-to-bottom
    raw_regions.sort(key=lambda r: (r[1], r[0]))

    for idx, (rx1, ry1, rx2, ry2) in enumerate(raw_regions):
        roi_h = h_lines[ry1:ry2, rx1:rx2]
        roi_v = v_lines[ry1:ry2, rx1:rx2]
        roi_h_dil = h_dil[ry1:ry2, rx1:rx2]
        roi_v_dil = v_dil[ry1:ry2, rx1:rx2]

        # Intersection-filtered connected components keep partial dividers while rejecting underlines/strokes
        n_h, labels_h, stats_h, _ = cv2.connectedComponentsWithStats(roi_h)
        h_ys: list[int] = []
        for c_id in range(1, n_h):
            w_comp = int(stats_h[c_id, cv2.CC_STAT_WIDTH])
            h_comp = int(stats_h[c_id, cv2.CC_STAT_HEIGHT])
            if w_comp >= kw and h_comp <= 24:
                if np.any(roi_v_dil[labels_h == c_id] > 0):
                    h_ys.append(int(stats_h[c_id, cv2.CC_STAT_TOP]) + h_comp // 2 + ry1)

        n_v, labels_v, stats_v, _ = cv2.connectedComponentsWithStats(roi_v)
        v_xs: list[int] = []
        for c_id in range(1, n_v):
            w_comp = int(stats_v[c_id, cv2.CC_STAT_WIDTH])
            h_comp = int(stats_v[c_id, cv2.CC_STAT_HEIGHT])
            if h_comp >= kh and w_comp <= 24:
                if np.any(roi_h_dil[labels_v == c_id] > 0):
                    v_xs.append(int(stats_v[c_id, cv2.CC_STAT_LEFT]) + w_comp // 2 + rx1)

        row_edges = _cluster_positions(np.array(h_ys, dtype=np.int32), tol_px)
        col_edges = _cluster_positions(np.array(v_xs, dtype=np.int32), tol_px)

        if len(row_edges) < 2 or len(col_edges) < 2:
            continue

        n_rows = len(row_edges) - 1
        n_cols = len(col_edges) - 1

        # Build adjacency for merged cells by checking internal borders
        visited = np.zeros((n_rows, n_cols), dtype=bool)
        cells: list[TableCell] = []

        for r in range(n_rows):
            for c in range(n_cols):
                if visited[r, c]:
                    continue
                # Expand horizontally while right internal border is absent
                c_end = c
                while c_end + 1 < n_cols:
                    bx = col_edges[c_end + 1]
                    by1, by2 = row_edges[r], row_edges[r + 1]
                    if _has_segment_ink(v_lines, bx, by1 + 6, bx, by2 - 6, band=seg_band):
                        break
                    c_end += 1

                # Expand vertically while bottom internal border across [c..c_end] is absent
                r_end = r
                while r_end + 1 < n_rows:
                    by = row_edges[r_end + 1]
                    bx1, bx2 = col_edges[c], col_edges[c_end + 1]
                    if _has_segment_ink(h_lines, bx1 + 6, by, bx2 - 6, by, band=seg_band):
                        break
                    # Ensure all sub-cells in the next row are unvisited
                    if np.any(visited[r_end + 1, c : c_end + 1]):
                        break
                    r_end += 1

                visited[r : r_end + 1, c : c_end + 1] = True
                cell_bbox = BBox(
                    x1=float(col_edges[c]),
                    y1=float(row_edges[r]),
                    x2=float(col_edges[c_end + 1]),
                    y2=float(row_edges[r_end + 1]),
                )
                cells.append(
                    TableCell(
                        row=r,
                        col=c,
                        rowspan=(r_end - r + 1),
                        colspan=(c_end - c + 1),
                        bbox=cell_bbox,
                    )
                )

        col_widths_mm = [round(px_to_mm(col_edges[i + 1] - col_edges[i], dpi), 2) for i in range(n_cols)]
        row_heights_mm = [round(px_to_mm(row_edges[i + 1] - row_edges[i], dpi), 2) for i in range(n_rows)]
        tbl_bbox = BBox(
            x1=float(col_edges[0]),
            y1=float(row_edges[0]),
            x2=float(col_edges[-1]),
            y2=float(row_edges[-1]),
        )
        tbl = TableBlock(
            block_id=f"table_{idx + 1}",
            bbox=tbl_bbox,
            col_edges_px=col_edges,
            row_edges_px=row_edges,
            col_widths_mm=col_widths_mm,
            row_heights_mm=row_heights_mm,
            cells=cells,
        )
        tables.append((tbl, h_lines, v_lines))

    return tables


def _detect_stamps_and_graphics(color_img: np.ndarray, dpi: int) -> list[GraphicBlock]:
    """Detect colored stamps (red/blue seals) via HSV saturation & hue."""
    hsv = cv2.cvtColor(color_img, cv2.COLOR_BGR2HSV)
    # Red hues wrap around 0/180; Blue hues sit around 95..135
    red_mask1 = cv2.inRange(hsv, np.array([0, 70, 50]), np.array([12, 255, 255]))
    red_mask2 = cv2.inRange(hsv, np.array([165, 70, 50]), np.array([180, 255, 255]))
    blue_mask = cv2.inRange(hsv, np.array([95, 70, 50]), np.array([135, 255, 255]))
    mask = cv2.bitwise_or(cv2.bitwise_or(red_mask1, red_mask2), blue_mask)

    dil_k = max(5, dpi // 45)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (dil_k, dil_k))
    merged = cv2.dilate(mask, kernel, iterations=2)

    contours, _ = cv2.findContours(merged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_side = max(25, dpi // 10)
    max_side = max(350, int(dpi * 1.6))

    graphics: list[GraphicBlock] = []
    for idx, cnt in enumerate(contours):
        x, y, w, h = cv2.boundingRect(cnt)
        if w < min_side or h < min_side or w > max_side or h > max_side:
            continue
        # Ensure meaningful colored pixel density
        patch = mask[y : y + h, x : x + w]
        if float(np.mean(patch > 0)) < 0.08:
            continue
        graphics.append(
            GraphicBlock(
                block_id=f"stamp_{idx + 1}",
                bbox=BBox(float(x), float(y), float(x + w), float(y + h)),
                graphic_type="stamp",
            )
        )
    return graphics


def _sort_and_join_lines(lines: list[OCRLine]) -> tuple[str, float]:
    """Sort OCR lines in reading order and join with spaces/newlines."""
    if not lines:
        return "", 1.0
    # Group lines that share approximately the same y-baseline
    median_h = float(np.median([ln.bbox.height for ln in lines]))
    y_tol = max(6.0, median_h * 0.45)

    sorted_y = sorted(lines, key=lambda ln: ln.bbox.center_y)
    rows: list[list[OCRLine]] = [[sorted_y[0]]]
    for ln in sorted_y[1:]:
        if abs(ln.bbox.center_y - rows[-1][0].bbox.center_y) <= y_tol:
            rows[-1].append(ln)
        else:
            rows.append([ln])

    text_rows: list[str] = []
    for row in rows:
        row.sort(key=lambda ln: ln.bbox.x1)
        parts: list[str] = []
        for idx_ln, ln in enumerate(row):
            t = ln.text.strip()
            if not t:
                continue
            if parts:
                gap = ln.bbox.x1 - row[idx_ln - 1].bbox.x2
                if gap > median_h * 0.8:
                    n_spaces = min(10, max(2, int(round(gap / max(1.0, median_h * 0.5)))))
                    parts.append(" " * n_spaces)
                else:
                    parts.append(" ")
            parts.append(t)
        joined = "".join(parts)
        if joined:
            text_rows.append(joined)

    mean_conf = float(np.mean([ln.confidence for ln in lines]))
    return "\n".join(text_rows), round(mean_conf, 4)


def _group_outside_lines(
    lines: list[OCRLine],
    page_width_px: int,
    page_height_px: int,
) -> tuple[list[ParagraphBlock], dict[str, list[BBox]]]:
    """Group non-table OCR lines into ParagraphBlocks (preserving side-by-side items)."""
    if not lines:
        return [], {}

    median_h = float(np.median([ln.bbox.height for ln in lines]))
    y_tol = max(8.0, median_h * 0.6)

    sorted_lines = sorted(lines, key=lambda ln: (ln.bbox.y1, ln.bbox.x1))
    # Keep lines on the same y-band separate if they have a wide horizontal gap
    blocks_lines: list[list[OCRLine]] = []
    for ln in sorted_lines:
        placed = False
        for grp in reversed(blocks_lines):
            last = grp[-1]
            same_band = abs(ln.bbox.center_y - last.bbox.center_y) <= y_tol
            horiz_gap = ln.bbox.x1 - last.bbox.x2
            # If on same horizontal band and close horizontally, merge into same line
            if same_band and -10.0 <= horiz_gap <= median_h * 1.5:
                grp.append(ln)
                placed = True
                break
            # If directly below with small vertical gap and overlapping x range, merge into paragraph
            v_gap = ln.bbox.y1 - last.bbox.y2
            x_overlap = min(ln.bbox.x2, last.bbox.x2) - max(ln.bbox.x1, last.bbox.x1)
            if 0.0 <= v_gap <= median_h * 0.9 and x_overlap > 0:
                grp.append(ln)
                placed = True
                break
        if not placed:
            blocks_lines.append([ln])

    paragraphs: list[ParagraphBlock] = []
    para_boxes: dict[str, list[BBox]] = {}
    for idx, grp in enumerate(blocks_lines):
        text, conf = _sort_and_join_lines(grp)
        if not text:
            continue
        bx1 = min(ln.bbox.x1 for ln in grp)
        by1 = min(ln.bbox.y1 for ln in grp)
        bx2 = max(ln.bbox.x2 for ln in grp)
        by2 = max(ln.bbox.y2 for ln in grp)
        bbox = BBox(bx1, by1, bx2, by2)

        center_offset = abs(bbox.center_x - page_width_px * 0.5)
        is_centered = center_offset <= page_width_px * 0.12 and bbox.width < page_width_px * 0.75
        if is_centered:
            h_align = "center"
        elif bbox.x1 > page_width_px * 0.55:
            h_align = "right"
        else:
            h_align = "left"

        avg_h = float(np.mean([ln.bbox.height for ln in grp]))
        is_heading = (avg_h >= median_h * 1.25) or (is_centered and bbox.y1 < page_height_px * 0.25)

        pid = f"para_{idx + 1}"
        paragraphs.append(
            ParagraphBlock(
                block_id=pid,
                bbox=bbox,
                text=text,
                confidence=conf,
                is_heading=is_heading,
                h_align=h_align,  # type: ignore[arg-type]
            )
        )
        para_boxes[pid] = [ln.bbox for ln in grp]

    return paragraphs, para_boxes


def _has_uncovered_ink(
    binary_img: np.ndarray,
    cell_bbox: BBox,
    assigned_lines: list[OCRLine],
    inset: int,
) -> bool:
    """Return True if a small cell contains significant ink outside its assigned OCR boxes."""
    h, w = binary_img.shape[:2]
    cx1 = max(0, int(round(cell_bbox.x1)) + inset)
    cy1 = max(0, int(round(cell_bbox.y1)) + inset)
    cx2 = min(w, int(round(cell_bbox.x2)) - inset)
    cy2 = min(h, int(round(cell_bbox.y2)) - inset)
    if cx2 <= cx1 + 8 or cy2 <= cy1 + 8:
        return False
    mask = (binary_img[cy1:cy2, cx1:cx2] < 128).copy()
    for ln in assigned_lines:
        lx1 = max(0, int(round(ln.bbox.x1)) - cx1 - 4)
        ly1 = max(0, int(round(ln.bbox.y1)) - cy1 - 4)
        lx2 = min(cx2 - cx1, int(round(ln.bbox.x2)) - cx1 + 4)
        ly2 = min(cy2 - cy1, int(round(ln.bbox.y2)) - cy1 + 4)
        if lx2 > lx1 and ly2 > ly1:
            mask[ly1:ly2, lx1:lx2] = False
    return int(np.sum(mask)) >= 40


def analyze_page_layout(
    page_index: int,
    color_img: np.ndarray,
    binary_img: np.ndarray,
    ocr_lines: list[OCRLine],
    config: PipelineConfig,
    ocr_engine: RapidOCREngine | None = None,
    enhanced_gray: np.ndarray | None = None,
) -> LayoutResult:
    """Build PageIR from Stage 1 images and Stage 2A OCR lines."""
    h, w = color_img.shape[:2]
    dpi = config.dpi
    width_mm = round(px_to_mm(w, dpi), 2)
    height_mm = round(px_to_mm(h, dpi), 2)
    orientation = "landscape" if w > h else "portrait"

    table_tuples = _detect_tables(binary_img, dpi)
    tables = [t[0] for t in table_tuples]
    graphics = _detect_stamps_and_graphics(color_img, dpi)

    # Assign OCR lines to table cells or outside paragraphs
    cell_lines_map: dict[tuple[str, int, int], list[OCRLine]] = {}
    outside_lines: list[OCRLine] = []

    for ln in ocr_lines:
        assigned = False
        for tbl in tables:
            if tbl.bbox.contains_center(ln.bbox) or tbl.bbox.intersection_ratio(ln.bbox) >= 0.5:
                # Find matching cell
                best_cell: TableCell | None = None
                best_score = 0.0
                for cell in tbl.cells:
                    if cell.bbox.contains_center(ln.bbox):
                        best_cell = cell
                        break
                    ratio = cell.bbox.intersection_ratio(ln.bbox)
                    if ratio > best_score:
                        best_score = ratio
                        best_cell = cell
                if best_cell is not None:
                    key = (tbl.block_id, best_cell.row, best_cell.col)
                    cell_lines_map.setdefault(key, []).append(ln)
                    assigned = True
                    break
        if not assigned:
            outside_lines.append(ln)

    cell_line_boxes: dict[tuple[str, int, int], list[BBox]] = {}
    inset = max(5, dpi // 50)
    for tbl in tables:
        for cell in tbl.cells:
            key = (tbl.block_id, cell.row, cell.col)
            assigned_lines = cell_lines_map.get(key, [])
            if assigned_lines:
                text, conf = _sort_and_join_lines(assigned_lines)
                cell.text = text
                cell.confidence = conf
                cell.data_type = classify_data_type(text)  # type: ignore[assignment]
                cell_line_boxes[key] = [ln.bbox for ln in assigned_lines]

            # Cell-crop / direct cell-band OCR fallback for missed, low-confidence, or partially covered cells
            uncovered = (
                (cell.bbox.width <= 380 or len(assigned_lines) == 1)
                and _has_uncovered_ink(binary_img, cell.bbox, assigned_lines, inset)
            )
            if (
                ocr_engine is not None
                and enhanced_gray is not None
                and (not cell.text or cell.confidence < 0.85 or uncovered)
                and cell.bbox.width >= 24
                and cell.bbox.height >= 24
            ):
                cx1 = max(0, int(round(cell.bbox.x1)) + inset)
                cy1 = max(0, int(round(cell.bbox.y1)) + inset)
                cx2 = min(w, int(round(cell.bbox.x2)) - inset)
                cy2 = min(h, int(round(cell.bbox.y2)) - inset)
                if cx2 > cx1 + 10 and cy2 > cy1 + 10:
                    patch_bin = binary_img[cy1:cy2, cx1:cx2]
                    ink_pixels = int(np.sum(patch_bin < 128))
                    ink_ratio = ink_pixels / float(patch_bin.size)
                    if ink_pixels >= 20 and 0.004 <= ink_ratio <= 0.65:
                        band_lines = ocr_engine.recognize_cell_bands(
                            enhanced_gray,
                            binary_img,
                            cell.bbox,
                            inset=inset,
                        )
                        if band_lines:
                            band_text, band_conf = _sort_and_join_lines(band_lines)
                            if band_text and (
                                not cell.text
                                or uncovered
                                or band_conf >= cell.confidence + 0.05
                                or (len(cell.text) <= 2 and len(band_text) >= len(cell.text))
                            ):
                                cell.text = band_text
                                cell.confidence = band_conf
                                cell.data_type = classify_data_type(band_text)  # type: ignore[assignment]
                                cell_line_boxes[key] = [ln.bbox for ln in band_lines]
                                continue

                        crop_gray = enhanced_gray[cy1:cy2, cx1:cx2]
                        crop_lines = ocr_engine.recognize_crop(crop_gray)
                        if crop_lines:
                            crop_text, crop_conf = _sort_and_join_lines(crop_lines)
                            if crop_text and (not cell.text or crop_conf >= cell.confidence):
                                cell.text = crop_text
                                cell.confidence = crop_conf
                                cell.data_type = classify_data_type(crop_text)  # type: ignore[assignment]
                                cell_line_boxes[key] = [
                                    BBox(
                                        x1=ln.bbox.x1 + cx1,
                                        y1=ln.bbox.y1 + cy1,
                                        x2=ln.bbox.x2 + cx1,
                                        y2=ln.bbox.y2 + cy1,
                                    )
                                    for ln in crop_lines
                                ]

    paragraphs, para_boxes = _group_outside_lines(outside_lines, w, h)

    elements = [*paragraphs, *tables, *graphics]
    elements.sort(key=lambda e: (e.bbox.y1, e.bbox.x1))

    page_ir = PageIR(
        page_index=page_index,
        width_px=w,
        height_px=h,
        dpi=dpi,
        width_mm=width_mm,
        height_mm=height_mm,
        orientation=orientation,  # type: ignore[arg-type]
        margins_mm={"top": 12.0, "bottom": 12.0, "left": 12.0, "right": 12.0},
        elements=elements,
    )
    return LayoutResult(
        page_ir=page_ir,
        cell_line_boxes=cell_line_boxes,
        paragraph_line_boxes=para_boxes,
    )
