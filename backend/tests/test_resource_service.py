import io
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import Base
from app.models.course import Course
from app.models.course_resource import CourseResource, ResourceFileType, ResourceStatus
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.schemas.course import CourseCreate
from app.services.course_service import CourseNotFoundError, CourseService
from app.services.enrollment_service import NotEnrolledError
from app.services.file_storage import LocalFileStorage
from app.services.resource_service import (
    DuplicateResourceError,
    EmptyFileError,
    FileTooLargeError,
    ResourceBusyError,
    ResourceNotFoundError,
    ResourceService,
    UnsupportedFileTypeError,
)

TEACHER_A = uuid.uuid4()
TEACHER_B = uuid.uuid4()
STUDENT = uuid.uuid4()


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(
        engine,
        tables=[
            Course.__table__,
            TeachingAssistant.__table__,
            Enrollment.__table__,
            CourseResource.__table__,
        ],
    )
    session = sessionmaker(bind=engine)()
    yield session
    session.close()


@pytest.fixture
def storage(tmp_path):
    return LocalFileStorage(tmp_path / "uploads")


@pytest.fixture
def course(db):
    return CourseService(db).create_course(TEACHER_A, CourseCreate(name="OOP", code="CS-201"))


def upload(db, storage, course, name="notes.pdf", data=b"%PDF-1.4 lecture"):
    return ResourceService(db, storage).upload(TEACHER_A, course.id, name, io.BytesIO(data))


def test_upload_stores_file_and_row(db, storage, course):
    resource = upload(db, storage, course)
    assert resource.status == ResourceStatus.UPLOADED
    assert resource.file_type == ResourceFileType.PDF
    assert resource.original_name == "notes.pdf"
    assert resource.size_bytes == len(b"%PDF-1.4 lecture")
    assert resource.uploaded_by == TEACHER_A
    assert resource.storage_key == f"courses/{course.id}/resources/{resource.id}/original.pdf"
    assert storage.exists(resource.storage_key)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("slides.PPTX", ResourceFileType.PPTX),
        ("lab.docx", ResourceFileType.DOCX),
        ("stack.cpp", ResourceFileType.CODE),
        ("readme.md", ResourceFileType.TEXT),
        ("lecture.mp3", ResourceFileType.AUDIO),
    ],
)
def test_file_type_follows_extension(db, storage, course, name, expected):
    assert upload(db, storage, course, name=name, data=name.encode()).file_type == expected


def test_folder_part_of_the_name_is_dropped(db, storage, course):
    resource = upload(db, storage, course, name="C:\\Users\\me\\..\\notes.pdf")
    assert resource.original_name == "notes.pdf"


def test_unsupported_type_is_refused_and_nothing_stored(db, storage, course):
    with pytest.raises(UnsupportedFileTypeError):
        upload(db, storage, course, name="photo.png")
    assert db.query(CourseResource).count() == 0
    assert not storage.root.exists() or not any(storage.root.rglob("*.*"))


def test_empty_file_is_refused(db, storage, course):
    with pytest.raises(EmptyFileError):
        upload(db, storage, course, data=b"")
    assert db.query(CourseResource).count() == 0
    assert not any(storage.root.rglob("original*"))


