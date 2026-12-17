"""Production workflows: publish_video_to_youtube and generate_ai_video.

Both pass through the autonomy gate:
- `publish_video_to_youtube` proposes `ActionType.PUBLISH_VIDEO` (respects `publish_human_floor`
  and High-stakes rules; increments `Workspace.publishes_so_far` atomically on success).
- `generate_ai_video` proposes `ActionType.GENERATE_VIDEO` (blocked if disabled, unpriced, or
  over budget; reserves video budget atomically before calling the provider).
"""

import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field, ValidationError, field_validator

from app.core.config import settings
from app.db.base import utcnow
from app.db.models import Asset, CalendarItem, Workspace
from app.db.repo import WorkspaceRepo
from app.gate.autonomy import ActionType, ProposedAction
from app.integrations import google_calendar, youtube_publish
from app.integrations.storage import get_asset_store
from app.tasks.runner import register_workflow
from app.video.base import VideoJobStatus, VideoRequest
from app.video.registry import get_video_provider
from app.workflows.context import (
    Draft,
    PayloadInvalid,
    WorkflowContext,
    register_executor,
    register_payload_validator,
)


# ------------------------------------------------------------------ params & payloads


class PublishVideoParams(BaseModel):
    calendar_item_id: uuid.UUID
    video_asset_id: Optional[uuid.UUID] = None
    thumbnail_asset_id: Optional[uuid.UUID] = None
    privacy_status: Optional[Literal["private", "unlisted", "public"]] = None
    publish_at: Optional[datetime] = None


class PublishVideoPayload(BaseModel):
    calendar_item_id: str
    video_asset_id: str
    thumbnail_asset_id: Optional[str] = None
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=5000)
    tags: list[str] = Field(default_factory=list, max_length=30)
    category_id: str = Field(default="22", max_length=16)
    privacy_status: Literal["private", "unlisted", "public"] = "private"
    publish_at: Optional[datetime] = None

    @field_validator("publish_at", mode="after")
    @classmethod
    def _utc(cls, v: Optional[datetime]) -> Optional[datetime]:
        return v if v is None or v.tzinfo else v.replace(tzinfo=timezone.utc)


class GenerateVideoParams(BaseModel):
    calendar_item_id: uuid.UUID
    prompt: Optional[str] = Field(default=None, max_length=4000)
    duration_seconds: int = Field(default=8, ge=4, le=60)


class GenerateVideoPayload(BaseModel):
    calendar_item_id: str
    prompt: str = Field(min_length=1, max_length=4000)
    duration_seconds: int = Field(default=8, ge=4, le=60)


# ------------------------------------------------------------------ indirections for tests


def get_publisher() -> youtube_publish.YouTubePublisher:
    return youtube_publish.get_youtube_publisher()


def fetch_media_bytes(url: str) -> tuple[bytes, str]:
    return youtube_publish.download_asset_bytes(url)


def _load_item_assets(db, workspace_id: uuid.UUID, item_id: uuid.UUID) -> list[Asset]:
    assets = WorkspaceRepo(db, Asset, workspace_id).list()
    matching = [a for a in assets if (a.metadata_json or {}).get("calendar_item_id") == str(item_id)]
    matching.sort(
        key=lambda a: (int((a.metadata_json or {}).get("version") or 1), a.created_at),
        reverse=True,
    )
    return matching


# ------------------------------------------------------------------ validators


def validate_publish_payload(payload: dict) -> dict:
    try:
        return PublishVideoPayload(**payload).model_dump(mode="json")
    except ValidationError as exc:
        raise PayloadInvalid(str(exc)) from exc


def validate_generate_video_payload(payload: dict) -> dict:
    try:
        return GenerateVideoPayload(**payload).model_dump(mode="json")
    except ValidationError as exc:
        raise PayloadInvalid(str(exc)) from exc


# ------------------------------------------------------------------ executors


