"""Bounded public media downloads with DNS pinning and no redirect following."""
import asyncio
import ipaddress
import socket
from pathlib import Path

import httpx

from .base import ProviderError


async def public_media_url(url: str) -> httpx.URL:
    try:
        parsed = httpx.URL(url)
    except Exception:
        raise ProviderError("Invalid media URL") from None
    if (parsed.scheme != "https" or not parsed.host or parsed.username or parsed.password
            or parsed.port not in (None, 443)):
        raise ProviderError("Media must use public HTTPS without embedded credentials")
    return parsed


async def download_media(
    url: str, destination: Path, *, max_bytes: int = 100 * 1024 * 1024,
    client: httpx.AsyncClient | None = None,
) -> Path:
    """Retrieve an explicitly authorized reference, not a platform page or embed.

    Resolve and validate all addresses, then connect to one pinned IP while retaining
    the original Host and TLS SNI. This prevents a second DNS lookup changing the
    target to a local service. Redirects are rejected instead of followed.
    """
    parsed = await public_media_url(url)
    try:
        addresses = await asyncio.get_running_loop().getaddrinfo(
            parsed.host, 443, type=socket.SOCK_STREAM,
        )
        ips = {info[4][0] for info in addresses}
    except OSError:
        raise ProviderError("Media hostname could not be resolved") from None
    if not ips or any(not ipaddress.ip_address(ip).is_global for ip in ips):
        raise ProviderError("Media hostname must resolve only to public addresses")
    pinned = parsed.copy_with(host=sorted(ips)[0])
    owns_client = client is None
    client = client or httpx.AsyncClient(timeout=60, follow_redirects=False, trust_env=False)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(destination.suffix + ".part")
    try:
        async with client.stream(
            "GET", pinned, headers={"Host": parsed.host},
            extensions={"sni_hostname": parsed.host},
        ) as response:
            if response.status_code != 200:
                raise ProviderError(f"Media download returned HTTP {response.status_code}")
            content_type = response.headers.get("content-type", "").split(";")[0]
            if not (content_type.startswith(("video/", "image/", "audio/"))
                    or content_type == "application/octet-stream"):
                raise ProviderError("Reference URL did not return a media file")
            length = response.headers.get("content-length")
            if length and int(length) > max_bytes:
                raise ProviderError("Reference exceeds the download size limit")
            count = 0
            with temporary.open("wb") as handle:
                async for chunk in response.aiter_bytes():
                    count += len(chunk)
                    if count > max_bytes:
                        raise ProviderError("Reference exceeds the download size limit")
                    handle.write(chunk)
            if count == 0:
                raise ProviderError("Reference file is empty")
        temporary.replace(destination)
        return destination
    except httpx.HTTPError:
        raise ProviderError("Media download failed; no reference was imported") from None
    finally:
        temporary.unlink(missing_ok=True)
        if owns_client:
            await client.aclose()
