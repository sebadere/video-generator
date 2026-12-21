"""TikTok Organic Accounts boundary, separate from consumer Direct Post.

Reading uses the official TikTok Postman business/video/list contract. Publishing
stays explicitly unavailable until the approved app's Organic publishing schema,
account permissions and owned URL property have been verified. No guessed write
payloads and no fallback to consumer Direct Post or browser automation.
"""
import json
from datetime import UTC, datetime

import httpx

from video_factory.config import Settings

from .base import NotConfigured, ProviderError


class TikTokOrganicProvider:
    def __init__(self, settings: Settings, *, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=30, follow_redirects=False)
        self.owns_client = client is None

    def capabilities(self) -> dict:
        configured = bool(self.settings.tiktok_enabled and self.settings.tiktok_account_id
                          and self.settings.tiktok_access_token.get_secret_value())
        return {
            "configured": configured, "insights": configured, "publishing": False,
            "discovery": False, "access_verified": False,
            "reason": "Organic publishing requires approved account access, a verified owned URL "
                      "property and a verified publishing contract; use Instagram first",
        }

    async def metrics(self, media_id: str) -> dict:
        if not self.capabilities()["configured"]:
            raise NotConfigured("TikTok Organic Accounts access is not configured")
        try:
            response = await self.client.get(
                "https://business-api.tiktok.com/open_api/v1.3/business/video/list/",
                headers={"Access-Token": self.settings.tiktok_access_token.get_secret_value()},
                params={
                    "business_id": self.settings.tiktok_account_id,
                    "filters": json.dumps({"video_ids": [str(media_id)]}),
                    "fields": json.dumps(["item_id", "shares", "video_views", "reach",
                                          "average_time_watched", "full_video_watched_rate"]),
                },
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError):
            raise ProviderError("TikTok metrics could not be retrieved") from None
        if data.get("code") != 0:
            raise ProviderError(f"TikTok rejected metrics request (code {data.get('code')})")
        rows = data.get("data", {}).get("videos", [])
        item = next((row for row in rows if str(row.get("item_id")) == str(media_id)), {})
        names = {"shares": "shares", "reach": "reach", "views": "video_views"}
        normalized = {name: item.get(raw) for name, raw in names.items()}
        # Keep the raw time until the unit is verified for the account's API contract.
        normalized["average_watch_seconds"] = None
        return {
            **normalized, "missing_reasons": {
                **{name: "not_available_at_observation" for name, value in normalized.items()
                   if value is None},
                "average_watch_seconds": "provider_unit_not_verified",
            },
            "raw_metrics": item, "provider_as_of": None,
            "observed_at": datetime.now(UTC).isoformat(),
            "metric_definition_version": "tiktok-organic-v1.3-counts-v1",
        }

    async def publish(self, *args, **kwargs) -> str:
        raise NotConfigured(self.capabilities()["reason"])

    async def close(self) -> None:
        if self.owns_client:
            await self.client.aclose()
