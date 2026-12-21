"""Instagram Graph API / Unified Login. No scraping or automatic write retries."""
import re
from datetime import UTC, datetime

import httpx

from video_factory.config import Settings

from .base import AmbiguousOperation, NotConfigured, ProviderError
from .http import public_media_url


class InstagramError(ProviderError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _identifier(value: str) -> str:
    if not re.fullmatch(r"[0-9]+", str(value)):
        raise ProviderError("Instagram identifier must contain digits only")
    return str(value)


class InstagramProvider:
    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None):
        self.settings = settings
        if not re.fullmatch(r"v\d+\.\d+", settings.instagram_api_version):
            raise NotConfigured("Invalid Instagram API version")
        self.base_url = f"https://graph.facebook.com/{settings.instagram_api_version}"
        self.client = client or httpx.AsyncClient(timeout=40, follow_redirects=False)
        self.owns_client = client is None

    def capabilities(self) -> dict:
        configured = bool(self.settings.instagram_account_id
                          and self.settings.instagram_token.get_secret_value())
        return {
            "configured": configured,
            "publishing": configured and self.settings.publishing_enabled,
            "insights": configured,
            "discovery": configured and self.settings.instagram_discovery_enabled,
            "access_verified": False,
            "reason": "Permissions are verified by API calls, not inferred from a configured token",
        }

    async def _request(self, method: str, path: str, *, params: dict | None = None,
                       body: dict | None = None, operation_id: str | None = None) -> dict:
        if not self.settings.instagram_token.get_secret_value() or not self.settings.instagram_account_id:
            raise NotConfigured("Configure Instagram account ID and Unified Login access token")
        try:
            response = await self.client.request(
                method, self.base_url + "/" + path, params=params, json=body,
                headers={"Authorization": "Bearer " + self.settings.instagram_token.get_secret_value()},
            )
        except httpx.HTTPError:
            if method != "GET":
                raise AmbiguousOperation("Instagram submission outcome is unknown", operation_id) from None
            raise InstagramError("Instagram read failed; retry later") from None
        if response.status_code >= 500 and method != "GET":
            raise AmbiguousOperation("Instagram submission outcome is unknown", operation_id)
        try:
            data = response.json()
        except ValueError:
            if method != "GET":
                raise AmbiguousOperation("Instagram submission returned an unreadable response", operation_id) from None
            raise InstagramError("Instagram returned an unreadable response") from None
        error = data.get("error") or {}
        if response.status_code >= 400 or error:
            code = error.get("code", response.status_code)
            raise InstagramError(f"Instagram rejected request (code {code})", code)
        return data

    async def verify_access(self) -> dict:
        account_id = _identifier(self.settings.instagram_account_id)
        account = await self._request("GET", account_id, params={"fields": "id,username,account_type"})
        limit = await self._request("GET", f"{account_id}/content_publishing_limit",
                                    params={"fields": "quota_usage,config"})
        return {"account": account, "publishing_limit": limit.get("data", []),
                "checked_at": datetime.now(UTC).isoformat()}

    async def create_container(self, url: str, caption: str) -> str:
        if not self.settings.publishing_enabled:
            raise NotConfigured("Automatic publishing is disabled")
        await public_media_url(url)
        if len(caption) > 2200:
            raise ProviderError("Instagram caption exceeds 2,200 characters")
        account_id = _identifier(self.settings.instagram_account_id)
        data = await self._request("POST", f"{account_id}/media", body={
            "media_type": "REELS", "video_url": url, "caption": caption,
            "share_to_feed": True, "is_ai_generated": True,
        })
        if not data.get("id"):
            raise AmbiguousOperation("Instagram did not return a container ID")
        return _identifier(data["id"])

    async def container_status(self, container_id: str) -> dict:
        return await self._request("GET", _identifier(container_id),
                                   params={"fields": "id,status_code,status"})

    async def publish(self, container_id: str) -> str:
        if not self.settings.publishing_enabled:
            raise NotConfigured("Automatic publishing is disabled")
        container_id = _identifier(container_id)
        state = await self.container_status(container_id)
        if state.get("status_code") == "PUBLISHED":
            raise AmbiguousOperation("Container already published; reconcile its media ID", container_id)
        if state.get("status_code") != "FINISHED":
            raise ProviderError("Instagram container is not ready for publication")
        limit = await self._request(
            "GET", f"{_identifier(self.settings.instagram_account_id)}/content_publishing_limit",
            params={"fields": "quota_usage,config"},
        )
        for entry in limit.get("data", []):
            total = entry.get("config", {}).get("quota_total")
            if total is not None and entry.get("quota_usage", 0) >= total:
                raise ProviderError("Instagram publishing quota is exhausted")
        data = await self._request(
            "POST", f"{_identifier(self.settings.instagram_account_id)}/media_publish",
            body={"creation_id": container_id}, operation_id=container_id,
        )
        if not data.get("id"):
            raise AmbiguousOperation("Instagram publish response has no media ID", container_id)
        return _identifier(data["id"])

    async def reconcile(self, container_id: str) -> dict:
        state = await self.container_status(container_id)
        code = state.get("status_code")
        # FINISHED means encoding finished, not proof that a timed-out publish did not happen.
        return {
            "container_id": container_id, "status_code": code,
            "status": "published" if code == "PUBLISHED" else "unknown",
            "external_id": None,
            "reason": "Container status does not expose a trustworthy published media ID",
        }

    async def recent_media(self, limit: int = 25) -> list[dict]:
        data = await self._request(
            "GET", f"{_identifier(self.settings.instagram_account_id)}/media",
            params={"fields": "id,caption,permalink,timestamp,media_type", "limit": min(limit, 100)},
        )
        return data.get("data", [])

    async def followers(self) -> int | None:
        data = await self._request("GET", _identifier(self.settings.instagram_account_id),
                                   params={"fields": "followers_count"})
        return data.get("followers_count")

    async def metrics(self, media_id: str) -> dict:
        mapping = {"reach": "reach", "shares": "shares", "views": "views",
                   "average_watch_seconds": "ig_reels_avg_watch_time"}
        normalized = {name: None for name in mapping}
        missing = {}
        raw = {}
        # Per-field reads allow unsupported metrics to be missing without erasing usable fields.
        for name, metric in mapping.items():
            try:
                result = await self._request("GET", f"{_identifier(media_id)}/insights",
                                             params={"metric": metric})
            except InstagramError as exc:
                if exc.code in (10, 100):
                    missing[name] = f"unsupported_or_unavailable:{exc.code}"
                    continue
                raise
            entries = result.get("data", [])
            value = None
            if entries:
                values = entries[0].get("values", [])
                value = values[-1].get("value") if values else entries[0].get("total_value", {}).get("value")
            if not isinstance(value, (float, int)) or isinstance(value, bool) or value < 0:
                missing[name] = "not_available_at_observation"
            else:
                raw[metric] = value
                normalized[name] = value / 1000 if name == "average_watch_seconds" else int(value)
        return {**normalized, "missing_reasons": missing, "raw_metrics": raw,
                "metric_definition_version": f"instagram-{self.settings.instagram_api_version}-organic-ms-v1",
                "provider_as_of": None, "observed_at": datetime.now(UTC).isoformat()}

    async def discover(self, hashtags: list[str], limit: int = 100) -> list[dict]:
        if not self.settings.instagram_discovery_enabled:
            raise NotConfigured("Instagram Public Content Access must be enabled before discovery")
        if not 1 <= len(hashtags) <= 10:
            raise ProviderError("Use a fixed seed list of 1–10 hashtags")
        seen = set()
        items = []
        # Balance top and recent results rather than treating all popular media as a representative sample.
        per_edge = min(50, max(1, (limit + 2 * len(hashtags) - 1) // (2 * len(hashtags))))
        for hashtag in hashtags:
            if not re.fullmatch(r"[\w]{1,100}", hashtag):
                raise ProviderError("Hashtag must contain only letters, numbers and underscores")
            found = await self._request("GET", "ig_hashtag_search", params={
                "user_id": self.settings.instagram_account_id, "q": hashtag,
            })
            if not found.get("data"):
                continue
            hashtag_id = _identifier(found["data"][0]["id"])
            for edge in ("top_media", "recent_media"):
                result = await self._request("GET", f"{hashtag_id}/{edge}", params={
                    "user_id": self.settings.instagram_account_id, "limit": per_edge,
                    "fields": "id,caption,media_type,media_url,permalink,timestamp,like_count,comments_count",
                })
                for item in result.get("data", []):
                    if item.get("id") in seen:
                        continue
                    seen.add(item.get("id"))
                    items.append({
                        "platform": "instagram", "external_id": item.get("id"),
                        "url": item.get("permalink"), "media_url": item.get("media_url"),
                        "caption": item.get("caption", ""), "media_type": item.get("media_type"),
                        "creator": None,  # Hashtag search does not expose username.
                        "published_at": item.get("timestamp"),
                        "observed_at": datetime.now(UTC).isoformat(),
                        "source": f"hashtag:{hashtag}:{edge}",
                        "public_metrics": {"likes": item.get("like_count"),
                                           "comments": item.get("comments_count")},
                        "coverage": "metadata",  # Upgrade only after downloading/validating the file.
                    })
                    if len(items) >= limit:
                        return items
        return items

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()
