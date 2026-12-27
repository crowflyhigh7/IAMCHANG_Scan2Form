"""Stage 4B: Edit-friendly Word (.docx) document generator."""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Mm, Pt, RGBColor

from scan2form.config import PipelineConfig
from scan2form.schema import (
    BorderSide,
    CellBorders,
    DocumentIR,
    GraphicBlock,
    PageIR,
    ParagraphBlock,
    TableBlock,
)

_ALIGN_MAP = {
    "left": WD_ALIGN_PARAGRAPH.LEFT,
    "center": WD_ALIGN_PARAGRAPH.CENTER,
    "right": WD_ALIGN_PARAGRAPH.RIGHT,
}

_VALIGN_MAP = {
    "top": WD_ALIGN_VERTICAL.TOP,
    "center": WD_ALIGN_VERTICAL.CENTER,
    "bottom": WD_ALIGN_VERTICAL.BOTTOM,
}


def _hex_to_rgb(hex_str: str) -> RGBColor:
    clean = (hex_str or "000000").strip().lstrip("#")
    if len(clean) != 6:
        return RGBColor(0, 0, 0)
    return RGBColor(int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))


def _set_run_font_korean(run, font_name: str, size_pt: float, bold: bool, color_hex: str) -> None:
    """Configure font name (including East Asian w:eastAsia XML), size, bold, and color."""
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.font.color.rgb = _hex_to_rgb(color_hex)

    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:eastAsia"), font_name)
    r_fonts.set(qn("w:ascii"), font_name)
    r_fonts.set(qn("w:hAnsi"), font_name)


def _set_cell_shading(cell, bg_hex: str) -> None:
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{bg_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shd)


def _border_xml_attr(side: BorderSide) -> tuple[str, str, str]:
    if not side.present or side.style == "none":
        return "nil", "0", "auto"
    val_map = {
        "thin": "single",
        "medium": "single",
        "thick": "single",
        "dashed": "dashed",
        "double": "double",
    }
    sz_map = {
        "thin": "4",     # 0.5pt
        "medium": "12",  # 1.5pt
        "thick": "18",   # 2.25pt
        "dashed": "6",
        "double": "6",
    }
    return val_map.get(side.style, "single"), sz_map.get(side.style, "4"), side.color_hex or "000000"


def _set_cell_borders(cell, borders: CellBorders) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcBorders"))
    if existing is not None:
        tc_pr.remove(existing)

    tc_borders = OxmlElement("w:tcBorders")
    for side_name, side_obj in (
        ("top", borders.top),
        ("bottom", borders.bottom),
        ("left", borders.left),
        ("right", borders.right),
    ):
        val, sz, color = _border_xml_attr(side_obj)
        el = OxmlElement(f"w:{side_name}")
        el.set(qn("w:val"), val)
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        tc_borders.append(el)
    tc_pr.append(tc_borders)


def _set_table_borderless(table) -> None:
    """Make a layout table completely borderless (used for side-by-side paragraphs)."""
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        '<w:top w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:left w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:right w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideH w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        '<w:insideV w:val="none" w:sz="0" w:space="0" w:color="auto"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _group_elements_into_bands(page: PageIR) -> list[list]:
    """Group non-table paragraphs on the same horizontal band so side-by-side items stay side-by-side."""
    ordered = sorted(page.elements, key=lambda e: (e.bbox.y1, e.bbox.x1))
    bands: list[list] = []
    for elem in ordered:
        if isinstance(elem, TableBlock):
            bands.append([elem])
        elif isinstance(elem, ParagraphBlock):
            if (
                bands
                and len(bands[-1]) >= 1
                and all(isinstance(x, ParagraphBlock) for x in bands[-1])
                and abs(bands[-1][0].bbox.center_y - elem.bbox.center_y) <= 18.0
                and elem.bbox.x1 > bands[-1][-1].bbox.x2
            ):
                bands[-1].append(elem)
            else:
                bands.append([elem])
        elif isinstance(elem, GraphicBlock):
            bands.append([elem])
    return bands


