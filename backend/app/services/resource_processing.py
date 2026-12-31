"""Processing an uploaded course file: ingestion (parse, clean, chunk), then the search index (bge-m3 + ChromaDB).

Runs after the upload has answered, as a FastAPI background task, one file at a time. The status moves
UPLOADED -> PROCESSING -> READY (chunk_count set) or FAILED (status_message says why, in the teacher's words).

A stand-in for the planned job queue (Celery + Redis): the same steps and statuses, but inside the web server's
process. A server restart while a file is processing leaves it PROCESSING; the teacher's page can start it again.
"""
import logging
import shutil
import tempfile
import threading
from pathlib import Path
from uuid import UUID

from app.core.config import settings
from app.core.database import SessionLocal
from app.ingestion import messages
from app.ingestion.pipeline import process
from app.models.course_resource import CourseResource, ResourceStatus
from app.retrieval import index
from app.retrieval.embedder import get_embedder

logger = logging.getLogger(__name__)
_ONE_AT_A_TIME = threading.Lock()      # Docling and bge-m3 each need a lot of memory: never two files at once


def process_resource(resource_id: UUID, session_factory=SessionLocal) -> None:
    """Never raises: whatever goes wrong ends as FAILED with a message, and in the log."""
    with _ONE_AT_A_TIME:
        db = session_factory()
        try:
            resource = db.get(CourseResource, resource_id)
            if resource is None:            # deleted while waiting for its turn
                return
            resource.status, resource.status_message, resource.chunk_count = ResourceStatus.PROCESSING, None, None
            db.commit()
            status, message, count = _run(resource)
            resource.status, resource.status_message, resource.chunk_count = status, message, count
            db.commit()
            logger.info("resource processed: resource=%s status=%s chunks=%s", resource_id, status.value, count)
        except Exception:
            logger.exception("processing failed: resource=%s", resource_id)
            db.rollback()
            _mark_failed(db, resource_id)
        finally:
            db.close()


def forget_resource(course_id: UUID, resource_id: UUID) -> None:
    """A deleted file's chunks leave the search index too, so no quiz or answer can cite it again."""
    try:
        index.remove_document(str(course_id), str(resource_id))
    except Exception:
        logger.exception("could not remove resource %s from the search index", resource_id)


def _run(resource: CourseResource) -> tuple[ResourceStatus, str | None, int | None]:
    source = Path(settings.UPLOADS_DIR).resolve() / resource.storage_key
    # The pipeline takes the document's title (the first entry of every heading path, so every citation) from the
    # file name, and the stored copy is called "original.pdf": process a copy under the teacher's own file name.
    with tempfile.TemporaryDirectory(prefix="tta-", ignore_cleanup_errors=True) as work:
        named = Path(work) / resource.original_name
        shutil.copyfile(source, named)
        result = process(named, str(resource.id), str(resource.course_id))
    if result.chunked is None:
        return ResourceStatus.FAILED, " ".join(result.warnings) or messages.INTERNAL, None
    index.add_document(result.chunked, get_embedder())
    return ResourceStatus.READY, " ".join(result.warnings) or None, len(result.chunked.chunks)


def _mark_failed(db, resource_id: UUID) -> None:
    try:
        resource = db.get(CourseResource, resource_id)
        if resource is not None:
            resource.status, resource.status_message = ResourceStatus.FAILED, messages.INTERNAL
            db.commit()
    except Exception:
        logger.exception("could not mark resource %s as failed", resource_id)
        db.rollback()
