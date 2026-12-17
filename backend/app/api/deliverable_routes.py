"""Production studio routes: Cloudinary deliverables, review gate, AI prompt packs, YouTube metadata."""

import uuid
from datetime import datetime, timezone
from typing import Any, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator

from app.agents.video_prompt import VideoPromptAgent
from app.api.brief_routes import BriefOut, _out as brief_to_out
from app.api.calendar_routes import CalendarItemOut
from app.api.deps import WorkspaceContext, owner_ctx, workspace_ctx
from app.auth import google
from app.comms import briefs as comms
from app.db.base import utcnow
from app.db.models import Asset, Brief, BriefStatus, CalendarItem, Notification
from app.db.repo import WorkspaceRepo
from app.integrations.storage import get_asset_store
from app.memory.service import workspace_context
from app.tasks import dispatch

router = APIRouter(tags=["production"])

DeliverableKind = Literal["video", "thumbnail", "captions"]
DeliverableSource = Literal["editor", "ai", "owner"]
ReviewStatus = Literal["in_review", "changes_requested", "approved"]
PrivacyStatus = Literal["private", "unlisted", "public"]

_RESOURCE_TYPE: dict[str, str] = {
    "video": "video",
    "thumbnail": "image",
    "captions": "raw",
}


def get_video_prompt_agent() -> VideoPromptAgent:
    """Indirection point for tests."""
    return VideoPromptAgent()


# ------------------------------------------------------------------ schemas


class SignUploadRequest(BaseModel):
    kind: DeliverableKind = "video"


class SignUploadOut(BaseModel):
    upload_url: str
    cloud_name: str
    api_key: str
    timestamp: int
    signature: str
    folder: str
    resource_type: str
    tags: str


class RegisterDeliverableIn(BaseModel):
    kind: DeliverableKind
    source: Optional[DeliverableSource] = None
    public_id: str = Field(min_length=1, max_length=512)
    secure_url: str = Field(min_length=1, max_length=2000)
    filename: str = Field(default="", max_length=255)
    bytes: Optional[int] = Field(default=None, ge=0)
    duration: Optional[float] = Field(default=None, ge=0)
    format: str = Field(default="", max_length=32)
    notes: str = Field(default="", max_length=2000)


class DeliverableOut(BaseModel):
    id: uuid.UUID
    kind: str
    source: str
    public_id: str
    version: int
    url: str
    filename: str = ""
    bytes: Optional[int] = None
    duration: Optional[float] = None
    format: str = ""
    notes: str = ""
    uploaded_by_name: str = ""
    created_at: datetime


class ReviewIn(BaseModel):
    status: ReviewStatus
    note: str = Field(default="", max_length=2000)
    timestamp_sec: Optional[int] = Field(default=None, ge=0)


