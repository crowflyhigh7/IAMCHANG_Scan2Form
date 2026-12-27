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
from scan2form.stage2_ocr import OCRLine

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


def _extract_grid_lines(binary_img: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Extract horizontal and vertical ruling line masks (255 = line) from binary_img (0=ink, 255=bg)."""
    h, w = binary_img.shape[:2]
    inv = np.where(binary_img < 128, np.uint8(255), np.uint8(0))

    kw = max(25, w // 35)
    kh = max(25, h // 35)

    h_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))
    v_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, kh))

    h_lines = cv2.dilate(cv2.erode(inv, h_kernel, iterations=1), h_kernel, iterations=1)
    v_lines = cv2.dilate(cv2.erode(inv, v_kernel, iterations=1), v_kernel, iterations=1)
    return h_lines, v_lines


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
    h_lines, v_lines = _extract_grid_lines(binary_img)
    grid = cv2.bitwise_or(h_lines, v_lines)
    # Connect tiny corner gaps so each table forms one connected component
    close_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (7, 7))
    closed = cv2.dilate(grid, close_kernel, iterations=1)

    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    tol_px = max(4, dpi // 50)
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

        # Find row positions where horizontal ink spans at least 25% of table width
        h_proj = np.sum(roi_h > 0, axis=1)
        h_ys = np.where(h_proj >= max(20, (rx2 - rx1) * 0.25))[0] + ry1

        # Find column positions where vertical ink spans at least 25% of table height
        v_proj = np.sum(roi_v > 0, axis=0)
        v_xs = np.where(v_proj >= max(20, (ry2 - ry1) * 0.25))[0] + rx1

        row_edges = _cluster_positions(h_ys, tol_px)
        col_edges = _cluster_positions(v_xs, tol_px)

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
                    if _has_segment_ink(v_lines, bx, by1 + 4, bx, by2 - 4, band=tol_px):
                        break
                    c_end += 1

                # Expand vertically while bottom internal border across [c..c_end] is absent
                r_end = r
                while r_end + 1 < n_rows:
                    by = row_edges[r_end + 1]
                    bx1, bx2 = col_edges[c], col_edges[c_end + 1]
                    if _has_segment_ink(h_lines, bx1 + 4, by, bx2 - 4, by, band=tol_px):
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
        text_rows.append(" ".join(ln.text.strip() for ln in row if ln.text.strip()))

    mean_conf = float(np.mean([ln.confidence for ln in lines]))
    return "\n".join(t for t in text_rows if t), round(mean_conf, 4)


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


def analyze_page_layout(
    page_index: int,
    color_img: np.ndarray,
    binary_img: np.ndarray,
    ocr_lines: list[OCRLine],
    config: PipelineConfig,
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
