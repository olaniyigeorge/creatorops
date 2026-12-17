"""Google Calendar API v3 client for syncing CreatorOps content calendar items."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

import httpx
from sqlalchemy.orm import Session

from app.auth import google
from app.auth.security import decrypt_secret, encrypt_secret
from app.db.models import Workspace

CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3/calendars"


@dataclass
class SyncedEvent:
    event_id: str
    html_link: str
    action: str  # "created" | "updated"


def get_valid_access_token(ws: Workspace, db: Session) -> tuple[str, str]:
    """Return `(access_token, calendar_id)` for the workspace, refreshing if expired."""
    if not ws.google_calendar_token:
        raise RuntimeError(
            "Google Calendar is not connected for this workspace. Connect it on the Calendar page first."
        )
    token_data = decrypt_secret(ws.google_calendar_token)
    access_token = token_data.get("access_token")
    refresh_token = token_data.get("refresh_token")
    calendar_id = token_data.get("calendar_id") or "primary"
    expires_at_raw = token_data.get("expires_at")

    needs_refresh = not access_token
    if expires_at_raw:
        try:
            expires_at = datetime.fromisoformat(expires_at_raw)
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= datetime.now(timezone.utc) + timedelta(seconds=60):
                needs_refresh = True
        except ValueError:
            needs_refresh = True

    if needs_refresh:
        if not refresh_token:
            raise RuntimeError(
                "Google Calendar authorization expired. Please reconnect Google Calendar on the Calendar page."
            )
        access_token, new_expires_at = google.refresh_access_token(refresh_token)
        token_data["access_token"] = access_token
        token_data["expires_at"] = new_expires_at
        ws.google_calendar_token = encrypt_secret(token_data)
        db.flush()

    return access_token, calendar_id


def _event_body(
    title: str,
    description: str,
    scheduled_for: datetime,
    duration_minutes: int = 60,
) -> dict:
    start = scheduled_for if scheduled_for.tzinfo else scheduled_for.replace(tzinfo=timezone.utc)
    end = start + timedelta(minutes=duration_minutes)
    return {
        "summary": title,
        "description": description,
        "start": {"dateTime": start.isoformat()},
        "end": {"dateTime": end.isoformat()},
    }


def _raise_helpful_error(resp: httpx.Response) -> None:
    if resp.is_success:
        return
    detail = ""
    try:
        err = resp.json().get("error", {})
        detail = err.get("message") or ""
    except Exception:
        detail = resp.text[:200]
    if resp.status_code == 401:
        raise RuntimeError(
            "Google Calendar token was rejected (401). Please reconnect Google Calendar on the Calendar page."
        )
    if resp.status_code == 403:
        raise RuntimeError(
            f"Google Calendar access denied (403): {detail or 'Ensure the Google Calendar API is enabled in your Google Cloud project.'}"
        )
    raise RuntimeError(f"Google Calendar API error ({resp.status_code}): {detail or resp.reason_phrase}")


class GoogleCalendarClient:
    """Thin wrapper around Google Calendar v3 event creation/updates."""

    def upsert_event(
        self,
        access_token: str,
        *,
        title: str,
        description: str,
        scheduled_for: datetime,
        duration_minutes: int = 60,
        existing_event_id: Optional[str] = None,
        calendar_id: str = "primary",
    ) -> SyncedEvent:
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        }
        body = _event_body(title, description, scheduled_for, duration_minutes)
        cal = quote(calendar_id, safe="")
        base_url = f"{CALENDAR_API_BASE}/{cal}/events"

        with httpx.Client(timeout=15) as client:
            if existing_event_id:
                ev = quote(existing_event_id, safe="")
                resp = client.patch(f"{base_url}/{ev}", headers=headers, json=body)
                if resp.is_success:
                    data = resp.json()
                    return SyncedEvent(
                        event_id=data["id"],
                        html_link=data.get("htmlLink", ""),
                        action="updated",
                    )
                if resp.status_code not in (404, 410):
                    _raise_helpful_error(resp)
                # Event was deleted in Google Calendar: fall through and recreate it.

            resp = client.post(base_url, headers=headers, json=body)
            _raise_helpful_error(resp)
            data = resp.json()
            return SyncedEvent(
                event_id=data["id"],
                html_link=data.get("htmlLink", ""),
                action="created",
            )


def get_calendar_client() -> GoogleCalendarClient:
    return GoogleCalendarClient()


def sync_production_deadline_event(
    db: Session,
    ws: Workspace,
    item,
    due_at: Optional[datetime],
    editor_label: str = "",
) -> Optional[SyncedEvent]:
    """Best-effort idempotent deadline event when a brief is assigned or rescheduled."""
    if not ws.google_calendar_token or due_at is None:
        return None
    try:
        access_token, calendar_id = get_valid_access_token(ws, db)
        idea = dict(item.idea_json or {})
        title = idea.get("title") or "Untitled video"
        desc_lines = [f"Production deadline for: {title}"]
        if editor_label:
            desc_lines.append(f"Assigned editor: {editor_label}")
        if idea.get("hook"):
            desc_lines.append(f"Hook: {idea['hook']}")
        desc_lines.append("Synced from CreatorOps.")
        res = get_calendar_client().upsert_event(
            access_token,
            title=f"[Deadline] {title}",
            description="\n\n".join(desc_lines),
            scheduled_for=due_at,
            duration_minutes=30,
            existing_event_id=idea.get("google_calendar_deadline_event_id"),
            calendar_id=calendar_id,
        )
        item.idea_json = {
            **idea,
            "google_calendar_deadline_event_id": res.event_id,
            "google_calendar_deadline_html_link": res.html_link,
        }
        return res
    except Exception:
        return None


def patch_publish_event_with_youtube_url(
    db: Session,
    ws: Workspace,
    item,
    youtube_url: str,
    publish_at: Optional[datetime] = None,
) -> Optional[SyncedEvent]:
    """Best-effort update of the item's Google Calendar publish event with the live YouTube URL."""
    if not ws.google_calendar_token:
        return None
    target_dt = publish_at or item.scheduled_for
    if target_dt is None:
        return None
    try:
        access_token, calendar_id = get_valid_access_token(ws, db)
        idea = dict(item.idea_json or {})
        title = (idea.get("youtube_metadata") or {}).get("title") or idea.get("title") or "Untitled video"
        desc_lines = [f"YouTube URL: {youtube_url}"]
        if idea.get("hook"):
            desc_lines.append(str(idea["hook"]))
        desc_lines.append("Published & synced from CreatorOps.")
        res = get_calendar_client().upsert_event(
            access_token,
            title=title,
            description="\n\n".join(desc_lines),
            scheduled_for=target_dt,
            duration_minutes=60,
            existing_event_id=idea.get("google_calendar_event_id"),
            calendar_id=calendar_id,
        )
        item.idea_json = {
            **idea,
            "google_calendar_event_id": res.event_id,
            "google_calendar_html_link": res.html_link,
            "google_calendar_synced_at": datetime.now(timezone.utc).isoformat(),
        }
        return res
    except Exception:
        return None
