"""
process_resource() - M2: turn one uploaded course file into chunks and, through an indexer, vectors.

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

index: the embedding step (M2 step 2) plugs in here: it gets the ChunkedDocument and stores its vectors.
process_and_index() - what the upload and try-again routes run - passes index_chunks (bge-m3 + ChromaDB, one
collection per course) and lets one file through at a time. Called without an indexer, a READY file is chunked
but not searchable.

The pipeline reads a copy of the stored file under the teacher's own file name: the pipeline takes the document's
title (the first entry of every heading path, so of every citation) from the file name, and the stored copy is
called "original.pdf".
"""

import logging
import shutil
import tempfile
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.ingestion import messages
from app.ingestion.contract import ChunkedDocument
from app.ingestion.pipeline import process
from app.models.course_resource import CourseResource, ResourceStatus
from app.retrieval import index as search_index
from app.retrieval.embedder import get_embedder
from app.services.file_storage import FileStorage, LocalFileStorage

logger = logging.getLogger(__name__)

Indexer = Callable[[ChunkedDocument], object]
_MESSAGE_MAX = 2000                     # characters: status_message is shown to the teacher, not a log
_CLAIMABLE = (ResourceStatus.UPLOADED, ResourceStatus.FAILED)
_ONE_AT_A_TIME = threading.Lock()       # Docling and bge-m3 each need a lot of memory: never two files at once


def index_chunks(chunked: ChunkedDocument) -> None:
    """M2 step 2: the chunks' vectors go into the course's search collection (bge-m3 + ChromaDB)."""
    search_index.add_document(chunked, get_embedder())


def process_and_index(
    resource_id: UUID,
    session_factory: Callable[[], Session] = SessionLocal,
    storage: Optional[FileStorage] = None,
) -> Optional[ResourceStatus]:
    """What the upload and try-again routes run: process the file, then index it; one file at a time."""
    with _ONE_AT_A_TIME:
        return process_resource(resource_id, session_factory, storage, run=process, index=index_chunks)


def forget_resource(course_id: UUID, resource_id: UUID) -> None:
    """A deleted file's chunks leave the search index too, so no quiz or answer can cite it again. Never raises."""
    try:
        search_index.remove_document(str(course_id), str(resource_id))
    except Exception:
        logger.exception("could not remove resource %s from the search index", resource_id)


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
        source = storage.local_path(resource.storage_key)
        with tempfile.TemporaryDirectory(prefix="tta-", ignore_cleanup_errors=True) as work:
            named = Path(work) / Path(resource.original_name).name      # the teacher's name, never a path
            shutil.copyfile(source, named)
            result = run(named, str(resource.id), str(resource.course_id))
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
