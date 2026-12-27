"""Stage 4A: Edit-friendly Excel (.xlsx) workbook generator with column snapping."""

from __future__ import annotations

import re
from pathlib import Path

from openpyxl import Workbook
from openpyxl.drawing.image import Image as XLImage
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from scan2form.config import PipelineConfig
from scan2form.schema import (
    BorderSide,
    DocumentIR,
    GraphicBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
    TableCell,
    mm_to_px,
    px_to_mm,
)

_CURRENCY_RE = re.compile(r"^[₩$€¥]?\s*([+-]?\d{1,3}(?:,\d{3})+|[+-]?\d+)(?:\.(\d+))?\s*원?$")
_NUMBER_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?$")


def snap_column_edges(
    tables: list[TableBlock],
    page_width_px: int,
    dpi: int,
    tolerance_mm: float = 2.5,
) -> list[int]:
    """Merge vertical column boundaries within `tolerance_mm` across all tables on a page."""
    raw_edges: list[int] = []
    for tbl in tables:
        raw_edges.extend(tbl.col_edges_px)

    if not raw_edges:
        # Default fallback grid if a page has no tables
        return [0, page_width_px]

    tol_px = max(4.0, mm_to_px(tolerance_mm, dpi))
    sorted_edges = sorted(raw_edges)

    clusters: list[list[int]] = [[sorted_edges[0]]]
    for edge in sorted_edges[1:]:
        if edge - clusters[-1][-1] <= tol_px:
            clusters[-1].append(edge)
        else:
            clusters.append([edge])

    return [int(round(sum(c) / len(c))) for c in clusters]


def _nearest_edge_index(edge_px: int, snapped_edges: list[int]) -> int:
    """Return index of the snapped edge closest to `edge_px`."""
    return min(range(len(snapped_edges)), key=lambda idx: abs(snapped_edges[idx] - edge_px))


def _mm_to_excel_col_width(width_mm: float) -> float:
    """Convert physical width in mm to approximate openpyxl character width."""
    # ~2.05 mm per character unit in standard 11pt Calibri/Malgun Gothic
    return max(4.0, min(80.0, round(width_mm / 2.05, 2)))


def _mm_to_pt(mm: float) -> float:
    return (mm / 25.4) * 72.0


def _to_openpyxl_side(side: BorderSide) -> Side | None:
    if not side.present or side.style == "none":
        return None
    style_map = {
        "thin": "thin",
        "medium": "medium",
        "thick": "thick",
        "dashed": "dashed",
        "double": "double",
    }
    xl_style = style_map.get(side.style, "thin")
    return Side(style=xl_style, color=side.color_hex or "000000")


def _parse_excel_value(text: str, data_type: str) -> tuple[str | int | float, str | None]:
    """Convert numeric/currency text into native Excel number + format string."""
    cleaned = text.strip()
    if not cleaned:
        return "", None

    if data_type in ("currency", "number") and "\n" not in cleaned:
        m = _CURRENCY_RE.match(cleaned)
        if m:
            int_part = m.group(1).replace(",", "")
            dec_part = m.group(2)
            if dec_part:
                return float(f"{int_part}.{dec_part}"), "#,##0.00"
            return int(int_part), "#,##0"
        if _NUMBER_RE.match(cleaned):
            if "." in cleaned:
                return float(cleaned), "#,##0.00"
            return int(cleaned), "#,##0"

    return cleaned, None


def _apply_merged_cell_borders(ws, r1: int, c1: int, r2: int, c2: int, borders) -> None:
    """Apply outer borders across all perimeter cells of a merged range in openpyxl."""
    top_side = _to_openpyxl_side(borders.top)
    bottom_side = _to_openpyxl_side(borders.bottom)
    left_side = _to_openpyxl_side(borders.left)
    right_side = _to_openpyxl_side(borders.right)

    for r in range(r1, r2 + 1):
        for c in range(c1, c2 + 1):
            cell = ws.cell(row=r, column=c)
            existing = cell.border
            cell.border = Border(
                top=top_side if r == r1 and top_side is not None else existing.top,
                bottom=bottom_side if r == r2 and bottom_side is not None else existing.bottom,
                left=left_side if c == c1 and left_side is not None else existing.left,
                right=right_side if c == c2 and right_side is not None else existing.right,
            )


