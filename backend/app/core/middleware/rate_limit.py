import os
from fastapi import Request, status
from fastapi.responses import JSONResponse
from datetime import datetime, timedelta, timezone
from app.core.config import settings
from app.core.security import decode_token

_store: dict = {}

LIMITS = {
    "/api/v1/auth/login":           (5,   60),
    "/api/v1/auth/register":        (3, 3600),
    "/api/v1/auth/forgot-password": (3, 3600),
    "/api/v1/auth/resend-verification": (3, 3600),
}
DEFAULT_AUTH   = (100, 60)
DEFAULT_UNAUTH = (20,  60)


def clear_rate_limits():
    """Clear in-memory rate limit store (useful for testing)."""
    
    _store.clear()


def _is_valid_token(request: Request) -> bool:
    token = request.cookies.get("access_token")
    if not token:
        return False
    payload = decode_token(token)
    return payload is not None and payload.get("type") == "access"


def _clean_store(key: str, window: int):
    now = datetime.now(timezone.utc)
    if key in _store:
        _store[key] = [t for t in _store[key] if now - t < timedelta(seconds=window)]
    dead = [k for k, v in _store.items() if not v]
    for k in dead:
        del _store[k]


def _limits_off() -> bool:
    """Limits are skipped only when the server itself runs the test suite (TESTING=true,
    set in tests/conftest.py). Never because of anything in the request: a header such
    as x-test-suite could be sent by anyone."""
    return os.getenv("TESTING") == "true"


def client_ip(request: Request) -> str:
    """The address the limits are counted for.

    By default the connection's own address. X-Forwarded-For is read only when
    TRUST_PROXY_HEADERS is on, and then its LAST entry: the one our own proxy added.
    Earlier entries are written by the client and could be anything.
    """
    if settings.TRUST_PROXY_HEADERS:
        forwarded = request.headers.get("X-Forwarded-For", "")
        hops = [hop.strip() for hop in forwarded.split(",") if hop.strip()]
        if hops:
            return hops[-1]
    return request.client.host if request.client else "unknown"


async def rate_limit_middleware(request: Request, call_next):
    if _limits_off():
        return await call_next(request)

    path = request.url.path
    ip   = client_ip(request)
    key  = f"{ip}:{path}"

    authenticated        = _is_valid_token(request)
    max_calls, window    = LIMITS.get(path, DEFAULT_AUTH if authenticated else DEFAULT_UNAUTH)

    _clean_store(key, window)
    if key not in _store:
        _store[key] = []

    if len(_store[key]) >= max_calls:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={"success": False, "error": {
                "code": "RATE_LIMITED",
                "message": f"Too many requests. Max {max_calls} per {window}s."
            }}
        )

    _store[key].append(datetime.now(timezone.utc))
    return await call_next(request)