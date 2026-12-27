"""Web API and side-by-side edit/download tests for Scan2Form (Phase 3)."""

from __future__ import annotations

import io
import time
from pathlib import Path

import openpyxl
from fastapi.testclient import TestClient

from scan2form.web.app import app
from tests.generate_sample_form import generate_sample_invoice


def test_health_and_index() -> None:
    client = TestClient(app)
    res_health = client.get("/api/health")
    assert res_health.status_code == 200
    data = res_health.json()
    assert data["status"] == "ok"
    assert data["mode"] == "cpu-only"

    res_idx = client.get("/")
    assert res_idx.status_code == 200
    assert "Scan2Form" in res_idx.text


def test_upload_poll_edit_and_download(tmp_path: Path) -> None:
    png_path = tmp_path / "web_sample.png"
    generate_sample_invoice(png_path, None, skew_deg=1.5, add_noise=True)

    client = TestClient(app)
    with png_path.open("rb") as f:
        res_post = client.post(
            "/api/jobs",
            files={"file": ("web_sample.png", f, "image/png")},
            data={"dpi": "300", "lang": "korean", "use_vlm": "false"},
        )
    assert res_post.status_code == 200
    job_id = res_post.json()["job_id"]

    # Poll until completed
    job_data = None
    deadline = time.time() + 60.0
    while time.time() < deadline:
        res_get = client.get(f"/api/jobs/{job_id}")
        assert res_get.status_code == 200
        job_data = res_get.json()
        if job_data["status"] == "completed":
            break
        if job_data["status"] == "failed":
            raise AssertionError(f"Web job failed: {job_data['error']}")
        time.sleep(0.5)

    assert job_data is not None and job_data["status"] == "completed"

    # Preview endpoint works
    res_prev = client.get(f"/api/jobs/{job_id}/pages/1/preview")
    assert res_prev.status_code == 200
    assert res_prev.headers["content-type"].startswith("image/png")

    # Find first table cell to edit
    target_edit = None
    for elem in job_data["ir"]["pages"][0]["elements"]:
        if elem["kind"] == "table" and elem["cells"]:
            c0 = elem["cells"][0]
            target_edit = {
                "page_index": 0,
                "block_id": elem["block_id"],
                "row": c0["row"],
                "col": c0["col"],
                "text": "수정된 품목 테스트",
            }
            break
    assert target_edit is not None

    res_put = client.put(f"/api/jobs/{job_id}/ir", json={"edits": [target_edit]})
    assert res_put.status_code == 200

    # Download regenerated .xlsx and verify edited text is present
    res_xlsx = client.get(f"/api/jobs/{job_id}/download/xlsx")
    assert res_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(res_xlsx.content))
    ws = wb["Page_1"]
    all_vals = [str(cell.value) for row in ws.iter_rows() for cell in row if cell.value is not None]
    assert "수정된 품목 테스트" in all_vals

    # Download regenerated .docx
    res_docx = client.get(f"/api/jobs/{job_id}/download/docx")
    assert res_docx.status_code == 200
    assert len(res_docx.content) > 1000


def test_output_format_selection(tmp_path: Path) -> None:
    png_path = tmp_path / "web_xlsx_only.png"
    generate_sample_invoice(png_path, None, skew_deg=1.5, add_noise=True)

    client = TestClient(app)
    with png_path.open("rb") as f:
        res_post = client.post(
            "/api/jobs",
            files={"file": ("web_xlsx_only.png", f, "image/png")},
            data={"dpi": "300", "lang": "korean", "output_format": "xlsx", "use_vlm": "false"},
        )
    assert res_post.status_code == 200
    job_id = res_post.json()["job_id"]

    job_data = None
    deadline = time.time() + 60.0
    while time.time() < deadline:
        res_get = client.get(f"/api/jobs/{job_id}")
        assert res_get.status_code == 200
        job_data = res_get.json()
        if job_data["status"] == "completed":
            break
        if job_data["status"] == "failed":
            raise AssertionError(f"Web job failed: {job_data['error']}")
        time.sleep(0.5)

    assert job_data is not None and job_data["status"] == "completed"
    assert "xlsx" in job_data["downloads"]
    assert "docx" not in job_data["downloads"]
    assert client.get(f"/api/jobs/{job_id}/download/xlsx").status_code == 200
    assert client.get(f"/api/jobs/{job_id}/download/docx").status_code == 400