def _render_page_to_doc(doc: Document, page: PageIR, config: PipelineConfig, is_first_page: bool) -> None:
    if is_first_page:
        section = doc.sections[0]
    else:
        doc.add_page_break()
        section = doc.sections[-1]

    section.page_width = Mm(page.width_mm)
    section.page_height = Mm(page.height_mm)
    section.orientation = (
        WD_ORIENT.LANDSCAPE if page.orientation == "landscape" else WD_ORIENT.PORTRAIT
    )
    section.left_margin = Mm(page.margins_mm.get("left", 12.0))
    section.right_margin = Mm(page.margins_mm.get("right", 12.0))
    section.top_margin = Mm(page.margins_mm.get("top", 12.0))
    section.bottom_margin = Mm(page.margins_mm.get("bottom", 12.0))

    usable_width_mm = max(
        60.0,
        page.width_mm - page.margins_mm.get("left", 12.0) - page.margins_mm.get("right", 12.0),
    )

    bands = _group_elements_into_bands(page)
    for band in bands:
        if len(band) == 1 and isinstance(band[0], ParagraphBlock):
            p_block = band[0]
            p = doc.add_paragraph()
            p.alignment = _ALIGN_MAP.get(p_block.h_align, WD_ALIGN_PARAGRAPH.LEFT)
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(4)
            run = p.add_run(p_block.text)
            _set_run_font_korean(
                run,
                p_block.font_name,
                p_block.font_size_pt,
                p_block.bold,
                p_block.text_color_hex,
            )

        elif len(band) > 1 and all(isinstance(x, ParagraphBlock) for x in band):
            # Side-by-side blocks -> borderless transparent table (no floating text boxes)
            layout_tbl = doc.add_table(rows=1, cols=len(band))
            layout_tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            _set_table_borderless(layout_tbl)
            col_w_mm = usable_width_mm / len(band)
            for idx, p_block in enumerate(band):
                cell = layout_tbl.cell(0, idx)
                cell.width = Mm(col_w_mm)
                p = cell.paragraphs[0]
                p.alignment = _ALIGN_MAP.get(p_block.h_align, WD_ALIGN_PARAGRAPH.LEFT)
                run = p.add_run(p_block.text)
                _set_run_font_korean(
                    run,
                    p_block.font_name,
                    p_block.font_size_pt,
                    p_block.bold,
                    p_block.text_color_hex,
                )

        elif len(band) == 1 and isinstance(band[0], TableBlock):
            t_block = band[0]
            n_rows = max(1, len(t_block.row_edges_px) - 1)
            n_cols = max(1, len(t_block.col_edges_px) - 1)
            tbl = doc.add_table(rows=n_rows, cols=n_cols)
            tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
            tbl.autofit = False

            # Scale column widths proportionally if table exceeds usable page width
            total_w_mm = sum(t_block.col_widths_mm) or usable_width_mm
            scale = min(1.0, usable_width_mm / total_w_mm)

            for r_idx in range(n_rows):
                if r_idx < len(t_block.row_heights_mm):
                    tbl.rows[r_idx].height = Mm(max(5.0, t_block.row_heights_mm[r_idx]))
                for c_idx in range(n_cols):
                    if c_idx < len(t_block.col_widths_mm):
                        tbl.cell(r_idx, c_idx).width = Mm(max(5.0, t_block.col_widths_mm[c_idx] * scale))

            for tcell in t_block.cells:
                r1, c1 = tcell.row, tcell.col
                r2 = min(n_rows - 1, r1 + tcell.rowspan - 1)
                c2 = min(n_cols - 1, c1 + tcell.colspan - 1)

                target = tbl.cell(r1, c1)
                if r2 > r1 or c2 > c1:
                    target.merge(tbl.cell(r2, c2))

                target.vertical_alignment = _VALIGN_MAP.get(tcell.style.v_align, WD_ALIGN_VERTICAL.CENTER)
                if tcell.style.bg_color_hex:
                    _set_cell_shading(target, tcell.style.bg_color_hex)
                _set_cell_borders(target, tcell.style.borders)

                p = target.paragraphs[0]
                p.alignment = _ALIGN_MAP.get(tcell.style.h_align, WD_ALIGN_PARAGRAPH.LEFT)
                p.paragraph_format.space_before = Pt(1)
                p.paragraph_format.space_after = Pt(1)
                run = p.add_run(tcell.text)
                _set_run_font_korean(
                    run,
                    tcell.style.font_name,
                    tcell.style.font_size_pt,
                    tcell.style.bold,
                    tcell.style.text_color_hex,
                )

        elif len(band) == 1 and isinstance(band[0], GraphicBlock):
            g_block = band[0]
            if g_block.image_path and Path(g_block.image_path).exists():
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
                run = p.add_run()
                width_mm = max(10.0, min(60.0, g_block.bbox.width_mm(page.dpi)))
                run.add_picture(g_block.image_path, width=Mm(width_mm))


def generate_docx(doc_ir: DocumentIR, output_path: Path, config: PipelineConfig) -> Path:
    """Generate an edit-friendly Word (.docx) file from a DocumentIR."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()

    # Configure default Normal style for Korean text
    normal_style = doc.styles["Normal"]
    normal_style.font.name = config.default_font_name
    normal_style.font.size = Pt(10)
    r_pr = normal_style.element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:eastAsia"), config.default_font_name)

    for idx, page in enumerate(doc_ir.pages):
        _render_page_to_doc(doc, page, config, is_first_page=(idx == 0))

    doc.save(str(output_path))
    return output_path