def test_too_large_file_is_refused(db, storage, course, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_MAX_FILE_MB", 0)
    with pytest.raises(FileTooLargeError):
        upload(db, storage, course, data=b"x")
    assert db.query(CourseResource).count() == 0
    assert not any(storage.root.rglob("original*"))


def test_same_file_twice_in_one_course_is_refused(db, storage, course):
    upload(db, storage, course)
    with pytest.raises(DuplicateResourceError):
        upload(db, storage, course, name="copy.pdf")
    assert db.query(CourseResource).count() == 1
    assert len(list(storage.root.rglob("original*"))) == 1


def test_same_file_in_another_course_is_allowed(db, storage, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA"))
    upload(db, storage, course)
    upload(db, storage, other)
    assert db.query(CourseResource).count() == 2


def test_other_teacher_cannot_upload_list_or_delete(db, storage, course):
    resource = upload(db, storage, course)
    service = ResourceService(db, storage)
    with pytest.raises(CourseNotFoundError):
        service.upload(TEACHER_B, course.id, "x.pdf", io.BytesIO(b"abc"))
    with pytest.raises(CourseNotFoundError):
        service.list_for_teacher(TEACHER_B, course.id)
    with pytest.raises(CourseNotFoundError):
        service.delete(TEACHER_B, course.id, resource.id)
    assert storage.exists(resource.storage_key)


def test_deleted_course_hides_its_resources(db, storage, course):
    upload(db, storage, course)
    CourseService(db).delete_course(TEACHER_A, course.id)
    with pytest.raises(CourseNotFoundError):
        ResourceService(db, storage).list_for_teacher(TEACHER_A, course.id)


def test_list_and_get_only_this_course(db, storage, course):
    other = CourseService(db).create_course(TEACHER_A, CourseCreate(name="DSA"))
    a = upload(db, storage, course, name="a.pdf", data=b"a")
    upload(db, storage, other, name="b.pdf", data=b"b")
    service = ResourceService(db, storage)
    assert [r.id for r in service.list_for_teacher(TEACHER_A, course.id)] == [a.id]
    assert service.get_for_teacher(TEACHER_A, course.id, a.id).id == a.id
    with pytest.raises(ResourceNotFoundError):
        service.get_for_teacher(TEACHER_A, other.id, a.id)


def test_delete_removes_row_file_and_ingestion_folder(db, storage, course, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_DATA_DIR", str(tmp_path / "ingestion"))
    resource = upload(db, storage, course)
    ingestion_folder = tmp_path / "ingestion" / str(resource.id)
    ingestion_folder.mkdir(parents=True)
    (ingestion_folder / "chunks.json").write_text("[]")

    ResourceService(db, storage).delete(TEACHER_A, course.id, resource.id)

    assert db.query(CourseResource).count() == 0
    assert not storage.exists(resource.storage_key)
    assert not ingestion_folder.exists()


def test_resource_being_processed_cannot_be_deleted(db, storage, course):
    resource = upload(db, storage, course)
    resource.status = ResourceStatus.PROCESSING
    db.commit()
    with pytest.raises(ResourceBusyError):
        ResourceService(db, storage).delete(TEACHER_A, course.id, resource.id)
    assert db.query(CourseResource).count() == 1


def test_student_sees_only_ready_files_of_enrolled_course(db, storage, course):
    ready = upload(db, storage, course, name="ready.pdf", data=b"ready")
    upload(db, storage, course, name="new.pdf", data=b"new")
    ready.status = ResourceStatus.READY
    db.add(Enrollment(course_id=course.id, student_id=STUDENT))
    db.commit()
    service = ResourceService(db, storage)
    assert [r.id for r in service.list_for_student(STUDENT, course.id)] == [ready.id]
    with pytest.raises(NotEnrolledError):
        service.list_for_student(uuid.uuid4(), course.id)

def test_audio_has_its_own_larger_limit(db, storage, course, monkeypatch):
    monkeypatch.setattr(settings, "INGESTION_MAX_FILE_MB", 0)
    monkeypatch.setattr(settings, "AUDIO_MAX_FILE_MB", 1)
    audio = upload(db, storage, course, name="lecture.mp3", data=b"x" * 1000)
    assert audio.file_type == ResourceFileType.AUDIO
    with pytest.raises(FileTooLargeError) as error:
        upload(db, storage, course, name="notes.pdf", data=b"y" * 1000)
    assert error.value.limit_mb == 0


def test_audio_over_its_limit_is_refused(db, storage, course, monkeypatch):
    monkeypatch.setattr(settings, "AUDIO_MAX_FILE_MB", 0)
    with pytest.raises(FileTooLargeError) as error:
        upload(db, storage, course, name="lecture.wav", data=b"x")
    assert error.value.limit_mb == 0
    assert db.query(CourseResource).count() == 0