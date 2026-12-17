"""Asset storage behind a small interface. Cloudinary is the first implementation.

Not exercised against live Cloudinary in tests (a fake store is used)."""

import io
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from app.core.config import settings


@dataclass
class StoredAsset:
    public_id: str
    url: str


@dataclass
class SignedUploadParams:
    upload_url: str
    cloud_name: str
    api_key: str
    timestamp: int
    signature: str
    folder: str
    resource_type: str
    tags: str


class AssetStore(ABC):
    @abstractmethod
    def upload_bytes(
        self, data: bytes, workspace_id: uuid.UUID, kind: str, resource_type: str = "image"
    ) -> StoredAsset: ...

    def sign_direct_upload(
        self, workspace_id: uuid.UUID, kind: str, resource_type: str = "video"
    ) -> SignedUploadParams:
        raise NotImplementedError("Direct browser upload is not supported by this store")


class CloudinaryStore(AssetStore):
    def __init__(self, cloudinary_url: str | None = None):
        import cloudinary

        parsed = urlparse(cloudinary_url or settings.CLOUDINARY_URL)
        if parsed.scheme != "cloudinary" or not parsed.hostname or not parsed.username or not parsed.password:
            raise RuntimeError("CLOUDINARY_URL is not configured (cloudinary://key:secret@cloud)")
        self.cloud_name = parsed.hostname
        self.api_key = parsed.username
        self.api_secret = parsed.password
        cloudinary.config(
            cloud_name=self.cloud_name,
            api_key=self.api_key,
            api_secret=self.api_secret,
            secure=True,
        )

    def upload_bytes(self, data, workspace_id, kind, resource_type="image") -> StoredAsset:
        import cloudinary.uploader

        res = cloudinary.uploader.upload(
            io.BytesIO(data),
            folder=f"creatorops/{workspace_id}/{kind}",
            resource_type=resource_type,
            type="authenticated",  # unpublished work is never publicly addressable
            tags=[str(workspace_id), kind],
        )
        return StoredAsset(public_id=res["public_id"], url=res["secure_url"])

    def sign_direct_upload(
        self, workspace_id: uuid.UUID, kind: str, resource_type: str = "video"
    ) -> SignedUploadParams:
        """Generate a short-lived signature so the browser uploads large MP4s directly to Cloudinary."""
        import cloudinary.utils

        timestamp = int(time.time())
        folder = f"creatorops/{workspace_id}/{kind}"
        tags = f"{workspace_id},{kind}"
        params_to_sign: dict[str, Any] = {
            "folder": folder,
            "tags": tags,
            "timestamp": timestamp,
        }
        signature = cloudinary.utils.api_sign_request(params_to_sign, self.api_secret)
        return SignedUploadParams(
            upload_url=f"https://api.cloudinary.com/v1_1/{self.cloud_name}/{resource_type}/upload",
            cloud_name=self.cloud_name,
            api_key=self.api_key,
            timestamp=timestamp,
            signature=signature,
            folder=folder,
            resource_type=resource_type,
            tags=tags,
        )


def get_asset_store() -> AssetStore:
    return CloudinaryStore()
