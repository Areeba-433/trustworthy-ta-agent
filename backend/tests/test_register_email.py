"""Register tells the truth about the verification email, and a user whose email
never arrived can ask for a new one. A sqlite database and a fake sender stand in
for Postgres and SMTP."""
import uuid
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1 import auth
from app.core.database import Base, get_db
from app.core.security import hash_token
from app.main import app
from app.models.email_verification_token import EmailVerificationToken
from app.models.profile import Profile
from app.models.user import User

client = TestClient(app, raise_server_exceptions=False, headers={"x-test-suite": "true"})


class FakeSender:
    """Records (email, raw token) and answers like send_verification_email."""

    def __init__(self, works=True):
        self.works = works
        self.sent = []

    def __call__(self, to_email, token):
        self.sent.append((to_email, token))
        return self.works


@pytest.fixture
def sessions():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine, tables=[User.__table__, Profile.__table__, EmailVerificationToken.__table__])
    factory = sessionmaker(bind=engine)

    def db():
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = db
    with patch.object(auth, "verify_captcha", new=AsyncMock(return_value=True)):
        yield factory
    app.dependency_overrides = {}


def register(sender, email="ali@example.com"):
    with patch.object(auth, "send_verification_email", sender):
        return client.post("/api/v1/auth/register", json={
            "username": email.split("@")[0], "email": email, "password": "Student@123",
            "first_name": "Ali", "last_name": "Khan", "role": "STUDENT",
        })


def resend(sender, email="ali@example.com"):
    with patch.object(auth, "send_verification_email", sender):
        return client.post("/api/v1/auth/resend-verification", json={"email": email})


def unused_token_hashes(factory, email="ali@example.com"):
    db = factory()
    user = db.query(User).filter(User.email == email).first()
    hashes = [t.token_hash for t in db.query(EmailVerificationToken)
              .filter(EmailVerificationToken.user_id == user.id, EmailVerificationToken.used_at.is_(None))]
    db.close()
    return hashes


def test_register_says_the_email_was_sent(sessions):
    sender = FakeSender(works=True)
    res = register(sender)
    assert res.status_code == 201
    body = res.json()
    assert body["data"]["verification_email_sent"] is True
    assert body["message"] == auth.REGISTERED_MESSAGE
    assert [to for to, _ in sender.sent] == ["ali@example.com"]


def test_register_says_honestly_when_the_email_failed(sessions):
    res = register(FakeSender(works=False))
    assert res.status_code == 201                          # the account exists ...
    body = res.json()
    assert body["data"]["verification_email_sent"] is False
    assert body["message"] == auth.EMAIL_NOT_SENT_MESSAGE  # ... and the user is told to resend
    assert "check your email" not in body["message"]


def test_resend_gives_a_new_link_and_the_old_one_stops_working(sessions):
    first = FakeSender(works=False)
    register(first)
    old_token = first.sent[0][1]

    second = FakeSender(works=True)
    res = resend(second)
    assert res.status_code == 200
    assert res.json()["message"] == auth.RESEND_MESSAGE
    to, new_token = second.sent[0]
    assert to == "ali@example.com" and new_token != old_token
    assert unused_token_hashes(sessions) == [hash_token(new_token)]     # only the newest link is kept

    old = client.get("/api/v1/auth/verify-email", params={"token": old_token})
    assert old.status_code == 400
    assert old.json()["detail"]["error"]["code"] == "INVALID_TOKEN"


def test_resend_for_an_unknown_email_gives_the_same_answer_and_sends_nothing(sessions):
    sender = FakeSender()
    res = resend(sender, email=f"nobody-{uuid.uuid4().hex[:6]}@example.com")
    assert res.status_code == 200
    assert res.json()["message"] == auth.RESEND_MESSAGE    # no hint that the email is unknown
    assert sender.sent == []


def test_resend_for_a_verified_account_sends_nothing(sessions):
    register(FakeSender())
    db = sessions()
    db.query(User).filter(User.email == "ali@example.com").update({"is_verified": True})
    db.commit()
    db.close()
    sender = FakeSender()
    res = resend(sender)
    assert res.status_code == 200
    assert res.json()["message"] == auth.RESEND_MESSAGE
    assert sender.sent == []


def test_resend_for_a_deactivated_account_sends_nothing(sessions):
    register(FakeSender())
    db = sessions()
    db.query(User).filter(User.email == "ali@example.com").update({"is_active": False})
    db.commit()
    db.close()
    sender = FakeSender()
    assert resend(sender).status_code == 200
    assert sender.sent == []


def test_resend_when_the_email_fails_again_still_gives_the_same_answer(sessions):
    register(FakeSender(works=False))
    res = resend(FakeSender(works=False))
    assert res.status_code == 200
    assert res.json()["message"] == auth.RESEND_MESSAGE


def test_resend_with_a_bad_email_is_422(sessions):
    res = client.post("/api/v1/auth/resend-verification", json={"email": "not-an-email"})
    assert res.status_code == 422


def test_resend_is_rate_limited_like_register():
    from app.core.middleware.rate_limit import LIMITS
    assert LIMITS["/api/v1/auth/resend-verification"] == LIMITS["/api/v1/auth/register"]
