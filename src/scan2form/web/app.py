"""FastAPI web application for Scan2Form (Phase 3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from scan2form import __version__
from scan2form.config import PipelineConfig
from scan2form.stage1_preprocess import IMAGE_EXTENSIONS
from scan2form.web.jobs import JobManager

STATIC_DIR = Path(__file__).parent / "static"
ALLOWED_EXTENSIONS = IMAGE_EXTENSIONS | {".pdf"}

app = FastAPI(title="Scan2Form", version=__version__)
job_manager = JobManager()


class EditItem(BaseModel):
    page_index: int = 0
    block_id: str
    row: int | None = None
    col: int | None = None
    text: str


class IREditRequest(BaseModel):
    edits: list[EditItem]


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html", media_type="text/html")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {
        "status": "ok",
        "mode": "cpu-only",
        "version": __version__,
    }


@app.post("/api/jobs")
async def create_job(
    file: UploadFile = File(...),
    dpi: int = Form(300),
    lang: str = Form("korean"),
    output_format: str = Form("both"),
    use_vlm: bool = Form(False),
) -> dict[str, Any]:
    if output_format not in {"xlsx", "docx", "both"}:
        raise HTTPException(status_code=400, detail="output_format must be 'xlsx', 'docx', or 'both'.")

    filename = Path(file.filename or "upload.png").name
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file format '{suffix}'. Allowed: {sorted(ALLOWED_EXTENSIONS)}",
        )

    content = await file.read()
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    cfg = PipelineConfig(
        dpi=max(150, min(400, dpi)),
        ocr_lang=lang,
        use_vlm=use_vlm,
    )
    record = job_manager.submit_job(
        filename=filename,
        content=content,
        config=cfg,
        output_format=output_format,
    )
    return {
        "job_id": record.job_id,
        "filename": record.filename,
        "output_format": record.output_format,
        "status": record.status,
        "stage": record.stage,
    }


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str) -> dict[str, Any]:
    job = job_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")

    resp: dict[str, Any] = {
        "job_id": job.job_id,
        "filename": job.filename,
        "output_format": job.output_format,
        "status": job.status,
        "stage": job.stage,
        "error": job.error,
        "timings_sec": job.timings_sec,
        "page_count": job.page_count,
    }
    if job.status == "completed" and job.doc_ir is not None:
        resp["ir"] = job.doc_ir.to_dict()
        resp["previews"] = [
            f"/api/jobs/{job.job_id}/pages/{i + 1}/preview"
            for i in range(job.page_count)
        ]
        downloads: dict[str, str] = {"ir": f"/api/jobs/{job.job_id}/download/ir"}
        if job.xlsx_path is not None:
            downloads["xlsx"] = f"/api/jobs/{job.job_id}/download/xlsx"
        if job.docx_path is not None:
            downloads["docx"] = f"/api/jobs/{job.job_id}/download/docx"
        resp["downloads"] = downloads
    return resp


@app.get("/api/jobs/{job_id}/pages/{page_num}/preview")
def get_page_preview(job_id: str, page_num: int) -> FileResponse:
    job = job_manager.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Job not found")
    preview_path = job.work_dir / "previews" / f"page_{page_num}_preview.png"
    if not preview_path.exists():
        raise HTTPException(status_code=404, detail="Preview not found")
    return FileResponse(preview_path, media_type="image/png")


@app.put("/api/jobs/{job_id}/ir")
def update_job_ir(job_id: str, payload: IREditRequest) -> dict[str, Any]:
    try:
        edits = [item.model_dump(exclude_none=True) for item in payload.edits]
        job = job_manager.apply_edits_and_regenerate(job_id, edits)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "job_id": job.job_id,
        "status": job.status,
        "ir": job.doc_ir.to_dict() if job.doc_ir else None,
    }


@app.get("/api/jobs/{job_id}/download/{fmt}")
def download_output(job_id: str, fmt: str) -> FileResponse:
    job = job_manager.get_job(job_id)
    if job is None or job.status != "completed":
        raise HTTPException(status_code=404, detail="Job not found or not completed")

    if fmt == "xlsx" and job.xlsx_path and job.xlsx_path.exists():
        return FileResponse(
            job.xlsx_path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=job.xlsx_path.name,
        )
    if fmt == "docx" and job.docx_path and job.docx_path.exists():
        return FileResponse(
            job.docx_path,
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            filename=job.docx_path.name,
        )
    if fmt == "ir" and job.ir_path and job.ir_path.exists():
        return FileResponse(
            job.ir_path,
            media_type="application/json",
            filename=job.ir_path.name,
        )
    raise HTTPException(status_code=400, detail=f"Invalid or unavailable format: {fmt}")


def run_server(host: str = "127.0.0.1", port: int = 8000) -> None:
    """CLI entry point for `scan2form-web`."""
    uvicorn.run("scan2form.web.app:app", host=host, port=port, reload=False)