class YouTubeMetadataIn(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    category_id: str = Field(default="22", max_length=16)
    privacy_status: PrivacyStatus = "private"
    publish_at: Optional[datetime] = None
    video_asset_id: Optional[str] = None
    thumbnail_asset_id: Optional[str] = None

    @field_validator("publish_at", mode="after")
    @classmethod
    def _utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


class PromptPackIn(BaseModel):
    aspect_ratio: Literal["16:9", "9:16", "1:1"] = "16:9"
    duration_seconds: int = Field(default=60, ge=8, le=1800)


class YouTubeStatusOut(BaseModel):
    connected: bool
    channel_title: Optional[str] = None
    oauth_configured: bool


class ProductionPanelOut(BaseModel):
    item: CalendarItemOut
    brief: Optional[BriefOut] = None
    deliverables: list[DeliverableOut] = Field(default_factory=list)
    ai_video_prompt_pack: Optional[dict[str, Any]] = None
    review: dict[str, Any] = Field(default_factory=dict)
    youtube_metadata: dict[str, Any] = Field(default_factory=dict)
    youtube_publish: Optional[dict[str, Any]] = None
    google_calendar: dict[str, Any] = Field(default_factory=dict)


# ------------------------------------------------------------------ helpers


def _load_item_and_brief(
    ctx: WorkspaceContext, item_id: str, *, require_editor_assignment: bool = True
) -> tuple[CalendarItem, Optional[Brief]]:
    try:
        iid = uuid.UUID(item_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Calendar item not found")
    item = WorkspaceRepo(ctx.db, CalendarItem, ctx.workspace.id).get(iid)
    if item is None:
        raise HTTPException(status_code=404, detail="Calendar item not found")
    briefs = WorkspaceRepo(ctx.db, Brief, ctx.workspace.id).list(calendar_item_id=item.id)
    briefs.sort(key=lambda b: b.created_at, reverse=True)
    brief = briefs[0] if briefs else None
    if not ctx.is_owner and require_editor_assignment:
        if brief is None or brief.editor_id != ctx.user.id:
            raise HTTPException(status_code=403, detail="Only the owner or assigned editor can modify deliverables")
    return item, brief


def _item_assets(db, workspace_id: uuid.UUID, item_id: uuid.UUID) -> list[Asset]:
    assets = WorkspaceRepo(db, Asset, workspace_id).list()
    matching = [a for a in assets if (a.metadata_json or {}).get("calendar_item_id") == str(item_id)]
    matching.sort(
        key=lambda a: (int((a.metadata_json or {}).get("version") or 1), a.created_at),
        reverse=True,
    )
    return matching


def _asset_to_out(asset: Asset) -> DeliverableOut:
    meta = asset.metadata_json or {}
    return DeliverableOut(
        id=asset.id,
        kind=asset.kind,
        source=asset.source,
        public_id=asset.public_id,
        version=int(meta.get("version") or 1),
        url=str(meta.get("secure_url") or meta.get("url") or ""),
        filename=str(meta.get("filename") or ""),
        bytes=meta.get("bytes"),
        duration=meta.get("duration"),
        format=str(meta.get("format") or ""),
        notes=str(meta.get("notes") or ""),
        uploaded_by_name=str(meta.get("uploaded_by_name") or ""),
        created_at=asset.created_at,
    )


def _default_youtube_metadata(item: CalendarItem, assets: list[Asset]) -> dict[str, Any]:
    idea = item.idea_json or {}
    existing = dict(idea.get("youtube_metadata") or {})
    creative = idea.get("creative") or {}
    titles = creative.get("titles") or []
    default_title = (titles[0].get("title") if titles else None) or idea.get("title") or "Untitled video"
    default_desc = creative.get("description") or idea.get("hook") or ""
    default_tags = list(creative.get("tags") or idea.get("keywords") or [])[:30]
    latest_video = next((a for a in assets if a.kind == "video"), None)
    latest_thumb = next((a for a in assets if a.kind == "thumbnail"), None)
    scheduled_iso = (
        item.scheduled_for.isoformat()
        if item.scheduled_for is not None
        else None
    )
    return {
        "title": existing.get("title") or str(default_title)[:100],
        "description": existing.get("description") if "description" in existing else str(default_desc)[:5000],
        "tags": existing.get("tags") if "tags" in existing else default_tags,
        "category_id": existing.get("category_id") or "22",
        "privacy_status": existing.get("privacy_status") or "private",
        "publish_at": existing.get("publish_at") if "publish_at" in existing else scheduled_iso,
        "video_asset_id": existing.get("video_asset_id") or (str(latest_video.id) if latest_video else None),
        "thumbnail_asset_id": existing.get("thumbnail_asset_id") or (str(latest_thumb.id) if latest_thumb else None),
        "locked": bool(existing.get("locked", False)),
    }


def _build_panel(ctx: WorkspaceContext, item: CalendarItem, brief: Optional[Brief]) -> ProductionPanelOut:
    assets = _item_assets(ctx.db, ctx.workspace.id, item.id)
    idea = item.idea_json or {}
    review = dict(idea.get("review") or {"status": "none", "notes": []})
    if "notes" not in review:
        review["notes"] = []
    if "status" not in review:
        review["status"] = "none"
    gcal = {
        "event_id": idea.get("google_calendar_event_id"),
        "html_link": idea.get("google_calendar_html_link"),
        "synced_at": idea.get("google_calendar_synced_at"),
        "deadline_event_id": idea.get("google_calendar_deadline_event_id"),
        "deadline_html_link": idea.get("google_calendar_deadline_html_link"),
    }
    return ProductionPanelOut(
        item=CalendarItemOut.model_validate(item),
        brief=brief_to_out(ctx.db, ctx.workspace.id, brief) if brief else None,
        deliverables=[_asset_to_out(a) for a in assets],
        ai_video_prompt_pack=idea.get("video_prompt_pack"),
        review=review,
        youtube_metadata=_default_youtube_metadata(item, assets),
        youtube_publish=idea.get("youtube_publish"),
        google_calendar=gcal,
    )


# ------------------------------------------------------------------ endpoints


@router.get("/workspaces/{workspace_id}/calendar/{item_id}/production", response_model=ProductionPanelOut)
def get_production_panel(item_id: str, ctx: WorkspaceContext = Depends(workspace_ctx)):
    item, brief = _load_item_and_brief(ctx, item_id, require_editor_assignment=False)
    if not ctx.is_owner and (brief is None or brief.editor_id != ctx.user.id):
        # Non-assigned editors can still view item details on calendar, but hide private brief if not theirs.
        brief = None
    return _build_panel(ctx, item, brief)


@router.post("/workspaces/{workspace_id}/calendar/{item_id}/deliverables/sign", response_model=SignUploadOut)
def sign_deliverable_upload(
    item_id: str, body: SignUploadRequest, ctx: WorkspaceContext = Depends(workspace_ctx)
):
    _load_item_and_brief(ctx, item_id)
    try:
        store = get_asset_store()
        signed = store.sign_direct_upload(
            ctx.workspace.id, body.kind, resource_type=_RESOURCE_TYPE[body.kind]
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return SignUploadOut(**signed.__dict__)


@router.post("/workspaces/{workspace_id}/calendar/{item_id}/deliverables", response_model=DeliverableOut, status_code=201)
def register_deliverable(
    item_id: str, body: RegisterDeliverableIn, ctx: WorkspaceContext = Depends(workspace_ctx)
):
    item, brief = _load_item_and_brief(ctx, item_id)
    existing = _item_assets(ctx.db, ctx.workspace.id, item.id)
    same_kind = [a for a in existing if a.kind == body.kind]
    next_version = max((int((a.metadata_json or {}).get("version") or 0) for a in same_kind), default=0) + 1
    source = body.source or ("owner" if ctx.is_owner else "editor")
    uploader_name = ctx.user.name or ctx.user.email

    asset = WorkspaceRepo(ctx.db, Asset, ctx.workspace.id).add(
        kind=body.kind,
        public_id=body.public_id,
        source=source,
        metadata_json={
            "calendar_item_id": str(item.id),
            "brief_id": str(brief.id) if brief else None,
            "version": next_version,
            "secure_url": body.secure_url,
            "filename": body.filename,
            "bytes": body.bytes,
            "duration": body.duration,
            "format": body.format,
            "resource_type": _RESOURCE_TYPE[body.kind],
            "notes": body.notes,
            "uploaded_by": str(ctx.user.id),
            "uploaded_by_name": uploader_name,
        },
    )

    idea = dict(item.idea_json or {})
    latest = dict(idea.get("latest_deliverables") or {})
    latest[body.kind] = str(asset.id)
    idea["latest_deliverables"] = latest

    # Update YouTube metadata pointer to newest video/thumbnail automatically if not yet published.
    if not idea.get("youtube_publish"):
        yt_meta = dict(idea.get("youtube_metadata") or {})
        if body.kind == "video":
            yt_meta["video_asset_id"] = str(asset.id)
            yt_meta["locked"] = False  # new cut requires re-approval before locking metadata
        elif body.kind == "thumbnail":
            yt_meta["thumbnail_asset_id"] = str(asset.id)
        idea["youtube_metadata"] = yt_meta

    emails = []
    if body.kind == "video":
        review = dict(idea.get("review") or {"status": "none", "notes": []})
        notes = list(review.get("notes") or [])
        if body.notes.strip():
            notes.append(
                {
                    "author": uploader_name,
                    "role": source,
                    "text": f"[v{next_version} upload] {body.notes.strip()}",
                    "timestamp_sec": None,
                    "created_at": utcnow().isoformat(),
                }
            )
        review["status"] = "delivered"
        review["notes"] = notes
        idea["review"] = review
        if item.status not in ("scheduled", "published"):
            item.status = "delivered"

        # If an editor uploads a video deliverable, mark their open brief submitted and notify owners.
        if brief is not None and not ctx.is_owner and brief.status in (
            BriefStatus.ASSIGNED.value,
            BriefStatus.IN_PROGRESS.value,
            BriefStatus.CHANGES_REQUESTED.value,
        ):
            brief.status = BriefStatus.SUBMITTED.value
            brief.submitted_at = utcnow()
            title = idea.get("title", "video")
            emails = comms.notify_owners(
                ctx.db,
                ctx.workspace,
                brief,
                "brief_submitted",
                f"Editor uploaded v{next_version}: {title}",
                f"{uploader_name} uploaded video v{next_version} for review.",
            )

    item.idea_json = idea
    ctx.db.commit()
    for e in emails:
        dispatch.enqueue_email(e.to, e.subject, e.html)
    return _asset_to_out(asset)


@router.get("/workspaces/{workspace_id}/calendar/{item_id}/deliverables", response_model=list[DeliverableOut])
def list_deliverables(item_id: str, ctx: WorkspaceContext = Depends(workspace_ctx)):
    item, _ = _load_item_and_brief(ctx, item_id, require_editor_assignment=False)
    return [_asset_to_out(a) for a in _item_assets(ctx.db, ctx.workspace.id, item.id)]


@router.post("/workspaces/{workspace_id}/calendar/{item_id}/review", response_model=ProductionPanelOut)
def review_deliverable(item_id: str, body: ReviewIn, ctx: WorkspaceContext = Depends(owner_ctx)):
    item, brief = _load_item_and_brief(ctx, item_id)
    assets = _item_assets(ctx.db, ctx.workspace.id, item.id)
    if body.status == "approved" and not any(a.kind == "video" for a in assets):
        raise HTTPException(status_code=422, detail="Upload at least one video deliverable before approving")

    idea = dict(item.idea_json or {})
    review = dict(idea.get("review") or {"status": "none", "notes": []})
    notes = list(review.get("notes") or [])
    if body.note.strip():
        notes.append(
            {
                "author": ctx.user.name or ctx.user.email,
                "role": "owner",
                "text": body.note.strip(),
                "timestamp_sec": body.timestamp_sec,
                "created_at": utcnow().isoformat(),
            }
        )
    review["status"] = body.status
    review["notes"] = notes
    review["updated_at"] = utcnow().isoformat()
    idea["review"] = review

    emails = []
    if body.status == "in_review":
        item.status = "in_review"
    elif body.status == "changes_requested":
        item.status = "changes_requested"
        if brief is not None:
            brief.status = BriefStatus.CHANGES_REQUESTED.value
            if brief.editor_id:
                editor = comms.member_user(ctx.db, ctx.workspace.id, brief.editor_id)
                if editor is not None:
                    title = idea.get("title", "video")
                    ts_prefix = f"[{body.timestamp_sec}s] " if body.timestamp_sec is not None else ""
                    msg = f"{ts_prefix}{body.note.strip() or 'Please review feedback and upload a revised cut.'}"
                    WorkspaceRepo(ctx.db, Notification, ctx.workspace.id).add(
                        user_id=editor.id,
                        kind="changes_requested",
                        title=f"Changes requested: {title}",
                        body=msg,
                        link=f"/workspaces/{ctx.workspace.id}/calendar/{item.id}",
                    )
                    emails.append(
                        comms.notify_followup(
                            ctx.db,
                            ctx.workspace,
                            brief,
                            editor,
                            "changes_requested",
                            f"Changes requested on {title}",
                            msg,
                        )
                    )
    elif body.status == "approved":
        item.status = "approved"
        if brief is not None:
            brief.status = BriefStatus.DONE.value
        yt_meta = _default_youtube_metadata(item, assets)
        yt_meta["locked"] = True
        idea["youtube_metadata"] = yt_meta

    item.idea_json = idea
    ctx.db.commit()
    for e in emails:
        dispatch.enqueue_email(e.to, e.subject, e.html)
    return _build_panel(ctx, item, brief)


@router.put("/workspaces/{workspace_id}/calendar/{item_id}/youtube-metadata", response_model=ProductionPanelOut)
def update_youtube_metadata(
    item_id: str, body: YouTubeMetadataIn, ctx: WorkspaceContext = Depends(owner_ctx)
):
    item, brief = _load_item_and_brief(ctx, item_id)
    idea = dict(item.idea_json or {})
    meta = body.model_dump(mode="json")
    meta["locked"] = (idea.get("review") or {}).get("status") == "approved"
    idea["youtube_metadata"] = meta
    item.idea_json = idea
    ctx.db.commit()
    return _build_panel(ctx, item, brief)


@router.post("/workspaces/{workspace_id}/calendar/{item_id}/ai-video/prompt-pack", response_model=ProductionPanelOut)
def generate_video_prompt_pack(
    item_id: str, body: PromptPackIn, ctx: WorkspaceContext = Depends(owner_ctx)
):
    item, brief = _load_item_and_brief(ctx, item_id)
    pack = get_video_prompt_agent().generate(
        workspace_context(ctx.db, ctx.workspace),
        item.idea_json or {},
        brief.body_json if brief else None,
        aspect_ratio=body.aspect_ratio,
        duration_seconds=body.duration_seconds,
    )
    idea = dict(item.idea_json or {})
    idea["video_prompt_pack"] = {
        **pack.model_dump(),
        "generated_at": utcnow().isoformat(),
    }
    item.idea_json = idea
    ctx.db.commit()
    return _build_panel(ctx, item, brief)


@router.get("/workspaces/{workspace_id}/youtube/status", response_model=YouTubeStatusOut)
def youtube_status(ctx: WorkspaceContext = Depends(workspace_ctx)):
    return YouTubeStatusOut(
        connected=bool(ctx.workspace.youtube_token),
        channel_title=ctx.workspace.youtube_channel_title,
        oauth_configured=google.oauth_configured(),
    )


@router.delete("/workspaces/{workspace_id}/youtube", status_code=204)
def disconnect_youtube(ctx: WorkspaceContext = Depends(owner_ctx)):
    ctx.workspace.youtube_token = None
    ctx.workspace.youtube_channel_title = None
    ctx.db.commit()
