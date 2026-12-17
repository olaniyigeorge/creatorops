import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.agents.video_prompt import VideoPromptPack, VideoScenePrompt
from app.api import deliverable_routes
from app.auth import google
from app.auth.security import encrypt_secret
from app.db import models as m
from app.db.repo import WorkspaceRepo
from app.integrations import google_calendar, storage, youtube_publish
from app.video.base import VideoJob, VideoJobStatus
from app.workflows import production_flow
from tests.conftest import make_client_for, make_user, new_workspace


class FakeAssetStore(storage.AssetStore):
    def upload_bytes(self, data, workspace_id, kind, resource_type="image"):
        return storage.StoredAsset(
            public_id=f"creatorops/{workspace_id}/{kind}/fake123",
            url=f"https://res.cloudinary.com/demo/{resource_type}/upload/fake123.mp4",
        )

    def sign_direct_upload(self, workspace_id, kind, resource_type="video"):
        return storage.SignedUploadParams(
            upload_url=f"https://api.cloudinary.com/v1_1/demo/{resource_type}/upload",
            cloud_name="demo",
            api_key="test-key",
            timestamp=1700000000,
            signature="sig123",
            folder=f"creatorops/{workspace_id}/{kind}",
            resource_type=resource_type,
            tags=f"{workspace_id},{kind}",
        )


class FakePublisher:
    def __init__(self):
        self.uploads = []
        self.thumbnails = []

    def upload_video(self, access_token, video_bytes, **kwargs):
        self.uploads.append({"access_token": access_token, "bytes": len(video_bytes), **kwargs})
        return youtube_publish.PublishedVideo(
            video_id="yt_vid_999",
            url="https://www.youtube.com/watch?v=yt_vid_999",
            privacy_status=kwargs.get("privacy_status", "private"),
            publish_at=kwargs.get("publish_at"),
        )

    def set_thumbnail(self, access_token, video_id, image_bytes, content_type="image/jpeg"):
        self.thumbnails.append({"video_id": video_id, "bytes": len(image_bytes), "content_type": content_type})


class FakeVideoProvider:
    name = "fake_veo"

    def estimate_cost_usd(self, request):
        return 2.0

    def submit(self, request):
        return VideoJob(job_id="op_1", provider=self.name, status=VideoJobStatus.RUNNING, estimated_cost_usd=2.0)

    def poll(self, job):
        return job.model_copy(update={"status": VideoJobStatus.SUCCEEDED})

    def fetch(self, job, dest_dir: Path, filename: str) -> Path:
        out = dest_dir / filename
        out.write_bytes(b"fake-mp4-bytes")
        return out


class FakeCalendarClient:
    def __init__(self):
        self.calls = []

    def upsert_event(self, access_token, **kwargs):
        self.calls.append(kwargs)
        eid = kwargs.get("existing_event_id") or f"ev_{len(self.calls)}"
        return google_calendar.SyncedEvent(
            event_id=eid,
            html_link=f"https://calendar.google.com/event?eid={eid}",
            action="updated" if kwargs.get("existing_event_id") else "created",
        )


def _seed_item_and_editor(client, engine, db, wid: str):
    item = WorkspaceRepo(db, m.CalendarItem, uuid.UUID(wid)).add(
        idea_json={
            "title": "What Happens When You Click a Suspicious Link?",
            "hook": "In 3 seconds your browser does 5 hidden things.",
            "format": "story",
            "keywords": ["phishing", "cybersecurity"],
            "creative": {
                "titles": [{"title": "What REALLY Happens When You Click a Phishing Link", "angle": "curiosity"}],
                "description": "Full animated breakdown of a phishing click.",
                "tags": ["phishing", "infosec"],
                "thumbnail_concepts": ["Glowing red link over dark browser"],
                "video_plan": ["Scene 1: Mouse hovers over link"],
            },
        },
        scheduled_for=datetime(2026, 12, 24, 15, 0, tzinfo=timezone.utc),
        status="briefed",
    )
    inv_token = client.post(f"/workspaces/{wid}/invitations", json={"email": "editor@x.co"}).json()["token"]
    ed_user = make_user(db, "editor@x.co", "Ed")
    ed_client = make_client_for(engine, ed_user)
    ed_client.post("/invitations/accept", json={"token": inv_token})

    brief = WorkspaceRepo(db, m.Brief, uuid.UUID(wid)).add(
        calendar_item_id=item.id,
        editor_id=ed_user.id,
        due_at=datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc),
        status=m.BriefStatus.ASSIGNED.value,
        body_json={
            "objective": "Explain phishing visually",
            "outline": [{"heading": "Intro", "notes": "Fast hook"}],
            "shot_list": ["Browser animation"],
            "references": [],
            "deliverables": ["1080p MP4"],
            "editor_notes": "Keep it snappy",
        },
    )
    db.commit()
    return item, brief, ed_user, ed_client


