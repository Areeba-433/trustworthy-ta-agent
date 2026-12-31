"""Processing an uploaded file: the status it ends in, the chunk count, the teacher's message, and the file name the
pipeline sees (it becomes the title in every citation). Ingestion and the index are stand-ins here."""
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.core.config import settings
from app.ingestion import messages
from app.models.course_resource import ResourceStatus
from app.services import resource_processing


@pytest.fixture
def stored(tmp_path, monkeypatch):
    """A stored upload, as the upload route leaves it, and a session that returns its row."""
    monkeypatch.setattr(settings, "UPLOADS_DIR", str(tmp_path / "uploads"))
    resource = SimpleNamespace(id=uuid.uuid4(), course_id=uuid.uuid4(), original_name="OOP Notes.pdf",
                               storage_key="courses/c/resources/r/original.pdf", status=ResourceStatus.UPLOADED,
                               status_message=None, chunk_count=None)
    path = tmp_path / "uploads" / resource.storage_key
    path.parent.mkdir(parents=True)
    path.write_bytes(b"%PDF-1.4 lecture")
    db = MagicMock()
    db.get.return_value = resource
    statuses = []
    db.commit.side_effect = lambda: statuses.append(resource.status)
    return resource, db, statuses


def test_a_file_that_reads_well_ends_ready_with_its_chunk_count(stored, monkeypatch):
    resource, db, statuses = stored
    seen = {}

    def fake_process(path, resource_id, course_id):
        seen.update(name=Path(path).name, data=Path(path).read_bytes(), ids=(resource_id, course_id))
        return SimpleNamespace(chunked=SimpleNamespace(chunks=[1, 2, 3]), warnings=[])

    indexed = []
    monkeypatch.setattr(resource_processing, "process", fake_process)
    monkeypatch.setattr(resource_processing.index, "add_document", lambda chunked, embedder: indexed.append(chunked))
    monkeypatch.setattr(resource_processing, "get_embedder", lambda: "bge-m3")
    resource_processing.process_resource(resource.id, session_factory=lambda: db)
    assert statuses == [ResourceStatus.PROCESSING, ResourceStatus.READY]
    assert (resource.chunk_count, resource.status_message) == (3, None)
    assert seen == {"name": "OOP Notes.pdf", "data": b"%PDF-1.4 lecture",
                    "ids": (str(resource.id), str(resource.course_id))}
    assert len(indexed) == 1 and db.close.called


def test_warnings_of_a_degraded_file_are_kept_for_the_teacher(stored, monkeypatch):
    resource, db, _ = stored
    monkeypatch.setattr(resource_processing, "process", lambda *a: SimpleNamespace(
        chunked=SimpleNamespace(chunks=[1]), warnings=["Pages 29, 34 have no readable text."]))
    monkeypatch.setattr(resource_processing.index, "add_document", lambda *a: None)
    monkeypatch.setattr(resource_processing, "get_embedder", lambda: None)
    resource_processing.process_resource(resource.id, session_factory=lambda: db)
    assert (resource.status, resource.status_message) == (ResourceStatus.READY, "Pages 29, 34 have no readable text.")


def test_a_file_that_cannot_be_read_ends_failed_with_the_reason(stored, monkeypatch):
    resource, db, _ = stored
    monkeypatch.setattr(resource_processing, "process", lambda *a: SimpleNamespace(
        chunked=None, warnings=[messages.DRAWN_TEXT_PDF]))
    resource_processing.process_resource(resource.id, session_factory=lambda: db)
    assert (resource.status, resource.status_message, resource.chunk_count) == (
        ResourceStatus.FAILED, messages.DRAWN_TEXT_PDF, None)


def test_a_crash_ends_failed_and_never_reaches_the_server(stored, monkeypatch):
    resource, db, _ = stored

    def broken(*args):
        raise RuntimeError("docling crashed")

    monkeypatch.setattr(resource_processing, "process", broken)
    resource_processing.process_resource(resource.id, session_factory=lambda: db)
    assert (resource.status, resource.status_message) == (ResourceStatus.FAILED, messages.INTERNAL)
    assert db.rollback.called and db.close.called


def test_a_file_deleted_before_its_turn_is_skipped(stored, monkeypatch):
    resource, db, statuses = stored
    db.get.return_value = None
    monkeypatch.setattr(resource_processing, "process", lambda *a: pytest.fail("must not run"))
    resource_processing.process_resource(resource.id, session_factory=lambda: db)
    assert statuses == []


def test_forgetting_a_file_never_breaks_a_delete(monkeypatch):
    def broken(*args):
        raise RuntimeError("chroma is locked")

    monkeypatch.setattr(resource_processing.index, "remove_document", broken)
    resource_processing.forget_resource(uuid.uuid4(), uuid.uuid4())       # logged, not raised
