"""Announcement routes: who may call them, what they return, and that posting queues the emails."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.middleware.auth import get_current_user
from app.main import app
from app.services.announcement_service import AnnouncementNotFoundError
from app.services.course_service import CourseNotFoundError
from app.services.enrollment_service import NotEnrolledError

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})

USER_ID = uuid.uuid4()
COURSE_ID = uuid.uuid4()
BODY = {"title": "Quiz on Monday", "body": "Chapters 1 to 3."}
SVC = "app.api.v1.announcements.AnnouncementService"
SEND = "app.api.v1.announcements.send_announcement_emails"


def fake_announcement(**overrides):
    now = datetime.now(timezone.utc)
    data = dict(id=uuid.uuid4(), course_id=COURSE_ID, author_id=USER_ID, title="Quiz on Monday",
                body="Chapters 1 to 3.", emails_sent=0, emails_failed=0, created_at=now, updated_at=now)
    data.update(overrides)
    return SimpleNamespace(**data)


def _user(role):
    user = MagicMock()
    user.id = USER_ID
    user.role.name = role
    return user


@pytest.fixture(autouse=True)
def no_deadline_agent():
    """These tests are about announcements; the deadline agent has its own tests."""
    with patch("app.api.v1.announcements.detect_and_schedule") as agent:
        yield agent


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
    assert client.get(url(COURSE_ID, "announcements")).status_code != 404
    assert client.get(url("enrolled", COURSE_ID, "announcements")).status_code != 404


def test_unauthenticated_gets_401():
    assert client.get(url(COURSE_ID, "announcements")).status_code == 401
    assert client.post(url(COURSE_ID, "announcements"), json=BODY).status_code == 401


def test_student_cannot_post_edit_or_delete(as_student):
    a = uuid.uuid4()
    assert client.post(url(COURSE_ID, "announcements"), json=BODY).status_code == 403
    assert client.patch(url(COURSE_ID, "announcements", a), json={"title": "x"}).status_code == 403
    assert client.delete(url(COURSE_ID, "announcements", a)).status_code == 403


def test_teacher_posts_and_the_emails_are_queued(as_teacher):
    announcement = fake_announcement()
    with patch(SVC) as svc, patch(SEND) as send:
        svc.return_value.create.return_value = announcement
        res = client.post(url(COURSE_ID, "announcements"), json=BODY)
    assert res.status_code == 201
    send.assert_called_once_with(announcement.id)              # emailed after the answer
    data = res.json()["data"]["announcement"]
    assert data["title"] == "Quiz on Monday"
    assert (data["emails_sent"], data["emails_failed"]) == (0, 0)
    assert "author_id" not in data
    args = svc.return_value.create.call_args.args
    assert args[0] == USER_ID and args[1] == COURSE_ID and args[2].title == "Quiz on Monday"


@pytest.mark.parametrize("body", [{}, {"title": "", "body": "x"}, {"title": "x", "body": "   "}])
def test_bad_body_is_422_and_nothing_is_sent(as_teacher, body):
    with patch(SVC) as svc, patch(SEND) as send:
        res = client.post(url(COURSE_ID, "announcements"), json=body)
    assert res.status_code == 422
    assert not svc.return_value.create.called
    send.assert_not_called()


def test_post_to_another_teachers_course_is_404(as_teacher):
    with patch(SVC) as svc, patch(SEND) as send:
        svc.return_value.create.side_effect = CourseNotFoundError()
        res = client.post(url(COURSE_ID, "announcements"), json=BODY)
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "COURSE_NOT_FOUND"
    send.assert_not_called()


def test_teacher_lists_with_email_counts(as_teacher):
    with patch(SVC) as svc:
        svc.return_value.list_for_teacher.return_value = [fake_announcement(emails_sent=2, emails_failed=1)]
        res = client.get(url(COURSE_ID, "announcements"))
    assert res.status_code == 200
    item = res.json()["data"]["announcements"][0]
    assert (item["emails_sent"], item["emails_failed"]) == (2, 1)


def test_teacher_edits_quietly_by_default(as_teacher):
    a = fake_announcement(title="Quiz moved to Tuesday")
    with patch(SVC) as svc, patch(SEND) as send:
        svc.return_value.update.return_value = (a, True)
        res = client.patch(url(COURSE_ID, "announcements", a.id), json={"title": "Quiz moved to Tuesday"})
    assert res.status_code == 200
    assert res.json()["data"]["announcement"]["title"] == "Quiz moved to Tuesday"
    assert res.json()["data"]["students_notified"] is False
    send.assert_not_called()
    assert svc.return_value.update.call_args.args[3].notify_students is False


def test_edit_with_notify_emails_the_students_again(as_teacher):
    a = fake_announcement(title="Quiz moved to Tuesday")
    with patch(SVC) as svc, patch(SEND) as send:
        svc.return_value.update.return_value = (a, True)
        res = client.patch(url(COURSE_ID, "announcements", a.id),
                           json={"title": "Quiz moved to Tuesday", "notify_students": True})
    assert res.status_code == 200
    assert res.json()["data"]["students_notified"] is True
    send.assert_called_once_with(a.id, updated=True)


def test_notify_without_a_real_change_sends_nothing(as_teacher):
    a = fake_announcement()
    with patch(SVC) as svc, patch(SEND) as send:
        svc.return_value.update.return_value = (a, False)
        res = client.patch(url(COURSE_ID, "announcements", a.id),
                           json={"title": "Quiz on Monday", "notify_students": True})
    assert res.status_code == 200
    assert res.json()["data"]["students_notified"] is False
    send.assert_not_called()


def test_teacher_deletes(as_teacher):
    with patch(SVC) as svc:
        res = client.delete(url(COURSE_ID, "announcements", uuid.uuid4()))
    assert res.status_code == 200
    assert svc.return_value.delete.called


@pytest.mark.parametrize("method", ["patch", "delete"])
@pytest.mark.parametrize("error, code", [
    (CourseNotFoundError(), "COURSE_NOT_FOUND"),
    (AnnouncementNotFoundError(), "ANNOUNCEMENT_NOT_FOUND"),
])
def test_edit_or_delete_missing_is_404(as_teacher, method, error, code):
    with patch(SVC) as svc:
        getattr(svc.return_value, "update" if method == "patch" else "delete").side_effect = error
        kwargs = {"json": {"title": "x"}} if method == "patch" else {}
        res = getattr(client, method)(url(COURSE_ID, "announcements", uuid.uuid4()), **kwargs)
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == code


def test_enrolled_student_reads_without_email_counts(as_student):
    with patch(SVC) as svc:
        svc.return_value.list_for_student.return_value = [fake_announcement()]
        res = client.get(url("enrolled", COURSE_ID, "announcements"))
    assert res.status_code == 200
    item = res.json()["data"]["announcements"][0]
    assert item["title"] == "Quiz on Monday"
    assert "emails_sent" not in item and "emails_failed" not in item
    assert item["edited"] is False


def test_an_edited_announcement_is_labelled_edited(as_student):
    now = datetime.now(timezone.utc)
    with patch(SVC) as svc:
        svc.return_value.list_for_student.return_value = [
            fake_announcement(created_at=now, updated_at=now + timedelta(minutes=5))]
        res = client.get(url("enrolled", COURSE_ID, "announcements"))
    assert res.json()["data"]["announcements"][0]["edited"] is True


def test_student_not_enrolled_is_404(as_student):
    with patch(SVC) as svc:
        svc.return_value.list_for_student.side_effect = NotEnrolledError()
        res = client.get(url("enrolled", COURSE_ID, "announcements"))
    assert res.status_code == 404
    assert res.json()["detail"]["error"]["code"] == "NOT_ENROLLED"


def test_teacher_cannot_use_the_student_route(as_teacher):
    assert client.get(url("enrolled", COURSE_ID, "announcements")).status_code == 403


def test_posting_queues_the_deadline_agent(as_teacher, no_deadline_agent):
    announcement = fake_announcement()
    with patch(SVC) as svc, patch(SEND):
        svc.return_value.create.return_value = announcement
        res = client.post(url(COURSE_ID, "announcements"), json=BODY)
    assert res.status_code == 201
    assert res.json()["data"]["deadline_detection"] is True
    no_deadline_agent.assert_called_once_with(announcement.id)


def test_editing_the_text_runs_the_agent_again_but_no_change_does_not(as_teacher, no_deadline_agent):
    a = fake_announcement()
    with patch(SVC) as svc, patch(SEND):
        svc.return_value.update.return_value = (a, False)
        client.patch(url(COURSE_ID, "announcements", a.id), json={"title": "Quiz on Monday"})
        no_deadline_agent.assert_not_called()
        svc.return_value.update.return_value = (a, True)
        client.patch(url(COURSE_ID, "announcements", a.id), json={"body": "Quiz moved to Tuesday 10 AM"})
    no_deadline_agent.assert_called_once_with(a.id)
