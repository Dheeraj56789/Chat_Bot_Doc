"""Document upload validation, path traversal defense, text extraction, and chunking tests."""

import io
from pathlib import Path

import docx
import pymupdf
from fastapi.testclient import TestClient
import pytest

from app.core.exceptions import DocuMindError
from app.services.chunking_service import chunk_sections
from app.services.extraction_service import extract_document_sections
from app.services.storage_service import resolve_private_file


def _build_sample_pdf_bytes(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    data = doc.tobytes()
    doc.close()
    return data


def _build_sample_docx_bytes() -> bytes:
    doc = docx.Document()
    doc.add_heading("Executive Overview", level=1)
    doc.add_paragraph("DocuMind extracts DOCX paragraphs and tables without fabricating page numbers.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Metric"
    table.cell(0, 1).text = "Target"
    table.cell(1, 0).text = "Recall@5"
    table.cell(1, 1).text = "0.95"
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_path_traversal_is_rejected(temp_upload_dir: Path):
    with pytest.raises(DocuMindError):
        resolve_private_file("../secret.txt")
    with pytest.raises(DocuMindError):
        resolve_private_file("subdir/file.pdf")


def test_pdf_docx_txt_md_extraction_and_chunking(tmp_path: Path):
    # PDF extraction preserves page numbers and detects empty pages
    pdf_path = tmp_path / "report.pdf"
    pdf_path.write_bytes(
        _build_sample_pdf_bytes(["Introduction\nPage one content about neural retrieval.", "", "Page three conclusion."])
    )
    pdf_res = extract_document_sections(
        pdf_path,
        extension="pdf",
        document_id="doc-1",
        workspace_id="ws-1",
        owner_id="user-1",
        filename="report.pdf",
    )
    assert pdf_res.page_count == 3
    assert pdf_res.empty_pages == [2]
    assert [s.page_number for s in pdf_res.sections] == [1, 3]

    # DOCX extraction preserves headings/tables and never fabricates page numbers
    docx_path = tmp_path / "policy.docx"
    docx_path.write_bytes(_build_sample_docx_bytes())
    docx_res = extract_document_sections(
        docx_path,
        extension="docx",
        document_id="doc-2",
        workspace_id="ws-1",
        owner_id="user-1",
        filename="policy.docx",
    )
    assert all(s.page_number is None for s in docx_res.sections)
    assert any("Executive Overview" in (s.section_heading or "") for s in docx_res.sections)
    assert any("Recall@5 | 0.95" in s.text for s in docx_res.sections)

    # Markdown extraction + deterministic chunking
    md_path = tmp_path / "guide.md"
    md_path.write_text("# Setup\n\nParagraph one. " * 40, encoding="utf-8")
    md_res = extract_document_sections(
        md_path,
        extension="md",
        document_id="doc-3",
        workspace_id="ws-1",
        owner_id="user-1",
        filename="guide.md",
    )
    chunks_a = chunk_sections(md_res.sections, version_number=1, chunk_size=250, chunk_overlap=40, strategy="markdown")
    chunks_b = chunk_sections(md_res.sections, version_number=1, chunk_size=250, chunk_overlap=40, strategy="markdown")
    assert len(chunks_a) >= 2
    assert all(c.content.strip() for c in chunks_a)
    assert [c.vector_id for c in chunks_a] == [c.vector_id for c in chunks_b]


def test_upload_signature_validation_and_duplicate_detection(client: TestClient):
    client.post(
        "/api/v1/auth/register",
        json={"email": "uploader@example.com", "full_name": "Uploader", "password": "Password123!"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "uploader@example.com", "password": "Password123!"},
    )
    csrf = login.json()["csrf_token"]
    ws_id = client.get("/api/v1/workspaces").json()["items"][0]["id"]

    # Fake PDF (plain text disguised with .pdf extension) must be rejected
    bad_pdf = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[("files", ("fake.pdf", b"Not actually a PDF", "application/pdf"))],
    )
    assert bad_pdf.status_code == 400

    # Valid PDF upload succeeds with 202 and UUID storage name (not exposed in API)
    valid_pdf = _build_sample_pdf_bytes(["Valid PDF content for RAG indexing."])
    up1 = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[("files", ("notes.pdf", valid_pdf, "application/pdf"))],
    )
    assert up1.status_code == 202
    assert len(up1.json()["uploaded"]) == 1
    assert "stored_filename" not in up1.json()["uploaded"][0]

    # Duplicate SHA-256 upload in same workspace is detected
    up2 = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[("files", ("notes_copy.pdf", valid_pdf, "application/pdf"))],
    )
    assert up2.status_code == 202
    assert len(up2.json()["uploaded"]) == 0
    assert len(up2.json()["duplicates"]) == 1


def test_multifile_upload_failure_cleans_up_earlier_saved_files(
    client: TestClient,
    temp_upload_dir: Path,
):
    client.post(
        "/api/v1/auth/register",
        json={"email": "cleanup@example.com", "full_name": "Cleanup", "password": "Password123!"},
    )
    login = client.post(
        "/api/v1/auth/login",
        json={"email": "cleanup@example.com", "password": "Password123!"},
    )
    csrf = login.json()["csrf_token"]
    ws_id = client.get("/api/v1/workspaces").json()["items"][0]["id"]

    before_files = set(temp_upload_dir.iterdir())
    # File 1 is valid TXT, File 2 is invalid fake PDF -> entire batch aborts and must not orphan File 1
    res = client.post(
        "/api/v1/documents/upload",
        headers={"X-CSRF-Token": csrf},
        data={"workspace_id": ws_id},
        files=[
            ("files", ("good.txt", b"Valid text content.", "text/plain")),
            ("files", ("bad.pdf", b"Not a real PDF header", "application/pdf")),
        ],
    )
    assert res.status_code == 400
    after_files = set(temp_upload_dir.iterdir())
    assert after_files == before_files

