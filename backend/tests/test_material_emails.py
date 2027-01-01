"""Students are emailed about new material only when the teacher asks and the file is READY.
A fake sender stands in for SMTP; the routes use a fake service."""
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base, get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.models.course import Course
from app.models.course_resource import CourseResource, ResourceFileType, ResourceStatus
from app.models.enrollment import Enrollment
from app.models.teaching_assistant import TeachingAssistant
from app.models.user import User, UserRole
from app.schemas.course import CourseCreate
from app.services.course_service import CourseService
from app.services.email_service import send_material_email
from app.services.material_emails import send_material_emails

TEACHER = uuid.uuid4()


# ---------------------------------------------------------------------------
# The background job
# ---------------------------------------------------------------------------

@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[
        User.__table__, Course.__table__, TeachingAssistant.__table__,
        Enrollment.__table__, CourseResource.__table__,
    ])
    return sessionmaker(bind=engine)


def setup(sessions, status=ResourceStatus.READY, students=("ali", "sara")):
    """A course with enrolled students and one uploaded file in the given status."""
    db = sessions()
    course = CourseService(db).create_course(TEACHER, CourseCreate(name="OOP", code="CS-201"))
    for name in students:
        user = User(username=name, email=f"{name}@example.com", password_hash="x",
                    role=UserRole.STUDENT, is_active=True, is_verified=True)
        db.add(user)
        db.flush()
        db.add(Enrollment(course_id=course.id, student_id=user.id))
    resource = CourseResource(course_id=course.id, uploaded_by=TEACHER, original_name="Lecture 5.pdf",
                              file_type=ResourceFileType.PDF, size_bytes=10, sha256="a" * 64,
                              storage_key="k", status=status)
    db.add(resource)
    db.commit()
    ids = resource.id, course.id
    db.close()
    return ids


def test_a_ready_file_is_emailed_to_every_student(sessions):
    resource_id, course_id = setup(sessions)
    calls = []
    assert send_material_emails(resource_id, sessions, send=lambda *a: calls.append(a) or True) == (2, 0)
    assert [c[0] for c in calls] == ["ali@example.com", "sara@example.com"]
    to, course, file_name, url = calls[0]
    assert (course, file_name) == ("OOP (CS-201)", "Lecture 5.pdf")
    assert url.endswith(f"/courses/{course_id}")


@pytest.mark.parametrize("status", [ResourceStatus.FAILED, ResourceStatus.PROCESSING, ResourceStatus.UPLOADED])
def test_a_file_that_is_not_ready_sends_nothing(sessions, status):
    resource_id, _ = setup(sessions, status=status)
    calls = []
    assert send_material_emails(resource_id, sessions, send=lambda *a: calls.append(a) or True) == (0, 0)
    assert calls == []


def test_a_deleted_file_sends_nothing(sessions):
    assert send_material_emails(uuid.uuid4(), sessions, send=lambda *a: True) == (0, 0)


def test_failed_emails_are_counted_and_do_not_stop_the_others(sessions):
    resource_id, _ = setup(sessions, students=("ali", "bilal", "sara"))

    def send(to, *rest):
        if to.startswith("ali"):
            return False
        if to.startswith("bilal"):
            raise ConnectionError("down")
        return True

    assert send_material_emails(resource_id, sessions, send=send) == (1, 2)


def test_the_email_escapes_names_and_keeps_the_subject_on_one_line():
    with patch("app.services.email_service.send_email", return_value=True) as fake:
        assert send_material_email("ali@example.com", "OOP <b>", "notes\r\nBcc: x@evil.com.pdf",
                                   "http://localhost:5173/courses/1") is True
    to, subject, html = fake.call_args.args
    assert "\n" not in subject and "\r" not in subject
    assert subject == "[OOP <b>] New material: notes Bcc: x@evil.com.pdf"
    assert "OOP &lt;b&gt;" in html and "<b>" not in html
    assert 'href="http://localhost:5173/courses/1"' in html


# ---------------------------------------------------------------------------
# The routes queue the job only when asked, after processing
# ---------------------------------------------------------------------------

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})
COURSE_ID = uuid.uuid4()
PDF = {"file": ("notes.pdf", b"%PDF-1.4 lecture", "application/pdf")}
MOD = "app.api.v1.resources"


def fake_resource(status=ResourceStatus.UPLOADED):
    now = datetime.now(timezone.utc)
    return SimpleNamespace(id=uuid.uuid4(), course_id=COURSE_ID, original_name="notes.pdf",
                           file_type=ResourceFileType.PDF, size_bytes=16, status=status,
                           status_message=None, chunk_count=None, storage_key="k",
                           created_at=now, updated_at=now)


@pytest.fixture
def as_teacher():
    user = MagicMock()
    user.id = TEACHER
    user.role.name = "TEACHER"
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_db] = lambda: MagicMock()
    yield
    app.dependency_overrides = {}


def test_upload_with_notify_emails_after_processing(as_teacher):
    resource = fake_resource()
    order = []
    with patch(f"{MOD}.ResourceService") as svc, \
            patch(f"{MOD}.process_and_index", side_effect=lambda rid: order.append(("process", rid))), \
            patch(f"{MOD}.send_material_emails", side_effect=lambda rid: order.append(("email", rid))):
        svc.return_value.upload.return_value = resource
        res = client.post(f"/api/v1/courses/{COURSE_ID}/resources", files=PDF, data={"notify_students": "true"})
    assert res.status_code == 201
    assert res.json()["data"]["students_will_be_notified"] is True
    assert order == [("process", resource.id), ("email", resource.id)]       # emails only after processing


def test_upload_without_notify_sends_no_email(as_teacher):
    with patch(f"{MOD}.ResourceService") as svc, patch(f"{MOD}.process_and_index") as process, \
            patch(f"{MOD}.send_material_emails") as send:
        svc.return_value.upload.return_value = fake_resource()
        res = client.post(f"/api/v1/courses/{COURSE_ID}/resources", files=PDF)
    assert res.status_code == 201
    assert res.json()["data"]["students_will_be_notified"] is False
    process.assert_called_once()
    send.assert_not_called()


def test_retry_with_notify_emails_after_processing(as_teacher):
    resource = fake_resource(status=ResourceStatus.FAILED)
    with patch(f"{MOD}.ResourceService") as svc, patch(f"{MOD}.process_and_index") as process, \
            patch(f"{MOD}.send_material_emails") as send:
        svc.return_value.check_retry.return_value = resource
        res = client.post(f"/api/v1/courses/{COURSE_ID}/resources/{resource.id}/process",
                          params={"notify_students": "true"})
    assert res.status_code == 202
    process.assert_called_once_with(resource.id)
    send.assert_called_once_with(resource.id)


def test_retry_without_notify_sends_no_email(as_teacher):
    resource = fake_resource(status=ResourceStatus.FAILED)
    with patch(f"{MOD}.ResourceService") as svc, patch(f"{MOD}.process_and_index"), \
            patch(f"{MOD}.send_material_emails") as send:
        svc.return_value.check_retry.return_value = resource
        assert client.post(f"/api/v1/courses/{COURSE_ID}/resources/{resource.id}/process").status_code == 202
    send.assert_not_called()
