"""Google sign-in (OAuth authorization-code flow). Sign-in scopes only.

Gmail send, Calendar and YouTube scopes are requested later through incremental
consent, so users are not asked for sensitive scopes at login.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import urlencode

import httpx
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token

from app.core.config import settings

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"
YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.upload"
YOUTUBE_READONLY_SCOPE = "https://www.googleapis.com/auth/youtube.readonly"


@dataclass
class GoogleIdentity:
    sub: str
    email: str
    name: str
    email_verified: bool


@dataclass
class GoogleCalendarTokens:
    access_token: str
    refresh_token: Optional[str]
    expires_at: str  # ISO-8601 UTC timestamp
    email: str


def oauth_configured() -> bool:
    return bool(settings.GOOGLE_OAUTH_CLIENT_ID and settings.GOOGLE_OAUTH_CLIENT_SECRET)


def authorization_url(state: str) -> str:
    return AUTH_URL + "?" + urlencode(
        {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "response_type": "code",
            "scope": "openid email profile",
            "state": state,
            "access_type": "online",
            "prompt": "select_account",
        }
    )


def calendar_authorization_url(state: str) -> str:
    """Incremental consent URL for Google Calendar event sync."""
    return AUTH_URL + "?" + urlencode(
        {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "response_type": "code",
            "scope": f"openid email {CALENDAR_SCOPE}",
            "state": state,
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
        }
    )


def youtube_authorization_url(state: str) -> str:
    """Incremental consent URL for YouTube resumable uploads & custom thumbnails."""
    return AUTH_URL + "?" + urlencode(
        {
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "response_type": "code",
            "scope": f"openid email {YOUTUBE_UPLOAD_SCOPE} {YOUTUBE_READONLY_SCOPE}",
            "state": state,
            "access_type": "offline",
            "include_granted_scopes": "true",
            "prompt": "consent",
        }
    )


def fetch_youtube_channel_title(access_token: str) -> str:
    """Best-effort lookup of the connected YouTube channel name for UI display."""
    try:
        resp = httpx.get(
            "https://www.googleapis.com/youtube/v3/channels",
            params={"part": "snippet", "mine": "true"},
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=10,
        )
        if resp.is_success:
            items = resp.json().get("items") or []
            if items:
                return items[0].get("snippet", {}).get("title") or ""
    except Exception:
        pass
    return ""


def fetch_identity(code: str) -> GoogleIdentity:
    resp = httpx.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "grant_type": "authorization_code",
        },
        timeout=10,
    )
    resp.raise_for_status()
    claims = id_token.verify_oauth2_token(
        resp.json()["id_token"],
        google_requests.Request(),
        settings.GOOGLE_OAUTH_CLIENT_ID,
    )
    return GoogleIdentity(
        sub=claims["sub"],
        email=claims["email"].lower(),
        name=claims.get("name", ""),
        email_verified=bool(claims.get("email_verified")),
    )


def exchange_calendar_code(code: str) -> GoogleCalendarTokens:
    """Exchange an authorization code from incremental consent for Calendar tokens."""
    resp = httpx.post(
        TOKEN_URL,
        data={
            "code": code,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "redirect_uri": settings.GOOGLE_REDIRECT_URI,
            "grant_type": "authorization_code",
        },
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    expires_in = int(data.get("expires_in", 3600))
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    email = ""
    if data.get("id_token"):
        claims = id_token.verify_oauth2_token(
            data["id_token"],
            google_requests.Request(),
            settings.GOOGLE_OAUTH_CLIENT_ID,
        )
        email = (claims.get("email") or "").lower()
    return GoogleCalendarTokens(
        access_token=data["access_token"],
        refresh_token=data.get("refresh_token"),
        expires_at=expires_at,
        email=email,
    )


def refresh_access_token(refresh_token: str) -> tuple[str, str]:
    """Use a stored refresh token to obtain a fresh access token and UTC expires_at ISO string."""
    resp = httpx.post(
        TOKEN_URL,
        data={
            "refresh_token": refresh_token,
            "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
            "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET,
            "grant_type": "refresh_token",
        },
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    expires_in = int(data.get("expires_in", 3600))
    expires_at = (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat()
    return data["access_token"], expires_at
