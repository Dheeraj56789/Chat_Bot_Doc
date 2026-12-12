"""Private document storage, signature verification, and path-traversal defense."""

from dataclasses import dataclass
import hashlib
import io
from pathlib import Path
import re
import uuid
import zipfile

from fastapi import UploadFile

from app.core.config import get_settings
from app.core.exceptions import DocuMindError

ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt", ".md"}

MIME_MAP = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain",
    ".md": "text/markdown",
}


@dataclass
class ValidatedUpload:
    original_filename: str
    stored_filename: str
    file_extension: str
    mime_type: str
    file_size_bytes: int
    file_sha256: str
    storage_path: Path


def sanitize_display_filename(filename: str) -> str:
    """Normalize original filename for safe display without path components."""
    base = Path(filename or "document").name
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"/\\|?*]+", "_", base).strip()
    return cleaned[:250] or "document"


def resolve_private_file(stored_filename: str) -> Path:
    """Resolve a stored UUID filename safely inside the private upload directory."""
    settings = get_settings()
    root = settings.upload_path
    # Reject any directory separators or traversal patterns
    if "/" in stored_filename or "\\" in stored_filename or ".." in stored_filename:
        raise DocuMindError("Invalid stored file identifier.", status_code=400)
    candidate = (root / stored_filename).resolve()
    if candidate.parent != root:
        raise DocuMindError("Unsafe file path rejected.", status_code=400)
    return candidate


def verify_file_signature_and_content(ext: str, content: bytes) -> None:
    """Validate actual file signatures and structure rather than trusting MIME/extension."""
    if not content:
        raise DocuMindError("Uploaded file is empty.", status_code=400, code="empty_file")

    if ext == ".pdf":
        # Allow leading whitespace/BOM before %PDF- header within first 1024 bytes
        head = content[:1024]
        if b"%PDF-" not in head:
            raise DocuMindError(
                "Invalid PDF file signature.", status_code=400, code="invalid_file_signature"
            )
        return

    if ext == ".docx":
        if not content.startswith(b"PK\x03\x04"):
            raise DocuMindError(
                "Invalid DOCX container signature.",
                status_code=400,
                code="invalid_file_signature",
            )
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as zf:
                names = set(zf.namelist())
                if "word/document.xml" not in names or "[Content_Types].xml" not in names:
                    raise DocuMindError(
                        "File is a ZIP archive but not a valid DOCX document.",
                        status_code=400,
                        code="invalid_docx",
                    )
        except zipfile.BadZipFile as exc:
            raise DocuMindError(
                "Corrupted DOCX archive.", status_code=400, code="invalid_docx"
            ) from exc
        return

    if ext in {".txt", ".md"}:
        if b"\x00" in content[:4096]:
            raise DocuMindError(
                "Binary content is not allowed for text or Markdown files.",
                status_code=400,
                code="invalid_text_file",
            )
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            # Allow UTF-8 with BOM or common legacy Latin-1/CP1252 text files
            try:
                content.decode("cp1252")
            except UnicodeDecodeError as exc:
                raise DocuMindError(
                    "Text file could not be decoded as valid text.",
                    status_code=400,
                    code="invalid_encoding",
                ) from exc
        return

    raise DocuMindError("Unsupported file format.", status_code=400, code="unsupported_format")


async def save_validated_upload(upload: UploadFile) -> ValidatedUpload:
    """Read, validate size and magic signature, hash, and store file under a UUID name."""
    settings = get_settings()
    display_name = sanitize_display_filename(upload.filename or "document")
    ext = Path(display_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise DocuMindError(
            f"Unsupported file type '{ext or 'unknown'}'. Allowed formats: PDF, DOCX, TXT, MD.",
            status_code=400,
            code="unsupported_format",
        )

    chunks: list[bytes] = []
    total_bytes = 0
    max_bytes = settings.max_upload_bytes
    while True:
        chunk = await upload.read(1024 * 1024)
        if not chunk:
            break
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise DocuMindError(
                f"File '{display_name}' exceeds maximum allowed size of {settings.max_upload_mb} MB.",
                status_code=413,
                code="file_too_large",
            )
        chunks.append(chunk)

    raw_bytes = b"".join(chunks)
    verify_file_signature_and_content(ext, raw_bytes)

    digest = hashlib.sha256(raw_bytes).hexdigest()
    stored_filename = f"{uuid.uuid4().hex}{ext}"
    dest_path = resolve_private_file(stored_filename)
    dest_path.write_bytes(raw_bytes)

    return ValidatedUpload(
        original_filename=display_name,
        stored_filename=stored_filename,
        file_extension=ext.lstrip("."),
        mime_type=MIME_MAP[ext],
        file_size_bytes=total_bytes,
        file_sha256=digest,
        storage_path=dest_path,
    )


def delete_stored_file(stored_filename: str) -> None:
    """Safely remove a stored file from private storage."""
    try:
        path = resolve_private_file(stored_filename)
        if path.exists() and path.is_file():
            path.unlink()
    except Exception:
        # Deletion errors are logged by callers; never expose paths.
        pass
