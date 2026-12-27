"""Stage 1: High-resolution PDF/image loading and OpenCV preprocessing."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
import pymupdf

from scan2form.config import PipelineConfig

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}


@dataclass
class PreprocessResult:
    """Output of Stage 1 preprocessing for a single page."""

    color_img: np.ndarray  # Deskewed BGR image (preserved for color/style sampling)
    enhanced_gray: np.ndarray  # Illumination-normalized grayscale image
    binary_img: np.ndarray  # Adaptive thresholded image (black ink on white bg: 0=ink, 255=bg)
    skew_angle_deg: float
    dpi: int


def read_image_unicode(path: Path) -> np.ndarray:
    """Read an image from disk supporting non-ASCII (e.g. Korean) Windows paths."""
    data = np.fromfile(str(path), dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"Failed to decode image file: {path}")
    return img


def write_image_unicode(path: Path, img: np.ndarray) -> None:
    """Write an image to disk supporting non-ASCII Windows paths."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix or ".png"
    ok, buf = cv2.imencode(ext, img)
    if not ok:
        raise ValueError(f"Failed to encode image for path: {path}")
    buf.tofile(str(path))


def load_pages(input_path: Path, dpi: int = 300) -> list[np.ndarray]:
    """Load a PDF (rendered at `dpi`) or single image into BGR numpy arrays."""
    if not input_path.exists():
        raise FileNotFoundError(f"Input file not found: {input_path}")

    suffix = input_path.suffix.lower()
    if suffix == ".pdf":
        pages: list[np.ndarray] = []
        zoom = dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        with pymupdf.open(str(input_path)) as doc:
            for page in doc:
                pix = page.get_pixmap(matrix=matrix, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
                pages.append(bgr)
        return pages

    if suffix in IMAGE_EXTENSIONS:
        return [read_image_unicode(input_path)]

    raise ValueError(f"Unsupported input format '{suffix}'. Supported: .pdf, {sorted(IMAGE_EXTENSIONS)}")


def estimate_skew_angle(gray: np.ndarray) -> float:
    """Estimate document skew angle in degrees within [-15, +15]."""
    h, w = gray.shape[:2]
    # Downscale for fast, memory-efficient skew estimation
    scale = min(1.0, 1400.0 / max(h, w))
    if scale < 1.0:
        small = cv2.resize(gray, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    else:
        small = gray

    edges = cv2.Canny(small, 50, 150, apertureSize=3)
    min_line_len = max(40, int(small.shape[1] * 0.08))
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 1800.0,  # 0.1 degree precision
        threshold=80,
        minLineLength=min_line_len,
        maxLineGap=15,
    )

    angles: list[float] = []
    weights: list[float] = []
    if lines is not None:
        for line in lines.reshape(-1, 4):
            x1, y1, x2, y2 = line
            dx = float(x2 - x1)
            dy = float(y2 - y1)
            length = float(np.hypot(dx, dy))
            if length < min_line_len:
                continue
            angle = float(np.degrees(np.arctan2(dy, dx)))
            # Keep only near-horizontal lines
            if -15.0 <= angle <= 15.0:
                angles.append(angle)
                weights.append(length)

    if angles:
        # Weighted median for robustness against outliers
        order = np.argsort(angles)
        sorted_angles = np.array(angles)[order]
        sorted_weights = np.array(weights)[order]
        cum_weights = np.cumsum(sorted_weights)
        cutoff = cum_weights[-1] * 0.5
        idx = int(np.searchsorted(cum_weights, cutoff))
        return float(sorted_angles[min(idx, len(sorted_angles) - 1)])

    # Fallback: minAreaRect on inverted binary content
    _, inv = cv2.threshold(small, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(inv > 0))
    if len(coords) < 200:
        return 0.0
    rect = cv2.minAreaRect(coords[:, ::-1].astype(np.float32))
    angle = float(rect[-1])
    if angle < -45.0:
        angle += 90.0
    elif angle > 45.0:
        angle -= 90.0
    return angle if -15.0 <= angle <= 15.0 else 0.0


def rotate_image(img: np.ndarray, angle_deg: float, border_value: int | tuple[int, int, int]) -> np.ndarray:
    """Rotate image around center by `angle_deg` counter-clockwise (to correct clockwise tilt)."""
    h, w = img.shape[:2]
    center = (w * 0.5, h * 0.5)
    mat = cv2.getRotationMatrix2D(center, angle_deg, 1.0)
    return cv2.warpAffine(
        img,
        mat,
        (w, h),
        flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border_value,
    )


def normalize_illumination_and_denoise(gray: np.ndarray, denoise: bool = True) -> np.ndarray:
    """Remove uneven lighting/shadows while preserving crisp text and thin table lines."""
    if denoise:
        gray = cv2.GaussianBlur(gray, (3, 3), 0)

    # Estimate smooth background illumination using large morphological closing
    kernel_size = max(31, (min(gray.shape[:2]) // 35) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kernel_size, kernel_size))
    bg = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)

    # Divide foreground by background to normalize shadows
    bg_safe = np.maximum(bg, 1).astype(np.float32)
    norm = np.clip((gray.astype(np.float32) / bg_safe) * 255.0, 0, 255).astype(np.uint8)

    # Gentle contrast stretch
    p2, p98 = np.percentile(norm, (1.0, 99.0))
    if p98 > p2 + 10:
        norm = np.clip((norm.astype(np.float32) - p2) * (255.0 / (p98 - p2)), 0, 255).astype(np.uint8)
    return norm


def preprocess_page(
    bgr_img: np.ndarray,
    config: PipelineConfig,
    page_index: int = 0,
) -> PreprocessResult:
    """Run Stage 1 preprocessing on a single page image."""
    gray = cv2.cvtColor(bgr_img, cv2.COLOR_BGR2GRAY)
    skew_angle = estimate_skew_angle(gray) if config.deskew else 0.0

    if config.deskew and 0.15 < abs(skew_angle) < 15.0:
        color_deskewed = rotate_image(bgr_img, skew_angle, (255, 255, 255))
        gray_deskewed = rotate_image(gray, skew_angle, 255)
    else:
        skew_angle = 0.0
        color_deskewed = bgr_img.copy()
        gray_deskewed = gray

    enhanced_gray = normalize_illumination_and_denoise(gray_deskewed, denoise=config.denoise)
    binary_img = cv2.adaptiveThreshold(
        enhanced_gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        blockSize=31,
        C=12,
    )

    if config.debug_dir is not None:
        write_image_unicode(config.debug_dir / f"page_{page_index + 1}_deskewed.png", color_deskewed)
        write_image_unicode(config.debug_dir / f"page_{page_index + 1}_enhanced.png", enhanced_gray)
        write_image_unicode(config.debug_dir / f"page_{page_index + 1}_binary.png", binary_img)

    return PreprocessResult(
        color_img=color_deskewed,
        enhanced_gray=enhanced_gray,
        binary_img=binary_img,
        skew_angle_deg=round(skew_angle, 3),
        dpi=config.dpi,
    )
