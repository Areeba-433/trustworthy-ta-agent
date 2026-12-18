"""
process_resource() - M2: turn one uploaded course file into chunks (and, later, vectors).

    UPLOADED --(claimed)--> PROCESSING --> READY   chunk_count set; status_message = the loader's warnings, if any
                                       \\-> FAILED  status_message = the loader's message for the teacher

A FAILED (or never processed UPLOADED) file can be claimed again: the teacher's "try again" route. A file left
PROCESSING by a server restart is set to FAILED at the next start (reset_interrupted), so it can be retried.

It runs after the upload request has answered (FastAPI background task), so the teacher never waits for
Docling. The status change from UPLOADED (or FAILED, to try again) to PROCESSING is one UPDATE, so the same
file is never processed twice at once, and delete() refuses a file while it is PROCESSING.

Every message the teacher sees comes from app/ingestion/messages.py through the pipeline: a broken, empty
or password-protected file says so in plain words. Anything unexpected becomes messages.INTERNAL and is
logged, never raised: there is no request left to answer.

index: the embedding step (M2 step 2) plugs in here: it gets the ChunkedDocument and stores its vectors
(app.rag.store.index_chunks). Without it, a READY file is chunked but not yet searchable.
"""

import logging
from collections.abc import Callable, Sequence
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.ingestion import messages
from app.ingestion.contract import ChunkedDocument
from app.ingestion.pipeline import process
from app.models.course_resource import CourseResource, ResourceStatus
from app.services.file_storage import FileStorage, LocalFileStorage

logger = logging.getLogger(__name__)

Indexer = Callable[[ChunkedDocument], object]
_MESSAGE_MAX = 2000                     # characters: status_message is shown to the teacher, not a log
_CLAIMABLE = (ResourceStatus.UPLOADED, ResourceStatus.FAILED)


def process_resource(
    resource_id: UUID,
    session_factory: Callable[[], Session] = SessionLocal,
    storage: Optional[FileStorage] = None,
    run=process,
    index: Optional[Indexer] = None,
) -> Optional[ResourceStatus]:
    """Process one uploaded file and record the outcome. Returns the new status, or None when the file was not
    claimed (deleted, already processing or already ready)."""
    storage = storage or LocalFileStorage(settings.UPLOADS_DIR)
    db = session_factory()
    try:
        claimed = (
            db.query(CourseResource)
            .filter(CourseResource.id == resource_id, CourseResource.status.in_(_CLAIMABLE))
            .update(
                {
                    CourseResource.status: ResourceStatus.PROCESSING,
                    CourseResource.status_message: None,
                    CourseResource.chunk_count: None,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        if not claimed:
            logger.info("resource %s not processed: deleted, already processing or already ready", resource_id)
            return None

        resource = db.get(CourseResource, resource_id)
        status, message, chunk_count = _outcome(resource, storage, run, index)
        resource.status, resource.status_message, resource.chunk_count = status, message, chunk_count
        db.commit()
        logger.info("resource processed: resource=%s status=%s chunks=%s", resource_id, status.value, chunk_count)
        return status
    except Exception:
        db.rollback()
        logger.exception("processing failed outside the pipeline: resource=%s", resource_id)
        return _mark_failed(db, resource_id)
    finally:
        db.close()


def reset_interrupted(session_factory: Callable[[], Session] = SessionLocal) -> int:
    """At server start: no job survives a restart, so a file still PROCESSING was interrupted. It becomes FAILED,
    with a message telling the teacher to try again. Returns how many; never raises (the server must start)."""
    db = session_factory()
    try:
        count = (
            db.query(CourseResource)
            .filter(CourseResource.status == ResourceStatus.PROCESSING)
            .update(
                {CourseResource.status: ResourceStatus.FAILED, CourseResource.status_message: messages.INTERRUPTED},
                synchronize_session=False,
            )
        )
        db.commit()
        if count:
            logger.warning("%d resource(s) were interrupted by a restart and set to FAILED", count)
        return count
    except Exception:
        db.rollback()
        logger.exception("could not reset interrupted resources")
        return 0
    finally:
        db.close()


def _outcome(resource: CourseResource, storage: FileStorage, run, index: Optional[Indexer]):
    """(status, status_message, chunk_count) for one claimed file."""
    try:
        path = storage.local_path(resource.storage_key)
        result = run(path, str(resource.id), str(resource.course_id))
    except Exception:
        logger.exception("pipeline crashed: resource=%s", resource.id)
        return ResourceStatus.FAILED, messages.INTERNAL, None

    if result.chunked is None:                  # refused (broken, empty, password ...) or chunking failed
        return ResourceStatus.FAILED, _message(result.warnings) or messages.INTERNAL, None

    if index is not None:
        try:
            index(result.chunked)
        except Exception:
            logger.exception("indexing failed: resource=%s", resource.id)
            return ResourceStatus.FAILED, messages.INTERNAL, None

    return ResourceStatus.READY, _message(result.warnings), len(result.chunked.chunks)


def _message(warnings: Sequence[str]) -> Optional[str]:
    """The loader's messages for the teacher, each once, in order; None when there are none."""
    text = " ".join(dict.fromkeys(w.strip() for w in warnings if w and w.strip()))
    return text[:_MESSAGE_MAX] or None


def _mark_failed(db: Session, resource_id: UUID) -> Optional[ResourceStatus]:
    """Something failed after the file was claimed: never leave it stuck in PROCESSING."""
    try:
        resource = db.get(CourseResource, resource_id)
        if resource is None:
            return None
        resource.status, resource.status_message, resource.chunk_count = (
            ResourceStatus.FAILED, messages.INTERNAL, None)
        db.commit()
        return ResourceStatus.FAILED
    except Exception:
        db.rollback()
        logger.exception("could not mark resource %s as failed", resource_id)
        return None
