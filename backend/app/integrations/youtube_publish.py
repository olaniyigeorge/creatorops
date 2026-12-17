"""YouTube Data API v3 resumable video upload & custom thumbnail attachment."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional

import httpx
from sqlalchemy.orm import Session

from app.auth import google
from app.auth.security import decrypt_secret, encrypt_secret
from app.db.models import Workspace

YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_THUMBNAIL_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"


@dataclass
class PublishedVideo:
    video_id: str
    url: str
    privacy_status: str
    publish_at: Optional[str] = None
    thumbnail_set: bool = False


def get_valid_youtube_access_token(ws: Workspace, db: Session) -> str:
    """Return a valid YouTube OAuth access token for the workspace, refreshing if needed."""
    if not ws.youtube_token:
        raise RuntimeError(
            "YouTube is not connected for this workspace. Connect your YouTube channel in the Production Studio first."
        )
    token_data = decrypt_secret(ws.youtube_token)
    access_token = token_data.get("access_token")
    refresh_token = token_data.get("refresh_token")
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
            raise RuntimeError("YouTube authorization expired. Please reconnect your YouTube channel.")
        access_token, new_expires_at = google.refresh_access_token(refresh_token)
        token_data["access_token"] = access_token
        token_data["expires_at"] = new_expires_at
        ws.youtube_token = encrypt_secret(token_data)
        db.flush()

    return access_token


def download_asset_bytes(url: str) -> tuple[bytes, str]:
    """Fetch stored media bytes (video or thumbnail) from Cloudinary for YouTube upload."""
    if not url:
        raise RuntimeError("Asset has no downloadable URL")
    with httpx.Client(timeout=120, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content, resp.headers.get("content-type", "application/octet-stream")


def _raise_yt_error(resp: httpx.Response, action: str) -> None:
    if resp.is_success:
        return
    detail = ""
    try:
        detail = resp.json().get("error", {}).get("message") or ""
    except Exception:
        detail = resp.text[:200]
    if resp.status_code == 401:
        raise RuntimeError("YouTube token was rejected (401). Please reconnect your YouTube channel.")
    raise RuntimeError(f"YouTube {action} failed ({resp.status_code}): {detail or resp.reason_phrase}")


class YouTubePublisher:
    """Resumable YouTube uploader using YouTube Data API v3."""

    def upload_video(
        self,
        access_token: str,
        video_bytes: bytes,
        *,
        title: str,
        description: str,
        tags: list[str],
        category_id: str = "22",
        privacy_status: str = "private",
        publish_at: Optional[str] = None,
        content_type: str = "video/mp4",
    ) -> PublishedVideo:
        # YouTube requires privacyStatus='private' when scheduling a future publishAt.
        effective_privacy = "private" if publish_at else (privacy_status or "private")
        status_block: dict = {
            "privacyStatus": effective_privacy,
            "selfDeclaredMadeForKids": False,
        }
        if publish_at:
            status_block["publishAt"] = publish_at

        metadata = {
            "snippet": {
                "title": title[:100],
                "description": description[:5000],
                "tags": tags[:30],
                "categoryId": category_id or "22",
            },
            "status": status_block,
        }

        with httpx.Client(timeout=300) as client:
            init_resp = client.post(
                YOUTUBE_UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video_bytes)),
                    "X-Upload-Content-Type": content_type,
                },
                json=metadata,
            )
            _raise_yt_error(init_resp, "upload init")
            upload_session_url = init_resp.headers.get("location")
            if not upload_session_url:
                raise RuntimeError("YouTube did not return a resumable upload Location URL")

            put_resp = client.put(
                upload_session_url,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": content_type,
                    "Content-Length": str(len(video_bytes)),
                },
                content=video_bytes,
            )
            _raise_yt_error(put_resp, "video upload")
            data = put_resp.json()
            vid = data["id"]
            return PublishedVideo(
                video_id=vid,
                url=f"https://www.youtube.com/watch?v={vid}",
                privacy_status=effective_privacy,
                publish_at=publish_at,
            )

    def set_thumbnail(
        self,
        access_token: str,
        video_id: str,
        image_bytes: bytes,
        content_type: str = "image/jpeg",
    ) -> None:
        with httpx.Client(timeout=60) as client:
            resp = client.post(
                YOUTUBE_THUMBNAIL_URL,
                params={"videoId": video_id, "uploadType": "media"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": content_type,
                },
                content=image_bytes,
            )
            _raise_yt_error(resp, "thumbnail upload")


def get_youtube_publisher() -> YouTubePublisher:
    return YouTubePublisher()
