"""Microsoft OIDC transport and single-use, browser-bound login transactions."""
import hashlib
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit
from uuid import UUID

import jwt
import msal
import requests
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.security import create_access_token
from ..models.microsoft_auth import MicrosoftAuthTransaction as Transaction, MicrosoftIdentity
from ..models.user import User
from ..schemas.auth import TokenResponse
from .user_audit_service import record_user_event

AUTHORITY = "https://login.microsoftonline.com/common"
DISCOVERY = AUTHORITY + "/v2.0/.well-known/openid-configuration"
COOKIE = "gateway_ms_browser"
COOKIE_PATH = "/api/auth/microsoft"
ERRORS = {
    "unavailable": "Microsoft 登录暂不可用，请使用账号密码登录或联系管理员。",
    "invalid_flow": "登录已过期或无效，请重新登录。",
    "cancelled": "已取消 Microsoft 登录。",
    "not_authorized": "此 Microsoft 账号未获授权或已被禁用，请联系管理员。",
    "authentication_failed": "Microsoft 身份验证失败，请重新登录。",
}


def log_provider_failure(stage: str, response: dict) -> None:
    # Never log the callback URL, raw description, or token response.
    match = re.search(r"\bAADSTS[0-9]{4,10}\b", str(response.get("error_description", "")))
    error = response.get("error")
    if error not in ("invalid_client", "invalid_grant", "invalid_request", "access_denied",
                     "unauthorized_client", "invalid_scope", "temporarily_unavailable", "server_error"):
        error = "unknown"
    logging.getLogger(__name__).warning("Microsoft %s failed: %s (%s)", stage, error,
                                        match.group() if match else "no AADSTS code")


class MicrosoftAuthError(Exception):
    def __init__(self, code: str, target_id: int | None = None):
        self.code = code
        self.target_id = target_id
        super().__init__(ERRORS[code])


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def enabled() -> bool:
    s = get_settings()
    if not s.microsoft_login_enabled:
        return False
    valid = bool(s.microsoft_client_secret.strip())
    try:
        UUID(s.microsoft_client_id)
        for raw, expected_path in ((s.microsoft_redirect_uri, COOKIE_PATH + "/callback"),
                                   (s.microsoft_frontend_callback_url, "/auth/microsoft/callback")):
            url = urlsplit(raw)
            local = url.hostname in {"127.0.0.1", "localhost"} and s.app_env == "development"
            valid &= bool(url.hostname and not url.username and not url.password and not url.query
                          and not url.fragment and url.path == expected_path
                          and (url.scheme == "https" or (local and url.scheme == "http")))
            valid &= url.scheme != "https" or s.microsoft_auth_cookie_secure
            valid &= url.scheme != "http" or not s.microsoft_auth_cookie_secure
    except ValueError:
        valid = False
    if not valid:
        logging.getLogger(__name__).warning("Microsoft login configuration is incomplete or invalid")
    return bool(valid)


def client():
    s = get_settings()
    return msal.ConfidentialClientApplication(
        s.microsoft_client_id, authority=AUTHORITY, client_credential=s.microsoft_client_secret,
        exclude_scopes=["offline_access"], timeout=10,
    )


@lru_cache(maxsize=1)
def signing_keys():
    response = requests.get(DISCOVERY, timeout=10, allow_redirects=False)
    response.raise_for_status()
    uri = response.json()["jwks_uri"]
    # Never follow a token-provided URL or an unexpected discovery host.
    if uri != "https://login.microsoftonline.com/common/discovery/v2.0/keys":
        raise ValueError("Unexpected Microsoft key endpoint")
    return jwt.PyJWKClient(uri, timeout=10, lifespan=300)


def validate_id_token(token: str, nonce: str) -> dict:
    key = signing_keys().get_signing_key_from_jwt(token)
    claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=get_settings().microsoft_client_id,
                        options={"require": ["exp", "iat", "nbf", "iss", "aud", "nonce", "tid", "oid", "sub"]})
    tenant = str(UUID(claims["tid"]))
    obj = str(UUID(claims["oid"]))
    if claims["iss"] != f"https://login.microsoftonline.com/{tenant}/v2.0":
        raise ValueError("Invalid issuer")
    if not secrets.compare_digest(claims["nonce"], nonce):
        raise ValueError("Invalid nonce")
    # Microsoft JWKS can restrict an individual key to a tenant issuer.
    key_issuer = key._jwk_data.get("issuer")
    if key_issuer and key_issuer.replace("{tenantid}", tenant) != claims["iss"]:
        raise ValueError("Invalid key issuer")
    return {**claims, "tid": tenant, "oid": obj}