def _connect_youtube_and_gcal(db, wid: str):
    ws = db.get(m.Workspace, uuid.UUID(wid))
    exp = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    ws.youtube_token = encrypt_secret({"access_token": "yt-tok", "refresh_token": "yt-ref", "expires_at": exp})
    ws.youtube_channel_title = "Cyber Animation"
    ws.google_calendar_token = encrypt_secret(
        {"access_token": "gc-tok", "refresh_token": "gc-ref", "expires_at": exp, "calendar_id": "primary"}
    )
    ws.google_calendar_email = "creator@example.com"
    db.commit()


def test_end_to_end_deliverables_review_and_youtube_publish(client, engine, db, worker, monkeypatch):
    fake_store = FakeAssetStore()
    fake_pub = FakePublisher()
    fake_cal = FakeCalendarClient()
    monkeypatch.setattr(deliverable_routes, "get_asset_store", lambda: fake_store)
    monkeypatch.setattr(production_flow, "get_publisher", lambda: fake_pub)
    monkeypatch.setattr(production_flow, "fetch_media_bytes", lambda url: (b"media-data", "video/mp4"))
    monkeypatch.setattr(google_calendar, "get_calendar_client", lambda: fake_cal)

    wid, _ = new_workspace(client, db, "high")
    _connect_youtube_and_gcal(db, wid)
    item, brief, ed_user, ed_client = _seed_item_and_editor(client, engine, db, wid)

    # 1. Editor signs & uploads v1 video + thumbnail to Cloudinary.
    sign = ed_client.post(f"/workspaces/{wid}/calendar/{item.id}/deliverables/sign", json={"kind": "video"})
    assert sign.status_code == 200 and sign.json()["signature"] == "sig123"

    v1 = ed_client.post(
        f"/workspaces/{wid}/calendar/{item.id}/deliverables",
        json={
            "kind": "video",
            "public_id": "creatorops/v1",
            "secure_url": "https://res.cloudinary.com/demo/video/upload/v1.mp4",
            "filename": "cut-v1.mp4",
            "bytes": 4_200_000,
            "duration": 62.0,
            "notes": "First cut",
        },
    )
    assert v1.status_code == 201 and v1.json()["version"] == 1 and v1.json()["source"] == "editor"

    thumb = ed_client.post(
        f"/workspaces/{wid}/calendar/{item.id}/deliverables",
        json={
            "kind": "thumbnail",
            "public_id": "creatorops/thumb1",
            "secure_url": "https://res.cloudinary.com/demo/image/upload/t1.png",
            "filename": "thumb.png",
        },
    )
    assert thumb.status_code == 201 and thumb.json()["version"] == 1

    # Brief automatically marked submitted on editor upload.
    assert client.get(f"/workspaces/{wid}/briefs/{brief.id}").json()["status"] == "submitted"

    # 2. Owner requests changes with a timestamped note -> brief moves to changes_requested & editor notified.
    rev = client.post(
        f"/workspaces/{wid}/calendar/{item.id}/review",
        json={"status": "changes_requested", "note": "Tighten the intro", "timestamp_sec": 12},
    )
    assert rev.status_code == 200
    assert rev.json()["review"]["status"] == "changes_requested"
    assert rev.json()["review"]["notes"][-1]["timestamp_sec"] == 12
    assert client.get(f"/workspaces/{wid}/briefs/{brief.id}").json()["status"] == "changes_requested"
    assert len(ed_client.get(f"/workspaces/{wid}/notifications").json()) >= 1

    # 3. Editor uploads v2 -> Owner approves -> YouTube metadata locked & pre-filled from Creative.
    v2 = ed_client.post(
        f"/workspaces/{wid}/calendar/{item.id}/deliverables",
        json={
            "kind": "video",
            "public_id": "creatorops/v2",
            "secure_url": "https://res.cloudinary.com/demo/video/upload/v2.mp4",
            "filename": "cut-v2.mp4",
        },
    )
    assert v2.status_code == 201 and v2.json()["version"] == 2

    approved = client.post(
        f"/workspaces/{wid}/calendar/{item.id}/review",
        json={"status": "approved", "note": "Looks great!"},
    )
    assert approved.status_code == 200
    panel = approved.json()
    assert panel["review"]["status"] == "approved"
    assert panel["youtube_metadata"]["locked"] is True
    assert panel["youtube_metadata"]["privacy_status"] == "private"
    assert panel["youtube_metadata"]["title"] == "What REALLY Happens When You Click a Phishing Link"
    assert panel["youtube_metadata"]["video_asset_id"] == v2.json()["id"]

    # 4. Push to YouTube: even at High autonomy, publish_human_floor (default 3) escalates to Approval!
    run = client.post(
        f"/workspaces/{wid}/runs",
        json={"workflow": "publish_video_to_youtube", "params": {"calendar_item_id": str(item.id)}},
    )
    assert run.status_code == 201
    rid = run.json()["id"]
    assert client.get(f"/workspaces/{wid}/runs/{rid}").json()["status"] == "waiting_approval"
    assert fake_pub.uploads == []

    [ap] = client.get(f"/workspaces/{wid}/approvals?status=pending").json()
    assert ap["action"]["type"] == "publish_video"
    dec = client.post(f"/workspaces/{wid}/approvals/{ap['id']}/decision", json={"decision": "approve"})
    assert dec.status_code == 200
    assert client.get(f"/workspaces/{wid}/runs/{rid}").json()["status"] == "succeeded"

    # Uploaded video + custom thumbnail, updated item status, incremented publishes_so_far, patched Google Calendar!
    assert len(fake_pub.uploads) == 1
    assert len(fake_pub.thumbnails) == 1 and fake_pub.thumbnails[0]["video_id"] == "yt_vid_999"
    assert len(fake_cal.calls) == 1 and "https://www.youtube.com/watch?v=yt_vid_999" in fake_cal.calls[0]["description"]

    final_panel = client.get(f"/workspaces/{wid}/calendar/{item.id}/production").json()
    assert final_panel["youtube_publish"]["video_id"] == "yt_vid_999"
    assert final_panel["item"]["status"] in ("scheduled", "published")
    assert db.get(m.Workspace, uuid.UUID(wid)).publishes_so_far == 1


