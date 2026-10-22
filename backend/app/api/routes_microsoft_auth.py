import logging
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import get_db
from ..schemas.auth import TokenResponse
from ..services.user_audit_service import record_login_failure
from ..services.microsoft_auth_service import (
    COOKIE, COOKIE_PATH, ERRORS, MicrosoftAuthError, MicrosoftAuthService, enabled,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
HEADERS = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}


class ExchangeRequest(BaseModel):
    code: str = Field(min_length=32, max_length=128)


class AuthMethodsResponse(BaseModel):
    password: bool
    microsoft: bool


def failure(code: str, status: int = 400):
    return JSONResponse({"detail": ERRORS[code], "code": code}, status_code=status, headers=HEADERS)


@router.get("/methods", response_model=AuthMethodsResponse)
def methods():
    return JSONResponse({"password": True, "microsoft": enabled()}, headers=HEADERS)


@router.get("/microsoft/login")
def login(request: Request, db: Session = Depends(get_db)):
    if not enabled():
        record_login_failure(db, reason="unavailable")
        return failure("unavailable", 503)
    # Loopback aliases are different cookie hosts. Start on the callback host
    # before creating the browser cookie, otherwise the callback cannot use it.
    settings = get_settings()
    callback_url = urlsplit(settings.microsoft_redirect_uri)
    loopback = {"localhost", "127.0.0.1"}
    if (settings.app_env == "development" and request.url.hostname in loopback
            and callback_url.hostname in loopback and request.url.hostname != callback_url.hostname):
        canonical_login = callback_url._replace(path=COOKIE_PATH + "/login", query="", fragment="").geturl()
        return RedirectResponse(canonical_login, status_code=302, headers=HEADERS)
    try:
        url, browser = MicrosoftAuthService(db).start()
        response = RedirectResponse(url, status_code=302, headers=HEADERS)
        response.set_cookie(COOKIE, browser, max_age=660, httponly=True, samesite="lax",
                            secure=get_settings().microsoft_auth_cookie_secure, path=COOKIE_PATH)
        return response
    except Exception:
        record_login_failure(db)
        logging.getLogger(__name__).warning("Microsoft login start failed")
        return failure("authentication_failed", 502)


@router.get("/microsoft/callback")
def callback(request: Request, db: Session = Depends(get_db)):
    if not enabled():
        record_login_failure(db, reason="unavailable")
        return failure("unavailable", 503)
    try:
        code = MicrosoftAuthService(db).callback(dict(request.query_params), request.cookies.get(COOKIE, ""))
        fragment = {"code": code}
    except MicrosoftAuthError as exc:
        record_login_failure(db, reason=exc.code, target_id=exc.target_id)
        fragment = {"error": exc.code}
    except Exception:
        record_login_failure(db)
        logging.getLogger(__name__).warning("Microsoft authentication failed")
        fragment = {"error": "authentication_failed"}
    response = RedirectResponse(get_settings().microsoft_frontend_callback_url + "#" + urlencode(fragment),
                                status_code=302, headers=HEADERS)
    if "error" in fragment:
        response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response


@router.post("/microsoft/exchange", response_model=TokenResponse)
def exchange(payload: ExchangeRequest, request: Request, db: Session = Depends(get_db)):
    if not enabled():
        record_login_failure(db, reason="unavailable")
        return failure("unavailable", 503)
    try:
        token = MicrosoftAuthService(db).exchange(payload.code, request.cookies.get(COOKIE, ""))
        response = JSONResponse(token.model_dump(), headers=HEADERS)
    except MicrosoftAuthError as exc:
        record_login_failure(db, reason=exc.code, target_id=exc.target_id)
        response = failure(exc.code, 403 if exc.code == "not_authorized" else 400)
    except Exception:
        record_login_failure(db)
        response = failure("authentication_failed", 502)
    response.delete_cookie(COOKIE, path=COOKIE_PATH)
    return response
