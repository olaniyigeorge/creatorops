import secrets
import uuid
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.api.schemas import UserOut
from app.auth import google
from app.auth.security import (
    create_session_token,
    decode_session_token,
    decrypt_secret,
    encrypt_secret,
)
from app.core.config import settings
from app.db.models import Membership, Role, User, Workspace
from app.db.session import get_db

router = APIRouter(prefix="/auth", tags=["auth"])

_STATE_COOKIE = "oauth_state"
_NEXT_COOKIE = "oauth_next"
_MODE_COOKIE = "oauth_mode"
_WORKSPACE_COOKIE = "oauth_workspace_id"


def _safe_next(path: str | None) -> str:
    """Only same-site relative paths: anything else would be an open redirect."""
    if path and path.startswith("/") and not path.startswith("//") and "\\" not in path and len(path) <= 500:
        return path
    return "/"


def _with_query(path: str, **params: str) -> str:
    sep = "&" if "?" in path else "?"
    return f"{path}{sep}{urlencode(params)}"


_secure = settings.ENV.lower() == "production"


@router.get("/google/login")
def google_login(next: str | None = None):
    state = secrets.token_urlsafe(24)
    resp = RedirectResponse(google.authorization_url(state))
    resp.set_cookie(
        _NEXT_COOKIE, _safe_next(next), max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _STATE_COOKIE, state, max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.delete_cookie(_MODE_COOKIE)
    resp.delete_cookie(_WORKSPACE_COOKIE)
    return resp


@router.get("/google/calendar/connect")
def google_calendar_connect(
    workspace_id: str,
    next: str | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Start incremental Google OAuth consent to connect Google Calendar to a workspace."""
    if not google.oauth_configured():
        raise HTTPException(status_code=503, detail="Google OAuth is not configured on the server")
    try:
        wid = uuid.UUID(workspace_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Workspace not found")
    membership = db.scalar(
        select(Membership).where(
            Membership.workspace_id == wid,
            Membership.user_id == user.id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if membership.role != Role.OWNER.value:
        raise HTTPException(status_code=403, detail="Only workspace owners can connect Google Calendar")

    state = secrets.token_urlsafe(24)
    default_next = f"/workspaces/{wid}/calendar"
    resp = RedirectResponse(google.calendar_authorization_url(state))
    resp.set_cookie(
        _NEXT_COOKIE, _safe_next(next or default_next), max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _STATE_COOKIE, state, max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _MODE_COOKIE, "calendar", max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _WORKSPACE_COOKIE, str(wid), max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    return resp


@router.get("/google/youtube/connect")
def google_youtube_connect(
    workspace_id: str,
    next: str | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
):
    """Start incremental Google OAuth consent to connect YouTube uploading to a workspace."""
    if not google.oauth_configured():
        raise HTTPException(status_code=503, detail="Google OAuth is not configured on the server")
    try:
        wid = uuid.UUID(workspace_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Workspace not found")
    membership = db.scalar(
        select(Membership).where(
            Membership.workspace_id == wid,
            Membership.user_id == user.id,
        )
    )
    if membership is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    if membership.role != Role.OWNER.value:
        raise HTTPException(status_code=403, detail="Only workspace owners can connect YouTube")

    state = secrets.token_urlsafe(24)
    default_next = f"/workspaces/{wid}/calendar"
    resp = RedirectResponse(google.youtube_authorization_url(state))
    resp.set_cookie(
        _NEXT_COOKIE, _safe_next(next or default_next), max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _STATE_COOKIE, state, max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _MODE_COOKIE, "youtube", max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    resp.set_cookie(
        _WORKSPACE_COOKIE, str(wid), max_age=600, httponly=True, secure=_secure, samesite="lax"
    )
    return resp


def _clear_oauth_cookies(resp: RedirectResponse) -> None:
    for name in (_STATE_COOKIE, _NEXT_COOKIE, _MODE_COOKIE, _WORKSPACE_COOKIE):
        resp.delete_cookie(name)


def _handle_calendar_callback(
    request: Request,
    code: str | None,
    error: str | None,
    db: Session,
) -> RedirectResponse:
    next_path = _safe_next(request.cookies.get(_NEXT_COOKIE))
    if error or not code:
        resp = RedirectResponse(
            settings.CLIENT_DOMAIN.rstrip("/") + _with_query(next_path, gcal="cancelled")
        )
        _clear_oauth_cookies(resp)
        return resp

    session_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    user_id = decode_session_token(session_token) if session_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    raw_wid = request.cookies.get(_WORKSPACE_COOKIE)
    try:
        wid = uuid.UUID(raw_wid or "")
    except ValueError:
        raise HTTPException(status_code=400, detail="Missing workspace in OAuth state")

    membership = db.scalar(
        select(Membership).where(
            Membership.workspace_id == wid,
            Membership.user_id == user_id,
            Membership.role == Role.OWNER.value,
        )
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="Only workspace owners can connect Google Calendar")

    ws = db.get(Workspace, wid)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")

    tokens = google.exchange_calendar_code(code)
    refresh_token = tokens.refresh_token
    if not refresh_token and ws.google_calendar_token:
        try:
            refresh_token = decrypt_secret(ws.google_calendar_token).get("refresh_token")
        except ValueError:
            refresh_token = None

    ws.google_calendar_token = encrypt_secret(
        {
            "access_token": tokens.access_token,
            "refresh_token": refresh_token,
            "expires_at": tokens.expires_at,
            "calendar_id": "primary",
        }
    )
    ws.google_calendar_email = tokens.email or (db.get(User, user_id).email if db.get(User, user_id) else "")
    db.commit()

    resp = RedirectResponse(
        settings.CLIENT_DOMAIN.rstrip("/") + _with_query(next_path, gcal="connected")
    )
    _clear_oauth_cookies(resp)
    return resp


def _handle_youtube_callback(
    request: Request,
    code: str | None,
    error: str | None,
    db: Session,
) -> RedirectResponse:
    next_path = _safe_next(request.cookies.get(_NEXT_COOKIE))
    if error or not code:
        resp = RedirectResponse(
            settings.CLIENT_DOMAIN.rstrip("/") + _with_query(next_path, yt="cancelled")
        )
        _clear_oauth_cookies(resp)
        return resp

    session_token = request.cookies.get(settings.SESSION_COOKIE_NAME)
    user_id = decode_session_token(session_token) if session_token else None
    if user_id is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    raw_wid = request.cookies.get(_WORKSPACE_COOKIE)
    try:
        wid = uuid.UUID(raw_wid or "")
    except ValueError:
        raise HTTPException(status_code=400, detail="Missing workspace in OAuth state")

    membership = db.scalar(
        select(Membership).where(
            Membership.workspace_id == wid,
            Membership.user_id == user_id,
            Membership.role == Role.OWNER.value,
        )
    )
    if membership is None:
        raise HTTPException(status_code=403, detail="Only workspace owners can connect YouTube")

    ws = db.get(Workspace, wid)
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")

    tokens = google.exchange_calendar_code(code)
    refresh_token = tokens.refresh_token
    if not refresh_token and ws.youtube_token:
        try:
            refresh_token = decrypt_secret(ws.youtube_token).get("refresh_token")
        except ValueError:
            refresh_token = None

    channel_title = google.fetch_youtube_channel_title(tokens.access_token)
    ws.youtube_token = encrypt_secret(
        {
            "access_token": tokens.access_token,
            "refresh_token": refresh_token,
            "expires_at": tokens.expires_at,
        }
    )
    ws.youtube_channel_title = channel_title or tokens.email or "YouTube channel"
    db.commit()

    resp = RedirectResponse(
        settings.CLIENT_DOMAIN.rstrip("/") + _with_query(next_path, yt="connected")
    )
    _clear_oauth_cookies(resp)
    return resp


@router.get("/google/callback")
def google_callback(
    request: Request,
    state: str,
    code: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
):
    expected = request.cookies.get(_STATE_COOKIE)
    if not expected or not secrets.compare_digest(expected, state):
        raise HTTPException(status_code=400, detail="Invalid OAuth state")

    mode = request.cookies.get(_MODE_COOKIE)
    if mode == "calendar":
        return _handle_calendar_callback(request, code, error, db)
    if mode == "youtube":
        return _handle_youtube_callback(request, code, error, db)

    if error or not code:
        raise HTTPException(status_code=400, detail=f"Google sign-in failed: {error or 'missing code'}")

    identity = google.fetch_identity(code)
    if not identity.email_verified:
        raise HTTPException(status_code=400, detail="Google email is not verified")

    email = identity.email.lower()
    user = db.scalar(select(User).where(User.google_sub == identity.sub))
    if user is None:
        # Link to an existing row by email (e.g. created from an invitation lookup).
        user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, name=identity.name, google_sub=identity.sub)
        db.add(user)
    else:
        user.google_sub = identity.sub
        user.name = user.name or identity.name
    db.commit()

    resp = RedirectResponse(settings.CLIENT_DOMAIN.rstrip("/") + _safe_next(request.cookies.get(_NEXT_COOKIE)))
    _clear_oauth_cookies(resp)
    # SameSite=Lax is the CSRF defence for cookie auth: the frontend proxies /api
    # through Next.js rewrites, so API calls are same-site.
    resp.set_cookie(
        settings.SESSION_COOKIE_NAME,
        create_session_token(user.id),
        max_age=settings.SESSION_TTL_HOURS * 3600,
        httponly=True,
        secure=_secure,
        samesite="lax",
    )
    return resp


class DevLogin(BaseModel):
    email: EmailStr
    name: str = ""


@router.post("/dev-login", status_code=204)
def dev_login(body: DevLogin, response: Response, db: Session = Depends(get_db)):
    """Local testing only. 404 unless DEV_LOGIN_ENABLED, and never in production."""
    if not settings.DEV_LOGIN_ENABLED or settings.ENV.lower() == "production":
        raise HTTPException(status_code=404, detail="Not found")
    email = body.email.lower()
    user = db.scalar(select(User).where(User.email == email))
    if user is None:
        user = User(email=email, name=body.name or email.split("@")[0])
        db.add(user)
        db.commit()
    response.set_cookie(
        settings.SESSION_COOKIE_NAME,
        create_session_token(user.id),
        max_age=settings.SESSION_TTL_HOURS * 3600,
        httponly=True,
        secure=False,
        samesite="lax",
    )


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(settings.SESSION_COOKIE_NAME)


@router.get("/me", response_model=UserOut)
def me(user: User = Depends(current_user)):
    return user