def test_ai_video_prompt_pack_and_direct_api_generation(client, engine, db, worker, monkeypatch):
    class FakePromptAgent:
        def generate(self, context, idea, brief_body=None, aspect_ratio="16:9", duration_seconds=60):
            return VideoPromptPack(
                hook="Wait before you click!",
                aspect_ratio=aspect_ratio,
                target_duration_seconds=duration_seconds,
                style_direction="2D cyberpunk explainer",
                voiceover_script="Every click tells a story.",
                scenes=[
                    VideoScenePrompt(
                        scene_number=1,
                        duration_seconds=8,
                        visual_prompt="Animated cursor hovering over glowing link",
                        voiceover="Wait before you click!",
                        on_screen_text="STOP!",
                    )
                ],
                export_prompt="2D cyberpunk explainer: Animated cursor hovering over glowing link",
            )

    monkeypatch.setattr(deliverable_routes, "get_video_prompt_agent", lambda: FakePromptAgent())
    monkeypatch.setattr(production_flow, "get_video_provider", lambda: FakeVideoProvider())
    monkeypatch.setattr(production_flow, "get_asset_store", lambda: FakeAssetStore())

    wid, _ = new_workspace(client, db, "high")
    client.patch(f"/workspaces/{wid}", json={"video_gen_enabled": True, "video_budget_usd": 10.0})
    item, _, _, _ = _seed_item_and_editor(client, engine, db, wid)

    # Generate prompt pack
    res = client.post(
        f"/workspaces/{wid}/calendar/{item.id}/ai-video/prompt-pack",
        json={"aspect_ratio": "16:9", "duration_seconds": 45},
    )
    assert res.status_code == 200
    assert res.json()["ai_video_prompt_pack"]["hook"] == "Wait before you click!"

    # Direct API generation attaches v1 AI video to deliverables and spends $2 from budget.
    run = client.post(
        f"/workspaces/{wid}/runs",
        json={"workflow": "generate_ai_video", "params": {"calendar_item_id": str(item.id), "duration_seconds": 8}},
    )
    assert run.status_code == 201
    assert client.get(f"/workspaces/{wid}/runs/{run.json()['id']}").json()["status"] == "succeeded"

    panel = client.get(f"/workspaces/{wid}/calendar/{item.id}/production").json()
    assert len(panel["deliverables"]) == 1
    assert panel["deliverables"][0]["source"] == "ai"
    assert panel["deliverables"][0]["version"] == 1
    assert db.get(m.Workspace, uuid.UUID(wid)).video_spent_usd == 2.0