def _render_page_to_sheet(ws, page: PageIR, config: PipelineConfig) -> None:
    """Render a single PageIR onto an openpyxl worksheet."""
    # Page setup
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.orientation = (
        ws.ORIENTATION_LANDSCAPE if page.orientation == "landscape" else ws.ORIENTATION_PORTRAIT
    )
    ws.page_margins.left = page.margins_mm.get("left", 12.0) / 25.4
    ws.page_margins.right = page.margins_mm.get("right", 12.0) / 25.4
    ws.page_margins.top = page.margins_mm.get("top", 12.0) / 25.4
    ws.page_margins.bottom = page.margins_mm.get("bottom", 12.0) / 25.4

    tables = [e for e in page.elements if isinstance(e, TableBlock)]
    snapped_edges = snap_column_edges(
        tables,
        page.width_px,
        page.dpi,
        tolerance_mm=config.column_snap_tolerance_mm,
    )
    num_cols = max(1, len(snapped_edges) - 1)

    # Set column widths from snapped edges
    for col_idx in range(num_cols):
        width_px = snapped_edges[col_idx + 1] - snapped_edges[col_idx]
        width_mm = px_to_mm(width_px, page.dpi)
        ws.column_dimensions[get_column_letter(col_idx + 1)].width = _mm_to_excel_col_width(width_mm)

    # Sort elements top-to-bottom
    ordered = sorted(page.elements, key=lambda e: (e.bbox.y1, e.bbox.x1))
    current_row = 1
    row_anchor_map: list[tuple[float, int]] = []  # (y_px, excel_row) for graphic anchoring

    for elem in ordered:
        if isinstance(elem, ParagraphBlock):
            # Span across all snapped columns so headings/paragraphs stay clean
            if num_cols > 1:
                ws.merge_cells(start_row=current_row, start_column=1, end_row=current_row, end_column=num_cols)
            cell = ws.cell(row=current_row, column=1, value=elem.text)
            cell.font = Font(
                name=elem.font_name,
                size=elem.font_size_pt,
                bold=elem.bold,
                color=elem.text_color_hex or "000000",
            )
            cell.alignment = Alignment(
                horizontal=elem.h_align,
                vertical="center",
                wrap_text=True,
            )
            line_count = max(1, elem.text.count("\n") + 1)
            ws.row_dimensions[current_row].height = max(20.0, (elem.font_size_pt + 8.0) * line_count)
            row_anchor_map.append((elem.bbox.y1, current_row))
            current_row += 1

        elif isinstance(elem, TableBlock):
            # Leave a thin spacer row if previous element wasn't row 1
            if current_row > 1:
                ws.row_dimensions[current_row].height = 8.0
                current_row += 1

            table_start_row = current_row
            num_table_rows = max(1, len(elem.row_edges_px) - 1)
            for r_idx in range(num_table_rows):
                h_mm = elem.row_heights_mm[r_idx] if r_idx < len(elem.row_heights_mm) else 8.0
                ws.row_dimensions[table_start_row + r_idx].height = max(16.0, round(_mm_to_pt(h_mm), 1))
                y_px = elem.row_edges_px[r_idx] if r_idx < len(elem.row_edges_px) else elem.bbox.y1
                row_anchor_map.append((float(y_px), table_start_row + r_idx))

            for tcell in elem.cells:
                r1 = table_start_row + tcell.row
                r2 = table_start_row + tcell.row + tcell.rowspan - 1

                c_start_px = elem.col_edges_px[tcell.col]
                c_end_px = elem.col_edges_px[tcell.col + tcell.colspan]
                c1_idx = _nearest_edge_index(c_start_px, snapped_edges)
                c2_idx = _nearest_edge_index(c_end_px, snapped_edges)
                if c2_idx <= c1_idx:
                    c2_idx = min(len(snapped_edges) - 1, c1_idx + 1)

                c1 = c1_idx + 1
                c2 = c2_idx  # inclusive 1-based column index

                if r2 > r1 or c2 > c1:
                    ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)

                xl_cell = ws.cell(row=r1, column=c1)
                val, num_fmt = _parse_excel_value(tcell.text, tcell.data_type)
                xl_cell.value = val
                if num_fmt is not None:
                    xl_cell.number_format = num_fmt

                style = tcell.style
                xl_cell.font = Font(
                    name=style.font_name,
                    size=style.font_size_pt,
                    bold=style.bold,
                    color=style.text_color_hex or "000000",
                )
                xl_cell.alignment = Alignment(
                    horizontal=style.h_align,
                    vertical=style.v_align,
                    wrap_text=True,
                )
                if style.bg_color_hex:
                    fill = PatternFill(
                        fill_type="solid",
                        start_color=style.bg_color_hex,
                        end_color=style.bg_color_hex,
                    )
                    for rr in range(r1, r2 + 1):
                        for cc in range(c1, c2 + 1):
                            ws.cell(row=rr, column=cc).fill = fill

                _apply_merged_cell_borders(ws, r1, c1, r2, c2, style.borders)

            current_row = table_start_row + num_table_rows

    # Embed extracted transparent graphics (stamps/logos)
    for elem in ordered:
        if isinstance(elem, GraphicBlock) and elem.image_path:
            img_path = Path(elem.image_path)
            if not img_path.exists():
                continue
            xl_img = XLImage(str(img_path))
            # Scale pixel dimensions from 300 DPI down to ~96 DPI display units
            scale = 96.0 / float(page.dpi)
            xl_img.width = max(24, int(round(elem.bbox.width * scale)))
            xl_img.height = max(24, int(round(elem.bbox.height * scale)))

            anchor_col_idx = _nearest_edge_index(int(elem.bbox.x1), snapped_edges)
            anchor_col_idx = min(num_cols - 1, max(0, anchor_col_idx))
            anchor_row = 1
            if row_anchor_map:
                anchor_row = min(row_anchor_map, key=lambda pair: abs(pair[0] - elem.bbox.y1))[1]
            ws.add_image(xl_img, f"{get_column_letter(anchor_col_idx + 1)}{anchor_row}")


def generate_xlsx(doc_ir: DocumentIR, output_path: Path, config: PipelineConfig) -> Path:
    """Generate an edit-friendly Excel (.xlsx) file from a DocumentIR."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    # Remove default empty sheet once we add page sheets
    default_ws = wb.active

    for idx, page in enumerate(doc_ir.pages):
        ws = wb.create_sheet(title=f"Page_{idx + 1}")
        _render_page_to_sheet(ws, page, config)

    if len(wb.worksheets) > 1 and default_ws is not None:
        wb.remove(default_ws)

    wb.save(str(output_path))
    return output_path
