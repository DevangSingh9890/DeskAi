import hashlib
import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import BinaryIO
from uuid import UUID, uuid4

from fastapi import UploadFile
from filelock import FileLock
from pydantic import ValidationError

from app.models.document import (
    Document,
    DocumentSummary,
    IngestionStage,
    IngestionStatus,
)

logger = logging.getLogger(__name__)

UPLOADS_DIR = Path(__file__).resolve().parents[2] / "uploads"
ALLOWED_EXTENSIONS = {".pdf", ".docx", ".txt"}
CHUNK_SIZE = 1024 * 1024


class InvalidDocumentError(ValueError):
    pass


class DuplicateDocumentError(InvalidDocumentError):
    pass


class DocumentNotFoundError(LookupError):
    pass


class DocumentStorageError(RuntimeError):
    pass


def ensure_uploads_dir() -> None:
    try:
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.exception("Could not create document uploads directory")
        raise DocumentStorageError("Document storage is unavailable.") from exc


def _metadata_path(document_id: str) -> Path:
    try:
        safe_id = str(UUID(document_id))
    except ValueError as exc:
        raise DocumentNotFoundError("Document not found.") from exc
    return UPLOADS_DIR / f"{safe_id}.json"


def _document_path(document: Document) -> Path:
    return UPLOADS_DIR / f"{document.id}{Path(document.filename).suffix.lower()}"


def get_document(document_id: str) -> Document:
    ensure_uploads_dir()
    metadata_path = _metadata_path(document_id)
    if not metadata_path.is_file():
        raise DocumentNotFoundError("Document not found.")

    document = _read_document(metadata_path)
    if not _document_path(document).is_file():
        logger.error("Stored document file is missing: id=%s", document.id)
        raise DocumentNotFoundError("Document not found.")
    return document


def get_document_path(document: Document) -> Path:
    return _document_path(document)


def update_document_ingestion(
    document_id: str,
    ingestion_status: IngestionStatus,
    *,
    indexed_chunks: int | None = None,
    processing_stage: IngestionStage | None = None,
    processing_error: str | None = None,
) -> Document:
    metadata_path = _metadata_path(document_id)
    temporary_metadata = metadata_path.with_name(f".{metadata_path.name}.tmp")
    try:
        document = get_document(document_id)
        updated = document.model_copy(
            update={
                "ingestion_status": ingestion_status,
                "indexed_chunks": (
                    document.indexed_chunks
                    if indexed_chunks is None
                    else indexed_chunks
                ),
                "processing_stage": processing_stage,
                "processing_error": processing_error,
            }
        )
        temporary_metadata.write_text(updated.model_dump_json(), encoding="utf-8")
        os.replace(temporary_metadata, metadata_path)
        return updated
    except (OSError, ValidationError, ValueError) as exc:
        temporary_metadata.unlink(missing_ok=True)
        logger.exception("Could not update ingestion status: id=%s", document_id)
        raise DocumentStorageError("Document status could not be updated.") from exc


def _read_document(metadata_path: Path) -> Document:
    try:
        document = Document.model_validate_json(metadata_path.read_text(encoding="utf-8"))
    except (OSError, ValidationError, ValueError) as exc:
        logger.exception("Could not read document metadata: %s", metadata_path.name)
        raise DocumentStorageError("Document metadata could not be read.") from exc

    if metadata_path.stem != document.id:
        logger.error("Document metadata ID does not match its filename: %s", metadata_path.name)
        raise DocumentStorageError("Document metadata is invalid.")
    return document


def _hash_stream(stream: BinaryIO) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while chunk := stream.read(CHUNK_SIZE):
        digest.update(chunk)
        size += len(chunk)
    return digest.hexdigest(), size


def _has_duplicate_content(content_hash: str) -> bool:
    for metadata_path in UPLOADS_DIR.glob("*.json"):
        document = _read_document(metadata_path)
        document_path = _document_path(document)
        if not document_path.is_file():
            continue

        stored_hash = document.content_hash
        if stored_hash is None:
            try:
                with document_path.open("rb") as stored_file:
                    stored_hash, _ = _hash_stream(stored_file)
            except OSError as exc:
                logger.exception(
                    "Could not check stored document content: id=%s", document.id
                )
                raise DocumentStorageError(
                    "Stored documents could not be checked for duplicates."
                ) from exc

        if stored_hash == content_hash:
            return True
    return False


