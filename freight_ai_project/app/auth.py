"""Per-user API token authentication and role dependencies."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Depends, HTTPException, Request

from app.config import settings
from app.database import SessionLocal


def issue_user_token(user) -> str:
    token = secrets.token_urlsafe(40)
    user.credential_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    user.credential_expires_at = datetime.now(timezone.utc) + timedelta(days=30)
    return token


def authenticate_headers(headers) -> dict | None:
    supplied_key = (headers.get("x-api-key") or "").strip()
    configured_key = (settings.API_SECRET_KEY or "").strip()
    if configured_key and supplied_key and hmac.compare_digest(supplied_key, configured_key):
        return {"role": "ADMIN", "service": True, "user_id": None}

    authorization = (headers.get("authorization") or "").strip()
    scheme, _, token = authorization.partition(" ")
    if scheme.casefold() != "bearer" or not token.strip():
        return None
    token_hash = hashlib.sha256(token.strip().encode("utf-8")).hexdigest()
    from app.models.operations import AgencyUser

    with SessionLocal() as db:
        user = db.query(AgencyUser).filter_by(credential_hash=token_hash, is_active=True).first()
        if not user:
            return None
        expires = user.credential_expires_at
        if expires is None or expires.replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
            return None
        return {"role": user.role, "service": False, "user_id": user.id, "email": user.email}


def require_role(*allowed_roles):
    allowed = {role.upper() for role in allowed_roles}

    def dependency(identity: dict = Depends(authenticate_dependency)):
        if identity["role"] not in allowed:
            raise HTTPException(status_code=403, detail="This user role cannot perform the requested action")
        return identity

    return dependency


def authenticate_dependency(request: Request) -> dict:
    identity = getattr(request.state, "identity", None)
    if not identity:
        raise HTTPException(
            status_code=401,
            detail=(
                "A valid API key or user bearer token is required. "
                "In Swagger, select Authorize and enter the API_SECRET_KEY as X-API-Key."
            ),
        )
    return identity
