"""Document text extraction for PDF (PyMuPDF + optional Tesseract OCR), DOCX, TXT, and MD."""

from dataclasses import dataclass, field
import io
import logging
from pathlib import Path
import re

import docx
import pymupdf

from app.core.config import get_settings
from app.core.exceptions import DocuMindError

logger = logging.getLogger(__name__)


@dataclass
class ExtractedSection:
    text: str
    document_id: str
    workspace_id: str
    owner_id: str
    filename: str
    page_number: int | None = None
    section_heading: str | None = None
    paragraph_index: int | None = None
    source_locator: str = ""
    ocr_used: bool = False


@dataclass
class ExtractionResult:
    sections: list[ExtractedSection] = field(default_factory=list)
    page_count: int | None = None
    empty_pages: list[int] = field(default_factory=list)
    ocr_used: bool = False
    is_scanned_pdf: bool = False
    preview_excerpt: str = ""


def _try_ocr_page(page: pymupdf.Page) -> str:
    """Run Tesseract OCR on a rendered PyMuPDF page if OCR is enabled and available."""
    settings = get_settings()
    if not settings.ocr_enabled:
        return ""
    try:
        from PIL import Image
        import pytesseract

        if settings.tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = settings.tesseract_cmd
        pix = page.get_pixmap(dpi=220)
        image = Image.open(io.BytesIO(pix.tobytes("png")))
        text = pytesseract.image_to_string(image) or ""
        return text.strip()
    except Exception as exc:
        logger.warning("OCR skipped or unavailable for page %s: %s", page.number + 1, exc)
        return ""


def _extract_pdf(
    file_path: Path,
    *,
    document_id: str,
    workspace_id: str,
    owner_id: str,
    filename: str,
) -> ExtractionResult:
    settings = get_settings()
    sections: list[ExtractedSection] = []
    empty_pages: list[int] = []
    ocr_used = False
    pages_with_native_text = 0
    pages_with_images = 0

    try:
        pdf_doc = pymupdf.open(str(file_path))
    except Exception as exc:
        raise DocuMindError(
            f"Unable to open PDF '{filename}'. The file may be corrupted or encrypted.",
            status_code=422,
            code="pdf_unreadable",
        ) from exc

    with pdf_doc:
        if pdf_doc.needs_pass:
            raise DocuMindError(
                f"PDF '{filename}' is password-protected and cannot be indexed.",
                status_code=422,
                code="pdf_encrypted",
            )
        page_count = pdf_doc.page_count
        if page_count > settings.max_document_pages:
            raise DocuMindError(
                f"PDF '{filename}' has {page_count} pages, exceeding limit of {settings.max_document_pages}.",
                status_code=400,
                code="page_limit_exceeded",
            )

        for idx in range(page_count):
            page_num = idx + 1
            page = pdf_doc.load_page(idx)
            raw_text = (page.get_text("text") or "").strip()
            has_images = len(page.get_images(full=False)) > 0
            if has_images:
                pages_with_images += 1

            page_ocr = False
            if len(raw_text) >= 20:
                pages_with_native_text += 1
                text = raw_text
            else:
                ocr_text = _try_ocr_page(page)
                if ocr_text:
                    text = ocr_text
                    ocr_used = True
                    page_ocr = True
                else:
                    text = raw_text

            if not text.strip():
                empty_pages.append(page_num)
                continue

            # Detect first short line as tentative section heading if formatted like a heading
            lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
            heading = None
            if lines and 3 <= len(lines[0]) <= 100 and not lines[0].endswith("."):
                heading = lines[0][:255]

            sections.append(
                ExtractedSection(
                    text=text,
                    document_id=document_id,
                    workspace_id=workspace_id,
                    owner_id=owner_id,
                    filename=filename,
                    page_number=page_num,
                    section_heading=heading,
                    paragraph_index=None,
                    source_locator=f"Page {page_num}",
                    ocr_used=page_ocr,
                )
            )

    is_scanned = page_count > 0 and pages_with_native_text == 0 and pages_with_images > 0
    if not sections:
        if is_scanned and not settings.ocr_enabled:
            msg = f"PDF '{filename}' appears to be scanned and OCR is disabled."
        elif is_scanned:
            msg = (
                f"PDF '{filename}' appears to be a scanned image PDF and no readable text "
                "could be extracted (verify Tesseract OCR availability)."
            )
        else:
            msg = f"PDF '{filename}' contains no extractable text."
        raise DocuMindError(msg, status_code=422, code="no_extractable_text")

    excerpt = " ".join(s.text for s in sections[:2])[:600].strip()
    return ExtractionResult(
        sections=sections,
        page_count=page_count,
        empty_pages=empty_pages,
        ocr_used=ocr_used,
        is_scanned_pdf=is_scanned,
        preview_excerpt=excerpt,
    )


