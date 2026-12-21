#!/usr/bin/env python3
"""Explicit, bounded credential checks. Never print secrets or signed URLs.

Run from the repository root with ``uv run python scripts/verify_credentials.py``.
Gemini only lists models. R2 writes happen only with --r2-roundtrip, using a tiny
synthetic object with a unique key, and are followed by cleanup of that object.
"""
import argparse
import asyncio
import json
from uuid import uuid4

from video_factory.config import Settings
from video_factory.providers.gemini import GeminiProvider
from video_factory.providers.storage import R2Storage

ERROR_CODES = {
    "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "NoSuchBucket",
    "NoSuchKey", "RequestTimeTooSkewed", "ExpiredToken", "InvalidToken",
    "Forbidden", "NotFound", "Unauthorized",
}


def safe_error(error: Exception) -> dict:
    result = {"error_type": type(error).__name__}
    response = getattr(error, "response", None)
    if isinstance(response, dict):
        code = response.get("Error", {}).get("Code")
        if code in ERROR_CODES:
            result["provider_code"] = code
        status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
        if isinstance(status, int) and 100 <= status <= 599:
            result["http_status"] = status
    return result


async def check_gemini(settings: Settings, provider_factory=GeminiProvider) -> dict:
    provider = None
    result = {"status": "failed", "operation": "models.list", "generation_requests": 0}
    try:
        provider = provider_factory(settings)
        available = await provider.available_models()
        configured = {role: {"model": getattr(settings, role + "_model"),
                             "available": getattr(settings, role + "_model") in available}
                      for role in ("analysis", "creative", "image", "video")}
        ready = all(model["available"] for model in configured.values())
        result.update(status="ok" if ready else "models_unavailable", authenticated=True,
                      configured_models=configured, listed_models=len(available))
    except Exception as error:
        result.update(safe_error(error))
    finally:
        if provider is not None:
            try:
                await provider.close()
            except Exception:
                result["client_cleanup"] = "failed"
    return result


def check_r2(settings: Settings, roundtrip: bool = False, storage_factory=R2Storage) -> dict:
    """No list-all-buckets call: access is scoped to the configured bucket."""
    storage = None
    result = {"head_bucket": {"status": "failed"}}
    try:
        storage = storage_factory(settings)
        try:
            storage.client.head_bucket(Bucket=settings.r2_bucket)
            result["head_bucket"] = {"status": "ok"}
        except Exception as error:
            result["head_bucket"].update(safe_error(error))
        if roundtrip:
            key = f"_checks/video-factory/{uuid4().hex}.txt"
            payload = b"video-factory synthetic credential check\n"
            check = {"status": "failed", "bytes": len(payload), "upload": "not_started",
                     "read_back": "not_started", "cleanup": "not_started"}
            result["roundtrip"] = check
            try:
                storage.client.put_object(Bucket=settings.r2_bucket, Key=key, Body=payload,
                                          ContentType="text/plain; charset=utf-8")
                check["upload"] = "ok"
                response = storage.client.get_object(Bucket=settings.r2_bucket, Key=key)
                body = response["Body"]
                try:
                    returned = body.read(len(payload) + 1)
                finally:
                    body.close()
                check["read_back"] = "ok" if returned == payload else "content_mismatch"
                check["status"] = "ok" if returned == payload else "failed"
            except Exception as error:
                check.update(safe_error(error))
            finally:
                # A failed put response can still have written the object; clean up
                # only this invocation's unique synthetic key in either case.
                try:
                    storage.client.delete_object(Bucket=settings.r2_bucket, Key=key)
                    check["cleanup"] = "ok"
                except Exception as error:
                    check.update(status="failed", cleanup="failed", cleanup_error=safe_error(error))
                    check["cleanup_object_key"] = key
    except Exception as error:
        result["head_bucket"].update(safe_error(error))
    finally:
        if storage is not None:
            try:
                storage.client.close()
            except Exception:
                result["client_cleanup"] = "failed"
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gemini", action="store_true", help="List Gemini models; no generation")
    parser.add_argument("--r2", action="store_true", help="Read-only head_bucket on configured R2 bucket")
    parser.add_argument("--r2-roundtrip", action="store_true",
                        help="Explicitly put, read and delete a tiny synthetic object; also run head_bucket")
    args = parser.parse_args(argv)
    if not (args.gemini or args.r2 or args.r2_roundtrip):
        parser.error("Select --gemini, --r2 or --r2-roundtrip")
    try:
        settings = Settings()
    except Exception as error:
        print(json.dumps({"configuration": {"status": "failed", **safe_error(error)}}))
        return 1
    results, successful = {}, True
    if args.gemini:
        results["gemini"] = asyncio.run(check_gemini(settings))
        successful &= results["gemini"]["status"] == "ok"
    if args.r2 or args.r2_roundtrip:
        results["r2"] = check_r2(settings, roundtrip=args.r2_roundtrip)
        successful &= results["r2"]["head_bucket"]["status"] == "ok"
        if args.r2_roundtrip:
            successful &= results["r2"].get("roundtrip", {}).get("status") == "ok"
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if successful else 1


if __name__ == "__main__":
    raise SystemExit(main())
