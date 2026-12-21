import asyncio
import mimetypes
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import boto3
from botocore.config import Config

from video_factory.config import Settings

from .base import NotConfigured, ProviderError


class R2Storage:
    def __init__(self, settings: Settings, *, client=None):
        self.settings = settings
        if client is None:
            if not all((settings.r2_endpoint, settings.r2_access_key.get_secret_value(),
                        settings.r2_secret_key.get_secret_value(), settings.r2_bucket)):
                raise NotConfigured("Configure R2 endpoint, bucket and credentials for publishing")
            parsed = urlsplit(settings.r2_endpoint)
            if parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(
                ".r2.cloudflarestorage.com"
            ) or parsed.username or parsed.password:
                raise ProviderError("R2 endpoint must be an HTTPS Cloudflare account endpoint")
            client = boto3.client(
                "s3", endpoint_url=settings.r2_endpoint, region_name="auto",
                aws_access_key_id=settings.r2_access_key.get_secret_value(),
                aws_secret_access_key=settings.r2_secret_key.get_secret_value(),
                config=Config(signature_version="s3v4", retries={"max_attempts": 0}),
            )
        self.client = client

    async def upload(self, path: Path, key: str, *, expires_seconds: int = 21600) -> str:
        path = Path(path)
        if not path.is_file() or not key or key.startswith("/") or ".." in PurePosixPath(key).parts:
            raise ProviderError("Invalid publication file or storage key")
        if not 300 <= expires_seconds <= 86400:
            raise ProviderError("Publication URL expiry must be between 5 minutes and 24 hours")
        try:
            await asyncio.to_thread(
                self.client.upload_file, str(path), self.settings.r2_bucket, key,
                ExtraArgs={"ContentType": mimetypes.guess_type(path.name)[0] or "video/mp4"},
            )
            return self.client.generate_presigned_url(
                "get_object", Params={"Bucket": self.settings.r2_bucket, "Key": key},
                ExpiresIn=expires_seconds,
            )
        except Exception:
            raise ProviderError("Storage upload failed; no publication was submitted") from None