def save_document(upload: UploadFile) -> Document:
    save_started = perf_counter()
    original_filename = (upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    logger.info("Upload started filename=%s", original_filename or "<unnamed>")
    extension = Path(original_filename).suffix.lower()
    if not original_filename or not Path(original_filename).stem.strip():
        raise InvalidDocumentError("A filename is required.")
    if extension not in ALLOWED_EXTENSIONS:
        raise InvalidDocumentError("Only PDF, DOCX, and TXT files are supported.")

    ensure_uploads_dir()
    try:
        content_hash, size = _hash_stream(upload.file)
        upload.file.seek(0)
    except OSError as exc:
        logger.exception("Could not read uploaded document: %s", original_filename)
        raise DocumentStorageError(
            "The uploaded document could not be checked for duplicates."
        ) from exc

    if size == 0:
        raise InvalidDocumentError("The uploaded file is empty.")

    document_id = str(uuid4())
    document = UPLOADS_DIR / f"{document_id}{extension}"
    metadata = _metadata_path(document_id)
    temporary_metadata = UPLOADS_DIR / f".{document_id}.json.tmp"

    try:
        with FileLock(str(UPLOADS_DIR / ".upload.lock")):
            if _has_duplicate_content(content_hash):
                raise DuplicateDocumentError(
                    "This document already exists in the Knowledge Base."
                )

            with document.open("xb") as destination:
                while chunk := upload.file.read(CHUNK_SIZE):
                    destination.write(chunk)

            result = Document(
                id=document_id,
                filename=original_filename,
                size=size,
                uploaded_at=datetime.now(timezone.utc),
                content_hash=content_hash,
            )
            temporary_metadata.write_text(
                result.model_dump_json(),
                encoding="utf-8",
            )
            os.replace(temporary_metadata, metadata)
    except DuplicateDocumentError:
        raise
    except (OSError, ValidationError) as exc:
        document.unlink(missing_ok=True)
        temporary_metadata.unlink(missing_ok=True)
        logger.exception("Could not store uploaded document: %s", original_filename)
        raise DocumentStorageError("The document could not be stored.") from exc
    finally:
        logger.info(
            "Save: %.3fs filename=%s",
            perf_counter() - save_started,
            original_filename or "<unnamed>",
        )

    logger.info(
        "File saved id=%s filename=%s size=%d",
        result.id,
        result.filename,
        result.size,
    )
    return result


def list_documents() -> list[DocumentSummary]:
    ensure_uploads_dir()
    documents: list[DocumentSummary] = []
    try:
        for metadata_path in UPLOADS_DIR.glob("*.json"):
            document = _read_document(metadata_path)
            if not _document_path(document).is_file():
                logger.warning(
                    "Skipping orphan document metadata; stored file is missing id=%s",
                    document.id,
                )
                continue
            documents.append(
                DocumentSummary(
                    id=document.id,
                    filename=document.filename,
                    size=document.size,
                    uploaded_at=document.uploaded_at,
                    ingestion_status=document.ingestion_status,
                    indexed_chunks=document.indexed_chunks,
                    processing_stage=document.processing_stage,
                    processing_error=document.processing_error,
                )
            )
    except OSError as exc:
        logger.exception("Could not list uploaded documents")
        raise DocumentStorageError("Documents could not be listed.") from exc

    return sorted(documents, key=lambda document: document.filename.casefold())


def delete_document(document_id: str) -> None:
    ensure_uploads_dir()
    metadata_path = _metadata_path(document_id)
    if not metadata_path.is_file():
        raise DocumentNotFoundError("Document not found.")

    stored_document = _read_document(metadata_path)
    document_path = _document_path(stored_document)
    from app.services.rag_service import (
        VectorStoreError,
        delete_document_vectors,
        document_index_lock,
    )

    with document_index_lock():
        if (
            stored_document.indexed_chunks > 0
            or stored_document.ingestion_status != "Uploaded"
        ):
            try:
                delete_document_vectors(stored_document.id)
            except VectorStoreError as exc:
                logger.exception(
                    "Could not delete vectors before removing document: id=%s",
                    stored_document.id,
                )
                raise DocumentStorageError(
                    "Document vectors could not be deleted; the document was not removed."
                ) from exc

        try:
            document_path.unlink()
            metadata_path.unlink()
        except FileNotFoundError as exc:
            logger.error("Stored document file is missing: id=%s", stored_document.id)
            raise DocumentNotFoundError("Document not found.") from exc
        except OSError as exc:
            logger.exception("Could not delete document: id=%s", stored_document.id)
            raise DocumentStorageError("The document could not be deleted.") from exc

    logger.info(
        "Deleted document id=%s filename=%s",
        stored_document.id,
        stored_document.filename,
    )
