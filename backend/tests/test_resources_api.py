import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.models.course_resource import ResourceFileType, ResourceStatus
from app.services.course_service import CourseNotFoundError
from app.services.enrollment_service import NotEnrolledError
from app.services.resource_service import (
    DuplicateResourceError,
    EmptyFileError,
    FileTooLargeError,
    ResourceBusyError,
    ResourceNotFoundError,
    ResourceNotRetryableError,
    UnsupportedFileTypeError,
)

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})

USER_ID = uuid.uuid4()
COURSE_ID = uuid.uuid4()
PDF = {"file": ("notes.pdf", b"%PDF-1.4 lecture", "application/pdf")}


def fake_resource(**overrides):
    now = datetime.now(timezone.utc)
    data = dict(
        id=uuid.uuid4(),
        course_id=COURSE_ID,
        original_name="notes.pdf",
        file_type=ResourceFileType.PDF,
        size_bytes=16,
        status=ResourceStatus.UPLOADED,
        status_message=None,
        chunk_count=None,
        storage_key="courses/x/resources/y/original.pdf",
        created_at=now,
        updated_at=now,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def _user(role):
    user = MagicMock()
    user.id = USER_ID
    user.role.name = role
    return user


@pytest.fixture
def as_teacher():
    app.dependency_overrides[get_current_user] = lambda: _user("TEACHER")
    app.dependency_overrides[get_db] = lambda: MagicMock()
    yield
    app.dependency_overrides = {}


@pytest.fixture
def as_student():
    app.dependency_overrides[get_current_user] = lambda: _user("STUDENT")
    app.dependency_overrides[get_db] = lambda: MagicMock()
    yield
    app.dependency_overrides = {}


def url(*parts):
    return "/api/v1/courses/" + "/".join(str(p) for p in parts)


def test_routes_are_registered():
    assert client.get(url(COURSE_ID, "resources")).status_code != 404
    assert client.get(url("enrolled", COURSE_ID, "resources")).status_code != 404


def test_unauthenticated_gets_401():
    assert client.get(url(COURSE_ID, "resources")).status_code == 401


def test_student_cannot_upload(as_student):
    assert client.post(url(COURSE_ID, "resources"), files=PDF).status_code == 403


def test_teacher_uploads_file(as_teacher):
    resource = fake_resource()
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.process_and_index") as process:
        svc.return_value.upload.return_value = resource
        res = client.post(url(COURSE_ID, "resources"), files=PDF)
    process.assert_called_once_with(resource.id)       # M2: processed after the answer
    assert res.status_code == 201
    body = res.json()
    assert body["success"] is True
    resource = body["data"]["resource"]
    assert resource["original_name"] == "notes.pdf"
    assert resource["file_type"] == "PDF"
    assert resource["status"] == "UPLOADED"
    assert "storage_key" not in resource
    args = svc.return_value.upload.call_args.args
    assert args[0] == USER_ID and args[1] == COURSE_ID and args[2] == "notes.pdf"


def test_upload_without_file_is_422(as_teacher):
    assert client.post(url(COURSE_ID, "resources")).status_code == 422


@pytest.mark.parametrize(
    "error, status_code, code",
    [
        (CourseNotFoundError(), 404, "COURSE_NOT_FOUND"),
        (UnsupportedFileTypeError(), 400, "UNSUPPORTED_FILE_TYPE"),
        (EmptyFileError(), 400, "EMPTY_FILE"),
        (FileTooLargeError(50), 413, "FILE_TOO_LARGE"),
        (DuplicateResourceError(), 409, "DUPLICATE_RESOURCE"),
    ],
)
def test_upload_errors(as_teacher, error, status_code, code):
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.process_and_index") as process:
        svc.return_value.upload.side_effect = error
        res = client.post(url(COURSE_ID, "resources"), files=PDF)
    process.assert_not_called()                          # nothing stored, nothing to process
    assert res.status_code == status_code
    assert res.json()["detail"]["error"]["code"] == code


def test_teacher_lists_resources(as_teacher):
    with patch("app.api.v1.resources.ResourceService") as svc:
        svc.return_value.list_for_teacher.return_value = [fake_resource(), fake_resource()]
        res = client.get(url(COURSE_ID, "resources"))
    assert res.status_code == 200
    assert len(res.json()["data"]["resources"]) == 2


def test_get_missing_resource_is_404(as_teacher):
    with patch("app.api.v1.resources.ResourceService") as svc:
        svc.return_value.get_for_teacher.side_effect = ResourceNotFoundError()
        res = client.get(url(COURSE_ID, "resources", uuid.uuid4()))
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_teacher_deletes_resource(as_teacher):
    resource_id = uuid.uuid4()
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.forget_resource") as forget:
        res = client.delete(url(COURSE_ID, "resources", resource_id))
    assert res.status_code == 200
    assert svc.return_value.delete.called
    forget.assert_called_once_with(COURSE_ID, resource_id)    # its chunks leave the search index too


def test_delete_busy_resource_is_409(as_teacher):
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.forget_resource") as forget:
        svc.return_value.delete.side_effect = ResourceBusyError()
        res = client.delete(url(COURSE_ID, "resources", uuid.uuid4()))
    assert not forget.called
    assert res.status_code == 409
    assert res.json()["detail"]["error"]["code"] == "RESOURCE_BUSY"


def test_teacher_retries_a_failed_resource(as_teacher):
    resource = fake_resource(status=ResourceStatus.FAILED, status_message="We couldn't read this file.")
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.process_and_index") as process:
        svc.return_value.check_retry.return_value = resource
        res = client.post(url(COURSE_ID, "resources", resource.id, "process"))
    assert res.status_code == 202
    process.assert_called_once_with(resource.id)


@pytest.mark.parametrize(
    "error, status_code, code",
    [
        (CourseNotFoundError(), 404, "COURSE_NOT_FOUND"),
        (ResourceNotFoundError(), 404, "RESOURCE_NOT_FOUND"),
        (ResourceNotRetryableError(), 409, "RESOURCE_NOT_RETRYABLE"),
    ],
)
def test_retry_errors(as_teacher, error, status_code, code):
    with patch("app.api.v1.resources.ResourceService") as svc, \
            patch("app.api.v1.resources.process_and_index") as process:
        svc.return_value.check_retry.side_effect = error
        res = client.post(url(COURSE_ID, "resources", uuid.uuid4(), "process"))
    process.assert_not_called()
    assert res.status_code == status_code
    assert res.json()["detail"]["error"]["code"] == code


def test_student_cannot_retry(as_student):
    assert client.post(url(COURSE_ID, "resources", uuid.uuid4(), "process")).status_code == 403


def test_student_lists_ready_resources(as_student):
    with patch("app.api.v1.resources.ResourceService") as svc:
        svc.return_value.list_for_student.return_value = [fake_resource(status=ResourceStatus.READY)]
        res = client.get(url("enrolled", COURSE_ID, "resources"))
    assert res.status_code == 200
    resource = res.json()["data"]["resources"][0]
    assert set(resource) == {"id", "original_name", "file_type", "size_bytes", "created_at"}


def test_student_not_enrolled_is_404(as_student):
    with patch("app.api.v1.resources.ResourceService") as svc:
        svc.return_value.list_for_student.side_effect = NotEnrolledError()
        res = client.get(url("enrolled", COURSE_ID, "resources"))
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "NOT_ENROLLED"


def test_teacher_cannot_use_student_route(as_teacher):
    assert client.get(url("enrolled", COURSE_ID, "resources")).status_code == 403