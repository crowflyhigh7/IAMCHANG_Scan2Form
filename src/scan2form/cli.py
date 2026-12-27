"""Command-line interface for Scan2Form."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

from scan2form.config import PipelineConfig
from scan2form.pipeline import run_pipeline


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scan2form",
        description="Convert scanned PDF/image forms into editable .xlsx / .docx on CPU (Zero external AI API).",
    )
    parser.add_argument("input_file", type=Path, help="Input scanned PDF or image path")
    parser.add_argument("--out", type=Path, default=Path("output"), help="Output directory (default: ./output)")
    parser.add_argument(
        "--format",
        choices=["xlsx", "docx", "both"],
        default="both",
        help="Output office format (default: both)",
    )
    parser.add_argument("--dpi", type=int, default=300, help="PDF render DPI (default: 300)")
    parser.add_argument("--lang", choices=["korean", "en", "ch"], default="korean", help="OCR language")
    parser.add_argument("--save-ir", action="store_true", help="Save intermediate JSON representation (.ir.json)")
    parser.add_argument("--use-vlm", action="store_true", help="Enable optional local Ollama VLM refiner (CPU)")
    parser.add_argument("--debug", action="store_true", help="Save Stage 1 debug images")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="[%(levelname)s] %(message)s")
    args = build_parser().parse_args(argv)

    debug_dir = (args.out / f"{args.input_file.stem}_debug") if args.debug else None
    config = PipelineConfig(
        dpi=args.dpi,
        ocr_lang=args.lang,
        use_vlm=args.use_vlm,
        debug_dir=debug_dir,
    )

    result = run_pipeline(
        input_path=args.input_file,
        output_dir=args.out,
        fmt=args.format,
        config=config,
        save_ir=args.save_ir,
    )

    print(f"Done: {args.input_file.name}")
    if result.xlsx_path:
        print(f"  Excel : {result.xlsx_path}")
    if result.docx_path:
        print(f"  Word  : {result.docx_path}")
    if result.ir_path:
        print(f"  IR    : {result.ir_path}")
    if result.timings_sec:
        print(f"  Time  : {result.timings_sec}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
