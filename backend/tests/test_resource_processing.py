"""M2: process_resource() takes an uploaded file from UPLOADED to READY or FAILED. A fake pipeline stands in for
Docling, so these run in seconds; the real pipeline is tested in tests/ingestion."""
import io
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.ingestion import messages
from app.models.course import Course
from app.models.course_resource import CourseResource, ResourceStatus
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.schemas.course import CourseCreate
from app.services.course_service import CourseService
from app.services.file_storage import LocalFileStorage
from app.services import resource_processing
from app.services.resource_processing import forget_resource, process_and_index, process_resource, reset_interrupted
from app.services.resource_service import ResourceNotRetryableError, ResourceService

TEACHER = uuid.uuid4()


@pytest.fixture
def sessions():
    """One in-memory database every session shares, like the real one the background task opens."""
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[Course.__table__, TeachingAssistant.__table__,
                                             Enrollment.__table__, CourseResource.__table__])
    return sessionmaker(bind=engine)


@pytest.fixture
def storage(tmp_path):
    return LocalFileStorage(tmp_path / "uploads")


@pytest.fixture
def uploaded(sessions, storage):
    """A PDF a teacher has just uploaded: status UPLOADED."""
    db = sessions()
    course = CourseService(db).create_course(TEACHER, CourseCreate(name="OOP", code="CS-201"))
    resource = ResourceService(db, storage).upload(TEACHER, course.id, "notes.pdf", io.BytesIO(b"%PDF-1.4 x"))
    resource_id = resource.id
    db.close()
    return resource_id


def fake_run(chunks=3, warnings=(), calls=None):
    """Stands in for app.ingestion.pipeline.process: chunks=None means the file was refused."""
    def run(path, resource_id, course_id):
        if calls is not None:
            calls.append((path, resource_id, course_id, path.read_bytes()))
        chunked = None if chunks is None else SimpleNamespace(chunks=list(range(chunks)))
        return SimpleNamespace(chunked=chunked, warnings=list(warnings))
    return run


def row(sessions, resource_id):
    db = sessions()
    resource = db.get(CourseResource, resource_id)
    out = (resource.status, resource.status_message, resource.chunk_count) if resource else None
    db.close()
    return out


def test_a_file_that_chunks_becomes_ready_with_its_chunk_count(sessions, storage, uploaded):
    calls = []
    status = process_resource(uploaded, sessions, storage, run=fake_run(chunks=12, calls=calls))
    assert status == ResourceStatus.READY
    assert row(sessions, uploaded) == (ResourceStatus.READY, None, 12)
    path, resource_id, _, data = calls[0]
    assert data == b"%PDF-1.4 x"                                  # the pipeline reads the stored file ...
    assert path.name == "notes.pdf"                               # ... under the teacher's name: the citation title
    assert resource_id == str(uploaded)


def test_a_degraded_file_is_ready_and_keeps_the_loaders_message(sessions, storage, uploaded):
    warning = messages.old_equations(1)
    process_resource(uploaded, sessions, storage, run=fake_run(chunks=4, warnings=[warning, warning]))
    assert row(sessions, uploaded) == (ResourceStatus.READY, warning, 4)    # each message once


def test_a_refused_file_fails_with_the_loaders_message_for_the_teacher(sessions, storage, uploaded):
    status = process_resource(uploaded, sessions, storage, run=fake_run(chunks=None, warnings=[messages.UNREADABLE]))
    assert status == ResourceStatus.FAILED
    assert row(sessions, uploaded) == (ResourceStatus.FAILED, messages.UNREADABLE, None)


def test_a_crash_in_the_pipeline_fails_the_file_and_never_raises(sessions, storage, uploaded):
    def crash(*args):
        raise RuntimeError("Docling broke")
    assert process_resource(uploaded, sessions, storage, run=crash) == ResourceStatus.FAILED
    assert row(sessions, uploaded) == (ResourceStatus.FAILED, messages.INTERNAL, None)


def test_the_chunks_are_handed_to_the_indexer(sessions, storage, uploaded):
    indexed = []
    process_resource(uploaded, sessions, storage, run=fake_run(chunks=5), index=indexed.append)
    assert len(indexed) == 1 and len(indexed[0].chunks) == 5
    assert row(sessions, uploaded)[0] == ResourceStatus.READY