def execute_publish_video(db, action, payload: dict) -> dict:
    p = validate_publish_payload(payload)
    ws = db.get(Workspace, action.workspace_id)
    if ws is None:
        raise LookupError("Workspace not found")

    item = WorkspaceRepo(db, CalendarItem, action.workspace_id).get(uuid.UUID(p["calendar_item_id"]))
    if item is None:
        raise LookupError("Calendar item not found in this workspace")

    asset_repo = WorkspaceRepo(db, Asset, action.workspace_id)
    video_asset = asset_repo.get(uuid.UUID(p["video_asset_id"]))
    if video_asset is None or video_asset.kind != "video":
        raise LookupError("Approved video asset not found in this workspace")
    video_url = (video_asset.metadata_json or {}).get("secure_url") or (video_asset.metadata_json or {}).get("url")
    if not video_url:
        raise RuntimeError("Video asset has no downloadable Cloudinary URL")

    access_token = youtube_publish.get_valid_youtube_access_token(ws, db)
    video_bytes, content_type = fetch_media_bytes(video_url)
    publisher = get_publisher()
    publish_at_iso = p.get("publish_at")

    published = publisher.upload_video(
        access_token,
        video_bytes,
        title=p["title"],
        description=p.get("description") or "",
        tags=p.get("tags") or [],
        category_id=p.get("category_id") or "22",
        privacy_status=p.get("privacy_status") or "private",
        publish_at=publish_at_iso,
        content_type=content_type if content_type.startswith("video/") else "video/mp4",
    )

    thumb_set = False
    if p.get("thumbnail_asset_id"):
        thumb_asset = asset_repo.get(uuid.UUID(p["thumbnail_asset_id"]))
        if thumb_asset is not None:
            thumb_url = (thumb_asset.metadata_json or {}).get("secure_url") or (thumb_asset.metadata_json or {}).get("url")
            if thumb_url:
                img_bytes, img_ct = fetch_media_bytes(thumb_url)
                publisher.set_thumbnail(
                    access_token,
                    published.video_id,
                    img_bytes,
                    content_type=img_ct if img_ct.startswith("image/") else "image/jpeg",
                )
                thumb_set = True

    is_scheduled = False
    publish_dt = None
    if publish_at_iso:
        publish_dt = datetime.fromisoformat(publish_at_iso)
        if publish_dt.tzinfo is None:
            publish_dt = publish_dt.replace(tzinfo=timezone.utc)
        is_scheduled = publish_dt > utcnow()

    new_status = "scheduled" if is_scheduled else "published"
    idea = dict(item.idea_json or {})
    idea["youtube_publish"] = {
        "video_id": published.video_id,
        "url": published.url,
        "privacy_status": published.privacy_status,
        "publish_at": published.publish_at,
        "published_at": utcnow().isoformat(),
        "thumbnail_set": thumb_set,
        "status": new_status,
    }
    item.idea_json = idea
    item.status = new_status

    # Patch the Google Calendar publish event with the live YouTube URL (best-effort).
    gcal_res = google_calendar.patch_publish_event_with_youtube_url(
        db, ws, item, published.url, publish_at=publish_dt
    )

    return {
        "youtube_video_id": published.video_id,
        "url": published.url,
        "privacy_status": published.privacy_status,
        "publish_at": published.publish_at,
        "status": new_status,
        "thumbnail_set": thumb_set,
        "google_calendar_updated": gcal_res is not None,
    }


def execute_generate_video(db, action, payload: dict) -> dict:
    p = validate_generate_video_payload(payload)
    item = WorkspaceRepo(db, CalendarItem, action.workspace_id).get(uuid.UUID(p["calendar_item_id"]))
    if item is None:
        raise LookupError("Calendar item not found in this workspace")

    provider = get_video_provider()
    req = VideoRequest(
        prompts=[{"prompt": p["prompt"], "duration_seconds": p["duration_seconds"]}],
        duration_seconds=p["duration_seconds"],
    )
    job = provider.submit(req)

    # Poll up to 5 minutes for completion (providers like Veo finish asynchronously).
    deadline = time.monotonic() + 300
    while job.status in (VideoJobStatus.PENDING, VideoJobStatus.RUNNING):
        if time.monotonic() > deadline:
            raise TimeoutError(f"AI video job {job.job_id} timed out")
        job = provider.poll(job)
        if job.status in (VideoJobStatus.PENDING, VideoJobStatus.RUNNING):
            time.sleep(2)
    if job.status is VideoJobStatus.FAILED:
        raise RuntimeError(job.error or "AI video generation failed")

    with tempfile.TemporaryDirectory() as tmp:
        local_path = provider.fetch(job, Path(tmp), f"{item.id}.mp4")
        video_bytes = local_path.read_bytes()

    stored = get_asset_store().upload_bytes(
        video_bytes, action.workspace_id, "video", resource_type="video"
    )
    existing = _load_item_assets(db, action.workspace_id, item.id)
    same_kind = [a for a in existing if a.kind == "video"]
    next_version = max((int((a.metadata_json or {}).get("version") or 0) for a in same_kind), default=0) + 1

    asset = WorkspaceRepo(db, Asset, action.workspace_id).add(
        kind="video",
        public_id=stored.public_id,
        source="ai",
        metadata_json={
            "calendar_item_id": str(item.id),
            "version": next_version,
            "secure_url": stored.url,
            "filename": f"ai-v{next_version}.mp4",
            "bytes": len(video_bytes),
            "duration": p["duration_seconds"],
            "format": "mp4",
            "resource_type": "video",
            "provider": provider.name,
            "provider_job_id": job.job_id,
            "uploaded_by_name": f"AI ({provider.name})",
        },
    )

    idea = dict(item.idea_json or {})
    review = dict(idea.get("review") or {"status": "none", "notes": []})
    review["status"] = "delivered"
    idea["review"] = review
    latest = dict(idea.get("latest_deliverables") or {})
    latest["video"] = str(asset.id)
    idea["latest_deliverables"] = latest
    item.idea_json = idea
    if item.status not in ("scheduled", "published"):
        item.status = "delivered"

    return {
        "asset_id": str(asset.id),
        "version": next_version,
        "public_id": stored.public_id,
        "url": stored.url,
    }


# ------------------------------------------------------------------ workflows


