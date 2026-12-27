"""Generate a realistic 300 DPI synthetic Korean scanned form (거래명세서) for testing."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pymupdf
from PIL import Image, ImageDraw, ImageFont


def _load_korean_font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in (
        "C:/Windows/Fonts/malgun.ttf",
        "C:/Windows/Fonts/malgunbd.ttf",
        "C:/Windows/Fonts/gulim.ttc",
        "C:/Windows/Fonts/batang.ttc",
    ):
        if Path(candidate).exists():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def generate_sample_invoice(
    png_path: Path,
    pdf_path: Path | None = None,
    skew_deg: float = 1.5,
    add_noise: bool = True,
) -> tuple[Path, Path | None]:
    """Create a 300 DPI A4-like synthetic Korean 거래명세서 with merged cells, shading, and stamp."""
    # A4 at 300 DPI ~ 2480 x 3508; use 1654 x 2339 (200 DPI A4 scale) or 2480 x 3508 (300 DPI)
    w, h = 2480, 3508
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    font_title = _load_korean_font(78)
    font_bold = _load_korean_font(38)
    font_reg = _load_korean_font(36)

    # Centered title
    title = "거래명세서"
    tb = draw.textbbox((0, 0), title, font=font_title)
    draw.text(((w - (tb[2] - tb[0])) // 2, 180), title, fill=(15, 15, 15), font=font_title)

    # Metadata line above tables
    draw.text((200, 340), "발행일자: 2026-12-27", fill=(20, 20, 20), font=font_reg)
    draw.text((1780, 340), "문서번호: SF-2026-001", fill=(20, 20, 20), font=font_reg)

    # Table 1: Supplier / Buyer info with merged cells and shaded headers
    t1_x = [200, 560, 1240, 1600, 2280]
    t1_y = [430, 540, 650, 760]

    # Shaded header cells (col 0 and col 2)
    for r in range(3):
        draw.rectangle([t1_x[0], t1_y[r], t1_x[1], t1_y[r + 1]], fill=(228, 232, 238))
        if r < 2:
            draw.rectangle([t1_x[2], t1_y[r], t1_x[3], t1_y[r + 1]], fill=(228, 232, 238))

    # Outer & inner borders for Table 1 (row 2 col 1..3 is merged horizontally!)
    for y in t1_y:
        draw.line([(t1_x[0], y), (t1_x[-1], y)], fill=(0, 0, 0), width=4)
    # Leftmost & rightmost vertical lines
    draw.line([(t1_x[0], t1_y[0]), (t1_x[0], t1_y[-1])], fill=(0, 0, 0), width=4)
    draw.line([(t1_x[-1], t1_y[0]), (t1_x[-1], t1_y[-1])], fill=(0, 0, 0), width=4)
    # Col 1 vertical line spans all 3 rows
    draw.line([(t1_x[1], t1_y[0]), (t1_x[1], t1_y[-1])], fill=(0, 0, 0), width=4)
    # Col 2 & Col 3 vertical lines span only rows 0..1 (so row 2 cols 1..3 merge into colspan=3)
    draw.line([(t1_x[2], t1_y[0]), (t1_x[2], t1_y[2])], fill=(0, 0, 0), width=4)
    draw.line([(t1_x[3], t1_y[0]), (t1_x[3], t1_y[2])], fill=(0, 0, 0), width=4)

    t1_texts = [
        (0, 0, "공급자", "center"),
        (0, 1, "주식회사 스캔투폼", "left"),
        (0, 2, "공급받는자", "center"),
        (0, 3, "한빛상사 주식회사", "left"),
        (1, 0, "사업자번호", "center"),
        (1, 1, "123-45-67890", "left"),
        (1, 2, "담당자", "center"),
        (1, 3, "홍길동 대리", "left"),
        (2, 0, "비고", "center"),
        (2, 1, "서울특별시 강남구 테헤란로 123 (병합 셀 테스트)", "left"),
    ]
    for r, c, txt, align in t1_texts:
        x_start = t1_x[c]
        x_end = t1_x[4] if (r == 2 and c == 1) else t1_x[c + 1]
        y_start, y_end = t1_y[r], t1_y[r + 1]
        tb = draw.textbbox((0, 0), txt, font=font_reg)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        tx = x_start + (x_end - x_start - tw) // 2 if align == "center" else x_start + 24
        ty = y_start + (y_end - y_start - th) // 2 - 4
        draw.text((tx, ty), txt, fill=(10, 10, 10), font=font_reg)

    # Red circular company stamp (직인) near supplier name
    stamp_cx, stamp_cy, stamp_r = 1120, 485, 48
    draw.ellipse(
        [stamp_cx - stamp_r, stamp_cy - stamp_r, stamp_cx + stamp_r, stamp_cy + stamp_r],
        outline=(210, 30, 30),
        width=6,
    )
    draw.text((stamp_cx - 24, stamp_cy - 20), "인", fill=(210, 30, 30), font=font_bold)

    # Table 2: Itemized line items (slightly shifted column edges by ~10px to test column snapping!)
    t2_x = [204, 860, 1245, 1500, 1880, 2280]
    t2_y = [900, 1010, 1120, 1230, 1340, 1460]

    # Header shading
    draw.rectangle([t2_x[0], t2_y[0], t2_x[-1], t2_y[1]], fill=(220, 226, 235))
    # Total row shading
    draw.rectangle([t2_x[0], t2_y[4], t2_x[-1], t2_y[5]], fill=(242, 242, 242))

    for y in t2_y:
        draw.line([(t2_x[0], y), (t2_x[-1], y)], fill=(0, 0, 0), width=4)
    # Outer vertical lines
    draw.line([(t2_x[0], t2_y[0]), (t2_x[0], t2_y[-1])], fill=(0, 0, 0), width=4)
    draw.line([(t2_x[-1], t2_y[0]), (t2_x[-1], t2_y[-1])], fill=(0, 0, 0), width=4)
    # Internal vertical lines: cols 1..3 stop before total row (row 4 merges cols 0..3 into "합 계")
    for cx in t2_x[1:4]:
        draw.line([(cx, t2_y[0]), (cx, t2_y[4])], fill=(0, 0, 0), width=4)
    draw.line([(t2_x[4], t2_y[0]), (t2_x[4], t2_y[-1])], fill=(0, 0, 0), width=4)

    headers = ["품 목", "규 격", "수 량", "단 가", "공급가액"]
    for c, h_txt in enumerate(headers):
        tb = draw.textbbox((0, 0), h_txt, font=font_bold)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        tx = t2_x[c] + (t2_x[c + 1] - t2_x[c] - tw) // 2
        ty = t2_y[0] + (t2_y[1] - t2_y[0] - th) // 2 - 4
        draw.text((tx, ty), h_txt, fill=(0, 0, 0), font=font_bold)

    rows_data = [
        ("문서 스캐너", "A4-300DPI", "2", "450,000", "900,000"),
        ("바코드 리더기", "USB-PRO", "5", "70,000", "350,000"),
        ("유지보수 서비스", "1년", "1", "150,000", "150,000"),
    ]
    for r_idx, row_vals in enumerate(rows_data, start=1):
        for c, val in enumerate(row_vals):
            tb = draw.textbbox((0, 0), val, font=font_reg)
            tw, th = tb[2] - tb[0], tb[3] - tb[1]
            if c >= 2:
                tx = t2_x[c + 1] - tw - 24  # right-aligned numbers
            else:
                tx = t2_x[c] + 24
            ty = t2_y[r_idx] + (t2_y[r_idx + 1] - t2_y[r_idx] - th) // 2 - 4
            draw.text((tx, ty), val, fill=(10, 10, 10), font=font_reg)

    # Total row: merged cols 0..3 ("합 계") and col 4 ("1,400,000")
    tot_label = "합 계"
    tb = draw.textbbox((0, 0), tot_label, font=font_bold)
    tx = t2_x[0] + (t2_x[4] - t2_x[0] - (tb[2] - tb[0])) // 2
    ty = t2_y[4] + (t2_y[5] - t2_y[4] - (tb[3] - tb[1])) // 2 - 4
    draw.text((tx, ty), tot_label, fill=(0, 0, 0), font=font_bold)

    tot_val = "1,400,000"
    tb = draw.textbbox((0, 0), tot_val, font=font_bold)
    tx = t2_x[5] - (tb[2] - tb[0]) - 24
    ty = t2_y[4] + (t2_y[5] - t2_y[4] - (tb[3] - tb[1])) // 2 - 4
    draw.text((tx, ty), tot_val, fill=(0, 0, 0), font=font_bold)

    # Simulate realistic scan tilt and light noise
    if abs(skew_deg) > 0.01:
        img = img.rotate(skew_deg, resample=Image.BICUBIC, fillcolor=(255, 255, 255))

    if add_noise:
        rng = np.random.default_rng(42)
        arr = np.array(img, dtype=np.int16)
        noise = rng.integers(-6, 7, size=arr.shape, dtype=np.int16)
        arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
        img = Image.fromarray(arr)

    png_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(png_path))

    if pdf_path is not None:
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        doc = pymupdf.open()
        # A4 in points (595 x 842)
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, filename=str(png_path))
        doc.save(str(pdf_path))
        doc.close()

    return png_path, pdf_path


if __name__ == "__main__":
    out_dir = Path(__file__).parent
    generate_sample_invoice(out_dir / "sample_invoice.png", out_dir / "sample_invoice.pdf")
    print("Generated tests/sample_invoice.png and tests/sample_invoice.pdf")
