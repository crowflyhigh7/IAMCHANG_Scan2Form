"""Intermediate Representation (IR) schema for Scan2Form."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

MM_PER_INCH = 25.4


def px_to_mm(px: float, dpi: int) -> float:
    """Convert pixel length to millimeters."""
    return (px * MM_PER_INCH) / float(dpi)


def mm_to_px(mm: float, dpi: int) -> float:
    """Convert millimeter length to pixels."""
    return (mm * float(dpi)) / MM_PER_INCH


@dataclass
class BBox:
    """Axis-aligned bounding box in pixel coordinates."""

    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def width(self) -> float:
        return max(0.0, self.x2 - self.x1)

    @property
    def height(self) -> float:
        return max(0.0, self.y2 - self.y1)

    @property
    def center_x(self) -> float:
        return (self.x1 + self.x2) * 0.5

    @property
    def center_y(self) -> float:
        return (self.y1 + self.y2) * 0.5

    @property
    def area(self) -> float:
        return self.width * self.height

    def width_mm(self, dpi: int) -> float:
        return px_to_mm(self.width, dpi)

    def height_mm(self, dpi: int) -> float:
        return px_to_mm(self.height, dpi)

    def contains_center(self, other: BBox) -> bool:
        """Return True if the center of `other` lies inside this bbox."""
        cx, cy = other.center_x, other.center_y
        return self.x1 <= cx <= self.x2 and self.y1 <= cy <= self.y2

    def iou(self, other: BBox) -> float:
        """Compute Intersection-over-Union with another BBox."""
        ix1 = max(self.x1, other.x1)
        iy1 = max(self.y1, other.y1)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        if inter <= 0.0:
            return 0.0
        union = self.area + other.area - inter
        return inter / union if union > 0.0 else 0.0

    def intersection_ratio(self, other: BBox) -> float:
        """Return fraction of `other` area that overlaps this bbox."""
        if other.area <= 0.0:
            return 0.0
        ix1 = max(self.x1, other.x1)
        iy1 = max(self.y1, other.y1)
        ix2 = min(self.x2, other.x2)
        iy2 = min(self.y2, other.y2)
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        return inter / other.area


@dataclass
class BorderSide:
    """Detected border properties for one side of a cell."""

    present: bool = False
    style: Literal["none", "thin", "medium", "thick", "dashed", "double"] = "none"
    width_px: float = 0.0
    color_hex: str = "000000"


@dataclass
class CellBorders:
    """Four-sided cell border specification."""

    top: BorderSide = field(default_factory=BorderSide)
    bottom: BorderSide = field(default_factory=BorderSide)
    left: BorderSide = field(default_factory=BorderSide)
    right: BorderSide = field(default_factory=BorderSide)


@dataclass
class CellStyle:
    """Visual style attributes extracted for a table cell."""

    bg_color_hex: str | None = None
    text_color_hex: str = "000000"
    font_name: str = "맑은 고딕"
    font_size_pt: float = 10.0
    bold: bool = False
    h_align: Literal["left", "center", "right"] = "left"
    v_align: Literal["top", "center", "bottom"] = "center"
    borders: CellBorders = field(default_factory=CellBorders)


@dataclass
class TableCell:
    """Single (possibly merged) cell inside a TableBlock."""

    row: int
    col: int
    rowspan: int
    colspan: int
    bbox: BBox
    text: str = ""
    confidence: float = 1.0
    style: CellStyle = field(default_factory=CellStyle)
    data_type: Literal["text", "number", "currency", "date"] = "text"


@dataclass
class TableBlock:
    """Detected table region with grid geometry and styled cells."""

    block_id: str
    bbox: BBox
    col_edges_px: list[int]
    row_edges_px: list[int]
    col_widths_mm: list[float]
    row_heights_mm: list[float]
    cells: list[TableCell] = field(default_factory=list)
    kind: Literal["table"] = "table"


@dataclass
class ParagraphBlock:
    """Standalone text paragraph or heading outside tables."""

    block_id: str
    bbox: BBox
    text: str
    confidence: float = 1.0
    is_heading: bool = False
    font_name: str = "맑은 고딕"
    font_size_pt: float = 10.5
    bold: bool = False
    text_color_hex: str = "000000"
    h_align: Literal["left", "center", "right"] = "left"
    kind: Literal["paragraph"] = "paragraph"


@dataclass
class GraphicBlock:
    """Cropped non-text visual asset (stamp, logo, signature, etc.)."""

    block_id: str
    bbox: BBox
    image_path: str = ""
    graphic_type: Literal["stamp", "logo", "signature", "graphic"] = "graphic"
    kind: Literal["graphic"] = "graphic"


PageElement = TableBlock | ParagraphBlock | GraphicBlock


@dataclass
class PageIR:
    """Intermediate representation of a single scanned page."""

    page_index: int
    width_px: int
    height_px: int
    dpi: int
    width_mm: float
    height_mm: float
    orientation: Literal["portrait", "landscape"]
    margins_mm: dict[str, float]
    elements: list[PageElement] = field(default_factory=list)


@dataclass
class DocumentIR:
    """Top-level intermediate representation for a multi-page document."""

    source_path: str
    pages: list[PageIR] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        return asdict(self)

    def to_json(self, indent: int = 2) -> str:
        """Serialize to formatted JSON string."""
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent)

    def save_json(self, path: Path) -> None:
        """Write JSON representation to disk."""
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.to_json(), encoding="utf-8")