def publish_video_to_youtube(ctx: WorkflowContext) -> dict:
    db = ctx.db
    ws = db.get(Workspace, ctx.workspace_id)
    if ws is None or not ws.youtube_token:
        raise ValueError(
            "YouTube is not connected for this workspace. Connect your YouTube channel first."
        )

    params = PublishVideoParams(**ctx.params)
    item = WorkspaceRepo(db, CalendarItem, ctx.workspace_id).get(params.calendar_item_id)
    if item is None:
        raise LookupError("Calendar item not found in this workspace")

    idea = item.idea_json or {}
    review_status = (idea.get("review") or {}).get("status")
    if review_status != "approved":
        raise ValueError("Deliverable must be approved by the owner before pushing to YouTube")

    assets = _load_item_assets(db, ctx.workspace_id, item.id)
    yt_meta = dict(idea.get("youtube_metadata") or {})
    video_id = (
        str(params.video_asset_id)
        if params.video_asset_id
        else yt_meta.get("video_asset_id")
        or next((str(a.id) for a in assets if a.kind == "video"), None)
    )
    if not video_id:
        raise ValueError("No uploaded video deliverable found for this calendar item")

    thumb_id = (
        str(params.thumbnail_asset_id)
        if params.thumbnail_asset_id
        else yt_meta.get("thumbnail_asset_id")
        or next((str(a.id) for a in assets if a.kind == "thumbnail"), None)
    )

    creative = idea.get("creative") or {}
    titles = creative.get("titles") or []
    title = yt_meta.get("title") or (titles[0].get("title") if titles else None) or idea.get("title") or "Untitled video"
    description = yt_meta.get("description") or creative.get("description") or idea.get("hook") or ""
    tags = yt_meta.get("tags") or creative.get("tags") or idea.get("keywords") or []
    privacy = params.privacy_status or yt_meta.get("privacy_status") or "private"
    publish_at = params.publish_at or yt_meta.get("publish_at")

    payload = PublishVideoPayload(
        calendar_item_id=str(item.id),
        video_asset_id=video_id,
        thumbnail_asset_id=thumb_id,
        title=str(title)[:100],
        description=str(description)[:5000],
        tags=[str(t) for t in tags][:30],
        category_id=str(yt_meta.get("category_id") or "22"),
        privacy_status=privacy,
        publish_at=publish_at,
    ).model_dump(mode="json")

    def gen(_feedback: Optional[str]) -> Draft:
        return Draft(
            ProposedAction(
                type=ActionType.PUBLISH_VIDEO,
                summary=f"Push to YouTube ({privacy}): {payload['title']}",
                payload=payload,
            ),
            content=f"{payload['title']}\n{payload['description']}\n{', '.join(payload['tags'])}",
        )

    out = ctx.propose("publish:1", gen)
    if out.status == "executed":
        return out.result
    return {"stopped": out.status, "reason": out.reason or out.note or ""}


def generate_ai_video(ctx: WorkflowContext) -> dict:
    db = ctx.db
    params = GenerateVideoParams(**ctx.params)
    item = WorkspaceRepo(db, CalendarItem, ctx.workspace_id).get(params.calendar_item_id)
    if item is None:
        raise LookupError("Calendar item not found in this workspace")

    idea = item.idea_json or {}
    pack = idea.get("video_prompt_pack") or {}
    prompt_text = (
        (params.prompt or "").strip()
        or str(pack.get("export_prompt") or "").strip()
        or " ".join(
            part for part in (idea.get("title"), idea.get("hook")) if part
        ).strip()
    )
    if not prompt_text:
        raise ValueError("No video prompt available; generate a Video Prompt Pack first")

    provider = get_video_provider()
    est_cost = provider.estimate_cost_usd(
        VideoRequest(
            prompts=[{"prompt": prompt_text, "duration_seconds": params.duration_seconds}],
            duration_seconds=params.duration_seconds,
        )
    )
    payload = GenerateVideoPayload(
        calendar_item_id=str(item.id),
        prompt=prompt_text[:4000],
        duration_seconds=params.duration_seconds,
    ).model_dump(mode="json")

    def gen(_feedback: Optional[str]) -> Draft:
        return Draft(
            ProposedAction(
                type=ActionType.GENERATE_VIDEO,
                summary=f"Generate AI video ({params.duration_seconds}s): {idea.get('title', 'video')}",
                payload=payload,
                estimated_cost_usd=est_cost,
            ),
            content=prompt_text,
        )

    out = ctx.propose("generate_video:1", gen)
    if out.status == "executed":
        return out.result
    return {"stopped": out.status, "reason": out.reason or out.note or ""}


register_executor(ActionType.PUBLISH_VIDEO, execute_publish_video)
register_payload_validator(ActionType.PUBLISH_VIDEO, validate_publish_payload)
register_executor(ActionType.GENERATE_VIDEO, execute_generate_video)
register_payload_validator(ActionType.GENERATE_VIDEO, validate_generate_video_payload)
register_workflow("publish_video_to_youtube", publish_video_to_youtube, params_model=PublishVideoParams)
register_workflow("generate_ai_video", generate_ai_video, params_model=GenerateVideoParams)