class MicrosoftAuthService:
    def __init__(self, db: Session):
        self.db = db

    def start(self) -> tuple[str, str]:
        flow = client().initiate_auth_code_flow(scopes=["email"], redirect_uri=get_settings().microsoft_redirect_uri,
                                                 prompt="select_account", response_mode="query")
        if not flow.get("auth_uri") or not flow.get("state") or not flow.get("nonce"):
            raise MicrosoftAuthError("authentication_failed")
        browser = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        self.db.execute(delete(Transaction).where(Transaction.expires_at < now))
        self.db.add(Transaction(id=flow["state"], browser_hash=digest(browser), flow=flow,
                                expires_at=now + timedelta(minutes=10)))
        self.db.commit()
        return flow["auth_uri"], browser

    def callback(self, params: dict, browser: str) -> str:
        now = datetime.now(UTC)
        # Claim before network I/O so concurrent callbacks cannot redeem the same flow.
        row = self.db.execute(update(Transaction).where(
            Transaction.id == params.get("state", ""), Transaction.browser_hash == digest(browser),
            Transaction.expires_at > now, Transaction.consumed_at.is_(None), Transaction.flow.is_not(None),
        ).values(consumed_at=now).returning(Transaction.id, Transaction.flow)).first()
        if row is None or not browser:
            self.db.rollback()
            raise MicrosoftAuthError("invalid_flow")
        flow = row.flow
        self.db.execute(update(Transaction).where(Transaction.id == row.id).values(flow=None))
        self.db.commit()
        if params.get("error"):
            log_provider_failure("authorization", params)
            raise MicrosoftAuthError("cancelled" if params["error"] == "access_denied" else "authentication_failed")
        result = client().acquire_token_by_auth_code_flow(flow, params)
        if "id_token" not in result:
            log_provider_failure("token exchange", result)
            raise MicrosoftAuthError("authentication_failed")
        # MSAL sends a SHA-256 nonce on the wire; the saved flow holds its preimage.
        claims = validate_id_token(result["id_token"], digest(flow["nonce"]))
        user = self.db.scalar(select(User).join(MicrosoftIdentity, MicrosoftIdentity.user_id == User.id).where(
            MicrosoftIdentity.tenant_id == claims["tid"], MicrosoftIdentity.object_id == claims["oid"],
            User.auth_source == "microsoft").with_for_update())
        if user is None or user.deleted_at is not None or not user.is_active:
            raise MicrosoftAuthError("not_authorized", target_id=user.id if user else None)
        code = secrets.token_urlsafe(32)
        self.db.add(Transaction(id=secrets.token_urlsafe(32), browser_hash=digest(browser),
                                code_hash=digest(code), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(seconds=60)))
        self.db.commit()
        return code

    def exchange(self, code: str, browser: str) -> TokenResponse:
        now = datetime.now(UTC)
        row = self.db.execute(update(Transaction).where(
            Transaction.code_hash == digest(code), Transaction.browser_hash == digest(browser),
            Transaction.expires_at > now, Transaction.consumed_at.is_(None),
        ).values(consumed_at=now, code_hash=None).returning(Transaction.user_id)).first()
        if row is None or not browser:
            self.db.rollback()
            raise MicrosoftAuthError("invalid_flow")
        user = self.db.scalar(select(User).where(User.id == row.user_id).with_for_update())
        if user is None or user.deleted_at is not None or not user.is_active or user.auth_source != "microsoft":
            self.db.commit()
            raise MicrosoftAuthError("not_authorized", target_id=user.id if user else None)
        user.last_login_at = now
        record_user_event(self.db, action="login", actor=user, target=user)
        token = TokenResponse(access_token=create_access_token(user.username, {"uid": user.id, "role": user.role}))
        self.db.commit()
        return token