def _extract_docx(
    file_path: Path,
    *,
    document_id: str,
    workspace_id: str,
    owner_id: str,
    filename: str,
) -> ExtractionResult:
    try:
        document = docx.Document(str(file_path))
    except Exception as exc:
        raise DocuMindError(
            f"Unable to read DOCX file '{filename}'.",
            status_code=422,
            code="docx_unreadable",
        ) from exc

    sections: list[ExtractedSection] = []
    current_heading = "Document Body"
    para_counter = 0

    for para in document.paragraphs:
        text = para.text.strip()
        if not text:
            continue
        style_name = (para.style.name or "").lower() if para.style else ""
        if "heading" in style_name or "title" in style_name:
            current_heading = text[:255]
            continue

        para_counter += 1
        sections.append(
            ExtractedSection(
                text=text,
                document_id=document_id,
                workspace_id=workspace_id,
                owner_id=owner_id,
                filename=filename,
                page_number=None,  # Never fabricate page numbers for DOCX
                section_heading=current_heading,
                paragraph_index=para_counter,
                source_locator=f"Section: {current_heading} (Paragraph {para_counter})",
            )
        )

    for table_idx, table in enumerate(document.tables, start=1):
        rows_text: list[str] = []
        for row in table.rows:
            cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
            if any(cells):
                rows_text.append(" | ".join(cells))
        if rows_text:
            para_counter += 1
            table_block = "\n".join(rows_text)
            sections.append(
                ExtractedSection(
                    text=table_block,
                    document_id=document_id,
                    workspace_id=workspace_id,
                    owner_id=owner_id,
                    filename=filename,
                    page_number=None,
                    section_heading=current_heading,
                    paragraph_index=para_counter,
                    source_locator=f"Section: {current_heading} (Table {table_idx})",
                )
            )

    if not sections:
        raise DocuMindError(
            f"DOCX '{filename}' contains no extractable paragraphs or tables.",
            status_code=422,
            code="no_extractable_text",
        )

    excerpt = " ".join(s.text for s in sections[:4])[:600].strip()
    return ExtractionResult(
        sections=sections,
        page_count=None,
        empty_pages=[],
        ocr_used=False,
        is_scanned_pdf=False,
        preview_excerpt=excerpt,
    )


def _decode_text_gracefully(file_path: Path) -> str:
    raw = file_path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_text_or_markdown(
    file_path: Path,
    *,
    document_id: str,
    workspace_id: str,
    owner_id: str,
    filename: str,
    is_markdown: bool,
) -> ExtractionResult:
    content = _decode_text_gracefully(file_path).strip()
    if not content:
        raise DocuMindError(
            f"File '{filename}' contains no extractable text.",
            status_code=422,
            code="no_extractable_text",
        )

    sections: list[ExtractedSection] = []
    current_heading = "Document" if not is_markdown else "Introduction"
    blocks = re.split(r"\n\s*\n", content)
    para_idx = 0

    for block in blocks:
        stripped = block.strip()
        if not stripped:
            continue
        if is_markdown and stripped.startswith("#"):
            first_line = stripped.splitlines()[0]
            heading_clean = first_line.lstrip("#").strip()[:255]
            if heading_clean:
                current_heading = heading_clean
            remaining = "\n".join(stripped.splitlines()[1:]).strip()
            if not remaining:
                continue
            stripped = remaining

        para_idx += 1
        locator = (
            f"Section: {current_heading} (Paragraph {para_idx})"
            if is_markdown
            else f"Paragraph {para_idx}"
        )
        sections.append(
            ExtractedSection(
                text=stripped,
                document_id=document_id,
                workspace_id=workspace_id,
                owner_id=owner_id,
                filename=filename,
                page_number=None,
                section_heading=current_heading if is_markdown else None,
                paragraph_index=para_idx,
                source_locator=locator,
            )
        )

    if not sections:
        raise DocuMindError(
            f"File '{filename}' contains no extractable text.",
            status_code=422,
            code="no_extractable_text",
        )

    excerpt = " ".join(s.text for s in sections[:3])[:600].strip()
    return ExtractionResult(
        sections=sections,
        page_count=None,
        empty_pages=[],
        ocr_used=False,
        is_scanned_pdf=False,
        preview_excerpt=excerpt,
    )


def extract_document_sections(
    file_path: Path,
    *,
    extension: str,
    document_id: str,
    workspace_id: str,
    owner_id: str,
    filename: str,
) -> ExtractionResult:
    """Dispatch text extraction based on validated file extension."""
    ext = extension.lower().lstrip(".")
    if ext == "pdf":
        return _extract_pdf(
            file_path,
            document_id=document_id,
            workspace_id=workspace_id,
            owner_id=owner_id,
            filename=filename,
        )
    if ext == "docx":
        return _extract_docx(
            file_path,
            document_id=document_id,
            workspace_id=workspace_id,
            owner_id=owner_id,
            filename=filename,
        )
    if ext in {"txt", "md"}:
        return _extract_text_or_markdown(
            file_path,
            document_id=document_id,
            workspace_id=workspace_id,
            owner_id=owner_id,
            filename=filename,
            is_markdown=(ext == "md"),
        )
    raise DocuMindError(f"Unsupported extension '{ext}'.", status_code=400)
