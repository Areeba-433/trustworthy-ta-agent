"""The rate limiter: limits hold, and a client cannot get around them with a header."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from app.core.config import settings
from app.core.middleware import rate_limit
from app.core.middleware.rate_limit import LIMITS, client_ip, rate_limit_middleware

LOGIN = "/api/v1/auth/login"
MAX_LOGINS = LIMITS[LOGIN][0]          # 5 per minute


@pytest.fixture
def limited(monkeypatch):
    """A tiny app behind the real middleware, with the limits switched on."""
    monkeypatch.delenv("TESTING", raising=False)
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    rate_limit.clear_rate_limits()

    app = FastAPI()
    app.middleware("http")(rate_limit_middleware)

    @app.post(LOGIN)
    async def login():
        return {"ok": True}

    yield TestClient(app)
    rate_limit.clear_rate_limits()


def statuses(client, n, headers_for=lambda i: {}):
    return [client.post(LOGIN, headers=headers_for(i)).status_code for i in range(n)]


def test_the_sixth_login_in_a_minute_is_refused(limited):
    codes = statuses(limited, MAX_LOGINS + 1)
    assert codes[:MAX_LOGINS] == [200] * MAX_LOGINS
    assert codes[-1] == 429


def test_the_refusal_says_why(limited):
    statuses(limited, MAX_LOGINS)
    body = limited.post(LOGIN).json()
    assert body["error"]["code"] == "RATE_LIMITED"


def test_the_test_suite_header_no_longer_skips_the_limits(limited):
    codes = statuses(limited, MAX_LOGINS + 1, lambda i: {"x-test-suite": "true"})
    assert codes[-1] == 429


def test_a_fake_forwarded_address_does_not_reset_the_count(limited):
    codes = statuses(limited, MAX_LOGINS + 1, lambda i: {"X-Forwarded-For": f"10.0.0.{i}"})
    assert codes[-1] == 429


def test_limits_are_off_while_the_test_suite_runs(limited, monkeypatch):
    monkeypatch.setenv("TESTING", "true")
    assert statuses(limited, MAX_LOGINS + 3) == [200] * (MAX_LOGINS + 3)


def _request(headers, host="203.0.113.7"):
    scope = {"type": "http", "method": "GET", "path": "/", "headers":
             [(k.lower().encode(), v.encode()) for k, v in headers.items()], "client": (host, 5000)}
    return Request(scope)


def test_client_ip_ignores_forwarded_for_by_default(monkeypatch):
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", False)
    assert client_ip(_request({"X-Forwarded-For": "1.2.3.4"})) == "203.0.113.7"


def test_behind_our_proxy_the_address_it_added_is_used(monkeypatch):
    monkeypatch.setattr(settings, "TRUST_PROXY_HEADERS", True)
    # The client wrote 1.2.3.4; our proxy appended the real address 198.51.100.9.
    assert client_ip(_request({"X-Forwarded-For": "1.2.3.4, 198.51.100.9"}, host="10.0.0.2")) == "198.51.100.9"
    assert client_ip(_request({}, host="10.0.0.2")) == "10.0.0.2"
