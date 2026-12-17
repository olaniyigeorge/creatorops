"""sync_google_calendar: push scheduled content calendar items to Google Calendar.

Routine action, so:
- Low autonomy: escalates to an Approval showing every event to create/update before syncing.
- Medium / High autonomy: syncs immediately on click, with full Run/Action audit trail.
"""

import uuid
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.db.base import utcnow
from app.db.models import CalendarItem, Workspace
from app.db.repo import WorkspaceRepo
from app.gate.autonomy import ActionType, ProposedAction
from app.integrations import google_calendar
from app.schemas.strategy import MAX_CALENDAR_ITEMS
from app.tasks.runner import register_workflow
from app.workflows.context import (
    Draft,
    PayloadInvalid,
    WorkflowContext,
    register_executor,
    register_payload_validator,
)


class SyncGoogleCalendarParams(BaseModel):
    calendar_item_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_CALENDAR_ITEMS)


class GoogleCalendarEventItem(BaseModel):
    calendar_item_id: str
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=4000)
    scheduled_for: datetime
    duration_minutes: int = Field(default=60, ge=15, le=480)
    existing_event_id: Optional[str] = None

    @field_validator("scheduled_for", mode="after")
    @classmethod
    def _utc(cls, v: datetime) -> datetime:
        return v if v.tzinfo else v.replace(tzinfo=timezone.utc)


class GoogleCalendarSyncPayload(BaseModel):
    events: list[GoogleCalendarEventItem] = Field(min_length=1, max_length=MAX_CALENDAR_ITEMS)


def get_calendar_client() -> google_calendar.GoogleCalendarClient:
    """Indirection point for tests."""
    return google_calendar.get_calendar_client()


def _build_description(item: CalendarItem) -> str:
    idea = item.idea_json or {}
    parts: list[str] = []
    if idea.get("hook"):
        parts.append(str(idea["hook"]))
    meta: list[str] = []
    if idea.get("format"):
        meta.append(f"Format: {idea['format']}")
    keywords = idea.get("keywords") or []
    if keywords:
        meta.append("Keywords: " + ", ".join(str(k) for k in keywords))
    if meta:
        parts.append("\n".join(meta))
    parts.append("Synced from CreatorOps.")
    return "\n\n".join(parts)[:4000]


# ------------------------------------------------------------- payload validation


def validate_sync_payload(payload: dict) -> dict:
    try:
        return GoogleCalendarSyncPayload(**payload).model_dump(mode="json")
    except ValidationError as exc:
        raise PayloadInvalid(str(exc)) from exc


# ---------------------------------------------------------------------- executor


def execute_sync_google_calendar(db, action, payload: dict) -> dict:
    p = validate_sync_payload(payload)
    ws = db.get(Workspace, action.workspace_id)
    if ws is None:
        raise LookupError("Workspace not found")

    access_token, calendar_id = google_calendar.get_valid_access_token(ws, db)
    client = get_calendar_client()
    repo = WorkspaceRepo(db, CalendarItem, action.workspace_id)
    now_iso = utcnow().isoformat()

    created = 0
    updated = 0
    synced_events: list[dict] = []

    for ev in p["events"]:
        item = repo.get(uuid.UUID(ev["calendar_item_id"]))
        if item is None:
            raise LookupError(f"Calendar item {ev['calendar_item_id']} not found in this workspace")
        idea = dict(item.idea_json or {})
        existing_id = ev.get("existing_event_id") or idea.get("google_calendar_event_id")
        res = client.upsert_event(
            access_token,
            title=ev["title"],
            description=ev.get("description") or "",
            scheduled_for=datetime.fromisoformat(ev["scheduled_for"]),
            duration_minutes=ev.get("duration_minutes", 60),
            existing_event_id=existing_id,
            calendar_id=calendar_id,
        )
        if res.action == "updated":
            updated += 1
        else:
            created += 1
        item.idea_json = {
            **idea,
            "google_calendar_event_id": res.event_id,
            "google_calendar_html_link": res.html_link,
            "google_calendar_synced_at": now_iso,
        }
        synced_events.append(
            {
                "calendar_item_id": str(item.id),
                "title": ev["title"],
                "event_id": res.event_id,
                "html_link": res.html_link,
                "action": res.action,
            }
        )

    return {
        "synced": len(synced_events),
        "created": created,
        "updated": updated,
        "events": synced_events,
    }


# --------------------------------------------------------------------- the workflow


def sync_google_calendar(ctx: WorkflowContext) -> dict:
    db = ctx.db
    ws = db.get(Workspace, ctx.workspace_id)
    if ws is None or not ws.google_calendar_token:
        raise ValueError(
            "Google Calendar is not connected for this workspace. Connect it on the Calendar page first."
        )

    params = SyncGoogleCalendarParams(**ctx.params)
    repo = WorkspaceRepo(db, CalendarItem, ctx.workspace_id)
    if params.calendar_item_ids:
        items = []
        for iid in params.calendar_item_ids:
            item = repo.get(iid)
            if item is None:
                raise LookupError(f"Calendar item {iid} not found in this workspace")
            items.append(item)
    else:
        items = repo.list()

    scheduled = [i for i in items if i.scheduled_for is not None]
    scheduled.sort(key=lambda i: i.scheduled_for)
    if not scheduled:
        raise ValueError("No scheduled calendar items to sync to Google Calendar")

    events = [
        GoogleCalendarEventItem(
            calendar_item_id=str(item.id),
            title=(item.idea_json or {}).get("title") or "Untitled video",
            description=_build_description(item),
            scheduled_for=item.scheduled_for,
            existing_event_id=(item.idea_json or {}).get("google_calendar_event_id"),
        )
        for item in scheduled[:MAX_CALENDAR_ITEMS]
    ]
    payload = GoogleCalendarSyncPayload(events=events).model_dump(mode="json")
    n = len(events)
    summary = (
        f"Sync '{events[0].title}' to Google Calendar"
        if n == 1
        else f"Sync {n} calendar items to Google Calendar"
    )

    def gen(_feedback: Optional[str]) -> Draft:
        return Draft(
            ProposedAction(
                type=ActionType.SYNC_GOOGLE_CALENDAR,
                summary=summary,
                payload=payload,
            ),
            content=None,  # already-approved calendar content; governed directly by autonomy level
        )

    out = ctx.propose("sync:1", gen)
    if out.status == "executed":
        return out.result
    return {"stopped": out.status, "reason": out.reason or out.note or ""}


register_executor(ActionType.SYNC_GOOGLE_CALENDAR, execute_sync_google_calendar)
register_payload_validator(ActionType.SYNC_GOOGLE_CALENDAR, validate_sync_payload)
register_workflow("sync_google_calendar", sync_google_calendar, params_model=SyncGoogleCalendarParams)