def test_youtube_oauth_connect_and_disconnect(client, db, monkeypatch):
    wid, _ = new_workspace(client, db, "medium")
    monkeypatch.setattr(google, "oauth_configured", lambda: True)
    monkeypatch.setattr(
        google,
        "exchange_calendar_code",
        lambda code: google.GoogleCalendarTokens(
            access_token="yt-access",
            refresh_token="yt-refresh",
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            email="creator@gmail.com",
        ),
    )
    monkeypatch.setattr(google, "fetch_youtube_channel_title", lambda tok: "My Tech Channel")

    start = client.get(f"/auth/google/youtube/connect?workspace_id={wid}", follow_redirects=False)
    assert start.status_code == 307 and "youtube.upload" in start.headers["location"]
    cb = client.get(f"/auth/google/callback?code=ok&state={start.cookies['oauth_state']}", follow_redirects=False)
    assert cb.status_code == 307 and "yt=connected" in cb.headers["location"]

    st = client.get(f"/workspaces/{wid}/youtube/status").json()
    assert st == {"connected": True, "channel_title": "My Tech Channel", "oauth_configured": True}
    assert "youtube_token" not in client.get(f"/workspaces/{wid}").json()

    assert client.delete(f"/workspaces/{wid}/youtube").status_code == 204
    assert client.get(f"/workspaces/{wid}/youtube/status").json()["connected"] is False


def test_brief_deadline_update_syncs_google_calendar_event(client, engine, db, monkeypatch):
    fake_cal = FakeCalendarClient()
    monkeypatch.setattr(google_calendar, "get_calendar_client", lambda: fake_cal)
    wid, _ = new_workspace(client, db, "medium")
    _connect_youtube_and_gcal(db, wid)
    item, brief, _, _ = _seed_item_and_editor(client, engine, db, wid)

    new_due = datetime(2026, 12, 22, 17, 0, tzinfo=timezone.utc).isoformat()
    r = client.patch(f"/workspaces/{wid}/briefs/{brief.id}", json={"due_at": new_due})
    assert r.status_code == 200
    assert len(fake_cal.calls) == 1 and fake_cal.calls[0]["title"].startswith("[Deadline]")
    panel = client.get(f"/workspaces/{wid}/calendar/{item.id}/production").json()
    assert panel["google_calendar"]["deadline_event_id"] == "ev_1"
