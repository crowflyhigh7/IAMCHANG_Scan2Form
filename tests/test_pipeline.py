"""Unit and end-to-end tests for the CPU-only Scan2Form pipeline."""

from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest
from docx import Document

from scan2form.cli import main as cli_main
from scan2form.config import PipelineConfig
from scan2form.pipeline import run_pipeline
from scan2form.schema import BBox, TableBlock
from scan2form.stage1_preprocess import load_pages, preprocess_page
from scan2form.stage2_layout import analyze_page_layout
from scan2form.stage2_ocr import RapidOCREngine
from scan2form.stage3_style import extract_styles
from scan2form.stage4_excel import snap_column_edges
from tests.generate_sample_form import generate_sample_invoice


@pytest.fixture(scope="module")
def sample_files(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    base = tmp_path_factory.mktemp("samples")
    png_path = base / "sample_invoice.png"
    pdf_path = base / "sample_invoice.pdf"
    generate_sample_invoice(png_path, pdf_path, skew_deg=1.5, add_noise=True)
    return png_path, pdf_path


def test_stage1_deskew_and_pdf_load(sample_files: tuple[Path, Path]) -> None:
    png_path, pdf_path = sample_files
    cfg = PipelineConfig(dpi=300, deskew=True, denoise=True)

    pdf_pages = load_pages(pdf_path, dpi=300)
    assert len(pdf_pages) == 1
    assert pdf_pages[0].shape[0] > 3000  # ~3508px at 300 DPI

    img_pages = load_pages(png_path, dpi=300)
    prep = preprocess_page(img_pages[0], cfg)
    # PIL rotated +1.5 deg CCW -> deskew angle should detect ~ +1.5 or -1.5 correction
    assert abs(prep.skew_angle_deg) > 0.5
    assert prep.color_img.shape == img_pages[0].shape
    assert prep.binary_img.ndim == 2


def test_stage2_table_and_korean_ocr(sample_files: tuple[Path, Path]) -> None:
    png_path, _ = sample_files
    cfg = PipelineConfig(dpi=300)
    img = load_pages(png_path, dpi=300)[0]
    prep = preprocess_page(img, cfg)

    ocr = RapidOCREngine(lang="korean")
    lines = ocr.recognize(prep.enhanced_gray)
    all_text = " ".join(ln.text for ln in lines)
    assert "거래명세서" in all_text or "명세서" in all_text
    assert "1,400,000" in all_text

    layout = analyze_page_layout(0, prep.color_img, prep.binary_img, lines, cfg)
    tables = [e for e in layout.page_ir.elements if isinstance(e, TableBlock)]
    assert len(tables) >= 2

    # Verify merged cells were detected (colspan > 1) in both tables
    assert any(c.colspan >= 3 for c in tables[0].cells)
    assert any(c.colspan >= 4 for c in tables[1].cells)


def test_stage3_style_and_stamp_extraction(
    sample_files: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    png_path, _ = sample_files
    cfg = PipelineConfig(dpi=300)
    img = load_pages(png_path, dpi=300)[0]
    prep = preprocess_page(img, cfg)
    ocr = RapidOCREngine(lang="korean")
    lines = ocr.recognize(prep.enhanced_gray)
    layout = analyze_page_layout(0, prep.color_img, prep.binary_img, lines, cfg)

    assets_dir = tmp_path / "assets"
    page_ir = extract_styles(
        layout.page_ir,
        prep.color_img,
        prep.binary_img,
        layout.cell_line_boxes,
        layout.paragraph_line_boxes,
        assets_dir,
        cfg,
    )

    tables = [e for e in page_ir.elements if isinstance(e, TableBlock)]
    # Header cells should have detected shading (non-None bg_color_hex) and borders
    shaded_cells = [c for t in tables for c in t.cells if c.style.bg_color_hex is not None]
    assert len(shaded_cells) >= 3
    bordered_cells = [
        c for t in tables for c in t.cells
        if c.style.borders.top.present and c.style.borders.bottom.present
    ]
    assert len(bordered_cells) >= 6

    # Red stamp should be extracted as transparent PNG
    stamp_files = list(assets_dir.glob("*.png"))
    assert len(stamp_files) >= 1


def test_stage4_excel_column_snapping_and_generation(
    sample_files: tuple[Path, Path],
    tmp_path: Path,
) -> None:
    t1 = TableBlock(
        block_id="t1",
        bbox=BBox(200, 400, 2280, 760),
        col_edges_px=[200, 560, 1240, 1600, 2280],
        row_edges_px=[400, 520, 640, 760],
        col_widths_mm=[30.0, 57.0, 30.0, 57.0],
        row_heights_mm=[10.0, 10.0, 10.0],
    )
    # Second table has col edge 204 (within 2.5mm ~ 29px of 200)
    t2 = TableBlock(
        block_id="t2",
        bbox=BBox(204, 900, 2280, 1460),
        col_edges_px=[204, 860, 1245, 1500, 1880, 2280],
        row_edges_px=[900, 1010, 1120],
        col_widths_mm=[55.0, 32.0, 21.0, 32.0, 33.0],
        row_heights_mm=[9.0, 9.0],
    )
    snapped = snap_column_edges([t1, t2], page_width_px=2480, dpi=300, tolerance_mm=2.5)
    # 200 & 204 snap together; 1240 & 1245 snap together; 2280 & 2280 snap together -> 5 + 6 - 3 = 8 edges
    assert len(snapped) == 8

    png_path, _ = sample_files
    out_dir = tmp_path / "out_xlsx"
    res = run_pipeline(png_path, out_dir, fmt="xlsx", config=PipelineConfig(dpi=300))
    assert res.xlsx_path is not None and res.xlsx_path.exists()

    wb = openpyxl.load_workbook(str(res.xlsx_path))
    ws = wb["Page_1"]
    assert len(ws.merged_cells.ranges) >= 2
    # Verify numeric value was stored as int/float for Excel formulas
    numeric_vals = [
        cell.value
        for row in ws.iter_rows()
        for cell in row
        if isinstance(cell.value, (int, float))
    ]
    assert 1400000 in numeric_vals


def test_stage4_word_generation(sample_files: tuple[Path, Path], tmp_path: Path) -> None:
    png_path, _ = sample_files
    out_dir = tmp_path / "out_docx"
    res = run_pipeline(png_path, out_dir, fmt="docx", config=PipelineConfig(dpi=300))
    assert res.docx_path is not None and res.docx_path.exists()

    doc = Document(str(res.docx_path))
    assert len(doc.tables) >= 2
    assert len(doc.paragraphs) >= 1
    # Check East Asia font XML on Normal style
    r_fonts = doc.styles["Normal"].element.xpath(".//w:rFonts")
    assert len(r_fonts) >= 1


def test_end_to_end_cli(sample_files: tuple[Path, Path], tmp_path: Path) -> None:
    _, pdf_path = sample_files
    out_dir = tmp_path / "cli_out"
    rc = cli_main([str(pdf_path), "--out", str(out_dir), "--format", "both", "--save-ir"])
    assert rc == 0
    assert (out_dir / "sample_invoice.xlsx").exists()
    assert (out_dir / "sample_invoice.docx").exists()
    assert (out_dir / "sample_invoice.ir.json").exists()