def test_a_failed_indexer_fails_the_file(sessions, storage, uploaded):
    def broken(chunked):
        raise ConnectionError("ChromaDB is down")
    process_resource(uploaded, sessions, storage, run=fake_run(), index=broken)
    assert row(sessions, uploaded) == (ResourceStatus.FAILED, messages.INTERNAL, None)


def test_a_failed_file_can_be_processed_again(sessions, storage, uploaded):
    process_resource(uploaded, sessions, storage, run=fake_run(chunks=None, warnings=[messages.UNREADABLE]))
    assert process_resource(uploaded, sessions, storage, run=fake_run(chunks=2)) == ResourceStatus.READY
    assert row(sessions, uploaded) == (ResourceStatus.READY, None, 2)     # the old message is cleared


@pytest.mark.parametrize("status", [ResourceStatus.PROCESSING, ResourceStatus.READY])
def test_a_file_already_processing_or_ready_is_not_processed_again(sessions, storage, uploaded, status):
    db = sessions()
    db.get(CourseResource, uploaded).status = status
    db.commit()
    db.close()
    calls = []
    assert process_resource(uploaded, sessions, storage, run=fake_run(calls=calls)) is None
    assert calls == [] and row(sessions, uploaded)[0] == status


def test_a_file_deleted_before_processing_is_skipped(sessions, storage, uploaded):
    db = sessions()
    resource = db.get(CourseResource, uploaded)
    ResourceService(db, storage).delete(TEACHER, resource.course_id, uploaded)
    db.close()
    calls = []
    assert process_resource(uploaded, sessions, storage, run=fake_run(calls=calls)) is None
    assert calls == [] and row(sessions, uploaded) is None


def set_status(sessions, resource_id, status):
    db = sessions()
    db.get(CourseResource, resource_id).status = status
    db.commit()
    db.close()


def test_a_file_left_processing_by_a_restart_becomes_failed_and_can_be_retried(sessions, storage, uploaded):
    set_status(sessions, uploaded, ResourceStatus.PROCESSING)
    assert reset_interrupted(sessions) == 1
    assert row(sessions, uploaded) == (ResourceStatus.FAILED, messages.INTERRUPTED, None)
    assert process_resource(uploaded, sessions, storage, run=fake_run(chunks=3)) == ResourceStatus.READY


def test_reset_leaves_other_files_alone(sessions, uploaded):
    assert reset_interrupted(sessions) == 0
    assert row(sessions, uploaded)[0] == ResourceStatus.UPLOADED


@pytest.mark.parametrize("status, allowed", [(ResourceStatus.FAILED, True), (ResourceStatus.UPLOADED, True),
                                             (ResourceStatus.PROCESSING, False), (ResourceStatus.READY, False)])
def test_only_a_failed_or_never_processed_file_can_be_retried(sessions, storage, uploaded, status, allowed):
    set_status(sessions, uploaded, status)
    db = sessions()
    course_id = db.get(CourseResource, uploaded).course_id
    service = ResourceService(db, storage)
    if allowed:
        assert service.check_retry(TEACHER, course_id, uploaded).id == uploaded
    else:
        with pytest.raises(ResourceNotRetryableError):
            service.check_retry(TEACHER, course_id, uploaded)
    db.close()


def test_the_routes_version_indexes_the_chunks_with_bge_m3(sessions, storage, uploaded, monkeypatch):
    indexed = []
    monkeypatch.setattr(resource_processing, "process", fake_run(chunks=7))
    monkeypatch.setattr(resource_processing, "get_embedder", lambda: "bge-m3")
    monkeypatch.setattr(resource_processing.search_index, "add_document",
                        lambda chunked, embedder: indexed.append((len(chunked.chunks), embedder)))
    assert process_and_index(uploaded, sessions, storage) == ResourceStatus.READY
    assert indexed == [(7, "bge-m3")]
    assert row(sessions, uploaded) == (ResourceStatus.READY, None, 7)


def test_forgetting_a_file_never_breaks_a_delete(monkeypatch):
    def broken(*args):
        raise RuntimeError("chroma is locked")

    monkeypatch.setattr(resource_processing.search_index, "remove_document", broken)
    forget_resource(uuid.uuid4(), uuid.uuid4())                   # logged, not raised
